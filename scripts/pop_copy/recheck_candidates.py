"""Recheck only candidate-only rows in a saved compare-existing receipt, without a platform session."""
from collections import Counter, defaultdict
import csv
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import tempfile
from uuid import uuid4

from .pop_copy_pairing import _shop, _spec_signature, _specs
from .safety import atomic_json, safe_join
from .state import merchant_home


def register(subs):
    parser = subs.add_parser('recheck-candidates', help='仅用之前的 comparison.json 补查候选，不请求平台')
    parser.add_argument('--report', required=True, type=Path)
    parser.add_argument('--report-sha256', help='校验已知原报告 SHA256；移动的副本须提供原摘要')
    parser.add_argument('--history-dir', type=Path, help='可选的原受理正文及目标官方原申请读回归档')


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _id(value):
    _require(re.fullmatch(r'[1-9][0-9]*', str(value)), '报告中的商品或 SKU 编号不合法')
    return str(value)


def _unique_json(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs), '原回执包含重复 JSON 键')
    return result


def _load(path, expected):
    raw = path.read_bytes()
    digest = sha256(raw).hexdigest()
    if expected is not None:
        _require(re.fullmatch(r'[0-9a-fA-F]{64}', expected) and expected.lower() == digest, '原报告 SHA256 不符')
    report = json.loads(raw, object_pairs_hook=_unique_json)
    _require(isinstance(report, dict) and report.get('scope') == 'selected-product-pair'
             and report.get('pairingScope') == 'read-only-comparison' and report.get('readbackView') == 'seller-product-detail'
             and type(report.get('platformWrites')) is int and report['platformWrites'] == 0, '需要原 compare-existing 商品详情只读回执')
    original = report.get('reportFile')
    _require(isinstance(original, str) and re.search(r'/work/shop-copy-comparisons/[0-9a-f]{32}/comparison\.json$',
                                                     original.replace('\\', '/')), '缺少原 compare-existing 回执路径')
    _require(Path(original) == path.absolute() or expected is not None,
             '请选择报告登记的原件，已移动的副本请附原 SHA256')
    _require(isinstance(report.get('checkedAt'), str), '缺少原报告观察时间')
    observed = datetime.fromisoformat(report['checkedAt'].replace('Z', '+00:00'))
    _require(observed.tzinfo and observed <= datetime.now(timezone.utc), '报告没有有效的原观察时间')
    return report, digest


def _scope(report):
    source_id, target_id = (_id(report[k]) for k in ('sourceProductId', 'targetProductId'))
    _require(all(isinstance(report.get(k), dict) for k in ('sourceShop', 'targetShop')), '报告缺少两侧店铺身份')
    shops = [_shop(report[k]) for k in ('sourceShop', 'targetShop')]
    _require(source_id != target_id and shops[0]['shopId'] != shops[1]['shopId']
             and shops[0]['profile'].casefold() != shops[1]['profile'].casefold(), '原商品对的店铺或商品身份不明')
    source, occupied, assessments = {}, set(), Counter()
    claims = Counter()
    targets = report.get('targetSkuSpecifications')
    _require(isinstance(targets, dict) and targets and all(_id(t) == t for t in targets),
             '原报告缺完整逐目标 SKU 当前规格，无法离线补查')
    _require(isinstance(report.get('rows'), list), '缺少完整源商品清单')
    for row in report['rows']:
        _require(isinstance(row, dict), '源 SKU 清单格式不符')
        sid = _id(row['sourceSkuId'])
        _require(sid not in source and str(row['sourceProductId']) == source_id and str(row['targetProductId']) == target_id,
                 '报告混有重复源 SKU 或其他商品的行')
        source[sid] = row
        kind = row['pairAssessment']
        assessments[kind] += 1
        ids = row['candidateTargetSkuIds']
        _require(isinstance(ids, list) and len(ids) == len(set(ids)) and all(t in targets for t in ids), '候选目标范围不符')
        if row['pairStatus'] == 'matched':
            tid = _id(row['targetSkuId'])
            _require(kind in ('exact', 'evidenced-display-rewrite') and tid in targets and tid not in occupied and not ids,
                     '原报告已匹配目标范围重复或冲突')
            occupied.add(tid)
        else:
            _require(kind in ('candidate-only', 'ambiguous', 'unverified', 'absent-from-target-readback')
                     and row.get('targetSkuId') is None, '原报告 SKU 状态不一致')
            claims.update(ids)
    _require(len(source) == report['sourceSkuCount'] and len(targets) == report['targetSkuCount']
             and len(occupied) == report['matchedSkuCount'] and dict(assessments) == report['pairAssessments']
             and len(source) - len(occupied) == report['unmatchedSourceSkuCount']
             and len(targets) - len(occupied) == report['unmatchedTargetSkuCount'], '原报告的覆盖或已确认数量不一致')
    free = report['unmatchedTargetSkuIds']
    _require(isinstance(free, list) and len(free) == len(set(free)) and set(free) == targets.keys() - occupied,
             '原报告未匹配目标清单不完整')
    return source, targets, occupied, claims


