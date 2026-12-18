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

- 文档均为 `version: "1.0"`；未知版本、未知字段、NaN 和 Infinity 不接受。新类型可省略有 Python 默认值的字段，通过 `to_document` 输出时这些字段会展开（如缺省 `null`、`[]`）。现有 [Snapshot v1 Schema](../schemas/snapshot-v1.schema.json) 原样保留，快照可选字段缺失时仍省略，不改成 `null`。其余类型用 [v1 Schema](../schemas/contracts-v1.schema.json) 或 `schema_for`；外部校验器可用总 Schema 或 `#/$defs/RawBoard` 等单一入口。Schema 不能代替业务校验。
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

## 样本及复跑

[examples/contracts](../examples/contracts/) 是合成的接口夹具，数值及哈希占位符不是物理解、硬件数据或独立参考。`snapshot.missing-dk.invalid.v1.json` 是**应当拒绝**的输入；`section-result.not-converged`、`decision.insufficient`、`diff.incomparable` 和 `run.failed` 是**可读取的失败记录**。原[缩颈样本](../examples/design/neck.snapshot.json) 保持不变。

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
