"""Verify inventory and resume through the copy router with an isolated synthetic shop."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SOURCE = dict(profile="sample-source", shopName="Source", shopId="11", venderId="21")
TARGET = dict(profile="sample-target", shopName="Target", shopId="12", venderId="22")


def page(*ids, current=1, total=None, **extra):
    return {"success": True, "data": [dict(productId=n, productStatus=103) for n in ids],
            "paginationData": dict(currentPage=current, totalItems=len(ids) if total is None else total, **extra)}


class CopyEvidenceTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, HEIDENG_MERCHANT_HOME=home, HEIDENG_POP_HOME=home))
        scripts = ROOT / "mature/listing/scripts" if (ROOT / "heideng_merchant").is_dir() else ROOT / "scripts"
        self.enterContext(patch.object(sys, "path", [str(ROOT), str(scripts), *sys.path]))
        if (ROOT / "heideng_merchant").is_dir():
            from heideng_merchant import shop_copy_command as entry
        else:
            from pop_copy import shop_copy_command as entry
        self.entry = entry
        shops = {s["profile"]: s for s in (SOURCE, TARGET)}
        self.enterContext(patch.object(entry, "verify", side_effect=lambda cfg, profile: shops[profile]))
        self.enterContext(patch.object(entry.api, "recheck_verified_jdo_store"))
        self.get = self.enterContext(patch.object(entry.api, "get"))
        for name in ("run_jdo", "run_jdo_large", "upload", "submit_product_once"):
            self.enterContext(patch.object(entry.api, name, side_effect=AssertionError(name)))
        self.flags = ["--source-config", "src.json", "--target-config", "dst.json",
                      "--source-profile", SOURCE["profile"], "--target-profile", TARGET["profile"]]

    def call(self, action, *args):
        out = StringIO()
        with redirect_stdout(out):
            rc = self.entry.main([action, *self.flags, *args])
        result = json.loads(out.getvalue())
        self.assertEqual(rc, 0 if result["ok"] else 2)
        return result

    def inventory(self, *pages):
        self.get.side_effect = pages
        return self.call("inventory", "--status", "103")

    def test_status_fields_and_complete_pagination(self):
        first = page(701, total=2, hasNextPage=True)
        first["data"][0].update(productStatus=104, productStatusNew="103")
        second = page(702, current=2, total=2, hasNextPage=False)
        second["data"][0]["productStatus"] = {"productStatusNew": 103}
        result = self.inventory(first, second)
        self.assertEqual((result["status"], result["recordedProducts"]), ("inventory-ready", 2))
        self.assertEqual([c.args[2]["page"] for c in self.get.call_args_list], [1, 2])
        for call in self.get.call_args_list:
            self.assertIn("productStatusNew", call.args[2]["scopeSet"])

    def test_conflicting_pages_cannot_freeze_an_entire_shop(self):
        for bad in (page(701, hasNextPage=True), page(701, totalPages=2),
                    page(701, current=2, pageNum=1), page(701, total=2, hasMore=False),
                    dict(page(701), partial=True), dict(page(701), errorList=[{}]),
                    dict(page(701), success=False), dict(page(701), hasNext=True),
                    dict(page(701), data=[None])):
            with self.subTest(page=bad):
                result = self.inventory(bad)
                self.assertEqual(result["status"], "partial-inventory")
                self.assertFalse(result["ok"])
                self.assertTrue(result["issues"])
                self.assertFalse(self.call("batch-plan", "--inventory", result["inventoryFile"])["ok"])

    def test_reject_foreign_or_wrong_status_rows_and_keep_verified_first_page(self):
        for changes in ({"shopId": 12}, {"venderId": 22}, {"productStatusNew": 104},
                        {"productStatusNew": "unknown"}, {"productId": 701}):
            with self.subTest(changes=changes):
                second = page(702, current=2, total=2)
                second["data"][0].update(changes)
                result = self.inventory(page(701, total=2), second)
                self.assertEqual((result["status"], result["recordedProducts"]), ("partial-inventory", 1))
                self.assertEqual(result["examples"][0]["productId"], "701")
                self.assertFalse(self.call("batch-plan", "--inventory", result["inventoryFile"],
                                           "--product-id", "702")["ok"])

    def test_pending_readback_is_not_reviewed_and_resume_never_resubmits(self):
        entry = self.entry
        inv = self.inventory(page(701))
        batch = self.call("batch-plan", "--inventory", inv["inventoryFile"])["batchId"]
        frozen = entry.copy.freeze_copy(SOURCE, TARGET, {
            "productInfo": {"productId": 701, "itemNum": "sample", "categoryDetail": {"lastCategoryId": 99}},
            "skuList": [{"productId": 701, "skuId": 7011, "saleAttrs": []}]})
        task = entry.pair_key(frozen)
        root = entry.task_directory(task)
        rev = frozen["sha256"]
        entry.atomic_json(root / "revisions" / rev[:24] / "source.json", frozen)
        entry.atomic_json(root / "current.json", dict(sourceShop=SOURCE, targetShop=TARGET,
                                                    sourceProductId="701", taskId=task, revision=rev))
        entry.atomic_json(root / "publication/result.json",
                          dict(success=True, data=dict(productId=802, applyId=9802)))
        match = dict(status="compared-fields-match", readbackView="product", auditState="pending",
                     sourceProductId="701", targetProductId="802", matchedSkuCount=1)
        self.enterContext(patch.object(entry.matrix, "read_apply", side_effect=entry.api.JdoError("offline")))
        self.enterContext(patch.object(entry, "compare", side_effect=[
            entry.api.JdoError("offline"), dict(match, status="needs-evidence"),
            dict(match, readbackView="application"), dict(match, matchedSkuCount=0), match]))
        first = self.call("batch-run", "--batch", batch, "--phase", "bulk",
                          "--confirm", "PUBLISH_FROZEN_SCOPE", "--authorization-ref", "fixture")
        self.assertEqual(first["rows"][0]["status"], "submitted")
        self.assertEqual(first["rows"][0]["comparison"]["status"], "awaiting-readback")
        self.assertEqual(first["status"], "batch-needs-evidence")
        self.assertFalse(first["ok"])
        for _ in range(3):
            partial = self.call("batch-resume", "--batch", batch)
            self.assertFalse(partial["ok"])
            self.assertEqual(partial["status"], "batch-needs-evidence")
        full = self.call("batch-resume", "--batch", batch)
        self.assertEqual((full["status"], full["pendingAuditCount"]), ("batch-reviewed", 1))
        self.assertEqual(full["onlineEffectiveCount"], 0)
        entry.api.submit_product_once.assert_not_called()
        entry.api.upload.assert_not_called()


if __name__ == "__main__":
    unittest.main()
