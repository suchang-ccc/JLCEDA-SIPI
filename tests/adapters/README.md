# D01 只读采集交接

离线复跑（Python 3.13，JS 测试另需 Node.js）：

```powershell
python -m pytest -q tests/adapters tests/contracts
node --test tests/adapters/read.test.mjs
```

`conftest.py` 在临时目录构造空索引双板及同名封装；`test_capture.py` 用 K02 的合成样本与仿 `4.1.128` 传输夹具验证活动文档、原始图元、端点、保存状态和叠层。`read.test.mjs` 将固定脚本放进只提供读方法的合成编辑器。上述样本不是合法可打开的板例，不是现场证据。

## D02 / K04 调用约定

1. `from jlceda_sipi.adapters.jlceda import Session, capture, discover`。`discover(index)` 接收显式 `.eprj3` 路径或其单索引父目录，返回 `tuple[Board, ...]`。本地界面展示每项 `relative_path`、`document.uuid`、`document.title` 供用户明确选择，不能默认取第一项。不要序列化整个 `Board`，它持有本机索引路径。`index_sha256`、`file_sha256` 分别是索引及对应板文件的字节摘要，可前后重读另存；不覆盖其他源文件。
2. 用户已打开并保存选定 PCB、明确允许现场读取后，传 `capture(Session(session_id, chosen_board), selection)`；会话 ID 用字符串。`selection` 沿用 K02 的 `Selection`。只调用 `session list` 与 `invoke --session … --code-file … --args … --timeout …`，不自行创建会话、重试或持久化。错误抛出带 `.diagnostics` 的 `ContractError`。超时并不代表编辑器中脚本已停止。
3. `board_id` 只由会话读出的工程 UUID、板相对路径和文档 UUID 决定；标签页、索引字节刷新和同一板的合法修订不改变该身份。`revision` 是最后有效 PCB 状态（按类型和 ID 排序，不含头部账户/时间）的摘要。`input_sha256` 是原始投影（不含此字段本身）的规范 JSON 摘要；数组先按图元 ID 排序，层序和 P/N 方向不重排。它们都不能替代源文件字节哈希。
4. 索引、PCB 记录（保存及活动源）、CLI JSON 及适配器解析的复合键拒收重复成员、非有限数、不能表示为有限 float64 的整数、非零字面值下溢为零，以及孤立 Unicode 代理字符。合法 Unicode、成对转义、有限次正规数和范围内整数保留；整数不转成浮点。解码失败沿用所在入口的错误码，例如 `BAD_INDEX`、`BAD_RECORD` 或 `INVALID_RESPONSE`，不附原始 JSON、传输内容或解析异常链。

## 4.1.128 读法与限制

连续两份活动源只允许首条 PCB `DOCHEAD` 的 `client`、`version`、`updateTime` 变化；文档标识、其余字段或其余记录变化都会停止采集。活动源和磁盘的比较仅在实测的 `4.1.128` 上容许已知序列化差异：省略磁盘 `META`、补初始化用的非几何记录、特定坐标的四位小数导出，以及已闭合的直边环改变起点或方向。保存的真实图元及属性不可缺失；同一选网的线/弧/孔 API 坐标和锁定状态另与完整精度的磁盘记录核对。该版本还核对 `PAD_NET`、叠层和 `POURED` 的来源；未知变体不能靠放宽比较通过。采集前后另校验索引及板文件字节。

在这项保存件与活动源的比对中，`PRIMITIVE` 只有以下显示差异例外：

- `["PRIMITIVE",名称]` 中 `BACKGROUND`、`BOLDGRID`、`COORDINATEAXIS`、`CURSOR`、`GRID`、`SELECTBOX` 两边均须有同一个键。保存件须恰有 `color: "#RRGGBB"`（六位十六进制）和布尔 `display`；活动源须恰有这两个字段，或仅有该格式的 `color`。
- `["PRIMITIVE",名称,0]` 中 `BOARDSHAPE`、`DRC`、`PARTITION`、`PROHIBITEDREGION` 只有 `color: "#RRGGBB"` 时允许活动源省略。`["PRIMITIVE","ALL",n]` 仅在 `n` 为整数 0、48、49、50 或 51，且字段恰为 `color: null` 与布尔 `display` 时允许活动源省略。

活动源若有同一复合键的其他 JSON 拼写，不视为省略。白名单不覆盖夹带几何、规则或未知字段的记录；不作用于两次活动源的比对，也不改变保存件字节摘要或逻辑修订。`FakeCLI` 的离线测试覆盖这些边界，不表示新的现场采集或实铜证明。保存件含此类 `PRIMITIVE` 时，焊盘中心附证的独立原件解析仍会拒绝；本变更不扩大其支持范围。

