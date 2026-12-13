"""Real-photo listing orchestration. No product write occurs without a current human review digest."""
from __future__ import annotations
import argparse,hashlib,html,json,os,re,shutil,subprocess,sys,time,uuid
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse
sys.path.insert(0,str(Path(__file__).resolve().parent))
import win_no_window  # noqa: F401
import jdo_listing_mvp as cli
import jd_product_pipeline as pipeline
import detail_pages as dp
import sale_attr_templates as sat
import photo_samples
import tempfile
from jd_product_mover import HttpClient,MoverError,parse_mobile_page,parse_detail_urls
from photo_contract import (SCHEMA_VERSION,ReconcileRequired,check_store,initial_manifest,join_detail_panels,media_entries,missing_information,package_path,review_digest,walk_components)
from photo_generation import atomic_json,generate_tasks,load,sha
from skill_paths import installed_skill_dir

IDENTITY_RULES='只使用用户实拍图中的真实商品，外形、比例、颜色、结构、配件与原图一致。禁止补画看不清或被遮挡的部件；不得复制参考链接的任何商品图，禁止别家品牌、店名、水印、二维码。仅使用下面已确认事实；不添加未经核实的材质、尺寸、承重、认证、功效或价格承诺。'
DEFAULT_PHOTO_RULES=('【默认生成限制】只画实拍商品本体；不得添加毛巾、纸巾、洗漱用品、植物、人物、宠物、瓶罐、袜子饰品等非售卖物，除非用户已确认它们属于赠品或包装内；'
 '不写未确认宣传语（如强力、牢固、不易掉落、一秒上墙、轻松安装、不伤墙、便捷），不写承重、材质、认证、功效、尺寸、价格和促销；不出现“商品名称”等占位字样、斜杠、包装盒；'
 '规格、层数、颜色必须与对应SKU一致：画面结构（如1层只有一个篮、2层才有下方托盘）、规格文字逐字与确认事实相同；不确定的部分留白，不编造。')
IDENTITY_RULES=IDENTITY_RULES+DEFAULT_PHOTO_RULES
ON_SALE_STATUSES=(1,103)  # 103 is the live POP on-sale value (1.2.1 only accepted a fixture value 1)
DEFAULT_STYLE='专业干净的京东电商风格，柔和光线，统一配色，主体清楚，中文排版准确。'

def ensure_shop(shop):
 linker=installed_skill_dir('jingmai-cli-linker')
 if not linker:raise ValueError('先安装并使用“京麦 CLI 店铺连接”授权目标店铺')
 p=subprocess.run([sys.executable,'-X','utf8',str(linker/'scripts/linker.py'),'ensure-shop','--shop',shop],capture_output=True,text=True,encoding='utf-8',timeout=900)
 try:data=json.loads(p.stdout)
 except ValueError:raise ValueError('京麦 CLI 店铺连接未返回可核验结果') from None
 if data.get('status')!='ready':raise ValueError('京麦 CLI 店铺连接未就绪：'+str(data.get('status'))+'；'+str(data.get('hint') or '请完成本人授权或选择准确店铺'))
 return check_store({k:data[k] for k in ('profile','venderId','shopName')})

def verify_store(store):
 check_store(store);actual=ensure_shop(str(store['venderId']))
 if any(str(actual[k])!=str(store[k]) for k in ('profile','venderId','shopName')):raise ValueError('京麦 CLI 店铺连接返回身份不匹配')
 cli.configure_jdo_profile(store['profile'])
 data=cli.get('jdo-seller-info','/rest/sp-seller/v0/venderinfo',{'scopeSet':'baseInfo'}).get('data') or {}
 if int(data.get('venderId') or 0)!=int(store['venderId']) or (data.get('shopBaseInfo') or {}).get('shopName')!=store['shopName']:raise ValueError('店铺三要素回查不匹配，禁止写入')
 shop_id=(data.get('shopBaseInfo') or {}).get('shopId')
 if store.get('shopId') and str(shop_id or '')!=str(store['shopId']):raise ValueError('店铺编号与原资料包不一致')
 cli.mark_jdo_store_verified(store['profile'],int(store['venderId']),store['shopName'],shop_id)
 return {**actual,**({'shopId':shop_id} if shop_id else {})}

def sku_detail_pending(detail, expected):
    """Return local SKU keys whose remote productDetailDesc.desc is still empty."""
    pending = []
    for remote in detail.get('skuList') or []:
        key = str(remote.get('outerId') or '')
        desc = ((remote.get('productDetailDesc') or {}).get('desc') or '')
        if key in expected and not str(desc).strip():
            pending.append(expected[key]['skuKey'])
    return pending


def reject_credentials(value):
 if isinstance(value,dict):
  for key,item in value.items():
   if str(key).lower().replace('_','') in {'apikey','accesstoken','token','cookie','authorization','password','appsecret','deviceid'}:
    raise ValueError('Credential/device fields must not enter a listing package')
   reject_credentials(item)
 elif isinstance(value,list):
  for item in value:reject_credentials(item)
 elif isinstance(value,str) and re.search(r'Bearer\s+\S{20,}|sk-[A-Za-z0-9]{20,}',value):
  raise ValueError('Credential-looking content must not enter a listing package')

def clean_reference_url(url):
 if not url:return None
 parsed=urlparse(url)
 if parsed.scheme!='https' or parsed.hostname!='item.jd.com' or parsed.username or parsed.password or not re.fullmatch(r'/\d+\.html',parsed.path):raise ValueError('A canonical public JD item URL is required')
 return 'https://item.jd.com'+parsed.path

def create_package(root,store,photos,title,reference_url=None,reference_answered=False):
 if not reference_answered:raise ValueError('先问一次有没有参考京东链接，并记录用户回答')
 root=Path(root)
 if (root/'manifest.json').exists():raise ValueError('Package exists; resume it without overwriting')
 root.mkdir(parents=True,exist_ok=True);check_store(store);copied=[]
 for i,source in enumerate(photos,1):
  source=Path(source)
  if not source.is_file():raise ValueError('Missing user photo')
  destination=root/'实拍图'/f'photo-{i:02d}{source.suffix.lower()}';destination.parent.mkdir(exist_ok=True);shutil.copy2(source,destination);copied.append(str(destination.relative_to(root)))
 if not copied:raise ValueError('请提供真实商品照片')
 m=initial_manifest(store,copied,title,clean_reference_url(reference_url));m['packageId']=uuid.uuid4().hex;m['facts']['title']=title
 atomic_json(root/'manifest.json',m);atomic_json(root/'state.json',{'status':'INFORMATION_PENDING'});return m

def read_manifest(root):
 root=Path(root);m=load(root/'manifest.json')
 if not m or m.get('schemaVersion')!=SCHEMA_VERSION:raise ValueError('A valid listing-package/manifest.json is required')
 check_store(m['store']);return m

def collect_reference(root,client=None):
 root=Path(root);m=read_manifest(root);url=clean_reference_url(m.get('reference',{}).get('url'))
 if not url:raise ValueError('The user selected no reference; do not ask again or invent one')
 sku=url.rsplit('/',1)[-1].split('.')[0];client=client or HttpClient(retries=1);began=time.monotonic()
 parsed=parse_mobile_page(client.get_text('https://item.m.jd.com/product/'+sku+'.html'))
 main=['https://img10.360buyimg.com/imgzone/'+p.lstrip('/') for p in parsed.get('item',{}).get('image') or []]
 info=parsed.get('product') or {};pid=info.get('popPid') or info.get('realSpuId')
 if not pid or not main:raise ValueError('Reference lacks verifiable image/detail identity; do not bypass login or guess')
 detail=parse_detail_urls(client.get_text('https://d.3.cn/desc/'+str(pid)))
 cache=root/'.reference-cache';entries=[]
 for role,urls in (('main',main),('detail',detail)):
  for i,source in enumerate(urls,1):
   destination=cache/role/f'{i:02d}.jpg';destination.parent.mkdir(parents=True,exist_ok=True)
   if not destination.is_file():destination.write_bytes(client.get_bytes(source,headers={'Referer':url,'User-Agent':'Mozilla/5.0'}))
   entries.append({'role':role,'path':str(destination.relative_to(root)),'sourceUrl':source,'sha256':sha(destination),'purpose':'style-only'})
 result={'purpose':'style-only','sourceUrl':url,'mainCount':len(main),'detailCount':len(detail),'entries':entries,'seconds':round(time.monotonic()-began,2)}
 atomic_json(cache/'assets.json',result);m['reference']['cacheManifest']=str((cache/'assets.json').relative_to(root));m['timings']['referenceCollectionSeconds']=result['seconds'];atomic_json(root/'manifest.json',m)
 return result

