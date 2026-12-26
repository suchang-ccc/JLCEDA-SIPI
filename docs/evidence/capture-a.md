# D02 · 公开 A 板只读实采与离线核对

**状态：两份独立副本上的同机实采已完成；另一环境复建、人工量测与实铺比例标定待复核。** 不关闭 #7，不据此判断参考面连续，不是 G01/G06 验收。

2026-12-19，Windows，嘉立创 EDA 专业版 4.1.128。采集器基线 `be3e383`（D01 #41 已合入），公开工程固定为 B01 #34 的 `571cc3f2c61559a70a8125651961ddcf625d3c10`，未将 B01 合入本分支。[原始投影](../../examples/captures/A/raw.json)和[采集摘要](../../examples/captures/A/capture.json)源自同一份实际副本。依据 #3 的公开板例范围，仅含项目自建线、焊盘、叠层与父覆铜关系，不包含原生保存目录、会话、账户或路径。材料数值是 A 板等效模型的设置，不是厂商数据。

## 复跑

从本分支仓库根执行，使用 Python 3.13。默认离线，不启动编辑器，也不要求本地有 B01 的 Git 对象：

```powershell
uv sync --locked --offline --python 3.13 --extra geometry
uv run --locked --offline --no-sync python -I -B examples/captures/A/capture_a.py
uv run --locked --offline --no-sync python -I -B -m pytest -q tests/integration/test_capture_a.py
```

只有在本机已授权只读打开公开 A、具有上述 B01 提交及 `lceda-pro` 时，才在全新的本地目录复跑现场步骤：

```powershell
uv run --locked --offline --no-sync python -I -B examples/captures/A/capture_a.py --live --out out/d02-new
uv run --locked --offline --no-sync python -I -B examples/captures/A/capture_a.py --run out/d02-new
```

`--live` 仅从固定提交读取索引、PCB 和四端点选择，逐个检查字节摘要。仅接受刚创建、路径相符、CLI 所有的无界面会话。明确打开 `pcb/SIPI_A_Uniform.epcb2` 中的 PCB `8549831a35e597f3`；D01 核对编辑器选板、活动源、落盘记录和 API 结果。连续读取两次，拒绝不一致或来源变化的记录。只关闭再次确认归属的会话，不保存、不重铺、不切换现有用户工程。目标目录存在时停止。`out/` 中的副本可能含编辑器元数据，**不要上传**。

离线回放先核对仓库内两份发布证据的固定字节摘要，并复算 A/4.1.128 的 D01 投影摘要。对 `--run` 的外部副本，还会对照图元 ID、端点焊盘、绝对坐标、层及其余投影字段，只允许副本身份 `board_id` 及其对应 `input_sha256` 不同。保存源的板框、父覆铜和缓存外缘等证据须与固定公开 PCB 的发布采集摘要一致。稳定、两次读取后和关闭阶段的索引摘要须相同，各含 64 个小写十六进制字符；PCB 摘要须一直匹配固定文件。新副本稳定后的索引摘要可以与发布样本不同。离线只验证这些记录的一致性，不能证明另一环境确实打开了工程或进行了双读。

### 已授权复建副本的单独采集入口

维护者先独立核验交回记录与指定的两份源文件，分别确认索引和 PCB 字节摘要。只允许对这份已授权的公开 A 复建副本执行；摘要不能从正在验证的附证读取，也不要以刚计算的未知源摘要自行授信。需要在含已合入 B01 验证器、严格 D01 附证 API 及固定 B01 Git 对象的本地仓库执行，Git 只读取固定公开对象，不联网。以下变量必须由维护者提供：

```powershell
uv run --locked --offline --no-sync python -I -B examples/captures/A/capture_a.py `
  --live-rebuilt --rebuild-project $explicitRebuiltAIndex `
  --rebuilt-index-sha256 $verifiedRebuiltIndexSha256 `
  --rebuilt-pcb-sha256 $verifiedRebuiltPcbSha256 --out out/d02-rebuilt-new
