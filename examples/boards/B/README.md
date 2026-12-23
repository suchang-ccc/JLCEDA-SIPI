# B02 · 缩颈、错误改版与修复 B

当前只冻结[公开设计和预期](design.v1.json)。没有 B 的嘉立创原生工程、独立测量或现场重新读取；这不是制造说明或 G01/G03/G04/G05/G06 的验收证据。B01 和 D04 的待审工作不因本设计解锁。

## 设计标称（不是实测）

按 B01 原创 A 的公开设计标称重新定义本例，不复制 A 的工程、原生文件或铺铜缓存。俯视板面，板框 70 × 10 mm，左下角为原点，+X 向右、+Y 向上。两腿均在 L1 且从左到右：P 为 `TX_P` / `J1.1 → J2.1`，Y = 5.127 mm；N 为 `TX_N` / `J1.2 → J2.2`，Y = 4.873 mm。各腿的 X 分点为 5、25、35、65 mm，依次得 `s1`（20 mm）、`s2`（10 mm）、`s3`（30 mm）。四端点为自建 0.500 mm × 0.150 mm 的 L1 SMD 矩形焊盘，焊盘过渡不计入模型。

自上至下为 L1 铜 0.03556 mm、D1 均匀介质 0.10160 mm、L2 参考铜 0.03556 mm；L1 铜顶同 Dk 等效涂层 0.02032 mm，Dk = 3.4，采用无损失配模型。0.10160 mm 是 L1 铜下表面至 L2 铜内表面的距离，不是板厚。L2 `GND` 的设计边框为 X = [0.5, 69.5] mm、Y = [0.5, 9.5] mm，GND 焊盘位于 (2, 2) mm。必须以实际实铺核对 X = [4, 66] mm、Y = [4, 6] mm 的回流检查带，而不是仅核对边框。以上是本项目自定的均匀几何和等效材料，不代表生产叠层或某厂实测材料。

固定两腿中心距 **10 mil = 0.254 mm**，不得移动。外段 `s1/s3` 锁定，线宽和边距均为 5 mil。唯一可改段 `s2` 的 B0 缺陷设计 ID 为 `B02-NECK-S2`，对应设计图元 `B-P-S2`、`B-N-S2`；这些是设计槽位，不是声称已读取的现场图元 ID。现场实际 ID 应在表里逐腿对应，归一化的设计 `s2` 必须和当次实际选段核对，不按名字猜测。

| 修订 | `s2` 每腿线宽 | `s2` 边到边间距 | 用途 |
|---|---:|---:|---|
| B0 | 3 mil (0.07620 mm) | 7 mil (0.17780 mm) | 原版：故意缩颈、违反所声明的最小线宽 |
| Bwrong | 4 mil (0.10160 mm) | 6 mil (0.15240 mm) | 故意改错：仍不合工艺；条件相同且读取得到整链结果时，应识别 `PLAN_MISMATCH` |
| B1 | 5 mil (0.12700 mm) | 5 mil (0.12700 mm) | 唯一几何修复，需再独立重读并检验电气目标 |

搜索线宽 3/4/5 mil、边距 5/6/7 mil；线宽允许 5–6 mil、边距允许 5–7 mil、双线外缘总宽 ≤15 mil，等号合法。计算用 `1 mil = 25 400 nm`。固定中心距给出 `w + g = 10 mil`，两项均 ≥5 mil，因而只剩 `w = g = 5 mil`；`2w + g = 15 mil` 正好达到上限。这个结论只依赖几何和约束，不是阻抗或完整 DRC 的结论。

先声明电气判据：差分目标 100 Ω，允许最坏相对偏差 10%；预期 B0 的最坏偏差非零、超限，且已知 `s2` 是定位目标。预测和重新读取 B1 的最坏偏差各应较 B0 改善至少 30%。最坏偏差取同一建模范围内各段相对目标偏差的最大值；改善率为 `(原偏差 − 新偏差) / 原偏差`，原偏差为零不计算。当前没有任何产品输出、测量结果或独立参考值写入预期。若后来未达到，留存差异及失败证据，不改本次冻结值去迁就结果。