def build_generation_plan(m,root,reference,preview=False,only=None):
 root=Path(root);facts=m.get('facts') or {}
 if only=='detail':
  if not facts.get('skus') or not (facts.get('title') or m.get('title')):raise ValueError('补详情页至少需要已确认的标题与全部SKU清单')
 elif not preview:
  missing=missing_information(facts,reference)
  if missing:raise ValueError('集中补齐信息：'+', '.join(missing))
 sources=[str(package_path(root,p)) for p in m['sourcePhotos']]
 style=(m.get('reference') or {}).get('styleSummary') or DEFAULT_STYLE
 verified={'title':facts.get('title') or m['title'],'sellingPoints':facts.get('sellingPoints') or []}
 if not preview and only!='detail':verified.update({k:facts[k] for k in ('brandId','categoryId')});verified['specifications']=[{'spec':s['spec']} for s in facts['skus']]
 included=[str(x) for x in (facts.get('includedItems') or []) if str(x).strip()]
 common=IDENTITY_RULES+('用户确认随商品发货的内容：'+'；'.join(included)+'（仅这些可入画，且必须与实拍一致）。' if included else '')+'已确认事实：'+json.dumps(verified,ensure_ascii=False)+'风格学习摘要（仅文字）：'+style
 descriptions=[('main-01','main','纯白背景(#FFFFFF)产品独立首图：不要任何场景、墙面、浴室、台面、绿植、洗护品、箭头、放大圆圈，主体完整居中四周留白，移除手和非售卖的使用配景，不加文字或标签。'),
 ('main-02','main','简洁生活场景图；真实商品主体占主要画面，只写已确认商品名称，不编参数。'),
 ('main-03','main','突出已确认收纳用途，统一高级电商版式，中文逐字准确。')]
 if not preview:descriptions += [('main-04','main','以实拍角度展示可见结构细节，不扩展看不清的背面或配件。'),('main-05','main','已确认卖点信息图；仅用事实里的短句，不添加承重、功效、材质数据。')]
 plan=[]
 for key,role,description in descriptions:plan.append({'id':key,'role':role,'prompt':common+description,'photos':sources,'size':'1024x1024','previewOnly':preview})
 if only=='detail':plan=[]
 if not preview:
  for i,sku in enumerate(facts['skus'] if only!='detail' else [],1):
   selected=sku.get('sourcePhotos') or m['sourcePhotos']
   if not set(selected).issubset(m['sourcePhotos']):raise ValueError('SKU source photos must belong to the user photo set')
   plan.append({'id':f'sku-{i:02d}','role':'sku','skuKey':sku['key'],'prompt':common+'生成白底SKU图，商品对应用户确认规格：'+sku['spec']+'。只画对应实拍商品，规格文字必须准确，不能用文字遮挡商品。','photos':[str(package_path(root,p)) for p in selected],'size':'1024x1024','previewOnly':False})
  for mod in make_detail_plan(m,root)['modules']:
   plan.append({'id':mod['id'],'role':'detail','module':mod['kind'],'skuKeys':mod['skuKeys'],'prompt':mod['prompt'],'photos':[str(package_path(root,p)) for p in mod['photos']],'size':dp.MODULE_SIZE,'previewOnly':False})
 return plan

def make_detail_plan(m,root):
 style=(m.get('reference') or {}).get('styleSummary') or DEFAULT_STYLE
 return dp.build_detail_plan(m,root,identity_rules=IDENTITY_RULES,style=style,reference_terms=(m.get('reference') or {}).get('bannedTerms') or [])

def make_sample(root, design, image_id):
    root = Path(root).resolve()
    parent = read_manifest(root)
    rows = [row for row in design.get('images', []) if row.get('id') == image_id]
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,50}', image_id) or len(rows) != 1:
        raise ValueError('请选择本任务唯一的样张编号')
    row = rows[0]
    role, key, photos = row.get('role'), row.get('skuKey'), row.get('photos')
    if role not in ('main','sku') or (role == 'sku' and key not in {x['key'] for x in parent['facts'].get('skus', [])}):
        raise ValueError('样张图位或规格与本任务不符')
    if not isinstance(photos, list) or not photos or not set(photos).issubset(parent['sourcePhotos']) or not str(row.get('prompt') or '').strip():
        raise ValueError('请提供本商品的来源照片与本次打样设计')
    sample = package_path(root, '.samples/'+image_id)
    origin = {'packageId':parent['packageId'], 'imageId':image_id}
    task = {'id':image_id, 'role':role, 'size':row.get('size') or '1024x1024',
            'prompt':row['prompt'], 'previewOnly':True, 'photos':[str(package_path(sample,p)) for p in photos],
            'sourceSha256':[sha(package_path(root,p)) for p in photos]}
    if role == 'sku':
        task['skuKey'] = key
    if not sample.exists():
        sample.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=sample.parent) as tmp:
            staged = Path(tmp)/'package'
            staged.mkdir()
            data = deepcopy(parent)
            data.update(packageId=uuid.uuid4().hex, sampleOf=origin, sourcePhotos=photos,
                        acceptedSamples={}, mainImages=[], detailImages=[], variants=[], productId=None, skuIds=[])
            for name in photos:
                dest = package_path(staged,name)
                dest.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(package_path(root,name),dest)
            atomic_json(staged/'manifest.json',data)
            atomic_json(staged/'plan.json',[task])
            staged.rename(sample)
    manifest = read_manifest(sample)
    if (manifest.get('sampleOf') != origin or manifest['store'] != parent['store']
            or manifest['facts'] != parent['facts'] or load(sample/'plan.json') != [task]
            or [sha(package_path(sample,p)) for p in photos] != task['sourceSha256']):
        raise ValueError('原样张、设计或来源已经改变，请另选样张编号')
    return {'samplePackage':str(sample), 'imageId':image_id, 'plannedImages':1}


def accepted_preview_plan(root, design):
    """Plan local reuse of selected accepted pixels without creating a model request."""
    rows = design.get('images', [])
    if not rows or len({row['id'] for row in rows}) != len(rows):
        raise ValueError('已接受样张的图位需要唯一编号')
    tasks = []
    for row in rows:
        relative = row.get('reusePhoto')
        record = photo_samples.accepted_context(root,row['id'],read_manifest)
        if relative != record['reusePhoto'] or (row['role'],row.get('skuKey')) != (record['role'],record['skuKey']):
            raise ValueError('请核对已接受样张原图位及规格')
        path = package_path(root,relative)
        tasks.append(dict(id=row['id'],role=row['role'],skuKey=row.get('skuKey'),reusePhoto=relative,
                          photos=[str(path)],sourceSha256=[record['sha256']],previewOnly=True))
    return tasks


