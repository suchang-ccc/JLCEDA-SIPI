# V01 独立基准协议 v1

本目录只提供验证参考。程序不导入 `jlceda_sipi`，不连接 EDA、网络、商业求解器或硬件。不得在产品运行时、缓存或候选筛选中查表回填参考值。

## 冻结输入与判据

[冻结清单](sections-v1.freeze.json)锁定 `benchmarks/sections-v1.csv` 的**原始字节**（UTF-8、LF；不做换行或字段归一化）及各类截面分组。基线为 `b7f6e72e18305599dbcd3d940baac16368bf0bec`，V01 未改动 CSV。

| 结构 | 开发集 | 留出集（只公开几何和 ID） |
|---|---|---|
| 微带 | M01–M04 | M05、M06 |
| 带状线 | S01–S04 | S05、S06 |

[容差文件](tolerances-v1.json)转录[验收表](../../TARGET_ACCEPTANCE.md)的 G02、T1–T3 及 N02/N04 对应判据，不修改原始门槛。截面逐项按 `abs(产品−参考)/abs(参考)` 计相对误差，最后两级网格变化以细级为分母。缺结果、非有限数、未收敛或参考来源不明都不能判通过。

## 复现

从仓库根目录运行。`verify` 和 `analytic` 只需 Python 3.13 标准库；不需要安装产品。

```powershell
python -B benchmarks/protocol/run_v01.py verify
python -B benchmarks/protocol/run_v01.py analytic
python -B benchmarks/protocol/run_v01.py analytic --case T1 --curves
python -B benchmarks/protocol/run_v01.py analytic --case T2 --curves
python -B benchmarks/protocol/run_v01.py analytic --case T3 --curves
```

`analytic` 默认给出摘要；加 `--curves` 后包含有单位的 `columns` 和 `rows`。输出为有限 JSON，带参考代码与容差的 SHA-256。可保存到本地 `out/`，不要提交生成的大曲线。T3 的 `rx_waveform` 包含启动保护周期，`retained` 指明哪两周期参与折叠。

```powershell
uv sync --locked --python 3.13
uv run --locked --no-sync python -B benchmarks/protocol/run_v01.py sections
uv run --locked --no-sync python -B benchmarks/protocol/run_v01.py sections --case M01
uv run --locked --no-sync python -B -m pytest -q tests/reference/oracles
```

`sections` 只接受 `split=dev` 的 ID，输出 `reference.zdiff_ohm`、`reference.odd_delay_ps_mm`、逐级节点数、奇模电容、残差、加密和远边界变化，以及 Python/NumPy/SciPy 版本与源码摘要。任一开发例未通过参考自身的质量检查则整次命令失败，不输出部分参考。`verify --matrix` 可检查冻结 CSV 的副本。

## 解析参考：不经产品的频域、时域和场求解路径

| 基准 | 独立方法及预期值 | 下游 |
|---|---|---|
| PP1、PP2 | 无边缘场，`C′ = ε0 W / Σ(di/εri)`。宽 1 mm；单层 100 µm、εr=4，得 `3.54167512752e-10 F/m`；串联 40 µm/εr=2 与 60 µm/εr=6，得 `2.9513959396e-10 F/m`。 | N02 |
| T1 | 无损匹配差分线，`SDD21 = exp(−j2πfτ)`、`SDD11 = 0`。0.1–12 GHz 含端点，每 10 MHz，1191 点。对解缠相位拟合得 600 ps；两端参考阻抗均为 100 Ω（差分）。 | C01 |
| T2 | 两端匹配各自线段，只反射一次。归一化 `Γ=(120−100)/(120+100)=1/11`；100 Ω 段往返 600 ps。基准选择全幅 62.5 ps 的线性发射沿，10%–90% 正好 50 ps。时间零点为发射半幅；800–1000 ps 窗已在反射后，平均 120 Ω。 | C02 |
| T3 | T1 的匹配线只造成 600 ps 平移，直接构造 ±0.5 V 接收波形；不复用 T1 扫频做 IFFT。PRBS7 全 1 种子、按 `b[k+7] = b[k+6] XOR b[k]` 发出，127 UI 周期。20 ps 全幅线性沿在 UI 边界居中，125 ps/UI、128 点/UI，丢一周期后取 254 UI。接收端对齐后从包络插值得到开口 `[5,120] ps`、宽 115 ps、中心高 1.00 V。 | C03 |

公式按 [TDD §4–5](../../docs/TDD.md) 的模型与符号推导；`c` 取精确值 299792458 m/s，`ε0` 固定为 CODATA 2022 中心值 `8.8541878188e-12 F/m`。这些用例检查算法，不代表实际 PCB 或协议的精度。

## 截面独立来源与分发

- [既有商业预检](../check_reference.py) 是本地 Cadence `bem2d`，只允许开发集。依据 TDD §4.3，`Zc`、`L`、`C` 需确认在 P/N 导体基，才可用 `u=(1,−1)/√2` 作奇模投影；`Td` 可能已在模态基，不投影、不按固定序号取值。应用 `Zdiff=2 Zodd`，时延从 `s/m` 乘 `10^9` 转为 `ps/mm`。本卡未得到商业输出的分发许可确认，未执行或打包商业求解器、适配器或原始结果。
- [公开开发集快照](sections-v1.dev-reference.csv)从本卡的 Q1 有限元独立生成。它只用现有锁定的 NumPy/SciPy 数值库，不新增项目依赖，不复制商业数据。该库的许可文件随各自发行包提供，本目录不再分发库本身。
- 几何与 TDD §4.3 对齐：边到边间距，两根有限厚度矩形铜，与参考面的距离取面到面。微带的铜间填充及涂层与基板同 Dk，涂层上为空气；带状线在上下理想接地之间为均匀介质。0.01524 mm 参考铜厚只在接地表面的背侧，理想 PEC 下不计入场区尺寸。非磁性、无耗、无色散，不含铜内感或真实高频损耗。
- [独立有限元](section_fem.py)在反对称面置零，仅解 P 半区（P 为 +1 V，镜像 N 为 −1 V）。用连续双线性节点形函数、精确局部刚度积分和电场能量提取奇模电容；远侧用接地截断并扩大边界复核。产品 TDD 则使用整截面、单元中心有限体积、两列导体激励、面电荷及外侧零通量。共享的是物理假设，不是几何代码、网格、组装或求解函数。
- 半区以 1 V 激励，`Codd = ε0 ∫半区 εr |∇V|² dA`；相同几何换真空得 `Codd0`。用 `Zdiff=2/(c √(Codd Codd0))` 和 `td=√(Codd/Codd0)/c`。带状线另对照解析 `√εr/c`。`td` 序列化为 `ps/mm`，区别于通道的单程时延 `ps`。
- 参考内部质量门槛：同一远边界的最后两级相对变化 ≤0.2%，远边界从 8 倍净空加到 16 倍的相对变化 ≤0.05%，各级自由节点相对残差 ≤10⁻⁹。8 倍下依次把局部区间细分 1、2、4 倍，最后保持细级加宽边界。记录的变化是数值稳定性检查，不是严格误差界，也不是产品验收阈值。

给 N03/N04 使用的公开值只有开发集；给 C01–C03 使用的参考为独立曲线与容差。给 V02 的四个留出样本按[独立保管流程](CUSTODY.md)处理；公开目录及测试中没有留出答案。参见[本次复现证据](EVIDENCE.md)。
