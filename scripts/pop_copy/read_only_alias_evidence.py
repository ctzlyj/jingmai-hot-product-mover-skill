"""Recover per-source-SKU submitted sale aliases from an accepted legacy publication. Read only."""
import json
from pathlib import Path
import re

from . import pop_copy_pairing as pairing
from .safety import SafetyError, file_sha, read_json, safe_join
from .shop_copy_history import _accepted_publication, _state_files


class EvidenceGap(ValueError):
    pass


def _require(condition, message):
    if not condition:
        raise EvidenceGap(message)


def _indexed(rows, key):
    result = {}
    for row in rows:
        identity = str(row[key])
        _require(identity and identity not in result, '历史回执缺少唯一的标识')
        result[identity] = row
    return result


def _same_shop(record, shop):
    return isinstance(record, dict) and all(str(record.get(k, '')) == str(shop[k]) for k in ('shopId', 'venderId', 'profile'))


def _folder(directory, state_file, state, source_id):
    member = state_file.parent.parent
    recorded = Path(state['folder'])
    if not recorded.is_absolute():
        recorded = member / recorded
    # The historic runner sometimes renamed an entire member to _stale2_<sourceId>.
    # Only rebase that single recorded member name; every artifact below is read inside this member.
    original_member = member
    if re.fullmatch(r'_stale[0-9]*_' + re.escape(source_id), member.name):
        original_member = member.parent / source_id
    _require(recorded.parent == original_member and recorded.name not in ('.', '..'), '历史任务中的商品目录与原成员不符')
    for field, suffix in [('listing', 'listing.json'), ('uploadedListing', '.pipeline/listing.uploaded.json'),
                          ('publishResponse', '.pipeline/publish/publish-response.json')]:
        pointer = Path(state[field])
        _require(pointer in (Path(suffix), recorded / suffix), '历史发布文件不属于此商品的原发布目录')
    publish_pointer = Path(state['payloads']['paths']['publish'])
    suffix = Path('.pipeline/publish/publish-body.json')
    _require(publish_pointer in (suffix, recorded / suffix), '历史发布正文指针不符')
    return safe_join(directory, (member.relative_to(directory) / recorded.name).as_posix())


def _source_mapping(listing, variants, source_rows, portal):
    _require(str(listing['source']['spu']) == str(portal['sourceSpu']) and
             str(listing['source']['sku']) == str(portal['sourceSku']), '历史上新清单的源商品或入口 SKU 不符')
    rows = _indexed(listing['skus'], 'sourceSku')
    _require(rows.keys() == variants.keys() == source_rows.keys(), '当前源 SKU 与历史完整清单不符')
    axes = listing['product']['saleAttributeComponents']
    _require(isinstance(axes, dict) and axes and set(axes) <= {'style', 'size'}, '旧清单没有可关联的完整销售维度')
    descriptors = {}
    for role, axis in axes.items():
        match = re.fullmatch(r'sale-prop-([1-9][0-9]*)', str(axis.get('componentCode') or ''))
        _require(match and axis.get('attrName') and match[1] not in descriptors, '历史上新清单存在不明确的销售属性')
        descriptors[match[1]] = (role, axis['attrName'])
    keys = {}
    for sid, row in rows.items():
        specs = pairing._specs(source_rows[sid])
        _require(specs and {s['attrId']: s['name'] for s in specs} == {a: desc[1] for a, desc in descriptors.items()}
                 and len({s['name'] for s in specs}) == len(specs)
                 and variants[sid]['sourceAttributes'] == {s['name']: s['value'] for s in specs},
                 '源商品当前完整规格与原始采集清单不符')
        key = tuple(sorted((aid, str(row[role + 'MappingId'])) for aid, (role, _) in descriptors.items()))
        _require(all(mid not in ('', 'None') for _, mid in key) and key not in keys, '发布映射编号不足以唯一关联源 SKU')
        keys[key] = sid
    return descriptors, keys


