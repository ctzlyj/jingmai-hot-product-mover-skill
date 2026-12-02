import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from pop_copy.sale_group_audit import audit_sale_groups, target_sale_values


SHOP = {'shopId': '12', 'venderId': '112', 'profile': 'synthetic-target', 'shopName': 'Fixture'}
# A modular desk lamp comes in four configurations and two plug types.
# IDs, alphabetical labels and raw enumeration all differ from the displayed sequence.
VALUES = [('V9', 'Orbit', 30), ('V2', 'Atlas', 50), ('V7', 'Zoom', 65), ('V4', 'Maple', 99)]


def fixture_product():
    rows = []
    for n, (value_id, alias, rank) in enumerate(VALUES):
        for plug in (1, 2):
            attrs = [{'dim': 1, 'attrId': 51, 'attrName': 'Configuration', 'attrValues': value_id,
                      'attrValueAlias': alias, 'attrValuesSeqNo': rank},
                     {'dim': 2, 'attrId': 62, 'attrName': 'Plug', 'attrValues': f'P{plug}',
                      'attrValueAlias': f'Type {plug}', 'attrValuesSeqNo': plug}]
            rows.append({'productId': 802, 'skuId': 901 - 10 * n - plug, 'saleAttrs': attrs})
    return {'productInfo': {'productId': 802, 'shopId': 12, 'venderId': 112}, 'skuList': list(reversed(rows))}


def rule(name, grouped):
    return {'name': name, 'dimension': 1, 'attrId': '51', 'groups': [
        {'label': label, 'valueIds': ids} for label, ids in grouped]}


def config():
    return {'targetShopId': '12', 'targetVenderId': '112', 'targetProductId': '802', 'rules': [
        rule('kit', [('lamp only', ['V4', 'V7']), ('with arm', ['V2', 'V9'])]),
        rule('mount', [('magnetic', ['V9', 'V7']), ('nonmagnetic', ['V4', 'V2'])])]}


def audit(rules, product=None):
    return audit_sale_groups(rules, SHOP, '802', fixture_product() if product is None else product)