def make_plan(root,reference=None,preview=False,only=None,design=None):
 root=Path(root);m=read_manifest(root);reference=reference if reference is not None else load(root/'reference.json',{})
 if design is not None and (not preview or only):
  raise ValueError('按逐图清单单独展示已接受样张时使用 --preview')
 # Scope each acknowledged output to its slot. Unrelated SKUs keep their original source photos.
 source_manifest={**m,'sourcePhotos':[p for p in m['sourcePhotos'] if p not in m.get('acceptedSamples',{})]}
 tasks=accepted_preview_plan(root,design) if design is not None else build_generation_plan(source_manifest,root,reference,preview,only)
 if not m.get('sampleOf') and design is None:
  for task in tasks:
   if any(re.fullmatch(re.escape(task['id'])+r'-[a-f0-9]{64}\.jpg',Path(p).name) for p in m.get('acceptedSamples', {})):
    accepted=photo_samples.accepted_context(root,task['id'],read_manifest)
    photo_samples.validate_reuse(m,task['role'],task.get('skuKey'),accepted['reusePhoto'],accepted['sha256'])
    task['reusePhoto']=accepted['reusePhoto']
 atomic_json(root/'plan.json',tasks);modules=0
 if not preview:
  detail_plan=make_detail_plan(source_manifest,root);atomic_json(root/'detail-plan.json',detail_plan);modules=len(detail_plan['modules'])
 return {'tasks':tasks,'previewOnly':preview,'detailModules':modules}

def materialize_generated(root,plan,result):
 root=Path(root);m=read_manifest(root);records=result['ledger'];main=[];details=[];variants=[]
 roles={t['role'] for t in plan};detail_only=roles=={'detail'}
 for task in plan:
  rec=records.get(task['id']) or {}
  if not task.get('reusePhoto') and rec.get('status')!='SUCCEEDED':continue
  folder={'main':'主图','sku':'SKU图','detail':'详情图'}[task['role']];dest=root/folder/f'{task["id"]}.jpg';dest.parent.mkdir(exist_ok=True)
  if task.get('reusePhoto'):
   source=package_path(root,task['reusePhoto'])
   if not photo_samples.validate_reuse(m,task['role'],task.get('skuKey'),task['reusePhoto'],sha(source)):
    raise ValueError('没有与本任务图位相符的已接受样张')
   rec={'model':'accepted-sample'}
  else:source=root/'.generation'/rec['localPath']
  if task['role']=='detail':dp.normalize_detail_image(source,dest)
  else:shutil.copy2(source,dest)
  item={'id':task['id'],'localPath':str(dest.relative_to(root)),'sha256':sha(dest),'model':rec['model'],'onlineUrl':'','previewOnly':task.get('previewOnly',False)}
  if task['role']=='main':item['role']='white' if task['id']=='main-01' else 'main';main.append(item)
  elif task['role']=='detail':item.update(module=task.get('module'),skuKeys=task.get('skuKeys') or []);details.append(item)
  else:variants.append({'key':task['skuKey'],'skuId':None,'skuImage':item})
 if not detail_only:m['mainImages']=main;m['variants']=variants
 m['detailImages']=details
 m.setdefault('timings',{})['generationSeconds']=result['seconds'];m['generationModels']=result['modelsUsed']
 m.pop('review',None);m.pop('imageReview',None)
 complete=result['successCount']+sum(bool(t.get('reusePhoto')) for t in plan)==len(plan)
 if m.get('sampleOf') and complete:m['samplePlanSha256']=sha(root/'plan.json')
 if not detail_only:m['status']='MATERIAL_PREVIEW' if any(t.get('previewOnly') for t in plan) else ('MATERIAL_REVIEW_PENDING' if complete else 'MATERIAL_INCOMPLETE')
 atomic_json(root/'manifest.json',m);return m

def _fetch_official_sale_templates(category_id):
 return cli.get('jdo-product-publish','/rest/sp-product/v0/categories/{categoryId}/sale-attr-templates',{'categoryId':category_id}).get('data')

def _fetch_same_shop_samples(category_id,limit=6):
 rows=[r for r in pipeline.list_products(category_id=int(category_id)) if int(r.get('productStatus') or 0) in sat.ON_SALE][:limit]
 out=[]
 for r in rows:
  body=cli.get('jdo-product-update','/rest/sp-product/v0/product-apply/{applyId}',{'applyId':str(r['productId']),'scene':'pop'}).get('data') or {}
  body['liveProductStatus']=int(r.get('productStatus') or 0);out.append(body)
 return out

def discover_sale_templates(root,reference):
 """Official interface first; else same-shop same-category on-sale products; else stop and ask once."""
 root=Path(root);m=read_manifest(root);verify_store(m['store']);category=int((m.get('facts') or {}).get('categoryId') or (reference.get('category') or {}).get('id') or 0)
 components=[c for c in walk_components(reference.get('schema') or {}) if c['componentCode'].startswith('sale-prop-')]
 result=sat.resolve(components,category,fetch_official=_fetch_official_sale_templates,fetch_samples=_fetch_same_shop_samples)
 result['category']=category;atomic_json(root/'sale-attr-templates.json',result)
 m['saleAttributeTemplates']={a:t['source'] for a,t in result['templates'].items()};atomic_json(root/'manifest.json',m);return result

def apply_sale_templates(root):
 """Build templateSkuProps from the user's own per-SKU values (facts.skus[].templateValues); nothing is invented."""
 root=Path(root);m=read_manifest(root);data=load(root/'sale-attr-templates.json',{}) or {};templates=data.get('templates') or {}
 if not templates:raise ValueError('No structured sale-attribute template recorded; run discover-sale-templates first')
 template=next(iter(templates.values()));aliases={}
 for sku in m['facts'].get('skus') or []:
  values=sku.get('templateValues')
  if not values:raise ValueError('SKU '+str(sku.get('key'))+' needs templateValues for the structured sale attribute (one value per input box)')
  props,alias=sat.build_props(template,values);sku['styleTemplateSkuProps']=props;sku['spec']=alias;sku.setdefault('attributes',{})[(m['facts'].get('saleDimensions') or ['规格'])[0]]=alias;aliases[sku['key']]=alias
 m.pop('review',None);m.pop('imageReview',None);atomic_json(root/'manifest.json',m);return {'aliases':aliases,'source':{a:t['source'] for a,t in templates.items()}}

