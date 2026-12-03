"""Deterministic, conservative MVP for packing cargo into a dry container.

Profiles are published Maersk dry-equipment examples checked 2026-10-04.
They are examples, not universal container limits; actual equipment plates
and carrier specifications govern.

This is a deterministic feasibility heuristic, not an optimizer. Inputs use
whole millimetres and weights in 0.001 kg increments. It models
rectangular cargo (including explicitly entered palletized and drum/roll
bounding boxes), straight-through door clearance, container containment,
non-overlap, payload, floor-only placement, and conservative single-item
full-footprint support with positive user-declared top-load ratings and cumulative descendant-load checks. Ratings are not independently verified or strength certification. Unknown/zero ratings cannot support cargo. Dangerous goods are held for manual compliance review. Temperature-controlled cargo is held for specialist review; no reefer, temperature compatibility or safe range is inferred.
It does not model load strength, lashing, axle/floor point loads, loading
sequence/access after placement, or cargo-specific handling constraints.
`palletized` dimensions and weight must include the entire palletized unit;
`drum_roll` is an upright axis-aligned bounding box and is never tipped or
rolled. A dangerous-goods hold is not an IMDG compliance or segregation check.
"""

from __future__ import annotations

import csv
import io
import math
import re
from itertools import product
from typing import Any, Iterable


CSV_TEMPLATE = """item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation
"""

DEMO_CSV = """item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation
BOX,Sample box,600,400,350,18,4,true,yaw
CRATE,Heavy crate,900,700,800,220,1,false,fixed
"""

CSV_HEADERS = (
    "item_id", "name", "length_mm", "width_mm", "height_mm", "weight_kg",
    "quantity", "stackable", "orientation",
)
OPTIONAL_CSV_HEADERS = (
    "load_unit_type", "floor_only", "is_dg", "un_number", "imdg_class", "packing_group", "max_supported_load_kg", "stacking_rating_source",
    "requires_temperature_control", "temperature_min_c", "temperature_max_c", "handling_source", "dg_declaration_reference",
    "hs_code", "unit_indices",
)
LOAD_UNIT_TYPES = {"carton_crate", "palletized", "drum_roll"}
MAX_CSV_BYTES = 1_000_000
MAX_ROWS = 100
MAX_UNITS = 100
MAX_ITEMS = 100
MAX_CSV_ERRORS = 20
MAX_ITEM_ID_CHARS = 64
MAX_ITEM_NAME_CHARS = 120
MAX_CANDIDATE_CHECKS_PER_PACK = 100_000
MAX_CANDIDATE_CHECKS_PER_ORIENTATION = 2_000

_PROFILE_SOURCE = "https://www.maersk.com.cn/~/media_sc9/maersk/local-information/files/africa/madagascar/overview/container-type-and-sizes/dry-equipment-specifications.pdf"
_PROFILE_NOTICE = "Published dry-equipment example; dimensions and payload vary by actual unit. The actual CSC plate and carrier specifications govern."
CONTAINERS = {
    "20std": {
        "id": "20std", "name": "20 ft standard dry (Maersk example)",
        "family": "freight_container", "type": "dry_standard", "status": "supported_packing",
        "source_url": _PROFILE_SOURCE, "source_checked": "2026-10-04",
        "profile_notice": _PROFILE_NOTICE,
        "inside_mm": {"length": 5896, "width": 2350, "height": 2393},
        "door_mm": {"width": 2350, "height": 2274}, "max_payload_kg": 28200,
    },
    "40std": {
        "id": "40std", "name": "40 ft standard dry (Maersk example)",
        "family": "freight_container", "type": "dry_standard", "status": "supported_packing",
        "source_url": _PROFILE_SOURCE, "source_checked": "2026-10-04",
        "profile_notice": _PROFILE_NOTICE,
        "inside_mm": {"length": 12032, "width": 2350, "height": 2393},
        "door_mm": {"width": 2340, "height": 2274}, "max_payload_kg": 28800,
    },
    "40hc": {
        "id": "40hc", "name": "40 ft high-cube dry (Maersk example)",
        "family": "freight_container", "type": "dry_high_cube", "status": "supported_packing",
        "source_url": _PROFILE_SOURCE, "source_checked": "2026-10-04",
        "profile_notice": _PROFILE_NOTICE,
        "inside_mm": {"length": 12032, "width": 2350, "height": 2697},
        "door_mm": {"width": 2340, "height": 2577}, "max_payload_kg": 28620,
    },
}
# Backward-compatible default export for existing callers importing CONTAINER.
CONTAINER = CONTAINERS["20std"]


def _finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a finite number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label} must be a finite number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label} must be a finite number")
    return number


class CsvValidationError(ValueError):
    """All-or-nothing manifest validation details for forms and API callers."""

    def __init__(self, errors: list[dict[str, Any]], *, truncated: bool = False):
        self.errors = errors[:MAX_CSV_ERRORS]
        self.truncated = truncated or len(errors) > MAX_CSV_ERRORS
        summary = "; ".join(
            (f"row {error['row']} " if error["row"] is not None else "")
            + f"{error['field']}: {error['message']}"
            for error in self.errors[:3]
        )
        omitted = " (further errors omitted)" if self.truncated else ""
        super().__init__(f"CSV validation found {len(self.errors)} error(s): {summary}{omitted}")


