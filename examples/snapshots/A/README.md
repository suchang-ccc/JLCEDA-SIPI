# D04 · 公开 A 板尚不能生成完整快照

这里保存的是[阻断诊断](diagnostics.json)，不是可送入场求解器的 `snapshot.json`。输入为 D02 #50 的 [A 板公开只读投影](https://github.com/suchang-ccc/JLCEDA-SIPI/blob/9b98fb286e0747e64995231304d5a0004575fb29/examples/captures/A/raw.json)，来自 B01 #34 自建板例。`raw.json` 字节 SHA-256 为 `b27aba4d79a3ee83056a1f2cf493f435e27368b7bfa8eaf8b5ee1bc317178aba`，没有在 D04 中改写或补画铜区。

从仓库根运行。若本地没有 D02 提交对象，给最后一条命令追加 `--raw <该版本公开的 raw.json>`。核对脚本不下载文件、不启动编辑器。

```powershell
uv sync --locked --offline --python 3.13 --extra geometry
uv run --locked --offline --no-sync python -I -B -m pytest -q tests/geometry/test_planes.py
uv run --locked --offline --no-sync python -I -B examples/snapshots/A/check_capture.py
```

1. D03 识别一个从 TX 到 RX 的同层区段 `s1`，两腿各约 60 mm、宽和边距均为 0.127 mm。几何可配对不证明 L2 有连续参考铜。
2. `normalize` 检查两线铜宽形成的完整投影，并另查 B01 声明的 X 4–66、Y 4–6 mm 矩形。`return_margin_m=0` 仅指不再增大逐段横向余量；**矩形仍包含两端各多出的 1 mm**。两项都须在所需的相邻参考面上得到有效 GND 铜覆盖。
3. 本版实采有父覆铜 `8ae04fdd0c579834` 和五个区域标识，但没有已标定的有效铜多边形。`fill_status=unknown`、`fills=[]`，极性和缓存新鲜度未证实。两项检查均在 `/pours/0/fill_status` 返回 `UNKNOWN_PLANE`，可追溯到两条线和覆铜图元。它与**已知实际开槽**的 `PLANE_GAP` 不同。

复跑成功表示正确拒收，不能凭缓存外接框、描边、网络名或一条文字确认把未知改成 `verified`。需由 D01/K02 明确有效轮廓、开口、极性及新鲜度证据，完成独立复建和 D02 人工标定后，再用新的采集摘要单独复核正例。G01、实板电气表现和实际改版均未签核。