def build_listing(m,root,reference):
 root=Path(root);f=m.get('facts') or {};missing=missing_information(f,reference)
 if missing:raise ValueError('Missing verified facts: '+','.join(missing))
 if not m.get('mainImages') or not m.get('detailImages') or any(i.get('previewOnly') for i in m['mainImages']):raise ValueError('Full generated main/SKU/detail materials are required')
 gate=dp.check_detail_set(m,root)
 if not gate['ok']:raise ValueError('详情页未通过发布前检查，禁止发布：'+'；'.join(gate['problems']))
 fields=sorted([c for c in walk_components(reference.get('schema') or {}) if c['componentCode'].startswith('sale-prop-')],key=lambda c:int((c.get('extra') or {}).get('dim') or 1))
 dimensions=f.get('saleDimensions') or [fields[0].get('componentTitle','规格') if fields else '规格']
 if len(dimensions)>2 or len(fields)<len(dimensions):raise ValueError('Target live template cannot represent the provided sale dimensions; do not truncate SKUs')
 definitions={'style':{'componentCode':fields[0]['componentCode'],'attrName':dimensions[0]}}
 if len(dimensions)==2:definitions['size']={'componentCode':fields[1]['componentCode'],'attrName':dimensions[1]}
 structured=[c for c in fields if (c.get('extra') or {}).get('isStructure')][:len(dimensions)]
 for c,slot in zip(structured,('styleTemplateSkuProps','sizeTemplateSkuProps')):
  absent=[s['key'] for s in f['skus'] if not s.get(slot)]
  if absent:raise ValueError('销售属性「'+str(c.get('componentTitle') or c['componentCode'])+'」是结构化属性，SKU '+','.join(absent)+' 缺少 templateSkuProps；平台预校验通过不代表别名格式正确，真实提交才会报 1010300506。请先运行 discover-sale-templates / apply-sale-templates，或向用户索取该属性的填写框')
 key=m.get('packageId') or hashlib.sha256(json.dumps(m['store'],sort_keys=True).encode()).hexdigest()[:16]
 product={'productKey':'PN-'+key[:16],'title':f['title'],'brandId':f['brandId'],'itemNumber':'PN-'+key[:24],
          'sevenDayReturnCode':f['sevenDayReturnCode'],'freightTemplateId':f['freightTemplateId'],
          'includeSizeSaleAttribute':len(dimensions)==2,'mainImageMode':'multi_set','detailMobile':True,**({'detailPolicy':dp.exemption(m)['type'],'detailExemptionReason':dp.exemption(m)['reason']} if dp.exemption(m) else {}),'saleAttributeComponents':definitions}
 for field in ('packageLengthMm','packageWidthMm','packageHeightMm','weightKg'):product[field]=f[field]
 skus=[];styles=[];sizes=[];images=[];sku_images={v['key']:v['skuImage'] for v in m['variants']}
 for i,item in enumerate(m['mainImages'],1):images.append({'imageKey':item.get('id') or f'M{i}','role':'spu_main','localPath':item['localPath'],'order':i,'mediaCategoryId':reference['media']['defaultCategoryId']})
 for i,s in enumerate(f['skus'],1):
  values=s.get('attributes') or {};style=values.get(dimensions[0]) or s['spec'];size=values.get(dimensions[1]) if len(dimensions)==2 else s['spec']
  if not size:raise ValueError('Missing explicit SKU dimension value')
  if style not in styles:styles.append(style)
  if size not in sizes:sizes.append(size)
  mapped=lambda field,value:hashlib.sha256((key+'|'+field+'|'+value).encode()).hexdigest()[:32]
  skus.append({'skuKey':s['key'],'jdPrice':str(s['jdPrice']),'stock':int(s['stock']),'enabled':True,'vendorSku':s.get('vendorSku') or f'PN-{key[:12]}-{i:03d}',
               'styleAlias':style,'sizeAlias':size,'styleMappingId':mapped('style',style),'sizeMappingId':mapped('size',size),
               'styleOrder':styles.index(style)+1,'sizeOrder':sizes.index(size)+1,'skuAttributes':deepcopy(s['skuAttributes']),**({'styleTemplateSkuProps':deepcopy(s['styleTemplateSkuProps'])} if s.get('styleTemplateSkuProps') else {}),**({'sizeTemplateSkuProps':deepcopy(s['sizeTemplateSkuProps'])} if s.get('sizeTemplateSkuProps') else {})})
  if s['key'] not in sku_images:raise ValueError('Missing generated SKU image')
  item=sku_images[s['key']];local=item['localPath'] if isinstance(item,dict) else item
  images.insert(len(m['mainImages'])+i-1,{'imageKey':f'SKU-{i:02d}','skuKey':s['key'],'role':'sku_main','localPath':local,'order':1,'mediaCategoryId':reference['media']['defaultCategoryId']})
 for i,item in enumerate(m['detailImages'],1):images.append({'imageKey':item.get('id') or f'D{i}','role':'detail','localPath':item['localPath'],'order':i,'mediaCategoryId':reference['media']['defaultCategoryId']})
 listing={'category':{'id':int(f['categoryId'])},'product':product,'categoryAttributes':deepcopy(f['categoryAttributes']),'skus':skus,'images':images}
 errors,warnings=cli.validate_manifest(root/'listing.json',listing,reference)
 if errors:raise ValueError('Local preflight failed: '+'; '.join(errors))
 return listing

def review_package(root):
 root=Path(root);m=read_manifest(root);digest=review_digest(m,root);m['review']={'digest':digest,'at':time.strftime('%Y-%m-%dT%H:%M:%S'),'confirmedByUser':False};atomic_json(root/'manifest.json',m)
 facts=m.get('facts') or {};lines=['# 发布前确认清单','',f"店铺：{m['store']['shopName']}（{m['store']['profile']} / {m['store']['venderId']}）",f"类目：{facts.get('categoryId','待确认')}",f"标题：{facts.get('title') or m['title']}",f"品牌ID：{facts.get('brandId','待确认')}",f"包装/重量：{facts.get('packageLengthMm')} × {facts.get('packageWidthMm')} × {facts.get('packageHeightMm')} mm / {facts.get('weightKg')} kg",f"运费模板：{facts.get('freightTemplateId','待确认')}",f"无理由退货代码：{facts.get('sevenDayReturnCode','待确认')}",'','|SKU|规格|京东价|库存|','|---|---|---|---|']
 for s in facts.get('skus') or []:lines.append(f"|{s['key']}|{s['spec']}|{s.get('jdPrice')}|{s.get('stock')}|")
 pending_keys = list(m.get('skuDetailPendingKeys') or [])
 if m.get('skuDetailManualPending') and not pending_keys:
     pending_keys = [s['key'] for s in facts.get('skus') or []]
 lines += [
     '',
     f"详情模式：{m.get('detailMode') or 'SPU'}",
     f"SKU 详情待手动设置：{'是' if m.get('skuDetailManualPending') else '否'}",
     f"待设置 SKU：{'、'.join(pending_keys) if pending_keys else '无'}",
     '客户端操作步骤：' + '；'.join(m.get('skuDetailManualSteps') or []),
 ]
 gate=dp.check_detail_set(m,root);details=m.get('detailImages') or []
 lines += ['','## 详情页（发布前门槛：'+('通过' if gate['ok'] else '未通过，禁止发布')+'）',f'详情页：{len(details)} 张（默认6-8张，宽790px，PC与手机端同图）']
 if gate.get('exemption'):lines.append(f"例外原因（{gate['exemption']['type']}）：{gate['exemption']['reason']}")
 for i,d in enumerate(details,1):lines.append(f"{i}. {d.get('id')}｜{dp.KIND_TITLES.get(d.get('module'),d.get('module') or '')}｜SKU：{','.join(d.get('skuKeys') or []) or '通用'}")
 lines += [f'- 问题：{p}' for p in gate['problems']]
 if details:
  overview=dp.overview_image([package_path(root,d['localPath']) for d in details],root/'详情图'/'详情页总览.jpg');lines += ['',f"![详情页总览]({overview.relative_to(root).as_posix()})（仅预览，不上传）"]
 lines += ['','## 图片预览']
 for item in media_entries(m):lines.append(f"![图片]({item['localPath']})")
 lines += ['',f'确认摘要：`{digest}`','未收到用户明确确认，不得调用 prepare 或 publish；图片/价格等有任何变化需重新预览确认。']
 (root/'确认清单.md').write_text('\n'.join(lines),encoding='utf-8')
 page='<html><meta charset="utf-8"><title>实拍上新预览</title><style>body{font:16px sans-serif;padding:24px}img{max-width:450px;margin:8px;vertical-align:top}pre{white-space:pre-wrap}</style><h1>实拍上新预览（尚未发布）</h1><pre>'+html.escape('\n'.join(lines[:15]))+'</pre><h2>详情页：'+str(len(details))+' 张</h2><pre>'+html.escape('\n'.join(l for l in lines if l.startswith('例外') or l.startswith('- 问题') or l[:1].isdigit()))+'</pre>'+('<img src="详情图/详情页总览.jpg" style="max-width:100%">' if details else '')
 for item in media_entries(m):page+='<figure><img src="'+html.escape(item['localPath'],quote=True)+'"><figcaption>'+html.escape(item['localPath'])+'</figcaption></figure>'
 (root/'preview.html').write_text(page+'</html>',encoding='utf-8');return {'digest':digest,'checklist':str(root/'确认清单.md'),'preview':str(root/'preview.html'),'detailCount':len(details),'detailGate':gate['ok'],'detailProblems':gate['problems']}