## 获准后如何留证

三版应当为**同一工程/PCB 身份、不同保存修订**，各自独立归档；不能拿三个板身份碰巧同名的工程作“同一改版”，也不能拿候选内存对象充当 B1。归档包括全部获准的原生源文件、源工程前后内容摘要、版本、独立人工读数及当次实际图元映射、现场只读取数和归一化记录。三版保持选板、端点方向、P/N、层、参考网络、叠层和工况一致，且不得改锁定段。另做端口反向和锁段改变的拒绝直接比较负例。所有报告留存本次条件及人工、预测、重读三路证据。

在获明确授权后的独立环境，打开相应修订并**先于自动提取**填写和留存[空白人工测量模板](manual-observation.v1.csv)的本地副本，每修订一份。原值有单位时分别写 `raw_value` / `raw_unit`；看不到的写原因，不抄设计标称或计算值。需要加计算摘要时另存一份副本，不回写原始人工表。逐腿总长、逐段宽和边间距的 G01 比对误差门槛分别为 0.10 mm、0.01 mm、0.01 mm；身份、层、序和图元映射要一致。填好的原表、个人信息、临时路径不得进公开仓库。尚未授权 B/C 的编辑器重建、实铺或源工程副本操作。

独立封存时保留坐标原值、单位、来源及实际读数分辨率（来源和分辨率记在本地证据定位指向的底稿）。0.1 mil 的步距为 0.00254 mm，仅有这种分辨率的显示或 API 读数不能保证核到 0.001 mm。不要补尾数、平均读数、挪动走线，或从线端点、设计标称、自动采集结果反填人工焊盘中心。来源不足时保留原始记录与不确定性，不能给几何通过结论。

## 本地人工表预检

[预检脚本](check_observations.py)仅需 Python 3.13 标准库。把下面三个参数换成填好的本地 CSV 副本路径，不要改仓库空表：

```powershell
python -I -B -X utf8 examples/boards/B/check_observations.py b --b0 "<B0.csv>" --wrong "<Bwrong.csv>" --b1 "<B1.csv>"
python -I -B -X utf8 examples/boards/B/test_observations.py -v
```

每份表保留原表头和全部 `item`，每项只出现一次，不插空行。使用 UTF-8（可含 BOM），每个记录独占一行，文件不超过 256 KiB。`editor_observed` 填 `observed` 时填原值和证据定位；填 `missing` 时只填原因，原值和单位留空。缺失的必要项仍阻止预检，不能用零、边框或设计值代填。证据定位可复用同一份本地底稿的匿名编号；报告只列固定字段、表角色、行号和原因码，不回显表值、路径、摘要或原因原文。

组合原值用半角分号分隔；ID 或匿名代号用英数及 `_.:-`，必要时在本地保留映射。一个有长度的字段只用一种 `mm` 或 `mil`，其他字段 `raw_unit` 留空；十进制小数用点，不用指数、千分号或非有限数。`x;y` 等是字段顺序，不是 CSV 列；带逗号的备注按 CSV 规则加引号。

