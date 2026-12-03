# 搬家后逐链接核对

店铺、目标商品和允许的写入范围沿用本次交办。先验两侧 Profile、shopId、venderId 和店名。遇到同源多目标，可用旧批次中的发布回执和线上商品回读追查每条链接，并复核当前商品和规格事实。同名、同图、图片空间里的候选都不能证明绑定成功。

```text
python scripts/jd_product_pipeline.py shop-copy history-census --target-profile TARGET --target-config target.json --history-dir original-run
python scripts/jd_product_pipeline.py shop-copy copy-materials --source-profile SOURCE --source-config source.json --source-product-id 701 --target-profile TARGET --target-config target.json --target-product-id 802 --target-product-id 803 --history-dir original-run
```

指定目标的只读核对会复用本次源快照。加 `--health` 后，多个目标共用一次按店铺身份隔离的健康分页。写入使用 `--confirm FILL_MISSING_COPY_MATERIALS`，每个目标重新读取源和目标事实，只填明确缺失的槽位。目标已有不同内容、平台未回该 SKU、审核中、请求结果未知，都保留具体状态。批量和单链接都返回本机回执路径。用原范围重跑会先核对槽位及旧请求；每个目标的独立锁防止并发重复补绑。

`copy-short-titles` 接受两侧与上例相同的身份参数和一个目标 SPU。采销端从同一安装根的 `jd-material-pop` 读取平台模板；源码分开存放时传 `--materials-root <该 Skill 目录>`。本机回执区分已匹配、来源为空、目标已保留和待补的 SKU。输出工作表供信息分模块在目标店授权下导入并回读，准备工作表时平台写入数为 0。

## 核对两个已有商品

只有历史工作目录、没有现行冻结任务时，先按客户给的店铺、原回执或链接核实这次所指的两个 SPU。链接上的 SKU 属于哪个 SPU，要用店铺商品详情验证。相同标题、相似数量和同源的另一个目标仅是候选；两个对应关系仍有歧义时保留候选并询问。已确认的配对可直接运行。原链接给了具体 SKU 时传对应参数，读到的商品必须包含它。

```text
python scripts/jd_product_pipeline.py shop-copy compare-existing --source-config source.json --source-profile SOURCE --source-product-id 701 --source-sku-id 907 --target-config target.json --target-profile TARGET --target-product-id 802 --target-sku-id 808 --csv comparison.csv
```

CSV 可省略，入口在本机回执目录自动保存 CSV 和 JSON。从 JSON 读取两侧店铺、商品 ID、商品名、规格数、成功匹配数及未匹配数。CSV 的每一行代表一个源 SKU，按源销售维度及各值的 `attrValuesSeqNo` 排列。缺少源排序证据时保留各行，留空显示位次；同规格重复、字段不齐或目标缺 SKU 时留空目标 SKU/链接并列出原因。规格组合作为配对依据，货号、价格、库存和 SKU 编号都可以不同。后台两维分别对照；每一维列出缺值、多值、共有值相对先后，避免把删去一个值产生的整段位移计作多个调序问题。

只读核查沿用原样复刻处理稀疏 SKU 的同一排序算法。现存组合无法同时呈现各维度先后时，保留所有行，逐行位次留空。结构化规格的显示别名可能被改写：两店数量差额可以直接计数，单条漏规格则须有独立配对证据。尚有目标 SKU 无法归属时，无法配对的源行标为 `unverified`；该行无目标链接。若所有目标 SKU 都已唯一对应到其他源行，余下完整且无同规格的源行标为 `absent-from-target-readback`。逐轴缺值、多值表示当前后台显示文字的集合差异。

逐行保留商家 SKU 编码、京东价、详情 `stockNum` 和独立库存服务回执。仓库、门店、当前库存、预留和预定数量在 `sourceServiceRows` / `targetServiceRows` 中逐条列出。0 和负数均是可见数值。两店各自读到单条无分区仓（`warehouseId=0`）且回执完整时，比较对应库存。多仓、门店、仓位缺失、同仓重复/冲突、分页不完整或服务部分失败时查看 `ServiceBasis`，跨店汇总留空。已成功查询的其他 SKU 及商品字段可继续核查。表中附两侧当前 SKU logo 和可确认归属的主图第 1 图位；核对目标图是否换绑，需要同一目标 SKU 的先前图位与当前回读。买家页所见另行实测。

