import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from pop_copy.target_image_baseline import compare_target_images


class TargetImageBaselineTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.home / 'work/shop-copy-comparisons' / ('a' * 32) / 'comparison.json'
        self.path.parent.mkdir(parents=True)
        self.shop = {'shopId': '12', 'venderId': '112'}
        self.images = [{'targetSkuId': '91', 'logo': 'sku91', 'firstImage': 'gallery1'},
                       {'targetSkuId': '84', 'logo': 'sku84', 'firstImage': 'gallery2'}]
        self.report = {'scope': 'selected-product-pair', 'readbackView': 'seller-product-detail', 'platformWrites': 0,
                       'checkedAt': '2025-01-16T03:04:05+00:00', 'targetShop': self.shop.copy(), 'targetProductId': '802',
                       'targetSkuCount': 2, 'matchedSkuCount': 1, 'reportFile': str(self.path),
                       'rows': [{'targetProductId': '802', 'pairStatus': 'matched', 'targetSkuId': '91',
                                 'pairReason': 'unique-complete-specifications', 'targetLogo': 'sku91', 'targetFirstImage': 'gallery1'}],
                       'unmatchedTargetSkuIds': ['84']}

    def compare(self, images=None):
        self.path.write_text(json.dumps(self.report), encoding='utf8')
        return compare_target_images(self.path, self.shop, '802', self.images if images is None else images, self.home)

    def test_old_partial_coverage_is_per_target_sku(self):
        for legacy in (False, True):
            if legacy:
                self.report['rows'][0].pop('pairStatus')
            result = self.compare()
            self.assertEqual(result['status'], 'needs-evidence')
            self.assertEqual([r['firstImageStatus'] for r in result['rows']], ['needs-evidence', 'verified'])
            self.assertEqual(result['baselineFile'], str(self.path))
            self.assertEqual(len(result['baselineSha256']), 64)
            self.assertEqual(result['checkedAt'], self.report['checkedAt'])

    def test_new_full_evidence_keeps_logo_and_slot_one_separate(self):
        self.report['targetImageObservations'] = self.images[:]
        self.assertEqual(self.compare(self.images[::-1])['status'], 'verified')
        result = self.compare([{**self.images[0], 'logo': 'changed'}, self.images[1]])
        self.assertEqual(result['status'], 'different')
        sku91 = next(row for row in result['rows'] if row['targetSkuId'] == '91')
        self.assertEqual((sku91['logoStatus'], sku91['firstImageStatus']), ('different', 'verified'))
        self.assertEqual(self.compare([self.images[0]])['status'], 'needs-evidence')

    def test_rejects_wrong_identity_time_path_coverage_or_duplicate_ids(self):
        for field, invalid in [('targetShop', {'shopId': 99, 'venderId': 112}), ('targetProductId', '707'),
                               ('checkedAt', '2099-01-01T12:00:00+00:00'), ('checkedAt', '2020-01-01'),
                               ('reportFile', 'elsewhere.json'), ('scope', 'single-product'), ('platformWrites', False),
                               ('readbackView', 'application'), ('targetSkuCount', 7), ('unmatchedTargetSkuIds', ['91']),
                               ('targetImageObservations', self.images[:1]), ('targetImageObservations', self.images[:1] * 2)]:
            with self.subTest(field=field, value=invalid):
                prior = dict(self.report)
                self.report[field] = invalid
                with self.assertRaises(ValueError):
                    self.compare()
                self.report = prior
        with self.assertRaises(ValueError):
            self.compare(self.images[:1] * 2)
        with self.assertRaises(ValueError):
            compare_target_images(self.home / 'unrelated.json', self.shop, '802', self.images, self.home)

    def test_no_baseline_does_not_read_a_file_or_claim_image_agreement(self):
        result = compare_target_images(None, self.shop, '802', self.images, self.home)
        self.assertEqual(result['status'], 'not-provided')
        self.assertIsNone(result['baselineSha256'])


if __name__ == '__main__':
    unittest.main()
