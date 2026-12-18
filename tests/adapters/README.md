# D01 只读采集交接

离线复跑（Python 3.13，JS 测试另需 Node.js）：

```powershell
python -m pytest -q tests/adapters
node --test tests/adapters/read.test.mjs
```

`conftest.py` 在临时目录构造空索引双板及同名封装；`test_capture.py` 用 K02 的合成样本与仿 `4.1.128` 传输夹具验证活动文档、原始图元、端点、保存状态和叠层。`read.test.mjs` 将固定脚本放进只提供读方法的合成编辑器。上述样本不是合法可打开的板例，不是现场证据。

## D02 / K04 调用约定

1. `from jlceda_sipi.adapters.jlceda import Session, capture, discover`。`discover(index)` 接收显式 `.eprj3` 路径或其单索引父目录，返回 `tuple[Board, ...]`。本地界面展示每项 `relative_path`、`document.uuid`、`document.title` 供用户明确选择，不能默认取第一项。不要序列化整个 `Board`，它持有本机索引路径。`index_sha256`、`file_sha256` 分别是索引及对应板文件的字节摘要，可前后重读另存；不覆盖其他源文件。
2. 用户已打开并保存选定 PCB、明确允许现场读取后，传 `capture(Session(session_id, chosen_board), selection)`；会话 ID 用字符串。`selection` 沿用 K02 的 `Selection`。只调用 `session list` 与 `invoke --session … --code-file … --args … --timeout …`，不自行创建会话、重试或持久化。错误抛出带 `.diagnostics` 的 `ContractError`。超时并不代表编辑器中脚本已停止。
3. `board_id` 为工程 UUID、板相对路径和文档 UUID 的复合摘要；`revision` 是最后有效 PCB 状态（按类型和 ID 排序，不含头部账户/时间）的摘要。`input_sha256` 是原始投影（不含此字段本身）的规范 JSON 摘要；数组先按图元 ID 排序，层序和 P/N 方向不重排。它们都不能替代源文件字节哈希。

## 4.1.128 读法与限制

连续两份活动源只允许首条 PCB `DOCHEAD` 的 `client`、`version`、`updateTime` 变化；文档标识、其余字段或其余记录变化都会停止采集。活动源和磁盘的比较仅在实测的 `4.1.128` 上容许已知序列化差异：省略磁盘 `META`、补初始化用的非几何记录、特定坐标的四位小数导出，以及已闭合的直边环改变起点或方向。保存的真实图元及属性不可缺失；同一选网的线/弧/孔 API 坐标和锁定状态另与完整精度的磁盘记录核对。该版本还核对 `PAD_NET`、叠层和 `POURED` 的来源；未知变体不能靠放宽比较通过。采集前后另校验索引及板文件字节。

仅略过有明确角色、零厚度且无物性参数的丝印/助焊占位及无材料的零厚度阻焊；有效顶/底面阻焊按物理层序保留为介质，缺参数记诊断，不填默认值。无法分类或表示的实体层拒绝。当前不能确认盲/埋孔和未知圆弧编码。大工程二次读取全量源码、逐器件查询的耗时与内存未测。

`RawBoard` 不是导通或参考面结论。矩形无孔贴片才按 API 返回的尺寸和中心生成焊盘轮廓；编辑器可能量化这些值，其余焊盘保留身份并诊断。`POURED` 和已核对源码中的 `LAYER_FILL` 保留层、网络、父 ID 和图元关联；未标定的坐标、极性、热焊描边或缓存新鲜度不能作为 v1 参考面多边形，故 `fills` 留空、`fill_status` 为 `unknown`。D03/D04 不能用中心点代替接触或用这些记录证明覆盖，须补证或拒绝；无内电层证据也会诊断。D02 仍须独立标定比例、方向和实铺，REF-04 双板实采未授权，G01 仍待 D02/V03。

## 公开 A 板冒烟证据

2026-12-18，Windows，B01 提交 `0322560`，CLI 脚本报告专业版 `4.1.128`。以下命令需要本机该编辑器和明确允许打开公开 A 的临时副本。脚本只解包 B01 的公开板例与观察夹具；只打开自己的新 headless 会话，不传 `rebuild`，不保存，只关闭该会话，不访问私板或已有会话。不应把这一检查放到离线默认测试中：

```powershell
python tests/adapters/check_editor_a.py
```

首次修复前同一板的活动源连续 170 行，只有首条 `DOCHEAD` 动态字段变化，原采集报 `SOURCE_CHANGED`。修复后连续完整采集两次，得到相同 `RawBoard`：2 条直线、4 个指定端点焊盘、1 条带父边框关联但不可作为覆盖依据的实铺记录。几何和叠层单位为 mil；层序为顶面涂层 `5`（0.8 mil，Dk 3.4）、顶铜 `1`（1.4 mil）、基材 `361`（4 mil，Dk 3.4）、底铜 `2`（1.4 mil）。没有改板、重铺或保存。

| 文件 | 公开副本刚解包 SHA-256 | 编辑器加载稳定后、采集前后及关闭后 SHA-256 |
|---|---|---|
| `SIPI_A_Uniform.eprj3` | `8ed0ddafc647147b628c3b82e8b13821015c1e1b4fc43ce278a090562c404709` | `81f914256ae694eeac206933ab9cdd03e177174ae78dd6dc7e2daf2bc4b8ab6e` |
| `SIPI_A_Uniform.epcb2` | `7050016bff60bb08b6f359a6f0662d7b4e560a39bc9e5191611bca82b74d7937` | `7050016bff60bb08b6f359a6f0662d7b4e560a39bc9e5191611bca82b74d7937` |

索引变化仅发生在编辑器加载阶段。此为 D01 现场接口冒烟，不是 D02 的独立人工测量、实铺验收或 G01 通过证据。