```

仅接收 `SIPI_A_Uniform/SIPI_A_Uniform.eprj3` 和同级 `pcb/SIPI_A_Uniform.epcb2` 两份普通本地文件（上限分别为 64 KiB 和 1 MiB）；不接受链接、多索引或多 PCB，不加载同目录的回执、其他文件或手工表。复建 PCB 的字节不得是发布件或起始件；索引本身不必改写，但仍须匹配独立摘要并对应指定 PCB。以 B01 固定公开原件重算布局与缓存形状，核对 D01 看到的 PCB 逻辑记录，允许合法复建产生新的缓存区域 ID。

对于指定 PCB UUID，索引中的 `profile.pcbs[UUID].version` 和 PCB `DOCHEAD.version` 必须是同一个字符串：固定发布样本的 `"1"`，或编辑器保存时写入的无前导零 13 位 ASCII 十进制标记。复制前及编辑器激活后均核对这两处；不一致即停止，不主动保存。FOOTPRINT、DEVICE 的版本仍须为 `"1"`。保存标记仅用于核对文件关联，不表示编辑器序列化器版本、独立操作或缓存新鲜度；D01 实采仍限定 4.1.128。

仅复制两份核过的输入，再打开此前不存在、路径相符、CLI 所有的无界面会话，不保存、不重铺、不碰原会话。记录原件的前后摘要，另记工作副本未打开、稳定、两次读取后、关闭各阶段摘要。打开或激活时索引可刷新；稳定至关闭不许再变，PCB 在每个阶段均与外部输入摘要一致。通过 D01 按固定选择独立读取两次；两次 `RawBoard` 与附证分别按规范字节比较，并对同一份固定 PCB 字节复核附证、父覆铜、层/网络、逻辑修订及原生路径数字（不接受不可往返的十进制值）。完整投影与旧捕获对照，只有副本身份、派生摘要、重建逻辑修订及已证实绑定的缓存区域诊断 ID 可变；P/N、端口方向和图元不变。

本地目录保留工作副本、`raw.json`、`copper-witness.json`，并在所有检查完成后最后写 `capture-rebuilt.json`（`d02-a-rebuilt-capture/1`）。没有这个完成清单就没有可用结果；失败残留只放本地，不会自动清除或改动源文件。标准输出仅含固定的成功状态、格式、人工待核和铜未知状态，不回显会话、绝对路径、摘要或原始记录。工作副本和其他本机材料**不得上传**。旧 `--run` 不接收新清单，旧 `--live`、人工表与冻结归档保持原行为。

`CAPTURE_RECORDED` 仅表示指定副本采集、双读和保存证据校验完成，既不能证明实际重铺操作或环境的独立性，也不接受缓存、边框或哈希为实铜证据；仍是 `manual_status=PENDING`、`plane_coverage=UNKNOWN`。不生成求解快照、不取消 `UNKNOWN_PLANE`、不签 G01/G06。自动测试只使用公开固定源和明确命名的传输替身，联合测试需包含已合入 B01 和严格 D01；替身结果不是现场验收。

### 封存复建双采目录的离线复核

将原样保存的双采目录带到有已合入 B01 验证器、严格 D01 附证 API 和固定 B01 Git 对象的本地仓库。`--verify-rebuilt` 接收目录，不解包 ZIP、不找原工程、不调用编辑器或联网、不写数据。三个摘要都必须由维护者从被验证目录以外已独立保管的记录取得：完成时另行封存的 `capture-rebuilt.json` 字节摘要，以及采集前核验的原件索引和 PCB 摘要。不能从待核目录自取摘要或让重算的摘要替换此前的记录。该入口与 `--live`、`--live-rebuilt`、`--run`、`--rebuild-project`、`--out`、`--manual` 和旧 `--editor-observation` 互斥。

```powershell
uv run --locked --offline --no-sync python -I -B examples/captures/A/capture_a.py `
  --verify-rebuilt $sealedCaptureDirectory --capture-sha256 $independentCaptureManifestSha256 `
  --rebuilt-index-sha256 $verifiedRebuiltIndexSha256 --rebuilt-pcb-sha256 $verifiedRebuiltPcbSha256
