# V03 #25：公开 A 拒收与 B/C 离线回放

这是独立的开发联调，**不是工程验收**。A 是 D02 已脱敏的只读投影，在这里只检查正确拒收；
B/C 是 B02 冻结设计生成的 `synthetic` 夹具，既不是原生工程，也不是现场重读。
A 的独立复建、人工尺寸与实铜可信度，B/C 的原生工程与独立重读，以及人工断网报告复核仍待完成。
不签署 G01–G06。解析 T1–T3 与独立候选穷举另见 [reference.md](reference.md)。

## 从固定输入复跑

在 V03 仓库根目录运行。`$jointPython` 指向已安装锁定依赖（含 `geometry`）及 K04/K05 的联合版
Python 3.13 解释器；`$fixtures` 是 B02 `c86719e0419b8c81e714191f14683cbe1c49ffec` 的
`examples/snapshots/B/generate.py` 生成目录；`$rawA` 是 D02
`8193831bde793c80b5f176837707344fd2bbd63a:examples/captures/A/raw.json`。
`$newOut` 须是父目录已存在的全新目录，且不能在输入目录内。

```powershell
# 若尚未生成 B/C 夹具，$b02Root 为上述 B02 版本的本地目录，$fixtures 须尚不存在：
& $jointPython -I -B -X utf8 (Join-Path $b02Root 'examples/snapshots/B/generate.py') $fixtures
# 若已有固定生成目录，直接运行：
& $jointPython -I -B -X utf8 docs/evidence/boards/replay.py --fixtures $fixtures --raw-a $rawA --out $newOut
```

其他平台用同一解释器和相同参数直接调用脚本。入口不运行 Git，不寻找别的 checkout，
不调用 `capture` 或启动编辑器。缺输入、字节不符、未安装联合版、目录冲突或证据校验未通过时返回非零；
如果已开始运行，保留失败目录，另用新目录复跑。

| 固定数据 | SHA-256 |
|---|---|
| A `raw.json` | `b27aba4d79a3ee83056a1f2cf493f435e27368b7bfa8eaf8b5ee1bc317178aba` |
| B02 `fixture-inputs.json`（再校验其 22 个文件） | `6880c78230eecc1e3ed11109d31d950c8e591961f4c1fe3dfe37321257386cbf` |
| K02 `examples/contracts/setup.v1.json` | `b42bfb046b78814ab3aece7a35ef8bb110e885af332ab2275e3c08e8cc780864` |
| K02 `examples/contracts/mesh-policy.v1.json` | `9cd04abd236b017e2dc38a6b8f29d03e2558034d71ef54e81350d5448dbec457` |

本轮联合开发版：主线 `be3e383d949973826d2bdf69bf81a6187d8500ed`，
联合产品树 `907c440201f483ad8c9c61c1f0b2b3820b94e9` 含 D04 `9acebcb2f4ee2892fd2f8352d6deb30c8eec478b`、
K05 `43738bca8be4b089243c12b12664354e24538bfb`（叠 K04）和 R01 `63a082d45ac91c792963d5d65837c0d4119ad26e`。
这不是已合并的 B02/K05 或 Q01 发布环境。

## 应看到的结果

B1 健康例先跑。B0、Bwrong、C-no-room 各自重新从冻结的 `raw.json` 归一化；
C-no-room 的 `raw.json` 与 B0 字节相同，只有总宽上限变成 290000 nm。
两条腿分别以 J1→J2 定向；每腿三段为 20/10/30 mm，`s1/s3` 锁定，`s2` 关联 `B-P-S2`、`B-N-S2`。
B/C 的标称线宽和边距以 m 原值对照冻结 nm 尺寸，不先四舍五入。
B 的宽/边距网格共九组，线宽下限 127000 nm，固定 254000 nm 中心距，总宽上限 381000 nm。
A 单独使用 GND、零附加余量和 X 4–66 mm / Y 4–6 mm 的检查矩形，不用 B02 的涂层补参。

