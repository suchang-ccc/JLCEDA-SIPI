# V01 执行证据：2026-12-18

基线 `b7f6e72e18305599dbcd3d940baac16368bf0bec`，冻结矩阵 SHA-256
`a8ddb710206ba6fc0b945d8ee4a491b7f3697c06c849c12c8799db7feecc7968`。
开发参考 CSV SHA-256 `77424fb1ab9df2cb92d7757073c80f0d1a5be33cfeddb5276776b771c0ac522d`；
`sections` 的原始 JSON 可复算，并自带四级计算、环境与生成器摘要。

验证环境为 Windows、Python 3.13.15、PowerShell 7.7.0。`uv` 不在 PATH，下载未完成，未执行新的 `uv sync`；数值计算与 pytest 借用现有 K01 环境，NumPy 2.5.5、SciPy 1.18.1、pytest 9.2.0 与当前锁文件一致。下表的 `<锁定 Python>` 表示该环境的 Python，不是额外依赖。

| 执行命令 | 结果 |
|---|---|
| `python -B benchmarks/protocol/run_v01.py verify` | 退出 0；12 例的原始字节摘要、8/4 分组和 ID 相符。 |
| `python -B benchmarks/protocol/run_v01.py analytic` | 退出 0；PP1/PP2 分别为 `3.54167512752e-10` / `2.9513959396e-10 F/m`。T1 为 1191 点、SDD11 为零、拟合 600 ps；T2 为正 `1/11`、600 ps、平台 120 Ω（舍入）；T3 为周期 127 UI、保留 254 UI、中心高 1.00 V、宽 115 ps。 |
| `<锁定 Python> -B benchmarks/protocol/run_v01.py sections` | 退出 0；开发集 8 例全部通过参考内部质量检查。`--case M01` 另行重跑一致。 |
| `<锁定 Python> -B -m pytest -q tests/reference/oracles` | 16 通过；包括冻结字节变化（几何、分组、换行）、公开入口拒绝四个留出 ID、无效板间距与全零 PRBS7 种子，以及实际重算 8 例。 |
| `<锁定 Python> -B -m pytest -q` | 62 通过；`PYTHONPATH` 指向当前 V01 源码，安装态烟雾测试沿用 K01 已安装的未改动 CLI。 |
| `pwsh -NoProfile -File tests/check_design.ps1` | 退出 0；2 个合法结构、8 个拒绝变体、60 mm 合成路径、8/4 分组及候选计数。 |
| `python tools/dispatch.py` | 退出 0；离线依赖核对，V01 无前置。 |

8 例中，差分阻抗和奇模时延的最后两级参考网格变化最大为 **0.1910%**（S01 阻抗），远边界加倍变化最大为 **0.000395%**（M03 阻抗），自由节点相对残差最大约 **4.38×10⁻¹⁵**。四个均匀带状线的奇模时延与 `√3.4/c` 一致。串联介质的独立平行板解也与有限元能量内核一致。[开发集数值](sections-v1.dev-reference.csv)按 `Ω` 和 `ps/mm` 记录。

未跑：未确认商业输出分发许可，本次不调用 Cadence 或发布其结果；未生成或查看四个留出答案，等待负责人指定独立保管人；未执行产品 G02/G03、真实板或硬件验收。上述通过项只验证参考基准及现有本地回归。
