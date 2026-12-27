# 跨模块数据契约 v1

适用 K02（Issue #2）。下游从 `jlceda_sipi.contracts` 导入，不在各模块另定义同名对象。本文覆盖数据与失败边界，不改变 [TDD](TDD.md) 的算法或[验收表](../TARGET_ACCEPTANCE.md)的阈值。

## 读写接口

```python
from pathlib import Path
from jlceda_sipi.contracts import ContractError, Snapshot, dumps, loads

try:
    snapshot = loads(Snapshot, Path("examples/design/neck.snapshot.json").read_bytes())
except ContractError as exc:
    print(dumps(exc.diagnostics))  # 也可存为 diagnostics.json
else:
    assert snapshot.segments[1].gap_m == 0.000169
```

| 签名 | 行为 |
|---|---|
| `schema_for(contract: type) -> dict` | 返回独立的 JSON Schema 2020-12 对象，不需要网络。 |
| `validate_structure(contract: type[T], document: object) -> Diagnostics` | 校验解码后的 JSON 结构、版本、字段和有限值；无业务判断。 |
| `validate_business(record: object) -> Diagnostics` | 对结构有效的领域对象检查字段之间的一致性与阻断条件；不执行物理计算。 |
| `validate_normalization_dk(raw: RawBoard, *, layer_indices: Iterable[int]) -> Diagnostics` | 归一化时检查本次采用原始 Dk 的层；索引为原始 `layers` 的零基位置。 |
| `from_document(contract: type[T], document: object, *, check_business: bool = True) -> T` | 默认通过两层校验后才返回领域对象；失败抛出带 `.diagnostics` 的 `ContractError`。 |
| `loads(contract: type[T], text: str \| bytes, *, check_business: bool = True) -> T` | 接收 UTF-8 JSON；另拒绝重复对象成员和会在解码时下溢为零的非零字面值。 |
| `to_document(record: object) -> dict` / `dumps(record: object, *, indent: int \| None = 2) -> str` | 校验输出结构，不筛掉需留证的业务失败。写盘使用 UTF-8。 |

`Diagnostic.path` 是相对于输入 JSON 根的 JSON Pointer（空字符串表示根）。例如 `MISSING_FIELD` 指向 `/stack/er`，`SAME_NET` 指向 `/pair/n/net`；`primitive_ids` 可回查图元。`blocking=true` 意味着不能给出该范围的成功结论。`check_business=False` 只用于保留或检查原始失败证据，不能把这样读回的快照直接传给求解器。直接构造对象时传不可变标量、元组和冻结记录；跨模块交付前检查 `to_document()` 和 `validate_business()`。`Diagnostics`、`FAILED`、`NOT_CONVERGED` 等记录可以是有效文档，但并不表示计算成功。

## 文件、端口与单位

