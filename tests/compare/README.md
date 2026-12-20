# R01 改版对齐与复验

```powershell
.\.venv\Scripts\python.exe -I -B -X utf8 -m pytest -q -p no:cacheprovider tests/compare
```

用例在临时目录发布并加载完整的 K03 运行链。`SyntheticK04` 与
`normalize_synthetic_test_double` 模拟 K04 封存和 D04 接口，并用真实
C01 生成频域响应；不是独立现场采集、实铜验证或 G05 验收。另有公开
合成缩颈测试使用真实 O02 的 `SearchResult` 和重新运行的 N04，但同样
不使用真实板。

## K05 接线

K04 的 `selected-path-analysis-v1` 分析键绑定该次全部物理条件；
K04 不猜测未来允许改动的范围。K05 保留原 K04 清单和键，另为原版、
实改各发布一个只有对应 K04 分析父引用的 K03 比较角色。预测是 K05
发布的 O02 优化运行，父引用必须恰好是原版的 K04 分析。各角色及祖先
均有独立 ID 和清单。

以下假定 `base_analysis`、`base_capture`、`actual_analysis`、`actual_capture`
均已由 K03 读取，并且 `limits` 是 O02 的固定工艺约束。K05 在 K04
合入后使用其实际离线回放函数：

```python
from jlceda_sipi.compare import AnalysisEvidence, comparison_key, reconcile
from jlceda_sipi.contracts import ContractError, Snapshot, loads
from jlceda_sipi.pipeline.analysis import replay_normalization

base_key = comparison_key(base_analysis, base_capture, limits, normalize=replay_normalization)
base_snapshot = loads(Snapshot, base_analysis.read_bytes("snapshot.json"))
try:
    actual_key = comparison_key(
        actual_analysis, actual_capture, limits,
        baseline=base_snapshot, normalize=replay_normalization,
    )
except ContractError:
    # 无法按原范围对齐时禁止制造相同键；保留实际运行真实键，
    # 让 reconcile 返回带阻断原因的 INCOMPARABLE。
    actual_key = actual_analysis.ref.comparison_key

# 由 K05 发布新 K03 运行：before_role 用 base_key 及 (base_analysis.ref,)，
# after_role 用 actual_key 及 (actual_analysis.ref,)。
# prediction 用 base_key 及 (base_analysis.ref,)；不能把候选改成实际角色。
diff = reconcile(
    AnalysisEvidence(before_role, base_analysis, base_capture),
    prediction,
    AnalysisEvidence(after_role, actual_analysis, actual_capture),
    normalize=replay_normalization,
)
```

- 角色复制父运行的 scope、Selection、program_version、adapter_version；
  原版和实改角色没有 `Run.decision`。若附带 `snapshot.json`、`setup.json`
  或 `mesh.json`，必须与父分析相符。
- 预测保存 `Run.decision`、`inputs/limits.json` 原输入、`snapshot.json`（原版
  尺寸替换）、`setup.json`、TX→RX 的 `section-index.json` 和其中引用的各
  `sections/<section_key>.json`。若同时保存 `limits.json` 或 H01 的
  `candidates.json`，它们须与原约束或内嵌 Decision 相符。`KEEP` 也需要
  一份独立计划记录及原版路径的逐段证据。原版满足工艺、阻抗和已声明的
  频带限值时必须 `KEEP`。`CHANGE` 的记录须逐一覆盖 O01 网格，且首选
  必须按 O02 的未舍入评分元组在已验证候选中排名第一。有 `unknown`
  时保留非阻断提示，不声称全局最优；R01 不为所有候选重新求场。
- 两个分析都必须绑定各自的 K04 现场采集父运行，不能以 `--raw` /
  `--snapshot` 的离线分析模式伪装采集。R01 重新装载已固定的清单、核对
  D01 原始投影/文件哈希和分析条件，并用同一个离线函数对两次 RawBoard
  和各自原始 options 重放 D04。回放不可用或者仅有缺参/未知参考面诊断时
  拒绝计算改善。哈希证明本地证据完整性，不是来源数字签名；真实读板
  环节仍须由可信的 K04 现场捕获负责。
- 成功的 K04 v1 采集父须有精确的七路径清单、现场采集角色及匹配的原始
  诊断；附带额外产物后即使重新封存也不再是合法采集父。
  `copper-witness.json`（任意目录、文件名不区分大小写）也不得混入完整的
  分析、预测或比较角色；原生覆铜附证只保留在失败证据中，不授予可比性。
- R01 从两版各自的快照、索引截面与 Setup 重放 C01，逐点核对
  `response.json` 的完整展示频轴及四组未舍入复数，不从 dB 或曲线图倒推。
  不重算 N04 截面或 C03 时域结果；频域一致性不是独立的求解器验收。
- 比较依赖同板、同有向端口、同层、同坐标参考与完整连续直段。局部重布、
  改动非许可/锁定区、真正的歧义或覆盖缺口不会被节点吸附容差掩盖。
  单独重跑同一版（即使换运行 ID）不被认作已重读的改版。
- `PLAN_MISMATCH` 的实际偏差仍来自可比的独立实改；不代表实改合乎工艺、
  照方案完成或通过 G05。改善率是相对目标阻抗最坏偏差的比值，预测和实改
  各算一次，负值保留；基线为零则都为空。若运行 ID 重复或不具备可引用
  的完整清单，v1 `Diff` 无法表达，入口抛出 `ContractError`。
