"""Synthetic, database-free cargo MVP views."""

import csv
import io
import json
import re
import threading
from copy import deepcopy
from decimal import Decimal

from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .packing import CONTAINERS, CSV_TEMPLATE, DEMO_CSV, CsvValidationError, pack_items, parse_csv
from .equipment_catalog import ISO_SIZE_TYPE_SOURCE_URL, REFERENCE_EQUIPMENT
from .pricing import RATE_FIELDS, quote_fields, estimate
from .tracking import TrackingError, get_ais_status, get_marine_forecast


MAX_CSV_BYTES = 256 * 1024
_COMPUTE_SLOT = threading.BoundedSemaphore(1)
SHIPMENT_FIELDS = {
    "shipment_reference": ("Shipment reference", 80),
    "booking_reference": ("Booking reference", 80),
    "bill_of_lading": ("Bill of lading number", 80),
    "shipper": ("Shipper", 120),
    "consignee": ("Consignee", 120),
    "origin": ("Origin", 100),
    "destination": ("Destination", 100),
}
CUSTOM_PROFILE_FIELDS = {"name", "inside_mm", "door_mm", "max_payload_kg", "dimensions_source"}
CUSTOM_DIMENSION_FIELDS = {"length", "width", "height"}


def _weight_sum(items):
    return sum((Decimal(str(item["weight_kg"])) for item in items), Decimal("0"))


def _format_kg(value):
    amount = Decimal(str(value))
    return f"{amount:.3E}" if amount.adjusted() >= 9 else f"{amount:.3f}"


def _custom_profile_data(data, container_id):
    if container_id != "custom_dry":
        return None
    raw = data.get("custom_profile_json", "")
    if not raw or len(raw) > 2048:
        raise ValueError("Enter and review all custom dry-box measurements before packing.")
    try:
        profile = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        raise ValueError("Custom profile data is invalid. Re-enter the measurements.") from None
    if not isinstance(profile, dict) or set(profile) != CUSTOM_PROFILE_FIELDS:
        raise ValueError("Custom profile data is incomplete. Re-enter the measurements.")
    inside, door, source = profile.get("inside_mm"), profile.get("door_mm"), profile.get("dimensions_source")
    if not isinstance(inside, dict) or set(inside) != CUSTOM_DIMENSION_FIELDS:
        raise ValueError("Enter inside length, width and height for the custom dry box.")
    if not isinstance(door, dict) or set(door) != {"width", "height"}:
        raise ValueError("Enter door width and height for the custom dry box.")
    if not isinstance(source, dict) or set(source) != {"kind", "reference"}:
        raise ValueError("Identify where the custom dimensions and payload came from.")
    if not isinstance(source.get("kind"), str) or source["kind"] not in {"user_measurement", "equipment_plate", "carrier_document"}:
        raise ValueError("Choose how the custom equipment values were obtained.")
    return profile


def _allocation_data(data):
    raw = data.get("allocation_json", "").strip()
    if not raw:
        return None
    if len(raw) > 16000:
        raise ValueError("Allocation settings are too large.")
    try:
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("Allocation must be an object.")
        return value
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Allocation settings are invalid.") from None


def _allowances_data(data):
    raw = data.get("allowances_json", "").strip()
    if not raw:
        return None
    if len(raw) > 2048:
        raise ValueError("Planning allowance settings are too large.")
    try:
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError
        return value
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Planning allowance settings are invalid.") from None


def _with_unverified_floor_checks(result):
    # Explicitly unknown regardless of geometric fit or total payload. Neither
    # check is implemented; no generic equipment/load threshold is inferred.
    result["special_handling_review"] = {
        "status": "intake_only_unverified",
        "notice": "Temperature-controlled units are held, not placed in dry-box geometry. "
                  "Stated temperature ranges, handling sources and DG declaration references are unverified intake data. "
                  "Blank values remain unknown. No reefer suitability, airflow, humidity, DG classification, "
                  "segregation, carrier acceptance or transport approval is performed.",
    }
    result["unverified_checks"] = {
        "floor_concentrated_load": "UNVERIFIED",
        "forklift_axle_load": "UNVERIFIED",
        "notice": "Floor concentrated/point loads and forklift axle loads are UNVERIFIED. "
                  "Passing total payload, geometry or stacking checks does not verify them. "
                  "Equipment-specific floor limits, cargo contact/load distribution and "
                  "forklift/handling axle data require separate qualified assessment.",
    }
    return result