“同配置靠在一起，并把某属性两大组分别集中”需要逐条核对。首次普通核查即可从 `targetSaleValues.axes` 读取目标销售轴、值 ID、显示名、位次和已提供的结构化属性。复用该次回读中的 ID，把商家明确的规则和标签构成 JSON，交给 `--grouping-file`。同一轴可写多条规则，每条完整覆盖该商品该轴的目标值；按回读的相对位次检查每组连续性。未分到组的值保留为待核，不按类目名或关键词猜。下例中的目标身份和分组均为合成示例。

```json
{"targetShopId":"12","targetVenderId":"112","targetProductId":"802","rules":[{"name":"包装","dimension":1,"attrId":"51","groups":[{"label":"单件","valueIds":["v1","v3"]},{"label":"套装","valueIds":["v2","v4"]}]},{"name":"安装方式","dimension":1,"attrId":"51","groups":[{"label":"壁挂","valueIds":["v1","v2"]},{"label":"桌面","valueIds":["v3","v4"]}]}]}
```

核对目标店之前优化过的首图时，传 `--target-image-baseline <同一安装先前生成的 comparison.json>`。用同一目标店、商品及 SKU 的先前回读分别核当前 logo 和主图组第 1 位。回执附基线 SHA256、观察时间和逐 SKU 的两项差异。新 SKU、旧报告未覆盖的目标或缺图位证据会保留待核。记录变化表示这两次后台读数发生变化，是否来自某次优化或发生串配，要结合该次任务绑定回执核实。

商家问原因、要对照表或要求核查整批时，把已确认的每对商品各核一次。原任务的历史写入授权只说明此前做过什么，本轮修改的商品、字段与顺序以当前交办为准。缺件、零库存或分组不符在此次报告里逐条列明。用 `python tests/pop_copy_existing_contract.py` 重跑上述只读入口，支持 `--merchant-root` 和 `--entry-json`。

## 原样复刻

已有商品的销售别名可能在**当时的发布脚本**中改写。给只读命令加 `--history-dir <原搬家根目录>`，读取同一源店、目标店、源/目标 SPU 的原任务、原发布回执、正文 SHA256 和逐 SKU 的已发送属性。查询仍使用原本的两次商品详情读取。发布体中的维度映射编号需要能回溯到原清单及当前源商品的完整规格。原正文缺失、多个候选回执冲突、复杂字段或词块不同、数值和型号的关键运算符改写时，把无法证实的项留作待核。

正式报告的 `rows[].pairAssessment` 区分 `exact`、`evidenced-display-rewrite`、`candidate-only`、`ambiguous`、`unverified` 和 `absent-from-target-readback`。有证据的显示改写保留两端原文、独立依据和买家链接，仍列出字面差异。仅候选和歧义行提供候选 SKU 编号供核查，目标链接留空。跨店货号、价格、库存、图和行序都不能独立证实配对。每个目标 SKU 的属性值 ID、显示名、位次和结构化属性（含尚未配对目标）可在 `targetSkuSpecifications` 查看。只有本次后台读取覆盖的内容计入本次结论。

结构化销售属性的官方发布说明要求将各个 `templateSkuProps[].value` 用空格串接。比较两侧完整分项、单位、选项和维度，只解释与这条规则或原发送证据一致的显示变化。普通标点替换不通用于所有商品。分组回执 `classificationBasis=declared-value-ids` 说明此次只核查声明过的值组能否连续；分类依据来自商品标签、结构字段或得到确认的本次规则。没有某个关键词的值也可能仍缺分类依据。

若一行只有一个完整规格候选，双方同一非空货号又各自唯一，`candidateCorroboration=unique-merchant-code` 会记录这条后续核查线索。该行继续留在候选，其货号字段状态为未配对，目标链接留空。

用 `python tests/pop_copy_rendered_alias_contract.py` 验证 23×13 与 17×17 两种合成规格矩阵，以及证据不足、标签碰撞、结构单位改变时的回执。

### 从上一份报告补查候选

