import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from pop_copy.sale_value_order import compare_orders, publication_rows


def matrix(points):
    rows = {}
    for sid, x, y in points:
        attrs = []
        for dim, rank in enumerate((x, y), 1):
            attrs.append({'dim': dim, 'attrId': 90 + dim, 'attrName': f'Axis {dim}',
                          'attrValues': f'v{dim}-{rank}', 'attrValueAlias': f'Choice {10 - rank}',
                          'attrValuesSeqNo': rank * 5})
        rows[sid] = {'skuId': sid, 'saleAttrs': attrs}
    return rows


class ValueOrderTests(unittest.TestCase):
    def test_sparse_rows_can_unlock_an_earlier_axis_without_reordering_its_values(self):
        rows = matrix([('41', 0, 2), ('18', 1, 1), ('96', 1, 0), ('57', 0, 0)])
        self.assertEqual(publication_rows(rows), ['57', '96', '18', '41'])

    def test_sparse_matrix_without_a_compatible_first_row_is_not_writable(self):
        with self.assertRaisesRegex(ValueError, 'SKU 组合'):
            publication_rows(matrix([('31', 0, 1), ('21', 1, 0)]))

    def test_ambiguous_positions_or_value_identities_are_never_verified(self):
        source = matrix([('41', 0, 0), ('19', 0, 1), ('28', 1, 1)])
        for problem in ('missing-rank', 'conflicting-rank', 'tie', 'missing-axis',
                        'duplicate-alias', 'duplicate-value-id', 'structured-collision'):
            with self.subTest(problem=problem):
                target = copy.deepcopy(source)
                first, repeated, other = [row['saleAttrs'][0] for row in target.values()]
                if problem == 'missing-rank':
                    first.pop('attrValuesSeqNo')
                elif problem == 'conflicting-rank':
                    repeated['attrValuesSeqNo'] = 7
                elif problem == 'tie':
                    other['attrValuesSeqNo'] = first['attrValuesSeqNo']
                elif problem == 'missing-axis':
                    target['41']['saleAttrs'].pop()
                elif problem == 'duplicate-alias':
                    repeated['attrValues'] = 'different-id'
                elif problem == 'duplicate-value-id':
                    other['attrValues'] = first['attrValues']
                else:
                    first['templateSkuProps'] = [{'id': 'width', 'value': '2'}]
                    repeated['templateSkuProps'] = [{'id': 'width', 'value': '3'}]
                with self.assertRaises(ValueError):
                    publication_rows(target)
                self.assertIn('needs-evidence', [check['status'] for check in compare_orders(source, target)])

    def test_renumbering_value_ids_and_gaps_between_ranks_do_not_change_relative_order(self):
        source = matrix([('41', 1, 0), ('19', 0, 1), ('28', 0, 0)])
        target = copy.deepcopy(source)
        for row in target.values():
            for axis in row['saleAttrs']:
                axis['attrValues'] = 'other-shop-' + axis['attrValues']
                axis['attrValuesSeqNo'] = (axis['attrValuesSeqNo'] + 1) * 8
        self.assertEqual([c['status'] for c in compare_orders(source, target)], ['verified', 'verified'])

    def test_a_single_value_has_no_relative_position_to_prove(self):
        source = matrix([('41', 0, 0), ('19', 0, 1)])
        target = copy.deepcopy(source)
        for row in target.values():
            row['saleAttrs'][0].pop('attrValuesSeqNo')
        self.assertEqual([c['status'] for c in compare_orders(source, target)], ['verified', 'verified'])