| 案例 | 结果及证据指向 |
|---|---|
| B1 | 5/5 mil，`KEEP`，不搜索改动 |
| B0 | 3/7 mil，最坏点 `s2`；`CHANGE` 的唯一首选为 5/5 mil，预测报告链接两腿原图元 |
| Bwrong | 4/6 mil，`WIDTH_OUT_OF_RANGE:s2`；虽有近似同样的最坏阻抗偏差改善，不能保留，不符合 B0 首选 |
| C-no-room | `INFEASIBLE`，CLI 正常退出；九组有明确拒因、无未知项，不给越界建议 |
| A | 两条阻断 `UNKNOWN_PLANE`，段投影和声明矩形分别指至 `/pours/0/fill_status`；不出成功快照、曲线或优化结论 |
| C-missing-thickness | `MISSING_THICKNESS`，`/layers/1/thickness`（D1） |
| C-t-branch | `BRANCH`，`/lines/0` 含分支图元 `C-P-T1` 与原 P 腿相邻段 |
| C-plane-slot | 两条 `PLANE_GAP`，`/pours/0/fills` 均指向 `B-SYNTHETIC-L2-FILL`；声明矩形关联全部六条线，局部 `s2` 只关联其两腿，不得混入其他图元 |

B0、Bwrong 和 C-no-room 的九组候选逐一重算工艺范围、`2w+g` 总宽和 `w+g` 固定中心距，
核对每个尺寸的完整拒因。不以总数代替逐项核对：C-no-room 仅 3/5 mil 不超总宽，
但该项仍违反线宽下限及固定中心距。

B1/Bwrong 另各跑一次真实 K05 `compare`：都必须返回 4／`INCOMPARABLE`／`LIVE_CAPTURE_REQUIRED`，
不生产实改 `diff.json`。因此 Bwrong 的尺寸风险由固定设计和独立离线尺寸明确，但本轮没有
R01 实改 `PLAN_MISMATCH` 或实际改版改善率。

K03 `load_run` 校验清单和父运行身份；有效清单本身不能证明内容来自本次路径。回放另外检查：

- `snapshot.json` 的冻结叠层和涂层来源、每段截面的完整几何/材料、Mesh、收敛版本和计算所得的截面键及文件路径。
- [独立波传播](waves.py)用核过的逐段阻抗及单程时延复核 1191 点的复数 SDD11/21、等阻端接的电压传输及反射。
  从原始复数重算 dB 和首选最大反射，从各段阻抗重算最坏偏差；所有 CSV 列逐值绑定 `response.json`。
- 用相同 C02/C03 重新计算时域网格、TDR 曲线/窗口和眼图轨迹/汇总，验证编排一致性，不作为独立时域算法。
  另由各段长度和时延重算总飞行时间并核对眼图参考；由反射比重算 TDR 阻抗。眼图包含 `0` 和 `1 UI`，
  `eye_samples_per_ui` 为间隔数，`eye_phase_points` 多一个端点。
- 解析 HTML 确认三段两腿链接的 SVG 目标、标题、父组和走线方向。失败报告嵌入本次原始失败运行，不得带成功板图或曲线；
  每条阻断诊断的 `diagnostics.json#/items/<索引>` 必须只出现一次，与原因码、字段和图元在同一行。
  这些是静态检查，不替代人工点击或断网复核。

## 查证与默认测试

`replay-index.json` 最后写入。`runs` 的键是相对输出根的目录，每目录可读 `manifest.json`；
`cases` 列段/图元、尺寸（nm）、阻抗（Ω）、偏差（比例）、单程飞行时间（s）及曲线点数，或列本次阻断字段及图元。
`offline_improvement_frac` 中三项均为计算值：B0 预测、独立生成的 B1、独立生成的 Bwrong。
预测与 B1 按 `(B0 最坏偏差 - 本项最坏偏差) / B0 最坏偏差` 重算并要求 ≥30%；
Bwrong 的同幅改善不能覆盖其尺寸不合规。输入副本与各运行原始文件仅在输出目录，不提交。