已保存完整的 `comparison.json` 时，用以下命令仅查当时留下的 `candidate-only` 行。原报告文件和原观察时间随 SHA256 记录；移动到其他位置的副本使用原内容的已知 SHA256 核验。增量里的当前规格指原报告记录时的两店详情。

```text
python scripts/jd_product_pipeline.py shop-copy recheck-candidates --report <comparison.json> --report-sha256 <64位摘要> --history-dir <已有原搬家目录>
```

历史目录可省略。原报告已核实的其他销售维度必须能定位同一组值；余下一维的两端原文仅允许在两项明确具名的物理量度之间，将乘号显示成空白。两侧的量度名称、数字、范围、单位、其他描述和结构化选项保持一致，双方值和完整坐标均须唯一。例如声学面板的“面板宽1.4*高1.7m”和“面板宽1.4 高1.7m”可以再核，型号、未具名数字运算、数量或单位改变要保留待核。货号和价格不作这个判定的依据。

回执在 `reportFile` 给出增量 JSON，在 `linksCsvFile` 给出仅新增确认的目标 SKU 链接，均在本机新目录中。附历史原申请读回时，每行可另报稳定目标 SKU ID 或重建后的目标值坐标；与已核实旧 ID 有冲突的继续待核。当前规格结论、旧发布正文的文字以及买家端实际情况分别保留，操作范围始终为只读。

### 创建草稿与提交

已授权的两家店需要整品原样复刻时，从 `shop-copy freeze` 取得原店的 SKU、规格组合及各属性值的 `attrValuesSeqNo`。旧采集文件若只剩规格文字，回原店取这份证据。`prepare` 按源属性位次安排完整 SKU 行，各行保留自己的价格、库存、货号和图组。多个 SKU 可合法共用同一商家编码。

回读按两店的规格组合核对 SKU，再分别比较每个销售属性的完整值序列。编号重新分配、位次起点或间隔变化时，核对相对先后。源位次缺失、同名值不能唯一对应或稀疏组合无法同时保住各维顺序时，发布候选列出具体缺口。后台回读与买家页展示分别验收。用 `python tests/pop_copy_sku_order_contract.py` 在本机跑合成样例。

逐规格关联、素材迁移和短标题比对以本仓 `scripts/pop_copy/` 为源，店铺授权和 CLI 由当前宿主提供。初始实现取自商家版 `1c68ab954dc77fff30054f2c0a32273acdcf02d8`。业务变更先在本仓复现，修逻辑并补 `tests/test_copy_materials.py` 或 `tests/pop_copy_contract.py`。用完整 Git 提交和文件哈希同步到两版候选，分别从常规入口运行再发布。需要平台、宿主或真人的验收单独记录。

```text
python -m unittest discover -s tests -p test_copy_materials.py
python tests/pop_copy_contract.py
python tests/pop_copy_contract.py --merchant-root <商家源码目录>
```

入口回归使用临时安装目录、合成的两个店和两个目标商品。用实际产品参数启动进程，官方接口由本地测试程序返回固定回执。两版都应给出一个“源素材为空”和一个“商品关系未核实”，两份独立明细、零写入、整批未完成。

## 原批次的冻结、停止和恢复

来源和目标均使用本次明确授权的店铺。宿主用 `shop-copy inventory` 对实际状态分页核对，`batch-plan` 冻结店铺和选定商品。日常用 `batch-status` 读原范围和逐商品回执。`batch-run` 可准备草稿或在已有范围授权下执行。原交办批准整批时沿用这次授权；需要样品时才选择 pilot。授权引用记录的是已经发生的经营决定。

`batch-stop` 写入原批次的停止回执。后续写入前检查该回执，在途请求继续按原单品记录核对。`batch-resume` 携原 stopId 和对应继续指令，保留已完成项、原店铺、来源及已冻结版本。遇已提交且未回执的商品只查原申请，候选货号相同无从确认时保持待核。与原请求字节匹配且平台确认没有签发商品/申请编号的明确拒绝单列；如要修正后重试，沿原商品提交关联的修正证据。不同内容、不同店或缺失原件均不能重放原请求。可用 `diagnose-application` 核对已知申请，按原单品 `prepare` / `submit-one` / `compare` 检查证据。

`tests/pop_copy_batch_contract.py` 通过真实两版入口跑同一组合成冻结、暂停、丢回包/不完整错误与确定拒绝。
