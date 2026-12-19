# B02 · 离线合成输入

本目录的输入由[独立提交冻结的公开 B 设计](../../boards/B/design.v1.json)和 [C 异常设计](../../boards/C/design.v1.json)生成。全部为 `kind: synthetic` 的 K02 RawBoard v1，不包含现场身份、编辑器版本、采集摘要、A 的板文件或重铺缓存。`known` 实铜轮廓是**明确构造的合成几何**，不是从编辑器读取的 L2。三版 B 使用同一合成板 ID 和不同修订；同一图元 ID 表示同一设计槽位，不是现场图元命名保证。Bwrong 工艺上故意不合法，不得当作合格修复。

从仓库根执行（已有本工作树的 Python 3.13 项目环境，无网络、编辑器、额外依赖或求解器）：

```powershell
$b02Inputs = Join-Path ([IO.Path]::GetTempPath()) ("sipi-b02-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe -I -B -X utf8 examples/snapshots/B/generate.py $b02Inputs
.\.venv\Scripts\python.exe -I -B -X utf8 examples/snapshots/B/test_generate.py -v
```

也可用已安装本项目的 Python 3.13 替换第一个命令项。输出目录的父目录须存在，目标目录本身必须不存在。生成前核对两份冻结设计的 SHA-256，并用 K02 检查各文档；目录和文件用排他创建，不删除或覆盖既有结果。`fixture-inputs.json` 最后写入，列出冻结提交、两份设计和输出文件的字节摘要；不带执行时间、现场路径或机器身份。它只是输入索引，不是 K03 的运行清单。若生成因磁盘或权限问题中断，保留失败现场并改用新路径重试。

输出含 `B0/`、`Bwrong/`、`B1/` 和 [四个 C 变体](../C/README.md)。每个目录有 `raw.json`、`selection.json` 和 `limits.json`；共享 `overrides.json` 包含 D04 所需的 GND 参考网、回流检查矩形（m）、零附加边距和显式同 Dk 等效涂层来源。无额外补参或覆铜确认。直接调用 D04 Python 接口时，将 JSON 的 `return_band_m` 数组转换为 `(xmin, ymin, xmax, ymax)` 元组；K04 CLI 的 JSON 读取会做此转换。

脚本**不生成 Snapshot、计算曲线、优化结果、复验 Diff 或原生工程**。专项测试只确认契约、几何、穷举尺寸、反向端口、锁段、错误版工艺、来源校验和不覆盖等夹具条件，未运行产品求解或比较。后续联调需对每一版独立从其 `raw.json` 归一化，固定同一 Setup 和模型，位置以 `s2` 及其 P/N 图元映射为准；不得以候选修改内存代替 B1 输入。实板、人工测量和独立现场读取仍待补齐，不能签 G01–G06。

另见[独立 Q1 设计对照](../../boards/B/reference.md)。参考脚本不参与输入生成或产品计算。
它说明了为什么 Bwrong 和 B1 的全链最坏偏差可能相同，而两者的工艺结论和尺寸复验必须不同。
