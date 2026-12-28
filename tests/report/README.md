# H01 中文离线报告

H01 / #23；基于 K02 `5521951` 与开发时 K03 堆叠版本 `5cbb9b4`。本卡使用仓库公开的、明确命名的合成夹具；数据只测试显示和追溯，不是物理解、实板验收或硬件测量。

```python
from jlceda_sipi.report import render
from jlceda_sipi.storage import load_run

run = load_run(input_run_dir, allow_incomplete=True)
html = render(run)  # str，调用方以 UTF-8 存入新路径
```

`render` 重查 K03 清单与传入记录的一致性；不在已发布运行中增添文件，不搜索其他成功运行或父目录，不重新计算物理结果。K05 应在新的发布目录写 HTML（例如用新的 K03 writer 的 `write_bytes`），将原运行设为显式父运行，不能写回已验证运行目录。已发布但失败的记录可渲染；缺失或被修改的清单/证据拒绝渲染。已校验的字节若不满足业务契约，给出带文件和字段的阻断诊断。

### 首版识别的证据

| 本次运行文件 | 读取方式 |
|---|---|
| `run.json`、`diagnostics.json` | 由 K03 校验，含范围、状态、最坏点、诊断及可选内嵌决策 |
| `snapshot.json`、`setup.json`、`limits.json` | K02 单个 v1 对象；快照有业务阻断时仅展示结构可读的几何与诊断 |
| `sections.json` 和单级 `sections/*.json` | 每个已提供的文件一个 K02 `SectionResult`；尚不接受未冻结的批量封装 |
| `response.json` | K02 `Response`，预览记录复数的实部/虚部和有限损耗；TDR 保留空值间隔，眼图只预览前八条 UI |
| `candidates.json`、`diff.json` | 单个 K02 `Decision`、`Diff`；候选与内嵌决策同时存在须一致 |
| `sdd.csv`、`tdr.csv`、`eye.csv` 等 | 清单登记的相对路径和 SHA-256；不尝试猜测尚未冻结的序列表头，图形读取 K02 `Response` |

未提供、未收敛、条件不一致、缺少关键曲线或输入不能给整链合格结论。按快照中的线宽、边距与有效叠层逐项比对 SI 截面输入，等截面允许复用；缺少对应截面、混入无关截面或工艺约束引用未知段 ID 时只展示证据。合成样本的 `in`、`out` 共用 `sections.json`，`neck` 对应 `sections/neck.json`。这只核对几何覆盖，不校验求解缓存键或替代 K04/K05 的段 ID 索引。

`KEEP`、`CHANGE` 和 `INFEASIBLE` 均须有本次约束；前两项还须有可定位的最坏点。记录的偏差、首选尺寸、锁定或中心距与本次限制矛盾、TDR 定位窗引用未知段时，报告只展示证据和诊断。这里只检查记录间能直接核对的矛盾，不重新枚举、求解或证明最优/无解。

图元定位覆盖快照内的中心线；未进入快照的图元显示 ID 和“未绘制”，不伪造坐标或标记近邻走线。不读父目录，也不独立验证 `Diff` 引用的三次运行；界面明确将身份和指标标成上游记录。K04/K05 须核对正式产物路径及序列化落盘格式，实板报告等后续集成。

### 离线复跑

```powershell
uv sync --offline --locked --python 3.13
uv run --offline --locked --no-sync python -m pytest -q tests/report
uv run --offline --locked --no-sync python tests/fixtures/report/build_synthetic_report.py out/h01-preview
uv run --offline --locked --no-sync python tests/fixtures/report/build_synthetic_report.py out/h01-failed --failure
```

两条合成命令均使用新目录，生成的 `report.html` 在其各自 `run/` 旁边。将文件复制到离线机器可单独浏览；点击最坏点的 `neck · 定位区段` 检查两腿，再点击 P、N 各图元确认只选中对应中心线。合成文本含刻意构造的 HTML 片段；应显示为普通文字。

### 可重复的离线浏览器探针

自动探针需要固定 Node 24 和系统 Chromium/Edge，不新增产品依赖。先用上面两条命令生成正常与失败报告，再让探针写入一个全新目录；`--browser` 可省略，自动查找常见安装位置，也可以用 `H01_BROWSER` 指定可执行文件。

```powershell
node tests/report/probe_offline_report.mjs `
  --normal out/h01-preview/report.html `
  --failed out/h01-failed/report.html `
  --out out/h01-browser-probe
```

探针直接在离线 headless 浏览器中打开本地 `file:` 页面，并通过真实鼠标事件点击 `neck · 定位区段`、P 与 N 图元。它核对 CSS 目标高亮、无外部请求或可执行资源、长中文和注入文本按文字显示、零反射/闭眼/失败状态、关键数字及其字段路径；同时生成正常/失败整页截图，以及点击后的 1280×720 视口截图。结果写入 `probe.json`，列出逐项断言、报告与截图摘要、浏览器协议版本及实际请求数，不复写报告或输入。

可用环境变量 `H01_BROWSER` 仅用于选择本机 Chromium/Edge。探针不需要编辑器、网络服务、真实 A/B/C、私板或留出答案；失败时非零退出，不把上一张成功截图当作本次结果。它只复现公开合成报告的显示与交互，仍不代替人工物理断网、桌面人工复核或正式 G01–G06 签核。

### 数字回溯示例（合成）

| 页面显示 | 本次运行相对路径与字段 | 单位／判据 | 应如何复核 |
|---|---|---|---|
| `neck` / `120.0 Ω` / `0.2` | `run.json#/worst_point` | Ω／无量纲比例；限值见 `limits.json#/max_impedance_rel_error` | 点击 P、N 图元；坐标追到 `snapshot.json#/segments/1/p`、`/n`（原始 mm，表中明确为 m） |
| `neck` 截面 | `sections/neck.json#/section` | 线宽、边距单位 m | 与 `snapshot.json#/segments/1` 的 `width_mm`、`gap_mm` 和快照叠层对照；不是外段的 `sections.json` |
| `120.0 Ω` / `5e-09 s/m` | `sections.json#/values/zdiff_ohm`、`/delay_s_per_m` | Ω／s/m；收敛条件与样本见 `/mesh`、`/levels` | 核对最细基准级，不使用未收敛记录的最终值 |
| SDD11 `[0.0, 0.0]`、无限回损 | `response.json#/frequency/sdd11/0`、`/frequency/return_loss_db/0`、`/frequency/infinite_return_loss/0` | 无量纲复数／dB；线性数值恰为零 | 查 `null` 与 `true`，不能用有限截断值替代 |
| TDR 候选 `neck`、`out` | `response.json#/tdr/windows/0` | 时间窗 s；非唯一定位 | 比较两个图元，查 `/tdr/impedance_ohm` 的 `null` 缺样 |
| 闭眼 `0.0 s` | `response.json#/eye/width_s`、`/eye/closed_reason` | s；电压阈值见 `/eye/threshold_v` | 保留零宽和原因，不据此宣称 BER |
| 方案 `0.5`、实改 `0.4000000000000001` | `diff.json#/predicted_improvement_frac`、`/actual_improvement_frac` | 无量纲比例；条件不可比时不显示改善率 | 方案和实改身份分开，核对 `PLAN_MISMATCH`，不是硬件测量 |