- 此处注册的 v1 文档均为 `version: "1.0"`；未知版本、未知字段、NaN 和 Infinity 不接受。新类型可省略有 Python 默认值的字段，通过 `to_document` 输出时这些字段会展开（如缺省 `null`、`[]`）。现有 [Snapshot v1 Schema](../schemas/snapshot-v1.schema.json) 原样保留，快照可选字段缺失时仍省略，不改成 `null`。其余注册类型用 [v1 Schema](../schemas/contracts-v1.schema.json) 或 `schema_for`；外部校验器可用总 Schema 或 `#/$defs/RawBoard` 等单一入口。下文的 `copper-witness/1` 与 `pad-center-witness/1` 是独立格式。Schema 不能代替业务校验。
- `p` 后 `n` 是导体顺序；每腿 `from_pad → to_pad` 是 TX 到 RX，使用稳定焊盘名（位号及引脚号），不替换为图元 ID。两网和四端点必须各自不同。`segments` 按 TX→RX，`ids` 的顺序不变；同一腿图元可映射到多个区段，不能跨 P/N 复用。同一 `segments[]` 的 `id` 不可重复。
- `RawBoard` 是未经归一化的证据。板坐标、线宽、钻孔、铺铜使用 `coordinates_unit`；层厚使用 `stack_unit`。二者可分别为 `mm`、`mil`，坐标正方向显式给出。保留图元 ID、稳定端点、层序、父覆铜与包含洞的实铺轮廓。多边形环至少三个点、末点不必重复首点；外轮廓与洞分开。`fill_status: unknown`、缺材料值或零厚介质是原始证据，不是有效参考面或已补齐叠层。实采需要编辑器版本和采集内容摘要。
- `RawLayer.er` 保留原始有限非负数，也可为 `null` 或缺省。D01 不把铜层 `0` 占位值改成 `null`，也不把铜层的值当作介质 Dk。D04 对本次取用原始 Dk 的层调用 `validate_normalization_dk`：铜层跳过；介质层缺省、`null` 或 `0` 报 `MISSING_DK`，`0 < er < 1` 报 `INVALID_DK`，均定位至 `/layers/<索引>/er`。未使用的介质层不阻止局部归一化。没有带来源的有效补参时不得生成该截面的快照；`Snapshot.stack.er` 和 `Section.er` 仍要求有限且 ≥1。字段名、类型及版本不变。
- `Snapshot` 的 JSON 一律使用 `*_mm`，无论 `source.original_unit` 是 `mm` 还是 `mil`。解码只对已定义的长度字段进行 mm↔m 转换；领域对象以 `*_m` 表示，量化受 float64 精度限制，不受调用者 `Decimal` 精度影响。缩颈样本往返后 JSON 值相同，不承诺文件字节（格式及哈希）不变。微带 `coat_mm=0` 合法，不能携带上参考面；带状线上下参考面必填，不能带 `coat_mm`。参考面标识用 `层 ID[:参考网名]`，不能复用信号层或同一物理层；如果上下两面都携带网名，两者要一致。段连续性、投影对齐和边距按 TDD §3.2 的 0.001 mm 坐标容差检查；沿 TX→RX 的 P/N 相对侧不得翻转。真实端点接触、完整拓扑及实铜覆盖仍由 D03/D04 验证。`gap`/`unknown` 参考面和非空 `issues` 阻止整条所选路径的分析；重选局部边界由几何层明确执行。
- 归一化数值用 m、s、Hz、Ω、V、F/m、H/m 和 s/m；分数不使用百分数（`0.1` 表示 10%）。`Limits`/`Candidate` 的 `*_nm` 是明确的整数 nm 搜索网格，进入求解前转换成 m。`Section` 不含走线长度或工程路径；其参考面距离和铜厚定义同快照。

## 数据与状态约定

| 对象 | 下游使用约定 |
|---|---|
| `Selection`、`RawBoard`、`Snapshot` | D01 接显式会话和 `Selection`；D03/D04 保留原始单位、身份、方向和覆盖问题，再生成适用的 `Snapshot` 或 `Diagnostics`。 |
| `Section`、`MeshPolicy`、`SectionResult` | N03/N04 的 `c_f_per_m`、`c0_f_per_m`、`l_h_per_m` 是 `[2][2]` 实阵，行和列均 P、N。`CONVERGED` 才有最终 `values`，其阻抗和时延取自最细基准网格。`NOT_CONVERGED`/`FAILED` 将可用的中间值留在 `levels`，并给阻断原因。此处只核对记录一致性，矩阵物理性质、远边界和正式验收仍需另行验证。 |
| `Setup`、`Response` | C01–C03 使用显式差分参考/源/负载阻抗；`open_peak_v` 指开路差分电压峰值，`edge_s` 为线性全幅边沿。PRBS7 的 `seed` 是 1–127：MSB 先发，递推沿用 TDD。`lossless-mismatch` 是唯一 v1 损耗模型；`model.version` 标识实现版本。 |
| `Limits`、`Decision` | O01/O02 使用 `segment_ids` 指定一个连续可改区间，段连续性由快照上下文检查。尺寸集合允许含被工艺界限淘汰的候选。`KEEP` / `CHANGE` / `INFEASIBLE` / `INSUFFICIENT` 与 TDD 一致；候选 `feasible` / `rejected` / `unknown`。`complete` 表示遍历完毕，不表示每个结果已知；有 unknown 时不得声称全局最优。`preferred_index` 是 `CHANGE` 的零基候选索引。未知或截断不能证明无解。 |
| `Diff` | R01 持有原版、预测和实改三个独立 `RunRef` 及多对多段映射。`COMPARABLE` / `PLAN_MISMATCH` 可并列比较（后者指出实际未照方案改）；改善率按未展示舍入的 `(原偏差 − 新偏差) / 原偏差` 记录，变差为负。`INCOMPARABLE` 不报改善率。零基线时两改善率留空，写 `improvement_unavailable_reason`。 |
| `Run`、`Diagnostics` | K03/K04/K05/H01 拿到程序/适配器版本、范围、产物指针和诊断。`COMPLETE` 是运行完成，不等于电气合格；`PARTIAL`/`FAILED` 不能给定论。`Run` 是 `run.json`，不是 K03 最后写入的 `manifest.json`。`Artifact.path` 是相对运行目录的 POSIX 路径；K03 另做真实路径约束和文件字节 SHA-256 校验。比较键、缓存键和原始文件哈希不互换。 |