def _parse_flag(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"true", "yes", "1"}:
        return True
    if normalized in {"false", "no", "0"}:
        return False
    raise ValueError("must be true/false, yes/no, or 1/0")


def _hs_code(value: Any) -> str:
    """Validate a user declaration's format, not the goods' classification."""
    if isinstance(value, str):
        code = value.strip()
        if not code or re.fullmatch(r"[0-9]{6}", code):
            return code
    raise ValueError("must be blank or exactly six ASCII digits as text (keep leading zeros)")


def parse_csv(text: str) -> list[dict[str, Any]]:
    """Validate the documented CSV and expand quantities to individual units."""
    if not isinstance(text, str):
        raise CsvValidationError([{"row": None, "field": "csv", "message": "input must be text"}])
    try:
        encoded_size = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        raise CsvValidationError([{"row": None, "field": "csv", "message": "input contains invalid Unicode"}]) from None
    if encoded_size > MAX_CSV_BYTES:
        raise CsvValidationError([{"row": None, "field": "csv", "message": f"exceeds the {MAX_CSV_BYTES}-byte input limit"}])
    errors: list[dict[str, Any]] = []
    truncated = False

    def add_error(row: int | None, field: str, message: str) -> None:
        nonlocal truncated
        if len(errors) < MAX_CSV_ERRORS:
            errors.append({"row": row, "field": field, "message": message})
        else:
            truncated = True

    try:
        reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
        headers = reader.fieldnames
        if headers is None:
            add_error(None, "header", "a header row is required")
            raise CsvValidationError(errors)
        if headers and headers[0].startswith("\ufeff"):
            headers[0] = headers[0].lstrip("\ufeff")
            reader.fieldnames = headers
        seen_headers: set[str] = set()
        for header in headers:
            if header in seen_headers:
                add_error(None, header or "header", f"duplicate column {header!r}")
            seen_headers.add(header)
        allowed_headers = set(CSV_HEADERS) | set(OPTIONAL_CSV_HEADERS)
        missing = [header for header in CSV_HEADERS if header not in headers]
        extra = [header for header in headers if header not in allowed_headers]
        for header in missing:
            add_error(None, header, "required column is missing")
        for header in extra:
            add_error(None, header, "unexpected column")
        if errors:
            raise CsvValidationError(errors, truncated=truncated)
        expanded: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        source_rows = 0
        for row in reader:
            source_rows += 1
            if source_rows > MAX_ROWS:
                add_error(reader.line_num, "rows", f"exceeds the {MAX_ROWS}-row limit")
                break
            row_number = reader.line_num or None
            if None in row:
                add_error(row_number, "columns", "too many columns")
            source_id = (row.get("item_id") or "").strip()
            raw_indices = (row.get("unit_indices") or "").strip()
            # The remaining-cargo CSV protects IDs from spreadsheet formula evaluation.
            # Decode one escape only in rows with explicit unit indices.
            if raw_indices and source_id.startswith("'") and source_id[1:2] in ("'", "=", "+", "-", "@"):
                source_id = source_id[1:]
            name = (row.get("name") or "").strip()
            if not source_id:
                add_error(row_number, "item_id", "required value is blank")
            elif len(source_id) > MAX_ITEM_ID_CHARS:
                add_error(row_number, "item_id", f"must be at most {MAX_ITEM_ID_CHARS} characters")
            elif source_id in seen_ids:
                add_error(row_number, "item_id", f"duplicate value {source_id!r}")
            else:
                seen_ids.add(source_id)
            if not name:
                add_error(row_number, "name", "required value is blank")
            elif len(name) > MAX_ITEM_NAME_CHARS:
                add_error(row_number, "name", f"must be at most {MAX_ITEM_NAME_CHARS} characters")
            for field in CSV_HEADERS[2:]:
                if field not in row or row[field] is None or not row[field].strip():
                    add_error(row_number, field, "required value is blank")
            dimensions = {}
            for field in ("length_mm", "width_mm", "height_mm"):
                raw = row.get(field) or ""
                if raw.strip():
                    try:
                        value = _finite_number(raw.strip(), field)
                        if value < 1 or not value.is_integer():
                            raise ValueError("must be a whole number of millimetres (at least 1)")
                        dimensions[field] = value
                    except ValueError as exc:
                        add_error(row_number, field, str(exc))
            weight = None
            try:
                weight = _finite_number(row.get("weight_kg") or "", "weight_kg")
                if weight < 0:
                    raise ValueError("cannot be negative")
                if weight != round(weight, 3):
                    raise ValueError("must use increments of 0.001 kg")
            except ValueError as exc:
                if row.get("weight_kg") and row["weight_kg"].strip():
                    add_error(row_number, "weight_kg", str(exc))
                weight = None
            quantity = None
            raw_quantity = row.get("quantity") or ""
            if raw_quantity.strip():
                quantity_text = raw_quantity.strip()
                if not re.fullmatch(r"[0-9]+", quantity_text):
                    add_error(row_number, "quantity", "must be a positive integer")
                else:
                    quantity_text = quantity_text.lstrip("0") or "0"
                    if len(quantity_text) > len(str(MAX_UNITS)):
                        add_error(row_number, "quantity", f"expanded manifest exceeds the {MAX_UNITS}-unit limit")
                    else:
                        quantity = int(quantity_text)
                        if quantity <= 0:
                            add_error(row_number, "quantity", "must be a positive integer")
                        elif len(expanded) + quantity > MAX_UNITS:
                            add_error(row_number, "quantity", f"expanded manifest exceeds the {MAX_UNITS}-unit limit")
                            quantity = None
            stackable = None
            if row.get("stackable") and row["stackable"].strip():
                try:
                    stackable = _parse_flag(row["stackable"])
                except ValueError as exc:
                    add_error(row_number, "stackable", str(exc))
            orientation = (row.get("orientation") or "").strip().lower()
            if orientation and orientation not in {"fixed", "yaw"}:
                add_error(row_number, "orientation", "must be fixed or yaw")
            load_unit_type = "carton_crate"
            if "load_unit_type" in headers:
                load_unit_type = (row.get("load_unit_type") or "").strip().lower()
                if load_unit_type not in LOAD_UNIT_TYPES:
                    add_error(row_number, "load_unit_type", "must be carton_crate, palletized, or drum_roll")
            optional_flags = {}
            for field in ("floor_only", "is_dg"):
                if field not in headers:
                    optional_flags[field] = False
                elif not (row.get(field) or "").strip():
                    add_error(row_number, field, "required value is blank when this column is present")
                else:
                    try:
                        optional_flags[field] = _parse_flag(row[field])
                    except ValueError as exc:
                        add_error(row_number, field, str(exc))
            top_load = None
            if (row.get("max_supported_load_kg") or "").strip():
                try:
                    top_load = _top_load(row["max_supported_load_kg"])
                except ValueError as exc:
                    add_error(row_number, "max_supported_load_kg", str(exc))
            rating_source = (row.get("stacking_rating_source") or "").strip()
            if len(rating_source) > 200 or (top_load is not None and top_load > 0 and not rating_source):
                add_error(row_number, "stacking_rating_source", "positive rating requires a source, at most 200 characters")
            hs_code = ""
            try:
                hs_code = _hs_code(row.get("hs_code") or "")
            except ValueError as exc:
                add_error(row_number, "hs_code", str(exc))
            dg_metadata = {}
            for field, limit in (("un_number", 16), ("imdg_class", 16), ("packing_group", 16)):
                value = (row.get(field) or "").strip()
                if len(value) > limit:
                    add_error(row_number, field, f"must be at most {limit} characters")
                dg_metadata[field] = value
                if value and optional_flags.get("is_dg") is False:
                    add_error(row_number, field, "classification metadata requires is_dg=true")
            temp_flag = False
            if 'requires_temperature_control' in headers:
                try:
                    temp_flag = _parse_flag(row.get('requires_temperature_control') or '')
                except ValueError as exc:
                    add_error(row_number, 'requires_temperature_control', str(exc))
            try:
                special = _special_handling({**row, 'requires_temperature_control': temp_flag,
                                             'is_dg': optional_flags.get('is_dg', False)})
            except ValueError as exc:
                add_error(row_number, 'special_handling', str(exc))
                special = {}
            valid = bool(source_id and name and dimensions.keys() >= {"length_mm", "width_mm", "height_mm"}
                         and weight is not None and quantity and stackable is not None
                         and orientation in {"fixed", "yaw"} and load_unit_type in LOAD_UNIT_TYPES
                         and all(field in optional_flags for field in ("floor_only", "is_dg"))
                         and not any(len(value) > 16 for value in dg_metadata.values()))
            if not valid:
                continue
            unit_indices = range(1, quantity + 1)
            if raw_indices:
                parts = raw_indices.split("|", MAX_UNITS)
                if len(parts) != quantity or any(not re.fullmatch(r"[1-9][0-9]{0,2}", part) for part in parts):
                    add_error(row_number, "unit_indices", "use one positive original unit number per unit, separated by |")
                    continue
                unit_indices = [int(part) for part in parts]
                if len(set(unit_indices)) != quantity or max(unit_indices) > MAX_UNITS:
                    add_error(row_number, "unit_indices", f"must be unique numbers from 1 to {MAX_UNITS}")
                    continue
            for unit_index in unit_indices:
                expanded.append({
                    "item_id": f"{source_id}-{unit_index:03d}",
                    "source_item_id": source_id,
                    "name": name,
                    **dimensions,
                    "weight_kg": weight,
                    "stackable": stackable,
                    "max_supported_load_kg": top_load,
                    "stacking_rating_source": rating_source,
                    "orientation": orientation,
                    "load_unit_type": load_unit_type,
                    "floor_only": optional_flags["floor_only"],
                    "is_dg": optional_flags["is_dg"],
                    **({"hs_code": hs_code} if hs_code else {}),
                    **dg_metadata,
                    **special,
                })
        if truncated or errors:
            raise CsvValidationError(errors, truncated=truncated)
        if not expanded:
            raise CsvValidationError([{"row": None, "field": "rows", "message": "at least one cargo item is required"}])
        return expanded
    except csv.Error as exc:
        add_error(reader.line_num or None, "csv", f"invalid CSV syntax: {exc}")
        raise CsvValidationError(errors, truncated=truncated) from exc


