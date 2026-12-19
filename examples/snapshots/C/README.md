# B02 · C 负例的合成输入

使用 [B/C 共用生成器和检查命令](../B/README.md)。本目录不提交冗长的生成文件，也不提交假成功快照。每项仅改变[已冻结 C 设计](../../boards/C/design.v1.json)的一项条件（除标识该变体的合成修订标签）。

| 输出目录 | 已生成的 RawBoard／Limits 变化 | 留给下游验证的预期 |
|---|---|---|
| `C-no-room` | `raw.json`、`selection.json` 与 B0 字节相同，仅 `limits.json` 的总宽上限为 290000 nm | 几何无合法项，应返回 `INFEASIBLE`，不以未知结果充当已淘汰 |
| `C-missing-thickness` | `raw.json` 的 D1 `thickness` 字段缺省，Dk 不变 | 指向所用 D1 的缺失厚度；整体证据不足，不产生成功 Snapshot |
| `C-t-branch` | P 腿 s1/s2 接点增加同网同层的合成原始图元 `C-P-T1` | 报分支、位置及图元；不能忽略分支后计算整条线 |
| `C-plane-slot` | `L2:GND` 的已知合成实铜轮廓携带 1 个洞，穿过 s2 检查带 | 报已知中断，不准用边框、未知缓存或无依据确认覆盖 |

除 C-no-room 的上限，所有 Limits、Selection 和 D04 选项沿用 B。C 缺参、分支和开槽仍是结构有效的 RawBoard；K02 接收不等同 D03/D04 可建模。联调时先运行 B 的健康例，再为每个 C 变体分别新建输出，保留本次诊断而非上一例成功报告。生成内容只用于公开离线开发，C 不代表原生工程、现场采集或 G01–G06 验收。
