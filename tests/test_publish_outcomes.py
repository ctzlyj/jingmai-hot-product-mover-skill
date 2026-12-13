import json, sys, unittest
from pathlib import Path
from unittest.mock import patch
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts')); sys.path.insert(0, str(ROOT / 'tests'))
import photo_listing as pl
import jdo_listing_mvp as jdo
from photo_contract import ReconcileRequired
from test_photo_listing import PhotoListingTests
from test_photo_contract import reference


def read(root): return json.loads((Path(root) / 'manifest.json').read_text(encoding='utf-8'))
def state(root): return json.loads((Path(root) / 'state.json').read_text(encoding='utf-8'))


def reject(**request):
    """Only a structured refusal from this create request can establish no issued IDs."""
    raw = {'success': False, 'errorList': [{'code': '1010300506', 'message': '销售属性值别名格式错误'}]}
    return jdo.parse_response(json.dumps(raw), method=request['method'], url=request['url'])


class PublishOutcomeTests(unittest.TestCase):
    setUp = PhotoListingTests.setUp
    def prepared(self):
        d = pl.review_package(self.root)['digest']; pl.accept_images(self.root, d, confirm='PHOTOS_REVIEWED')
        with patch.object(pl, 'verify_store'), patch.object(pl.cli, 'upload', return_value={'imgUrl': 'jfs/t.jpg'}), patch.object(pl.cli, 'run_jdo_large', return_value={'data': {}}):
            pl.prepare_package(self.root, reference(), confirm='PREPARE_PHOTO_LISTING', digest=d)
        return d
    def publish(self, d, post, existing=None, verified=None):
        with patch.object(pl, 'verify_store'), patch.object(pl.pipeline, 'find_existing_product', return_value=existing), patch.object(pl.cli, 'run_jdo_large', side_effect=post) as w, patch.object(pl, 'verify_package', return_value=verified or {'status': 'VERIFIED'}):
            try: r = pl.publish_package(self.root, confirm='PUBLISH_TO_JD', digest=d)
            except Exception as e: r = e
        return r, w

    def test_explicit_platform_rejection_is_recorded_with_reason_not_unknown(self):
        d = self.prepared()
        r, w = self.publish(d, reject)
        self.assertIsInstance(r, ReconcileRequired)
        s = state(self.root); self.assertEqual('REJECTED', s['status']); self.assertIn('1010300506', s['reason']); self.assertEqual(1, w.call_count)
        self.assertTrue(s['noIssuedIds'] and s['noPartialResults'])
        self.assertEqual(s['platformCodes'], ['1010300506'])
        self.assertEqual(json.loads((self.root / '.publish' / 'rejection.json').read_bytes()), s)
    def test_rejected_without_remote_check_cannot_resubmit(self):
        d = self.prepared()
        self.publish(d, reject)
        self.assertEqual(state(self.root)['status'], 'REJECTED')
        with patch.object(pl, 'verify_store'), patch.object(pl.pipeline, 'find_existing_product', side_effect=AssertionError('network not expected')), patch.object(pl.cli, 'run_jdo_large') as w:
            with self.assertRaises(ReconcileRequired): pl.publish_package(self.root, confirm='PUBLISH_TO_JD', digest=d)
            w.assert_not_called()

    def test_empty_remote_search_cannot_unlock_unknown_submission(self):
        d = self.prepared()
        r, w = self.publish(d, TimeoutError('lost reply'))
        self.assertIsInstance(r, ReconcileRequired)
        w.assert_called_once()
        before = state(self.root)
        self.assertEqual('UNKNOWN', before['status'])
        with patch.object(pl, 'verify_store'), patch.object(pl.pipeline, 'find_existing_product', return_value=None), \
                patch.object(pl.pipeline, 'list_products', return_value=[]), patch.object(pl.cli, 'run_jdo_large') as w2:
            with self.assertRaises(ReconcileRequired):
                pl.confirm_not_created(self.root, reason='列表未命中')
            with self.assertRaises(ReconcileRequired): pl.publish_package(self.root, confirm='PUBLISH_TO_JD', digest=d)
            w2.assert_not_called()
        self.assertEqual(state(self.root), before)
        self.assertFalse((self.root / '.publish' / 'no-product-evidence.json').exists())

    def test_numeric_message_without_structured_refusal_stays_unknown(self):
        d = self.prepared()
        result, post = self.publish(d, jdo.JdoError('1010300506 timeout'))
        self.assertIsInstance(result, ReconcileRequired)
        post.assert_called_once()
        self.assertEqual(state(self.root)['status'], 'UNKNOWN')
        self.assertFalse((self.root / '.publish' / 'rejection.json').exists())

    def test_same_item_number_cannot_identify_the_unknown_submission(self):
        d = self.prepared()
        self.publish(d, TimeoutError('lost reply'))
        before = state(self.root)
        candidate = {'productId': 77, 'itemNum': before['itemNumber'], 'productName': read(self.root)['facts']['title']}
        with patch.object(pl, 'verify_store'), patch.object(pl.pipeline, 'find_existing_product', return_value=candidate), \
                patch.object(pl.cli, 'run_jdo_large') as w, patch.object(pl, 'verify_package') as verify:
            with self.assertRaises(ReconcileRequired):
                pl.publish_package(self.root, confirm='PUBLISH_TO_JD', digest=d)
            w.assert_not_called()
            verify.assert_not_called()
        self.assertEqual(state(self.root), before)
        self.assertFalse(read(self.root).get('productId'))

    def test_confirm_rejected_needs_zero_remote_evidence_then_unlocks_one_resubmit(self):
        d = self.prepared()
        _, post = self.publish(d, reject)
        post.assert_called_once()
        refused = state(self.root)
        self.assertEqual(refused['status'], 'REJECTED')
        with patch.object(pl, 'verify_store'), patch.object(pl.pipeline.jingmai, 'get') as get, \
                patch.object(pl.cli, 'run_jdo_large') as write:
            get.return_value = {'success': False, 'data': [], 'paginationData': {'totalItems': 0}}
            with self.assertRaises(pl.pipeline.PipelineError):
                pl.confirm_not_created(self.root, reason='查询失败不能证明未创建')
            self.assertEqual(state(self.root), refused)
            get.return_value = {'success': True, 'data': [{'productId': 5, 'itemNum': refused['itemNumber']}],
                                'paginationData': {'totalItems': 1, 'currentPage': 1}}
            with self.assertRaises(ReconcileRequired):
                pl.confirm_not_created(self.root, reason='同货号待核')
            self.assertEqual(state(self.root), refused)
            get.return_value = {'success': True, 'data': [], 'paginationData': {'totalItems': 0, 'currentPage': 1}}
            ev = pl.confirm_not_created(self.root, reason='原请求明确拒绝，已核实未创建')
            self.assertTrue(all(c.args[1] == '/rest/sp-product/v0/products' for c in get.call_args_list))
            write.assert_not_called()
        self.assertEqual('REJECTED_CONFIRMED', state(self.root)['status']); self.assertEqual(0, len(ev['matches']))
        self.assertEqual(ev['bodySha256'], refused['bodySha256'])
        self.assertTrue((self.root / '.publish' / 'no-product-evidence.json').is_file())
        r, w = self.publish(d, lambda **kw: {'success': True, 'data': {'productId': 9, 'applyId': '19'}})
        self.assertEqual(1, w.call_count); self.assertEqual(9, read(self.root)['productId'])
        self.assertEqual(read(self.root)['applyId'], '19')
        self.assertEqual(r['status'], 'VERIFIED')
        again, repeated = self.publish(d, AssertionError('must not replay'))
        repeated.assert_not_called()
        self.assertEqual(again['status'], 'VERIFIED')

    def test_confirm_not_created_refuses_when_same_title_exists(self):
        d = self.prepared()
        self.publish(d, reject)
        title = read(self.root)['facts']['title']
        with patch.object(pl, 'verify_store'), patch.object(pl.pipeline, 'list_products', return_value=[{'productId': 3, 'productName': title}]) as query:
            with self.assertRaises(ReconcileRequired): pl.confirm_not_created(self.root, reason='x')
            query.assert_called_once_with(require_success=True)
        self.assertEqual('REJECTED', state(self.root)['status'])

    def test_confirm_not_created_requires_bound_refusal(self):
        self.prepared()
        with patch.object(pl, 'verify_store') as verify, self.assertRaises(ReconcileRequired):
            pl.confirm_not_created(self.root, reason='x')
        verify.assert_not_called()

if __name__ == '__main__': unittest.main()
