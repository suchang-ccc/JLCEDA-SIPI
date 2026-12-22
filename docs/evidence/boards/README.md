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

### 同板身份与独立修订（显式对照）

```powershell
& $jointPython -I -B -X utf8 docs/evidence/boards/g05_compare.py --fixtures $fixtures --identity-controls
```

此入口只取固定 B0/B1 与同一组 Setup、Mesh、补参和工艺限制。`V03-G05-D01-IDENTITY-IN-MEMORY-TEST-DOUBLE`
独立按 D01 的配方计算 `board_id`：对 `[工程 UUID, 相对 PCB 路径, PCB 文档 UUID]` 的紧凑
ASCII 转义 JSON 做 SHA-256。绝对工程目录、显示名和几何不参与板身份。D02 的 A 跨副本记录
仅证实该次复制的 `board_id` 及其相关投影摘要变化，不表明另一个副本能直接参与同板复验。

只在 D01 发现和读取边界使用替身，所有 `capture`、`analyze`、`optimize`、`compare` 仍走真实
K04/K05/R01 和清单验证。这里的 `revision` 和 PCB 文件哈希是由固定夹具派生的替身标记，不是 D01
解析的原生逻辑记录及文件字节。三种身份变化在相同 B1 几何和显示名下各只替换板身份三元组的一项，
刻意保持替身修订和 PCB 字节标记不变；复用旧修订标记、却使用 B1 投影也是用于隔离拒因的构造，
不表示现场 D01 会产生这些组合。整个运行不创建原生工程、不读编辑器、无子进程；采集形态的测试
中间产物仅在自动清理的临时目录。输出只含稳定 JSON 摘要，无板名、UUID、工程路径或运行 ID。

| B0 对照的实改角色输入 | 真实 CLI / R01 结果 |
|---|---|
| 三项身份不变；B1 修订、PCB 字节标记、投影和 RawBoard 均独立 | 退出 0，`COMPARABLE`，重算模型改善 `67.809824%` |
| 同一 B1 分别仅变工程 UUID、仅变相对 PCB 路径、仅变文档 UUID | 各退出 4，`INCOMPARABLE` / `BOARD_IDENTITY_CHANGED` |
| 同板 B1 使用 B0 的逻辑修订标记；另一个对照完全重复观察 B0 | 各退出 4，`INCOMPARABLE` / `ACTUAL_NOT_INDEPENDENT` |

五次拒绝都精确定位 `/after/capture`。R01 在正式 `reconcile` 中拒绝发布区段映射，`Diff.matches` 为空；
K05 可能已为比较角色预计算对齐键。每条分支使用独立采集和分析运行，
核对嵌入比较角色的真实分析父、分析的真实采集父及预测的原版父，不允许以错父早退代替身份拒收。
失败清单只保留诊断、比较记录和供检查的角色证据，不留改善率、最坏点、顶层成功快照或曲线。

2026-12-20，Windows / Python 3.13.15，联合产品树 `21d89fc79c8d279af15c753e8bfa1a07d2354fed`：
新入口 21 次 CLI 调用（16 次退出 0、5 次退出 4），同机两次 stdout 逐字节相同，SHA-256
`84fc5b9183e017f5da91eec0567f362f8767acfab4f05dbe7b6a91d5e12bc4ea`。
默认 G05 入口仍为 16 次调用，stdout 哈希不变；未修改原 8 例 / 22 调用的 `replay.py`。
本树独立的 `tests/integration/test_boards.py` 46 项通过，包括固定字节及联合依赖预检、D01 配方
（含非 ASCII 路径转义）和替身证据单变量核对。仍没有真实新版工程的独立重读或现场签核；不计正式 G05。

## 三版焊盘中心来源：显式离线 TEST_DOUBLE

[pad_history.py](pad_history.py) 用真实 B02 检查器核对 B0 / Bwrong / B1 的三版来源。
本轮仅为开发对照，不改变上面的离线回放、G05 对照、验收表或 1 µm 预检门槛。
`$jointPython` 指向已安装锁定依赖及 `geometry` 的 Python 3.13；需含 K02 `182282b`（#61）、
D01 `84be10f`（#62）和 K04 `6821287` 的版本。`$bDir` 显式指向固定 B02 评审归档
`09976ad3a8eacce9ac98efb40d1ac6c327ff8bd4`（树 `6921dc1dd7653563b1887a26b17783b1f2770aa7`）的
`examples/boards/B`，使用归档原始字节（包括 LF 换行）。不要求安装 pytest 或 Git，也不查找其他工作树。

```powershell
& $jointPython -I -B -X utf8 docs/evidence/boards/pad_history.py --b-dir $bDir
```

