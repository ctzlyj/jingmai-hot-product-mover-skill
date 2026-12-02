"""Preserve each sale axis's explicit value order when the editor enumerates new SKU rows."""
from collections import defaultdict
from heapq import heappop, heappush

from .pop_copy_pairing import _number, _spec_signature, _specs


def observed_order(rows):
    """Return ordered aliases and each SKU's coordinates; skuList enumeration is not display evidence."""
    positions = defaultdict(dict)
    value_ids = {}
    aliases = {}
    structures = {}
    coordinates = {}
    for sid, row in rows.items():
        specs = _specs(row)
        if specs is None or (not specs and len(rows) > 1):
            raise ValueError(f'SKU {sid} 销售维度不完整，需回读原规格及其排序')
        attrs = {str(a['attrId']): a for a in row['saleAttrs']}
        if len(attrs) != len(specs):
            raise ValueError(f'SKU {sid} 不同销售维度使用同一属性编号，需核对完整规格')
        point = {}
        for spec in specs:
            axis = (spec['dimension'], spec['attrId'])
            alias = spec['value']
            raw = attrs[axis[1]]
            rank = _number(raw.get('attrValuesSeqNo'), True)
            if rank is None:
                raise ValueError(f'SKU {sid} 的销售属性 {axis[1]} 缺少有效排序 attrValuesSeqNo')
            if positions[axis].setdefault(alias, rank) != rank:
                raise ValueError(f'销售属性 {axis[1]} 同一规格值的排序回执冲突')
            # The receiving editor allocates new value IDs. Inside one shop its original
            # IDs and structured selections must still identify the same value uniquely.
            if raw.get('attrValues') not in (None, ''):
                value_id = str(raw['attrValues'])
                if (value_ids.setdefault((axis, alias), value_id) != value_id or
                        aliases.setdefault((axis, value_id), alias) != alias):
                    raise ValueError(f'销售属性 {axis[1]} 的值编号和显示名称不能一一对应')
            if spec.get('templateSkuProps'):
                signature = _spec_signature([spec])
                if signature is None or structures.setdefault((axis, alias), signature) != signature:
                    raise ValueError(f'销售属性 {axis[1]} 同名规格的结构化分项不能唯一对应')
            point[axis] = alias
        coordinates[sid] = point
    axes = sorted(positions)
    for sid, point in coordinates.items():
        if point.keys() != positions.keys():
            raise ValueError(f'SKU {sid} 销售维度与同商品其他规格不一致，需核对完整规格')
    orders = {}
    for axis in axes:
        ranks = positions[axis]
        if len(set(ranks.values())) != len(ranks):
            raise ValueError(f'销售属性 {axis[1]} 的不同规格值共用同一位次，需核对原排序')
        orders[axis] = sorted(ranks, key=ranks.get)
    return orders, coordinates


def publication_rows(rows):
    """Introduce the next value on every axis before any later value, moving entire SKU rows."""
    orders, points = observed_order(rows)
    axes = list(orders)
    ranks = {axis: {value: i for i, value in enumerate(order)} for axis, order in orders.items()}
    # A sparse matrix may require a different row to introduce an axis value first.
    # Each predecessor's first appearance permanently unlocks its waiting rows.
    waiting = defaultdict(list)
    remaining = {}
    ready = []
    for index, (sid, point) in enumerate(points.items()):
        coords = tuple(ranks[axis][point[axis]] for axis in axes)
        item = (coords, index, sid)
        remaining[sid] = sum(rank > 0 for rank in coords)
        if remaining[sid] == 0:
            heappush(ready, item)
        for dim, rank in enumerate(coords):
            if rank > 0:
                waiting[dim, rank - 1].append(item)
    result = []
    while ready:
        coords, _, sid = heappop(ready)
        result.append(sid)
        for dim, rank in enumerate(coords):
            for item in waiting.pop((dim, rank), ()):
                dependent = item[2]
                remaining[dependent] -= 1
                if remaining[dependent] == 0:
                    heappush(ready, item)
    if len(result) != len(rows):
        raise ValueError('现有 SKU 组合无法依次呈现每个销售维度的源顺序，需核对可用的独立维度排序入口')
    return result


def compare_orders(source_rows, target_rows):
    results = {}
    gaps = {}
    for side, rows in (('source', source_rows), ('target', target_rows)):
        try:
            results[side], _ = observed_order(rows)
        except ValueError as error:
            gaps[side] = str(error)
    if gaps:
        return [{'field': 'saleValueOrder', 'status': 'needs-evidence', 'source': gaps.get('source'),
                 'target': gaps.get('target')}]
    left, right = results['source'], results['target']
    checks = []
    for dim, attr_id in sorted(left.keys() | right.keys()):
        axis = (dim, attr_id)
        expected, actual = left.get(axis), right.get(axis)
        checks.append({'field': f'saleValueOrder.{dim}.{attr_id}', 'source': expected, 'target': actual,
                       'status': 'verified' if expected == actual else 'different'})
    return checks