```

只读五个固定角色：根目录 `capture-rebuilt.json`（≤64 KiB）、`raw.json` 及 `copper-witness.json`（各 ≤256 KiB），以及 `SIPI_A_Uniform/` 内的同名 `.eprj3`（≤64 KiB）和 `pcb/` 内的同名 `.epcb2`（≤1 MiB）。要求角色名称逐字匹配、唯一索引及唯一 PCB、无链接的本地普通文件（拒绝硬链接；Windows 也拒绝网络驱动器、UNC、设备路径和重解析点）；含临时清单 `.capture-rebuilt.tmp` 或旧模式清单 `capture.json` 的目录拒绝。每个检查目录最多枚举 256 个条目，不读取其他文件内容。

先匹配独立清单摘要，再解析 `d02-a-rebuilt-capture/1` 的字段、类型与阶段顺序。核对记载的原件前后及副本未打开摘要与外部原件摘要一致、稳定至两读后与关闭的摘要完全相同、PCB 全程与原件相同、索引刷新标志与记录相符。用归档内实际工作副本字节重算关闭时摘要；若索引刷新过，实际只有关闭时的索引字节可重算，先前索引只检查其记载摘要是否与外部摘要一致。用 B01 固定公开对象核对复建布局和原生缓存形状指纹，再从 PCB 重算 D01 逻辑修订。

原始采集和附证先核文件字节摘要，按契约解码，再要求它们逐字节等于 `--live-rebuilt` 的规范写法（UTF-8、两空格缩进、最后一个 LF）。仅凭解码值相等会漏过小数尾数在转为浮点时的舍入；此入口也拒绝数值等价但拼法不同的文件，属于封存格式要求，不代表数值不同。另核 `RawBoard` 规范摘要、两边的 `input_sha256`、固定选择与完整投影（两线、四焊盘、P/N、TX→RX、层和身份）；在完整投影匹配后，仅针对已知的 A/4.1.128 序列化与重新核验的 PCB 逻辑修订复算 `input_sha256`，不将此配方用于其他归档或版本。以独立固定的 PCB 字节摘要和封存清单绑定的派生 `RawBoard` 摘要，强制使用 D01 的 `require_exact_numbers=True` 对照 `copper-witness/1` 的原生记录、父覆铜、层、网络和诊断；不更改任何铜投影。

`ARCHIVE_VERIFIED` 仅表示绑定检查完成；只输出固定、脱敏 JSON，比例 `scale`、轴向 `axes`、极性 `polarity`、新鲜度 `freshness` 都仍为 `UNVERIFIED`，人工 `PENDING`、铜覆盖 `UNKNOWN`。失败只输出固定诊断至 stderr，无成功状态或 stdout。封存哈希不证明生产者动作、两次独立读取实际发生或其环境独立，也不把 B01 的人工声明、截图、边框、缓存或哈希当作实铜。D04 仍不能消除 `UNKNOWN_PLANE`；G01/G06 仍待独立验收。本入口的自动验证用的是基于固定公开 A 的具名合成传输和归档，不是另一环境实测。

### 同一保存件的封存编辑器观察对照

若还持有 4.1.128 的复建观察目录，可以在上述**三个采集摘要**之外，显式传入目录和另行保管的 `review-evidence/observation-seal.txt` **字节**摘要：

```powershell
uv run --locked --offline --no-sync python -I -B examples/captures/A/capture_a.py `
  --verify-rebuilt $sealedCaptureDirectory --capture-sha256 $independentCaptureManifestSha256 `
  --rebuilt-index-sha256 $verifiedRebuiltIndexSha256 --rebuilt-pcb-sha256 $verifiedRebuiltPcbSha256 `
  --rebuilt-observation-dir $sealedObservationDirectory --observation-seal-sha256 $independentObservationSealSha256
```

两项观察选项必须成对给出。原采集先按三锁验真；观察清单只接 `B01 OBSERVATION SEAL` 文本的 `[SEALED FILES]` 和关联原件段，原件两摘要必须与三锁中的原索引及 PCB 相同，布局／形状相同并不能跨版本使用。工具只核对所用角色，不验整个回件包、不读取或执行附带脚本和图片：同目录的 `manual-observation-v1.csv`，以及 `review-evidence/readings/` 下的 `08-after-save-verification.json`、`09-poured-after-save.json`、`06-selection-board-outline.json`、两线 `06-selection-{P,N}-line.json`、四个端点的 `06-selection-J{1,2}-{1,2}.json`。各角色都从观察封存清单锁字节，必须是普通本地无链接文件，封存清单不超过 32 KiB，其余每项不超过 64 KiB。封存锁不证明作者、观察时间或现场动作。

