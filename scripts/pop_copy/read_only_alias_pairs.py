"""Interpret two seller-detail reads for comparison only. No publishing or editable SKU mapping is exposed."""
from collections import defaultdict
import re

from .pop_copy_pairing import _specs, _spec_signature


# Preserve every letter and digit, in order. This is only an index for possible pairs.
_WORD = re.compile(r'[^\W_]+')
_SEPARATORS = frozenset('【】[]（）()：:/+*')


def _words(value):
    return tuple(_WORD.findall(value))


def _witnesses_change(before, after, submitted):
    """A present-day label may retain some original characters that the old publisher replaced."""
    words = _words(before)
    if not words or words != _words(after) or words != _words(submitted):
        return False
    old, now, sent = (_WORD.split(text) for text in (before, after, submitted))
    for i, (a, b, c) in enumerate(zip(old, now, sent)):
        if a == b:
            continue
        # A missing dot, sign, range, or operator inside a number or model cannot prove the same specification.
        marks = {ch for ch in a if not ch.isspace()}
        if marks - _SEPARATORS or b.strip() or c.strip():
            return False
        if (i == 0 or i == len(words)) and (marks & set('/+*:') or (len(words) == 1 and words[0].isdecimal())):
            return False
        if i and i < len(words):
            if not b or not c:
                return False
            if marks and ((words[i-1].isascii() and words[i].isascii())
                          or (words[i-1].isdigit() and words[i].isdigit())
                          or (marks & set('/+*:') and words[i-1][-1].isascii() and words[i][0].isascii())):
                return False
    return True


def _shape(axis):
    return _spec_signature([{**axis, 'value': ''}])


def _catalogue(rows):
    specs = {}
    values = defaultdict(dict)
    normalized = defaultdict(lambda: defaultdict(set))
    ids = defaultdict(lambda: defaultdict(set))
    invalid = set()
    sku_index = defaultdict(list)
    raw_keys = {}
    for sid, row in rows.items():
        axes = _specs(row)
        specs[sid] = axes
        if not axes or _spec_signature(axes) is None:
            continue
        attrs = {str(a.get('attrId')): a for a in row['saleAttrs']}
        combination = []
        for axis in axes:
            key, text = (axis['dimension'], axis['attrId']), axis['value']
            raw_id = attrs[axis['attrId']].get('attrValues')
            value_id = str(raw_id) if raw_id not in (None, '') else None
            shape = _shape(axis)
            record = (axis, value_id, shape)
            previous = values[key].setdefault(text, record)
            if previous[1:] != record[1:] or value_id is None:
                invalid.add((key, text))
            boxes = axis.get('templateSkuProps') or []
            if len({str(b['id']) for b in boxes}) != len(boxes):
                invalid.add((key, text))
            ids[key][value_id].add(text)
            words = _words(text)
            normalized[key][words].add(text)
            combination.append((key, shape, words))
        raw_keys[sid] = tuple(combination)
        sku_index[raw_keys[sid]].append(sid)
    for key, by_id in ids.items():
        for labels in by_id.values():
            if len(labels) > 1:
                invalid.update((key, text) for text in labels)
    return specs, values, normalized, invalid, raw_keys, sku_index


def _structured_target(axis):
    boxes = axis.get('templateSkuProps') or []
    if not boxes or len({str(b['id']) for b in boxes}) != len(boxes):
        return None
    return ' '.join(str(b['value']) for b in boxes)


def _axis_maps(left, right, history):
    specs, values, by_words, invalid, _, _ = left
    _, targets, target_words, target_invalid, _, _ = right
    sent = defaultdict(set)
    from_submitted = defaultdict(set)
    for sid, record in history.get('rows', {}).items():
        for axis in specs.get(sid) or []:
            value = record.get('values', {}).get(axis['attrId'])
            if isinstance(value, str):
                sent[(axis['dimension'], axis['attrId']), axis['value']].add(value)
                from_submitted[(axis['dimension'], axis['attrId']), value].add(axis['value'])
    mapping, possible = defaultdict(dict), defaultdict(dict)
    for key, labels in values.items():
        for text, (axis, lid, shape) in labels.items():
            words = _words(text)
            options = target_words.get(key, {}).get(words, set())
            if text in targets.get(key, {}) and targets[key][text][2] == shape:
                other_origins = from_submitted.get((key, text), set()) - {text} - targets[key].keys()
                if any(values[key][other][2] == shape and _witnesses_change(other, text, text) for other in other_origins):
                    possible[key][text] = [text]
                    continue
                if (key, text) not in invalid and (key, text) not in target_invalid:
                    mapping[key][text] = {'target': text, 'sourceValueId': lid, 'targetValueId': targets[key][text][1],
                                          'basis': 'exact-display-and-structure'}
                continue
            if options:
                possible[key][text] = sorted(options)
            if (not words or len(options) != 1 or len(by_words[key][words]) != 1 or (key, text) in invalid):
                continue
            label, = options
            target_axis, rid, target_shape = targets[key][label]
            if (key, label) in target_invalid or shape != target_shape:
                continue
            witnesses = sent.get((key, text), set())
            if len(witnesses) > 1 or any(len(from_submitted[key, w]) != 1 for w in witnesses):
                continue
            structured = _structured_target(target_axis)
            if structured == label and _witnesses_change(text, label, structured):
                method, witness = 'official-structured-value-rendering', structured
            elif witnesses and _witnesses_change(text, label, next(iter(witnesses))):
                method, witness = 'verified-historical-submitted-alias', next(iter(witnesses))
            else:
                continue
            mapping[key][text] = {'target': label, 'sourceValueId': lid, 'targetValueId': rid,
                                  'basis': method, 'witnessText': witness}
            possible[key].pop(text)
    return mapping, possible


