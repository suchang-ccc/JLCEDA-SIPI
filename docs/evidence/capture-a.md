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

### 来源及重复性

- 两份全新本机副本各连续读取两次。每份副本内两次 `RawBoard` 完全相等。跨副本逐字段比较，仅 `board_id` 和依赖它的 `input_sha256` 不同；不复写这两个字段。此处不能据此宣称独立环境验收。
- `capture.json` 记录两份源文件在未打开、稳定、两次读取后和关闭后的 SHA-256。加载时索引从 `8ed0ddaf…` 变为 `81f91425…`，PCB 一直是 `7050016b…`。稳定至关闭两者均未变化。`raw_file_sha256` 是投影文件字节摘要，不等于 `input_sha256` 或已保存的 PCB 逻辑修订 `revision`。
- `WRONG_BOARD` 和 `BOARD_CHANGED` 反例通过明确标注的替身替换 CLI 传输，调用实际 D01 校验；没有切换用户工程。离线测试还覆盖错误会话归属、回放中重算摘要但更换图元或平移走线、篡改保存源外缘和索引摘要、合法的新副本身份、错误缓存刻度、缺介质参数及 G01 数值边界。

## 独立读数回填后的对照

另一环境复核者应在看到这份自动投影前完成 B01 的手工记录；交接使用空白表，不用本文件预填。将获准的脱敏 CSV 放在本地，不上传原始人工表：

```powershell
uv run --locked --offline --no-sync python -I -B examples/captures/A/capture_a.py --manual out/review/manual-observation-v1.csv
```

按 ID 对照 `editor_observed`，不从 `design_nominal` 或 `raw_value` 补缺。长度以 mm 比较，原始坐标的带符号差单独按 `raw_unit` 换算。对各腿 RX−TX 的 X 差、以及各端 P−N 的 Y 差，成对原始坐标若得到零或负差，即使归一化栏方向正确也列为 `raw:` 方向冲突；显示坐标系不同须由人工说明原点、轴向及换算依据，不自动翻转或交换端口。逐腿长度绝对差 ≤0.10 mm，两线宽和边距绝对差分别 ≤0.01 mm；其他物理量列出差值供复核，不自行设置验收容差。检查带四个边界是指定检查区域，连续性必须由复核者另证。缺项 `INCOMPLETE`、冲突 `MISMATCH` 均退出 2；完整且未发现自动冲突也只到 `REVIEW_REQUIRED`。还需核对独立环境、实际图元选择、原点与方向、实铺和材料证据。当前 `manual_status=PENDING`、`plane_coverage=UNKNOWN`。
