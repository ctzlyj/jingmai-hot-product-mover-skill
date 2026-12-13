"""Synthetic rows only. No merchant session or image files are required."""
import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LISTING = ROOT / "mature/listing" if (ROOT / "heideng_merchant").is_dir() else ROOT
sys.path.insert(0, str(LISTING / "scripts"))
from batch_listing_check import check_batch


def row(**overrides):
    return dict({"itemNo": "G01", "skuId": "0001", "spec": {"颜色": "白", "尺码": "S"},
                 "title": "样品", "categoryId": "123", "price": "19.90", "stock": 0,
                 "images": ["a.jpg"], "history": "clear", "writeStatus": "none"}, **overrides)


def check(*rows):
    return check_batch({"shopId": "01", "venderId": "02", "rows": list(rows)})


def reasons(group):
    return {(b["row"], b["code"]) for b in group["blockers"]}


class BatchListingTests(unittest.TestCase):
    def test_keep_variants_order_identity_and_input(self):
        rows = [row(), row(itemNo="G02", skuId="009", spec={"净含量": "200g"}),
                row(skuId="001", spec={"颜色": "白", "尺码": "M"})]
        original = deepcopy(rows)
        out = check(*rows)
        self.assertEqual(rows, original)
        self.assertEqual((out["shopId"], out["venderId"], out["status"]), ("01", "02", "checked"))
        self.assertEqual((out["rowCount"], out["groupCount"], out["blockedGroupCount"]), (3, 2, 0))
        first, second = out["groups"]
        self.assertEqual(first["itemNo"], "G01")
        self.assertEqual([(r["row"], r["skuId"]) for r in first["rows"]], [(1, "0001"), (3, "001")])
        self.assertEqual(first["rows"][1]["spec"], rows[2]["spec"])
        self.assertEqual(second["itemNo"], "G02")
        self.assertTrue(out["readOnly"])
        self.assertFalse(out["writeAllowed"])
        self.assertNotIn("a.jpg", json.dumps(out))

    def test_duplicate_sku_across_items_and_duplicate_specs_with_different_key_order(self):
        out = check(row(), row(itemNo="G02"), row(skuId="0002", spec={"尺码": "S", "颜色": "白"}),
                    row(itemNo="G03", skuId="003"))
        self.assertEqual(out["blockedGroupCount"], 2)
        a, b, c = out["groups"]
        self.assertEqual(reasons(a), {(1, "duplicate_sku"), (1, "duplicate_spec"), (3, "duplicate_spec")})
        self.assertEqual(reasons(b), {(2, "duplicate_sku")})
        self.assertEqual(c["status"], "checked")
        self.assertEqual(len(a["rows"]), 2)

    def test_invalid_and_missing_facts_block_with_specific_actions(self):
        for field, invalid in {"price": [0, -1, "NaN", "1.001", True, None, "Infinity"],
                               "images": [[], [""], "x", [None]], "stock": [-1, 0.5, False, None],
                               "skuId": [" ", 12], "itemNo": ["", 5], "title": [""],
                               "spec": [{}, {"尺寸": " "}], "categoryId": [1, "", "0"]}.items():
            for value in invalid:
                with self.subTest(field=field, value=value):
                    out = check(row(**{field: value}))
                    self.assertEqual(out["status"], "blocked")
                    self.assertTrue(out["groups"][0]["blockers"][0]["nextAction"])
        out = check({}, {})
        self.assertEqual(out["rowCount"], 2)
        self.assertEqual(out["blockedGroupCount"], 2)

    def test_unresolved_history_and_original_receipts_override_clear_flags(self):
        for field, value, code in (("history", "unknown", "history_unverified"),
                                   ("writeStatus", "unknown", "write_unknown"),
                                   ("applyId", "00007", "prior_application"),
                                   ("productId", "009", "existing_product")):
            with self.subTest(field=field):
                out = check(row(**{field: value}), row(skuId="002", spec={"尺码": "M", "颜色": "白"}))
                self.assertIn((1, code), reasons(out["groups"][0]))
                self.assertEqual(out["status"], "blocked")
                self.assertFalse(out["writeAllowed"])
                self.assertIn("回查", out["groups"][0]["nextAction"])
        missing = row()
        del missing["history"], missing["writeStatus"]
        self.assertEqual(reasons(check(missing)["groups"][0]), {(1, "history_unverified"), (1, "write_unknown")})

    def test_wrong_shop_and_inconsistent_category_or_dimensions(self):
        for field in ("shopId", "venderId"):
            self.assertIn((1, "shop_mismatch"), reasons(check(row(**{field: "03"}))["groups"][0]))
            payload = {"shopId": "01", "venderId": "02", "rows": [row()]}
            payload[field] = 1
            self.assertEqual(check_batch(payload)["status"], "blocked")
        self.assertEqual(check(row(), row(skuId="2", spec={"净重": "1kg"}))["status"], "blocked")
        self.assertEqual(check(row(), row(skuId="2", categoryId="234",
                                          spec={"颜色": "黑", "尺码": "S"}))["status"], "blocked")

    def test_bad_envelopes(self):
        for payload in (None, {}, {"rows": []}, {"rows": "bad"}, {"rows": [row(), None]}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                check_batch(payload)


if __name__ == "__main__":
    unittest.main()