ROAD_CAP_NOTICE = (
    "User-supplied net cargo cap for the road leg. This app does not verify its source "
    "or certify route, vehicle, axle, floor, or legal limits. It never increases the equipment payload rating."
)


def _road_cap_data(data):
    raw = data.get("road_cargo_cap_kg", "").strip()
    reference = data.get("road_cap_reference", "").strip()
    if not raw and not reference:
        return None
    if not re.fullmatch(r"[0-9]{1,7}(?:\.[0-9]{1,3})?", raw):
        raise ValueError("Enter a road cargo cap in kg with up to three decimal places.")
    amount = Decimal(raw)
    if not 0 < amount <= 1_000_000:
        raise ValueError("The road cargo cap must be positive and at most 1,000,000 kg.")
    if not reference or len(reference) > 200 or not reference.isprintable():
        raise ValueError("Include a road cargo cap source reference of at most 200 printable characters.")
    if data.get("road_cap_confirmed") != "yes":
        raise ValueError("Confirm that you checked the net cargo cap for the intended road leg.")
    return amount, reference


def _pack_source(source, container_id="20std", custom_profile=None, allocation=None, allowances=None, road_cap=None):
    if _source_too_large(source):
        raise ValueError("CSV is too large. Keep uploads under 256 KiB.")
    if container_id not in CONTAINERS and container_id != "custom_dry":
        raise ValueError("Select one of the listed container profile examples.")
    from .allowances import pack_with_allowances
    items = parse_csv(source)
    options = dict(container_id=container_id, custom_profile=custom_profile, allocation=allocation, allowances=allowances)
    if road_cap is None:
        result = pack_with_allowances(items, **options)
        rating = result["container"]["max_payload_kg"]
        result["road_payload"] = {
            "container_rating_kg": rating,
            "user_cap_kg": None,
            "effective_cap_kg": rating,
            "binding": False,
            "reference": "",
            "source_status": "not_supplied",
            "notice": "No road cargo cap supplied. Road suitability, vehicle and axle limits are unverified.",
        }
        return _with_unverified_floor_checks(result)

    if allocation is not None:
        raise ValueError("The road cargo cap cannot be combined with customer allocations in the single planner.")
    if container_id == "custom_dry":
        raise ValueError("The road leg cap is available for the named ISO container profiles only. Road freight bodies require separate vehicle-specific planning.")
    profile = CONTAINERS[container_id]
    user_cap, reference = road_cap
    rating = Decimal(str(profile["max_payload_kg"]))
    effective = min(rating, user_cap)
    if effective < rating:
        # Apply a smaller payload to the same geometry during the solver call.
        # The original equipment ID, rating, and provenance remain authoritative.
        bounded = {
            "name": profile["name"],
            "inside_mm": deepcopy(profile["inside_mm"]),
            "door_mm": deepcopy(profile["door_mm"]),
            "max_payload_kg": float(effective),
            "dimensions_source": {"kind": "user_measurement", "reference": "Internal road-cap computation only"},
        }
        options.update(container_id="custom_dry", custom_profile=bounded)
    result = pack_with_allowances(items, **options)
    if effective < rating:
        result["container"] = deepcopy(profile)
        for item in result["unplaced"]:
            if item["reason"] == "payload_limit" and Decimal(str(item["weight_kg"])) <= rating:
                item["reason"] = "road_cargo_cap"
    result["road_payload"] = {
        "container_rating_kg": profile["max_payload_kg"],
        "user_cap_kg": float(user_cap),
        "effective_cap_kg": float(effective),
        "binding": effective < rating,
        "reference": reference,
        "source_status": "user_confirmed_not_independently_verified",
        "notice": ROAD_CAP_NOTICE,
    }
    return _with_unverified_floor_checks(result)