`SectionResult.levels` 中 `(boundary, level)` 必须唯一。按 `level` 数值选择最高的两条 `boundary: "base"` 记录，数组排列不影响判定；`expanded` 记录只作独立远边界验证。两条基准记录要有残差、`zdiff_ohm` 和 `delay_s_per_m` 且符合声明的 `MeshPolicy`。更高一级的实际 `min_step_m` 必须更小、`dof` 必须更多，重复网格不算加密。将最高基准级记录的 `zdiff_ohm`、`delay_s_per_m` 原样复制到 `values`；float64 解码后应相等，不使用收敛容差掩盖发布值不一致。

`CONVERGED` 还要求 `base` 的不同级别数不超过 `mesh.max_levels`（`LEVEL_BUDGET_EXCEEDED`，路径 `/levels`）。`expanded` 不计入这个级数，但每条记录（包括较早的 `base` 和所有 `expanded`）的实际 `dof` 都不得超过 `mesh.max_dof`（`DOF_BUDGET_EXCEEDED`，路径 `/levels/<索引>/dof`）。恰好等于上限合法；失败记录仍可保留超预算证据，不得据此发布收敛值。

`Response.frequency` 的频率轴是严格递增的 `[N]`，每个通道同长。复数量在 Python 是 `complex`，在线格式上每个样本是 `[实部, 虚部]`，即整列 `[N][2]`；包括 SDD11/21、开路到负载电压传递与输入反射。零 SDD11 使用 `[0, 0]`、回损 `null` 和 `infinite_return_loss: true`，不是裁剪后的 dB。无法用有限 dB 表示的插损留 `null`。

`timebase` 是独立 FFT 网格（`step_s`、`fft_size`），不等于频域展示轴。TDR 的时间、反射比、阻抗同为 `[T]`，不可用阻抗为 `null`；定位窗可列多个候选段。眼图 `phase_s` 是 `[P]`，`traces_v` 是 `[UI][P]`，另存相位参考、阈值、眼高和眼宽。只做频域时可省略 `tdr/eye/timebase`；缺少的曲线不能作为通过时域验收的依据。

## 独立的原生覆铜附证：`copper-witness/1`

使用[独立 Schema](../schemas/copper-witness-v1.schema.json)和 `jlceda_sipi.contracts.copper`。附证可与 `RawBoard` v1 配套交付，只保留普通 `POURED` 缓存证据，不是有效实铜。格式标识是 `format: "copper-witness/1"`；不增加 v1 字段、不注册到 v1 读写器、不自动迁移旧输入。