# Only a pair of explicitly named lengths in a delimited expression can supply this proof.
# Every other character in the full alias remains part of the key, including ranges, units and package text.
_LABEL = r'(?:宽度|高度|长度|深度|厚度|宽|高|长|深|厚)'
_NUMBER = r'(?:0|[1-9][0-9]*)(?:\.[0-9]+)?'
_UNIT = r'(?:毫米|厘米|分米|米|mm|cm|dm|m)'
_EXPRESSION = re.compile(
    rf'(?<![^\s（(【\[】\]，,：:;；])(?P<subject>[\u4e00-\u9fff]{{0,16}}?)(?P<left>{_LABEL})'
    rf'(?P<a>{_NUMBER})(?P<au>{_UNIT})?(?P<separator>\*|×|[ \u3000]+)'
    rf'(?P<right>{_LABEL})(?P<b>{_NUMBER})(?P<bu>{_UNIT})(?=$|[\s）)】\]，,;；])')
_MODEL = re.compile(r'型号|货号|料号|编码|编号|机型|\b(?:model|sku)\b', re.I)


def _measure(text):
    if _MODEL.search(text):
        return None
    hits = list(_EXPRESSION.finditer(text))
    if len(hits) != 1:
        return None
    hit = hits[0]
    if hit['left'][0] == hit['right'][0] or re.search(_LABEL, hit['subject']):
        return None
    begin, end = hit.span('separator')
    return (text[:begin], text[end:]), hit.groupdict()


def _spec_axes(specs):
    if not isinstance(specs, list) or not specs or any(not isinstance(spec, dict) for spec in specs):
        return None
    axes = {}
    for spec in specs:
        dim, aid, label = spec.get('dimension'), spec.get('attrId'), spec.get('value')
        if type(dim) is not int or dim < 1 or not aid or not spec.get('name') or not isinstance(label, str) or not label.strip():
            return None
        key = dim, str(aid)
        boxes = spec.get('templateSkuProps') or []
        if not isinstance(boxes, list) or _spec_signature([spec]) is None:
            return None
        if key in axes or len({str(box['id']) for box in boxes}) != len(boxes):
            return None
        axes[key] = (label, _spec_signature([{**spec, 'value': ''}]))
    if len({dim for dim, _ in axes}) != len(axes) or len({aid for _, aid in axes}) != len(axes):
        return None
    return axes


def _coordinate(axes):
    return tuple(sorted(axes.items()))


class Catalogue:
    """An inventory of the original observations, including rows outside the recheck."""
    def __init__(self, spec_rows, raw_target=None):
        self.axes = {}
        self.coordinates = Counter()
        self.values = defaultdict(set)
        self.forms = defaultdict(set)
        self.native_ids = defaultdict(set)
        self.native_labels = defaultdict(set)
        for sid, specs in spec_rows.items():
            axes = _spec_axes(specs)
            self.axes[sid] = axes
            if axes is None:
                continue
            self.coordinates[_coordinate(axes)] += 1
            for axis, (text, shape) in axes.items():
                self.values[axis, text].add(shape)
                parsed = _measure(text)
                if parsed:
                    self.forms[axis, parsed[0]].add(text)
            if raw_target is not None:
                for attr in raw_target[sid]:
                    dim = attr.get('indexId') or attr.get('dim') or (1 if len(axes) == 1 else None)
                    axis = int(dim), str(attr['attrId'])
                    text, vid = attr['attrValueAlias'], attr.get('attrValues')
                    vid = str(vid) if vid not in (None, '') else None
                    self.native_ids[axis, text].add(vid)
                    self.native_labels[axis, vid].add(text)
        self.complete = all(axes is not None for axes in self.axes.values())