原表不改写，`design_nominal` 须留空。焊盘栏以 `editor_observed` 的端点和 `raw_value` 的完整 `primitive_id` 分别校验，并核对同一观察会话的选中记录、父组件、P/N、层和 TX→RX；不接受面板短 ID，走线若同时记录成对坐标和分量，两者必须一致，板框坐标不得用布尔值。核对同版 PCB UUID、L2/GND 父覆铜及所有有序原生区域的 ID、类型、描边和完整路径（含 ARC、数值类型与小数精度）。该原表的覆铜范围只接受 `editor_internal_px_10mil`：固定 A 比较假设为右正 X、上正 Y、`0.254 mm/原生单位`，与旧 `px(10mil)` SVG 的向下 Y 分开，不作轴向或极性标定。焊盘读取只在该版已知的 0.1 mil 显示网格上比较；外缘显示舍入与 G01 长度、线宽、边距门槛分开，后者不把十进制超限尾数舍入为相符。回流矩形是指定范围，连续性是观察者填写项，不由本程序证实。

不传新选项时，`--verify-rebuilt` 原输出不变。传入后，完整且无程序可见冲突也仅为 `REVIEW_REQUIRED`（退出 0）；读数缺项 `INCOMPLETE` 或读数冲突 `MISMATCH` 时退出 2。逐项校验已填值，不因同一行缺原读数、单位或来源而忽略已知冲突，也不补值或猜单位。若同时有冲突和缺项（包括同一字段），返回 `MISMATCH` 并保留两份列表。已填写的非法数字、错误焊盘身份或其他坏结构，以及摘要错误，仍退出 1，无 stdout、无回退。只输出固定状态、字段标识和确有显示读数的差值，不回显原始表、绝对路径或会话。`manual_comparison=NOT_PROVIDED`、`manual_status=PENDING`、`plane_coverage=UNKNOWN`，比例／轴向／极性／新鲜度仍为 `UNVERIFIED`。这是同版编辑器辅助观察，不是独立人工读数、有效实铜证据或签核；不生成快照，不改变 D04/K04/K05 或 K02 v1 契约。项目测试只使用具名合成观察替身，实际回件保留在本机。

#### 显式预检观察记录的覆铜顺序

只在上述四锁命令末尾追加 `--check-pour-sequence`。不追加时不核下面三项、不依赖时间戳，原有两种离线模式行为不变。追加后还要按同一封存清单逐份核 `review-evidence/readings/` 中的 `01-state.json`（≤256 KiB）、`06-selection-pour-before.json`、`07-poured-after-rebuild-unsaved.json`（各 ≤64 KiB），并复用已经锁定的 `08-after-save-verification.json` 和 `09-poured-after-save.json`。只读，不取得源工程或运行记录描述中的路径、脚本或图片。

只支持已知 A 封存模板。五份记录的外层和各角色 `value`（以及 08 的 `current`）只接收该模板认可的字段，未识别字段不得作为另一套身份或阶段声明混入；07/08/09 的 `state` 必须与该角色的固定标签一致。07/09 的 `poured` 必须是数组；08 要有非空的运行时标签和空选择，但不跨会话比较运行时标签。阶段标签只用于识别自洽的记录角色，不证明发生了相应动作；可选 `method` 是描述文字，不授信。

这五份记录必须声称同一会话。`observed_at_local` / `recorded_at_local` 与封存清单唯一的 `sealed_at_local` 均需显式时区，小数秒至多六位（超过六位拒绝，不截断）。按实际时间值比较：每段记录时间不得早于其观察时间，下一段观察须晚于上一段记录，且均不得晚于封存时间。缺时区、混档、顺序倒置或重叠都阻断。

内容核对冷态没有实铺记录或普通填充图元（`fills=0` 不是内电层证据），图元清单、唯一的层 ID 与 L1/L2 名称、物理叠层顺序对应指定 A。核对选中的 L2/GND 父边框、保存前后同一父覆铜与同一有序的 `Poured` 记录。父边框按该版显示精度与保存件对照，不是实铜；完整记录中的原生 `strictSource` 按数字类型、十进制值及路径顺序对照 08 的身份/标志与双采附证，展示用 `source` 也不得与原生路径矛盾。展示中心和事件描述不证明物理位置、操作或时间真实性。

顺序相符只额外给出 `rebuilt_pour_sequence.status=RECORDS_CONSISTENT`，仍按原表判断退出 0 或 2；顺序或结构失败退出 1、无 stdout，不降级到旧核对。程序不回显各阶段的时间、会话、路径或原始读数。这个相符状态不验证实际重铺或保存动作、记录新鲜度、观察者独立性、实铜或 G01；`PENDING` / `UNKNOWN` / `UNVERIFIED` 保持。合成用例可用 `python -I -B -m pytest -q tests/integration/test_capture_a.py -k pour_sequence` 离线复跑，不是现场验收。