| 接口 | 保证 |
|---|---|
| `copper.loads(text: str \| bytes)` / `copper.from_document(document)` | 加载格式正确、内部身份不重复的冻结 `CopperWitness`；UTF-8 文本入口拒重复键、非法编码和非有限数。读成功不代表已验来源。 |
| `copper.dumps(witness, *, indent=2)` | 验证并写出 UTF-8 可编码的 JSON 文本；保留数组顺序和原生 `int`/`float` 类型，不承诺字面拼写或源文件字节不变。 |
| `copper.raw_sha256(raw: RawBoard)` | 按下方固定配方计算 v1 内容摘要。 |
| `copper.validate_binding(witness, raw, *, pcb_uuid, pcb_sha256) -> None` | 核对 `RawBoard` 身份、整板覆铜和采集告警，以及调用者**独立获取**的 PCB UUID 与字节摘要。失败抛 `ContractError`；路径 `/raw/...` 指 v1 输入，其余路径指附证。 |

附证所有字段必填。`kind`、`board_id`、`revision`、`editor_version`、`input_sha256` 与同次 `RawBoard` 一致；`kind: "synthetic"` 不得标为实采。以下证据不可互换：

- `revision` 是 D01 所选 PCB 的逻辑记录修订；不代替 PCB 文档 UUID。
- `input_sha256` 是 D01 对解码成 v1 领域对象**之前**的采集投影计算的摘要；不能从重新序列化后的 v1 文档反推。
- `raw_sha256` 固定为 `sha256(jlceda_sipi.contracts.dumps(raw, indent=None).encode("utf-8")).hexdigest()`，和 D04 一致。使用 v1 的字段顺序、数值表示、默认空格及 UTF-8，不是通用规范 JSON，也不是 `raw.json` 的文件摘要。回归测试固定了含非 ASCII 字符的黄金向量。
- `pcb_uuid` 是选定 PCB 的 `DOCHEAD` 文档 UUID，`pcb_sha256` 是原件字节的 SHA-256，不是解析后的对象摘要。不要把附证自身的 UUID/SHA 再传回当作独立证据。绑定只检查元数据及 v1 对应关系；D01 还要从显式原件独立提取并比较完整区域与路径（包括顺序和数值类型）。

`pours[]` 非空，逐条记录 `kind: "POURED"`、`id`、`parent_id`、`layer`、`net`、`regions[]`，与全部 v1 `pours` 一一对应。同一条覆铜的 `id` 与 `parent_id` 可相同或不同，但任一标识不能出现在另一条覆铜的 `id` 或 `parent_id`。`regions[]` 可为空；区域 `id` 全板唯一，也不能等于任何覆铜的 `id` 或 `parent_id`。这样仅含 ID 的采集告警就不会混淆归属。区域保留布尔 `fill`、非负 `strokeWidth` 和有序 `path` 子数组。子路径以原生 `x,y` 开始；`L` 后是至少一对 `x,y`，`ARC` 后是单个 `角度,x,y` 三元组；然后可接下一个命令。未支持的编码明确拒绝。`units` 固定为 `native`，`scale`、`axes`、`polarity`、`freshness` 均固定为 `UNVERIFIED`，`coverage` 固定为 `UNKNOWN`。不换算单位、不将弧替为弦、不丢弃任何子路径；不根据描边、子路径顺序或绕向推断实铜或孔洞。

绑定只接受 v1 对应行 `fill_status: unknown` 且 `fills: []`。对应的非阻断 `capture` `/pours` 告警必须齐全：每个覆铜 ID 一个 `UNKNOWN_FRESHNESS`，每个区域 ID 一个 `UNVERIFIED_FILL_GEOMETRY`。实际 `LAYER_FILL`、普通覆铜与内电层混合、冲突或歧义告警均阻断；D01 无 ID 的 `UNKNOWN_PLANE / No live LAYER_FILL evidence` 信息不是内电层记录。v1 告警仅够核对区域 ID 的全集，不能证明所属父记录及完整原生内容，这一步仍由 D01 对原件独立校验。

