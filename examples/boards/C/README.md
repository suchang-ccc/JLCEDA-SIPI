# B02 · 无解与缺证 C

本目录只冻结[四个变体的设计与预期](design.v1.json)，都以 [B0](../B/design.v1.json) 为起点、分别改变一个条件。不含原生工程、编辑器采集、现场测量或验收结果。先跑健康例再逐一跑负例，每次新建运行目录，确认失败没有沿用成功报告。

| 变体 | 唯一改变 | 预期和所需证据 |
|---|---|---|
| `C-no-room` | 仅把同一 B0 的总宽上限收紧为 0.290 mm | `INFEASIBLE`；手算 `2×0.127 + 0.127 = 0.381 mm > 0.290 mm`，应说明约束冲突，不得推荐越界尺寸 |
| `C-missing-thickness` | D1 介质厚度缺失，不改铜厚或 Dk | `INSUFFICIENT`；指向 D1 的缺失厚度，不能用默认值或假快照掩盖。若编辑器不能保存缺参，以独立输入变体明确标注 |
| `C-t-branch` | 在 P 腿 `s1/s2` 接点 (25.000, 5.127) mm 增加一根 L1 直线至 (25.000, 6.500) mm | `INSUFFICIENT`；列出分支和真实图元的对应位置。不能以最短路径删除分支得到整链成功 |
| `C-plane-slot` | 在已知 L2 `GND` 实铜内开槽，X = [29.9, 30.1] mm、Y = [3.75, 6.25] mm，穿过 `s2` 的回流检查带 | `INSUFFICIENT`；槽是实铺轮廓内的洞，不是未知缓存，也不能由覆铜边框或人工确认当成连续平面 |

后续现场使用[公共空白模板](../B/manual-observation.v1.csv)核对继承的几何和工程身份，另填写 [C 专用空白模板](manual-observation.v1.csv)。独立记录所改条件、出处、实际诊断、图元与字段路径；缺参、分支或开槽不构造整链成功快照。无解例不是缺材料或读板失败，两类结果须分别报告。

## 本地预检与变体填法

沿用 [B 的原表填法和退出状态](../B/README.md#本地人工表预检)。仅改限制或使用独立缺参输入时直接复用 B0 表；若仍传 `--common`，其内容须与 `--b0` 逐字节相同。原生变体必须另传 `--common "<变体公共表.csv>"`。脚本不读取工程、诊断文件或证据列所指的文件。

```powershell
python -I -B -X utf8 examples/boards/B/check_observations.py c C-no-room --b0 "<B0.csv>" --detail "<C专用表计算摘要副本.csv>"
```

先独立填写并留存人工版，再取副本补本次独立重读或计算的摘要，不回写人工原表。预检所用的专用表须填 `case_variant`、`base_revision_and_source_digest`（`B0;B0源摘要`）、`changed_input_and_provenance`（见下表，证据列写实际出处）、`diagnostic_code_and_field_path` 和 `whole_path_model_blocked_or_supported`。其余只填当前变体适用项；非适用项保留 `item`，其余四格全空。

诊断行格式为 `业务分类;原因码;输入字段JSON指针`。在公开离线回放中，缺厚、分支和开槽的运行状态是 `PARTIAL`，**没有 `Decision`**；这三例的 `INSUFFICIENT` 是人工表里的业务分类，不是程序返回的决策。原因和位置取自本次结果，不照抄预期。

| 变体和来源声明 | 专用字段、结果分类 |
|---|---|
| `C-no-room`：`width-cap-only;limits-only` | `width_cap_for_no_room` 用 `mm` 记录实际输入上限，须精确为 0.290 mm，不换成近似 `mil`。`INFEASIBLE;TOTAL_WIDTH_EXCEEDED;/max_total_width_nm` 中，原因码来自候选淘汰，指针指向 `limits.json`，不是失败诊断。整链输入仍为 `supported`。 |
| `C-missing-thickness`：`remove-layer-thickness;native` 或 `remove-layer-thickness;independent-input` | 原生变体公共表 `D1_thickness_and_end_surfaces` 填 `missing` 和原因；独立输入变体的公共表仍是完整的 B0 源读数，专用表另记独立输入的缺项及出处。`dielectric_thickness_field_and_source` 为 `D1;/layers/<索引>/thickness;absent`。`INSUFFICIENT;MISSING_THICKNESS;指针` 必须指向同一字段；整链 `blocked`。 |
| `C-t-branch`：`add-t-branch;native` | `branch_primitive_id_net_layer_and_ends` 为 `新增线ID;网名;层名;接点x;接点y;末端x;末端y;宽`，`branch_junction_coordinates` 为 `x;y`，均标长度单位。公共表仍填主路线 3 段。记录 `INSUFFICIENT;BRANCH;/lines/<索引>` 和 `blocked`。该指针（如 `/lines/0`）可能指向相邻主线；须用 `primitive_ids` 核对分支及相邻图元。 |
| `C-plane-slot`：`add-hole-to-known-fill;native` | 公共表实铺覆盖填 `interrupted` 并留已知实铺来源。`slot_parent_fill_id_and_net` 为 `带洞的实铺ID;GND`，`slot_hole_bounds_and_check_rectangle` 为 `洞xmin;洞ymin;洞xmax;洞ymax;检查带xmin;检查带ymin;检查带xmax;检查带ymax`，标同一长度单位。记录 `INSUFFICIENT;PLANE_GAP;/pours/<索引>/fills` 和 `blocked`；未知覆铜不是已知开槽。 |

原生变体的公共表用各自 `C-…;保存修订代号`，同一板须有不同于 B0 的修订、归档和源摘要；图元 ID 可随独立修订重建，映射须对原始图元和实际层复核。还须核实摘要对应真实档案、确实只改了一项、D1 指针属于所用材料、洞属于有效实铜，且未沿用旧报告。

来源与权限：本项目基于原创 B0 声明的单变量边界例，可随本项目公开开发资料分发。没有复用 A 的板文件或缓存，也不含私板、第三方资产或商业模型；当前不授权编辑器重建、改板、重铺或发布原生工程。