## 实采结果

| 检查项 | 本机观测 / 计算 | 证据与限制 |
|---|---|---|
| P 腿 | `TX_P`，`J1.1 → J2.1`，L1 单直线 `aaddcabf4ddb2e20` | `raw.json` 的 `selection.pair.p`、`pads[].endpoint` 与 `lines[].net`，不按数组位置配对 |
| N 腿 | `TX_N`，`J1.2 → J2.2`，L1 单直线 `b47df379c1f5d6b7` | D03 按焊盘实接触重建，测试逐一断言四个实例焊盘 ID 与两条线 ID |
| 轴向和长度 | 两腿从左到右，P 在 N 上方；每腿 59.99999999976 mm，无弧、无孔 | 从线图元端点差换算；焊盘 API 中心量化至 0.1 mil，不能替代线端点 |
| 横截面 | 每腿宽 0.127 mm，中心距 0.254 mm，边距 0.127 mm，外宽 0.381 mm | 边距等于中心距减两线半宽之和；D03 只确认几何候选段 |
| 叠层 | 涂层 0.02032 mm、L1 铜 0.03556 mm、基材 0.10160 mm、L2 铜 0.03556 mm，介质 Dk 3.4 | 分别读取 `coordinates_unit` 和 `stack_unit`，此次均为 mil。铜层 Dk=0 是原始占位 |
| L2 GND | 父图元 `8ae04fdd0c579834`，1 个开口、4 个描边未作覆盖依据 | `saved_source` 是固定文件的附加证据；D01 保留 `fill_status=unknown`、空 `fills` 和原始诊断 |

固定版本落盘 `POURED` 外缘按 B01 的**候选换算** 0.254 mm/原生单位，得到 X 约 0.5635–69.4365 mm、Y 约 0.5635–9.4365 mm。不是线坐标的 0.0254 mm/mil，也不是 `POUR` 声明边框。未证明缓存新鲜度、开口极性或整条回流检查带的实铜连续性。D04 不得把外接矩形或空数组当成实际填充；跨版本使用须先标定并确认上游如何传递证据。

### 固定版实铺候选附证

[原生附证](../../examples/captures/A/poured-source.json)只摘录上述已脱敏的公开 PCB，不是一次新的实采。保存 PCB 的 `META`、L2、板框、GND 焊盘、`POUR`、`POURED` 六个原生记录载荷，及同一 PCB 其余三十个逻辑记录的摘要。保留 `POURED` 五个区域的顺序、ID、`fill`、`strokeWidth` 与完整嵌套 `path`：`9afffe357a1bea4b` 的实填标志、外环及带四个原生 `ARC` 的热焊开口，以及四条原生宽 `1` 的描边。描边不是面，开口与原生填充标志也不等于已独立确认极性。该附证的分发边界与 B01 授权的源码相同；未引入编辑器保存目录、实采临时文件或其他板。

在无 Git、无项目依赖的干净归档中，只需 Python 3.13 和同目录下的脚本、`raw.json`、`capture.json`、`poured-source.json`：

```powershell
python -I -S -B examples/captures/A/check_poured.py
```

默认命令只读三份固定证据：校验字节摘要、重算 D01 投影 `input_sha256`，并用公开载荷和其余原子摘要重算完整的 D01 PCB 逻辑 `revision`。核对 PCB UUID、索引关联的设计板 UUID（不同于 D01 的副本 `board_id`）、版本、L2 `GND` 父关系、原实采诊断中的五个区域 ID 和父 ID。原生路径中任何坐标、角度、区域 ID、标志或宽度的实质修改都会改变逻辑修订，不会因外框和数量未变或附带重算哈希而被接收。默认只将**记载的**源 PCB SHA-256 与原始 `capture.json` 各阶段绑定，显示 `source_pcb_bytes_verified: false`，不声称重读了源文件。

若本地已有固定 B01 对象，可在 PowerShell 7.5+ 用二进制管道显式校验完整公开源 PCB：

```powershell
git show '571cc3f2c61559a70a8125651961ddcf625d3c10:examples/boards/A/SIPI_A_Uniform/pcb/SIPI_A_Uniform.epcb2' |
  python -I -S -B examples/captures/A/check_poured.py --source-pcb-stdin
```