| 原表项 | `raw_value` 填法 |
|---|---|
| `case_revision`、`stable_project_and_pcb_identity` | `案例标签;保存修订代号`、`稳定工程代号;稳定PCB代号`。独立归档 `local_archive_identity` 各填一个代号。`editor_version` 填版本（B 三版须相同），`time_and_environment` 在一行记本地时间和环境。 |
| `source_sha256_before_read` / `after_read` | 同一范围、同一归档算法下的 SHA-256 源摘要（64 个十六进制字符）；记录算法和源文件范围。前后须相同，三版保存修订、归档、源摘要须各自不同。 |
| `board_outline_and_axes`、`pad_size_xy` | `xmin;ymin;xmax;ymax;board-lower-left;right;up`、`x尺寸;y尺寸`。坐标按记录的板原点和方向表达。 |
| 两腿的网、焊盘、线段 | `*_net` 填网名；`*_pad_id` 为 `位号.引脚;现场ID`；`*_pad_center` 为 `x;y`；`*_primitive_id_and_endpoints` 为 `现场ID;起点x;起点y;终点x;终点y`，始终按 TX→RX；不得拿设计图元名冒充现场 ID。 |
| 两腿的宽度、锁定、边距、总长 | `*_width`、`*_gap` 填单个长度；`*_lock` 填 `locked` 或 `unlocked`；`*_length_and_segment_count` 填 `所选直通路径总长;段数`。 |
| 三层和材料 | `L1_layer_identity` 为 `L1;现场层ID`，L1 铜厚和等效涂层厚各填单个长度；`D1_thickness_and_end_surfaces` 为 `D1;现场层ID;L1-lower;L2-inner;厚度`；`D1_Dk_and_source` 为 `D1;Dk`；`L2_layer_identity_and_copper_thickness` 为 `L2;现场层ID;铜厚`。材料及等效涂层来源写证据列。 |
| L2 GND 和实铺检查带 | `L2_reference_net_and_ground_pad` 为 `GND;接地焊盘ID;x;y`；`L2_real_fill_ids_and_check_rectangle_coverage` 为 `continuous;实铺ID列表;xmin;ymin;xmax;ymax`，多个 ID 用 `\|` 分隔。C 开槽用 `interrupted`；实铺未知写 `missing` 和原因。 |

预检按冻结设计精确对照宽、边距及层厚；坐标/直线路径对齐容许 0.001 mm，总长对照容许 0.10 mm，不舍入跨过边界。它**不**比较现场提取与人工测量，因而未执行 G01 的逐段 0.01 mm 误差检查；模板也没有逐段层字段，实际图元所属层及其映射须人工核验。B0、Bwrong 符合各自的故意缺陷设计，也仍违反最小线宽；只有 B1 目标尺寸符合已声明的几何尺寸组合。即便得出 `REVIEW_REQUIRED`（退出码 0），材料出处、实铺、归档摘要真实性、同一电气工况和独立重读仍须复核。`PRECHECK_BLOCKED`（退出码 2）表示表有缺项或冲突，保留原证据并调查；没有自动合格、签字或发布状态。

## 本地三版采集记录对应检查

独立复核者在获准取数后，可将**三份人工表的本地副本**和各自保存的 **K04 `capture` 运行目录**交给 [对应检查脚本](check_capture_history.py)。它不会打开工程、调用编辑器或求解，也不适用于 C 或 `analyze`、候选、复验报告等其他运行目录。需要 Python 3.13、仓库锁定环境及 `geometry` 扩展；检查完整快照还须在**已安装 K04 离线重放入口**的环境运行。仅 B02 开发分支不提供该入口，可核对 raw，但退出 2。

```powershell
.\.venv\Scripts\python.exe -I -B -X utf8 examples/boards/B/check_capture_history.py --digest-scope pcb-bytes `
  --b0-form "<B0.csv>" --b0-capture "<B0-capture>" `
  --wrong-form "<Bwrong.csv>" --wrong-capture "<Bwrong-capture>" `
  --b1-form "<B1.csv>" --b1-capture "<B1-capture>"
