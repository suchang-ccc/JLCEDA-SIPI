# K01 安装与烟雾检查

在 Python 3.13 和 uv 0.13.17 下，从干净克隆的根目录执行：

```powershell
uv sync --locked --python 3.13
uv run --locked --no-sync jlcsipi --help
uv run --locked --no-sync python -m jlceda_sipi --version
uv run --locked --no-sync jlcsipi analyze  # 预期退出码 2；没有分析结果
uv run --locked --no-sync python -m pytest -q tests/smoke
```

`uv.lock` 固定默认运行依赖和 `dev` 测试组。需要几何布尔运算时使用
`uv sync --locked --python 3.13 --extra geometry`，部署不需要 pytest 时加
`--no-dev`。首次同步需要 PyPI 或预先准备好的 uv 缓存；安装后的入口和测试不调用
编辑器、Cadence、网络或硬件。

CI 或本地可用 `uv lock --check` 校验锁文件，用 `uv build` 构建 sdist 和 wheel；
wheel 内包含根目录 `schemas/` 的只读资源。K01 仅验证工程骨架，不是 G06 产品验收。
