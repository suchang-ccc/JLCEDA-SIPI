# K03 本地运行证据

离线复核：`python -m pytest -q tests/storage`。用例只使用合成契约和临时目录，不是实板验收。

## K04 / K05 写入

每次创建新目录。调用方将所有源工程根传给 `source_roots`，用 `inputs/` 下的**同一份字节**计算和存证。不要先从磁盘算一次、事后再读一次归档。

```python
from jlceda_sipi.contracts import Run, RunStatus, Setup, loads, to_document
from jlceda_sipi.storage import RunWriter, comparison_key

writer = RunWriter(out, source_roots=[project])
source = setup_path.read_bytes()
writer.write_bytes("inputs/setup.json", source)
setup = loads(Setup, source)
writer.write_json("setup.json", setup)
# 由分析层提供已验证的快照、求解结果和不可变条件，示意：
writer.write_json("snapshot.json", snapshot)
writer.write_csv("sdd.csv", ["frequency_hz", "sdd11_re", "sdd11_im"], sdd_rows)
published = writer.finish(Run(
    id=run_id, status=RunStatus.COMPLETE, scope="selected-path",
    program_version=program_version, adapter_version=adapter_version,
    artifacts=(), selection=setup.selection, parents=(parent.ref,),
    comparison_key=comparison_key({**invariants, "setup": to_document(setup)}),
))
```

- `artifacts=()` 表示由写入器逐文件绑定哈希。`finish` 自动生成 `diagnostics.json`、`run.json`，最后发布 `manifest.json`。无父运行时 `parents=()`。HTML 等使用 `write_bytes`；已有原始文件可 `copy_input("raw.json", path)`。CSV 的 `None` 写为空单元格，JSON 则保留 `null`。
- 输入无效或计算中断时按 K02 设置 `FAILED` / `PARTIAL` 和阻断诊断，只归档本次有效证据。未经 `finish` 发布的目录不能加载。发布失败后保留现场，在新目录重试。
- 目录已存在抛 `FileExistsError`。无效的 K02 写入记录抛 `ContractError`；清单缺失、证据变更和错误父引用抛 `StorageError`。底层写入失败仍抛 `OSError`。

## H01 / R01 读取

```python
from jlceda_sipi.contracts import Setup, loads
from jlceda_sipi.storage import load_run

current = load_run(out)
base = load_run(base_dir, expected=current.run.parents[0])
setup = loads(Setup, base.read_bytes("setup.json"))
```

`load_run` 默认只接受 `COMPLETE`。H01 可显式传 `allow_incomplete=True` 展示已发布的失败原因，此时失败记录不能生成 `.ref`。父目录由调用者显式指定，不扫描本机目录。清单校验能发现损坏；如果整套证据被替换，须用已知可信的 `expected` 固定清单摘要。哈希不是数字签名。

`file_sha256` 计算原始字节摘要；`cache_key` 和 `comparison_key` 分别对非空的标准化 JSON 对象计算不同域的摘要，保留数组顺序和 `null`，不自动换算单位或删除字段。N04 提供 SI 截面、网格、边界、材料和求解器版本，不传长度或路径。K04/R01 按 TDD §6 提供叠层和参考面、完整 `Setup`、算法版本、判据、固定工艺、对齐后的锁定几何；只有对齐层可排除允许修改的几何。键相等不能代替 R01 对来源、方向、段匹配及真实重读的核验。