仅略过有明确角色、零厚度且无物性参数的丝印/助焊占位及无材料的零厚度阻焊；有效顶/底面阻焊按物理层序保留为介质，缺参数记诊断，不填默认值。无法分类或表示的实体层拒绝。当前不能确认盲/埋孔和未知圆弧编码。大工程二次读取全量源码、逐器件查询的耗时与内存未测。

`RawBoard` 不是导通或参考面结论。矩形无孔贴片才按 API 返回的尺寸和中心生成焊盘轮廓；编辑器可能量化这些值，其余焊盘保留身份并诊断。`POURED` 和已核对源码中的 `LAYER_FILL` 保留层、网络、父 ID 和图元关联；未标定的坐标、极性、热焊描边或缓存新鲜度不能作为 v1 参考面多边形，故 `fills` 留空、`fill_status` 为 `unknown`。D03/D04 不能用中心点代替接触或用这些记录证明覆盖，须补证或拒绝；无内电层证据也会诊断。D02 仍须独立标定比例、方向和实铺，REF-04 双板实采未授权，G01 仍待 D02/V03。

## 可选附证（D01 → D04）

- `capture_with_copper(session, selection) -> (raw, witness)` 先做一次原有只读采集，再按同一 `Board` 的 PCB 字节摘要重读该文件提取附证。无第二次编辑器调用。`capture(session, selection)` 的返回、检查与支持范围不变；没有 `copper-witness/1` 输入的 CLI、JS、D02/K04/K05 无需迁移。
- 新入口采集失败时只发布固定原因码、已知字段范围及恢复建议，不带旧诊断中的路径、记录名、图元 ID、传输自报版本或方法。脚本未定义的错误码折为 `CAPTURE_FAILED`。旧 `capture` 保留原本供本地排障的诊断；这项脱敏也不适用于采集成功时返回的 `raw` 和 `witness`，分享前仍须审核。
- 离线入口 `verify_copper_source(pcb_bytes, raw, *, pcb_uuid, pcb_sha256, raw_sha256, expected=None, require_exact_numbers=False)` 不读工程或归档文件，不调用 CLI 或编辑器。三个固定值在读取附证**之前**从同一组可信采集/归档取得：显式 PCB 文档 UUID、PCB 字节 SHA-256、K02 定义的 RawBoard v1 规范内容 SHA-256。必须提供已经锁定的 `RawBoard`；仅存附证或仅有 `input_sha256` 不够。文件摘要不是 RawBoard 规范摘要，`input_sha256` 也不能从 v1 投影反解。传入已加载的 `expected` 才是复核既有附证；未传则从原件重建一个附证。
- 离线核验失败保留固定原因码、受限字段或原件行号，不附带可能含原始数据的契约或解码异常链。这只约束返回的诊断和异常链，不隔离进程内存，也不保证回溯局部变量脱敏。
- 只支持报告为 `4.1.128` 的普通 `POURED`。按 `DOCHEAD` UUID 选最后有效状态并比较逻辑修订；不借用其他文档、历史覆盖记录或已删除的内电层。磁盘复合键的父记录须与 RawBoard 一一对应，且层、网、区域/采集告警匹配。磁盘键绑定的是父 ID；独立 API 图元 ID（可与父不同）来自已经锁定的 RawBoard，不是从磁盘猜出的。缓存行按 API ID 排序；同一缓存内的区域、子路径和命令保持磁盘原序，保留整数/浮点及浮点 `-0.0`，不通过 JS 的数值投影重建。若有 `expected`，完整内容须严格相同。
- 活动 `LAYER_FILL`（即使 RawBoard 没有对应行）、混合表示、孤儿、冲突或重复身份、未支持的缓存字段/路径、数字下溢和 JSON 重键拒绝，抛阻断性 `ContractError`。没有缓存的 `POUR` 边框不会转成附证。成功仍只证明磁盘缓存及其与采集的绑定；比例、轴、极性、新鲜度均未确认，覆盖仍是 `UNKNOWN`。D04 可把未改动的 `raw` 交给 `normalize`，不能因此补 `fills`、移除 `UNKNOWN_PLANE` 或推进正式验收。

若下游需要排除原件十进制丢位（#17 K04 的离线核验、#18 B02 的历史证据核验），可在使用包含此参数的 D01 后显式开启：

```python
verified = verify_copper_source(
    pcb_bytes, raw, pcb_uuid=trusted_uuid, pcb_sha256=trusted_pcb_byte_sha256,
    raw_sha256=trusted_canonical_raw_sha256, expected=witness, require_exact_numbers=True,
)
```