D01 可显式交付附证；D02 的 A 专用脱敏见证不是此格式，也不自动迁移。D04 仍需独立可信的有效填充、极性、新鲜度、比例和坐标方向等证据；此附证不能补 `RawPour.fills`、消除 `UNKNOWN_PLANE`、替代人工确认或推进验收。D04、K04/K05 不读附证时保持现有行为。任何将此格式提升到可信实铜或支持内电层的提案，须另列兼容版本、证据与回归，不放宽首版。

## 独立的焊盘中心附证：`pad-center-witness/1`

使用[独立 Schema](../schemas/pad-center-witness-v1.schema.json)及 `from jlceda_sipi.contracts import pad_centers`。附证并列保存 API 观测和保存文件解析出的候选坐标；`status` 固定为 `CANDIDATE_ONLY`。所有字段必填，不改写 `RawBoard` v1、`Snapshot` v1 或 `copper-witness/1`，也不注册到 v1 读写器、不自动迁移旧文件。

| 接口 | 保证 |
|---|---|
| `pad_centers.build(raw, *, pcb_uuid, pcb_sha256, candidates_mil) -> PadCenterWitness` | 从同一 `RawBoard` 及 D01 给出的实例 `id` 到 `(Fraction, Fraction)` 映射生成冻结记录。要求恰好四个 ID，不接受浮点候选、丢位或自动补值。 |
| `pad_centers.loads(text: str \| bytes)` / `pad_centers.from_document(document)` | 读取为冻结记录和元组，核对内部一致性；文本入口拒绝非法 UTF-8 和重复成员。 |
| `pad_centers.dumps(witness, *, indent=2) -> str` | 检查并写出可用 UTF-8 编码的 JSON；保留十进制值与端口顺序。 |
| `pad_centers.validate_binding(witness, raw, *, pcb_uuid, pcb_sha256) -> None` | 核对同一 `RawBoard`、所选焊盘以及调用者独立提供的 PCB UUID 与完整字节摘要。失败抛 `ContractError`；`/raw/...` 指 v1 输入，其余路径指附证。 |

`kind`、`board_id`、`revision`、`editor_version`、`input_sha256` 必须与同次 `RawBoard` 相等，`raw_sha256` 复用上文 `copper.raw_sha256(raw)` 的固定配方。`pcb_uuid` 与 `pcb_sha256` 分别是所选 `DOCHEAD` 文档 UUID 和含嵌入库在内的完整 PCB 原件字节摘要，不是 v1 修订或采集投影摘要。`kind: "synthetic"` 必须保持合成身份；来源类型和外部摘要都不能由附证自身证明。

首版只表达 `editor_version: "4.1.128"`、`units: "mil"`、`x_positive: "right"`、`y_positive: "up"`、`layer: "1"`（TOP）的窄子集。`pads` 恰有四行，依次是 `p.from_pad`、`p.to_pad`、`n.from_pad`、`n.to_pad`，即 P、N 两腿各按 TX→RX；每行记录实例 `id`、稳定 `endpoint` 和 `net`。实例和端点不得复用，两腿不共网。`api_center_mil` 和 `saved_center_mil` 都是 `[x,y]` 的规范十进制**字符串**：用 ASCII 数字，无指数、加号、前导零、无意义的小数末尾零或负零；整数部分最多 309 位，保存候选最多 32 位小数。API 值使用已解码观测的十进制表示，必须在 `0.1 mil` 网格上；保存候选用精确有理数检验是否落入此次观测的最近网格，恰在半格边界直接拒绝。这是关联检查，不是物理尺寸容差。

**通过绑定仍不证明原件来源。** 格内改写或丢掉有效小数位仍可能通过 K02 检查。D01 必须从独立锁定的同次 `RawBoard`、完整 PCB 字节、所选 UUID 和摘要重新提取候选，检查保存文件的实例、封装、引脚/网络绑定、层及投影，再用 `build` 重建并逐字段比较冻结记录。不从走线端点、设计标称或任意格内数值回填。缺独立原件、未知变换或不支持的编辑器/文件结构时保留原有阻断；不能把两份不同时的状态混拼。