只传输这份公开 blob；命令不接收或查找工程路径。该模式先匹配固定文件字节 SHA-256，再检查所选 PCB 下的每个逻辑记录与附证一致；不会检查其他文件或另一环境的重铺结果。两种模式的 `WITNESS_MATCH` 仅表示证据一致，仍返回 `plane_coverage: UNKNOWN`、`polarity: UNVERIFIED`、`freshness: UNVERIFIED`。不写文件、不改动 `capture_a.py --live`、不生成快照。

比例交叉核对用同一保存 PCB 的两组对应点。第一组是 L2 GND 焊盘 `3e1cedc7569546e9` 中心 `(78.7401575, 78.7401575) mil` 与四描边的共同起点 `(7.87401575, 7.87401575)`（`POURED` 原生坐标）；第二组是 `POUR` 父框和 `POURED` 外环各自四个角点的均值，不计闭合重复点。假定父框与缓存外环同心、两坐标轴已对齐，第二点减第一点的有向位移为 `(32.99999999936, 2.99999999948) mm` 与约 `(129.92125984, 11.81102362)` 原生单位，两轴位移比均约 `0.254 mm/原生坐标单位`，不依赖原点。代入该候选比例，X/Y 的位移差（缓存换算值减父框坐标系值）约为 `+3.18×10⁻¹⁶ / +2.54×10⁻¹⁶ mm`；两组各反算的原点偏移在保存舍入精度下均为零。这是**同源数值自洽性**，不是物理测量精度或独立标定，也不确定描边宽度如何换算。弧角保留原生值；线、焊盘及叠层仍各按本次采集的 `mil` 解释。

### 固定公开原件中的焊盘中心

4.1.128 的固定 A 保存件中，四个差分端点可从原生组件放置与封装焊盘重建出数值更细的中心，**不是独立读数，也不替换 API 投影**。同一 `.epcb2` 的 `PCB`、`DEVICE`、`FOOTPRINT` 是不同 `DOCHEAD`，其文档版本字段均为 `"1"`；D01 的逻辑 `revision` 只覆盖所选 PCB 的 36 个记录，封装坐标或器件文档单独变化时可能不变，不能单凭 `revision` 采用候选值。

从 PCB 中 J1 `adde17e6d6c14e1e`、J2 `67204d8b80ee1e29` 的 `COMPONENT` 出发，核对同一 `parentId` 下的 `ATTR(Device/Footprint/Designator)`、组件的 `attrs.DeviceName.uuid`、器件 `78cfdfe18ee16d0e` 的 `META.attributes.Footprint`，再找封装 `e81d33b0a75ffd05` 内编号为 `1/2` 的原生 `PAD`。PCB 的 `PAD_NET` 同时绑定组件、引脚号、封装焊盘 ID 和网名；在**这个样本**中，投影的实例焊盘 ID 是组件 ID 与封装焊盘 ID 的拼接。将其与 `raw.json` 的端点、网络、层逐一核对，保持 P 后 N、各自 TX → RX。

PCB 与封装的 `LAYER` 记录均将层 `1` 定义为 `L1/TOP`，两组件及封装焊盘均在层 `1`。组件角度为零且无显式组件镜像字段；封装焊盘局部中心为 `(0,+5)/(0,−5) mil`，无孔、无特殊焊盘，`padAngle`、`relativeAngle` 和 `padOffsetX/Y` 均为零。这里只对已知的顶层零旋转放置，将保存的组件坐标加封装局部中心；`ATTR` 的位置、角度和镜像／反向字段描述文字，不参与变换。不从 `CANVAS.unit` 推定几何存储单位，不读取走线端点、设计标称或人工表来生成候选，也不从投影中心反推。按本次采集的 mil、+X 向右、+Y 向上展示，十进制逐轴换算 `候选 − API`；不将差值取绝对值，也不四舍五入到 1 µm。

| 端点 | 保存中心 (X, Y) / mil | API 原值 (X, Y) / mil | 保存 − API (X, Y) / µm |
|---|---|---|---|
| P TX `J1.1` | (196.8503937, 201.8503937) | (196.9, 201.9) | (−1.26000002, −1.26000002) |
| P RX `J2.1` | (2559.0551181, 201.8503937) | (2559.1, 201.9) | (−1.14000026, −1.26000002) |
| N TX `J1.2` | (196.8503937, 191.8503937) | (196.9, 191.9) | (−1.26000002, −1.26000002) |
| N RX `J2.2` | (2559.0551181, 191.8503937) | (2559.1, 191.9) | (−1.14000026, −1.26000002) |

