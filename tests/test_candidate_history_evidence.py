from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from pop_copy import pop_copy_pairing as pairing
from pop_copy.candidate_history_evidence import corroborate_candidates
from pop_copy.read_only_alias_evidence import load_read_only_alias_evidence
from test_read_only_alias_evidence import write_history


class CandidateHistoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source_shop = {'shopId': '11', 'venderId': '111', 'shopName': 'S', 'profile': 'source'}
        target_shop = {'shopId': '12', 'venderId': '112', 'shopName': 'T', 'profile': 'target'}
        source = {'productInfo': {'productId': 701}, 'skuList': []}
        old = {'productInfo': {'productId': 802}, 'skuList': []}
        old_ids = ['981', '720', '858', '632']
        self.rows = []
        self.report = {'sourceProductId': '701', 'targetProductId': '802', 'sourceShop': source_shop,
                       'targetShop': target_shop, 'rows': [], 'targetSkuSpecifications': {}, 'checks': []}
        pairs = {}
        for i, (color, size) in enumerate((('sand', 'tall'), ('sand', 'short'), ('blue', 'tall'), ('blue', 'short'))):
            sid, old_id = str(100 + i), old_ids[i]
            now_id = '779' if i == 3 else old_id
            pairs[sid] = old_id
            src_attrs = [{'attrId': str(dim), 'dim': dim, 'attrName': name, 'attrValueAlias': label,
                          'attrValues': 'S-' + label} for dim, name, label in [(1, 'Finish', color), (2, 'Height', size)]]
            old_attrs = [{**a, 'attrValueAlias': 'sent ' + a['attrValueAlias']} for a in src_attrs]
            now_attrs = [{**a, 'attrValues': 'T-' + a['attrValueAlias']} for a in src_attrs]
            sr = {'skuId': sid, 'productId': 701, 'saleAttrs': src_attrs}
            source['skuList'].append(sr)
            old['skuList'].append({'skuId': old_id, 'productId': 802, 'saleAttrs': old_attrs})
            self.report['rows'].append({'sourceSkuId': sid, 'specifications': pairing._specs(sr),
                                        'submittedDisplayValues': [{'attrId': a['attrId'], 'value': a['attrValueAlias']}
                                                                   for a in old_attrs]})
            self.report['targetSkuSpecifications'][now_id] = now_attrs
            self.rows.append({'sourceSkuId': sid, 'targetSkuId': now_id})
        state = write_history(self.root, source, old, source_shop, target_shop, pairs)
        self.report['aliasEvidence'] = load_read_only_alias_evidence(
            self.root, pairing.freeze_copy(source_shop, target_shop, source), old)
        apply_id = json.loads(state.read_text('utf8'))['applyId']
        self.old = {**old, 'applyInfo': {'applyId': apply_id, 'draftComputeStatus': 2, 'dataVersion': 3}}
        self.raw = self.root / 'raw/802.json'
        self.raw.parent.mkdir()
        self.save()

    def save(self):
        self.raw.write_text(json.dumps(self.old), encoding='utf-8')

    def run_check(self, rows=None):
        return corroborate_candidates(self.report, self.rows if rows is None else rows, self.root)

    def test_stable_ids_and_recreated_value_coordinate(self):
        result = self.run_check()
        self.assertEqual(result['status'], 'readback-checked')
        self.assertEqual(Counter(r['basis'] for r in result['rows'].values()),
                         {'stable-target-id': 3, 'rebuilt-target-value-axes': 1})
        self.assertEqual(result['rows']['103']['historicalTargetSkuId'], '632')
        self.assertEqual(result['rows']['103']['targetSkuId'], '779')
        self.assertEqual(len(result['receipts'][0]['readbackSha256']), 64)

    def test_wrong_application_unaccepted_or_changed_scope_is_unusable(self):
        for field, value in [('applyId', 'not-original'), ('draftComputeStatus', 3)]:
            with self.subTest(field=field):
                old = self.old['applyInfo'][field]
                self.old['applyInfo'][field] = value
                self.save()
                self.assertEqual(self.run_check()['status'], 'needs-evidence')
                self.old['applyInfo'][field] = old
        self.save()
        self.report['targetShop'] = {**self.report['targetShop'], 'venderId': '555'}
        self.assertEqual(self.run_check()['rows'], {})

    def test_collisions_wrong_live_id_and_missing_anchors(self):
        partial = self.run_check(self.rows[-1:])
        self.assertFalse(partial['rows'])
        bad = deepcopy(self.rows[:1])
        bad[0]['targetSkuId'] = self.rows[1]['targetSkuId']
        self.assertEqual(self.run_check(bad)['rows']['100']['basis'], 'conflicting-stable-target-id')
        self.report['targetSkuSpecifications']['999'] = self.report['targetSkuSpecifications']['779']
        self.assertNotIn('103', self.run_check()['rows'])
        self.old['skuList'][1]['saleAttrs'] = deepcopy(self.old['skuList'][0]['saleAttrs'])
        self.save()
        self.assertNotIn('100', self.run_check()['rows'])


if __name__ == '__main__':
    unittest.main()