影响 D01 的显式生成/重验接口，以及 D02、B02 对来源的核对；D03/D04、K04/K05、V03 及旧调用者无需迁移。此格式不会替换 v1 API 观测、焊盘铜轮廓、参考面或诊断，不影响 `UNKNOWN_PLANE` 或 B02 的 1 µm 预检门槛，不承担实板验收。

## 独立的导出来源绑定草案：`export-event-binding/1`

K02 #2 的显式来源边界，用于 D01 接口开发。使用[独立 Schema](../schemas/export-event-binding-v1.schema.json)和 `from jlceda_sipi.contracts import export_event`。不注册到 v1 读写器，不修改 `RawBoard`、`Snapshot`、`copper-witness/1`、`pad-center-witness/1` 或现有告警。**一致性不是认证，也不是有效铜。** 本草案不发布可信事件、不采集、不生成快照，没有生产消费者。

| 输入 | 绑定及责任 |
|---|---|
| `receipt_bytes` 与 `expected_receipt_sha256` | 调用方从独立信任来源选定**本次**导出回执的原始 UTF-8 字节摘要。该来源须担保这一份回执中的采集、活动板状态和生成产物属于同一绑定关系，而非仅锁住收到的 ZIP。先核摘要、后解析，换版、重排字段和换行都不能沿用既有外锁。不能从待验附件或 `sha256(receipt_bytes)` 自行建立信任。K02 不能认证外锁的持有者。 |
| `raw` 与 `capture: CaptureInput` | 保留并核对 `kind`、板 ID、逻辑修订、编辑器版本、`input_sha256` 和按 `copper.raw_sha256` 重算的 v1 内容摘要。另由独立采集入参提供事件 ID、会话 ID、PCB 文档 UUID 和可重算的完整活动状态记录字节。活动记录应覆盖未保存的几何与铺铜状态；保存字节、逻辑修订、可见地标或 v1 投影不能代替它。K02 拒与索引、PCB、v1 投影或规范内容摘要相同的直接替代，不能识别另作包装的保存件；D01 负责从独立来源验证活动记录。 |
| `index_bytes`、`pcb_bytes`、`settings_bytes`、`archive_bytes` | 重算各自 SHA-256。已采活动状态和导出前/后会话、文档、活动、索引、PCB 均须精确对应。仅支持同状态且整个导出窗口经独立观察陈述 `repour=save=NONE_ATTESTED`；相等前后值不能替代过程观察，`OBSERVED` 或 `UNKNOWN` 均不通过。设置字节的记录与解释归 D01，K02 不启动生成器。 |
| `target: ReferenceTarget` | 独立指定信号层、相邻参考层、参考网、`RawPour.id`，核四个有向端点均位于单一外层、层与参考网/父图元匹配；不以 ZIP 文件名推层。此草案只关联外层单参考与普通 `POURED`，不接 `LAYER_FILL`、内层双参考或全层铜归属。 |
| `reference.member` 与 `member_sha256` | 按原始 ZIP 中的唯一、大小写精确叶名读取指定成员，重算完整展开字节摘要。拒绝重名、大小写或 Unicode 规范化别名；核全部本地头与中央目录相符、无未索引或重叠成员。窄输入为 8 MiB 以内平面单卷 ZIP32，最多 128 项，FAT/Unix 常规文件，Stored/Deflate，允许 UTF-8 标志，无附加字段、注释、数据描述符、加密或 ZIP64；每项最多 16 MiB、总声明展开不超过 32 MiB。只展开所选成员，检查完整流、精确长度和 CRC；不释放文件，不验证其他层数据或它们的 CRC，不解析制造指令。 |

`loads(text: str | bytes) -> ExportEventBinding`、`from_document`、`dumps` 只做严格结构检查和不可变记录往返；JSON 不接受重复成员或未知字段。`validate_binding(receipt_bytes, *, expected_receipt_sha256, raw, capture, target, index_bytes, pcb_bytes, settings_bytes, archive_bytes) -> None` 检查关联，失败抛 `ContractError`；`/raw/...` 指旧档自身的诊断，`/expected_receipt_sha256` 指外锁。`None` 只代表项目间已一致，**不是**下游可消费的通过凭证。独立事件生成、状态记录粒度、外部身份、权威材料极性、严格图形解析或显式支持的兼容规则仍待单独验证；不得用状态字符串、候选 JSON、重算自报摘要、正铜猜测或截图补齐。