旧调用及 `capture_with_copper` 不用迁移，`copper-witness/1` 和 `RawBoard` v1 不变。严格模式也支持不传 `expected` 的重建。只接受真正的布尔值；错误类型报 `INVALID_OPTION`。在既有校验及附证比对都通过后，额外检查所选 PCB 最后生效的 `POURED` 描边和路径浮点记号：`Decimal(token) == Decimal(str(float(token)))`。这是十进制值比较（例如 `1.50`、`15e-1` 合法），不要求二进制精确，也不改写大整数、浮点 `-0.0` 或路径顺序。丢位报脱敏的 `COPPER_SOURCE_PRECISION_LOSS`；无法为每条活动记录取得匹配原文时，拒绝并报 `COPPER_SOURCE_PRECISION_UNAVAILABLE`。B02 可据此替换独立的重复解析，并保留其他拒绝原因。此项不是几何容差检查、原件授信或实铜确认；覆盖仍为 `UNKNOWN`。

`test_copper_source.py` 用合成多文档 PCB 日志复查不同父/图元 ID、已覆盖和已删除记录、弧/多子路径/描边、严格数字的兼容性与拒绝顺序、受篡改附证；`test_capture.py` 用 `FakeCLI` 测单次调用、旧接口不变、采集后换文件的拒绝及原件/传输错误脱敏。两者均不需要 B01/D02 工程、编辑器或硬件。

另用归档原字节做过**离线**烟测：从 `571cc3f` 取 A 的 `.epcb2`，从 `8193831` 取 `examples/captures/A/{capture.json,raw.json,poured-source.json}`。先用 `capture.json` 核验 `raw.json` 文件摘要，从已验证 RawBoard 算规范摘要 `00f9b93b717e3fa74cf5551f4afb5719d2e453a6dddca0eb731391584d5a0017`；UUID 和 PCB 摘要来自同一 `capture.json`，不取自附证。1 条 POURED 的 5 个区域、6 条原生子路径和归档 `native_atoms` 对应原文严格匹配；`coverage=UNKNOWN`。取 Git 内容须保留原字节（例如 Python `subprocess.check_output(["git", "show", "<提交>:<路径>"])`），不能用会重编码或换行的输出重定向。这不是新一次现场采集。

## 可选焊盘中心附证（D01 → D02/B02）

已有归档时，从原件离线生成或重验 `pad-center-witness/1`：

```python
from jlceda_sipi.adapters.jlceda import verify_pad_center_source
from jlceda_sipi.contracts import pad_centers

pins = dict(pcb_uuid=trusted_uuid, pcb_sha256=trusted_pcb_byte_sha256,
            raw_sha256=trusted_canonical_raw_sha256)
witness = verify_pad_center_source(pcb_bytes, raw, **pins)
sidecar_text = pad_centers.dumps(witness)
reverified = verify_pad_center_source(
    pcb_bytes, raw, **pins, expected=pad_centers.loads(sidecar_text),
)
```

- `verify_pad_center_source` 不读取工程/归档文件、不调用 CLI。`expected` 必须是已加载的冻结对象，不接受 JSON 或字典；省略时重建，不表示通过对已有附证的复核。三个独立固定值须在读取附证**之前**从同一个可信采集/归档锁定。重验仍先从完整原件重算，再逐字段严格比较；格内改数、截位或 API 回填即便通过 K02 的绑定校验，仍报 `PAD_CENTER_WITNESS_MISMATCH`。错误仅保留固定诊断文本和字段范围（解码错误可有原件行号），不携带原件、图元 ID、传输文本或原异常链；成功结果仍需审核后分享。
- 已有明确现场读取授权时，可调用 `capture_with_pad_centers(session, selection) -> (raw, witness)`。只做一次原有只读采集（`session list`、单次 `invoke`、`session list`），然后用同一个发现 `Board` 令牌及完整文件摘要重读 PCB；原件变化、解码失败或不支持的姿态都会失败，不返回部分附证。普通 `capture`、JS、`capture_with_copper` 和原始 v1 输入/输出不迁移。没有调用此入口的下游行为不变。
- 两种显式入口均只返回 `CANDIDATE_ONLY`。附证并列保留已采集的 API 坐标和保存件候选，不替换 `RawBoard` 坐标/焊盘轮廓、`fills` 或 `UNKNOWN_PLANE`。D02 和 B02 可以明确引用来源，不能据此放宽门槛、判定接触或实铜覆盖、替代现场量测或推进正式验收。

只需精确分数而不生成附证时，原离线查询不变：

```python
from jlceda_sipi.adapters.jlceda import saved_pad_center_candidates_mil

centers = saved_pad_center_candidates_mil(
    pcb_bytes, raw, pcb_uuid=trusted_uuid,
    pcb_sha256=trusted_pcb_byte_sha256, raw_sha256=trusted_canonical_raw_sha256,
)
```