def check_review(root,digest):
 m=read_manifest(root)
 if not digest or (m.get('review') or {}).get('digest')!=digest or review_digest(m,root)!=digest:raise ValueError('Review changed or missing; show current preview and ask user confirmation')
 return m

def accept_images(root,digest,*,confirm):
 if confirm!='PHOTOS_REVIEWED':raise ValueError('Only after user preview acceptance: --confirm PHOTOS_REVIEWED')
 root=Path(root);m=check_review(root,digest)
 if m.get('qualityProblems'):raise ValueError('Known image identity/text issues must be fixed and reviewed first')
 gate=dp.check_detail_set(m,root)
 if not gate['ok']:raise ValueError('详情页未通过发布前检查，先补生成：'+'；'.join(gate['problems']))
 m['imageReview']={'ok':True,'digest':digest,'by':'USER_CONFIRMED','at':time.strftime('%Y-%m-%dT%H:%M:%S')}
 atomic_json(root/'manifest.json',m);return m['imageReview']

@contextmanager
def package_lock(root,name):
 lock=Path(root)/name
 try:fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY);os.close(fd)
 except FileExistsError:raise ReconcileRequired('Another operation owns this package; inspect before recovery')
 try:yield
 finally:lock.unlink(missing_ok=True)

def prepare_package(root,reference,*,confirm,digest):
 if confirm!='PREPARE_PHOTO_LISTING':raise ValueError('Explicit reviewed-image preparation confirmation is required')
 with package_lock(root,'.prepare.lock'):
  return _prepare_package(root,reference,confirm=confirm,digest=digest)

def _prepare_package(root,reference,*,confirm,digest):
 if confirm!='PREPARE_PHOTO_LISTING':raise ValueError('Image upload and platform validation require --confirm PREPARE_PHOTO_LISTING after preview')
 root=Path(root);m=check_review(root,digest)
 if not (m.get('imageReview') or {}).get('ok') or m['imageReview'].get('digest')!=digest or m.get('qualityProblems'):raise ValueError('User must accept current image identity/text before platform preparation')
 if (m.get('productId') or m.get('applyId') or (root/'.publish/publish-response.json').exists()
     or load(root/'state.json',{}).get('status') in ('SUBMITTING','UNKNOWN','SUCCEEDED')):
  raise ReconcileRequired('Reconcile the existing submission first')
 verify_store(m['store'])
 facts = m.get('facts') or {}
 cli.check_write_brand(facts.get('categoryId'), facts.get('brandId'))
 listing=build_listing(m,root,reference);began=time.monotonic();runtime=root/'.publish';runtime.mkdir(exist_ok=True)
 ledger_path=runtime/'uploads.json';uploads=load(ledger_path,{}) or {};zone=reference['media']['zoneId'];cat=reference['media']['defaultCategoryId']
 for image in listing['images']:
  file=package_path(root,image['localPath']);hash_=sha(file);record=uploads.get(hash_) or {}
  if not record.get('imgUrl'):
   if record.get('status') in ('SUBMITTING','UNKNOWN'):raise ReconcileRequired('An image upload outcome is unknown; reconcile in the image zone first')
   uploads[hash_]={'status':'SUBMITTING','sha256':hash_,'localPath':image['localPath']};atomic_json(ledger_path,uploads)
   snapshot=runtime/'upload-snapshots'/f'{hash_}.jpg';snapshot.parent.mkdir(exist_ok=True);shutil.copy2(file,snapshot)
   if sha(snapshot)!=hash_ or sha(file)!=hash_:raise ValueError('Image changed during preparation; review it again')
   try:result=cli.upload(zone,cat,snapshot)
   except Exception:
    uploads[hash_]['status']='UNKNOWN';atomic_json(ledger_path,uploads);raise ReconcileRequired('Image upload outcome unknown; never replay automatically') from None
   url=result.get('imgUrl') or result.get('imageUrl')
   if not url:raise ReconcileRequired('Image upload has no returned URL')
   record={'status':'SUCCEEDED','imgUrl':url,'sha256':hash_};uploads[hash_]=record;atomic_json(ledger_path,uploads)
  image['upload']={'imgUrl':record['imgUrl'],'status':'uploaded'}
 check_review(root,digest)
 atomic_json(root/'listing.json',listing);paths=cli.write_publish_payloads(root/'listing.json',runtime)
 response=cli.run_jdo_large(url='/rest/sp-product/v0/product-schemas/validations',method='POST',body_path=Path(paths['paths']['validation']),skill_id='jdo-product-publish',yes=True)
 atomic_json(runtime/'validation-response.json',response)
 strong=[v for v in pipeline.validation_violations(response) if int(v.get('detectResult') or 0)==1]
 if strong:raise ValueError('Platform validation rejected the listing; review violations in validation-response.json')
 for item in media_entries(m):
  raw=uploads[sha(package_path(root,item['localPath']))]['imgUrl'];item['imgUrl']=raw;item['onlineUrl']=cli.detail_image_url(raw)
 m['title']=m['facts']['title'];m['category']={'id':int(m['facts']['categoryId'])};m['sellingPoints']=m['facts'].get('sellingPoints') or []
 contract={'reviewDigest':digest,'bodySha256':sha(runtime/'publish-body.json'),'listingSha256':sha(root/'listing.json'),'itemNumber':listing['product']['itemNumber']}
 atomic_json(runtime/'prepared.json',contract);m['status']='PREPARED_AWAITING_CONFIRMATION';m['timings']['prepareSeconds']=round(time.monotonic()-began,2)
 by_key={s['skuKey']:s for s in listing['skus']}
 for v in m['variants']:
  s=by_key[v['key']];v.update({'spec':s['styleAlias'],'vendorSku':s['vendorSku'],'jdPrice':s['jdPrice'],'stock':s['stock']})
 atomic_json(root/'manifest.json',m);return {'status':m['status'],'reviewDigest':digest,'prepared':contract,'published':False}

_REFUSAL_CODES = {'1010300506','10103001002','99904030007','99904030008'}
_CREATE_URL = '/rest/sp-product/v0/product-applies'


def _store_key(store):
 return {k:str(store[k]) for k in ('profile','venderId','shopId') if k in store}


def _refusal_bound(record,store):
 return (isinstance(record,dict) and record.get('status')=='REJECTED'
         and record.get('store')==_store_key(store) and record.get('itemNumber')
         and re.fullmatch('[a-f0-9]{64}',str(record.get('bodySha256')))
         and record.get('noIssuedIds') is True and record.get('noPartialResults') is True
         and not any(record.get(k) for k in ('productId','applyId'))
         and record.get('platformCodes') and set(record['platformCodes']) <= _REFUSAL_CODES)


def _retry_confirmed(root,store,state,prepared):
 runtime=root/'.publish'
 refused=load(runtime/'rejection.json',{})
 evidence=load(runtime/'no-product-evidence.json',{})
 if (not _refusal_bound(refused,store) or state.get('status')!='REJECTED_CONFIRMED'
     or state.get('rejectionSha256')!=sha(runtime/'rejection.json')
     or not evidence or state.get('evidenceSha256')!=sha(runtime/'no-product-evidence.json')
     or evidence.get('previousStatus')!='REJECTED' or evidence.get('matches')!=[]
     or evidence.get('bodySha256')!=refused['bodySha256']
     or prepared.get('itemNumber')!=refused['itemNumber'] or state.get('itemNumber')!=refused['itemNumber']):
  raise ReconcileRequired('原拒绝或未创建证据未能绑定本店原请求，禁止重新提交')


def _reply_data(reply):
 if not isinstance(reply,dict) or not isinstance(reply.get('data'),dict):
  raise ReconcileRequired('缺少完整的原平台回执，请只读核对')
 for part in (reply,reply['data']):
  if (part.get('success',True) is not True or part.get('ok',True) is not True or part.get('complete',True) is not True
      or part.get('errorList') or part.get('partial') or part.get('truncated')):
   raise ReconcileRequired('原平台回执含失败或未决结果，请只读核对')
 return reply['data']


