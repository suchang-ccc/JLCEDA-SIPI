# B01 · 本机编辑器核查

2026-12-18，Windows，嘉立创专业版 **4.1.128.eafc08c8**。下列数值来自显式打开的原生 `.eprj3` 工程及已保存的 PCB 文档，不是生成器输出值、人工读数、独立环境结果或实物测量。人工填表见 [field-observation.md](field-observation.md)，仍为空白。

## 版图及叠层

PCB UUID `8549831a35e597f3`。走线原始坐标和线宽为 mil。两个端点的 X 从 `196.8503937` 到 `2559.0551181`，每腿约 **60.000 mm**，方向为 +X；P 的 Y 比 N 大 10 mil，P/N 中心距 0.254 mm。宽均为 5 mil，边距为 5 mil（0.127 mm）。

| 网名 | L1 直线图元 | 原始 Y（mil） | 宽（mil） |
|---|---|---:|---:|
| `TX_P` | `aaddcabf4ddb2e20` | 201.8503937 | 5 |
| `TX_N` | `b47df379c1f5d6b7` | 191.8503937 | 5 |

| 端点 | 网名 | 实例焊盘 ID | API 返回的中心（mil） |
|---|---|---|---|
| `J1.1` | `TX_P` | `adde17e6d6c14e1e311e8ffedef6a912` | (196.9, 201.9) |
| `J1.2` | `TX_N` | `adde17e6d6c14e1e21de2cf833c6a51f` | (196.9, 191.9) |
| `J2.1` | `TX_P` | `67204d8b80ee1e29311e8ffedef6a912` | (2559.1, 201.9) |
| `J2.2` | `TX_N` | `67204d8b80ee1e2921de2cf833c6a51f` | (2559.1, 191.9) |

实例焊盘均在 L1，API 返回矩形 `19.7 × 5.9 mil`、圆角 0；中心与尺寸字段量化至 0.1 mil。该分辨率解释了焊盘中心与走线原始端点的小数差异，不改变标称或验收容差。

| 自顶至底的模型相关层 | 编辑器厚度（`getStackup().unit = mil`） | 换算厚度（mm） | Dk |
|---|---:|---:|---:|
| 等效顶面涂层（层 5） | 0.8 | 0.02032 | 3.4 |
| L1 铜（层 1） | 1.4 | 0.03556 | 原始占位 0 |
| 基材（层 361，由 `zIndex` 确认介于 L1/L2） | 4 | 0.10160 | 3.4 |
| L2 铜（层 2） | 1.4 | 0.03556 | 原始占位 0 |

该叠层的材料和 Dk 属于项目指定的等效模型，不是厂商实测。这里的 `mil` 以安装版本 API 实际返回为准；没有用总板厚代替到下参考面的间距。

## 实铺、复开与校验

- 初始生成文件没有实铺缓存。新本地会话校验 PCB、网名、端点和叠层后，用 `rebuildAllCopperRegions` 生成 L2 `GND` 实铺，再调用 `save` 并确认 PCB 字节发生变化。父边框 ID `8ae04fdd0c579834` 对应落盘的 `POURED`，未把边框当作填充。
- 4.1.128 保存的实铺轮廓坐标按 **10 mil（0.254 mm）** 读，区别于走线和覆铜边框。外轮廓 X `[0.5635, 69.4365]`、Y `[0.5635, 9.4365]` mm，覆盖 X `[4, 66]`、Y `[4, 6]` mm。唯一热焊开口的保守边界在检查带外；四条热焊描边未用作覆盖证据。
- 公开副本保留原创索引、PCB 及内嵌封装/器件，加上已保存的编辑器实铺记录。原始编辑器保存件留在本地；不复制作者字段、会话或额外的显示缓存。发布副本严格 `format validate` 结果 0 错误、0 警告；单文件校验的 `META.board` 提示由同目录工程索引及实际打开结果核对。
- 在同机关闭制作会话后，用与发布文件字节相同的副本打开新会话，读到两条直线、四个端点及已保存的实铺。重铺、保存后，形状、实填标志与描边宽度与发布缓存相同（实铺图元的临时 ID 可重生）。只重铺副本，下方发布哈希未变。**这一过程不等于另一环境的独立复建。**

| 发布文件 | SHA-256 |
|---|---|
| `SIPI_A_Uniform.eprj3` | `8ed0ddafc647147b628c3b82e8b13821015c1e1b4fc43ce278a090562c404709` |
| `pcb/SIPI_A_Uniform.epcb2` | `7050016bff60bb08b6f359a6f0662d7b4e560a39bc9e5191611bca82b74d7937` |

## 复建

1. 整体复制 `SIPI_A_Uniform/` 到一个新的本地目录。独立复核者先从专业版读取并填人工表，之后再运行自动核查。不要在仓库发布源文件或其他工程上直接重铺。
2. 从仓库根运行以下 PowerShell 命令。将 `$b01CopyIndex` 设为刚复制的 `.eprj3` 完整路径；`open` 必须返回同一路径和新会话 ID。确认工程已加载再执行第二段；若返回 `notLoaded`，用该显式会话等它加载后重读，不要改用一个已有工程的会话。

   ```powershell
   $b01Index = (Resolve-Path -LiteralPath $b01CopyIndex).Path.Replace('\','/')
   $b01Session = (lceda-pro open --path $b01Index --headless true | Out-String) | ConvertFrom-Json
   if (-not $b01Session.ok -or $b01Session.value.path -ne $b01Index -or -not $b01Session.value.headless) {
       throw '未打开预期的 B01 本地副本'
   }
   ```

   ```powershell
   $b01Id = $b01Session.value.sessionId
   $b01Code = (Resolve-Path tests/fixtures/board_a/observe_editor.js).Path.Replace('\','/')
   $b01Read = @{projectPath=$b01Index} | ConvertTo-Json -Compress
   lceda-pro invoke --session $b01Id --timeout 25000 --code-file $b01Code --args $b01Read | Out-String
   # 只有顶层 ok=true 且 PCB/端点正确时，才执行下两行：
   $b01Rebuild = @{projectPath=$b01Index;rebuild=$true} | ConvertTo-Json -Compress
   lceda-pro invoke --session $b01Id --timeout 35000 --code-file $b01Code --args $b01Rebuild | Out-String
   # 保存后检查副本，再关闭这个新建的无界面会话。
   lceda-pro session close --session $b01Id --destroy true | Out-String
   ```

3. 只验证已发布文件，可运行 `python tests/fixtures/board_a/check_project.py examples/boards/A/SIPI_A_Uniform`；不动工程。对照同版编辑器重铺后的副本时加 `--rebuilt <已保存的副本目录>`。从头重建可运行 `generate_project.py` 指向一个**不存在**的 `SIPI_A_Uniform` 目录，再按上文用专业版加载、重铺并保存。`check_project.py <新的发布目录> --from-editor <刚保存的工程目录>` 生成脱敏副本，目标也须不存在。不能只看保存成功提示，要检查实际落盘的 `POURED`。
