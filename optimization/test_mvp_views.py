import csv
import io
import json

from django.test import SimpleTestCase
from django.urls import reverse
from unittest.mock import patch

from . import mvp_views
from .packing import DEMO_CSV
from .tracking import TrackingError


class CargoMvpViewTests(SimpleTestCase):
    def test_home_is_available_without_project_database(self):
        response = self.client.get(reverse("upload"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Cargo Fit Planner")
        self.assertContains(response, "CSV template")
        self.assertContains(response, "Load sample cargo")
        self.assertContains(response, "Paste Excel rows")
        self.assertContains(response, "Dimension entry unit")
        self.assertContains(response, "20 ft standard dry")
        self.assertContains(response, "40 ft high-cube dry")
        self.assertContains(response, "Custom measured dry closed box")
        self.assertContains(response, "Browse equipment reference")
        self.assertContains(response, "Selected container preview")
        self.assertContains(response, "HS code (6 digits, optional)")
        self.assertContains(response, "Shipment reference")
        self.assertContains(response, "Dangerous goods")
        self.assertContains(response, "Floor only")
        self.assertContains(response, 'id="cargo-editor"')
        self.assertContains(response, 'id="csv-editor"')
        self.assertContains(response, 'id="load-demo-csv"')
        self.assertContains(response, "Optional vessel and marine conditions")
        self.assertContains(response, "AIS status: unconfigured")
        self.assertNotContains(response, 'id="vessel-search-form"')
        self.assertContains(response, 'id="ship-directory-form"')
        self.assertContains(response, 'id="external-vessel-form"')
        self.assertContains(response, "The selected profile drawing appears when its dimensions are available.")

    def test_samples_use_isolated_noopener_workspaces(self):
        url = reverse("upload")
        normal = self.client.get(url)
        for mode, link_id in [("rows", "load-demo"), ("csv", "load-demo-csv")]:
            sample_url = f"{url}?sample={mode}"
            self.assertContains(normal, f'id="{link_id}" href="{sample_url}" target="_blank" rel="noopener noreferrer"')
            sample = self.client.get(sample_url)
            self.assertEqual(sample.context["cargo_csv"], DEMO_CSV)
            self.assertContains(sample, 'id="sample-workspace"')
            self.assertContains(sample, f'action="{sample_url}"')
            self.assertNotContains(sample, "cargo-fit-single-draft-v1")
            self.assertEqual(sample.context["sample_seed_csv"], mode == "csv")
            packed = self.client.post(sample_url, {"cargo_csv": DEMO_CSV})
            self.assertContains(packed, 'id="submitted-result"')
            self.assertEqual(packed.context["cargo_csv"], DEMO_CSV)
        self.assertIsNone(normal.context.get("cargo_csv"))
        self.assertIsNone(self.client.get(f"{url}?sample=unknown").context.get("cargo_csv"))

    def test_sample_query_never_replaces_posted_cargo_or_seeds_on_validation_errors(self):
        url = reverse("upload")
        sample_url = f"{url}?sample=rows"
        header = DEMO_CSV.splitlines()[0]
        valid = f"{header}\nMY-BOX,My cargo,300,250,200,10,1,false,fixed\n"
        invalid = valid.replace("300,250", "0,250")
        for endpoint in [url, sample_url]:
            result = self.client.post(endpoint, {"cargo_csv": valid})
            self.assertContains(result, 'id="submitted-result"')
            self.assertEqual(result.context["cargo_csv"], valid)
            rejected = self.client.post(endpoint, {"cargo_csv": invalid})
            self.assertContains(rejected, 'id="packing-errors"')
            self.assertNotContains(rejected, 'id="submitted-result"')
            self.assertEqual(rejected.context["cargo_csv"], invalid)
            self.assertFalse(rejected.context.get("sample_seed_csv", False))

    def test_observed_support_blocker_is_shown_as_escaped_secondary_text(self):
        csv = DEMO_CSV.splitlines()[0] + "\nNO,Too wide,300,3000,200,10,1,false,fixed\n"
        original_pack = mvp_views._pack_source

        def pack_with_observation(*args, **kwargs):
            result = original_pack(*args, **kwargs)
            result["unplaced"][0]["observed_support_blocker"] = {
                "message": "A tested position exceeded the rating of <sample>. Other layouts may work."
            }
            return result

        with patch.object(mvp_views, "_pack_source", side_effect=pack_with_observation):
            response = self.client.post(reverse("upload"), {"cargo_csv": csv})
        self.assertContains(response, "No permitted orientation passed the selected geometric limits.", count=2)
        self.assertContains(response, "A tested position exceeded the rating of &lt;sample&gt;. Other layouts may work.", count=2)
        self.assertNotContains(response, "<sample>")

    def test_basic_cargo_and_pack_controls_precede_optional_sections(self):
        html = self.client.get(reverse("upload")).content.decode()
        self.assertLess(html.index('id="cargo-editor"'), html.index('id="pack-cargo"'))
        self.assertLess(html.index('id="pack-cargo"'), html.index("Optional settings and guidance"))
        self.assertLess(html.index('id="pack-cargo"'), html.index("Editable freight quote (optional)"))
        self.assertLess(html.index('data-field="weight_kg"'), html.index("More item options:"))
        self.assertLess(html.index('data-field="is_dg"'), html.index("More item options:"))
        self.assertLess(html.index('data-field="requires_temperature_control"'), html.index("More item options:"))

    def test_weight_and_nominal_volume_are_separate_visible_capacity_measures(self):
        csv = ("item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\n"
               "TEST,Capacity test,1000,1000,1000,2820,1,false,fixed\n")
        response = self.client.post(reverse("upload"), {"cargo_csv": csv})
        self.assertContains(response, '<dt>Payload by weight</dt><dd><strong>10.0%</strong>')
        self.assertContains(response, '<dt>Nominal space by volume</dt><dd><strong>3.0%</strong>')
        self.assertContains(response, "1.00 / 33.16 m³")
        self.assertContains(response, "Unused volume is not necessarily usable space.")
        html = response.content.decode()
        self.assertLess(html.index('id="submitted-result"'), html.index('class="capacity-overview"'))
        self.assertLess(html.index('class="capacity-overview"'), html.index('<details class="capacity-details">'))

    @patch.object(mvp_views, "get_marine_forecast")
    def test_weather_endpoint_returns_manual_coordinate_forecast_without_store(self, provider):
        from django.test import override_settings

        provider.return_value = {
            "status": "forecast",
            "requested_coordinates": {"latitude": 12.5, "longitude": 72.5},
            "forecast_grid_coordinates": {"latitude": 12.25, "longitude": 72.75},
            "valid_at": "2026-10-04T12:00:00Z", "retrieved_at": "2026-10-04T11:00:00Z",
            "wave_height_m": None, "wave_period_s": 4.2, "wave_direction_deg": 180,
            "source": {"name": "Open-Meteo", "url": "https://open-meteo.com/", "model": "Best Match", "model_attribution": "Provider data", "model_attribution_url": "https://open-meteo.com/"},
            "cached": False, "notice": "Forecast only.",
        }
        with override_settings(WEATHER_FREE_API_ENABLED=True):
            response = self.client.post(reverse("marine-forecast"), {"latitude": "12.5", "longitude": "72.5"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIsNone(response.json()["wave_height_m"])
        self.assertEqual(response.json()["forecast_grid_coordinates"]["latitude"], 12.25)
        provider.assert_called_once_with("12.5", "72.5")

    @patch.object(mvp_views, "get_marine_forecast")
    def test_weather_disabled_and_provider_errors_are_safe_json(self, provider):
        from django.test import override_settings

        with override_settings(WEATHER_FREE_API_ENABLED=False):
            disabled = self.client.post(reverse("marine-forecast"), {"latitude": "0", "longitude": "0"})
        self.assertEqual(disabled.status_code, 503)
        self.assertIn("no-store", disabled["Cache-Control"])
        provider.assert_not_called()
        provider.side_effect = TrackingError("invalid_coordinates", "Enter finite WGS84 coordinates.", 400)
        with override_settings(WEATHER_FREE_API_ENABLED=True):
            invalid = self.client.post(reverse("marine-forecast"), {"latitude": "999", "longitude": "0"})
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.json(), {"error": {"code": "invalid_coordinates", "message": "Enter finite WGS84 coordinates."}})
        self.assertIn("no-store", invalid["Cache-Control"])

    def test_manual_entry_submits_canonical_csv_and_retains_snapshot_export(self):
        source = (
            "item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\n"
            "PASTE,Excel pallet,800,600,500,25.125,1,false,fixed\n"
        )
        response = self.client.post(reverse("upload"), {"cargo_csv": source})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["cargo_csv"], source)
        self.assertEqual(response.context["result"]["totals"]["input_count"], 1)
        export = self.client.post(reverse("export-csv"), {"cargo_csv": response.context["cargo_csv"]})
        self.assertEqual(export.status_code, 200)
        self.assertContains(response, "Excel pallet")

    def test_repack_keeps_only_the_new_successful_snapshot_exportable(self):
        submitted = "item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\n"
        submitted += "BOX,Sample box,600,400,350,18,4,true,yaw\n"
        old_plan = self.client.post(reverse("upload"), {"cargo_csv": submitted})
        self.assertContains(old_plan, 'id="submitted-result"')
        self.assertContains(old_plan, 'id="draft-result-notice" class="hold-notice" hidden')
        self.assertContains(old_plan, 'id="draft-result-status" role="status"')
        self.assertContains(old_plan, 'class="panel remaining-panel" data-submitted-result')
        self.assertContains(old_plan, 'class="panel placed-panel" data-submitted-result')
        self.assertEqual(old_plan.context["result"]["totals"]["placed_weight_kg"], 72.0)
        invalid = self.client.post(reverse("upload"), {"cargo_csv": submitted.replace(",18,", ",invalid,")})
        self.assertNotContains(invalid, 'id="submitted-result"')
        self.assertNotContains(invalid, 'class="export-form"')
        revised = self.client.post(reverse("upload"), {"cargo_csv": submitted.replace(",18,", ",190,")})
        self.assertEqual(revised.context["result"]["totals"]["placed_weight_kg"], 760.0)
        export = self.client.post(reverse("export-json"), {"cargo_csv": revised.context["cargo_csv"]})
        self.assertEqual(export.status_code, 200)
        self.assertEqual({item["weight_kg"] for item in export.json()["placed"]}, {190.0})

    def test_selected_40hc_profile_and_shipment_references_are_in_immutable_exports(self):
        source = (
            "item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\n"
            "BOX,Test box,400,300,200,12.5,1,true,fixed\n"
        )
        submitted = {
            "cargo_csv": source, "container_id": "40hc", "shipment_reference": "=LOAD-42",
            "booking_reference": "BOOK-17", "bill_of_lading": "BOL-5", "shipper": "Sender",
            "consignee": "Receiver", "origin": "A", "destination": "B",
        }
        response = self.client.post(reverse("upload"), submitted)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["result"]["container"]["id"], "40hc")
        self.assertIn('name="container_id" value="40hc"', response.content.decode("utf-8"))
        csv_response = self.client.post(reverse("export-csv"), submitted)
        rows = list(csv.DictReader(io.StringIO(csv_response.content.decode("utf-8"))))
        self.assertEqual(csv_response.status_code, 200)
        self.assertEqual(rows[0]["container_id"], "40hc")
        self.assertEqual(rows[0]["profile_length_mm"], "12032")
        self.assertEqual(rows[0]["profile_height_mm"], "2697")
        self.assertEqual(rows[0]["payload_limit_kg"], "28620")
        self.assertEqual(rows[0]["shipment_reference"], "'=LOAD-42")
        self.assertEqual(rows[0]["booking_reference"], "BOOK-17")
        self.assertEqual(rows[0]["bill_of_lading"], "BOL-5")
        json_response = self.client.post(reverse("export-json"), submitted)
        payload = json_response.json()
        self.assertEqual(payload["container"]["id"], "40hc")
        self.assertEqual(payload["shipment"]["shipment_reference"], "=LOAD-42")

    def test_dangerous_goods_are_withheld_and_show_a_manual_compliance_hold(self):
        source = (
            "item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation,"
            "load_unit_type,floor_only,is_dg,un_number,imdg_class,packing_group\n"
            "DG,Paint,100,100,100,20,1,true,fixed,drum_roll,true,true,UN1263,3,II\n"
            "SAFE,Carton,100,100,100,2,1,true,fixed,carton_crate,false,false,,,\n"
        )
        response = self.client.post(reverse("upload"), {"cargo_csv": source})
        result = response.context["result"]
        self.assertEqual(result["readiness"], "manual_compliance_hold")
        self.assertEqual(result["totals"]["manual_compliance_hold_count"], 1)
        dg = next(item for item in result["unplaced"] if item["source_item_id"] == "DG")
        self.assertEqual(dg["reason"], "manual_compliance_hold")
        self.assertEqual((dg["load_unit_type"], dg["floor_only"], dg["un_number"], dg["imdg_class"], dg["packing_group"]),
                         ("drum_roll", True, "UN1263", "3", "II"))
        self.assertContains(response, "MANUAL COMPLIANCE HOLD")
        self.assertContains(response, "not an IMDG classification check")
        self.assertContains(response, 'href="#remaining-cargo-heading" data-result-jump>Review held and unplaced cargo</a>')
        self.assertContains(response, 'id="remaining-cargo-heading" tabindex="-1"')
        placed_id = result["placed"][0]["item_id"]
        self.assertContains(response, f'data-edit-placement="{placed_id}" aria-label="Edit placement for {placed_id}"')
        body = response.content.decode("utf-8")
        self.assertLess(body.index('id="remaining-cargo-heading"'), body.index('id="placed-items-heading"'))
        self.assertLess(body.index('id="placed-items-heading"'), body.index('id="weather-title"'))
        export = self.client.post(reverse("export-csv"), {"cargo_csv": source})
        rows = list(csv.DictReader(io.StringIO(export.content.decode("utf-8"))))
        dg_row = next(row for row in rows if row["source_item_id"] == "DG")
        self.assertEqual(dg_row["reason"], "manual_compliance_hold")
        self.assertEqual((dg_row["load_unit_type"], dg_row["floor_only"], dg_row["is_dg"], dg_row["un_number"]),
                         ("drum_roll", "True", "True", "UN1263"))

    def test_custom_dry_profile_provenance_round_trips_into_exports(self):
        profile = {
            "name": "Measured closed box",
            "inside_mm": {"length": 5000, "width": 2200, "height": 2300},
            "door_mm": {"width": 2100, "height": 2200},
            "max_payload_kg": 24000,
            "dimensions_source": {"kind": "equipment_plate", "reference": "Plate A-19"},
        }
        source = (
            "item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\n"
            "BOX,Closed box,400,300,200,12.5,1,true,fixed\n"
        )
        submitted = {"cargo_csv": source, "container_id": "custom_dry", "custom_profile_json": json.dumps(profile),
                     "shipment_reference": "SHIP-1"}
        response = self.client.post(reverse("upload"), submitted)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["result"]["container"]["status"], "unverified_measured")
        self.assertEqual(response.context["result"]["container"]["dimensions_source"], profile["dimensions_source"])
        export = self.client.post(reverse("export-csv"), submitted)
        row = next(csv.DictReader(io.StringIO(export.content.decode("utf-8"))))
        self.assertEqual(row["container_id"], "custom_dry")
        self.assertEqual(row["container_status"], "unverified_measured")
        self.assertEqual(row["dimensions_source_kind"], "equipment_plate")
        self.assertEqual(row["dimensions_source_reference"], "Plate A-19")

    def test_invalid_custom_dry_measurements_are_preserved_without_results(self):
        profile = {
            "name": "Invalid plate", "inside_mm": {"length": 1000, "width": 1000, "height": 1000},
            "door_mm": {"width": 1001, "height": 900}, "max_payload_kg": 1000,
            "dimensions_source": {"kind": "equipment_plate", "reference": "Plate 1"},
        }
        response = self.client.post(reverse("upload"), {
            "cargo_csv": DEMO_CSV, "container_id": "custom_dry", "custom_profile_json": json.dumps(profile),
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "door dimensions cannot exceed")
        self.assertEqual(response.context["custom_profile_json"], json.dumps(profile))
        self.assertIsNone(response.context.get("result"))
        self.assertNotContains(response, 'class="export-form"')

    def test_malformed_custom_profile_kind_and_deep_json_are_safe_validation_errors(self):
        invalid_kind = json.dumps({
            "name": "Bad profile", "inside_mm": {"length": 5000, "width": 2200, "height": 2300},
            "door_mm": {"width": 2100, "height": 2200}, "max_payload_kg": 24000,
            "dimensions_source": {"kind": [], "reference": "Plate"},
        })
        response = self.client.post(reverse("upload"), {
            "cargo_csv": DEMO_CSV, "container_id": "custom_dry", "custom_profile_json": invalid_kind,
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Choose how the custom equipment values were obtained")
        self.assertIsNone(response.context.get("result"))
        too_deep_json = "[" * 1020 + "0" + "]" * 1020
        response = self.client.post(reverse("upload"), {
            "cargo_csv": DEMO_CSV, "container_id": "custom_dry", "custom_profile_json": too_deep_json,
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Custom profile data")
        self.assertIsNone(response.context.get("result"))

    def test_post_shows_conserved_quantity_and_placed_geometry(self):
        response = self.client.post(reverse("upload"), {"cargo_csv": DEMO_CSV})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["result"]["totals"]["input_count"], 5)
        self.assertEqual(
            response.context["result"]["totals"]["placed_count"]
            + response.context["result"]["totals"]["unplaced_count"],
            5,
        )
        self.assertContains(response, "BOX-001")
        self.assertContains(response, "3D placement preview")
        self.assertContains(response, "Reset camera")
        self.assertContains(response, "Scroll page (default)")
        self.assertContains(response, "touch-action:pan-y pinch-zoom")
        self.assertContains(response, "Edit placement button to jump directly")
        self.assertContains(response, "source rows")
        self.assertContains(response, "pieces requested")
        self.assertContains(response, "Capacity, weight and container details")
        self.assertContains(response, 'aria-labelledby="scene-title scene-description"')
        html = response.content.decode("utf-8")
        self.assertEqual(html.count('name="cargo_csv" value='), 2)
        self.assertIn('name="cargo_csv" value="item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation', html)

    def test_dimension_failures_explain_door_interior_and_orientation(self):
        cargo = "\n".join((
            "item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation",
            "DOOR,Tall,1000,1000,2300,1,1,false,fixed",
            "LENGTH,Long,6500,1000,500,1,1,false,fixed",
            "YAW,Wide yaw,6500,2350,500,1,1,false,yaw",
        ))
        single = self.client.post(reverse("upload"), {"cargo_csv": cargo, "container_id": "20std"})
        multi = self.client.post(reverse("multi-plan"), {"cargo_csv": cargo, "container_id": "20std", "max_containers": "2"})
        for response in (single, multi):
            with self.subTest(view=response.request["PATH_INFO"]):
                self.assertContains(response, "Door height: needs 2300 mm")
                self.assertContains(response, "Inside length: needs 6500 mm")
                self.assertContains(response, "90° yaw: Door width: needs 6500 mm")
                result = {row["item_id"]: row for row in response.context["result"]["unplaced"]}
                self.assertEqual(result["DOOR-001"]["reason"], "door_or_container_dimensions")
                self.assertTrue(all(b.startswith("Door height") for b in result["DOOR-001"]["dimension_failures"][0]["blockers"]))
                self.assertTrue(all(b.startswith("Inside length") for b in result["LENGTH-001"]["dimension_failures"][0]["blockers"]))

    def test_invalid_input_is_shown_as_validation_error(self):
        response = self.client.post(reverse("upload"), {"cargo_csv": "not,a,valid,header\n"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "item_id: required column is missing")
        self.assertContains(response, 'id="packing-errors" class="error" role="alert" tabindex="-1"')
        self.assertContains(response, 'id="packing-errors-edit-csv" href="#csv-editor"')
        self.assertContains(response, '<details id="csv-tools" open>')
        self.assertNotContains(response, 'id="result-title"')

    def test_validation_shows_multiple_row_field_errors_and_preserves_source(self):
        source = (
            "item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\n"
            "BAD1,First,abc,100,100,nope,1,true,fixed\n"
            "BAD2,Second,100,0,100,1.2345,1,true,diagonal\n"
        )
        response = self.client.post(reverse("upload"), {"cargo_csv": source})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["cargo_csv"], source)
        errors = response.context["validation_errors"]
        self.assertGreaterEqual(len(errors), 4)
        self.assertTrue(any(error["row"] == 2 and error["field"] == "length_mm" for error in errors))
        self.assertTrue(any(error["row"] == 2 and error["field"] == "weight_kg" for error in errors))
        self.assertTrue(any(error["row"] == 3 and error["field"] == "width_mm" for error in errors))
        self.assertContains(response, 'role="alert"')
        self.assertContains(response, 'aria-invalid="true"')
        self.assertNotContains(response, 'id="packing-result"')
        self.assertNotContains(response, 'class="export-form"')

    def test_validation_error_list_discloses_truncation(self):
        header = "item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\n"
        rows = "".join(f"BAD{i},Bad width,100,0,100,1,1,true,fixed\n" for i in range(21))
        response = self.client.post(reverse("upload"), {"cargo_csv": header + rows})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["validation_errors_truncated"])
        self.assertEqual(len(response.context["validation_errors"]), 20)
        self.assertContains(response, "Only the first 20 errors are shown")

    def test_remaining_reasons_are_human_readable_but_machine_codes_stay_exported(self):
        source = (
            "item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\n"
            "HEAVY,Overweight,100,100,100,30000,1,true,fixed\n"
        )
        response = self.client.post(reverse("upload"), {"cargo_csv": source})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Would exceed payload limit")
        self.assertContains(response, "HEAVY-001")
        self.assertContains(response, "Overweight")
        self.assertContains(response, "100.0, 100.0, 100.0")
        self.assertContains(response, "30000.000 kg")
        self.assertContains(response, "Payload by weight")
        self.assertContains(response, "Ratios describe capacity only and do not predict fit")

        export = self.client.post(reverse("export-csv"), {"cargo_csv": source})
        rows = list(csv.DictReader(io.StringIO(export.content.decode("utf-8"))))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["item_id"], "HEAVY-001")
        self.assertEqual(rows[0]["name"], "Overweight")
        self.assertEqual(rows[0]["reason"], "payload_limit")
        self.assertEqual((rows[0]["length_mm"], rows[0]["width_mm"], rows[0]["height_mm"]), ("100.0", "100.0", "100.0"))

    def test_result_ratios_use_documented_capacities(self):
        response = self.client.post(reverse("upload"), {"cargo_csv": DEMO_CSV})
        result = response.context["result"]
        max_payload = result["container"]["max_payload_kg"]
        inside = result["container"]["inside_mm"]
        container_volume = inside["length"] * inside["width"] * inside["height"] / 1_000_000_000
        self.assertAlmostEqual(response.context["payload_utilization_pct"], result["totals"]["placed_weight_kg"] / max_payload * 100)
        self.assertAlmostEqual(response.context["volume_utilization_pct"], result["totals"]["placed_volume_m3"] / container_volume * 100)

    def test_extremely_large_finite_weights_do_not_overflow_summary(self):
        source = (
            "item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\n"
            "HUGE1,Very heavy one,100,100,100,1e308,1,true,fixed\n"
            "HUGE2,Very heavy two,100,100,100,1e308,1,true,fixed\n"
        )
        response = self.client.post(reverse("upload"), {"cargo_csv": source})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "2.000E+308 kg")
        self.assertContains(response, "1.000E+308 kg")
        self.assertNotContains(response, "Infinity")
        self.assertNotContains(response, "NaN")
        self.assertEqual(response.context["result"]["totals"]["unplaced_count"], 2)

    def test_csv_export_recomputes_from_source_and_neutralizes_formula_ids(self):
        source = (
            "item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation\n"
            "=2+2,Box,100,100,100,1,1,true,fixed\n"
        )
        response = self.client.post(reverse("export-csv"), {"cargo_csv": source})
        self.assertEqual(response.status_code, 200)
        self.assertIn("'=2+2-001", response.content.decode("utf-8"))
        self.assertIn("status", response.content.decode("utf-8"))

    def test_export_rejects_invalid_source(self):
        response = self.client.post(reverse("export-json"), {"cargo_csv": ""})
        self.assertEqual(response.status_code, 400)

    def test_oversized_csv_is_rejected_before_parser(self):
        source = "x" * (mvp_views.MAX_CSV_BYTES + 1)
        with patch.object(mvp_views, "parse_csv", side_effect=AssertionError("parser should not run")):
            response = self.client.post(reverse("upload"), {"cargo_csv": source})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "CSV is too large")

    def test_compute_slot_returns_retryable_busy_response(self):
        self.assertTrue(mvp_views._COMPUTE_SLOT.acquire(blocking=False))
        try:
            response = self.client.post(reverse("upload"), {"cargo_csv": DEMO_CSV})
        finally:
            mvp_views._COMPUTE_SLOT.release()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response["Retry-After"], "2")