def _id(value):
 if not re.fullmatch('[1-9][0-9]*',str(value)):
  raise ReconcileRequired('商品或申请编号无效，请核对原回执')
 return str(value)


def _application(store,pid,aid):
 reply=cli.get('jdo-product-update','/rest/sp-product/v0/product-apply/{applyId}',
               {'applyId':_id(aid if aid is not None else pid),'scene':'pop'})
 apply=_reply_data(reply)
 product=apply.get('productInfo') or {}
 info=apply.get('applyInfo') or {}
 if any(k in row and str(row[k])!=str(store[k]) for row in (apply,product,info)
        for k in ('shopId','venderId') if k in store):
  raise ReconcileRequired('申请单店铺与本次核验不一致')
 if aid is not None:
  _id(product.get('productId'))
  if (_id(info.get('applyId'))!=_id(aid)
      or str(info.get('draftComputeStatus')) not in ('1','2','3')):
   raise ReconcileRequired('原申请编号或审核状态未核实，请继续回查原单')
 elif str(info.get('draftComputeStatus'))=='3':
  raise ReconcileRequired('未绑定原申请编号，不能将当前驳回归于本次提交')
 if pid is not None and 'productId' in product and _id(product['productId'])!=_id(pid):
  raise ReconcileRequired('回读申请与本次商品编号不一致')
 return apply


def publish_package(root,*,confirm,digest):
 if confirm!='PUBLISH_TO_JD':raise ValueError('Explicit user confirmation PUBLISH_TO_JD is required')
 root=Path(root);m=check_review(root,digest);runtime=root/'.publish';prepared=load(runtime/'prepared.json')
 if not prepared or prepared.get('reviewDigest')!=digest or sha(runtime/'publish-body.json')!=prepared['bodySha256'] or sha(root/'listing.json')!=prepared['listingSha256']:raise ValueError('Prepared payload no longer matches reviewed materials')
 state_path=root/'state.json'
 with package_lock(root,'.publish.lock'):
  state=load(state_path,{}) or {}
  m=check_review(root,digest)
  if (m.get('productId') or m.get('applyId') or state.get('status') in ('SUBMITTING','UNKNOWN','SUCCEEDED','REJECTED')
      or (runtime/'publish-response.json').exists()):
   return reconcile_package(root)
  if state.get('status')=='REJECTED_CONFIRMED':
   _retry_confirmed(root,m['store'],state,prepared)
  elif state.get('status') not in (None,'INFORMATION_PENDING') or (runtime/'rejection.json').exists():
   raise ReconcileRequired('原提交状态不明，请先核对原单')
  verify_store(m['store']);existing=pipeline.find_existing_product(prepared['itemNumber'])
  if existing:
   if existing.get('itemNum')!=prepared['itemNumber']:
    raise ReconcileRequired('已有候选的货号尚未核实，禁止新建')
   atomic_json(state_path,{'status':'SUBMITTING','itemNumber':prepared['itemNumber'],'productId':int(_id(existing['productId']))})
   return reconcile_package(root)
  began=time.monotonic()
  if (load(runtime/'prepared.json')!=prepared or sha(runtime/'publish-body.json')!=prepared['bodySha256']
      or sha(root/'listing.json')!=prepared['listingSha256']):
   raise ReconcileRequired('核验期间草稿已变化，请重新确认当前资料')
  cli.check_publish_body(load(runtime/'publish-body.json'))
  intent={'status':'SUBMITTING','itemNumber':prepared['itemNumber'],'bodySha256':prepared['bodySha256'],
          'store':_store_key(m['store'])}
  atomic_json(state_path,intent)
  try:response=cli.run_jdo_large(url=_CREATE_URL,method='POST',body_path=runtime/'publish-body.json',skill_id='jdo-product-publish',yes=True)
  except Exception as exc:
   codes=getattr(exc,'platform_codes',[])
   if (isinstance(exc,cli.JdoError) and getattr(exc,'platform_call',None)==('POST',_CREATE_URL)
       and getattr(exc,'no_issued_ids',False) is True and getattr(exc,'no_partial_results',False) is True
       and codes and set(codes)<=_REFUSAL_CODES):
    record={**intent,'status':'REJECTED','platformCodes':codes,'noIssuedIds':True,'noPartialResults':True,
            'reason':str(exc)[:600],'at':time.strftime('%Y-%m-%dT%H:%M:%S')}
    atomic_json(runtime/'rejection.json',record);atomic_json(state_path,record)
    raise ReconcileRequired('平台明确拒绝了原请求，请核对拒绝原因并确认原单未创建后再处理') from None
   atomic_json(state_path,{**intent,'status':'UNKNOWN'})
   raise ReconcileRequired('提交结果不明，仅可核对原请求，禁止重新提交') from None
  atomic_json(runtime/'publish-response.json',response)
  data=_reply_data(response)
  if data.get('applyId') is not None:
   intent['applyId']=_id(data['applyId'])
  if not data.get('productId'):
   atomic_json(state_path,intent)
   raise ReconcileRequired('尚未取得商品编号，保留原申请并继续只读回查')
  m['productId']=int(_id(data['productId']))
  if 'applyId' in intent:m['applyId']=intent['applyId']
  m['status']='PUBLISHED_UNVERIFIED';m['timings']['publishSeconds']=round(time.monotonic()-began,2)
  atomic_json(root/'manifest.json',m)
  atomic_json(state_path,{**intent,'status':'SUCCEEDED','productId':m['productId']})
 return verify_package(root)


def confirm_not_created(root,*,reason):
 """Only a bound, definitive rejection can be cleared. A list miss cannot disprove a timeout."""
 root=Path(root);runtime=root/'.publish';state_path=root/'state.json'
 if not str(reason or '').strip():raise ValueError('请记录原请求被拒原因')
 with package_lock(root,'.publish.lock'):
  m=read_manifest(root)
  state=load(state_path,{}) or {}
  if (not _refusal_bound(state,m['store']) or state!=load(runtime/'rejection.json')
      or m.get('productId') or m.get('applyId') or (runtime/'publish-response.json').exists()):
   raise ReconcileRequired('缺少本店原请求明确未受理的回执，商品列表未命中不解除待核状态')
  verify_store(m['store'])
  item=state['itemNumber']
  title=(m.get('facts') or {}).get('title') or m['title']
  matches=[{'productId':r['productId'],'itemNum':r.get('itemNum'),
            'by':'itemNumber' if r.get('itemNum')==item else 'title'}
           for r in pipeline.list_products(require_success=True)
           if r.get('itemNum')==item or r.get('productName')==title]
  evidence={'checkedAt':time.strftime('%Y-%m-%dT%H:%M:%S'),'itemNumber':item,'title':title,'matches':matches,
            'previousStatus':'REJECTED','bodySha256':state['bodySha256'],'previousReason':state.get('reason'),
            'userReason':str(reason)[:400]}
  atomic_json(runtime/'no-product-evidence.json',evidence)
  if matches:raise ReconcileRequired('存在同货号或同标题的候选商品，须先核对归属，禁止重提')
  atomic_json(state_path,{'status':'REJECTED_CONFIRMED','itemNumber':item,'confirmedAt':evidence['checkedAt'],
                          'rejectionSha256':sha(runtime/'rejection.json'),'evidenceSha256':sha(runtime/'no-product-evidence.json')})
  return evidence