class GroupAuditTests(unittest.TestCase):
    def test_each_merchant_rule_is_independent_and_uses_target_value_ids_and_ranks(self):
        rules, item = config(), fixture_product()
        original = copy.deepcopy((rules, item))
        result = audit(rules, item)
        self.assertEqual((rules, item), original)
        self.assertEqual(result['platformWrites'], 0)
        self.assertEqual(result['status'], 'different')
        kit, mount = result['rules']
        self.assertEqual(kit['status'], 'verified')
        self.assertEqual(kit['orderedValueIds'], ['V9', 'V2', 'V7', 'V4'])
        self.assertEqual(kit['observedGroupRuns'], ['with arm', 'lamp only'])
        self.assertEqual(mount['splitGroups'], ['magnetic', 'nonmagnetic'])
        rules['rules'][1]['groups'] = [{'label': 'magnetic', 'valueIds': ['V9']},
                                       {'label': 'nonmagnetic', 'valueIds': ['V4', 'V7', 'V2']}]
        self.assertEqual(audit(rules, item)['status'], 'verified')

    def test_target_value_inventory_exposes_only_observed_ids_names_ranks_and_structure(self):
        product = fixture_product()
        props = '[{"id":"mount","value":"left"}]'
        for row in product['skuList']:
            if row['saleAttrs'][0]['attrValues'] == 'V9':
                row['saleAttrs'][0]['templateSkuProps'] = props
        result = target_sale_values(product, 802)
        self.assertEqual(result['status'], 'verified')
        config_axis, plug_axis = result['axes']
        self.assertEqual((config_axis['dimension'], config_axis['attrId'], config_axis['name']),
                         (1, '51', 'Configuration'))
        self.assertEqual(config_axis['orderedValueIds'], ['V9', 'V2', 'V7', 'V4'])
        self.assertEqual([(v['valueId'], v['displayName'], v['attrValuesSeqNo']) for v in config_axis['values']], VALUES)
        self.assertEqual(config_axis['values'][0]['templateSkuProps'], [{'id': 'mount', 'value': 'left'}])
        self.assertEqual(plug_axis['orderedValueIds'], ['P1', 'P2'])
        self.assertEqual(target_sale_values(product, 803)['axes'], [])

    def test_ambiguous_values_remain_visible_without_claiming_a_display_order(self):
        for field, value in [('attrValuesSeqNo', None), ('attrValues', None), ('attrValueAlias', 'Orbit')]:
            with self.subTest(field=field):
                product = fixture_product()
                for row in product['skuList']:
                    attr = row['saleAttrs'][0]
                    if attr['attrValues'] == 'V7':
                        attr[field] = value
                result = target_sale_values(product, 802)
                config_axis, plug_axis = result['axes']
                self.assertEqual(result['status'], 'needs-evidence')
                self.assertEqual(config_axis['status'], 'needs-evidence')
                self.assertIsNone(config_axis['orderedValueIds'])
                self.assertTrue(config_axis['reason'])
                self.assertEqual(len(config_axis['values']), 4)
                self.assertEqual(plug_axis['status'], 'verified')

    def test_missing_value_unclassified_value_and_wrong_scope_cannot_pass(self):
        rules = config()
        rules['rules'] = rules['rules'][:1]
        item = fixture_product()
        item['skuList'] = [r for r in item['skuList'] if r['saleAttrs'][0]['attrValues'] != 'V2']
        missing = audit(rules, item)['rules'][0]
        self.assertEqual((missing['status'], missing['missingValueIds']), ('different', ['V2']))
        rules['rules'][0]['groups'][0]['valueIds'].remove('V7')
        unknown = audit(rules)['rules'][0]
        self.assertEqual((unknown['status'], unknown['unclassifiedValueIds']), ('needs-evidence', ['V7']))
        for field in ('targetShopId', 'targetVenderId', 'targetProductId'):
            with self.subTest(field=field):
                self.assertEqual(audit({**rules, field: '999'})['status'], 'needs-evidence')
        for field in ('shopId', 'venderId', 'productId'):
            with self.subTest(live_field=field):
                corrupted = fixture_product()
                corrupted['productInfo'][field] = 999
                self.assertFalse(audit(rules, corrupted)['rules'])

    def test_an_unobserved_or_ambiguous_rank_or_identity_is_not_a_match(self):
        rules = config()
        rules['rules'] = rules['rules'][:1]
        for field, replacement in [('attrValuesSeqNo', None), ('attrValuesSeqNo', 30),
                                   ('attrValues', None), ('attrValues', 'V9'), ('attrValueAlias', 'Orbit')]:
            with self.subTest(field=field, replacement=replacement):
                product = fixture_product()
                for row in product['skuList']:
                    attr = row['saleAttrs'][0]
                    if attr['attrValues'] == 'V7':
                        attr[field] = replacement
                self.assertEqual(audit(rules, product)['status'], 'needs-evidence')
        product = fixture_product()
        product['skuList'] = product['skuList'][:1]
        del product['skuList'][0]['saleAttrs'][0]['attrValuesSeqNo']
        self.assertEqual(audit(rules, product)['status'], 'needs-evidence')

    def test_duplicate_declarations_and_missing_axis_are_explicit_gaps(self):
        good = config()['rules'][0]
        for broken in [[], [good, good], [{**good, 'dimension': 3}], [{**good, 'attrId': '62'}],
                       [rule('kit', [('same label', ['V9']), ('same label', ['V2'])])],
                       [rule('kit', [('one', ['V9', 'V2']), ('two', ['V2', 'V7', 'V4'])])]]:
            with self.subTest(case=broken):
                self.assertEqual(audit({**config(), 'rules': broken})['status'], 'needs-evidence')


if __name__ == '__main__':
    unittest.main()
