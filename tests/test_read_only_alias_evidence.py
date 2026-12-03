"""Synthetic legacy publication evidence. Nothing is published and no platform is contacted."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest


def _save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf8')


def write_history(directory, source_detail, target_detail, source_shop, target_shop, pairs):
    """Write the documented legacy member layout, with publish-body rows deliberately reversed."""
    directory = Path(directory).absolute()
    source = {str(r['skuId']): r for r in source_detail['skuList']}
    target = {str(r['skuId']): r for r in target_detail['skuList']}
    source_pid = str(source_detail['productInfo']['productId'])
    target_pid = str(target_detail['productInfo']['productId'])
    title = source_detail['productInfo'].get('productName') or 'Fixture'
    item = str(source_detail['productInfo'].get('itemNum') or 'FIX')
    cat = str((source_detail['productInfo'].get('categoryDetail') or {}).get('lastCategoryId') or 31)
    first = next(iter(source))
    member = directory / 'batch6' / source_pid
    folder = member / (first + '_fixture')
    archive = folder / '.pipeline/publish'
    variants, rows, nodes = [], [], []
    axes = {}
    for sid, row in source.items():
        specs = row['saleAttrs']
        submitted = {str(a['attrId']): a for a in target[str(pairs[sid])]['saleAttrs']}
        variants.append({'sourceSku': sid, 'sourceAttributes': {a['attrName']: a['attrValueAlias'] for a in specs}})
        listing_row = {'sourceSku': sid, 'vendorSku': row.get('outerId')}
        sale = []
        for a in specs:
            dimension = int(a.get('indexId') or a.get('dim') or 1)
            role = {1: 'style', 2: 'size'}[dimension]
            aid = str(a['attrId'])
            code = 'sale-prop-' + aid
            mapping_id = f"axis-{aid}-source-{a['attrValues']}"
            listing_row[role + 'MappingId'] = mapping_id
            axes[role] = {'componentCode': code, 'attrName': a['attrName']}
            props = {'attrName': a['attrName'], 'attrValueAlias': '[' + submitted[aid]['attrValueAlias'] + ']',
                     'mappingId': mapping_id, 'index': str(dimension)}
            sale.append({'componentCode': code, 'properties': [{'key': k, 'value': v} for k, v in props.items()]})
        rows.append(listing_row)
        nodes.append({'componentCode': 'SKU', 'value': [{'componentCode': 'VenderCategoryValue', 'value': sale}]})
    listing = {'source': {'sku': first, 'spu': source_pid}, 'skus': rows, 'category': {'id': cat},
               'product': {'title': title, 'itemNumber': item, 'saleAttributeComponents': axes}}
    _save(directory / 'source.shop.json', {'store': source_shop})
    _save(folder / 'manifest.json', {'sourceSku': first, 'sourceSpu': source_pid, 'sourceVenderId': '',
                                     'variants': list(reversed(variants))})
    _save(folder / 'listing.json', listing)
    _save(folder / '.pipeline/listing.uploaded.json', {**listing, 'skus': list(reversed(rows))})
    body = archive / 'publish-body.json'
    components = [{'componentCode': 'WareTitle', 'value': title}, {'componentCode': 'WareItemnum', 'value': item},
                  {'componentCode': 'SKUS', 'value': list(reversed(nodes))}]
    _save(body, {'scene': 'pop', 'schema': json.dumps(components), 'productApplyDTO': {'categoryDTO': {'lastCategoryId': cat}}})
    response = archive / 'publish-response.json'
    _save(response, {'success': True, 'data': {'productId': target_pid, 'applyId': '9917'}})
    state = member / 'state' / (first + '.json')
    _save(state, {'store': target_shop, 'sourceSpu': source_pid, 'sourceSku': first, 'productId': target_pid,
                  'applyId': '9917', 'payloadSha256': sha256(body.read_bytes()).hexdigest(), 'folder': str(folder),
                  'listing': str(folder / 'listing.json'), 'uploadedListing': str(folder / '.pipeline/listing.uploaded.json'),
                  'publishResponse': str(response), 'payloads': {'paths': {'publish': str(body)}}})
    return state


class ReadOnlyAliasEvidenceTests(unittest.TestCase):
    def setUp(self):
        import sys
        root = Path(__file__).resolve().parents[1]
        if (root / 'scripts/merchant.py').is_file():
            sys.path.insert(0, str(root))
            from heideng_merchant import read_only_alias_evidence as adapter, pop_copy_pairing as pairing
        else:
            sys.path.insert(0, str(root / 'scripts'))
            from pop_copy import read_only_alias_evidence as adapter, pop_copy_pairing as pairing
        self.load = adapter.load_read_only_alias_evidence
        self.pairing = pairing
        self.freeze = pairing.freeze_copy
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source_shop = {'shopId': '11', 'venderId': '111', 'shopName': 'Source', 'profile': 'fixture-source'}
        self.target_shop = {'shopId': '12', 'venderId': '112', 'shopName': 'Target', 'profile': 'fixture-target'}
        self.source = {'productInfo': {'productId': 701, 'shopId': 11, 'venderId': 111}, 'skuList': []}
        self.target = {'productInfo': {'productId': 802, 'shopId': 12, 'venderId': 112}, 'skuList': []}
        self.pairs = {'801': '403', '802': '401'}
        for i, (source_sku, target_sku) in enumerate(self.pairs.items(), 1):
            for detail, sid, alias in [(self.source, source_sku, f'【Fixture {i}】'), (self.target, target_sku, f'Fixture {i}')]:
                detail['skuList'].append({'skuId': sid, 'outerId': 'REPEATED',
                                          'saleAttrs': [{'dim': 1, 'attrId': 51, 'attrName': 'Style',
                                                         'attrValues': str(i), 'attrValueAlias': alias}]})
        self.state = write_history(self.directory, self.source, self.target, self.source_shop, self.target_shop, self.pairs)

    def result(self):
        return self.load(self.directory, self.freeze(self.source_shop, self.target_shop, self.source), self.target)

    def test_evidence_pairs_belong_only_to_the_read_only_report(self):
        from importlib import import_module
        compare = import_module(self.pairing.__package__ + '.read_only_alias_pairs').compare_read_only_aliases
        frozen = self.freeze(self.source_shop, self.target_shop, self.source)
        strict = self.pairing.pair_frozen_target_skus(frozen, self.target)
        self.assertFalse(strict['pairs'])
        report, _, _ = compare(self.pairing.sku_rows(self.source, 701), self.pairing.sku_rows(self.target, 802),
                               strict, self.result())
        self.assertEqual(report['pairs'], self.pairs)
        self.assertFalse(strict['pairs'])
        self.assertFalse(self.pairing.pair_frozen_target_skus(frozen, self.target)['pairs'])

    def test_binds_rows_through_mapping_ids_and_checks_a_relocated_member(self):
        original = self.result()
        self.assertEqual(original['status'], 'verified', original)
        self.assertEqual(original['rows'], {'801': {'values': {'51': 'Fixture 1'}}, '802': {'values': {'51': 'Fixture 2'}}})
        member = self.state.parent.parent
        member.rename(member.parent / ('_stale2_' + member.name))
        moved = self.result()
        self.assertEqual(moved['rows'], original['rows'])
        self.assertIn('_stale2_', moved['receipts'][0]['bodyFile'])

    def test_unverified_body_or_target_response_cannot_authorize_a_substitution(self):
        record = json.loads(self.state.read_bytes())
        body = Path(record['payloads']['paths']['publish'])
        body.write_bytes(body.read_bytes() + b' ')
        self.assertEqual(self.result()['rows'], {})
        record['payloadSha256'] = sha256(body.read_bytes()).hexdigest()
        _save(self.state, record)
        response = Path(record['publishResponse'])
        _save(response, {'success': True, 'data': {'productId': '999', 'applyId': '9917'}})
        self.assertEqual(self.result()['status'], 'needs-evidence')

    def test_both_shop_bindings_source_facts_and_uploaded_sku_mapping_must_match(self):
        for case in ('source-shop', 'target-shop', 'source-alias', 'ambiguous-mapping', 'external-pointer'):
            with self.subTest(case=case):
                base = self.directory / case
                source = deepcopy(self.source)
                state = write_history(base, source, self.target, self.source_shop, self.target_shop, self.pairs)
                rec = json.loads(state.read_bytes())
                if case == 'source-shop':
                    _save(base / 'source.shop.json', {'store': self.target_shop})
                elif case == 'source-alias':
                    source['skuList'][0]['saleAttrs'][0]['attrValueAlias'] = 'Changed'
                elif case == 'ambiguous-mapping':
                    uploaded = Path(rec['uploadedListing'])
                    edited = json.loads(uploaded.read_bytes())
                    edited['skus'][0]['styleMappingId'] = edited['skus'][1]['styleMappingId']
                    _save(uploaded, edited)
                elif case == 'external-pointer':
                    rec['publishResponse'] = str(self.directory.parent / 'external.json')
                    _save(state, rec)
                else:
                    rec['store'] = self.source_shop
                    _save(state, rec)
                result = self.load(base, self.freeze(self.source_shop, self.target_shop, source), self.target)
                self.assertEqual((result['status'], result['rows']), ('needs-evidence', {}))


if __name__ == '__main__':
    unittest.main()