def _original_ids(root,m):
 state=load(root/'state.json',{}) or {}
 if state.get('store') is not None and state['store']!=_store_key(m['store']):
  raise ReconcileRequired('原请求与当前店铺不匹配')
 if state.get('bodySha256'):
  body=root/'.publish/publish-body.json'
  if not body.is_file() or sha(body)!=state['bodySha256']:
   raise ReconcileRequired('原发布请求缺失或已改变，禁止用其他请求的回执补录')
 response=load(root/'.publish/publish-response.json')
 data=_reply_data(response) if response is not None else {}
 if state.get('status') in ('UNKNOWN','REJECTED','REJECTED_CONFIRMED') and data:
  raise ReconcileRequired('原提交状态与本地回执冲突，保留原件待核')
 def unique(key):
  values={_id(r[key]) for r in (m,state,data) if r.get(key) is not None}
  if len(values)>1:raise ReconcileRequired('原提交回执与本地商品或申请编号冲突')
  return next(iter(values),None)
 return unique('productId'),unique('applyId')


def reconcile_package(root):
 root=Path(root);m=read_manifest(root);verify_store(m['store'])
 pid,aid=_original_ids(root,m)
 if not pid and aid:
  apply=_application(m['store'],None,aid)
  pid=_id(apply['productInfo']['productId'])
 if not pid:
  raise ReconcileRequired('缺少原请求的商品或申请编号，同货号候选不能代替原回执，禁止重提')
 if aid:m['applyId']=aid
 m['productId']=int(pid);m['status']='PUBLISHED_UNVERIFIED';atomic_json(root/'manifest.json',m)
 return verify_package(root)

def verify_package(root,attempts=18,interval=10):
 root=Path(root);m=read_manifest(root)
 if not m.get('productId'):raise ValueError('No published product ID; use reconcile')
 verify_store(m['store']);listing=load(root/'listing.json');pid=int(m['productId']);began=time.monotonic();detail={};apply={}
 _,aid=_original_ids(root,m)
 for n in range(attempts):
  try:
   apply=_application(m['store'],pid,aid)
   if int((apply.get('applyInfo') or {}).get('draftComputeStatus') or 0)==3:
    m['status']='PRODUCT_APPLY_REJECTED';atomic_json(root/'manifest.json',m);raise ValueError('Platform rejected product application')
   detail=_reply_data(cli.get('jdo-product-status','/rest/sp-product/v0/products/{productId}',{'productId':pid,'scene':'pop'}))
   product=detail.get('productInfo') or {}
   if ((aid is not None or 'productId' in product) and str(product.get('productId'))!=str(pid)
       or any(k in row and str(row[k])!=str(m['store'][k]) for row in (detail,product)
              for k in ('shopId','venderId') if k in m['store'])):
    raise ReconcileRequired('线上商品或店铺与原提交回执不一致')
   if detail.get('skuList') and int((apply.get('applyInfo') or {}).get('draftComputeStatus') or 0)!=1:break
  except cli.JdoError as e:
   if '未查询到商品信息' not in str(e):raise
  if n+1<attempts:time.sleep(interval)
 else:raise ReconcileRequired('Product propagation pending; only retry readback')
 atomic_json(root/'.publish/readback-apply.json',apply);atomic_json(root/'.publish/readback-product.json',detail)
 expected={s['vendorSku']:s for s in listing['skus']};online={str(s.get('outerId')):s for s in detail['skuList']};problems=[]
 pending=sku_detail_pending(detail,expected)
 m['detailMode']='SPU';m['skuDetailManualPending']=bool(pending);m['skuDetailPendingKeys']=pending
 m['skuDetailReadback']={'productInfoDetailDescPresent':bool((((apply.get('productInfo') or {}).get('productDetailDesc') or {}).get('desc') or '').strip()),'pendingSkuKeys':pending,'checkedAt':time.strftime('%Y-%m-%dT%H:%M:%S')}
 if set(online)!=set(expected) or len(detail['skuList'])!=len(expected):problems.append('SKU merchant-code set mismatch')
 from image_patch_update import group_urls
 groups=group_urls(apply)
 if (detail.get('productInfo') or {}).get('productName')!=listing['product']['title']:problems.append('title mismatch')
 if cli.product_status_code(detail.get('productInfo') or {}) not in ON_SALE_STATUSES:problems.append('product not on sale')
 expected_main=[i['upload']['imgUrl'] for i in listing['images'] if i['role']=='spu_main']
 if groups.get('0000000000')!=expected_main:problems.append('SPU main image order mismatch')
 stocks={str(s.get('skuId')):s for s in cli.query_sku_stocks([int(s['skuId']) for s in detail['skuList']])}
 for key,sku in expected.items():
  remote=online.get(key)
  if not remote:continue
  value=(remote.get('priceInfo') or {}).get('jdPrice')
  if value is None or float(value)!=float(sku['jdPrice']):problems.append('price '+key)
  if int(remote.get('skuEnableStatus') or 0)!=1:problems.append('disabled SKU '+key)
  status=remote.get('skuStats') if 'skuStats' in remote else remote.get('skuStatus')
  if int((status or {}).get('onOffShelfStatus') or 0)!=1:problems.append('SKU not on shelf '+key)
  stock=stocks.get(str(remote['skuId'])) or {}
  actual_stock=stock.get('stockNum')
  if actual_stock is None or int(actual_stock)!=int(sku['stock']):problems.append('stock '+key)
  sale=remote.get('saleAttrs') or [];actual_aliases=[s.get('attrValueAlias') for s in sale]
  wanted=[sku['styleAlias']]+([sku['sizeAlias']] if listing['product']['includeSizeSaleAttribute'] else [])
  if actual_aliases!=wanted:problems.append('sale specifications '+key)
  sku_urls=[i['upload']['imgUrl'] for i in listing['images'] if i['role']=='sku_main' and i['skuKey']==sku['skuKey']]+expected_main[1:]
  if not sale or groups.get(str(sale[0].get('attrValues'))) != sku_urls:problems.append('SKU gallery '+key)
  for v in m['variants']:
   if v.get('vendorSku')==key:v['skuId']=int(remote['skuId'])
 details=[cli.detail_image_url(i['upload']['imgUrl']) for i in listing['images'] if i['role']=='detail']
 for d,url in zip(m.get('detailImages') or [],details):d['onlineUrl']=url
 readback=dp.readback_detail((apply.get('productInfo') or {}).get('productDetailDesc') or {},details);detail_problems=list(readback['problems'])
 local_gate=dp.check_detail_set(m,root)
 if not local_gate['ok']:detail_problems += ['local detail gate: '+x for x in local_gate['problems']]
 problems += ['detail '+x for x in detail_problems]
 sale_problems=[x for x in problems if not x.startswith('detail ')]
 m['detailPlan']={'moduleCount':len(m.get('detailImages') or []),'width':dp.OUTPUT_WIDTH,'exemption':local_gate.get('exemption'),'readback':{k:v for k,v in readback.items() if k!='problems'},'modules':[{'id':d.get('id'),'kind':d.get('module'),'localPath':d.get('localPath'),'skuKeys':d.get('skuKeys') or [],'onlineUrl':d.get('onlineUrl') or ''} for d in m.get('detailImages') or []]}
 m['deliveryChecks']={'platformValidationPassed':bool((load(root/'.publish/validation-response.json',{}) is not None) and not [v for v in pipeline.validation_violations(load(root/'.publish/validation-response.json',{}) or {}) if int(v.get('detectResult') or 0)==1]),'productOnSale':'product not on sale' not in problems and not any(x.startswith(('SKU not on shelf','disabled SKU')) for x in problems),'detailQualityPassed':not detail_problems,'checkedAt':time.strftime('%Y-%m-%dT%H:%M:%S')}
 m['deliveryChecks']=dp.delivery_checks(m);m['deliveryChecks']['statement']=dp.completion_statement(m['deliveryChecks'])
 m['skuIds']=[int(s['skuId']) for s in detail['skuList']];m['status']='VERIFIED' if not problems else 'VERIFICATION_FAILED';m['timings']['verifySeconds']=round(time.monotonic()-began,2);m['verification']={'problems':problems,'skuCount':len(online),'at':time.strftime('%Y-%m-%dT%H:%M:%S')}
 atomic_json(root/'manifest.json',m);atomic_json(root/'.publish/verification.json',m['verification']);return {'status':m['status'],'productId':pid,'skuIds':m['skuIds'],'problems':problems,'deliveryChecks':dp.delivery_checks(m),'statement':m['deliveryChecks']['statement']}