def _road_csv_snapshot(result):
    road = result.get("road_payload", {})
    return {
        "road_cargo_cap_kg": road.get("user_cap_kg", ""),
        "road_cap_source_status": road.get("source_status", "not_supplied"),
        "effective_payload_cap_kg": road.get("effective_cap_kg", result["container"]["max_payload_kg"]),
        "road_cap_reference": road.get("reference", ""),
        "road_cap_notice": road.get("notice", ""),
    }


def _shipment_data(data):
    shipment = {}
    for field, (label, limit) in SHIPMENT_FIELDS.items():
        value = data.get(field, "").strip()
        if len(value) > limit:
            raise ValueError(f"{label} must be at most {limit} characters.")
        if "\x00" in value:
            raise ValueError(f"{label} contains an invalid character.")
        shipment[field] = value
    return shipment


def _container_choices():
    choices = []
    for container_id, profile in CONTAINERS.items():
        inside, door = profile["inside_mm"], profile["door_mm"]
        choices.append({
            "id": container_id,
            "name": profile["name"],
            "profile": profile,
            "summary": f"Inside {inside['length']} × {inside['width']} × {inside['height']} mm · door {door['width']} × {door['height']} mm · {profile['max_payload_kg']:,} kg payload",
        })
    return choices


def _selected_profile(container_id):
    if container_id == "custom_dry":
        return {
            "id": "custom_dry", "name": "Custom measured dry closed box · unverified",
            "inside_mm": {"length": "not supplied", "width": "not supplied", "height": "not supplied"},
            "door_mm": {"width": "not supplied", "height": "not supplied"},
            "max_payload_kg": "not supplied", "source_url": None,
            "profile_notice": "Custom dry-box dimensions are unverified.",
        }
    return CONTAINERS.get(container_id, CONTAINERS["20std"])


def _safe_csv_row(row):
    """Prefix text beginning with spreadsheet formula sigils before export."""
    safe = {}
    for key, value in row.items():
        if isinstance(value, str) and value.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")):
            value = "'" + value
        safe[key] = value
    return safe


