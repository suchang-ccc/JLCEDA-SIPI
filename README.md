# JLCEDA-SIPI 高速差分通道仿真与优化助手

面向嘉立创 EDA 专业版的差分通道分析项目。目标是让硬件工程师找出局部阻抗突变，比较给定工艺和空间下的修改方案，再从实际改版的 PCB 重新提取并核对改善。

**当前阶段：M1 开发中。** 已有设计基线、合成缩颈样例、12 个截面输入和开发集参考检查。已在本地核对 7 个 `.eprj3` 文件夹工程中的 8 块 PCB，作为开发回归素材。工程文件盘点不是产品采集或仿真验收。自主二维场求解器、EDA 采集和产品 CLI 尚未完整交付，不能用于工程签核。

**输入约定：** 以 `.eprj3` 工程目录和明确选定的 PCB 为入口，通过专业版 CLI 只读采集；无编辑器时重放已导出的快照。旧 `.epro2` 包仅供核对转换，不要求用户重复转换或安装商业求解器。见[工程样本与测试分工](docs/REFERENCE_PROJECTS.md)。

参赛方向：工具生态赛道。#嘉立创EDA AI生态热身赛

## 开发协作

- [里程碑与分工](docs/ROADMAP.md)：首批并行任务、依赖图、负责人分工、可复制的派工提示词。
- [31 张任务卡](docs/TASKS.md) 和 [GitHub Issues](https://github.com/suchang-ccc/JLCEDA-SIPI/issues)：28 个核心任务、3 个扩展任务。认领前先读 [AGENTS.md](AGENTS.md)。
- [产品需求](docs/PRD.md)（[Word](docs/JLCEDA-SIPI-PRD.docx)）、[技术设计](docs/TDD.md)、[验收表](TARGET_ACCEPTANCE.md)、[报名文案](docs/项目目标简述.txt)。
- [早期调研](SIPI-调研与立项建议.md)仅供背景。当前主线是点对点差分通道；DDR、PI 和协议认证不计入首版验收。

## 当前可以运行的检查

在仓库根目录使用 Python 3.13、PowerShell 7.5+。前两条只读本地文件；第三条需要 GitHub CLI，列出未指派且前置卡已完成的候选任务。

```powershell
pwsh -NoProfile -File tests/check_design.ps1
python tools/dispatch.py --task N01
python tools/dispatch.py --github
```

第一条预期通过两种快照结构、八个反例、60 mm 合成几何、8/4 样本分组和候选数 3/0 检查。第二条输出 N01 的实施范围和验收要求。以上均不代表产品验收通过。

[快照契约](schemas/snapshot-v1.schema.json)配套[合成样例](examples/design/neck.snapshot.json)。[截面输入](benchmarks/sections-v1.csv)的开发集可按 [TDD 第 4.3 节](docs/TDD.md)用本地已授权 Cadence 环境做可选对照，适配器和商业程序不随本仓库分发。

## 交付约束

公开案例拟覆盖均匀线、缩颈改版及异常输入。保留模型假设和原始证据，不把局部分析当整链结论，不用候选预测代替实际改版。`examples/design/` 除合成的 `neck.snapshot.json` 外为本地参考区，克隆后没有真实工程属正常情况。公开自建板例另放 `examples/boards/`；私有板图、厂商模型、许可证和本地运行目录不纳入公开提交。
