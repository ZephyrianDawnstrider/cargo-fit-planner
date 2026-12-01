import csv
import io

from django.test import SimpleTestCase

from .packing import CsvValidationError, pack_items, parse_csv


BASE_HEADER = "item_id,name,length_mm,width_mm,height_mm,weight_kg,quantity,stackable,orientation,is_dg"
PLACED = "A,Box,100,100,100,1,1,false,fixed,false"
HELD = "B,Held box,100,100,100,1,1,false,fixed,true"
NO_CODE = "C,Legacy box,100,100,100,1,1,false,fixed,false"
MANIFEST = f"{BASE_HEADER},hs_code\n{PLACED},010121\n{HELD},001234\n{NO_CODE},\n"


class HsCodeTests(SimpleTestCase):
    def test_optional_and_does_not_change_plan(self):
        unsigned = pack_items(parse_csv(f"{BASE_HEADER}\n{PLACED}\n{HELD}\n{NO_CODE}\n"))
        declared = pack_items(parse_csv(MANIFEST))
        for row in unsigned["placed"] + unsigned["unplaced"]:
            self.assertNotIn("hs_code", row)
        self.assertEqual(declared["unplaced"][0]["reason"], "manual_compliance_hold")
        self.assertEqual(declared["unplaced"][0].pop("hs_code"), "001234")
        self.assertEqual(declared["placed"][0].pop("hs_code"), "010121")
        self.assertEqual(declared, unsigned)

    def test_invalid_csv_formats_are_row_errors(self):
        for value in ("10121", "01012100", "0101.21", "01012a", "０１０１２１", "=10121"):
            with self.subTest(value=value), self.assertRaises(CsvValidationError) as caught:
                parse_csv(f"{BASE_HEADER},hs_code\n{PLACED},{value}\n")
            self.assertEqual((caught.exception.errors[0]["row"], caught.exception.errors[0]["field"]), (2, "hs_code"))

    def test_numeric_direct_api_is_rejected_rather_than_reinterpreted(self):
        cargo = parse_csv(MANIFEST)
        cargo[0]["hs_code"] = 10121
        with self.assertRaisesRegex(ValueError, "hs_code.*six"):
            pack_items(cargo)

    def test_item_csv_and_json_preserve_declared_text_for_placed_and_held(self):
        form = {"cargo_csv": MANIFEST, "max_containers": "1"}
        expected = {"A": "010121", "B": "001234", "C": ""}
        for prefix in ("", "/multi"):
            with self.subTest(prefix=prefix):
                resp = self.client.post(f"{prefix}/export/csv/", form)
                self.assertEqual(resp.status_code, 200, resp.content)
                rows = list(csv.DictReader(io.StringIO(resp.content.decode())))
                self.assertEqual({r["source_item_id"]: r["hs_code"] for r in rows}, expected)
                packed = self.client.post(f"{prefix}/export/json/", form)
                self.assertEqual(packed.status_code, 200, packed.content)
                result = packed.json()
                placed = [p for load in result["loads"] for p in load["placed"]] if prefix else result["placed"]
                self.assertEqual(
                    {r["source_item_id"]: r.get("hs_code", "") for r in [*placed, *result["unplaced"]]}, expected
                )
                self.assertEqual(result["unplaced"][0]["reason"], "manual_compliance_hold")
                self.assertEqual(result["unplaced"][0]["hs_code"], "001234")
                self.assertIsInstance(result["unplaced"][0]["hs_code"], str)