- 调用者须从同一可信归档或采集独立锁定 PCB 文档 UUID、含内嵌库的文件**原字节** SHA-256、RawBoard v1 的**规范内容** SHA-256（与 `copper.raw_sha256` 同配方）。还核对 PCB 的逻辑修订；仅更换封装不一定改变它，因此不能只凭修订锁定焊盘。不能拿自报值回传作为独立证据。此查询不读工程文件、不启动编辑器、不改 `raw`、不持久化。
- 只支持归档已见的 `4.1.128` 投影、原生文档 `version: "1"`、有效 `jlceda-cli` RawBoard v1、mil/right/up、零画布原点，以及两个顶层零角度、无分组/镜像/覆盖字段的实例共用一个内嵌两焊盘封装。该原生子集的 `CANVAS.unit="mm"` 是显示设置，不是实例和封装坐标的单位。两个局部焊盘都须是无孔、无偏置、无旋转的顶层矩形 `TEST` 焊盘。元件 `DeviceName`/`ATTR Device`、器件的 `Footprint`/元件 `ATTR Footprint`、封装局部 PAD、`PAD_NET` 和 `ATTR Designator` 分别核对；文本属性的 `mirror`/`angle` 不决定实例姿态。
- 返回四个**实例焊盘 ID**到 `(x, y)` 的映射，单位 mil，数值为 `Fraction`（保存的十进制实例坐标和局部坐标的精确和，坐标/尺寸接受不细于 32 位小数的非零原生尺度）。不使用走线端点、设计标称或 API 坐标求候选。观测中心必须命中候选唯一的最近 0.1 mil 网格点，矩形尺寸也要与这一版本构造的投影一致；半格不猜。错绑、未知姿态/格式或不匹配均抛脱敏阻断 `ContractError`，不返回部分结果。
- `test_pad_source.py` 用合成日志、已命名的传输替身和真实 Python 采集链验证正常与拒绝用例；默认测试独立于 Git、真实编辑器或未合入板例。公开固定烟测另取 A 原件 `571cc3f` 与已归档 `6b50853:examples/captures/A/{raw.json,capture.json}`。验证 `raw.json` 字节摘要后，再使用规范 RawBoard 摘要；PCB UUID 与完整文件摘要均取自 `capture.json`。J1/J2 的 X 分别为 `196.8503937` / `2559.0551181` mil，P/N 的 Y 分别为 `201.8503937` / `191.8503937` mil，对应 API 投影逐轴差约 1.140–1.260 µm。默认 `pad_centers.dumps` 的 UTF-8 输出（无附加换行）SHA-256 为 `c29f74ac015eb280107330edabdb955049524fa3fc9fc549edba616026acbb11`，重验输出相同；三种改数均被拒绝。此结果不是新的现场采集、人工量测或 B/C 实测。

## 公开 A 板冒烟证据

2026-12-18，Windows，B01 提交 `0322560`，CLI 脚本报告专业版 `4.1.128`。以下命令需要本机该编辑器和明确允许打开公开 A 的临时副本。脚本只解包 B01 的公开板例与观察夹具；只打开自己的新 headless 会话，不传 `rebuild`，不保存，只关闭该会话，不访问私板或已有会话。不应把这一检查放到离线默认测试中：

```powershell
python tests/adapters/check_editor_a.py
```

首次修复前同一板的活动源连续 170 行，只有首条 `DOCHEAD` 动态字段变化，原采集报 `SOURCE_CHANGED`。修复后连续完整采集两次，得到相同 `RawBoard`：2 条直线、4 个指定端点焊盘、1 条带父边框关联但不可作为覆盖依据的实铺记录。几何和叠层单位为 mil；层序为顶面涂层 `5`（0.8 mil，Dk 3.4）、顶铜 `1`（1.4 mil）、基材 `361`（4 mil，Dk 3.4）、底铜 `2`（1.4 mil）。没有改板、重铺或保存。

| 文件 | 公开副本刚解包 SHA-256 | 编辑器加载稳定后、采集前后及关闭后 SHA-256 |
|---|---|---|
| `SIPI_A_Uniform.eprj3` | `8ed0ddafc647147b628c3b82e8b13821015c1e1b4fc43ce278a090562c404709` | `81f914256ae694eeac206933ab9cdd03e177174ae78dd6dc7e2daf2bc4b8ab6e` |
| `SIPI_A_Uniform.epcb2` | `7050016bff60bb08b6f359a6f0662d7b4e560a39bc9e5191611bca82b74d7937` | `7050016bff60bb08b6f359a6f0662d7b4e560a39bc9e5191611bca82b74d7937` |

索引变化仅发生在编辑器加载阶段。此为 D01 现场接口冒烟，不是 D02 的独立人工测量、实铺验收或 G01 通过证据。