`0.1 mil` 在此例相当于 `2.54 µm`；两种来源不能在 1 µm 的中心核对门槛下当作同值。这说明 A 捕获中存在分辨率差，不确立 API 的通用舍入规则，也不外推到 B/C、其他版本、底层镜像或任意角度。

在有固定 B01 Git 对象的机器上，PowerShell 7.5+ 可直接传送完整字节：

```powershell
git show '571cc3f2c61559a70a8125651961ddcf625d3c10:examples/boards/A/SIPI_A_Uniform/pcb/SIPI_A_Uniform.epcb2' |
  python -I -S -B examples/captures/A/check_pads.py --source-pcb-stdin
```

[检查脚本](../../examples/captures/A/check_pads.py) 与 `check_poured.py` 及三份冻结 JSON 同目录即可独立复跑，无需 Git、包依赖或编辑器；必须由调用者从标准输入传入授权的这一个原件。先核对全文件 SHA-256 `7050016bff60bb08b6f359a6f0662d7b4e560a39bc9e5191611bca82b74d7937`、PCB 逻辑修订及冻结投影，再读器件和封装；缺原件或仅封装改动都拒绝。`SAVED_PAD_EVIDENCE_MATCH` 仅说明绑定和比较完成，不说明两套中心相同。只向标准输出写结果，不更改 `raw.json`、`capture.json`、`poured-source.json` 或 D01/D04 输入，不补参考铜，不消除 `UNKNOWN_PLANE`，也不签 G01/G06。离线负例使用合成记录检查跨文档取错、错绑焊盘或网络、非零变换、反转端口和仅封装修改。

### 实际接线与待补证

- **D01** 在 4.1.128 的既有来源核对中比较 API 的 native paths/flags/width 与当前活动源的 `POURED`；活动源再与固定保存记录核对。`raw.json` 实际仅交接父关联及 `UNVERIFIED_FILL_GEOMETRY`、`UNKNOWN_FRESHNESS` 等诊断；没有在 v1 里交接原生路径。这份附证补的是固定公开 A 的离线见证，不是增加 D01 的实时输出字段。
- **K02** 的 v1 继续使用现有 `RawBoard.coordinates_unit` 和分外环/洞的多边形结构；不能直接表示不同坐标刻度的 `POURED` 命令流、弧和描边角色，也没有独立的已证实缓存极性与新鲜度记录。未来如要通用传递，由 D01/K02 先确定独立来源、原生单位／坐标变换、曲线语义、区域／父身份、极性及新鲜度字段或版本迁移，并保留当前 v1 读者和失败语义。当前两份实采证据字节、投影和 CLI 行为均不变。
- **D04** 现有输入仍为 `fill_status=unknown`、`fills=[]`，沿用 `UNKNOWN_PLANE`。既不能把外环、描边或附证哈希当作可信铜，也不能生成 `Snapshot` 送入求解。独立复建者先盲填下节手工表，对照多个不同轴位置确认原点、轴向和比例，记录新重铺的实际开口、参考网、极性以及新鲜证据；此后 D01/D02 核对新捕获的身份、修订和区域 ID，再由 D04 针对走线投影和指定检查带复核。重铺可能生成新区域 ID，不能拿本附证作新版覆盖凭据。

### 来源及重复性

- 两份全新本机副本各连续读取两次。每份副本内两次 `RawBoard` 完全相等。跨副本逐字段比较，仅 `board_id` 和依赖它的 `input_sha256` 不同；不复写这两个字段。此处不能据此宣称独立环境验收。
- `capture.json` 记录两份源文件在未打开、稳定、两次读取后和关闭后的 SHA-256。加载时索引从 `8ed0ddaf…` 变为 `81f91425…`，PCB 一直是 `7050016b…`。稳定至关闭两者均未变化。`raw_file_sha256` 是投影文件字节摘要，不等于 `input_sha256` 或已保存的 PCB 逻辑修订 `revision`。
- `WRONG_BOARD` 和 `BOARD_CHANGED` 反例通过明确标注的替身替换 CLI 传输，调用实际 D01 校验；没有切换用户工程。离线测试还覆盖错误会话归属、回放中重算摘要但更换图元或平移走线、篡改保存源外缘和索引摘要、合法的新副本身份、错误缓存刻度、缺介质参数及 G01 数值边界。附证测试另外验证无软件依赖的回放，并拒绝错板、父层／参考网错绑、洞或描边改写、标志／比例篡改、重复／畸形原子，以及修改证据后一并重算本地摘要。