def _mappings(report):
    mappings = {}
    for row in report['aliasValueMappings']:
        _require(isinstance(row, dict), '原轴映射格式错误')
        axis = int(row['dimension']), str(row['attrId'])
        _require(axis not in mappings, '原轴映射重复')
        values = row['values']
        _require(isinstance(values, list) and all(isinstance(v, dict) for v in values), '原属性值映射格式错误')
        counts = {key: Counter(str(v.get(key)) for v in values)
                  for key in ('source', 'target', 'sourceValueId', 'targetValueId')}
        mappings[axis] = {}
        for v in values:
            if any(v.get(k) in (None, '') or counts[k][str(v[k])] != 1 for k in counts):
                continue
            basis = v.get('basis')
            if basis == 'exact-display-and-structure' and v['source'] != v['target']:
                continue
            if basis == 'verified-historical-submitted-alias' and report['aliasEvidence']['status'] != 'verified':
                continue
            if basis in ('exact-display-and-structure', 'official-structured-value-rendering', 'verified-historical-submitted-alias'):
                mappings[axis][v['source']] = v
    return mappings


def _proof(sid, tid, left, right, mappings):
    src, dst = left.axes[sid], right.axes[tid]
    if not left.complete or not right.complete:
        return None, 'incomplete-global-specifications'
    if (len(src) < 2 or src.keys() != dst.keys() or left.coordinates[_coordinate(src)] != 1
            or right.coordinates[_coordinate(dst)] != 1):
        return None, 'axes-or-combination-not-unique'
    named = None
    other = []
    for axis, (text, shape) in src.items():
        label, target_shape = dst[axis]
        ids = right.native_ids[axis, label]
        if (shape != target_shape or len(left.values[axis, text]) != 1 or len(right.values[axis, label]) != 1
                or len(ids) != 1 or None in ids):
            return None, 'incomplete-or-conflicting-axis-value'
        vid, = ids
        if len(right.native_labels[axis, vid]) != 1:
            return None, 'ambiguous-target-value-id'
        fact = {'dimension':axis[0], 'attrId':axis[1], 'sourceValue':text, 'targetValue':label, 'targetValueId':vid}
        anchor = mappings.get(axis, {}).get(text)
        if anchor and anchor['target'] == label and str(anchor['targetValueId']) == vid:
            other.append({**fact, 'basis':anchor['basis'], 'sourceValueId':anchor['sourceValueId']})
            continue
        if anchor:
            return None, 'conflicting-prior-axis-mapping'
        a, b = _measure(text), _measure(label)
        if (named or not a or not b or a[0] != b[0] or a[1]['separator'] not in ('*', '×')
                or not b[1]['separator'].isspace() or len(left.forms[axis, a[0]]) != 1 or len(right.forms[axis, b[0]]) != 1):
            return None, 'axis-without-unique-independent-proof'
        named = {**fact, 'sourceSeparator':a[1]['separator'], 'targetSeparator':b[1]['separator'],
                 'left':{'name':a[1]['left'], 'value':a[1]['a'], 'unit':a[1]['au']},
                 'right':{'name':a[1]['right'], 'value':a[1]['b'], 'unit':a[1]['bu']}}
    if not named or not other:
        return None, 'missing-named-measurement-or-independent-axis'
    return {'measurement':named, 'otherAxes':other}, None


