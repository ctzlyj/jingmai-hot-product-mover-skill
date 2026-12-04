---
name: jd-jingmai-hot-product-mover
version: 1.3.7
description: 将京东、淘宝或天猫商品链接及拼多多本地导出整理为可审核素材和标准 JSON/Excel，并通过京麦 jdo-cli 幂等发布、回查图片价格库存及自动上传主图视频。适用于 POP 商家跨来源搬运、修图后按原链接或商品表格重发、批量上架、失败恢复、新增来源/类目适配，以及本店在售链接的同款矩阵换主图上架、类目TOP销量SKU聚合草稿；不用于绕过登录、平台权限、版权授权或营销活动报名。
---

# 爆品自动搬运上架京麦

同一店铺从原商品再建同款、除约定图位外全部照原样时，用 `shop-copy same-shop prepare|publish|resume|verify`。默认保留实际源图组，每组逐位回读；系列成员、信息分槽、各 SKU 主图视频审核与目标买家链接分别交付。可沿本店原资料和已核实的京麦会话继续，见[同店原样复刻](references/same-shop-copy.md)。

把“采集、审核、发品、视频绑定、发布后审计”视为一个可恢复事务，而不是一次盲目提交。

两家已授权 POP 店之间整品原样复刻，使用 `shop-copy freeze` 读取源商品和每个销售属性值的位次，再用 `prepare` 准备草稿或单品请求。若旧采集记录只留下 SKU 和规格文字，先从原店回读销售属性顺序。发布后用 `compare` 核对目标后台各维度的完整值序列，买家页展示单独实测。

“帮我看一下这两件商品的 SKU 顺序”“为什么看起来还是不对”“把这批都检查一下”属于只读核查。知道两店及各自 SPU 后，直接用 `shop-copy compare-existing`；有原链接时同时传对应 `--source-sku-id` 或 `--target-sku-id`。多商品按已确认的配对逐件执行，保留对象不明的待核项。每次输出全量源规格 CSV、缺口、价格/货号/库存证据与后台排序。如商家另给了分组偏好，按其明确分类传 `--grouping-file`，各规则与原样顺序分别核对。修改、补 SKU、改库存或进入历史批次下一阶段需要本次另有写入交办。

两家已授权 POP 店搬家后核对内容时，从 `python scripts/jd_product_pipeline.py shop-copy` 选工具。`history-census` 将原发布回执与商品回读分别关联到目标链接。`copy-materials` 默认逐 SKU 和槽位只读盘点，接受多个明确交办的 `--target-product-id`，分别返回原图位、审核状态、缺口和回执。已授权补绑时加 `--confirm FILL_MISSING_COPY_MATERIALS`，请求中断后用相同范围重跑并核对原记录。`copy-short-titles` 逐 SKU 比对，为目标店有明确空值的规格生成官方导入表，携带文件哈希交给信息分模块。用法与回归见 [跨店素材核对](references/pop-copy.md)。

核对目标店已优化的首图时，给 `compare-existing` 加 `--target-image-baseline`，传该目标商品之前的正常只读报告。它按目标 SKU 独立比较两次回读的 logo 和主图第 1 位。库存服务按仓、门店和 SKU 留存回执，多仓、负数和缺证分别列明。

搬家后两边商品数量相同，规格中有括号、斜杠或空格，或旧核对显示匹配为零时，沿本次两店、两件商品使用 `compare-existing --history-dir <原搬家目录>`。它将当前完整规格与可核实的历史发送值、结构化选项逐项核对。回执分别列出原文相同、有依据的显示改写、仅候选、歧义和可确认缺失。按已证明的销售属性值映射核对相对顺序。消费者链接只从唯一配对取；解释和核查沿用只读范围。分组要有实际标签、结构字段、商家规则或已有回执支持，缺少归属证据时留为未分类。

上轮已经给了完整 comparison.json，只要求“补上剩下的候选”时，运行 `shop-copy recheck-candidates --report <原报告> --report-sha256 <已知摘要>`。有原发布目录及官方原申请回读可加 `--history-dir`。入口在本机复用上轮商品观察；仅对候选核对具名量度和原先已证实的其他维度，输出独立增量 JSON 及只含新增确认 SKU 的买家链接 CSV。

每次真实任务同时用于改进本个人版：记录各阶段耗时、重复调用、失败与恢复证据，优先减少重复取数、复用同店铺素材和采用已验证的批量流程。只沉淀已复现、根因确认且修复验证通过的改进；优化不能代替本批业务完成，也不能以省略商家原码、错店保护、精确定价、幂等或独立回查换速度。工具选择和授权内恢复由助手自主完成。