def main(argv=None):
 for stream in (sys.stdout,sys.stderr):
  if hasattr(stream,'reconfigure'):stream.reconfigure(encoding='utf-8',errors='replace')
 parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='command',required=True)
 import listing_eligibility_entry as eligibility
 eligibility.register(sub)
 init=sub.add_parser('init');init.add_argument('--package',required=True,type=Path);init.add_argument('--shop',required=True);init.add_argument('--photos',nargs='+',required=True,type=Path);init.add_argument('--title',required=True)
 choice=init.add_mutually_exclusive_group(required=True);choice.add_argument('--reference');choice.add_argument('--no-reference',action='store_true')
 for name in ('refresh','reference','set-facts','questions','make-plan','generate','review','accept-images','prepare','publish','verify','reconcile','confirm-not-created','discover-sale-templates','apply-sale-templates'):
  p=sub.add_parser(name);p.add_argument('--package',required=True,type=Path)
  if name=='refresh':p.add_argument('--timeout-seconds',type=float,default=45);p.add_argument('--term',action='append',default=[],help='从本店授权类目按商品事实查找，可重复');p.add_argument('--category-id',type=int);p.add_argument('--category-name',default='');p.add_argument('--brand-category-id',type=int)
  if name=='confirm-not-created':p.add_argument('--reason',required=True)
  if name=='set-facts':p.add_argument('--facts',required=True,type=Path);p.add_argument('--style',type=Path)
  if name=='make-plan':p.add_argument('--preview',action='store_true');p.add_argument('--only',choices=['detail'],help='只重做详情模块（已有主图/SKU图不变）')
  if name=='make-plan':p.add_argument('--image-prompts-file',type=Path,help='预览已接受样张时使用原图位及 reusePhoto')
  if name=='generate':p.add_argument('--redo',nargs='*',default=[])
  if name in ('prepare','publish','accept-images'):p.add_argument('--confirm',required=True);p.add_argument('--review-digest',required=True)
 for name in ('make-sample','accept-sample','sample-context'):
  p=sub.add_parser(name);p.add_argument('--package',required=True,type=Path);p.add_argument('--image-id',required=True)
  if name=='make-sample':p.add_argument('--image-prompts-file',required=True,type=Path)
  if name=='accept-sample':p.add_argument('--evidence',required=True)
 args=parser.parse_args(argv);command=args.command;command_began=time.monotonic()
 try:
  if command=='eligibility':
   result=eligibility.check(args,cli,read_manifest,atomic_json)
   print(json.dumps(result,ensure_ascii=False,indent=2));return 0
  root=args.package.resolve()
  if command=='init':
   shop=args.shop
   if shop.lower().endswith('.lnk'):
    link=Path(shop)
    if not link.is_file():raise ValueError('The exact shop shortcut is missing')
    shop=link.stem.removeprefix('京麦-')
   result=create_package(root,ensure_shop(shop),args.photos,args.title,args.reference,True)
  elif command=='refresh':
   with eligibility.read_budget(args.timeout_seconds):
    m=read_manifest(root)
    cli.verify_store_identity(m['store'], m['store']['profile'])
    r=cli.refresh_reference(root/'reference.json', args.category_id, args.category_name, args.brand_category_id, terms=args.term)
    r['store']=m['store']
    atomic_json(root/'reference.json',r)
   result={'category':r['category'],'brandlessAllowed':cli.brandless_option(r['schema']),
           'authorizedBrandCount':r['authorizedBrandCount'],'thirdCategoryId':r['thirdCategoryId']}
  elif command=='reference':result=collect_reference(root)
  elif command=='set-facts':
   m=read_manifest(root);f=load(args.facts);reject_credentials(f)
   if not isinstance(f,dict):raise ValueError('Facts must be a JSON object')
   m['facts']=f;m['title']=f.get('title') or m['title'];m['sellingPoints']=f.get('sellingPoints') or [];m.pop('review',None)
   if args.style:
    style=load(args.style);reject_credentials(style);m['reference']['styleSummary']=str(style.get('styleSummary') or DEFAULT_STYLE)
   atomic_json(root/'manifest.json',m);result={'missing':missing_information(f,load(root/'reference.json',{}))}
  elif command=='questions':
   m=read_manifest(root);reference=load(root/'reference.json',{});missing=missing_information(m.get('facts') or {},reference)
   structured=load(root/'sale-attr-templates.json',{}) or {};missing=missing+(['sale-attribute-template:'+m_['attrName'] for m_ in structured.get('missing') or []])
   question={'askTogetherOnce':True,'missingFields':missing,**({'saleAttributeQuestion':structured['ask']} if structured.get('ask') else {}),'rule':'参数必须由用户提供或明确确认；看不清的结构要求补拍，不按参考商品猜参数'}
   atomic_json(root/'missing-information.json',question);result=question
  elif command=='make-sample':result=make_sample(root,load(args.image_prompts_file),args.image_id)
  elif command=='accept-sample':
   with package_lock(root,'.sample-accept.lock'):result=photo_samples.accept_sample(root,args.image_id,args.evidence,read_manifest)
  elif command=='sample-context':result=photo_samples.accepted_context(root,args.image_id,read_manifest)
  elif command=='make-plan':
   r=make_plan(root,preview=args.preview,only=args.only,design=load(args.image_prompts_file) if args.image_prompts_file else None);result={'tasks':len(r['tasks']),'previewOnly':args.preview,'detailModules':r['detailModules']}
  elif command=='generate':
   plan=load(root/'plan.json')
   for task in plan:
    if task.get('reusePhoto'):
     accepted=photo_samples.accepted_context(root,task['id'],read_manifest)
     if accepted['reusePhoto']!=task['reusePhoto'] or (accepted['role'],accepted['skuKey'])!=(task['role'],task.get('skuKey')):
      raise ValueError('原样张与本图位或规格不一致')
   result=generate_tasks([t for t in plan if not t.get('reusePhoto')],root/'.generation',redo=args.redo)
   materialize_generated(root,plan,result);review_package(root);result={k:v for k,v in result.items() if k!='ledger'}
   result['reusedImages']=sum(bool(t.get('reusePhoto')) for t in plan)
  elif command=='review':result=review_package(root)
  elif command=='accept-images':result=accept_images(root,args.review_digest,confirm=args.confirm)
  elif command=='prepare':result=prepare_package(root,load(root/'reference.json'),confirm=args.confirm,digest=args.review_digest)
  elif command=='publish':result=publish_package(root,confirm=args.confirm,digest=args.review_digest)
  elif command=='discover-sale-templates':result=discover_sale_templates(root,load(root/'reference.json',{}))
  elif command=='apply-sale-templates':result=apply_sale_templates(root)
  elif command=='confirm-not-created':result=confirm_not_created(root,reason=args.reason)
  elif command=='verify':result=verify_package(root)
  else:result=reconcile_package(root)
  if (root/'manifest.json').is_file():
   current=read_manifest(root);current.setdefault('timings',{})[command+'CommandSeconds']=round(time.monotonic()-command_began,2);atomic_json(root/'manifest.json',current)
  print(json.dumps(result,ensure_ascii=False,indent=2));return 0
 except (ValueError,ReconcileRequired,cli.JdoError,MoverError,OSError) as e:
  print(json.dumps({'ok':False,'type':type(e).__name__,'message':str(e)},ensure_ascii=False));return 2

if __name__=='__main__':raise SystemExit(main())