def compare_read_only_aliases(source, target, strict, history):
    left, right = _catalogue(source), _catalogue(target)
    maps, possible = _axis_maps(left, right, history)
    pairs = {**strict, 'pairs': dict(strict['pairs']), 'matchedBy': dict(strict['matchedBy']),
             'reasons': dict(strict['reasons']), 'assessments': {}, 'candidateTargetSkuIds': {}}
    # Some submitted aliases collapse onto an existing literal label. An unpaired source with a confirmed
    # route to that same complete target tuple makes the apparent literal match ambiguous in this report.
    for sid, tid in strict['pairs'].items():
        siblings = left[5].get(left[4].get(sid), ())
        target_axes = right[0][tid]
        for other in siblings:
            evidence = history.get('rows', {}).get(other, {}).get('values', {})
            if other in strict['pairs'] or not evidence:
                continue
            if all(a['value'] == b['value'] or (a['attrId'] in evidence and
                   _witnesses_change(a['value'], b['value'], evidence[a['attrId']]))
                   for a, b in zip(left[0][other], target_axes)):
                del pairs['pairs'][sid]
                del pairs['matchedBy'][sid]
                pairs['reasons'][sid] = 'conflicting-historical-display-candidates'
                break
    used = set(pairs['pairs'].values())
    for sid, axes in left[0].items():
        if sid in pairs['pairs']:
            pairs['assessments'][sid] = 'exact'
            continue
        combination = left[4].get(sid)
        options = right[5].get(combination, [])
        if not options:
            continue
        pairs['candidateTargetSkuIds'][sid] = sorted(options, key=int)
        if (len(options) != 1 or len(left[5][combination]) != 1 or options[0] in used or
                any(len(left[2][(a['dimension'], a['attrId'])][_words(a['value'])]) != 1 or
                    len(right[2][(a['dimension'], a['attrId'])][_words(a['value'])]) != 1 for a in axes)):
            pairs['assessments'][sid] = 'ambiguous'
            continue
        tid, = options
        proven = [maps[(a['dimension'], a['attrId'])].get(a['value']) for a in axes]
        if not all(p and p['target'] == t['value'] for p, t in zip(proven, right[0][tid])):
            pairs['assessments'][sid] = 'candidate-only'
            continue
        methods = {p['basis'] for p in proven} - {'exact-display-and-structure'}
        if not methods:  # Keep the decision of the original strict pairing for exact-only rows.
            pairs['assessments'][sid] = 'unverified'
            continue
        pairs['pairs'][sid] = tid
        pairs['matchedBy'][sid] = '+'.join(sorted(methods))
        pairs['assessments'][sid] = 'evidenced-display-rewrite'
        pairs['reasons'].pop(sid, None)
        pairs['candidateTargetSkuIds'].pop(sid, None)
        used.add(tid)
    return pairs, maps, possible


def amend_order_check(check, key, mapping, possible):
    left, right = check['source'], check['target']
    if not isinstance(left, list) or not isinstance(right, list):
        return
    if check['status'] == 'needs-evidence':
        return
    linked = mapping.get(key, {})
    uncertain = possible.get(key, {})
    reverse = {v['target']: k for k, v in linked.items()}
    remaining_left = [s for s in left if s not in linked]
    remaining_right = [t for t in right if t not in reverse]
    if not (uncertain or remaining_left and remaining_right or any(v['target'] != k for k, v in linked.items())):
        return
    check['literalDisplayOrderStatus'] = check['status']
    check['literalMissingFromTarget'] = check['missingFromTarget']
    check['literalExtraInTarget'] = check['extraInTarget']
    check['comparisonBasis'] = 'independent-axis-value-evidence'
    check['valueMapping'] = [{'source': k, **v} for k, v in linked.items()]
    present_left = [s for s in left if s in linked]
    present_right = [t for t in right if t in reverse]
    translated = [reverse[t] for t in present_right]
    relative = 'verified' if len(present_left) > 1 and present_left == translated else 'different' if len(present_left) > 1 else 'needs-evidence'
    missing = [] if remaining_right else [s for s in remaining_left if s not in uncertain]
    extra = [] if remaining_left else remaining_right
    unknown_left = [s for s in remaining_left if s not in missing]
    unknown_right = [t for t in remaining_right if t not in extra]
    check.update(missingFromTarget=missing, extraInTarget=extra, commonSourceOrder=present_left, commonTargetOrder=present_right,
                 commonTargetOrderInSourceLabels=translated, commonRelativeOrder=relative,
                 unverifiedSourceValues=unknown_left, unverifiedTargetValues=unknown_right,
                 status='needs-evidence' if unknown_left or unknown_right else 'different' if missing or extra or present_left != translated else 'verified')