## 上新时查本店类目和品牌

商家给了商品名或图片、还没有类目 ID 时，宿主可用 `python scripts/photo_listing.py eligibility --store-config <本店配置> --profile <本店Profile> --term <商品对应的类目词> --brand <商品实际品牌>`。依据包装、规格或参考商品，可以传多个 `--term`；已有可靠末级 ID 可传 `--category-id`。该入口只读核店，查询本店授权类目树，以及该叶子所属三级类目下的品牌范围。

- 目标叶子和品牌授权都得到验证时，沿用其 ID 准备当前商品的模板。根查询只给出上级节点时，在本次查询预算内继续读取已出现的父节点。只查到多个同名或近似叶子时，带上可核实的路径和商品事实判断，必要时只问影响选择的那一项。店铺主营标签只作背景。超时、读取失败或分页不全时，交付“资格待核”并保留失败阶段。
- 已在可选品牌列表中的品牌仍需取得当前店铺在该类目的授权。本店未返回目标品牌时，另行核对官方品牌库。平台已有品牌可办理该店经营授权；官方品牌库确认缺失时，再按京麦当时的指引准备品牌建档。商品确实无品牌时，以该叶子当前模板对无品牌的允许值为准。
- 确需扩类、申请经营品牌或建立品牌档案时，优先整理真实商品草稿及申请材料清单。具体资质和可申请范围取本店当时的京麦申请页面。商家交办申请并明确授权后，宿主可使用其可用的官方入口。涉及新增费用、签署或本人核验时交给商家决定。已在审的原单用 `--application-id` 随交接保留，先查原单进度；审核通过后回到原店复核对应的类目和品牌，再续原商品。

## 详情模式边界（硬边界）

商品详情默认 SPU 模式。TOP 聚合草稿要求独立详情时，使用 configure-details 设置并逐 SKU 回读。

- 禁止探测 descModel、灰度 key、接口参数或 JS chunk 来寻找“隐藏开关”。
- 普通上新包的 SKU 详情沿用京麦客户端人工步骤。已创建的 TOP 聚合草稿有单独入口，仅操作本店草稿编辑器可见的商品描述控件。
- REST 接口即使返回 `success`，也不能证明 SKU 详情已生效；必须回读 `productInfo.productDetailDesc` 与 `skuList[].productDetailDesc.desc`。
- 交付模板必须记录 `detailMode=SPU`、`skuDetailManualPending=true`、待设置 SKU 列表和客户端人工步骤。

## TOP销量SKU聚合草稿（只保存草稿）

标准触发词：**聚合上新、整合链接、类目TOP SKU聚合、组合链接草稿**。

按类目近 30 天订单销量（`orderQty30d` 汇总）选 TOP N SPU，各取最高销量 SKU，聚合成一条新链接草稿：单一「颜色」维度、每 SKU 多图、价格严格等于源 SKU、每 SKU 独立详情。执行入口 `scripts/top_sku_aggregation.py`，完整规则见 `references/top-sku-aggregation.md`。

- **只保存草稿**：`saveActionType=0`，回读 `productStatus=105`；绝不点「提交并上架」。本模式不提供上架路径。
- **TOP N 口径**：SPU 排名按该 SPU 全部 SKU 的 `orderQty30d` 汇总，不按商品列表 `salesVolume`；`salesVolume` 仅作参考。
- **业务一致性**：聚合前断言所有源 SPU 的 `brandId`、`categoryId`、关键类目属性一致；不一致停止并让用户确认。尺寸/重量/运费模板/承诺取 TOP1，必须在确认清单中明示。
- **提交幂等**：`submit_state.json` 记录 `PREPARED/SUBMITTING/CREATED/UNKNOWN`；已有 `applyId` 停止；`SUBMITTING/UNKNOWN` 先运行 `reconcile` 只读回查，未找到才允许 `--retry`；提交前按 `topSkus` 重读源 SKU 当前价，不一致停止并要求重新 build；禁止换工具/换目录重投。
- **SKU 维度详情**　草稿创建后用同一清单哈希调用 configure-details。按实际 SKU 和规格回读电脑、手机两端，与各自源内容逐一核对；未齐保留 skuDetailManualPending 和具体缺项。
- **Profile 锁**：检测 `SingletonLock`/`SingletonCookie`/`SingletonSocket`/`lockfile` 和占用进程；检测到占用时停止并让用户关闭对应窗口，不按 PID 强杀、不删除别人的锁。
- **确认点**：TOP N、规格命名、标题、库存、是否只保存草稿；确认前不得提交。`build` 输出 `确认清单.md` 与 `checklistHash`，`submit` 必须用该哈希前 8 位确认。