执行前校验 B02 检查器、它调用的表预检脚本、冻结设计及空白模板的四个 SHA-256，
只在临时目录用确认过的文件副本。

| 文件 | SHA-256 |
|---|---|
| `check_capture_history.py` | `08ae30438df81df757ba4299ccb426a8afd9d1367200283cffcbb564ff2f3d8c` |
| `check_observations.py` | `d6f8fa9b7d38512940d548238a8a06b301509ab2b372880530c8b604683eb7d5` |
| `design.v1.json` | `fddd1aeb8a33001f6e8d60f748479397fab101c9290585fc047ed398a863e56c` |
| `manual-observation.v1.csv` | `f21d6df5d501e6797c7437ccb86e9e5e27be3e89816a6701878d6e92e9530a89` |

夹具是 `V03-B02-PAD-HISTORY-TEST_DOUBLE`：
CSV、K04 采集协议形态归档和仅含两组器件实例绑定的极简二进制解析流；
没有索引、板框、原生路线或覆铜记录，不创建 `.eprj3`/`.epcb2`，不能当作可打开工程。
三个版本同板身份，独立保存字节和逻辑修订；K03 封存和重验各自清单，D01 在 B02 路径中重建候选中心，
K04 用真实离线归一化核对每版回流检查矩形和三个区段均因 `UNKNOWN_PLANE` 阻断。
手工项全为合成值，覆铜项明确缺证。全部中间文件自动清理；不调用编辑器、不读其他板，也不授权分析或验收。
每个子进程前后核对临时目录的字节和修改时间，整组结束后同样重查显式指定的四个固定文件。

三个输入独立构造。以合成 B0 的 `P_from` 为例：API `(196.9,201.9) mil` 对照表
`(5,5.127) mm`，两轴各偏 `+1260 nm`；保存实例 `(196.86,196.86) mil` 加局部焊盘
`(-0.005,+4.995) mil`，得到 `(196.855,201.855) mil`，对照表为 `(+117,+117) nm`。
因此 `saved_minus_api=(-1143,-1143)`。另外两版的保存放置和人工读数均有区别；
包括 `-634.9746 nm`、`+1139.99999 nm` 和规范 `+0`。按 `1 mil = 25400 nm`
精确复算每版 `P_from, P_to, N_from, N_to` 的三种有向差值、不舍入，逐轴核对全部 12 行。
只有三版全部绑定且显式请求才有 12 行；已绑定的合成超差并不变成通过，B02 仍退出 2。

默认、带绑定但未请求显示、换版原件、原件库字节变化、格内改写候选、改表、错误清单 pin 或缺少一版附证时，
检查 B02 不输出任何差值。格内反例先通过 K02 关联检查，不能以格式错误代替 D01 原件重算的拒绝。
初版九个对照不变，另在同一轮用 K03 为以下拒绝变体生成新清单并重放真实 K04：

| 新对照 | 必须保留的阻断；stdout 均为空 |
|---|---|
| `incomplete-route-resealed` | B1 少 `P_s3`，两腿 `s2` 实际 4 mil、表仍为 5 mil。K04 报未连接、悬空、断连和未配对；单独原件重验可绑定，但 B02 报 `CAPTURE_ROUTE_SHAPE_MISMATCH`，不得输出三版差值 |
| `six-line-wrong-width` | B1 保留六线，只把两腿 `s2` 改为 4 mil；必须分别报 `P_s2_width` 与 `N_s2_width` 的 `CAPTURE_WIDTH_MISMATCH`、`s2_gap` 的 `CAPTURE_GAP_MISMATCH` |
| `off-grid-missing-witness` | B1 用事先定义的非 0.1 mil 投影、独立矩形及精确对应的表，未知铜仍阻断；不创建 B1 附证。来源模式报 `PAD_SOURCE_WITNESS_FILE_INVALID`，不得给出 `RAW_CORRESPONDENCE_ONLY` 提示 |
| `off-grid-legacy-notice` | 同一份非网格 B1 档走原入口；保留 B1 的 `RAW_CORRESPONDENCE_ONLY` 旧提示，但仍因未知铜及人工覆铜缺证退出 2 |

非网格对照不是该编辑器版本能产生此读数的声明，不从走线或设计标称反填。另用未改动的
旧 B02 `a85b579` 固定归档验证新判据能检出两处回归：旧头在五线档仍输出 12 行；缺 B1 附证时
虽然没有差值，却仍给出仅原始对应的提示。显式入口只接受上面的新 pin。

