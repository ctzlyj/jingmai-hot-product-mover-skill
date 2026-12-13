"""Exercise the shared argument parser and stock reader with in-memory GET receipts."""
import argparse
from datetime import datetime
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if (ROOT / "heideng_merchant").is_dir():
    sys.path.insert(0, str(ROOT))
    from heideng_merchant import shop_copy_existing as existing
else:
    sys.path.insert(0, str(ROOT / "scripts"))
    from pop_copy import shop_copy_existing as existing


class WarehouseSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.parser = argparse.ArgumentParser()
        existing.register(self.parser.add_subparsers(dest="action"))
        self.args = ["warehouse-snapshot", "--config", "synthetic.json", "--profile", "test-store",
                     "--product-id", "101", "--sku-id", "201"]
        self.shop = dict(profile="test-store", shopId="10", venderId="11", shopName="合成店")
        self.detail = dict(productInfo=dict(productId=101, shopId=10, venderId=11),
                           skuList=[{"skuId": 201}, {"skuId": 202}])
        self.row = dict(skuId=201, productId=101, warehouseId=3, stockNum=0)
        self.reply = dict(success=True, data=[self.row, dict(self.row, warehouseId="4", stockNum="8")])
        self.api = SimpleNamespace(JdoError=RuntimeError, get=Mock(return_value=self.reply),
                                   recheck_verified_jdo_store=Mock(return_value=self.shop))
        self.entry = SimpleNamespace(api=self.api, verify=Mock(return_value=self.shop),
                                     read_owned_detail=Mock(return_value=self.detail))

    def snapshot(self):
        args = self.parser.parse_args(self.args)
        with patch.object(existing, "atomic_json", side_effect=AssertionError("unexpected write")), \
             patch.object(Path, "open", side_effect=AssertionError("unexpected file access")):
            return existing.warehouse_snapshot(args, self.entry)

    def test_only_the_verified_sku_is_requested(self):
        result = self.snapshot()
        self.entry.verify.assert_called_once_with(Path("synthetic.json"), "test-store")
        self.entry.read_owned_detail.assert_called_once_with(101)
        self.api.get.assert_called_once_with("jdo-product-status", "/rest/sp-product/v0/sku-stocks",
                                             {"skuIdList": [201], "venderScene": 1})
        self.api.recheck_verified_jdo_store.assert_called_once_with()
        self.assertIsNotNone(datetime.fromisoformat(result["asOf"]).utcoffset())
        self.assertEqual(result, dict(ok=True, status="checked", readOnly=True, source="jdo-cli",
                                     shopId="10", venderId="11", productId="101", skuId="201",
                                     asOf=result["asOf"], warehouses=[{"warehouseId": "3", "onHand": 0},
                                                                    {"warehouseId": "4", "onHand": 8}]))

    def test_unusable_stock_or_location_blocks_entire_snapshot(self):
        for invalid in ({"stockNum": -1}, {"stockNum": None}, {"stockNum": 2.1}, {"stockNum": False},
                        {"warehouseId": "0"}, {"warehouseId": "A"}, {"warehouseId": None},
                        {"storeId": 6}, {"skuId": 202}, {"productId": 110}, {"venderId": 12},
                        {"shopId": 20}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.reply["data"] = [dict(self.row, warehouseId=7), dict(self.row, **invalid)]
                self.snapshot()

    def test_missing_duplicate_or_partial_response_is_not_a_total(self):
        for changes in ({"data": []}, {"data": [self.row, dict(self.row)]},
                        {"data": [self.row, dict(self.row, stockNum=3)]}, {"hasMore": True},
                        {"paginationData": {"totalItems": 3}}, {"success": False}, {"totalItems": 3},
                        {"paginationData": {"totalItems": 2, "pageNum": 1, "currentPage": 2}},
                        {"paginationData": {"totalItems": 2, "totalPages": 2}},
                        {"complete": False}, {"partial": True}, {"truncated": True},
                        {"paginationData": {"totalItems": 2, "partial": True}},
                        {"paginationData": {"totalItems": 2, "complete": False}},
                        {"paginationData": {"totalItems": 2, "truncated": True}},
                        {"errorList": [{"code": "incomplete"}]}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.api.get.return_value = dict(self.reply, **changes)
                self.snapshot()
        self.api.get.side_effect = self.api.JdoError("synthetic")
        with self.assertRaises(ValueError):
            self.snapshot()

    def test_identity_and_duplicate_arguments(self):
        for changes in ({"shopId": 9}, {"venderId": 18}, {"productId": 201}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.entry.read_owned_detail.return_value = dict(
                    self.detail, productInfo=dict(self.detail["productInfo"], **changes))
                self.snapshot()
        self.entry.read_owned_detail.return_value = self.detail
        for field in ("--product-id", "--sku-id"):
            self.args.extend([field, "777"])
            with self.assertRaises(ValueError):
                self.snapshot()
            del self.args[-2:]
        self.args[-1] = "200"
        with self.assertRaises(ValueError):
            self.snapshot()
        self.api.get.assert_not_called()

    def test_identity_change_during_query(self):
        self.api.recheck_verified_jdo_store.side_effect = self.api.JdoError("shop changed")
        with self.assertRaises(self.api.JdoError):
            self.snapshot()


if __name__ == "__main__":
    unittest.main()
