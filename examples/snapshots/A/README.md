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

## 可选：检查原生覆铜附证的交接

此模式使用 K02 的独立 `copper-witness/1`（`0879874`）和支持 `require_exact_numbers` 的 D01 离线验证器（`3f86b75`，#63），不修改 v1 `RawBoard`、`Snapshot` 或 `normalize`。必须同时给出 `--raw <固定 A raw.json>` 和 `--source-pcb-stdin`，后者从二进制 stdin 读取 **B01 `571cc3f` 的原始 A PCB Git blob**，不启动编辑器，不读其他板或调用现场接口。可再指定 `--witness <copper-witness/1 JSON>`（此 A 演练上限 64 KiB），否则由验证器从原件生成附证并在内存中做严格往返。即使提供附件也必须传原件；读取 stdin 前先确认 D01 显式声明仅限关键字的精度选项且能绑定完整调用，能力不符即拒绝，不会回退。未选 `--source-pcb-stdin` 时旧入口行为不变。

`check_capture.py` 的 PCB UUID 和字节 SHA-256 锁定自 D02 `8193831:examples/captures/A/capture.json`（其中工程基线指向 B01 `571cc3f`），不用附件自报字段。先校验同次 `raw.json` 文件 SHA-256，再用预先从这份 `RawBoard` 算得的 K02 规范内容摘要绑定；两者与 `input_sha256` 均不能互换。D01 将所选文档的逻辑修订、覆铜归属与 v1 采集告警绑定，并比较**全部**原生区域、子路径和命令（包括顺序和数值类型），不是只核对摘要头。

**原件和附证分别核对数字精度。** 原件由 D01 严格核验所选 PCB 最后生效的 `POURED`；若复核现成附证，先用 `copper.loads` 执行 K02 的结构、安全与数值检查，再对附件原 JSON 的浮点记号检查 `Decimal(str(float(token))) == Decimal(token)`，不能把已舍入的值当作原读数。等值指数或小数尾零不造成拒收；整数与浮点类型、浮点负零的符号仍由 D01 比对保留。这不是几何误差门槛，也不证明缓存是有效实铜。

从原件派生附证的用法（三个 `pinned_*` 值须从同次受信采集归档独立取得，不能由附证提供）：

```python
from jlceda_sipi.adapters.jlceda import verify_copper_source
from jlceda_sipi.contracts import copper
from jlceda_sipi.geometry import normalize

witness = verify_copper_source(
    source_pcb_bytes, raw,
    pcb_uuid=pinned_pcb_uuid, pcb_sha256=pinned_pcb_sha256, raw_sha256=pinned_raw_sha256,
    require_exact_numbers=True,
)
sidecar_text = copper.dumps(witness)       # 若要归档，单独以 UTF-8 保存，不能合入 raw.json
result = normalize(raw, overrides)        # 原始 raw；不从附证生成 fills 或新的人工确认
```

在已有上述 K02/D01 接口和 D04 几何包的联合离线 Python 3.13 环境中，从本仓库运行以下探针（`python` 使用该环境解释器；本地 Git 需要已有 `571cc3f`、`8193831` 和默认回放用的 `9b98fb2` 对象）。它从 Git 以 `bytes` 读取并传入子进程，避免文本管道或重定向重编码：

```powershell
python -I -B -X utf8 examples/snapshots/A/probe_copper.py
```

旧入口、从原件生成附证和复核已有附证都应得到与冻结 `diagnostics.json` 字节相同的诊断，不写任何结果文件；附证模式另外确认 `coverage=UNKNOWN`，两项 `UNKNOWN_PLANE` 仍阻断。探针验证两个会被 float64 舍入掩盖的坐标/ARC 差异、等值数字写法、数值类型、K02 JSON 拒收和旧 D01 能力，以及缺参数、不可读或超限输入、错原件、错 raw、附件错绑和旧附证格式。D02 的 `D02-A-POURED-WITNESS-1` 没有自动迁移；重建新附证要从原始 PCB 和已校验的 `RawBoard` 开始。旧 v1 消费者（包括 K04/K05）不传附证就不需要迁移。`copper-witness/1` 仅支持 D01 已知序列化器的普通 `POURED`；既不支持 `LAYER_FILL`，也没有证明比例、轴向、极性或缓存新鲜度，不能产生 `Snapshot` 或代签 G01。

## 新复建 A：承接 D02 归档，复跑两个阻断

仅用于获准处理的公开 A 复建副本。先在具备 D01 严格覆铜接口的 D02 环境运行 `capture_a.py --verify-rebuilt`，确认同一目录和同一组外部锁返回 `ARCHIVE_VERIFIED`。`$capturePin` 是独立交接锁定的 `capture-rebuilt.json` **文件**摘要；`$indexPin`、`$pcbPin` 是独立复建原件索引及 PCB 字节摘要。不要从待核归档或其附件自行计算再填作外部锁；`--verify-rebuilt` 也不能证明人工读数或实铜。随后在装有 D04 `geometry` 依赖及 D01/K02 接口的 Python 3.13 环境运行：

```powershell
python -I -B -X utf8 examples/snapshots/A/check_rebuilt_capture.py `
  --archive $verifiedD02Archive --capture-sha256 $capturePin `
  --rebuilt-index-sha256 $indexPin --rebuilt-pcb-sha256 $pcbPin
```

入口先核清单文件摘要，再读取固定的 `raw.json`、`copper-witness.json`、`SIPI_A_Uniform/SIPI_A_Uniform.eprj3` 和 `SIPI_A_Uniform/pcb/SIPI_A_Uniform.epcb2`。归档中的索引是**关闭后副本**，可以与复建原件索引字节不同；关闭时的索引摘要来自已锁定清单，PCB 始终须符合外部锁。清单锁住同次 v1 对象、采集投影摘要和附件文件字节；D01/K02 独立核所选 PCB 的逻辑修订、覆铜归属及原生数字和全部路径。此入口不替代 D02 的固定布局、原始投影和观察记录验证，也不接受旧公开 PCB、未复建的材料包或旧的 `capture.json`。

退出码 **2** 及 JSON `BLOCKED_UNKNOWN_PLANE` 表示已复跑两项独立阻断：完整 P/N 铜包络和 X 4–66、Y 4–6 mm 整带，各自的诊断都关联**本次**两根线、覆铜及全部五个缓存区域。脱敏输出仅含候选中心线轨迹（有向、按 P/N）、几何尺寸和声明带范围，单位 mm；不输出源路径、图元 ID、摘要或原始诊断。缺件、错锁、无法绑定、非预期阻断或无严格接口均退出 **1**，只向 stderr 输出固定状态码。该检查不写盘、不联网、不打开编辑器，且没有可用快照或 G01 通过的退出状态。

最终成像、参考网实铜、孔槽及极性、坐标方向及比例、缓存新鲜度均未核实。候选轨迹和回流带不是原生覆铜路径的量测结果。`python -I -B -m pytest -q examples/snapshots/A/test_rebuilt_capture.py` 使用具名合成归档检查交接，不是实际复建、现场标定或实板验收。