def _special_handling(item):
    flag = item.get('requires_temperature_control', False)
    if not isinstance(flag, bool):
        raise ValueError('requires_temperature_control must be boolean')
    result = {'requires_temperature_control': flag}
    for key in ('temperature_min_c', 'temperature_max_c'):
        raw = item.get(key)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            result[key] = None
        else:
            if not flag:
                raise ValueError(f'{key} requires requires_temperature_control=true')
            result[key] = _finite_number(raw, key)
    low, high = result['temperature_min_c'], result['temperature_max_c']
    if low is not None and high is not None and low > high:
        raise ValueError('temperature_min_c must not exceed temperature_max_c')
    for key in ('handling_source', 'dg_declaration_reference'):
        value = item.get(key, '')
        if not isinstance(value, str) or len(value.strip()) > 200:
            raise ValueError(f'{key} must be text up to 200 characters')
        result[key] = value.strip()
    if result['dg_declaration_reference'] and not item.get('is_dg', False):
        raise ValueError('dg_declaration_reference requires is_dg=true')
    return result


def _hold_summary(unplaced):
    """Exclusive hold-reason counts: DG takes priority for dual-flagged units."""
    dg = sum(p.get('reason') == 'manual_compliance_hold' for p in unplaced)
    temperature = sum(p.get('reason') == 'temperature_control_manual_hold' for p in unplaced)
    return {'readiness': 'manual_compliance_hold' if dg or temperature else 'packing_preview_only',
            'manual_compliance_hold_count': dg,
            'temperature_control_manual_hold_count': temperature,
            'manual_review_hold_count': dg + temperature}