下游：D01 #6 应先定义可审计的独立来源与信任策略，实证不足不产生入库凭证；D02 #7 的采集及普通覆铜核对不因本草案改变；D04 #11 不作为 `confirmed_planes` 或 `RawPour.fills` 的替代，仍须按适用参考网和配准核完整 P/N 包络及声明回流带；K04 #17、K05 #24、R01 #22、V03 #25 不自动迁移旧档或把来源一致性当求解成功。没有可信同次观察的现有候选继续拒作生产输入。

[具名合成样本](../examples/contracts/synthetic-export-event-binding.v1.json)复用既有合成 v1 数据。测试用 `TEST_DOUBLE` 字节制造并锁定活动记录、设置和 ZIP，选中成员故意不是可成像 Gerber。正例只展示绑定，反例包含改包后重算自报摘要、活动与保存冲突、错版/层/网、带重复成员的 ZIP 及旧版往返。使用下节相同的契约测试入口。

## 样本及复跑

[examples/contracts](../examples/contracts/) 是合成的接口夹具，数值及哈希占位符不是物理解、硬件数据或独立参考。`snapshot.missing-dk.invalid.v1.json` 是**应当拒绝**的输入；`section-result.not-converged`、`decision.insufficient`、`diff.incomparable` 和 `run.failed` 是**可读取的失败记录**。原[缩颈样本](../examples/design/neck.snapshot.json) 保持不变。

[合成覆铜附证](../examples/contracts/synthetic-copper-witness.v1.json) 配套[合成 RawBoard](../examples/contracts/synthetic-copper-witness.raw-board.v1.json)，测试 UUID 是 `synthetic-pcb-doc`，PCB 摘要取字节串 `b"synthetic PCB fixture bytes\n"`，不是原生文件或实板证据。[附证回归测试](../tests/contracts/test_copper.py) 另构造错板、路径损坏、重复 ID、区域或告警缺失、自报覆盖升级等应当拒绝的反例。

[合成焊盘中心附证](../examples/contracts/synthetic-pad-center-witness.v1.json) 配套[合成 RawBoard](../examples/contracts/synthetic-pad-center-witness.raw-board.v1.json)，沿用 D01 发明的 `TA`/`RA` 夹具数值；测试 UUID 为 `synthetic-pad-center-pcb`，PCB 摘要取字节串 `b"synthetic pad center PCB bytes\n"`，不是 PCB 归档。[焊盘中心回归](../tests/contracts/test_pad_centers.py) 验证旧版读取、精确十进制、半格拒绝、错绑、合成身份及 K02 无法识别的格内改写。

K01 已安装时：

```powershell
uv sync --locked --python 3.13
uv run --locked --no-sync python -m pytest -q tests/contracts
```

K02 单独评审时（Python 3.13、Windows PowerShell，只在当前进程加 `PYTHONPATH`）：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install 'jsonschema==4.26.0' 'pytest==9.2.0'
$jlcsipiOldPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = (Join-Path (Get-Location) 'src')
    .\.venv\Scripts\python.exe -m pytest -q tests/contracts
} finally {
    $env:PYTHONPATH = $jlcsipiOldPythonPath
}
```

两种方式均另跑 `pwsh -NoProfile -File tests/check_design.ps1` 和 `python tools/dispatch.py`。测试检查公开 Schema 和 Python 类型的结构一致性、既有快照的兼容性以及字段级诊断。v1 冻结后，需重命名字段、调整单位、状态或数组形状的改动应先列影响卡及版本；保留 v1 读者，提供显式迁移和旧样本回归测试。不自动迁移旧文件，也不把合成样本当作实板验收。