.\.venv\Scripts\python.exe -I -B -X utf8 examples/boards/B/test_capture_history.py -v
```

上面的专项测试默认使用具名的重放替身。在本地 K04 联合环境中，将 `$k04Python` 指向其已安装产品的解释器，再显式运行真实归一化正反例：

```powershell
& $k04Python -I -B -X utf8 examples/boards/B/test_capture_history.py --k04 -v
```

`--k04` 必须能调用已安装的重放入口，不会静默跳过；它仅以临时合成采集档验证真实的离线代码，不读取编辑器或 PCB 源文件。

**摘要口径：** 此模式要求表副本的 `source_sha256_before_read` / `source_sha256_after_read` 是本次所选、稳定保存的 `pcb/*.epcb2` **单文件原件字节**的 SHA-256，与 K04 `capture.json` 两个 `board_sha256` 对应。不是 `.eprj3` 索引或项目归档摘要，也不是逻辑 `revision`、D01 投影 `input_sha256` 或 `raw.json` 的字节摘要。须从获准的独立记录取得，不从采集标记抄回表。若原记录采用整项目等其他口径，原表不可直接用于此模式；保留原表及原摘要，另存注明范围与出处的 PCB 摘要副本，两套均供人工复核。不改写原表或采集档案。

- 按 K03 验证清单、原始输入、K04 标记、源文件前后摘要和原始选择。三版须具有相同采集 `board_id`、PCB UUID、相对 PCB 路径、编辑器版本及有向 P/N，但运行、逻辑修订、PCB 字节及投影须各自独立。人工匿名代号不是这些运行身份。D01 的 `board_id` 绑定活动工程标识、PCB 相对路径和文档 UUID；即使是同名的独立副本，也可能产生不同身份，不能重写记录来通过。
- 用 D03 从原始焊盘铜和走线重建冻结 B 的水平三段路径，核对四端点 ID、中心、两腿各三个图元、网、实际 L1 层、端点次序和逐腿锁定。四个端点各须有一片无洞、沿坐标轴的矩形铜，才核其中心和 0.500 × 0.150 mm 尺寸；未知或非矩形铜不能用包络代替。API 中心和接触矩形铜的中心各自直接对照独立人工读数及冻结设计，两种采集中心也互比；线段端点同样直接对照人工读数及冻结设计。每个坐标轴使用同一 0.001 mm 上限（含等号），不把两次比对的余量相加。D03 验证线与焊盘铜接触，并不验证线端与焊盘中心共点；此工具不把接触当作中心一致，也不另设共点门槛。另对照实际 L1/D1/L2 层序和已读取的铜厚、介质厚度与 Dk。不同修订可重建 ID，线图元可反向存储。逐腿长度按原记录单位精确求和，差恰好为 0.10 mm 时不因浮点误差拒绝。逐段宽和边距必须对应冻结尺寸（例如 Bwrong 的 4/6 mil 不是 B1 的 5/5 mil），不用 G01 误差窗口放宽尺寸身份。输出只含固定角色、字段及原因码，不回显用户输入。
- 预检按存档数值的十进制表示换算，不先舍入至某个网格。原 `raw` 的焊盘中心、铜轮廓和线段端点、宽度须与 v1 解码后回写的十进制数值相等；允许等值小数、指数或键顺序变化，不要求字节规范化。若解码会丢掉有效数位（例如把越界值变成恰好等于上限），以 `CAPTURE_RAW_GEOMETRY_PRECISION_LOSS` 阻断，保留原档，不用回写值替换原值。
- `COMPLETE` 档须用已安装 K04 对 `raw` 和原 `inputs/overrides.json` 字节离线重放 D04；按 v1 单位往返后，必须与归档快照逐字段相等。即便重放一致，微带的有效信号层、下参考层和网络、信号铜厚、介质距离、Dk 和涂层厚仍须与人工表的冻结值一致。有明确出处且补对的值允许保留；不自动补值。K04 原选项须明确声明 `return_band_m`（板面坐标，单位 m），覆盖冻结的 X=[4, 66] mm、Y=[4, 6] mm 矩形；仅核对走线投影不够。重新封存清单、改标 `verified` 或附上其他版快照，都不能绕过。重放缺失、失败或仍判覆铜未知或开槽时均阻断；不拿替身补生产结果。
- 最高结果是 `REVIEW_REQUIRED`（0），只表示已保存记录相互对应。`CAPTURE_HISTORY_BLOCKED`（2）不允许分析、比较或签核；`PARTIAL` 或缺 K04 重放时，只有该版的 `raw` 对应检查无冲突才可带 `RAW_CORRESPONDENCE_ONLY`，仍退出 2。缺独立实铺观测同样阻断。K04 失败档的 `copper-witness.json` 可原样保留，只按清单核对字节，不解释或授信；其他额外附件不接收。

上述原命令不读 PCB 原件，也不能从可重算的本地摘要证明三次现场独立读取。K02 的填充多边形不带每个实铺区域 ID，不能从 `raw` 或附证自动确认人工表里的完整填充 ID；也不能用源记录中的覆盖结果代签。模板没有逐段层、有效铜和完整工况的独立结构化证据；还须人工复核层、材料、实铺、版间电气条件及源文件真实性，不能据此签 G01 或 G05。

### 显式核对 G01 的逐腿长度、逐段线宽和边距

[G01 对照入口](check_g01_history.py)单独检查三版的独立人工表副本与 K04 原始采集，不调用焊盘附证、不输出焊盘差值。使用已安装 K04 公共离线重放入口及 `geometry` 扩展的 Python 3.13。默认不读 PCB 原件；仅在下文显式指定三份原件时才只读核对。任何模式都不打开编辑器、不改写输入：

```powershell
& $k04Python -I -B -X utf8 examples/boards/B/check_g01_history.py --digest-scope pcb-bytes `
  --b0 "<B0.csv>" "<B0_FORM_SHA256>" "<B0-capture>" "<B0_MANIFEST_SHA256>" `
  --wrong "<Bwrong.csv>" "<Bwrong_FORM_SHA256>" "<Bwrong-capture>" "<Bwrong_MANIFEST_SHA256>" `
  --b1 "<B1.csv>" "<B1_FORM_SHA256>" "<B1-capture>" "<B1_MANIFEST_SHA256>"
```

每项只传一次。两个小写 SHA-256 分别来自独立封存的整份 **CSV 原字节**和 **K04 `manifest.json` 原字节**，不是现场表的 PCB 摘要，也不能用待检目录现场重算的值充当独立 pin。CSV 内两项源摘要仍按上文 `pcb-bytes` 口径，必须对应该版采集前后相同的 PCB 字节摘要。源文件、原始人工读数和出处分别留存；不能拿标称、线端、自动读取或候选回填人工字段。

默认 stdout 为空。仅在确需本地定位时加一次 `--show-g01-deltas-nm`：三版的 pins、人工必需读数、原始选择、层、逐腿图元和原始文件重放均可核对时，stdout 才一次性给出 33 行。先 B0、Bwrong、B1；每版先 P、N 的总长，再按 s1/s2/s3 各列 P 宽、N 宽、边距。每腿从原 `raw` 三条水平 LINE 的跨度精确求和；边距用原始法向中心距减两腿半宽。`mm`/`mil` 的原十进制值作精确有理数换算，`raw_minus_manual` 为原采集减人工的带符号 nm（含 `+0`）。逐腿闭区间限值是 100,000 nm，线宽/边距是 10,000 nm。例如 `G01_DELTA_NM B1 P_s2_width raw_minus_manual=+10000 limit_nm=10000 WITHIN_LIMIT`。`WITHIN_LIMIT` 仅表示该字段差值在 G01 限内；超限还在 stderr 对应字段报 `G01_DELTA_OVER_LIMIT`。两者均不替代逐轴 1 µm 预检或原始线宽/边距必须对应冻结修订的精确检查；人工宽距偏离冻结设计的原 `FROZEN_VALUE_CONFLICT` 仍阻断。

不可信或缺失的归档（例如 `G01_FORM_PIN_MISMATCH`、`G01_MANIFEST_PIN_MISMATCH`）、错版、错误段数、缺图元或精度丢失，都会以固定字段和原因码定位，并报 `G01_DELTAS_UNAVAILABLE`，不输出部分数值。归档程序版本必须与已安装的 K04 一致。两种运行状态均要求冻结的 L1/D1/L2 层序，顶面涂层可以是有来源的等效选项，或在三层上方独立采集的一行冻结介质；两者不能同时使用。不允许额外的层，也不接受用文字确认将候选覆铜当成有效铜。原采集必须有且仅接受精确匹配人工冻结尺寸的正 L2 铜厚；v1 快照不含此厚度，不能用成功重放填补。

`COMPLETE` 需要按原 raw/覆盖选项复算并匹配 v1 快照；有来源的 L1/D1 补参须由 K04 复算且有效值匹配冻结材料。仅含 `UNKNOWN_PLANE` 阻断、诊断与 K04 复算一致的 `PARTIAL`，在三版路径充分时仍可诊断差值，却仍退出 2。两种状态都须声明覆盖冻结回流检查带；`PARTIAL` 无快照来核对有效补参，不接受层补参，未提供原件时也不接受随档覆铜附件。独立覆铜确实标记 `missing`，或采集焊盘中心数值超差，也不因显示差值而放行。stderr 末行 `G01_HISTORY_BLOCKED`（2）或至多 `REVIEW_REQUIRED`（0），均不授权分析、实际比较或签核，不会回显路径、身份、摘要或来源文字。

如三版均是带 `copper-witness.json` 的 K04 `PARTIAL`，且**另已获准取得三版各自同次保存的 PCB 原件**，可在 G01 命令末尾加下列三项。每项恰好一次，不与 `COMPLETE` 或无附件的 `PARTIAL` 混用。此选项沿用 D01 的 4.1.128 普通覆铜缓存子集，不支持内电层 `LAYER_FILL`。

```powershell
--b0-copper-pcb "<B0.epcb2>" --wrong-copper-pcb "<Bwrong.epcb2>" --b1-copper-pcb "<B1.epcb2>"
```

先核查三份锁定的人工表、清单、原始路径和 K04 诊断重放，再用 K02 验附件格式、原始小数精度及绑定，且须有与冻结 L2/GND 对应的普通 `POURED`。铜模式要求已安装的 D01 公共 `verify_copper_source` 显式支持关键字 `require_exact_numbers`；旧接口以 `G01_COPPER_VERIFICATION_REQUIRED` 停止，不读取原件、不降级。三版均通过上述检查后，才只读归档目录外的本机普通原件（各最多 16 MiB；拒绝链接），核对独立锁定的 PCB 字节摘要，并用 `require_exact_numbers=True` 重提附证逐项核对。D01 严格检查所选 PCB 最后生效的 `POURED` 数值，不以别的文档、已删除或被覆盖的记录为准，不靠舍入掩盖丢位。缺依赖、跨版、篡改或任一版不可信都会使整组无差值；可从 `G01_COPPER_WITNESS_*`、`G01_COPPER_PCB_*`、`G01_COPPER_SOURCE_MISMATCH` 或 `G01_COPPER_SOURCE_PRECISION_LOSS` 定位。此模式不写入任何文件、不要求焊盘附证。核对成功只表示同次缓存附证对应，不能从轮廓、描边或缓存推断有效铜，仍保留 `UNKNOWN_PLANE`、缺证和退出 2，默认也不显示差值。

`.\.venv\Scripts\python.exe -I -B -X utf8 examples/boards/B/test_g01_history.py -v` 运行临时合成档矩阵；`& $k04Python -I -B -X utf8 examples/boards/B/test_g01_history.py --k04 -v` 用相同夹具走真实 K04 离线重放与 K02/D01 铜附证核验；缺依赖会明确失败。铜附件测试的 `.bin` 是不可用于编辑器的协议替身，不含设计。两种模式都没有真实 B 板、现场读数或 G01 结论。

### 显式核查三版焊盘中心来源

仅在获准取得三版的**同次保存 PCB 原件**后运行。需要装有 K04 离线 `inspect_pads`、D01 保存来源验证及 K02 `pad-center-witness/1` 的环境；旧安装不会用附证代替原件核验。此模式只在原命令上增加每版一次 `--*-pad-source`，三版均须提供且不能重复：

```powershell
& $k04Python -I -B -X utf8 examples/boards/B/check_capture_history.py --digest-scope pcb-bytes `
  --b0-form "<B0.csv>" --b0-capture "<B0-capture>" `
  --wrong-form "<Bwrong.csv>" --wrong-capture "<Bwrong-capture>" `
  --b1-form "<B1.csv>" --b1-capture "<B1-capture>" `
  --b0-pad-source "<B0_FORM_SHA256>" "<B0_MANIFEST_SHA256>" "<B0.epcb2>" "<B0-pad-witness.json>" `
  --wrong-pad-source "<Bwrong_FORM_SHA256>" "<Bwrong_MANIFEST_SHA256>" "<Bwrong.epcb2>" "<Bwrong-pad-witness.json>" `
  --b1-pad-source "<B1_FORM_SHA256>" "<B1_MANIFEST_SHA256>" "<B1.epcb2>" "<B1-pad-witness.json>"
```

每组的前两个参数是独立封存记录中**表副本整个文件字节**（含 BOM 或 CRLF）与 **K04 `manifest.json` 整个文件字节**各自的小写 SHA-256，不是表内的 PCB 摘要；不从待检目录现算摘要作为自己的核查依据。封存后即使只改 CSV 编码、或重新封存了仍可被 K03 加载的采集目录，也不会通过旧 pin。后两个参数是显式的本地 PCB 原件与外置事后焊盘附证，分别不超过 16 MiB 和 64 KiB；CSV 不超过 256 KiB，不读取网络路径、链接或非普通文件。附证不放进 K04 capture 目录。只读校验后，K04 按清单 pin 重验采集档并从该版原件独立重算；B02 再以 K02 核对结果、预期附证与同一份 raw/标记。四端和三次保存修订都绑定成功，才有整组来源差异的意义。错版、跨档、缺源、未安装依赖或附证篡改均阻断，不接受仅凭散列、附件自述或设计值重建候选。

默认不输出任何差值。确需在本地排查时，可以加 `--show-pad-deltas-nm`：只有三版原件、清单、表和有向端口身份全部绑定，才一次性在 stdout 输出 12 行 `PAD_DELTA_NM`。先按 B0、Bwrong、B1 排列，每版依次 `P_from`、`P_to`、`N_from`、`N_to`。每行 `api_minus_manual=(X,Y) saved_minus_manual=(X,Y) saved_minus_api=(X,Y)`，均为带符号的精确十进制 nm（包括 `+0`），不输出原值、ID、路径或摘要。算术按 `1 mil = 25 400 nm` 且不舍入；既有逐轴 1 µm 上限含等号。API 和保存候选分别直接对照人工及冻结位置，候选还与 API 互比；候选超差报 `CAPTURE_SAVED_PAD_CENTER_MISMATCH`，原有 `CAPTURE_PAD_CENTER_MISMATCH` 不消除。

几何中心超差、实铺缺失或合法的 `UNKNOWN_PLANE` `PARTIAL` 档仍可在所选路径的图元、各版线宽及来源都核对完成后显示诊断差值，但依旧退出 2。缺图元、无法重建路径或没有整组可信来源时不输出任何差值行；`RAW_CORRESPONDENCE_ONLY` 只用于不传来源的旧命令。保存候选不能替代 API、人工读数或焊盘铜轮廓；4.1.128 的支持子集使用 0.1 mil API 网格，现有冻结 B 四端位置单靠该网格不能通过 1 µm 门槛。保留不确定性，不放宽冻结值或判据，也不把此模式当作现场重读、铜信任或验收。可用 `.\.venv\Scripts\python.exe -I -B -X utf8 examples/boards/B/test_pad_sources.py -q` 运行明确具名的合成接线测试；它不运行编辑器、不解析真实 PCB，也不替代 K04 联合复核。

来源与权限：本例几何、尺寸限制、预期和模板由本项目原创，仅继承 B01 A 已公开开发的名义尺度与端点约定，可随本项目公开开发资料分发。不含 A 原生工程内容、第三方库/模型、商业工具产物、私有数据或硬件结果；未来采集、分发原生工程或填写后的实测记录需另经维护者授权并脱敏。