## 实拍图上新（Codex 开发，JoyCode 使用）

标准提示词：**“我拍了几张商品图，帮我上架到xxx店铺”**。

实拍执行入口已实现，尚待真实商品验收；用户资料未齐、图片有已知错误、用户未确认时必须停止在对应环节，不能把预览或本地测试算上架成功。

1. 只问一次是否有参考京东链接；记录有/无。有则用 `scripts/photo_listing.py reference` 只读采集参考主图和详情作风格分析，绝不把参考图作为商品输入或直接上传。无则助手从实拍设计统一风格。
2. 识图后列商品名称、类目候选和有照片依据的卖点。用实时模板生成缺项清单，一次集中问品牌、逐SKU规格/价格/库存、尺寸重量、材质等；不清楚的部件要求补拍，不猜参数。用“京麦 CLI 店铺连接”核实明确店铺 Profile/venderId/店名，禁止 default。
3. 用 `scripts/photo_listing.py` 编排 `scripts/photo_generation.py`：仅公司网关 GPT-Image-2.5-Flare-joybuilder、GPT-Image-2.5-Sunburst-joybuilder、GPT-image-2-joybuilder，三款独立并发并按空闲槽调度。失败只在三款内部切换并通知用户；结果未知先对账，不调用其他模型，不改变旧矩阵模式和定稿爆款提示词。
4. 输出白底主图、场景主图、逐SKU图和**完整详情页**；给用户预览，单张重做不重生成成功图。存在结构、文字或配件归属疑点时不得通过图片确认。图片确认、平台准备与正式发布是分开的确认门槛。
   详情页由 Skill 自动规划，用户不需要提醒、也不需要写详情提示词：`make-plan` 先产出 `detail-plan.json`（默认 6–8 个竖版模块、宽 790px：首屏价值、核心卖点、**覆盖全部 SKU 的款式/组合选择**、真实场景、结构细节、参数与包装、注意事项与售后），再按模块逐张生图。少于 6 张或缺必需模块、未覆盖全部 SKU、重复/不可读/宽度不对、含参考原图，`accept-images`/`prepare`/`publish` 一律拒绝；只有用户明确“只要一张/少量”或平台限制时，才可在 `facts.detailPolicy` 写明原因后放行，确认清单会显示该原因。