验证脚本成功只返回一行带 `TEST_DOUBLE` 标记的 JSON，记录各次子进程的退出码、差值行数及
12 行核对结果的 SHA-256；不回显路径、文件身份、原始坐标或本地诊断内容。
脚本自身退出 0 仅表示开发对照通过；失败退出 1，stdout 为空。首次固定输入 pin 拒绝保留原文，
运行期的 stderr 使用固定的 `阶段/类别 [场景]`（无场景时省略方括号）。例如：

| 阶段 | 如何读诊断 |
|---|---|
| `dependencies`、`fixture-manifest` | `missing-dependency` 表示所需导入不可用，核对上方联合安装；`fixture-manifest/io-failed` 表示构造仿档或读写归档时发生 I/O 错误 |
| `temp-create`、`temp-cleanup` | 区分未能创建临时目录与未能清理；主体及清理均失败时各报告一条。清理失败可能遗留仿档，不输出成功摘要 |
| `inventory-before`、`inventory-after` | 区分子进程前后库存的读写异常；`inventory-after/changed` 表示临时输入的字节或修改时间不一致 |
| `checker` | `start-failed` 表示启动所需文件或权限不可用；不能细分的系统错误为 `start-or-io-failed`；`timeout-45s` 表示达到原 45 秒时限，`decode-failed` 表示输出未通过严格 UTF-8 解码 |
| `result-check/mismatch` | 子进程退出码、差值行或固定诊断与预期不符；不回显收到的内容 |
| `external-input-recheck` | 临时目录成功清理后重查外部四项；`pin-rejected` 保留固定拒因，`changed` 表示外部固定文件的修改时间与首次读取不一致 |

