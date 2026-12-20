# V03 #25：公开解析与候选穷举对照

2026-12-20，产品基线 `be3e383d949973826d2bdf69bf81a6187d8500ed`，Windows / Python 3.13.15 / 锁定依赖。
这是 V03 的**离线准备证据**，不解除 B02 #55、K05 #54 的合入前置；不签署 G01–G06。
没有连接编辑器、现场读板、测量、访问留出参考或运行 V01 截面基准。

## 复跑

在仓库根准备 Python 3.13 环境；`--offline` 需要已有本地依赖缓存。
用下面的专项命令可打印独立重算指标、每个候选的状态及全部拒因。运行不需要执行 Git 查询、
获得 B02/K05 checkout，或生成外部文件。

```powershell
uv sync --locked --offline --python 3.13 --extra geometry --no-python-downloads
.\.venv\Scripts\python.exe -B -X utf8 -m pytest -q -s tests/reference/test_channels.py tests/reference/test_exhaustive.py
.\.venv\Scripts\python.exe -B -m pytest -q tests/channel tests/optimize tests/reference/test_channels.py tests/reference/test_exhaustive.py
pwsh -NoProfile -File tests/check_design.ps1
python -B tools/dispatch.py
git diff --check
```

若用其他平台，把 `.venv` 下的解释器路径换成该平台路径。专项 7 项通过；与既有通道、优化测试联跑 142 项通过。
设计自检通过（2 个有效形状、8 个拒绝变体、60 mm、8+4 分组、3/0 个手核候选），
调度脚本正常退出，仅为离线依赖检查，不表示前置已合并。

## C01–C03：从原始曲线重算

[V03 通道对照](../../../tests/reference/test_channels.py)调用真实 C01–C03，
截面阻抗和传播时延由明确命名的理想线替身输入。参考来自冻结的 [V01 解析实现](../../../benchmarks/protocol/analytic.py)
和[容差](../../../benchmarks/protocol/tolerances-v1.json)。只用产品的原始频率、复数、时间和电压样本重算；
最后才把重算结果与产品汇总字段对比。测量结果不代表真实 PCB 的损耗或眼图。

| 控制 | 独立测量 | 本次结果 |
|---|---|---|
| T1 匹配线 | 核对全部 1191 个频率和复数传输、线性反射；对解缠相位重新拟合 | 幅度最大偏差约 `3.86e-15 dB`；最大 `\|SDD11\| = 0`；时延 `600.000000 ps` |
| T2 正阶跃 | 从 `rho` 定极性、插值求半幅，并自行转换阻抗取 800–1000 ps 平台均值 | `rho = +0.090909091`；`599.999624 ps`；`120.000000 Ω` |
| T2 负阶跃（补充） | 用同一时序验证 100 Ω → 80 Ω 的有符号半幅和平台，不替换冻结 T2 | `rho = −0.111111111`；`599.999624 ps`；`80.000000 Ω` |
| T3 接收眼图 | 用 V01 PRBS7 给原始轨迹逐行标位，按每条轨迹的中心开口求交集；独立核对全部电压样本 | `128` 点/UI，保留 `254` UI，眼高 `1.000000 V`；`±0.25 V` 开口 `[5, 120] ps`，眼宽 `115.000000 ps`；最大波形差约 `3.22e-15 V` |

T3 另外验证仅声明 12 GHz 的模型带宽时，返回阻断 `INSUFFICIENT_MODEL_BANDWIDTH`，
不把展示扫频补作边沿的时域证据。T2/T3 的逐点比较亦检查曲线的一致性，不新增验收门槛。

## O01/O02：九组几何与整链排序

[V03 穷举对照](../../../tests/reference/test_exhaustive.py)自带最小冻结设计摘录：
`15ea7169f3e7c0121966b89a9b44fb018a3e98a8:examples/boards/{B,C}/design.v1.json`，
公开身份与误改约定见 `c86719e0419b8c81e714191f14683cbe1c49ffec:examples/boards/{B,C}/README.md`。
分段长 20/10/30 mm，锁定 `s1/s3`，只改 `s2`（`B-P-S2`、`B-N-S2` 为设计槽位），中心距 10 mil；
取值宽 3/4/5 mil、边距 5/6/7 mil，原限宽 5–6 mil、边距 5–7 mil、总宽 ≤381000 nm，
差分目标 100 Ω、允许偏差 10%、最小改善率 30%。C-no-room 只把总宽上限改成 290000 nm。

阻抗、时延常量转录自 `f3d6a75835a7766b7b5c0a6251e30e21a820066a:examples/boards/B/reference.md`
求解前的公开 Q1 计算；逐项检查几何和各拒因后，从右端用界面反射系数与往返相移递推，
在 1191 点频带求最大反射，独立排序。不使用 C01 ABCD 或 O01/O02 的枚举、筛选或评分方法生成期望。
产品侧用分别构造的 `kind: synthetic` 标称快照运行实际 N04、C01、O01、O02；
用 V01 已有 5% 相对界限粗核对三个名义截面的 Q1 与 N04 差异，并非 G02 试验。

| 标称版或控制 | Q1 最坏偏差 | N04/O02 最坏偏差 | 产品结果 |
|---|---:|---:|---|
| B0，3/7 mil | 19.381146% | 19.895659%，`s2` | `CHANGE`；唯一首选 5/5 mil，总宽正好 381000 nm |
| Bwrong，4/6 mil | 6.757410% | 6.404448%，锁定外段 | `CHANGE`；原尺寸违规 `WIDTH_OUT_OF_RANGE:s2`，不可保留 |
| B1，5/5 mil | 6.757410% | 6.404448%，三段相同 | `KEEP`；无需枚举改动 |
| C-no-room | 同 B0 | 同 B0 | `INFEASIBLE`，九组全部有明确几何拒因，无推荐 |

B0 预测首选、单独构造的 B1 和 Bwrong 都得到 `67.809824%` 的计算改善；Bwrong 仍不符合工艺及首选尺寸。
这些只是离线标称复算，不是 R01 的 `PLAN_MISMATCH` 产物或实改证据。
C-no-room 的最小工艺总宽为 381000 nm；不是每个轴组合单独都会超过 290000 nm，
但不越总宽的 3/5 mil 仍违反线宽和中心距，不能拿它推荐。

补充的排序控制**只在测试内**用 4 mil 线宽下限，原 B02 5 mil 工艺不变。两项几何都可行，
最坏偏差并列；5/5 mil 的实际频带最大反射 `0.0660908` 小于 4/6 mil 的 `0.1410063`
（独立 Q1 反射递推为 `0.0698516`、`0.1442005`），故即使改动更大，也排第一。
再在这个控制上指定 `20 dB` 最小回损，4/6 mil 被明确以 `RETURN_LOSS_BELOW_MINIMUM` 淘汰，5/5 mil 仍可行。

本证据不覆盖 A/B/C 原生身份、材料与实铜可信度、逐段人工尺寸、实际工程独立重读，
也不覆盖 K05 整体、C 的缺厚/分支/开槽变体及报告图元联动。须另保留对应证据，不用此文件代填人工记录。
