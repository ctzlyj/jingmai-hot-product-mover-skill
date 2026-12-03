"""Check merchant-declared value groups against one verified product's sale order, without writing."""
from collections import Counter
from copy import deepcopy
import json
from itertools import groupby

from .pop_copy_pairing import _number, _product_id, _shop, sku_rows
from .sale_value_order import observed_order


def _id(value):
    if type(value) not in (str, int):
        raise ValueError('缺少明确的编号')
    value = str(value)
    if not value or value.strip() != value:
        raise ValueError('编号为空或含首尾空白')
    return value


def _name(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('规则名和组名必须明确')
    return value.strip()


def _assignments(groups):
    if not isinstance(groups, list) or not groups:
        raise ValueError('规则没有分组')
    members = {}
    labels = set()
    for group in groups:
        label = _name(group.get('label'))
        ids = group.get('valueIds')
        if label in labels or not isinstance(ids, list) or not ids:
            raise ValueError('组名重复或分组缺少值编号')
        labels.add(label)
        for raw in ids:
            value_id = _id(raw)
            if value_id in members:
                raise ValueError('同一规则重复指定值编号 ' + value_id)
            members[value_id] = label
    return members


def _axis_ids(rows):
    """Reuse the copy order reader's ID, rank, alias and structure consistency checks."""
    orders, _, gaps = observed_order(rows)
    ids_by_alias = {}
    for row in rows.values():
        for attr in row.get('saleAttrs') or []:
            dimension = attr.get('indexId') or attr.get('dim') or (1 if len(row['saleAttrs']) == 1 else None)
            axis = (_number(dimension, True), str(attr.get('attrId') or ''))
            if axis not in orders:
                continue
            try:
                value_id = _id(attr.get('attrValues'))
            except ValueError:
                gaps[axis] = '目标属性值缺少可与分组清单核对的值编号'
                continue
            if _number(attr.get('attrValuesSeqNo'), True) is None:
                gaps[axis] = '目标属性值缺少有效排序 attrValuesSeqNo'
            ids_by_alias.setdefault(axis, {})[attr['attrValueAlias']] = value_id
    return {axis: [ids_by_alias[axis][alias] for alias in values]
            for axis, values in orders.items() if axis not in gaps}, gaps


def target_sale_values(target_detail, target_product_id):
    """Inventory target-local IDs from the same verified detail used for comparison."""
    pid = str(target_product_id)
    result = {'targetProductId': pid, 'status': 'needs-evidence', 'axes': []}
    try:
        rows = sku_rows(target_detail, _id(target_product_id))
        orders, gaps = _axis_ids(rows)
        observations = {}
        names = {}
        for row in rows.values():
            attrs = row.get('saleAttrs') or []
            for attr in attrs:
                dim = attr.get('indexId') or attr.get('dim') or (1 if len(attrs) == 1 else None)
                axis = (_number(dim, True), str(attr.get('attrId') or ''))
                if not axis[0] or not axis[1]:
                    continue
                name = attr.get('attrName')
                if isinstance(name, str) and name.strip():
                    names.setdefault(axis, set()).add(name)
                try:
                    value_id = _id(attr.get('attrValues'))
                except ValueError:
                    value_id = None
                record = {'valueId': value_id, 'displayName': attr.get('attrValueAlias'),
                          'attrValuesSeqNo': attr.get('attrValuesSeqNo')}
                props = attr.get('templateSkuProps')
                if props:
                    if isinstance(props, str):
                        try:
                            props = json.loads(props)
                        except ValueError:
                            props = None
                    if isinstance(props, list):
                        record['templateSkuProps'] = deepcopy(props)
                # Preserve distinct observations in ambiguous cases rather than overwriting a conflicting value.
                fingerprint = json.dumps(record, sort_keys=True, ensure_ascii=False)
                observations.setdefault(axis, {})[fingerprint] = record
        for axis, records in sorted(observations.items()):
            axis_names = names.get(axis, set())
            reason = gaps.get(axis) or gaps.get(None)
            if len(axis_names) != 1:
                reason = reason or '目标维度名称不唯一或缺失'
            order = None if reason else orders.get(axis)
            values = list(records.values())
            entry = {'dimension': axis[0], 'attrId': axis[1], 'name': next(iter(axis_names)) if len(axis_names) == 1 else None,
                     'status': 'needs-evidence', 'orderedValueIds': order, 'values': values}
            if order is None:
                entry['reason'] = reason or '该销售维度的值顺序尚未取得'
            else:
                by_id = {}
                for record in values:
                    key = record['valueId']
                    if key not in by_id or 'templateSkuProps' in record:
                        by_id[key] = record
                entry.update(status='verified', values=[by_id[key] for key in order])
            result['axes'].append(entry)
        if None in gaps:
            result['reason'] = gaps[None]
        elif not observations:
            result['reason'] = '目标商品没有可辨认的销售维度'
        elif all(axis['status'] == 'verified' for axis in result['axes']):
            result['status'] = 'verified'
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        result['reason'] = str(error)
    return result


def _check_rule(rule, orders, gaps):
    name = _name(rule.get('name'))
    dim = _number(rule.get('dimension'), True)
    attr_id = _id(rule.get('attrId'))
    if not dim:
        raise ValueError('规则未指定有效的销售维度')
    axis = (dim, attr_id)
    result = {'name': name, 'dimension': dim, 'attrId': attr_id, 'status': 'needs-evidence'}
    try:
        members = _assignments(rule.get('groups'))
    except (ValueError, AttributeError) as error:
        return {**result, 'reason': str(error)}
    if None in gaps or axis in gaps or axis not in orders:
        return {**result, 'reason': gaps.get(axis) or gaps.get(None) or '目标商品缺少该销售维度'}
    ordered = orders[axis]
    missing = sorted(members.keys() - set(ordered))
    unknown = [value_id for value_id in ordered if value_id not in members]
    result.update(orderedValueIds=ordered, missingValueIds=missing, unclassifiedValueIds=unknown)
    if missing or unknown:
        if missing:
            result['status'] = 'different'
        return result
    runs = [label for label, _ in groupby(members[value_id] for value_id in ordered)]
    split = [label for label, count in Counter(runs).items() if count > 1]
    result.update(status='different' if split else 'verified', observedGroupRuns=runs, splitGroups=split)
    return result


def audit_sale_groups(grouping, target_shop, target_product_id, target_detail):
    """Each rule covers every live value on one axis. The group declaration order is immaterial."""
    result = {'status': 'needs-evidence', 'classificationBasis': 'declared-value-ids', 'rules': [], 'platformWrites': 0}
    try:
        shop = _shop(target_shop)
        pid = _id(target_product_id)
        if (_product_id(shop, target_detail) != pid or _id(grouping.get('targetProductId')) != pid or
                _id(grouping.get('targetShopId')) != shop['shopId'] or
                _id(grouping.get('targetVenderId')) != shop['venderId']):
            raise ValueError('分组清单与当前目标店铺或商品不一致')
        rules = grouping.get('rules')
        if not isinstance(rules, list) or not rules:
            raise ValueError('缺少本商品的明确分组规则')
        names = [_name(rule.get('name')) for rule in rules]
        if len(set(names)) != len(names):
            raise ValueError('分组规则名称重复')
        orders, gaps = _axis_ids(sku_rows(target_detail, pid))
        result['rules'] = [_check_rule(rule, orders, gaps) for rule in rules]
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        return {**result, 'reason': str(error)}
    statuses = {rule['status'] for rule in result['rules']}
    if 'different' in statuses:
        result['status'] = 'different'
    elif statuses == {'verified'}:
        result['status'] = 'verified'
    return result