无法细分的异常只有 `operation-failed` 类别。诊断不回显原异常、命令、子进程输出、输入值、
实际摘要或本机路径，也不自动重试。排查可在同锁定安装、同一原封 LF 归档下手工复跑
上方原命令。旧版一次只有通用提示的退出 1 无法据此归因；以下验证用具名替身注入故障，
不把替身结果作为历史或现场根因：

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m pytest -q tests/integration/test_boards.py -k pad_history
```

Windows / Python 3.13.15 下，上述独立归档连跑两次，摘要一致。每次 13 个 B02 子进程均退出 2；
仅 `explicit-deltas` 的 stdout 有 12 行（72 个值），其余十二次为空。全绑定仍报告 12 条 API 中心超差、
10 条候选超差（三版分别 3、3、4），并保留每版的 `UNKNOWN_PLANE` 与人工覆铜缺证。格内改写命中
`PAD_SOURCE_INSPECTION_FAILED` / `INVALID_PAD_CENTER_SOURCE`，换版与库字节改动命中
`PAD_SOURCE_PCB_BYTES_MISMATCH`；表和清单分别命中各自的 pin 拒绝码。
规范 LF 的 12 行 SHA-256 为 `c62faffa8e9156f2628d1ca5cf117a21c591f476006185c3eaf04af9490bbb35`。
单行摘要（带 LF）为 `82bfb2e2cb355eab32f2cb936f87e97db6c701d7d5c900a57b88757377cffe53`；
两次均为 `inputs_unchanged: true`，临时测试目录均已清理。
默认 pytest 的新增判据不用 B02 或联合包，能检出每个值的错号、错序/单位、丢精度、输出泄漏、
保存候选诊断缺报/多报/重复、只改字节或只改修改时间，以及旧头的两种部分披露。
阶段诊断补充 17 个替身故障用例；改动后用同一固定归档实际离线运行两次，仍与上面的
13 个对照和规范 LF 摘要一致。上文板例、解析和穷举专项命令共 86 项通过；两个设计基线命令正常退出。

## 三版 G01 逐段尺寸：独立离线 TEST_DOUBLE

[g01_history.py](g01_history.py) 单独复核 B02 的 G01 入口，不调用或改变上述焊盘和 G05 对照。
使用已安装 K04 和 `geometry` 的锁定 Python 3.13（`$jointPython`）；`$bDir` 指向固定 B02 归档的
`examples/boards/B`（`6dbcc69082a0ca02d3dc657605f6de0a133fdd90`，树 `def515f81b8bd429345c0bd67ac3c27de2aa6569`）。
仍校验上文原样的四个文件，新增 `check_g01_history.py` 原始字节（包括 LF）SHA-256：
`750d89843383a17244bbc14cee643bf73631444614a0cf1bbbba362a868a937d`。
工具仅执行经过校验的临时副本；运行不需要其他 checkout、Git、网络、原生 PCB 或编辑器。

```powershell
& $jointPython -I -B -X utf8 docs/evidence/boards/g01_history.py --b-dir $bDir
```

`V03-B02-G01-HISTORY-TEST_DOUBLE` 的临时 CSV、原始几何和预期分别设计，不用冻结文件、走线端点、
归一化快照或产品输出填入人工读数。K03 实际封存并重读独立归档；K04 用存档的选项重放归一化。
协议需要 `jlceda-cli` / `live` 字面值才可走 B02 检查路径，这些只出现在具名临时替身中，
不证明现场来源。工程、PCB 摘要及修订用分别生成的替身标记；不生成任何原件。
默认 PARTIAL 夹具保持实际回放的 `UNKNOWN_PLANE` 和人工覆铜行缺证；另用完全合成的多边形隔离验证
COMPLETE 协议分支，不把未知铜升格为已证明，也不替人确认覆铜。

逐项独立核对 33 行：三版各先 P/N 总长及段数，再按 TX→RX 对每段核 P 宽、N 宽和边到边间距。
按 `1 mm = 1000000 nm`、`1 mil = 25400 nm` 输出原始减人工的有向十进制值，不舍入。
例如，B0 P 总长差 `+100000 nm` 在限内，N 第一段宽差 `-10000.000001 nm` 超限，P 第二段
用 `2.99999999 mil` 的合成表读数得到 `+0.000254 nm`。Bwrong 原始两腿总长为 `59.9995 mm`，
P 表值 `60.0997 mm` 对冻结 `60 mm` 未超限，但对原始值得 `-100200 nm`，必须报 G01 超限。
`WITHIN_LIMIT` 只表示该项的 G01 差值在内，不放宽 1 µm 坐标预检、精确冻结宽/距或端口与图元约束。

| 对照 | 必须核对 |
|---|---|
| 三份有效归档与有效表读数 | 默认无 stdout；只有显式请求才完整显示。未知铜、人工缺证与所有数值超限保留，退出 2 |
| COMPLETE 三版合成协议 | 对应控制退出 0，仅提示归档对应待人工复核。仅改一个手工宽度差 1 nm，或仅让原始焊盘中心超出 1 µm，各仍退出 2，整组差值仅作诊断 |
| 无法确认身份或形状 | 错 pin、缺字段、零读数、错段数、错焊盘、交换两个已有图元、少线、两腿反向、改板身份、重复逻辑修订、人工坐标超预检，各保留特定拒因且无差值 |
| 原始几何或回放不可信 | 六线俱在但两腿中段错宽、宽正确但原始边距失配、PARTIAL/COMPLETE 选项不可重放、回流矩形太小、重封存的错诊断或只带未知铜附证，各无差值。变体用有效的新 K03 清单，不能以哈希坏了代替目标拒因 |
| COMPLETE 缺原始 L2 铜厚 | 缺值或零值都能真实重放且保留快照，仍必须因 `CAPTURE_REFERENCE_THICKNESS_REQUIRED` 退出 2，stdout 为空 |

每次子进程前后比对临时输入库存的字节和修改时间；清理临时目录后重验五个外部 pin 和修改时间。
成功仅返回一行稳定 JSON，包含具名标记、子进程退出码、差值行数与规范 LF 差值摘要。
失败退出 1，stdout 为空；stderr 给出固定阶段与原因，不回显子进程内容、异常文本、本机路径或自动重试。
默认 pytest 可独立核对判据和故障拒收，不需要联合安装。以上不是实板数据或 G01 签核。

对旧检查器 `323c1ca` 独立构造两组反例：B1 的 L2 原始铜厚分别为空、为零，合成手工表仍独立记录
`1.4 mil`。两份均用真实 K04 得到快照、用 K03 重封并重读为 COMPLETE，未改其他几何或工况。
旧头两次都错误退出 0 并输出 33 行，规范 LF 的 stdout SHA-256 均为
`755a567ccfd305fbfc3330f525a6c9845686961e541e117ceb254a494dac6c7b`。
这只复现离线回放就绪被误当成原始尺寸证据的缺陷，不证明铜厚或源板已实测；两份仿档均已清理。

此前以 Windows / Python 3.13.15 / K04 `4d486e6` 对 B02 `dcf49a0` 连跑两次，27 个子进程结果一致：
1 次退出 0、26 次退出 2，只有五个显式且完整绑定的对照各有 33 行；两种 L2 缺证及其余拒因均无输出。
差值组（规范 LF）SHA-256 为 `96b8219da6de49e87df8b23548fce7c472fc59dcdb34f6cf41f59bd3c9699aad`；
两份单行摘要一致，为 `09faf19c52fd80366c836a8146d92a52274643b0be825104df5fed2fcbdba44a`。
无临时证据残留。旧 `pad_history.py` 的 13 个对照和差值哈希不变；
上述板例、解析和穷举默认专项共 102 项通过，两个设计基线命令正常退出。

### 普通覆铜附证：显式诊断对照

同一 V03 源归档中保留 [g01_copper_fixture.py](g01_copper_fixture.py) 与 `pad_history.py`，
以与 `g01_history.py` 的固定 pin 一致的 B02 `examples/boards/B` 运行：

```powershell
& $jointPython -I -B -X utf8 docs/evidence/boards/g01_history.py --b-dir $bDir --copper-controls
```

此入口没有接受外部原件的参数。它只创建具名 `V03-B02-G01-COPPER-CONTROLS-TEST_DOUBLE` 临时 `.bin`，
每版只有 `DOCHEAD`、`META`、`POUR` 和 `POURED` 四条解析记录，没有工程索引、走线、焊盘或可打开的原生板。
三版手工表、路线和 33 项独立判据沿用上文，不从候选覆铜推导或回填。各版源字节、逻辑修订、投影摘要、
表和清单 pin 都独立；原始 `fills` 始终为空、`fill_status` 为 `unknown`。

用真实 K03 封存和重读、K04 重放归一化、K02 绑定以及 D01 从明确给出的 `.bin` 字节独立重提取。
候选区域同时含描边、有向 `ARC`、越过 float64 连续整数范围的 `9007199254740993` 及有符号 `-0.0`；
所有数值都只是解析探针，不表示物理坐标、铜或材料。变形附证重新封存为有效 K03 清单：
改弧、反绕向、交换子路径、原生整数换等值浮点及负零换正零均保持 K02 关联合法，却必须被 D01 拒绝。
附件或已选文档生效 `POURED` 原件只多写尾零 `1.500` 时不改变值或原生浮点类型，可以核对；
`1.500000000000000001` 虽可被浮点解码成 `1.5`，在附件与原件中都必须按原始字面值拒绝精度损失。

| 对照 | 预期 |
|---|---|
| 所有附件、归档与原件对应 | 默认 stdout 为空；显式请求的原样、附件等值尾零及原件等值尾零各有同一组 33 行。仍退出 2，保留三版 `CAPTURE_PARTIAL`、`UNKNOWN_PLANE` 及人工覆铜缺证 |
| 不授权或不齐全 | 未请求附证核对、只给两版路径、任一附证缺失、路径缺失、跨版错原件或 COMPLETE 与附件模式混用，均无差值 |
| 内容或身份不符 | K02 绑定不符、无 L2/GND 普通覆铜、非法附证、隐藏小数、变形令牌、换文档 UUID、改逻辑修订或重封错诊断，均须命中各自拒因而无差值 |

每个子进程使用原 45 秒时限、不重试；成功只输出一行含状态、行数和差值摘要的 JSON。
全部输入的字节和修改时间均前后核对，仿档在同一临时目录销毁。即使可重提取候选，
其坐标比例、方向、填充极性、新鲜度与覆盖均不能视为已确认；不得代签人工覆铜或正式 G01。

旧头 `d1d514d` 的实际漏报：仅把 B1 `.bin` 的 `strokeWidth` 从 `1.5` 改为
`1.500000000000000001`，重新绑定该源字节和清单，附件仍写 `1.5`。D01 的旧解析舍入了隐藏位，
让独立 K02 关联和 D01 比对均通过；B02 虽退出 2，却错误输出 33 项（规范 LF SHA-256
`96b8219da6de49e87df8b23548fce7c472fc59dcdb34f6cf41f59bd3c9699aad`）。仅给源数值增加等值尾零
的正控也退出 2 并输出相同 33 项，但这一组应当保留。所有仿档已清理，不能据此确认原件覆铜。

Windows / Python 3.13.15 / K04 `4d486e6` 用上方修复归档从临时目录各跑两次。旧 27 个
对照的单行摘要逐字不变，SHA-256 为 `09faf19c52fd80366c836a8146d92a52274643b0be825104df5fed2fcbdba44a`。
新入口的 23 个子进程全部退出 2；原样、附件等值尾零、原件等值尾零三个显式对照各有 33 行，
其余 stdout 为空。原件隐藏位命中 `G01_COPPER_SOURCE_PRECISION_LOSS`。
33 行 SHA-256 与旧入口相同，两份规范 LF 单行摘要一致，SHA-256 为
`d7e12a788b5e107d92767fc8f3d127938391e7e61599efad9e09613f73680db1`；无临时证据残留。
旧焊盘入口 13 个对照亦从同一归档复跑，摘要不变。板例、解析与穷举默认专项共 117 项通过，
两个设计基线正常退出。