def _submitted_rows(body, keys, descriptors, source_rows):
    components = _indexed(json.loads(body['schema']) if isinstance(body['schema'], str) else body['schema'], 'componentCode')
    evidence = {}
    for node in components['SKUS']['value']:
        _require(node.get('componentCode') == 'SKU', '实际发布正文的 SKU 节点不完整')
        inner = _indexed(node['value'], 'componentCode')
        attrs = _indexed(inner['VenderCategoryValue']['value'], 'componentCode')
        _require(set(attrs) == {'sale-prop-' + aid for aid in descriptors}, '实际发布正文缺少或新增销售维度')
        mids, values, dims = [], {}, {}
        for aid, (_, name) in descriptors.items():
            props = {k: p.get('value') for k, p in _indexed(attrs['sale-prop-' + aid]['properties'], 'key').items()}
            mid, alias = props.get('mappingId'), props.get('attrValueAlias')
            _require(mid and isinstance(alias, str) and alias.startswith('[') and alias.endswith(']') and alias[1:-1].strip()
                     and props.get('attrName') == name, '原发布体的属性值或映射编号未核实')
            mids.append((aid, str(mid)))
            values[aid] = alias[1:-1]
            dims[aid] = str(props.get('index'))
        sid = keys.get(tuple(sorted(mids)))
        _require(sid and sid not in evidence, '实际发布正文与历史源 SKU 的完整映射不唯一')
        _require(dims == {s['attrId']: str(s['dimension']) for s in pairing._specs(source_rows[sid])},
                 '实际发布维度与源 SKU 不符')
        evidence[sid] = {'values': values}
    _require(evidence.keys() == source_rows.keys(), '原发布正文没有覆盖全部原 SKU')
    return evidence


def _load_member(directory, path, state, frozen, target_id, source_rows):
    source_id = frozen['sourceProductId']
    _require(str(state['sourceSku']) in source_rows and path.stem in (source_id, str(state['sourceSku'])),
             '历史任务入口 SKU 不属于选定源商品')
    folder = _folder(directory, path, state, source_id)
    manifest = read_json(safe_join(folder, 'manifest.json'))
    _require(str(manifest['sourceSpu']) == source_id and str(manifest['sourceSku']) == str(state['sourceSku'])
             and (not manifest.get('sourceVenderId') or str(manifest['sourceVenderId']) == frozen['sourceShop']['venderId']),
             '历史素材清单的源商品或供应商不符')
    variants = _indexed(manifest['variants'], 'sourceSku')
    listing = read_json(safe_join(folder, 'listing.json'))
    uploaded = read_json(safe_join(folder, '.pipeline/listing.uploaded.json'))
    descriptors, keys = _source_mapping(listing, variants, source_rows, state)
    _require((descriptors, keys) == _source_mapping(uploaded, variants, source_rows, state),
             '历史上传后上新清单的 SKU 关联与原清单冲突')
    archive = safe_join(folder, '.pipeline/publish')
    _require(_accepted_publication(archive, state, target_id, listing['product']['title'], str(listing['category']['id']),
                                   str(listing['product']['itemNumber'])), '缺少相符的原发布受理回执、正文哈希或目标商品')
    body_file = safe_join(archive, 'publish-body.json')
    rows = _submitted_rows(read_json(body_file), keys, descriptors, source_rows)
    _require(file_sha(body_file) == state['payloadSha256'], '读取过程中发布正文已变化')
    return rows, {'stateFile': path.relative_to(directory).as_posix(), 'bodyFile': body_file.relative_to(directory).as_posix(),
                  'responseFile': (archive / 'publish-response.json').relative_to(directory).as_posix(),
                  'payloadSha256': state['payloadSha256'], 'applyId': str(state['applyId'])}


def load_read_only_alias_evidence(directory, frozen, target_detail):
    """Only an accepted, hash-bound body supplies submitted aliases. Source and target stock/codes play no role."""
    result = {'status': 'not-provided' if directory is None else 'needs-evidence', 'rows': {}, 'receipts': []}
    if directory is None:
        return result
    try:
        directory = Path(directory).absolute()
        pairing._validate(frozen)
        target_id = pairing._product_id(frozen['targetShop'], target_detail)
        source_id = frozen['sourceProductId']
        source_rows = pairing.sku_rows(frozen['sourceDetail'], source_id)
        binding = read_json(safe_join(directory, 'source.shop.json'), {})
        _require(_same_shop(binding.get('store'), frozen['sourceShop']), '原任务的源店归属未得到核实')
        accepted = None
        receipts = []
        for path, _ in _state_files(directory):
            state = read_json(safe_join(directory, path.relative_to(directory).as_posix()))
            if (not isinstance(state, dict) or not state.get('payloadSha256') or str(state.get('sourceSpu')) != source_id
                    or str(state.get('productId')) != target_id or not _same_shop(state.get('store'), frozen['targetShop'])):
                continue
            rows, receipt = _load_member(directory, path, state, frozen, target_id, source_rows)
            _require(accepted is None or accepted == rows, '同一商品的多份原发布回执给出冲突的属性对应')
            accepted = rows
            receipts.append(receipt)
        _require(accepted is not None, '未找到两家店和两件商品均相符的原发布正文与回执')
        result.update(status='verified', rows=accepted, receipts=receipts)
    except (AttributeError, KeyError, OSError, SafetyError, TypeError, ValueError) as error:
        result['reason'] = str(error) if isinstance(error, EvidenceGap) else '历史文件不完整、路径无效或格式与回执不符'
    return result
