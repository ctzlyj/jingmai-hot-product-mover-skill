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
    gaps = {}
    unranked = {}
    for sid, row in rows.items():
        specs = _specs(row)
        if specs is None or (not specs and len(rows) > 1):
            gaps[None] = f'SKU {sid} 销售维度不完整，需回读原规格及其排序'
            continue
        attrs = {str(a['attrId']): a for a in row['saleAttrs']}
        if len(attrs) != len(specs):
            gaps[None] = f'SKU {sid} 不同销售维度使用同一属性编号，需核对完整规格'
            continue
        point = {}
        for spec in specs:
            axis = (spec['dimension'], spec['attrId'])
            alias = spec['value']
            raw = attrs[axis[1]]
            rank = _number(raw.get('attrValuesSeqNo'), True)
            if rank is None:
                unranked[axis] = sid
                if raw.get('attrValuesSeqNo') not in (None, ''):
                    gaps[axis] = f'SKU {sid} 的销售属性 {axis[1]} 排序回执无效'
            earlier = positions[axis].setdefault(alias, rank)
            if earlier is None:
                positions[axis][alias] = rank
            elif rank is not None and earlier != rank:
                gaps[axis] = f'销售属性 {axis[1]} 同一规格值的排序回执冲突'
            # The receiving editor allocates new value IDs. Inside one shop its original
            # IDs and structured selections must still identify the same value uniquely.
            if raw.get('attrValues') not in (None, ''):
                value_id = str(raw['attrValues'])
                if (value_ids.setdefault((axis, alias), value_id) != value_id or
                        aliases.setdefault((axis, value_id), alias) != alias):
                    gaps[axis] = f'销售属性 {axis[1]} 的值编号和显示名称不能一一对应'
            if spec.get('templateSkuProps'):
                signature = _spec_signature([spec])
                if signature is None or structures.setdefault((axis, alias), signature) != signature:
                    gaps[axis] = f'销售属性 {axis[1]} 同名规格的结构化分项不能唯一对应'
            point[axis] = alias
        coordinates[sid] = point
    for sid, point in coordinates.items():
        for absent in positions.keys() - point.keys():
            gaps[absent] = f'SKU {sid} 缺少销售属性 {absent[1]}，需核对完整规格'
    orders = {}
    for axis in sorted(positions):
        ranks = positions[axis]
        if axis in unranked and len(ranks) > 1:
            gaps[axis] = f'SKU {unranked[axis]} 的销售属性 {axis[1]} 缺少有效排序 attrValuesSeqNo'
        elif len(set(ranks.values())) != len(ranks):
            gaps[axis] = f'销售属性 {axis[1]} 的不同规格值共用同一位次，需核对原排序'
        if axis not in gaps:
            orders[axis] = sorted(ranks, key=ranks.get)
    return orders, coordinates, gaps


def publication_rows(rows):
    """Introduce the next value on every axis before any later value, moving entire SKU rows."""
    orders, points, gaps = observed_order(rows)
    if gaps:
        raise ValueError('；'.join(gaps.values()))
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
    left, _, left_gaps = observed_order(source_rows)
    right, _, right_gaps = observed_order(target_rows)
    checks = []
    axes = (left.keys() | right.keys() | left_gaps.keys() | right_gaps.keys()) - {None}
    if None in left_gaps or None in right_gaps:
        checks.append({'field': 'saleValueOrder', 'status': 'needs-evidence',
                       'source': left_gaps.get(None), 'target': right_gaps.get(None)})
    for dim, attr_id in sorted(axes):
        axis = (dim, attr_id)
        expected, actual = left.get(axis), right.get(axis)
        check = {'field': f'saleValueOrder.{dim}.{attr_id}', 'source': expected, 'target': actual,
                 'status': 'verified' if expected == actual else 'different'}
        for side, gaps in (('source', left_gaps), ('target', right_gaps)):
            if axis in gaps or None in gaps:
                check[side + 'EvidenceGap'] = gaps.get(axis) or gaps[None]
                check['status'] = 'needs-evidence'
        checks.append(check)
    return checks