def _write_delta(dest, result, rows):
    dest.parent.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.pending-', dir=dest.parent.parent) as pending:
        staging = Path(pending)
        with (staging / 'links.csv').open('x', encoding='utf-8-sig', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(['sourceSkuId', 'targetSkuId', 'targetUrl', 'basis', 'historicalBasis', 'historicalTargetSkuId'])
            for row in rows:
                if row['targetSkuId']:
                    prior = row.get('historicalCorroboration', {})
                    writer.writerow([row['sourceSkuId'], row['targetSkuId'], row['targetUrl'], row['basis'],
                                     prior.get('basis'), prior.get('historicalTargetSkuId')])
        atomic_json(staging / 'delta.json', {**result, 'rows':rows})
        staging.rename(dest.parent)


def run(args):
    report, digest = _load(args.report, args.report_sha256)
    source, targets, occupied, claims = _scope(report)
    left = Catalogue({s:r['specifications'] for s,r in source.items()})
    right = Catalogue({t:(_specs({'saleAttrs':attrs}) if isinstance(attrs, list)
                         and all(isinstance(a, dict) for a in attrs) else None) for t,attrs in targets.items()}, targets)
    mappings = _mappings(report)
    identity_gap = any(c.get('sourceEvidenceGap') or c.get('targetEvidenceGap') or
                       (c.get('field') == 'saleValueOrder' and c.get('status') == 'needs-evidence')
                       for c in report.get('checks', []))
    rows = []
    for sid, original in source.items():
        if original['pairAssessment'] != 'candidate-only':
            continue
        candidates = original['candidateTargetSkuIds']
        item = {'sourceSkuId':sid, 'candidateTargetSkuIds':candidates, 'targetSkuId':None, 'targetUrl':None,
                'status':'needs-evidence', 'basis':None, 'reason':'candidate-not-unique-or-target-occupied'}
        if identity_gap:
            item['reason'] = 'original-axis-evidence-incomplete'
        elif len(candidates) == 1 and candidates[0] not in occupied and claims[candidates[0]] == 1:
            tid = candidates[0]
            proof, reason = _proof(sid, tid, left, right, mappings)
            item['reason'] = reason
            if proof:
                item.update(status='confirmed-current-specifications', basis='current-named-measurements',
                            targetSkuId=tid, targetUrl=f'https://item.jd.com/{tid}.html', **proof)
        rows.append(item)
    history = {'status':'not-provided', 'receipts':[], 'rows':{}}
    if args.history_dir:
        from .candidate_history_evidence import corroborate_candidates
        history = corroborate_candidates(report, [r for r in rows if r['targetSkuId']], args.history_dir)
        for row in rows:
            evidence = history['rows'].get(row['sourceSkuId'])
            if evidence and history['status'] == 'readback-checked':
                row['historicalCorroboration'] = evidence
                if evidence['targetSkuId'] != row['targetSkuId'] or evidence['basis'] == 'conflicting-stable-target-id':
                    row.update(status='needs-evidence', reason='historical-target-conflict', basis=None, targetSkuId=None, targetUrl=None)
    n = sum(r['targetSkuId'] is not None for r in rows)
    dest = safe_join(merchant_home(), 'work/shop-copy-candidate-rechecks/' + uuid4().hex + '/delta.json')
    links = dest.with_name('links.csv')
    result = {'ok':n == len(rows), 'status':'candidate-recheck-complete' if n == len(rows) else 'candidate-recheck-partial',
              'scope':'original-candidate-only', 'pairingScope':'read-only-current-specifications',
              'sourceProductId':report['sourceProductId'], 'targetProductId':report['targetProductId'],
              'sourceShop':report['sourceShop'], 'targetShop':report['targetShop'],
              'inputReportFile':str(args.report.absolute()), 'inputReportSha256':digest, 'originalReportFile':report['reportFile'],
              'observedAt':report['checkedAt'], 'recheckedAt':datetime.now(timezone.utc).isoformat(),
              'priorMatchedSkuCount':len(occupied), 'selectedCandidateCount':len(rows), 'newlyConfirmedSkuCount':n,
              'remainingSelectedCandidates':len(rows)-n, 'combinedConfirmedSkuCount':len(occupied)+n,
              'historicalEvidence':{k:v for k,v in history.items() if k != 'rows'},
              'historicalBasisCounts':dict(Counter(r['historicalCorroboration']['basis'] for r in rows if 'historicalCorroboration' in r)),
              'consumerPageStatus':'unchecked', 'platformCalls':0, 'platformWrites':0, 'reportFile':str(dest),
              'linksCsvFile':str(links)}
    _write_delta(dest, result, rows)
    return result
