# D01 只读采集交接

离线复跑（Python 3.13，JS 测试另需 Node.js）：

```powershell
python -m pytest -q tests/adapters
node --test tests/adapters/read.test.mjs
```

`conftest.py` 在临时目录构造空索引双板及同名封装；`test_capture.py` 用 K02 的合成样本构造 CLI 替身，测试 `jlceda-cli` 校验路径。`read.test.mjs` 将固定脚本放进只提供读方法的合成编辑器。样本都是为测试手写的最小片段，不是合法可打开的完整板例，也不是现场采集证据。没有打开编辑器、重铺、保存、切板或接触私板。

## D02 / K04 调用约定

1. `from jlceda_sipi.adapters.jlceda import Session, capture, discover`。`discover(index)` 接收显式 `.eprj3` 路径或其单索引父目录，返回 `tuple[Board, ...]`。本地界面展示每项 `relative_path`、`document.uuid`、`document.title` 供用户明确选择，不能默认取第一项。不要序列化整个 `Board`，它持有本机索引路径。`index_sha256`、`file_sha256` 分别是索引及对应板文件的字节摘要，可前后重读另存；不覆盖其他源文件。
2. 用户已打开并保存选定 PCB、明确允许现场读取后，传 `capture(Session(session_id, chosen_board), selection)`；会话 ID 用字符串。`selection` 沿用 K02 的 `Selection`。只调用 `session list` 与 `invoke --session … --code-file … --args … --timeout …`，不自行创建会话、重试或持久化。错误抛出带 `.diagnostics` 的 `ContractError`。超时并不代表编辑器中脚本已停止。
3. `board_id` 为工程 UUID、板相对路径和文档 UUID 的复合摘要；`revision` 是最后有效 PCB 状态（按类型和 ID 排序，不含头部账户/时间）的摘要。`input_sha256` 是原始投影（不含此字段本身）的规范 JSON 摘要；数组先按图元 ID 排序，层序和 P/N 方向不重排。它们都不能替代源文件字节哈希。

## 待现场核对

本次仅根据专业版 4.1.128 静态 `doc api` / `doc format` 和合成返回测试。D02 在授权的 A 板上核对实际 `session list` 返回字段、索引路径、CLI 封装、`getDocumentSource()` 与磁盘记录一致性、图元 ID、层序、坐标和比例。当前遇到未知封装、未保存差异、未支持的盲孔或无法关联的父覆铜均拒绝。大工程全量源码与逐器件查询的开销未测。REF-04 双板实采另待授权。

`RawBoard` 不是导通或参考面结论。矩形无孔贴片才输出精确焊盘轮廓；其余保留焊盘身份并诊断。`POURED` 通过父覆铜关联网络，`LAYER_FILL` 仅取自已核对的会话源码，父 ID 是原始层记录键。能表达的直边区域按板坐标保留；多环仅识别矩形外框内的候选孔洞，曲线、描边、极性及缓存新鲜度不能无损表达或验证。`fill_status` 一律为 `unknown`，没有内电层证据也明确记录。D03/D04 不可用中心点代替接触或用这些记录证明完整参考面；需补证或拒绝。G01 仍待 D02/V03。
