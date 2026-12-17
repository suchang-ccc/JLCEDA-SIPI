# JLCEDA-SIPI 开发计划与派工表

计划基线：2026-12-17，工具生态赛道。范围以 [PRD](PRD.md) 为准，数值以[验收表](../TARGET_ACCEPTANCE.md)为准。[逐卡实施说明](TASKS.md)定义输入、写入范围和交付证据。[GitHub Issues](https://github.com/suchang-ccc/JLCEDA-SIPI/issues) 记录实际进度。下表的任务号是稳定标识，`#` 后的数字链接到远端工作单。

**交付主线：** 在嘉立创工程中选一对走线 → 按实际几何求解 → 在报告定位缩颈 → 给出符合约束的尺寸 → 人工改板后重读，比较原版、预测和实际结果。无板卡也能复现公开案例。硬件不是发布前置条件。

## 里程碑和投入

时间按北京时间。工时为各卡工作量之和，非并发后的日历时长；未计工具安装障碍、等待板卡、外部审核及反复返工。核心 **223 人时**，另留约 20%（45 人时）处理集成与返工，扩展最多再加 31 人时。第一周 55 人时，若单人只有 35–45 小时，应优先并行板例、网格与独立验证。

| 节点 | 截止 | 卡数 / 人时 | 需要看到的证据 |
|---|---|---:|---|
| M0 设计基线 | 2026-12-17 | 已有资料 | PRD、TDD、Schema、合成样本、8 例商业预检；产品验收未开始 |
| [M1 工程接入与场求解原型](https://github.com/suchang-ccc/JLCEDA-SIPI/milestone/1) | 2026-12-24 | 9 / 55 | 显式会话只读采集 A，单位标定，S01/M01 自主求解并显示误差 |
| [M2 截面与通道基准](https://github.com/suchang-ccc/JLCEDA-SIPI/milestone/2) | 2027-01-10 | 8 / 74 | 8 例开发集收敛、T1–T3 通过、A 可离线复算，记录求解器冻结提交 |
| [M3 优化、改版与工程验收](https://github.com/suchang-ccc/JLCEDA-SIPI/milestone/3) | 2027-01-24 | 8 / 71 | 12 例独立对照、A/B/C 与错误改版、中文报告和 G01–G05 逐项证据 |
| [M4 可复现发布与参赛材料](https://github.com/suchang-ccc/JLCEDA-SIPI/milestone/4) | 2027-02-02 | 3 / 23 | 新环境复跑，G01–G06 复核，中文使用说明、演示和可发布清单 |
| [E 扩展验证](https://github.com/suchang-ccc/JLCEDA-SIPI/milestone/5) | 条件满足后 | 3 / 31 | 有授权的实板范围、商业对照和外部回环趋势；不得替代核心验收 |

2027-02-03 至 02-12 作为提交审核、修改及复测窗口；不在此阶段增加核心功能。不自动创建发布版本或替负责人报名。里程碑关闭需要负责人核验出口证据，Issue 数量归零只是必要条件。

## 第一批怎么派

| 工作单 | 适合角色 | 今天的独立任务 | 交给谁 |
|---|---|---|---|
| [K01 #1](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/1) | 集成维护者 | Python 包、锁文件、测试入口 | N02、C01、K03、O01 |
| [K02 #2](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/2) | 数据接口负责人 | 冻结数据结构、单位、状态和样本 | D01、N03、C01、K03、O01 |
| [B01 #3](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/3) | 有专业版环境的工程师 | 自建可公开 A 板与手工核对表 | D02、B02 |
| [N01 #4](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/4) | 数值算法开发 | 网格与材料分区，先跑 S01/M01 | N02 |
| [V01 #5](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/5) | 独立验证者 | 解析基准、留出样本保管、许可核对 | N03、C01、V02 |

若只有 3 个开发 Agent：甲先做 K01 再做 K02，乙负责 N01→N02，丙先做 V01，项目负责人并行准备 B01。随后甲接 D01→D02，乙接 N03→N04，丙做独立验证。**同一人不要既编写求解器又签盲测。** 有更多并发资源时拆出 K02 和通道开发，不把共享文件交给两人同时改。

### 依赖图与并行窗口

依赖以任务卡为准，箭头表示上游合并后解锁下游。V02 和 V03 在 Q01 汇合；扩展不回流到核心发布链。

```mermaid
flowchart LR
  K01 & N01 --> N02
  N02 & K02 & V01 --> N03 --> N04
  K02 --> D01
  B01 & D01 --> D02
  K01 & K02 & D01 --> D03
  D02 & D03 --> D04
  K01 & K02 & V01 --> C01 --> C02 --> C03
  K01 & K02 --> K03
  K03 & D04 & N04 & C03 --> K04
  K01 & K02 --> O01
  O01 & N04 & C03 --> O02
  K03 & D04 --> R01
  K02 & K03 --> H01
  H01 & K04 & O02 & R01 --> K05
  B01 & D04 --> B02
  V01 & K04 --> V02
  B02 & K05 --> V03
  V02 & V03 --> Q01
  K05 & B02 & V03 --> Q02
  Q01 & Q02 --> Q03
```

优先保护两次集成：**K04** 汇合工程、场求解、通道与存储；**K05** 汇合分析、优化、复验和报告。里程碑是最晚交付日期，不是开工限制。K01/K02 合入就可以提前做 K03、O01，H01 用契约样本开工。若人力紧张，先确保 T1–T3 与 A/B/C，不抢跑扩展。

## 工作单索引

| 方向 | 任务（按依赖分批，不代表同一行全部串行） |
|---|---|
| EDA 与几何 | [D01 只读采集](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/6) → [D02 比例标定](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/7) 与 [D03 路径切分](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/10) → [D04 实铜和快照](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/11) |
| 二维场求解 | [N02 有限体积装配](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/8) → [N03 首次求解](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/9) → [N04 收敛与缓存](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/12) |
| 通道计算 | [C01 级联和 T1](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/13) → [C02 TDR 和 T2](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/14) → [C03 眼图和 T3](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/15) |
| 运行和集成 | [K03 证据清单](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/16) → [K04 分析命令](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/17) → [K05 完整命令](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/24) |
| 优化与报告 | [O01 候选枚举](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/20) → [O02 复算排序](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/21)；[R01 改版复验](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/22)；[H01 中文报告](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/23) |
| 板例与独立验收 | [B02 缩颈和异常板](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/18)、[V02 盲测](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/19)、[V03 全流程](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/25) |
| 发布 | [Q01 重复性](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/26) 与 [Q02 文档视频](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/27) → [Q03 发布评审](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/28) |
| 选做 | [X01 自研底板](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/29)、[X02 商业对照](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/30)、[X03 IBERT 趋势](https://github.com/suchang-ccc/JLCEDA-SIPI/issues/31) |

## 谁对验收负责

| 目标 | 主交付 | 独立复核 | 关键风险与处理 |
|---|---|---|---|
| G01 工程 | B01、D01–D04、B02 | V03 | 比例或覆铜证据不明：拒绝整链判定，补手工尺寸表 |
| G02 截面 | N01–N04 | V01、V02 | 未收敛：保留全样本和逐级日志；参考不可分发则换独立基准 |
| G03 通道 | C01–C03、H01 | V03 | 失配模型不能证明真实宽频损耗；报告限制范围 |
| G04 优化 | O01、O02 | V03 | 把求解未知当无解：独立枚举核对并保留未知项 |
| G05 复验 | R01、K05 | V03 | 工程版本或电气条件不同：拒绝比较，保留两份结果 |
| G06 复现 | K01–K05、H01、Q02 | Q01、Q03 | 干净克隆失败、第三方资产权限不明：暂停发布 |

## 派工与回收

在项目根目录运行，Python 脚本只用标准库；`--github` 额外要求可访问仓库的 `gh`。脚本只读，不创建分支、不指派人员、不关闭 Issue。

```powershell
python tools/dispatch.py --github
python tools/dispatch.py --github --task N01
python tools/dispatch.py --done K01 K02 B01 N01 V01
python tools/dispatch.py --github --extras
```

第一条按远端 `completed` 和指派人筛选，第二条生成单卡交接文本，第三条离线模拟首批完成，第四条含扩展。没有 `--github` 时不反映远端进度。派发前仍要检查认领留言、依赖 PR 是否合入及资料权限。若卡片被取消而非完成，不解锁下游。提交给其他 Agent 的通用提示词：

```text
你负责 suchang-ccc/JLCEDA-SIPI 的单张任务卡。以下附 tools/dispatch.py --task 生成的卡片。
遵照 AGENTS.md，先核对前置合并、文件边界和验收依据。只在自己的分支实现这张卡。
交付代码/资料、测试命令及真实输出、至少一个失败用例、未验证风险和下游交接。
不得改验收阈值、提前查看盲测答案、推送 main 或发布私有设计。
```
