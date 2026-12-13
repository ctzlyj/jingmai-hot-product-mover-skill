"""Bind the shared category and brand checks to a verified POP listing session."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import math
from pathlib import Path
import subprocess
import time


_deadline = ContextVar('listing_read_deadline', default=None)


@contextmanager
def read_budget(seconds=None):
    if seconds is None:
        if _deadline.get() is not None:
            yield
            return
        seconds = 45
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError('只读查询时间须大于零')
    end = time.monotonic() + seconds
    current = _deadline.get()
    token = _deadline.set(min(end, current) if current is not None else end)
    try:
        yield
    finally:
        _deadline.reset(token)


def remaining_seconds():
    end = _deadline.get()
    return max(0.001, end - time.monotonic()) if end is not None else 45


def run_cli(command, *, arguments, **options):
    """Only GET subprocesses inside an eligibility check inherit the remaining time."""
    end = _deadline.get()
    if end is None or '--method' not in arguments or arguments[arguments.index('--method')+1:][:1] != ['GET']:
        return subprocess.run(command, **options)
    remaining = end - time.monotonic()
    if remaining <= 0:
        raise TimeoutError('read-timeout')
    try:
        return subprocess.run(command, timeout=remaining, **options)
    except subprocess.TimeoutExpired:
        raise TimeoutError('read-timeout') from None


def register(subcommands):
    parser = subcommands.add_parser('eligibility', help='只读核对本店可发类目和品牌，返回可继续的工作及所缺资格')
    store = parser.add_mutually_exclusive_group(required=True)
    store.add_argument('--store-config', type=Path, help='已核店铺配置，配合 --profile')
    store.add_argument('--package', type=Path, help='沿用已有商品资料包的店铺身份')
    parser.add_argument('--profile', help='已授权的店铺 Profile')
    parser.add_argument('--term', action='append', default=[], help='商品事实或类目关键词，可重复')
    parser.add_argument('--category-id', type=int, help='已知的实际末级类目编号')
    parser.add_argument('--batch-json',type=Path,help='同店明细，含 shopId、venderId 及 rows，每行提供 categoryId，可含 brandId、brandName、applicationId')
    parser.add_argument('--brand', help='商品实际品牌名称')
    parser.add_argument('--brand-id', type=int, help='商品实际品牌编号')
    parser.add_argument('--application-id', help='已有的原申请编号')
    parser.add_argument('--output', type=Path, help='另存本地资格回执')
    parser.add_argument('--timeout-seconds', type=float, default=45, help='整次只读核验的时间预算')


def check(args, cli, read_manifest, save):
    from listing_eligibility import evaluate, evaluate_batch
    batch = getattr(args, 'batch_json', None)
    if batch is not None:
        if args.term or any(x is not None for x in (args.category_id,args.brand,args.brand_id,args.application_id)):
            raise ValueError('批量核验不能混用单项参数。')
        def fields(pairs):
            result = dict(pairs)
            if len(result) != len(pairs):
                raise ValueError('批量资格输入有重复字段，请核对原表。')
            return result
        payload=json.loads(batch.read_text(encoding='utf-8-sig'),object_pairs_hook=fields)
    if not args.package and not args.profile:
        raise ValueError('使用店铺配置时请指定已授权 Profile')
    if args.output and args.output.exists():
        raise ValueError('资格回执输出路径已存在，请另选文件以保留原记录')
    with read_budget(args.timeout_seconds):
        try:
            if args.package is not None:
                original = read_manifest(args.package.resolve())['store']
                shop = cli.verify_store_identity(original, args.profile or original['profile'])
            else:
                shop = cli.verify_configured_store_identity(args.store_config, args.profile)
            if batch is None:
                receipt = evaluate(cli.get, shop, terms=args.term, category_id=args.category_id,
                                   brand_name=args.brand, brand_id=args.brand_id, application_id=args.application_id,
                                   time_budget_seconds=remaining_seconds())
            else:
                receipt = evaluate_batch(cli.get, shop, payload, time_budget_seconds=remaining_seconds())
            if time.monotonic() >= _deadline.get():
                receipt = {'status':'category-unverified','reason':'read-timeout','shopRechecked':False,
                           'platformWrites':0,'canPrepareLocalDraft':True}
            else:
                cli.recheck_verified_jdo_store()
                receipt["shopRechecked"]=True
        except (cli.JdoError, OSError) as exc:
            receipt = {'status':'shop-identity-unverified', 'reason':'read-timeout' if isinstance(exc,TimeoutError)
                       else 'shop-read-unverified', 'platformWrites':0, 'canPrepareLocalDraft':True}
    if args.output:
        save(args.output, receipt)
    return receipt


def reference_inputs(output, category_id, category_name, terms):
    terms = list(terms or ())
    if not category_id and category_name:
        terms.append(category_name)
    if not category_id and not terms and output is not None and output.is_file():
        category_id = (json.loads(output.read_text(encoding='utf-8-sig')).get('category') or {}).get('id')
    return category_id, terms


def brands_for_template(authorized, schema):
    """Preserve the old reference shape while distinguishing the explicit no-brand template option."""
    from listing_eligibility import brandless_option
    rows = [r for r in authorized if str(r['brandId']) != '-1']
    if brandless_option(schema):
        rows.append({'brandId':-1, 'brandName':'无品牌', 'source':'current-leaf-template-option'})
    return rows


def check_write_brand(get, shop, recheck_shop, category_id, brand_id, *, brand_name=None):
    """Validate the brand actually sent on this leaf, even when the draft predates authorization receipts."""
    from listing_eligibility import evaluate
    if category_id is None or brand_id is None:
        raise ValueError('发品前缺少实际末级类目或商品品牌，可继续准备本地草稿。')
    with read_budget():
        receipt = evaluate(get, shop, category_id=category_id, brand_id=brand_id, brand_name=brand_name)
        if receipt['status'] != 'category-brand-verified':
            raise ValueError(f"本店当前类目及品牌资格待处理（{receipt['status']}）；用 eligibility 查看同一商品的完整回执。")
        recheck_shop()
    return receipt