## 独立读数回填后的对照

另一环境复核者应在看到这份自动投影前完成 B01 的手工记录；交接使用空白表，不用本文件预填。将获准的脱敏 CSV 放在本地，不上传原始人工表：

```powershell
uv run --locked --offline --no-sync python -I -B examples/captures/A/capture_a.py --manual out/review/manual-observation-v1.csv
```

按 ID 对照 `editor_observed`，不从 `design_nominal` 或 `raw_value` 补缺。长度以 mm 比较，原始坐标的带符号差单独按 `raw_unit` 换算。对各腿 RX−TX 的 X 差、以及各端 P−N 的 Y 差，成对原始坐标若得到零或负差，即使归一化栏方向正确也列为 `raw:` 方向冲突；显示坐标系不同须由人工说明原点、轴向及换算依据，不自动翻转或交换端口。逐腿长度绝对差 ≤0.10 mm，两线宽和边距绝对差分别 ≤0.01 mm；其他物理量列出差值供复核，不自行设置验收容差。检查带四个边界是指定检查区域，连续性必须由复核者另证。缺项 `INCOMPLETE`、冲突 `MISMATCH` 均退出 2；完整且未发现自动冲突也只到 `REVIEW_REQUIRED`。还需核对独立环境、实际图元选择、原点与方向、实铺和材料证据。当前 `manual_status=PENDING`、`plane_coverage=UNKNOWN`。

## 编辑器辅助记录的离线对照（不代替人工）

若留存的是编辑器／自动工具辅助记录，而非独立读数，使用单独入口。仅对照上文固定公开 A、4.1.128 的归档；不启动编辑器，不更改或创建记录，与 `--manual`、`--live` 互斥：

```powershell
uv run --locked --offline --no-sync python -I -B examples/captures/A/capture_a.py --editor-observation out/review/editor-observation-v1.csv
```

- 只读本地未链接的普通文件；Windows 不接受 UNC、网络驱动器、设备路径或重解析点。辅助 CSV 的全文上限为 64 KiB（含 BOM 和空行），先按字节限长，再严格解码 UTF-8（可含 BOM），最后解析 B01 v1 七列与 44 个固定 ID。可缺行、留空或填 `unknown` / `未知`，但不会以原值、标称、API 或线端补缺。四个焊盘的 `editor_observed` 使用 `位号.引脚 | 图元ID <完整小写十六进制实例ID>`，可附 `| 属性面板ID栏 <四位十六进制短码>`。按固定采集的 P/N、TX/RX 逐项核对端点和完整实例 ID；短码只作注释，不用作匹配或补证。错绑拒绝整表。
- 只有四个 `FILL_*` 边界行可使用 `px(10mil)`。这些行的 ID 表示**板坐标**的极值：`FILL_Y_MIN` 行的原值是 SVG 最大 Y，`FILL_Y_MAX` 行是 SVG 最小 Y。对这个版本和固定板例，候选换算为 `X_mm = X_svg × 0.254`、`Y_mm = 固定板高_mm − Y_svg × 0.254`，不从 CSV 的 `BOARD_Y` 推算，也不对其他坐标或叠层应用。同一行的显示值分别对照换算原值及保存缓存候选边界，绝对差超过 `0.00005 mm` 才列为对应冲突；这是四位小数显示的半步，不是比例标定或验收容差。检查带边界与实铺外缘仍分开。
- 结果只在显式请求时另列 `editor_observation_comparison`，不回显输入路径、原始单元格或备注。缺项或冲突退出 2，坏格式、错绑或读取失败拒绝。即使 `REVIEW_REQUIRED`（退出 0），也只表示没有发现自动对照冲突；`manual_comparison` 始终为 `NOT_PROVIDED`，`plane_coverage` 仍为 `UNKNOWN`。不改变逐腿长度和逐段线宽／边距的 G01 阈值，不确认图元实际被选中，不确认编辑器观察记录的来源、实铺新鲜度、极性或连续性。D01/D04 输出、冻结证据、v1 契约及原 `--manual` 的裸端点、mm/mil 读表方式保持不变。
