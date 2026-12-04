"""Shuffled identities, shared article codes, per-SKU slots and uncertain delivery."""
import hashlib
import json
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from pop_copy import same_shop_assets as assets


SHOP = {'shopName': '合成店', 'shopId': '7', 'venderId': '8', 'profile': 'tests'}


def product(pid, skus):
    return {'productInfo': {'productId': pid}, 'skuList': [
        {'skuId': sid, 'outerId': 'shared', 'saleAttrs': [
            {'attrId': 2, 'attrName': '颜色', 'attrValueAlias': name}]} for sid, name in skus]}


class Synthetic:
    JdoError = RuntimeError

    def __init__(self):
        self.api = self
        self.source = product(12, [(106, '红'), (101, '青'), (109, '黄')])
        self.target = product(19, [(206, '黄'), (205, '青'), (201, '红')])
        def video(n):
            return {'materialType': 42, 'order': 1, 'status': 4, 'videoMaterial': {
                'videoId': n, 'jdVideoId': n+2, 'videoFrom': 1, 'title': str(n), 'duration': 3,
                'indexImage': 'jfs/fixture/cover.jpg', 'tagId': 4, 'tagOrder': 1, 'tagName': '展示'}}
        def slots(sid):
            return [{'materialType': 31, 'order': 1, 'status': 4,
                     'imageMaterial': {'skuImages': [{'imgUrl': f'jfs/fixture/{sid}.jpg', 'index': 1}]}},
                    {'materialType': 1002, 'order': 1, 'status': 4,
                     'textMaterial': {'contents': [f'特点{sid}']}}]
        self.slots = {106: [video(50), *slots(106)], 101: [video(60), *slots(101)], 109: []}
        self.posts = []
        self.lose_reply = False

    def read_owned_detail(self, pid):
        assert str(pid) == '19'
        return self.target

    def digest(self, value):
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    def recheck_verified_jdo_store(self):
        return SHOP

    def get(self, skill, url, params):
        return {'success': True, 'data': [{'skuId': sid, 'materials': [deepcopy(slot) for slot in self.slots.get(sid, [])
                                          if slot['materialType'] in params['materialTypes']]}
                                         for sid in reversed(params['skuIds'])]}

    def run_jdo_large(self, *, body_path, **kwargs):
        body = json.loads(body_path.read_bytes())
        self.posts.append(body)
        if self.lose_reply:
            raise OSError('response lost')
        for row in body['skuMaterials']:
            for slot in row['materials']:
                self.slots.setdefault(row['skuId'], []).append({**slot, 'status': 3})
        return {'success': True}


class AssetsTests(unittest.TestCase):
    def test_resume_confirms_each_actual_sku_once(self):
        entry = Synthetic()
        base = assets.capture(entry, SHOP, entry.source)
        with tempfile.TemporaryDirectory() as root:
            def run(write):
                return assets.reconcile(entry, SHOP, entry.source, entry.target, base, root, write=write)
            self.assertEqual(run(False)['platformWrites'], 0)
            report = run(True)
            self.assertEqual(report['pairedSkuCount'], 3)
            self.assertEqual(report['video']['counts']['target-pending'], 2)
            self.assertEqual(run(True)['platformWrites'], 0)
            for row in entry.posts:
                for rel in row['skuMaterials']:
                    for slot in rel['materials']:
                        source = {201: 106, 205: 101}[rel['skuId']]
                        if slot['materialType'] == 42:
                            self.assertEqual(len(row['skuMaterials']), 1)
                            self.assertEqual(slot['videoMaterial']['videoId'], {106: 50, 101: 60}[source])
                        if slot['materialType'] == 1002:
                            self.assertEqual(slot['textMaterial']['contents'], [f'特点{source}'])
                        if slot['materialType'] == 31:
                            self.assertTrue(slot['imageMaterial']['skuImages'][0]['imgUrl'].endswith(f'/{source}.jpg'))
            for sid in (201, 205):
                for slot in entry.slots[sid]:
                    slot['status'] = 4
            self.assertEqual(run(True)['materials']['status'], 'verified')
            self.assertEqual(run(True)['video']['status'], 'verified')
            entry.target['skuList'][0]['saleAttrs'] = entry.target['skuList'][1]['saleAttrs']
            self.assertEqual(run(True)['platformWrites'], 0)
            self.assertTrue(run(False)['missingSkuPairs'])

    def test_uncertain_post_and_changed_target(self):
        entry = Synthetic()
        entry.slots[201] = [deepcopy(entry.slots[101][0])]
        base = assets.capture(entry, SHOP, entry.source)
        entry.lose_reply = True
        with tempfile.TemporaryDirectory() as root:
            for _ in range(6):
                report = assets.reconcile(entry, SHOP, entry.source, entry.target, base, root, write=True)
            self.assertEqual(report['video']['counts']['different'], 1)
            self.assertEqual(len(entry.posts), len({entry.digest(body) for body in entry.posts}))
            entry.slots[106][0]['status'] = 3
            with self.assertRaisesRegex(ValueError, '发生变化'):
                assets.reconcile(entry, SHOP, entry.source, entry.target, base, root, write=True)
