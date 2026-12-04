# 同店原样复刻与逐图位交付

商家说“在这家店再上一个同样的商品”“除了这几个图位，其余与原链接一致”，从正常 `shop-copy same-shop` 入口开始。它从当前已核店的商品库读取源商品，原样复用同店图片与详情。默认不生成、重传或收取图片/视频制作费用。原商品首图已经优化时，保留实际源快照中的地址。

## 准备与发布

```text
python scripts/jd_product_pipeline.py shop-copy same-shop prepare --config shop.json --profile my-shop --source-product-id 701 --source-sku-id 907
python scripts/jd_product_pipeline.py shop-copy same-shop publish --config shop.json --profile my-shop --task TASK --approval FINGERPRINT --confirm PUBLISH_SAME_SHOP_COPY
python scripts/jd_product_pipeline.py shop-copy same-shop verify --config shop.json --profile my-shop --task TASK
python scripts/jd_product_pipeline.py shop-copy same-shop resume --config shop.json --profile my-shop --task TASK
```

商家包装器从 `run shop-copy -- same-shop ...` 启动。只知道买家 SKU 时可只传 `--source-sku-id`，入口从当前店铺 SKU 目录核实 SPU，并在源详情中确认规格归属。已有两种编号时一起传可省去目录查找。上例中的编号均为合成数据。

`prepare` 只读建品资料及素材，冻结店铺、源 SPU、选定 SKU、完整规格、价格、商品详情库存、各组所有位置、模板正文和素材回执。没有明确改变的位次沿用原组。一条业务引用对应一次新建任务，重复准备或重跑发布会沿用原任务。确实另建第二件商品时选择新的 `--copy-ref`。已有发布意图但平台结果未知时只沿原记录核对；创建响应已给申请编号但商品编号尚未就绪时从原申请读取。重复执行不会再发建品请求。

`publish` 在同店核身份、源商品未漂移和当前类目授权通过后，校验已批准的正文并发出一次建品请求。完成目标规格核对后，可在原授权内填明确空缺的信息分素材、已审核源主图视频。源属于系列且本次已明确新成员展示名时，在 `prepare` 传 `--series-display-name`，入口沿当前已核店窗口承接；买家系列选项另取前台证据。未给展示名时先检查现有成员并交付缺口。独立系列核验/追加的用法见[系列品管理](series-membership.md)。

`verify` 和不带发布确认的 `resume` 核对已签发的目标商品、全部源/目标 SKU、图位、素材与审核，不新建商品或补绑素材。需继续原来已批准的未完成写入，可在 `resume` 传同一 `--approval`、`--confirm PUBLISH_SAME_SHOP_COPY`。源或目标身份不能证明时保留原记录。采销端可用 `--endpoint` 指定本机已认证的京麦窗口；商家端由本店的已登记官方工作台会话承接。

源商品在准备后发生改变时，可在原 `prepare` 命令附 `--refresh`。仅在原创建尚未派发时生成新版本，原正文及其指纹仍可查看。重新核实新指纹后才能发布。已经派发的原单只走 `resume` / `verify`。

## 仅改变指定图位

如商家明确交办替换已准备好的图片，在 prepare 加 `--image-changes changes.json`。示例只允许在指定源图组的第 2 位放一张本次授权使用的图片空间图片。

```json
{"shopId":"11","venderId":"111","sourceProductId":"701","changes":[{"field":"mainImages","groupId":"source-group-1","position":2,"sourceUrl":"jfs/example/old.jpg","targetUrl":"jfs/example/new.jpg"}]}
```

图组可选 `mainImages` 或 `rectangleImages`，位置从 1 起。源图原地址须与该组该位逐字一致，同地址出现在其他位置时保留其他位置。改组内首位并需同步原先指向首位的 SKU logo 时，在这条变更中明确 `includeLinkedLogo: true`，准备回执会列对应 SKU。只处理已有位置，新增、删除和改组不能用替换授权代替。

## 回执

`gallery` 按公共组与销售规格归属对应目标组，分别核数量、顺序、每个位置的预期与回读 URL、规格图、白底图及 SKU logo。未回报的通道列在观察范围以外。默认建品使用各维度的原位次和新的非空 mappingId；同一规格值独立映射到同一目标引用，组与 SKU 组件都必须能指回正确的序列。任何未授权的错位、丢图或多图均单列。完整销售属性和结构化分项用于配对；图片、行号、价格和商家编码不作为关联依据。

`productFields`、`skuOrder`、`materials`、`video`、`series`、`listingStatus` 各有独立结论。素材受理、审核中、已通过和买家页面所见分别记录。商品库存范围为后台 SKU 详情的 `stockNum`。所有买家链接都使用已核实的新 SKU。指定了源链接 SKU 时，`buyerLink` 保留其对应规格；`skuLinks` 按源显示顺序列已确认的目标链接。采用同一商品下的另一个目标规格、源链接或后台商品编号均不能填补未匹配行。