@require_http_methods(["GET", "POST"])
@never_cache
def index(request):
    sample_mode = request.GET.get("sample", "")
    if sample_mode not in {"rows", "csv"}:
        sample_mode = ""
    context = {
        "sample_mode": sample_mode,
        "csv_template": CSV_TEMPLATE,
        "vessel_provider_coverage": getattr(getattr(settings, "VESSEL_DATA_PROVIDER", None), "coverage", ""),
        "vesselfinder_embed_enabled": getattr(settings, "VESSELFINDER_EMBED_ENABLED", False),
        "weather_enabled": getattr(settings, "WEATHER_FREE_API_ENABLED", False),
        "ais_status": ({"status": "provider_adapter_configured"} if getattr(settings, "VESSEL_DATA_PROVIDER", None) is not None else get_ais_status()),
        "container_choices": _container_choices(),
        "reference_equipment": REFERENCE_EQUIPMENT,
        "equipment_iso_source_url": ISO_SIZE_TYPE_SOURCE_URL,
        "selected_container_id": "20std",
        "selected_profile": _selected_profile("20std"),
        "shipment": {field: "" for field in SHIPMENT_FIELDS},
        "shipment_fields": SHIPMENT_FIELDS,
        "quote": {key: "" for key in RATE_FIELDS},
        "quote_fields": RATE_FIELDS,
        "custom_profile_json": "",
        "allocation_json": "",
        "allowances_json": "",
        "custom_selected": False,
        "road_cargo_cap_kg": "",
        "road_cap_reference": "",
        "road_cap_confirmed": False,
    }
    if request.method == "GET" and sample_mode:
        # Seed only a separate sample workspace. Never substitute for submitted cargo.
        context["cargo_csv"] = DEMO_CSV
        context["sample_seed_csv"] = sample_mode == "csv"
    if request.method == "POST":
        source = request.POST.get("cargo_csv", "")
        selected_container_id = request.POST.get("container_id", "20std").strip()
        context.update({"cargo_csv": source, "selected_container_id": selected_container_id,
                        "selected_profile": _selected_profile(selected_container_id)})
        token = request.POST.get("manual_draft_token", "")
        if re.fullmatch(r"[a-f0-9]{32}", token):
            context["manual_draft_token"] = token
        custom_profile_json = request.POST.get("custom_profile_json", "")
        context["custom_profile_json"] = custom_profile_json
        context["allocation_json"] = request.POST.get("allocation_json", "")
        context["allowances_json"] = request.POST.get("allowances_json", "")
        context["custom_selected"] = selected_container_id == "custom_dry"
        context["road_cargo_cap_kg"] = request.POST.get("road_cargo_cap_kg", "")
        context["road_cap_reference"] = request.POST.get("road_cap_reference", "")
        context["road_cap_confirmed"] = request.POST.get("road_cap_confirmed") == "yes"
        try:
            shipment = _shipment_data(request.POST)
            quote = quote_fields(request.POST)
            context["quote"] = quote
            custom_profile = _custom_profile_data(request.POST, selected_container_id)
            if custom_profile is not None:
                context["selected_profile"] = custom_profile
        except (AttributeError, ValueError) as exc:
            context["error"] = str(exc)
            shipment = {field: request.POST.get(field, "") for field in SHIPMENT_FIELDS}
            custom_profile = None
        context["shipment"] = shipment
        if context.get("error"):
            response = render(request, "optimization/mvp.html", context)
            response["Cache-Control"] = "no-store"
            return response
        if not _COMPUTE_SLOT.acquire(blocking=False):
            return _busy_response()
        try:
            if _source_too_large(source):
                raise ValueError("CSV is too large. Keep uploads under 256 KiB.")
            items = parse_csv(source)
            if selected_container_id not in CONTAINERS and selected_container_id != "custom_dry":
                raise ValueError("Select one of the listed container profile examples.")
            result = _pack_source(source, selected_container_id, custom_profile, _allocation_data(request.POST), _allowances_data(request.POST), _road_cap_data(request.POST))
            result["pricing"] = estimate(result, shipment, quote)
        except CsvValidationError as exc:
            context.update({
                "cargo_csv": source,
                "validation_errors": exc.errors,
                "validation_errors_truncated": exc.truncated,
            })
        except (ValueError, TypeError) as exc:
            context.update({"cargo_csv": source, "error": str(exc)})
        else:
            inside = result["container"]["inside_mm"]
            container_volume = inside["length"] * inside["width"] * inside["height"] / 1_000_000_000
            context.update({
                "cargo_csv": source,
                "items": items,
                "result": result,
                "selected_profile": result["container"],
                "shipment": shipment,
                "container_profile_notice": result["container"].get("profile_notice", ""),
                "placed_rows": [{**item, "weight_display": _format_kg(item["weight_kg"])} for item in result["placed"]],
                "unplaced_rows": [{**item, "weight_display": _format_kg(item["weight_kg"])} for item in result["unplaced"]],
                "source_row_count": len({item["source_item_id"] for item in items}),
                "input_weight_display": _format_kg(_weight_sum(items)),
                "placed_weight_display": _format_kg(result["totals"]["placed_weight_kg"]),
                "remaining_weight_display": _format_kg(_weight_sum(result["unplaced"])),
                "container_volume_m3": container_volume,
                "nominal_volume_remaining_m3": max(0.0, container_volume - result["totals"]["placed_volume_m3"]),
                "payload_remaining_kg": max(0.0, result["road_payload"]["effective_cap_kg"] - result["totals"]["placed_weight_kg"]),
                "payload_utilization_pct": result["totals"]["placed_weight_kg"] / result["container"]["max_payload_kg"] * 100,
                "volume_utilization_pct": result["totals"]["placed_volume_m3"] / container_volume * 100,
            })
        finally:
            _COMPUTE_SLOT.release()
    response = render(request, "optimization/mvp.html", context)
    if request.method == "POST":
        response["Cache-Control"] = "no-store"
    return response


