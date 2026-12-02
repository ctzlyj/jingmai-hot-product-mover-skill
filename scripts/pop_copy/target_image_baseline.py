"""Compare target SKU image observations with a previous local compare-existing receipt."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re

from .safety import SafetyError, safe_join


def _id(value):
    if type(value) not in (str, int) or not re.fullmatch(r'[1-9][0-9]*', str(value)):
        raise ValueError('首图对账回执缺少有效的店铺、商品或 SKU 编号')
    return str(value)


def _observations(rows):
    if not isinstance(rows, list):
        raise ValueError('缺少目标 SKU 首图记录')
    observations = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('目标 SKU 首图记录格式不正确')
        sid = _id(row.get('targetSkuId'))
        if sid in observations:
            raise ValueError('目标首图记录含重复 SKU')
        for key in ('logo', 'firstImage'):
            if row.get(key) is not None and not isinstance(row[key], str):
                raise ValueError('目标首图记录含无效图像字段')
        observations[sid] = row
    return observations


def _receipt(path, state_home, target_shop, target_product_id):
    path = Path(path).absolute()
    home = Path(state_home).absolute()
    try:
        relative = path.relative_to(home).as_posix()
        if not re.fullmatch(r'work/shop-copy-comparisons/[0-9a-f]{32}/comparison\.json', relative):
            raise ValueError
        raw = safe_join(home, relative).read_bytes()
        report = json.loads(raw)
    except (OSError, UnicodeError, SafetyError, ValueError) as error:
        raise ValueError('基线必须为当前状态目录下可读的 compare-existing 原始回执') from error
    if not isinstance(report, dict) or not isinstance(report.get('reportFile'), str) or Path(report['reportFile']) != path:
        raise ValueError('基线回执登记的文件路径不符')
    if (report.get('scope') != 'selected-product-pair' or report.get('readbackView') != 'seller-product-detail'
            or type(report.get('platformWrites')) is not int or report['platformWrites'] != 0):
        raise ValueError('基线回执不是指定商品对的只读后台商品回读')
    shop = report.get('targetShop')
    if (not isinstance(shop, dict) or _id(shop.get('shopId')) != _id(target_shop.get('shopId'))
            or _id(shop.get('venderId')) != _id(target_shop.get('venderId'))
            or _id(report.get('targetProductId')) != _id(target_product_id)):
        raise ValueError('首图基线与当前目标店铺或目标商品不符')
    timestamp = report.get('checkedAt')
    try:
        observed = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
        if observed.tzinfo is None or observed > datetime.now(timezone.utc):
            raise ValueError
    except (AttributeError, TypeError, ValueError) as error:
        raise ValueError('首图基线缺少有效的历史回读时间') from error
    return report, sha256(raw).hexdigest()


def _historical_images(report):
    expected = report.get('targetSkuCount')
    matched = report.get('matchedSkuCount')
    if (type(expected) is not int or expected <= 0 or type(matched) is not int or not 0 <= matched <= expected
            or not isinstance(report.get('rows'), list)):
        raise ValueError('基线目标商品的 SKU 数或匹配行不完整')
    matched_images = []
    for row in report['rows']:
        if not isinstance(row, dict) or _id(row.get('targetProductId')) != _id(report['targetProductId']):
            raise ValueError('基线包含不属于目标商品的行')
        legacy_match = ('pairStatus' not in row and row.get('targetSkuId') is not None and
                        row.get('pairReason') in ('unique-complete-specifications', 'unique-target-template-values'))
        if row.get('pairStatus') == 'matched' or legacy_match:
            matched_images.append({'targetSkuId': row.get('targetSkuId'), 'logo': row.get('targetLogo'),
                                   'firstImage': row.get('targetFirstImage')})
        elif row.get('targetSkuId') is not None:
            raise ValueError('基线的目标 SKU 行与匹配状态冲突')
    old = _observations(matched_images)
    if len(old) != matched:
        raise ValueError('基线的已匹配 SKU 数不符')
    unmatched = report.get('unmatchedTargetSkuIds')
    if not isinstance(unmatched, list):
        raise ValueError('基线缺少目标商品未匹配 SKU 的范围')
    for item in unmatched:
        sid = _id(item)
        if sid in old:
            raise ValueError('首图基线重复列出目标 SKU')
        old[sid] = {'targetSkuId': sid}
    if len(old) != expected:
        raise ValueError('基线目标 SKU 覆盖数量不符')
    if 'targetImageObservations' not in report:
        return old
    full = _observations(report['targetImageObservations'])
    if set(full) != set(old):
        raise ValueError('基线的首图清单与目标 SKU 范围不符')
    for row in matched_images:
        observation = full[str(row['targetSkuId'])]
        if any(row[key] != observation.get(key) for key in ('logo', 'firstImage')):
            raise ValueError('同一基线目标 SKU 的图像观察不一致')
    return full


def _image_status(before, after):
    if not before or not after:
        return 'needs-evidence'
    return 'verified' if before == after else 'different'


def compare_target_images(baseline_path, target_shop, target_product_id, current_images, state_home):
    """Read an existing seller-detail snapshot; no image fetching or store operations."""
    result = {'status': 'not-provided', 'scope': 'same-target-product', 'baselineFile': None, 'baselineSha256': None,
              'checkedAt': None, 'rows': []}
    if baseline_path is None:
        return result
    current = _observations(current_images)
    report, digest = _receipt(baseline_path, state_home, target_shop, target_product_id)
    previous = _historical_images(report)
    states = set()
    for sid in sorted(previous.keys() | current.keys(), key=int):
        before, after = previous.get(sid, {}), current.get(sid, {})
        logo = _image_status(before.get('logo'), after.get('logo'))
        first = _image_status(before.get('firstImage'), after.get('firstImage'))
        states.update((logo, first))
        result['rows'].append({'targetSkuId': sid, 'logoStatus': logo, 'firstImageStatus': first,
                               'baselineLogo': before.get('logo'), 'currentLogo': after.get('logo'),
                               'baselineFirstImage': before.get('firstImage'), 'currentFirstImage': after.get('firstImage')})
    result.update(status='different' if 'different' in states else 'verified' if states == {'verified'} else 'needs-evidence',
                  baselineFile=str(Path(baseline_path).absolute()), baselineSha256=digest, checkedAt=report['checkedAt'])
    return result