2026-12-20 的 Windows / Python 3.13.15 联合开发回放完成 8 例、22 次 CLI：
12 次退出 `0`，4 次归一化正确阻断并退出 `2`，4 次失败报告退出 `3`，
2 次离线比较正确拒绝并退出 `4`。B0 的最坏偏差 `19.895659%`；
首选预测、独立 B1 和独立 Bwrong 各为 `6.404448%`，相对 B0 都改善 `67.809824%`。
B0 / B1 / Bwrong 从原始复数重算的最大 `|SDD11|` 分别为 `0.2426978 / 0.0660908 / 0.1410063`。
四个可算例的分析与计划均为每 UI 128 个间隔、129 个相位点；各有 2757 个 TDR 点。
所有源输入字节前后一致；没有执行 G06 的全新环境和双重复正式复现。

本树默认 pytest 不需要上述联合版或外部夹具，不跳过或伪造 CLI 成功。它只验证预检及证据判据，
覆盖输入防覆盖、字节篡改、误报候选、错误字段/图元和失败运行混入旧曲线等反例。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m pytest -q tests/integration/test_boards.py tests/reference/test_channels.py tests/reference/test_exhaustive.py
pwsh -NoProfile -File tests/check_design.ps1
python -B tools/dispatch.py
git diff --check
```

专项 40 项通过（回放判据 29 项、解析/穷举对照 11 项）；两项基线正常退出。
除了拒因串位、采样不足和亚 nm 偏移反例，默认回归还重建有效 K03 清单，
验证新清单不能让跨案例全套曲线、首选版混入其他 TDR/眼图、物理叠层/网格/截面键错绑或 CSV 列错值通过。
还拒绝 SVG 目标互换、失败报告夹带旧图或曲线，以及开槽诊断混入无关图元。
即使外层清单有效且整矩形行仍含相同错误码、字段和图元，遗漏或重复局部 `s2` 诊断行仍会被拒绝。
基线解释器缺联合 CLI 时脚本明确拒绝，使用 `-O` 或传入已存在目录也不能绕过检查。

## G05 开发对照：D01 内存测试替身

[g05_compare.py](g05_compare.py) 是另一条显式入口，不替代上面 8 例 / 22 次调用的回放，
也不放宽两次离线 `LIVE_CAPTURE_REQUIRED` 的拒绝条件。它只接受 B02 固定索引及其中 B0、Bwrong、
B1、补参的准确字节，以及同一 V03 源目录中上表固定的 Setup 和 Mesh。运行前还核对原始
`kind: synthetic`、板身份、修订、P/N 有向选择和 B02 工艺限制。无需 A、Git 或其他 checkout；
V03 源归档和按上文方法生成的 B02 夹具均可从任意目录显式指定。联合解释器缺 K04/K05/R01 或 `geometry`
额外依赖时返回 1，不输出成功摘要。

```powershell
& $jointPython -I -B -X utf8 docs/evidence/boards/g05_compare.py --fixtures $fixtures
```

仅在 CLI 调用的 D01 发现和读取处使用 `V03-G05-D01-IN-MEMORY-TEST-DOUBLE`。每版都有不同的
替身修订和内容摘要，版间物理板身份相同；不生成原生文件、不访问编辑器、不启动子进程。
归一化、求解、优化、复验、报告和清单校验走真实产品代码。产品为验证正控会生成采集形态的文件；
它们和测试 HTML 都只在自动清理的临时目录中，不是现场数据，也不作为交付物保存。
成功只输出一行 JSON（含固定输入的摘要、各控制的退出码、模型偏差和诊断码/路径）；
无时间戳、绝对路径、随机运行 ID 或采集形态的原件。不提供写出测试运行或处理自定义工程的选项。

| 对照 | 预期比较结果 |
|---|---|
| B0 3/7 mil | `s2` 是原版最坏段；冻结工艺下唯一首选 5/5 mil，角色仍是 B0 方案预测 |
| Bwrong 4/6 mil | 退出 0 / `PLAN_MISMATCH`：两个诊断分别指向 `s2` 宽度和边间距，并关联 `B-P-S2` 与 `B-N-S2`；宽 4 mil 违反 5 mil 下限 |
| B1 5/5 mil | 退出 0 / `COMPARABLE`：尺寸与首选一致，但证据仍指向独立的 B1 替身路径 |
| B1 只改 PRBS7 种子 127 → 37 | 退出 4 / `INCOMPARABLE` / `SETUP_CHANGED`，指向 `/after/setup`；失败报告无改善率或旧曲线 |
| B1 分析却传 Bwrong 的采集父 | 退出 3 / `FAILED` / `INVALID_PARENT_RUN`，指向 `/actual-capture`；无 Diff、改善率或旧曲线 |

两组可比对照都重新读取各角色的逐段截面值，并按原始值重算最坏偏差与改善率。逐个核对
采集→分析→比较角色的精确父引用，区分 B0、B0 预测和 Bwrong/B1；比较报告的三行身份、指标和字段指针
不能串位，即便分值完全一样。Bwrong 的曲线必须来自其自身分析，与预测不同；B1 的曲线恰与预测相同，
但其快照修订和父链不同。H01 静态检验还检查错改两条诊断对 `s2` 两腿的链接和两类失败报告。
以上是模型回归，不证明编辑器中的真实改版、现场重读、实际工艺或硬件测量，不计正式 G05。

有联合版时显式跑本入口。默认 pytest 继续只测证据判据，不跳过、不伪造联合 CLI 的成功；
另覆盖固定输入和依赖预检、错版来源、尺寸错漏、报告角色串位、拒绝时残留率及有效清单混入旧 Diff。

2026-12-20 的原测（V03 `2821610`）使用 Windows / Python 3.13.15，在联合树 `b8f27d580c107a8c4f8239ad9817236f81f741ec`
（主线 `cc16b80`，K05 `d9514f2` 含 K04 `b31c4d5`，R01 `63a082d`，B02 `c86719e`）执行。
开发对照共 16 次 CLI 调用：12 次退出 0，3 次退出 3（错版父与两个失败报告），1 次退出 4（激励改变）。
首选、Bwrong 与 B1 的模型改善均为 `67.809824%`，但只有预测首选和 B1 符合冻结工艺。
同机两次标准输出逐字节相同，此环境下 SHA-256 为
`8a860ed276b3c4b85c05f90a8247b94a49f6e2442caea789951e614a83fdf74e`。
原回放通过 8 例 / 22 次调用；原测默认专项为 47 项通过（36 项板例判据、11 项解析和穷举）。

独立复核发现：保留真实诊断和正确表格、只往两类失败 HTML 夹入旧改善率后，原验证器仍会接受
重新密封的 K03 清单。`515aedf` 收紧复验面板后，复审仍能在工况区块插入“实改改善率（比例）：1”；
面板外仅猜测数值形式不能证明没有额外结论。

现在按发布的 Diff 核对复验面板的状态、三行角色、每条区段匹配与证据指针；错版父没有 Diff，只能显示
未提供复验记录。两类固定失败页的无结果区块只允许对应的缺证正文；运行身份、版本、P/N 端点、诊断和
证据索引按本次 Run、Diff 与清单逐项校对。合法诊断中的数值不被过滤。具名反例覆盖有效清单夹带的旧率
（包括整数 `1`）、原缺证正文被替换、无 Diff 的旧表，以及身份、证据或指针串位。
这是针对这两类固定报告的静态检查，不是通用 HTML 鉴真。

`515aedf` 的记录显示原回放仍为 8 例 / 22 次调用，两次无采集父的比较仍退出 4 /
`LIVE_CAPTURE_REQUIRED`。本修正未改动原回放入口。修后两组 HTML 变异探针均接受原样报告、拒绝
夹带结论的报告；专项 50 项通过，正常开发对照仍为 16 次调用，stdout SHA-256 与上文一致。