def _export_result(data):
    """Rebuild the submitted result and revalidate any manual layout before export."""
    container_id = data.get("container_id", "20std").strip()
    shipment = _shipment_data(data)
    custom = _custom_profile_data(data, container_id)
    result = _pack_source(data.get("cargo_csv", ""), container_id, custom,
                          _allocation_data(data), _allowances_data(data), _road_cap_data(data))
    result = _apply_manual_snapshot(result, data)
    result["pricing"] = estimate(result, shipment, quote_fields(data))
    result["shipment"] = shipment
    return result, shipment


@require_POST
@never_cache
def export_csv(request):
    if not _COMPUTE_SLOT.acquire(blocking=False):
        return _busy_response()
    try:
        result, shipment = _export_result(request.POST)
        output = io.StringIO(newline="")
        fields = [
            "item_id", "source_item_id", "customer_id", "name", "status", "reason",
            "floor_concentrated_load_check", "forklift_axle_load_check", "unverified_checks_notice", "special_handling_review_notice",
            "x", "y", "z", "dx", "dy", "dz",
            "planning_envelope_dx_mm", "planning_envelope_dy_mm", "planning_envelope_dz_mm", "planning_allowances_json", "customer_allocation_json",
            "length_mm", "width_mm", "height_mm", "weight_kg", "stackable",
            "orientation", "rotation_deg", "load_unit_type", "floor_only", "is_dg",
            "max_supported_load_kg", "stacking_rating_source", "supported_cargo_kg",
            "requires_temperature_control", "temperature_min_c", "temperature_max_c", "handling_source", "dg_declaration_reference",
            "un_number", "imdg_class", "packing_group", "readiness", "container_id", "container_name",
            "container_family", "container_type", "container_status", "profile_notice",
            "profile_length_mm", "profile_width_mm", "profile_height_mm", "door_width_mm",
            "door_height_mm", "payload_limit_kg", "profile_source_url", "profile_source_checked",
            "dimensions_source_kind", "dimensions_source_reference", "whole_load_cost_estimate", "cost_currency", "cost_status", *SHIPMENT_FIELDS.keys(), "hs_code", "road_cargo_cap_kg", "effective_payload_cap_kg", "road_cap_reference", "road_cap_source_status", "road_cap_notice",
        ]
        writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        profile = result["container"]
        export_profile = {
            "container_id": profile["id"], "container_name": profile["name"],
            "floor_concentrated_load_check": result["unverified_checks"]["floor_concentrated_load"],
            "forklift_axle_load_check": result["unverified_checks"]["forklift_axle_load"],
            "unverified_checks_notice": result["unverified_checks"]["notice"],
            "special_handling_review_notice": result["special_handling_review"]["notice"],
            "planning_allowances_json": json.dumps(result.get("allowances", {}), ensure_ascii=False),
            "customer_allocation_json": json.dumps(result.get("allocation", {}), ensure_ascii=False),
            # Legacy item CSV columns are intentionally blank. Charges belong
            # to the freight summary, never to individual or held cargo rows.
            "whole_load_cost_estimate": "", "cost_currency": "", "cost_status": "",
            "profile_length_mm": profile["inside_mm"]["length"],
            "profile_width_mm": profile["inside_mm"]["width"],
            "profile_height_mm": profile["inside_mm"]["height"],
            "door_width_mm": profile["door_mm"]["width"],
            "door_height_mm": profile["door_mm"]["height"],
            "payload_limit_kg": profile["max_payload_kg"],
            **_road_csv_snapshot(result),
            "profile_source_url": profile["source_url"],
            "profile_source_checked": profile["source_checked"],
            "container_family": profile.get("family", "freight_container"),
            "container_type": profile.get("type", "dry_closed_container"),
            "container_status": profile.get("status", "published_example"),
            "profile_notice": profile.get("profile_notice", ""),
            "dimensions_source_kind": profile.get("dimensions_source", {}).get("kind", ""),
            "dimensions_source_reference": profile.get("dimensions_source", {}).get("reference", ""),
        }
        for status in ("placed", "unplaced"):
            for item in result.get(status, []):
                writer.writerow(_safe_csv_row({**item, "status": status,
                                               **{f"planning_envelope_{axis}_mm": item.get("planning_envelope_mm", {}).get(axis, "") for axis in ("dx", "dy", "dz")},
                                               "readiness": result.get("readiness", "packing_preview_only"),
                                               **export_profile, **shipment}))
        response = HttpResponse(output.getvalue(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="cargo-packing.csv"'
        return response
    except (ValueError, TypeError, UnicodeError) as exc:
        return HttpResponse(str(exc), status=400, content_type="text/plain; charset=utf-8")
    finally:
        _COMPUTE_SLOT.release()


@require_POST
@never_cache
def export_json(request):
    if not _COMPUTE_SLOT.acquire(blocking=False):
        return _busy_response()
    try:
        result, _ = _export_result(request.POST)
        response = HttpResponse(json.dumps(result, indent=2), content_type="application/json; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="cargo-packing.json"'
        return response
    except (ValueError, TypeError, UnicodeError) as exc:
        return HttpResponse(str(exc), status=400, content_type="text/plain; charset=utf-8")
    finally:
        _COMPUTE_SLOT.release()


@require_POST
@never_cache
def export_quotes(request):
    if not _COMPUTE_SLOT.acquire(blocking=False):
        return _busy_response()
    try:
        result, shipment = _export_result(request.POST)
        pricing = result["pricing"]
        output = io.StringIO(newline="")
        fields = ("container_id", "placed_count", "whole_load_cost_estimate",
                  "cost_currency", "cost_status", "quote_json", "pricing_notice",
                  "pricing_reason", *SHIPMENT_FIELDS, "payload_limit_kg", "road_cargo_cap_kg", "effective_payload_cap_kg", "road_cap_reference", "road_cap_source_status", "road_cap_notice")
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        writer.writerow(_safe_csv_row({
            "container_id": result["container"]["id"],
            "placed_count": result["totals"]["placed_count"],
            "whole_load_cost_estimate": pricing["amount"],
            "cost_currency": pricing["currency"],
            "cost_status": pricing["status"],
            "quote_json": json.dumps(pricing["quote"], ensure_ascii=False),
            "pricing_notice": pricing["notice"],
            "pricing_reason": pricing["reason"],
            "payload_limit_kg": result["container"]["max_payload_kg"],
            **_road_csv_snapshot(result),
            **shipment,
        }))
        response = HttpResponse(output.getvalue(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="cargo-freight-summary.csv"'
        return response
    except (ValueError, TypeError, UnicodeError) as exc:
        return HttpResponse(str(exc), status=400, content_type="text/plain; charset=utf-8")
    finally:
        _COMPUTE_SLOT.release()


def _source_too_large(source):
    try:
        return len(source.encode("utf-8")) > MAX_CSV_BYTES
    except UnicodeEncodeError:
        return False  # parse_csv returns the safe structured Unicode validation error.


def _busy_response():
    response = HttpResponse("A packing request is already being processed. Retry shortly.", status=503, content_type="text/plain; charset=utf-8")
    response["Retry-After"] = "2"
    return response


@require_GET
def demo_csv(request):
    response = HttpResponse(CSV_TEMPLATE, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="cargo-template.csv"'
    return response


@require_GET
def healthz(request):
    return HttpResponse("ok\n", content_type="text/plain; charset=utf-8")


@require_POST
@never_cache
def marine_forecast(request):
    from django.http import JsonResponse

    if not getattr(settings, "WEATHER_FREE_API_ENABLED", False):
        response = JsonResponse({"error": {"code": "weather_disabled", "message": "The educational marine forecast is not enabled on this deployment."}}, status=503)
    else:
        try:
            latitude = request.POST.get("latitude", "")
            longitude = request.POST.get("longitude", "")
            result = get_marine_forecast(latitude, longitude)
        except TrackingError as exc:
            response = JsonResponse({"error": {"code": exc.code, "message": exc.message}}, status=exc.status)
        else:
            response = JsonResponse(result)
    response["Cache-Control"] = "no-store"
    return response


@require_POST
@never_cache
def vessel_search(request):
    from django.http import JsonResponse
    from . import vessels
    try:
        payload = vessels.search(request.POST.get('query', ''))
    except TrackingError as exc:
        return JsonResponse({'error': {'code': exc.code, 'message': exc.message}}, status=exc.status)
    return JsonResponse(payload)


@require_POST
@never_cache
def vessel_detail(request):
    from django.http import JsonResponse
    from . import vessels
    try:
        payload = vessels.detail(request.POST.get('identifier', ''))
    except TrackingError as exc:
        return JsonResponse({'error': {'code': exc.code, 'message': exc.message}}, status=exc.status)
    return JsonResponse(payload)


@require_GET
@never_cache
def vesselfinder_embed(request):
    """Opt-in, isolated official widget; never an AIS data extraction endpoint."""
    if not getattr(settings, "VESSELFINDER_EMBED_ENABLED", False):
        return HttpResponse("VesselFinder embed is disabled pending usage-scope review.", status=503)
    kind = request.GET.get("kind", "")
    identifier = request.GET.get("identifier", "")
    if kind not in ("imo", "mmsi") or not re.fullmatch(r"[0-9]{7}" if kind == "imo" else r"[0-9]{9}", identifier):
        return HttpResponse("Enter a seven-digit IMO or nine-digit MMSI.", status=400)
    track = "true" if request.GET.get("track") == "1" else "false"
    # Only the fixed enum and digits enter executable markup. Use documented widget,
    # not undocumented iframe endpoints, scraping or a server-side provider call.
    html = ('<!doctype html><html><head><meta charset="utf-8"><meta name="referrer" content="no-referrer">'
            '<title>VesselFinder third-party map</title></head><body>'
            '<p>Map by <a href="https://www.vesselfinder.com/" target="_blank" rel="noopener noreferrer">VesselFinder</a>. '
            'Coverage and position freshness are controlled by VesselFinder. Not for navigation.</p>'
            '<script>var width="100%",height="400",names=true;var ' + kind + '="' + identifier + '";var show_track=' + track + ';</script>'
            '<script src="https://www.vesselfinder.com/aismap.js"></script></body></html>')
    response = HttpResponse(html)
    response["X-Frame-Options"] = "SAMEORIGIN"
    response["Content-Security-Policy"] = "sandbox allow-scripts allow-popups"
    response["Referrer-Policy"] = "no-referrer"
    return response


def _apply_manual_snapshot(result, data):
    raw = data.get("manual_layout_json", "")
    if not raw:
        return result
    if len(raw) > 32000:
        raise ValueError("Manual layout snapshot is too large.")
    from .manual_layout import validate_manual_layout
    try:
        placements = json.loads(raw)
    except RecursionError:
        raise ValueError("Manual layout nesting is invalid.") from None
    from .allowances import validate_with_allowances
    return _with_unverified_floor_checks(validate_with_allowances(result, placements, source_items=parse_csv(data.get("cargo_csv", "")),
                                    allowances=_allowances_data(data), allocation=_allocation_data(data)))



@require_POST
@never_cache
def validate_layout(request):
    from django.http import JsonResponse
    if not _COMPUTE_SLOT.acquire(blocking=False):
        return _busy_response()
    try:
        container_id = request.POST.get("container_id", "20std").strip()
        custom = _custom_profile_data(request.POST, container_id)
        result = _pack_source(request.POST.get("cargo_csv", ""), container_id, custom, _allocation_data(request.POST), _allowances_data(request.POST), _road_cap_data(request.POST))
        if not request.POST.get("manual_layout_json"):
            raise ValueError("Provide a complete manual layout snapshot.")
        result = _apply_manual_snapshot(result, request.POST)
        result["pricing"] = estimate(result, _shipment_data(request.POST), quote_fields(request.POST))
        return JsonResponse(result)
    except (ValueError, TypeError, UnicodeError) as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    finally:
        _COMPUTE_SLOT.release()