def _top_load(value):
    """Declared uniformly supported gross load above a unit, not its own mass."""
    if value is None or value == '':
        return None
    number = _finite_number(value, 'max_supported_load_kg')
    if not 0 <= number <= 1_000_000 or number != round(number, 3):
        raise ValueError('max_supported_load_kg must be 0..1000000 kg at 0.001 kg precision, or blank/unknown')
    return number


def _validate_items(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(items, (str, bytes, dict)):
        raise ValueError("items must be an iterable of item objects")
    try:
        result = list(items)
    except TypeError as exc:
        raise ValueError("items must be an iterable of item objects") from exc
    if len(result) > MAX_ITEMS:
        raise ValueError(f"items exceeds the {MAX_ITEMS}-unit limit")
    if not result:
        raise ValueError("at least one cargo item is required")
    ids: set[str] = set()
    normalized = []
    required = ("item_id", "name", "length_mm", "width_mm", "height_mm", "weight_kg", "stackable", "orientation")
    for index, item in enumerate(result, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"item {index}: expected an object")
        missing = [key for key in required if key not in item]
        if missing:
            raise ValueError(f"item {index}: missing {', '.join(missing)}")
        item_id, name = str(item["item_id"]).strip(), str(item["name"]).strip()
        if not item_id or not name:
            raise ValueError(f"item {index}: item_id and name are required")
        if item_id in ids:
            raise ValueError(f"duplicate item_id {item_id!r}")
        ids.add(item_id)
        data: dict[str, Any] = {"item_id": item_id, "name": name}
        for field in ("length_mm", "width_mm", "height_mm"):
            number = _finite_number(item[field], f"item {item_id} {field}")
            if number < 1 or not number.is_integer():
                raise ValueError(f"item {item_id}: {field} must be a whole number of millimetres (at least 1)")
            data[field] = number
        weight = _finite_number(item["weight_kg"], f"item {item_id} weight_kg")
        if weight < 0:
            raise ValueError(f"item {item_id}: weight_kg cannot be negative")
        if weight != round(weight, 3):
            raise ValueError(f"item {item_id}: weight_kg must use increments of 0.001 kg")
        if not isinstance(item["stackable"], bool):
            raise ValueError(f"item {item_id}: stackable must be boolean")
        orientation = item["orientation"]
        if not isinstance(orientation, str):
            raise ValueError(f"item {item_id}: orientation must be fixed or yaw")
        if orientation not in {"fixed", "yaw"}:
            raise ValueError(f"item {item_id}: orientation must be fixed or yaw")
        data.update(weight_kg=weight, stackable=item["stackable"], orientation=orientation,
                    max_supported_load_kg=_top_load(item.get("max_supported_load_kg")))
        rating_source = item.get('stacking_rating_source', '')
        if not isinstance(rating_source, str) or len(rating_source.strip()) > 200:
            raise ValueError('stacking_rating_source must be text up to 200 characters')
        if (data['max_supported_load_kg'] or 0) > 0 and not rating_source.strip():
            raise ValueError('positive max_supported_load_kg requires stacking_rating_source')
        data['stacking_rating_source'] = rating_source.strip()
        load_unit_type = item.get("load_unit_type", "carton_crate")
        if not isinstance(load_unit_type, str) or load_unit_type not in LOAD_UNIT_TYPES:
            raise ValueError(f"item {item_id}: load_unit_type must be carton_crate, palletized, or drum_roll")
        data["load_unit_type"] = load_unit_type
        for field in ("floor_only", "is_dg"):
            flag = item.get(field, False)
            if not isinstance(flag, bool):
                raise ValueError(f"item {item_id}: {field} must be boolean")
            data[field] = flag
        for field in ("un_number", "imdg_class", "packing_group"):
            value = item.get(field, "")
            if value is None:
                value = ""
            if not isinstance(value, str) or len(value.strip()) > 16:
                raise ValueError(f"item {item_id}: {field} must be text of at most 16 characters")
            data[field] = value.strip()
            if data[field] and not data["is_dg"]:
                raise ValueError(f"item {item_id}: {field} requires is_dg=true")
        try:
            hs_code = _hs_code(item.get("hs_code", ""))
        except ValueError as exc:
            raise ValueError(f"item {item_id}: hs_code {exc}") from exc
        if hs_code:
            data["hs_code"] = hs_code
        data.update(_special_handling({**item, "is_dg": data["is_dg"]}))
        if "source_item_id" in item:
            data["source_item_id"] = str(item["source_item_id"])
        normalized.append(data)
    return normalized


def _overlap(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return (
        a["x"] < b["x"] + b["dx"] and b["x"] < a["x"] + a["dx"]
        and a["y"] < b["y"] + b["dy"] and b["y"] < a["y"] + a["dy"]
        and a["z"] < b["z"] + b["dz"] and b["z"] < a["z"] + a["dz"]
    )


def _orientations(item: dict[str, Any]) -> list[tuple[float, float, str]]:
    fixed = (item["length_mm"], item["width_mm"], "fixed")
    if item["orientation"] == "yaw" and item["length_mm"] != item["width_mm"]:
        return [fixed, (item["width_mm"], item["length_mm"], "yaw")]
    return [fixed]


def _resolve_container(container_id: str) -> dict[str, Any]:
    if not isinstance(container_id, str) or container_id not in CONTAINERS:
        choices = ", ".join(CONTAINERS)
        raise ValueError(f"unsupported container_id; choose one of: {choices}")
    return CONTAINERS[container_id]


def _custom_container(profile: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(profile, dict):
        raise ValueError("custom_profile must be an object")
    if any(not isinstance(key, str) for key in profile):
        raise ValueError("custom_profile keys must be text")
    allowed = {"name", "inside_mm", "door_mm", "max_payload_kg", "dimensions_source"}
    extra = set(profile) - allowed
    missing = allowed - set(profile)
    if extra or missing:
        raise ValueError(f"custom_profile keys invalid; missing={sorted(missing)}, unexpected={sorted(extra)}")
    name = profile["name"]
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > MAX_ITEM_NAME_CHARS:
        raise ValueError(f"custom_profile name must be nonblank and at most {MAX_ITEM_NAME_CHARS} characters")
    source = profile["dimensions_source"]
    source_keys = {"kind", "reference"}
    if not isinstance(source, dict) or any(not isinstance(key, str) for key in source) or set(source) != source_keys:
        raise ValueError("dimensions_source must contain exactly kind and reference")
    kind, reference = source["kind"], source["reference"]
    if not isinstance(kind, str) or kind not in {"user_measurement", "equipment_plate", "carrier_document"}:
        raise ValueError("dimensions_source.kind must be user_measurement, equipment_plate, or carrier_document")
    if not isinstance(reference, str) or not reference.strip() or len(reference.strip()) > 240:
        raise ValueError("dimensions_source.reference must be nonblank text of at most 240 characters")

    def dimensions(value: Any, keys: set[str], label: str) -> dict[str, int]:
        if not isinstance(value, dict) or set(value) != keys:
            raise ValueError(f"custom_profile.{label} must contain exactly {', '.join(sorted(keys))}")
        parsed = {}
        for key, raw in value.items():
            number = _finite_number(raw, f"custom_profile.{label}.{key}")
            if number < 1 or not number.is_integer() or number > 100_000:
                raise ValueError(f"custom_profile.{label}.{key} must be a whole millimetre value from 1 to 100000")
            parsed[key] = int(number)
        return parsed

    inside = dimensions(profile["inside_mm"], {"length", "width", "height"}, "inside_mm")
    door = dimensions(profile["door_mm"], {"width", "height"}, "door_mm")
    if door["width"] > inside["width"] or door["height"] > inside["height"]:
        raise ValueError("custom_profile door dimensions cannot exceed inside width or height")
    payload = _finite_number(profile["max_payload_kg"], "custom_profile.max_payload_kg")
    if not 0 < payload <= 1_000_000 or payload != round(payload, 3):
        raise ValueError("custom_profile.max_payload_kg must be positive, at most 1000000 kg, at 0.001 kg precision")
    return {
        "id": "custom_dry", "name": name.strip(), "family": "freight_container",
        "type": "other_dry_closed_box", "status": "unverified_measured",
        "source_checked": None, "source_url": None,
        "dimensions_source": {"kind": kind, "reference": reference.strip()},
        "profile_notice": "User-supplied dry closed-box dimensions and payload; unverified. Actual equipment plate and carrier specifications govern. Solver dimensional limits are capped at 100000 mm and 1000000 kg.",
        "inside_mm": inside, "door_mm": door, "max_payload_kg": payload,
    }


def _fits_door_and_container(item: dict[str, Any], container: dict[str, Any]) -> bool:
    return any(
        orientation[1] <= container["door_mm"]["width"]
        and item["height_mm"] <= container["door_mm"]["height"]
        and orientation[0] <= container["inside_mm"]["length"]
        and orientation[1] <= container["inside_mm"]["width"]
        and item["height_mm"] <= container["inside_mm"]["height"]
        for orientation in _orientations(item)
    )


def _dimension_failures(item: dict[str, Any], container: dict[str, Any],
                        reserved_inside: dict[str, int] | None = None) -> list[dict[str, Any]]:
    """List the failed modeled checks for each allowed orientation; no path guarantee."""
    attempts = []
    for length, width, rotation in _orientations(item):
        height = item["height_mm"]
        checks = (("Door width", width, container["door_mm"]["width"]),
                  ("Door height", height, container["door_mm"]["height"]),
                  ("Inside length", length, container["inside_mm"]["length"]),
                  ("Inside width", width, container["inside_mm"]["width"]),
                  ("Inside height", height, container["inside_mm"]["height"]))
        if reserved_inside is not None:
            checks += tuple((f"Reserved bay {dim}", size, reserved_inside[dim])
                            for dim, size in (("length", length), ("width", width), ("height", height))
                            if reserved_inside[dim] < container["inside_mm"][dim])
        attempts.append({"orientation": "90° yaw" if rotation == "yaw" else "As entered",
                         "blockers": [f"{label}: needs {size:g} mm, limit {limit:g} mm"
                                      for label, size, limit in checks if size > limit]})
    return attempts


def _stacking_violation(placed, *, loads_out=None):
    """Shared bounded single-support tree check; returns (code, message, IDs) or None.

    Every base carries the entire mass of every descendant (including siblings).
    Missing/zero declared capacity forbids using a unit as support, even for a
    zero-mass child. Ratings are user declarations, not engineering verification.
    """
    parents = {}
    by_id = {p['item_id']: p for p in placed}
    for cargo in placed:
        if cargo['z'] == 0:
            continue
        supports = [base for base in placed
                    if base['item_id'] != cargo['item_id'] and base['stackable']
                    and base['z'] + base['dz'] == cargo['z']
                    and base['x'] <= cargo['x'] and cargo['x'] + cargo['dx'] <= base['x'] + base['dx']
                    and base['y'] <= cargo['y'] and cargo['y'] + cargo['dy'] <= base['y'] + base['dy']]
        if len(supports) != 1:
            return ('unsupported', 'Raised cargo needs one grounded full-footprint support chain.', [cargo['item_id']])
        base = supports[0]
        capacity = base.get('max_supported_load_kg')
        if capacity is None or capacity <= 0:
            return ('unknown_support_capacity', 'Supporting cargo requires a positive declared top-load rating.', [base['item_id'], cargo['item_id']])
        parents[cargo['item_id']] = base['item_id']
    loads = {ident: 0 for ident in by_id}
    # Highest-first propagation adds own mass plus all descendants to its parent.
    for cargo in sorted(placed, key=lambda p: (-p['z'], p['item_id'])):
        ident = cargo['item_id']
        if ident in parents:
            parent = parents[ident]
            loads[parent] += int(round(cargo['weight_kg'] * 1000)) + loads[ident]
            capacity = int(round(by_id[parent]['max_supported_load_kg'] * 1000))
            if loads[parent] > capacity:
                return ('support_load_limit', 'Cumulative supported cargo exceeds the declared top-load rating.', [parent])
    if loads_out is not None:
        loads_out.update({ident: grams / 1000 for ident, grams in loads.items()})
    return None


def _annotate_supported_loads(placed):
    loads = {}
    violation = _stacking_violation(placed, loads_out=loads)
    if violation:
        raise ValueError(violation[1])
    for cargo in placed:
        cargo['supported_cargo_kg'] = loads[cargo['item_id']]


def _candidate(item: dict[str, Any], placed: list[dict[str, Any]], budget: list[int],
               container: dict[str, Any], *,
               observed_support_blocker: dict[str, str] | None = None
               ) -> tuple[dict[str, Any] | None, str | None]:
    local_limit_hit = False
    inner = container["inside_mm"]
    door = container["door_mm"]
    for dx, dy, direction in _orientations(item):
        examined = 0
        dz = item["height_mm"]
        # Every cargo orientation travels upright and straight through the door.
        if dy > door["width"] or dz > door["height"]:
            continue
        if dx > inner["length"] or dy > inner["width"] or dz > inner["height"]:
            continue
        supports = [None] if item["floor_only"] else [None] + [p for p in placed if p["stackable"] and (p.get("max_supported_load_kg") or 0) > 0]
        for support in supports:
            z = 0.0 if support is None else support["z"] + support["dz"]
            if z + dz > inner["height"]:
                continue
            if support is not None and not (
                support["x"] <= support["x"] + support["dx"] - dx
                and support["y"] <= support["y"] + support["dy"] - dy
            ):
                continue
            xs = {0.0}
            ys = {0.0}
            for p in placed:
                xs.add(p["x"] + p["dx"])
                ys.add(p["y"] + p["dy"])
            if support is not None:
                xs.add(support["x"])
                ys.add(support["y"])
            for x, y in product(sorted(xs), sorted(ys)):
                if examined == MAX_CANDIDATE_CHECKS_PER_ORIENTATION:
                    local_limit_hit = True
                    break
                if budget[0] <= 0:
                    return None, "search_budget_exhausted"
                budget[0] -= 1
                examined += 1
                if x + dx > inner["length"] or y + dy > inner["width"]:
                    continue
                if support is not None and not (
                    support["x"] <= x and x + dx <= support["x"] + support["dx"]
                    and support["y"] <= y and y + dy <= support["y"] + support["dy"]
                ):
                    continue
                position = {"x": x, "y": y, "z": z, "dx": dx, "dy": dy, "dz": dz}
                if any(_overlap(position, p) for p in placed):
                    continue
                if support is not None:
                    violation = _stacking_violation(placed + [{**item, **position}])
                    if violation:
                        code, _, item_ids = violation
                        if code == "support_load_limit" and observed_support_blocker is not None and not observed_support_blocker:
                            support_item_id = item_ids[0]
                            observed_support_blocker.update(
                                code=code, support_item_id=support_item_id,
                                message=f"A tested stacked position exceeded the declared cumulative top-load rating of {support_item_id}. This does not rule out other layouts.",
                            )
                        continue
                return {**position, "orientation": direction}, None
            else:
                continue
            # Only this orientation is capped; try the next allowed orientation.
            break
    return None, "orientation_search_limit" if local_limit_hit else None


def _mass_distribution(placed: list[dict[str, Any]], container: dict[str, Any]) -> dict[str, Any]:
    """Estimate cargo-only centroid from placed gross weights and box centres.

    Each load unit is assumed to have uniform mass distribution. Equipment tare,
    actual internal centres of mass and forces during transport are not modeled.
    Integer gram / half-millimetre moments avoid introducing an unweighted or
    cumulative floating-point centroid. This diagnostic does not change packing.
    """
    inside = container["inside_mm"]
    sizes = dict(x=inside["length"], y=inside["width"], z=inside["height"])
    midpoint = {axis: size / 2 for axis, size in sizes.items()}
    masses = [int(round(p["weight_kg"] * 1000)) for p in placed]
    total_grams = sum(masses)
    center = None
    if total_grams:
        center = {
            axis: sum(mass * (2 * int(p[axis]) + int(p[extent]))
                      for mass, p in zip(masses, placed)) / (2 * total_grams)
            for axis, extent in (("x", "dx"), ("y", "dy"), ("z", "dz"))
        }
    return {
        "status": "estimated" if total_grams else "undefined_zero_placed_mass",
        "basis": "placed_cargo_only_uniform_mass_per_load_unit",
        "coordinate_frame": "Same container-corner origin and axes as placements; x=length, y=width, z=height above floor.",
        "coordinate_bounds_mm": {axis: {"min": 0, "max": size} for axis, size in sizes.items()},
        "placed_mass_kg": total_grams / 1000,
        "zero_mass_unit_count": sum(mass == 0 for mass in masses),
        "center_mm": center,
        "container_midpoint_mm": midpoint,
        "offset_from_midpoint_mm": ({axis: center[axis] - midpoint[axis] for axis in sizes}
                                    if center is not None else None),
        "center_fraction": ({axis: center[axis] / sizes[axis] for axis in sizes}
                            if center is not None else None),
        "notice": "Cargo-only estimate assuming each entered gross load-unit mass is uniformly distributed. Not a stability, axle-load, floor-load, securing or transport-safety approval. Container tare is excluded; zero-mass units contribute no weight. No centre is reported when placed mass is zero.",
    }


def pack_items(items: Iterable[dict[str, Any]], container_id: str = "20std", *,
               custom_profile: dict[str, Any] | None = None,
               _candidate_budget: list[int] | None = None,
               _item_order: str = "volume",
               _volume_capacity_mm3: int | None = None,
               _payload_capacity_grams: int | None = None,
               _measured_volume_mm3: dict[str, int] | None = None) -> dict[str, Any]:
    """Pack eligible units for one selected dry container profile.

    Dangerous-goods units are retained as manual-compliance holds and never
    positioned. All other placements are only a geometric feasibility preview.
    """
    if container_id == "custom_dry":
        if custom_profile is None:
            raise ValueError("custom_profile is required when container_id='custom_dry'")
        container = _custom_container(custom_profile)
    else:
        if custom_profile is not None:
            raise ValueError("custom_profile may only be supplied with container_id='custom_dry'")
        container = _resolve_container(container_id)
    normalized = _validate_items(items)
    if _item_order not in {"volume", "footprint"}:
        raise ValueError("Unknown packing order")
    normalized.sort(key=lambda item: (
        -(item["length_mm"] * item["width_mm"]) if _item_order == "footprint" else 0,
        -(item["length_mm"] * item["width_mm"] * item["height_mm"]),
        -item["weight_kg"], item["item_id"],
    ))
    placed: list[dict[str, Any]] = []
    unplaced: list[dict[str, Any]] = []
    payload_grams = 0
    volume_mm3 = 0
    max_payload_grams = int(round(container["max_payload_kg"] * 1000))
    if _candidate_budget is not None and (
            not isinstance(_candidate_budget, list) or len(_candidate_budget) != 1
            or type(_candidate_budget[0]) is not int
            or not 0 <= _candidate_budget[0] <= MAX_CANDIDATE_CHECKS_PER_PACK):
        raise ValueError('Internal shared candidate budget must be a bounded single integer counter')
    candidate_budget = _candidate_budget if _candidate_budget is not None else [MAX_CANDIDATE_CHECKS_PER_PACK]
    search_exhausted = False
    for item in normalized:
        if item["is_dg"]:
            unplaced.append({**item, "reason": "manual_compliance_hold"})
            continue
        if item['requires_temperature_control']:
            unplaced.append({**item, 'reason': 'temperature_control_manual_hold'})
            continue
        # Reject an overweight item before converting kg to integer grams;
        # very large but finite values can overflow Python's float-to-int path.
        if item["weight_kg"] > container["max_payload_kg"]:
            unplaced.append({**item, "reason": "payload_limit"})
            continue
        item_grams = int(round(item["weight_kg"] * 1000))
        if payload_grams + item_grams > max_payload_grams:
            unplaced.append({**item, "reason": "payload_limit"})
            continue
        if not _fits_door_and_container(item, container):
            unplaced.append({**item, "reason": "door_or_container_dimensions",
                             "dimension_failures": _dimension_failures(item, container)})
            continue
        if _payload_capacity_grams is not None and payload_grams + item_grams > _payload_capacity_grams:
            unplaced.append({**item, "reason": "adjusted_payload_limit"})
            continue
        item_mm3 = (_measured_volume_mm3[item["item_id"]] if _measured_volume_mm3 is not None
                    else item["length_mm"] * item["width_mm"] * item["height_mm"])
        if _volume_capacity_mm3 is not None and volume_mm3 + item_mm3 > _volume_capacity_mm3:
            unplaced.append({**item, "reason": "adjusted_volume_limit"})
            continue
        if search_exhausted:
            unplaced.append({**item, "reason": "search_budget_exhausted"})
            continue
        support_blocker: dict[str, str] = {}
        position, limit_reason = _candidate(item, placed, candidate_budget, container,
                                            observed_support_blocker=support_blocker)
        rejected = {**item, **({"observed_support_blocker": support_blocker} if support_blocker else {})}
        if limit_reason == "search_budget_exhausted":
            search_exhausted = True
            unplaced.append({**rejected, "reason": "search_budget_exhausted"})
            continue
        if position is None:
            reason = limit_reason or ("floor_only_no_floor_space" if item["floor_only"]
                                      else "no_feasible_space_found_by_heuristic")
            unplaced.append({**rejected, "reason": reason})
            continue
        placed.append({**item, **position, "rotation_deg": 90 if position["orientation"] == "yaw" else 0})
        payload_grams += item_grams
        volume_mm3 += item_mm3
    _annotate_supported_loads(placed)
    hold_summary = _hold_summary(unplaced)
    total_volume = sum(p["dx"] * p["dy"] * p["dz"] for p in placed) / 1_000_000_000
    return {
        "container": {**container, "inside_mm": dict(container["inside_mm"]), "door_mm": dict(container["door_mm"])},
        "placed": placed,
        "unplaced": unplaced,
        "mass_distribution": _mass_distribution(placed, container),
        "readiness": hold_summary["readiness"],
        "totals": {
            "input_count": len(normalized),
            "placed_count": len(placed),
            "unplaced_count": len(unplaced),
            **{k: v for k, v in hold_summary.items() if k != "readiness"},
            "placed_weight_kg": payload_grams / 1000,
            "placed_volume_m3": total_volume,
        },
    }