5. 实时模板预检/平台校验后给完整清单（店铺/类目/标题/品牌/包装物流/逐SKU价库存/图片/**详情页总图数与模块列表+总览图**）；只有用户明确确认当前摘要后发布。提交前原子记录 SUBMITTING，异常只回查，按商品与库存专用接口核对SKU/价格/库存/图片，并同时回读 **PC 与手机端**详情的图数与 URL 顺序，完成后才标 VERIFIED。回复必须用 `deliveryChecks` 四项（platformValidationPassed / productOnSale / detailQualityPassed / videoBound）分别报告；任一失败不得写“上架完成/全部完成”。
6. 标准交付 `listing-package/`（manifest.json 含 detailPlan/deliveryChecks + 主图/详情图/SKU图）。后续视频/信息分 Skill 只读这个包。已上架但详情不完整时用 `scripts/detail_repair.py`（plan→generate→review→用户确认→apply，只 PATCH WareEditor PC/手机端，不动价格/库存/SKU/主图/视频；结果不明只回查）。绑定主图视频用 `scripts/photo_video.py`：**默认只绑定 manifest.video 指定的视频，绑定前必须先通过 11190 `verify-handoff` 与 SHA/质检/试听检查**（旧版缺 SHA 的视频包不绑定，见 `references/video-binding-handoff.md`）；通过后一次上传、逐SKU绑定、回查审核；已有其他视频即停止，不覆盖。

发品整版 schema 这类大请求受 Windows 命令行长度限制，只有大请求才依赖 Python 3.12，且不再绑定某个京麦 CLI 版本（0.3.4/0.3.7 都可用）；缺少时自检只提示“发品、整版编辑、属性补全、素材绑定暂时不能做，查询、审计、授权、本地生成照常”，见 `references/large-requests-and-cli-versions.md`。

结构化销售属性（如类目 35057 的“尺寸”）必须带 `templateSkuProps`；**平台预校验通过不代表其别名正确，真实提交才会报 1010300506**，所以先 `discover-sale-templates`（官方接口→同店同类目在架商品→核对目标店编辑器中的控件与选项），缺失时发布前即阻止。发布被平台明确拒绝记 `REJECTED`，`REJECTED`/`UNKNOWN` 须 `confirm-not-created` 只读回查无商品后才可再提交，详见 `references/structured-sale-attributes.md`。在架状态值 `103`（和 `1`）才算在架。

完整接口与状态机见 `references/photo-new-listing.md`，详情页方案/门槛/补救见 `references/detail-pages.md`，商品确认规则与数据契约见 `references/listing-package.schema.json`。

## 采销标准提示词（安装后第一步先自检）

> 请根据 https://o2.jd.com/install-skill.md，安装 skillId 11153@最新版本；读实际安装目录的 SKILL.md，先运行首次自检，自动补齐环境并说明可用功能和结果目录。店铺未授权时提示我先用“京麦 CLI 店铺连接”，不要复制授权代码。等我提供商品与店铺后，做到发布前校验，正式上架等我确认。

“最新版本”不作为 version 字符串传给下载接口；不传版本即下载最新已发布版。安装目录可为 .joycode/.codex/.agents/skills 或 skill-<id>，以安装回执及 SKILL.md 的实际位置为准。

## 首次自检

助手先从实际安装目录运行：

```powershell
python -X utf8 scripts/bootstrap.py --json
```

检查 Python/依赖、jdo-cli、浏览器、模型 Key 存在性、目录权限；后台进程隐藏窗口，不碰工作浏览器。只查 Key 是否存在，不读取/打印、不解密 DPAPI。缺项按 nextActions 处理；店铺身份和登录需要本人完成“京麦 CLI 店铺连接”，禁止 default 和复制授权代码。

成功看到 environmentReady=true（安装通过），businessReady 表示本次店铺授权核验结果，二者不是正式上架结果。capabilities 列出无 Key/无浏览器时哪些能用：本地草稿与京麦校验不需要生图 Key；图片重制必须有对应模型 Key；淘宝采集必须有合法来源登录和可用适配器。完整前置条件见 references/installation-and-configuration.md。

结果目录由自检的 resultDirectory 返回；每批草稿、预检和发布体放入本批结果目录。助手成功后给实际绝对路径和校验结果，未经确认不调用正式上架。

## 使用前

1. 仅处理用户明确授权使用的商品、图片、详情和视频。
2. 京东内部业务先读 O2 Skill，京麦发布及库存/视频维护走官方京麦 CLI；外部来源采集不强制经过 O2。涉及网页先读全局 `browser-task-router`，由助手选择现有适配器或工具，不要求用户选择供应商。具体分工见 `references/browser-source-routing.md`。
3. 复用店铺浏览器（京麦店铺浏览器 .lnk）登录态或启动其 CDP 前，必读并遵守 `references/store-browser-profile-pitfalls.md`：中文字面量脚本必须 UTF-8 BOM 或不含中文；启动/关闭前后逐字符回读校验 user-data-dir 与磁盘真实目录一致；未验证「探测的是正确浏览器」前禁止向用户报「登录态失效」或要求扫码；同名相近 profile（如 A店/A旗舰店/小A店）一律从用户给出的 .lnk 精确解析。
4. 阅读 `references/installation-and-configuration.md`，为每个店铺准备独立的非 `default` jdo-cli Profile 和 `config/store.local.json`，再刷新当前店铺、当前类目的实时参考文件。
5. 每次京麦写操作前调用店铺信息接口，命令 `--profile`、配置中的 `profile`、`venderId` 和 `shopName` 必须全部匹配；不匹配立即停止。
6. 新类目不得直接套用现代装饰画 Schema。先按 `references/adapting-new-category.md` 做小规模 MVP。
7. 淘宝来源先按 `references/taobao-source-adapter.md` 做只读采集和单商品 MVP；复用已核实的登录连接，只控制任务专属后台页。新采集优先用白名单字段提取器及 `--capture` 结构化交接，先核对商品ID、真实SKU、价格和详情，再进入草稿流程。禁止导航用户当前活动标签或复制登录资料。
   非装饰画可传入独立店铺、规则和实时参考文件；淘宝草稿必须附逐商品类目审核，不再默认当作装饰画。独立详情页按来源链接和商品ID绑定，整批复用一个已授权采集会话。

## 执行路由

- 用户给本店一条在售链接要求「同款矩阵 / 多链接换主图上架」时，读 `references/matrix-main-image-listing.md`，用 `scripts/matrix_listing.py`：apply 快照→imgzone 原图→Flare/Sunburst 交替重设计（定稿动态提示词+风格 suffix+通用硬性要求）→上传→沿用原链接全部商品数据建新品（新 mappingId、`MX<风格>-<原ID>` 货号、白底图复制）→校验→确认后发布→逐 SKU 回查→复用原视频。生成后必须抽检文字。
- 用户选用公司 Flare/Sunburst 为已有链接换主图，或公司 PNG 响应截断时，先读 `references/company-jpeg-edits.md`；复用公司 JPEG 适配器、定稿动态提示词与按款式去重复用；已授权的拒绝/额度回退按用户选择走外部，未授权时不擅自收费，不把公司-only适配器限制扩大为任务禁令。
- 店铺图片批量优化（主图 / 详情页）优先用独立 Skill jd-jingmai-batch-image-refresh：job.json 驱动的流水线（快照→plan→下载→双模型生成→上传→主图槽位 PATCH / 详情页 HTML 写回→终验→对比图/Excel），多套主图同 URL 只生成一次全组复用、PATCH 重试先对账不重发。本 Skill 内 references/batch-main-image-refresh.md 保留同一改图能力，用于「改完图再上架」「上架后改图」这类必须和搬运流程串起来的场景。
- 用户按「京东爆款复刻模式」提供卖得好的京东链接并要求高级重制上架时，先读 `references/jd-hot-replica-handoff.md`（新对话直接执行的手册）和 `references/jd-hot-replica-mode.md`：采集后主图/详情页一律用 sufy-image2 + 统一动态提示词（按源链接清洗后长标题生成、去掉空格后的 SKU 规格尾段，`scripts/hot_replica_mode.py`）重制并直接替换原图；详情页衔接在生图前用 gemini-3.8-flash-official 源图预检注入（统一风格锚点 + 连续边界契约 + 邻居参考图，不降并发、不额外消耗生图额度）；定价按已确认规则（竞品到手价×97% 反推京东价）执行；图片落位与逐 SKU 规格图见 `references/sku-image-group-binding.md`。主图必须先判 shared/series：shared 用公共池+去标注代表图，series 每款式提交自己的规格图@1+专属场景图@2..N，禁止把入口款式序列套给全部 SKU。表格输入的每个源链接必须单独建稿上架：只做源 SKU/SPU 幂等恢复和目标类目白名单过滤，不得用 AI 同形态、销量代表款或疑似同款结论跳过；品牌必填类目（目标类目授权品牌列表不含 brandId=-1）在生图前跳过并汇总，不消耗生图。
- 全店盘点、查重或发布后审计读取商品列表时，使用 `scripts/jd_product_pipeline.py:list_products` 的稳定排序和分页完整性检查；最终 SKU 必须来自逐商品详情。适用条件、失败回归和非破坏式更新见 `references/product-pagination.md`。
- 用户要求删除线上商品的 3:4 主图（rectangleImages/长图）时，先读 `references/rectangle-image-deletion.md`：走商品编辑页 UI 保存链路清空 rectangleImageMap，不用整版编辑 API；历史属性缺陷商品先补齐商品级和 SKU 级必填属性再保存，保存后用 product-apply 独立回查。
- 用户要求为已有多套主图商品批量换主图时：逐商品分析公共组+颜色组结构，同 URL 公共图去重后只生成一次并全组复用（省额度约 60%）；提示词用用户通用定稿（不自拟卖点），双模型 Flare/Sunburst 各 4 并发；PATCH url_map 全组提交，逐条回查全部组全部位新图、组数不变、价格零变更；有 3:4/ggt/超 9 位等脏数据时先读对应 references 再处理。2026-10-20 某店 23 条全量验证通过。
- 京东公开源视频优先原HTTP接口；确需浏览器补采时调用已安装路由器的 Playwright CLI，无界面独立会话按目标视频ID等待响应，不临时 `npx` 下载、固定休眠或借用工作标签。登录/验证拦截和清理结果不明不换工具盲试；见 `references/browser-source-routing.md`。
- 京东源需要逐SKU到手价（优惠后）时，在已登录任务页上下文内调用 `pc_detailpage_wareBusiness` 接口批量读取 `bestPromotion.purchasePrice`，不逐页切换商品；见 `references/browser-source-routing.md`。
- 京东源商品信息表的SKU行顺序必须按 `wareBusiness` 返回的 `colorSizeVO.colorSizeList`（维度1 `buttons` 的 `no` 字段，即前台展示顺序/主推款顺序）排序，不按采集器返回顺序；见 `references/browser-source-routing.md`。

- 用户明确要求保留原链接、另发换图链接做A/B测试时，不能擅自改成原链接换图或按普通重复商品跳过。使用 `references/ab-image-testing.md` 的独立B事务；先按完整来源规格核对当前商品表的商家编码，再保留一致的A编码、实时京东价和规格。当前表与A冲突时停止该项，不能传播旧自动编码；该例外不能用于普通搬运。
- 用户明确授权纠正已有链接的商家编码时，先读 `references/merchant-code-repair.md`。当前表有值就原样采用；旧归档空码不能证明当前表空码，无法读取当前文件时不得猜码或重生成。保持原商品/SKU ID，缺码和同商品重码留异常。
- 用户要求给已有商品批量设置/修改品牌时，直接使用 `scripts/set_product_brand.py`（先读 `references/brand-full-edit.md`）：原子 PATCH 不支持 WareBrand，必须走已验证的整版编辑 schema；品牌设置后平台会自动给标题加品牌前缀，属预期行为。映射不变量、失败分类和断点续跑见该参考。
- 用户明确改用商品文件夹表格的商家SKU和PDD源价补发时，使用 `references/repaired-workbook-republish.md`；缺少A链接不再排除，仍保留缺码、重码及内容问题的逐项失败清单，不能伪称严格一一配对A/B。
- 用户已要求“失败统一跳过、最后给清单”时，A/B批次启用 `--skip-failures`，商品级失败只留证并继续，不再逐条询问；店铺身份或鉴权异常仍停止全局写入。
- A/B与当前表补发的批量 `publish` 先逐件提交并立即保存回执，再统一独立回查；提交成功不算验收成功。单件结果不明先留为待核实、不重发，整批末按回执、申请和唯一技术货号核对。错店、鉴权失效、本地记录无法可靠保存或连续三次接口故障停止整批。中断后可用同一目录的 `verify` 只回查，不上传、不发品；详见 `references/deferred-batch-verification.md`。普通URL搬运流程不随此变更。

- 用户要评估或准备：只采集并生成本地审核件，不传 `--publish`。
- 用户明确要求正式上架：完成本地预检、京东合规校验后，必须要求显式确认字符串 `PUBLISH_TO_JD`。
- 旧普通 URL 搬运批次且用户未明确“表格逐链接单独上架”时：先做目标类目过滤和 AI 语义判重；非目标类目与 AI 判定的重复商品记录后静默跳过，其他失败才停止后续链接。京东爆款复刻表格输入按上文逐链接规则执行，不适用本条。
- 用户在看到判重对象和理由后明确要求保留相似款全部上架：把对应决策改为 `PROCEED`，记录 `userOverride`、原判定、匹配对象和时间；源 SPU/技术货号精确查重仍不可绕过，已有远端商品只能恢复或核验。
- 多商品批次按用户要求“全部提交后再检查”时，采用 `references/deferred-batch-verification.md` 的两阶段流程：第一阶段逐件保存 `SUBMITTING` 和创建回执但不等待传播，第二阶段统一回读；中断项先按唯一技术货号/申请单 reconcile，禁止重放。
- 用户已明确锁定本批目标类目时，不自动查询、推荐或适配其他京东类目。商品被京麦以“类目错挂”驳回后，保留 `productId`、申请状态和驳回原文，记录为本批非目标类目跳过项并继续后续商品；批次结束统一汇报。只有用户主动要求改换类目时，才进入新类目实时 Schema 和单商品 MVP 流程。
- 源商品存在视频：视频只上传一次，但同一个视频必须逐 SKU 建立关系；详见 `references/media-and-video.md`。
- 已有状态文件：从已完成阶段恢复；详情暂不可查时先查申请单状态，禁止把合规驳回误判为传播延迟，也禁止因详情传播或视频审核等待而重复创建商品。
- 淘宝来源：先生成 `taobao-mover/v1` manifest，复用现有图片、定价、发品、视频和审计链路；MVP 默认停在 `LOCAL_DRAFT`。
- 淘宝/天猫草稿的专利图、淘金币、活动价格说明和平台专属页直接删，近重复详情可经审核后删减；除此之外不做保真式排版/双图比对验收。
- 视觉检测仅保留**生图前详情页衔接预检**（`scripts/seam_preflight.py`，gemini-3.8-flash-official 源图预检，gemini 无法识图时改用 agent 自带视觉模型，详见 `references/jd-hot-replica-mode.md`「详情页衔接」节）；生图/修图后不做品牌残留扫描、VLM 审图、质量门禁或逐张视觉验收，生成结果直接替换原图上传。爆款复刻生图统一使用 `scripts/hot_replica_mode.py` 生成的动态提示词 + `scripts/generate_with_continuity.py` 注入衔接计划（gpt-image-2.5 新链路）；提示词原文为用户定稿，禁止擅自改写。返工触发条件：平台驳回上架（按驳回原因重制）、用户明确指出详情页断层（重制异类图单张）。`image_quality_gate.py` 仅保留文件技术校验辅助（编码/尺寸/路径绑定）。
- 淘宝真实 SKU 超过当前类目 `skuBindThresholdNum` 时，按完整款式组自动拆成最少且尽量均衡的多个商品；一次发布授权覆盖该次拆分，不逐件打断确认，全部结束后统一汇报各商品 ID、款式和 SKU 数。

- 用户说「聚合上新 / 整合链接 / 类目TOP SKU聚合 / 组合链接草稿」时，读 `references/top-sku-aggregation.md`，用 `scripts/top_sku_aggregation.py`：按近30天订单销量（`orderQty30d` 汇总）选 TOP N SPU，各取最高销量 SKU，聚合成单一「颜色」维度草稿；价格严格等于源 SKU；只保存草稿（`saveActionType=0`，回读 `productStatus=105`），绝不点「提交并上架」；生成逐规格详情后，用 configure-details 设置，在原草稿上回读。

## 旧普通搬运前判重门槛（不适用京东爆款复刻表格逐链接模式）

旧普通搬运批次在下载完整素材、生成发品申请或创建商品前，必须完成 `references/ai-duplicate-review.md`：

1. 先按用户指定的目标类目范围过滤；非目标类目写入 `SKIPPED_OUT_OF_SCOPE_CATEGORY`，继续处理下一条。
2. 完整读取店铺已有商品及同批更早候选，由 AI 结合标题、类目、核心含义、图案/款式、形态、材质、用途及必要的主图证据判断是否重复。
3. 禁止把标题标准化、关键词重合、哈希、编辑距离或字符串精确匹配直接当作重复结论；这些方法最多用于召回待 AI 审阅的候选。
4. AI 判定重复时写入 `SKIPPED_AI_DUPLICATE` 并继续，不要求用户逐条确认；整批结束后统一报告被跳过的源商品、匹配对象和判定理由。
5. 源 SPU/货号精确查重继续负责技术幂等；AI 语义判重是额外业务门槛，二者不能互相替代。

## 标准命令

```powershell
python scripts/jdo_listing_mvp.py refresh-reference `
  --profile your-store-profile `
  --category-id 35381 `
  --category-name "现代装饰画" `
  --output config/modern-decorative-painting.reference.json

python scripts/jd_product_pipeline.py run `
  --profile your-store-profile `
  --url "https://item.jd.com/源SKU.html"

python scripts/jd_product_pipeline.py run `
  --profile your-store-profile `
  --url "https://item.jd.com/源SKU.html" `
  --publish --confirm PUBLISH_TO_JD

python scripts/jd_product_pipeline.py batch `
  --profile your-store-profile `
  --input links.txt `
  --preflight-decisions preflight-decisions.json `
  --publish --confirm PUBLISH_TO_JD

python scripts/merchant_template_import.py `
  --input "装饰画搬运上品标准模板.xlsx" `
  --output-root "outputs/template-import"
```

`batch` 强制要求预检决策文件覆盖输入中的每个源 SKU；允许值只有 `PROCEED`、`SKIPPED_OUT_OF_SCOPE_CATEGORY`、`SKIPPED_AI_DUPLICATE`。缺一条即在采集和发布前整体停止，两个跳过状态写入 `state.json` 后继续下一条。

三表商家模板导入默认只生成 `LOCAL_DRAFT`，不登录、上传或发布；字段、推断和停止条件见 `references/merchant-template-import.md`。

## 不可变规则

- 图片上传会将超过64字符单位的远端素材名称改为稳定短名，不改本地文件、图片字节或SKU归属；见 `references/image-upload-names.md`。

- 源价逐 SKU 读取，任一缺价即停止；默认公式和校验见 `references/modern-decorative-painting.md`。来源适配器显式设置 `targetArrivalMultiplier` 时，目标到手价按 `源价 × 倍率 - 差额` 计算，未设置时倍率为 `1`。
- 用户明确要求直降金额、国补金额分别四舍五入到分时，必须切换到 `references/component-rounded-pricing.md` 的逐项取整口径；不能用默认连续乘折扣的结果证明严格到手价达标，也不能覆盖已精确达标的价格。
- 普通来源按倍率采用逐项取整时，在本批规则显式设置 `pricing.roundingMode="component"`；生成、预检和远端逐SKU回读贯通复算，倍率目标不再隐含减0.10元。未设置模式的旧流程保持原口径。
- 用户提供的详情图默认按顺序选入、疑点仅告警；整商品去重与详情删减按品牌信息口径经审核后执行。
- 淘宝标题、销售属性文案、主图、SKU 图、详情图和视频必须在发布前检查品牌信息、第三方平台标识、外部联系方式/二维码及其他店铺水印；宣称词与主观促销文案不做额外审计。修图只能处理违规素材，须保留原件与保留图顺序/SKU 归属；专利、价格说明、平台专属和无价值页以及近重复详情可经审核后删减，不用重复页补数；线上无法真正删图时停该商品。
- 主图校验必须读取图片实际编码，不能只信文件扩展名；扩展名为 `.jpg` 但内容为 WebP 时先转为 JPEG/PNG 合规副本再上传。包装长宽高、重量须同时校验实时 Schema 的最小值、最大值和精度约束。
- 自动拆分不得截断 SKU 或拆散同一款式的尺寸组；各子商品使用唯一技术货号和连续商家编码区间。首件上传成功后，后续子商品按文件哈希复用相同公共主图与详情图的已上传素材，禁止无意义重复上传。
- 现代装饰画固定使用多套主图；每款式首图不同，后续公共图相同。
- 保持源商品销售属性维度数量，不能从规格文字擅自新增“尺寸”维度。
- 单维度源商品的每个真实选项必须完整保留为唯一销售属性值；即使选项文字可拆出共同款式和尺寸，也只能将拆分结果用于内部商家编码。发布前按实际提交的维度投影检查组合唯一性，避免不同 SKU 在京东端折叠为同一销售属性组合。
- 商家模板已提供商家 SKU 时，必须逐字写入 `vendorSku` 并检查全工作簿唯一，不能再套用 GZH/ZTH 格式校验或被自动编码覆盖；仅在其他输入链路未提供商家 SKU 时自动生成。
- 视频上传地址首次请求不得发送 `breakPointFlag=false`；绑定体根节点必须是对象，每次只提交一个 SKU。
- 已有 SKU 绑定其他视频时停止，绝不自动覆盖。
- 已有商品整版编辑不得携带库存；库存修改只能走库存专用接口。
- 禁止使用 `default` Profile；所有 jdo-cli 调用必须绑定店铺专属 Profile，写操作前重新回查店铺身份。
- 批量脚本调用京麦 CLI 必须抑制子进程控制台窗口（`import win_no_window`，见 `scripts/win_no_window.py`）：不加 `CREATE_NO_WINDOW` 会逐商品弹黑窗，干扰用户工作。
- 线上商品图片补丁先 dry-run 再 apply；PATCH 提交后必须独立回读确认 `ALREADY_CURRENT`，写结果不明只 reconcile 不重放。主图 `WareSkuImg` PATCH 按槽位覆盖合并：提交比线上更少的 value 不会删除尾部图；删除主图的可靠做法是用同组干净图顶替该槽位并保持数量，真实删除能力未验证前不得假设生效。
- `publish_local_draft.py` 必须先校验 `PUBLISH_TO_JD`，再创建锁、上传素材或写状态；缺少确认时不得产生任何发布副作用。
- 商品详情返回“未查询到商品信息”时必须查询申请单详情；`draftComputeStatus=3` 立即写入 `PRODUCT_APPLY_REJECTED` 并停止，不能继续轮询或重新创建。
- 使用旧 `batch` 管线时，未完成目标类目过滤、店铺全量候选读取或 AI 语义判重时，不得创建商品；京东爆款复刻表格输入不适用 `SKIPPED_AI_DUPLICATE`，每个链接必须单独建稿上架（仅同源 SKU/SPU 幂等恢复除外）。
- 淘宝 SKU 只采用页面真实 `skuBase.skus`；逐项关联 `skuCore.sku2info` 当前有效价，禁止按属性笛卡尔积推测。单值 SKU 属性保留为固定属性，不额外扩成销售维度。

## 完成判据

只有以下证据全部满足才报告成功：商品详情可查、SKU 数量和组合一致、价格公式一致、商家编码唯一、库存专用接口一致、多套主图逐款式完整、详情图与保留页的数量/顺序一致；若有视频，还必须全部 SKU 的视频关系均为审核通过状态。

状态机、幂等恢复与停止条件见 `references/state-machine.md` 和 `references/troubleshooting-and-stop-conditions.md`。完整业务交接见 `references/handoff-manual.md`。

实拍上新先看一张时，宿主可给 photo_listing.py 的 make-sample 传原商品包、图位编号和逐图设计文件，仅生成该样张。验收走 accept-sample，后续 sample-context 按原包、图位、规格及文件哈希找回。make-plan 与 generate 可复用已接受的像素，模型和费用仍由当前宿主处理。
