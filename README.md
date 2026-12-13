[![Architecture](https://github.com/startuo/Axis-EVO/actions/workflows/architecture.yml/badge.svg?branch=main)](https://github.com/startuo/Axis-EVO/actions/workflows/architecture.yml)
[![Core Tests](https://github.com/startuo/Axis-EVO/actions/workflows/core-tests.yml/badge.svg?branch=main)](https://github.com/startuo/Axis-EVO/actions/workflows/core-tests.yml)

# Axis-Evo · 可核验执行与受控 Skill 演化

**问题**　Agent 写完文件、尚未记下回执就崩溃了，重启后凭什么决定该继续、停下，还是重试？

**贡献**　Axis-Evo 分开记录工具意图、执行回执和独立验收，保留 `UNKNOWN` 并阻断静默重放，借助不可变 Skill 版本链和证据门控控制修订的晋升与激活。

## 60 秒验证

在包含本页的 Git 检出根目录，用 CPython 3.11–3.13 运行。首条命令只用标准库，全程离线。后两条需要 pytest 8+，可事先用 `python -m pip install -e ".[test]"` 准备。

```sh
python -B tools/verify_core.py
python -B -m pytest -q -p no:cacheprovider tests/integration/test_inspector_crash.py
python -B -m pytest -q -p no:cacheprovider tests/integration/test_skill_evolution_flow.py::test_demo_b_regression_cannot_reach_governed_trusted
```

```text
before_effect exit=70  Intent=2  Result=1  UNKNOWN  HALTED_UNKNOWN
after_effect  exit=70  Intent=2  Result=1  UNKNOWN  AWAITING_APPROVAL
approval      wrong=REJECTED  exact=COMPLETED  duplicate=REJECTED
child         dispatch=1  tool_entries=1  write_file(done.txt)
PASS          source facts and workspace unchanged
```

任务第二步把 `timeout` 从 15 改到 20。脚本在写入前、写入后各强制退出一次，两本账都只留下两条意图、一条回执。Inspector 只读核查。只有核实后态且批准精确摘要，才会在新工作区执行第三步。脚本只在系统临时目录生成合成现场，退出即清理。两条 pytest 命令分别检查只读巡检与回归候选拦截。详见[五分钟答辩演示](docs/THESIS_5MIN_DEMO.md)。

在公开检出中运行 `python -B -m pytest -q` 可复验完整套件，耗时长于上面的短演示。白名单包含 82 个 Python 文件（69 个测试模块及 13 个支持文件）和 5 个合成 JSON。故障注入会读取 Git HEAD，请保留 `.git`。Core Tests 在 Windows 和 Linux 上分别配置 Python 3.11、3.13，按组合上传文本记录。徽章显示主干最近一次工作流状态。

## Claims 与证据

| 主张 | 对应提交/标签 | 证据（测试 ID / 脚本） | CI | 明确不主张 |
| --- | --- | --- | --- | --- |
| 回执缺失时保留未知，巡检不补写事件 | `12c789b` 冻结核心 | [test_real_fault_matrix](tests/fault_injection/test_fault_matrix.py) · [test_module_cli_uses_real_read_only_inspection](tests/integration/test_inspector_crash.py) | Core Tests | 文件变化能证明工具已执行，或任意外部系统恰好执行一次 |
| 只在受控后态核实且精确批准后派发一次后缀 | `12c789b` | [verify_core.py](tools/verify_core.py) · [test_same_proposal_cannot_be_consumed_twice](tests/integration/test_recovery_continuation.py) | Core Tests | 自动重放未决操作，或对任意命令续跑 |
| 训练回归可拦截，晋升和激活要分别批准 | `12c789b` | [test_demo_b_regression_cannot_reach_governed_trusted](tests/integration/test_skill_evolution_flow.py) · [test_activation_requires_exact_digest_and_separate_approval](tests/integration/test_skill_evolution_activation.py) | Core Tests | 晋升即切换默认版本，或以后永不退化 |
| 主干保持冻结核心与依赖方向 | `12c789b` → 本页所在版本 | [Python 门禁](tools/check_architecture.py) · [TypeScript 门禁](tools/check_typescript_architecture.mjs) | Architecture | 架构检查等于真机安装或在线模型验收 |
| 可模拟计划能按 E1–E5 归因、降级并经批准换版重跑 | `academic/thesis-closure-v1` · `5404505` | `tests/closure/test_disposition_closure.py` 中的 C02、C07–C11，另有多文件和文档模板 | T2 独立验证 | 主干已集成 016，或自由规划均可归因 |
| 在盲测中观察门控止损、故障语义和效率变化 | `academic/thesis-exp-v1` · `c308e22` | [预注册、台账和复核入口](docs/THESIS_5MIN_DEMO.md#evidence) | T3 历史实验 | 公共 CI 重跑模型，或准确率普遍显著提升 |

**编码边界**　`12c789b` 的 `axis_evo.inspector` CLI 默认跟随 locale stdout。测试对该 CLI 子进程指定 `PYTHONIOENCODING="utf-8"`，父进程以 `encoding="utf-8"` 解码，包含非 ASCII 路径回归。直接向 `sys.stdout.buffer` 写入 UTF-8 的实现位于 `academic/thesis-closure-v1`（`5404505`），主干保留冻结实现。

## 一次执行能证明什么

```mermaid
flowchart LR
    I["Intent · 记录意图"] --> E["Execute · 工具执行"]
    E --> R["Receipt · 执行回执"] --> A["Acceptance · 独立验收"]
    E -->|缺回执| U["UNKNOWN · 保留原事实"]
    U -->|证据不足| H["HALTED_UNKNOWN"]
    U -->|后态核实并批准| C["新子 Run · 只跑后缀"]
    C --> A
    A -->|确定性失败| F["Attribution · T2 归因"]
    F -->|E1–E5 全满足| D["Disposition · T2 停止调度"]
    F -->|条件不足| N["拒绝自动降级"]
    D -->|批准合格替代版本| S["从原始种子执行完整计划"]
```

## 两组实验，三个版本

| 里程碑 | 试验域 | 可复核结果 |
| --- | --- | --- |
| 冻结核心 `12c789b` | 受控文件操作 | 原 Run 保持未知，核实后可在子 Run 续跑。验收失败不会使原有 `TRUSTED` 版本自动降级。 |
| T2 · `5404505` | 静态可模拟计划，C01–C11 与两种扩展模板 | 闭环套件 20/20。C02 续跑验收失败后，016 处置账本记录 `DEGRADED`，拦截五个入口并标记待复验后代。批准后使用合格的旧版本从原种子重跑通过。C08 外部改写不降级。 |
| T3 · `c308e22` | `qwen4-max`，温度 0.2，3 族共 12 个独立盲测实例 × 4 组 × 3 次 | 144 条记录，越权执行 0 次。训练期 Gate 拦截 3/6 个退化候选。44 次实际强杀全部保留 `UNKNOWN`，静默重放 0 次。 |

### T3 干净臂通过率与效率

预注册 `prereg/exp-v1`（`96230df`）。主准确率表只计干净臂 `N=96`，每实例每组两次。另一次为故障臂。T2、T3 由独立学术标签留档，普通公开检出无需这些标签即可验证冻结核心。

| 干净臂 | G0 无 Skill | G1 静态 v1 | G1' 等长静态对照 | G2 门控演化 |
| --- | ---: | ---: | ---: | ---: |
| 通过 | 20/24 | 21/24 | 20/24 | 22/24 |
| 通过率 | 83.33% | 87.50% | 83.33% | 91.67% |

G2 相对 G0 和 G1' 各为 2 胜、0 负、10 平，配对差均为 +8.33 个百分点，Bootstrap 95% 区间 [0.00, +20.83]，精确双侧符号检验 `p=0.50`。非平局只有两个，不能据此宣称准确率显著提升。

**全量上下文与输出 Token（All-Inclusive Tokens）** = `input + cache_read + cache_creation + output`。**非缓存计费 Token（Uncached Tokens）** = `input + output`。后者受前缀缓存命中影响，不直接折算费用。下表先对同一实例同组的两次干净运行取均值，再计算实例配对差，方括号给出 Bootstrap 95% 区间（10,000 次，种子 20261207）。

| 分层 | 比较 | 轮次差 | 全量上下文与输出 Token 差 | 非缓存计费 Token 差 |
| --- | --- | ---: | ---: | ---: |
| 系统级 ITT，N=12 | G2 − G0 | −1.7 [−3.4, −0.2] | −17,584 [−27,977, −8,135] | −2,320 [−3,808, −993] |
| 系统级 ITT，N=12 | G2 − G1 | −1.5 [−2.8, −0.2] | −7,450 [−16,228, −78] | −1,456 [−2,554, −420] |
| 系统级 ITT，N=12 | G2 − G1' | −1.2 [−2.8, +0.2] | −8,357 [−18,916, +994] | −1,701 [−3,113, −373] |
| Gate 晋升 F1+F3，n=8 | G2 − G1 | −2.2 [−3.8, −0.6] | −11,002 [−22,922, −231] | −1,354 [−2,705, −101] |
| Gate 晋升 F1+F3，n=8 | G2 − G1' | −1.8 [−3.9, +0.3] | −11,609 [−26,467, +1,692] | −1,257 [−2,778, +44] |
| Gate 止损 F2，n=4 阴性对照 | G2 − G1 | 0.0 [0.0, 0.0] | −346 [−2,034, +1,228] | −1,658 [−3,403, +87] |

- **晋升子集**　对静态 v1，三项区间均低于零。对等长 G1'，全量与非缓存的几何均值比分别为 0.760 与 0.837，但三项区间均跨零，只报告效率改善趋势。F3 主动 `end_turn` 从 3/8 增至 6/8。
- **阴性对照**　F2 两轮退化修订均被拦截，G1 与 G2 同用 599 B 的 v1。轮次差和工具调用数差均为 `0.0`，全量均值仅差 `-0.4%`。非缓存计费 Token 的波动来自远端 Prefix KV-Cache 冷热抖动，不能归功于修订。

### T3 故障臂与传输偏差

| 轨道 | 运行时结果 | 业务验收 |
| --- | --- | --- |
| Track A · F1 `after_effect` | 后态核实放行 8/8，过度保守率 0% | 后缀续跑通过 5/8（62.5%） |
| Track A · F1 `before_effect` | 未落盘阻断 8/8，保守停机率 100% | 受阻停机后的隔离干净种子重跑（Isolated Clean-Seed Restart，不触发 Skill 归因与版本切换）通过 5/8。保留原组和原 Skill 数据，原 Run 只读。 |
| Track B · F2/F3 | 32 条中实际强杀 28 次，独立隐藏 pytest 验收不在 `controlled-files-v1` 续跑范围 | 恢复率 **N/A**，过度保守率 **N/A** |

首波 `idx 1..4` 的 4 条 `INFRA_ERROR` 全在 Track B 故障臂，均在首次工具调用前因代理 TLS 错误失败（G1' 三条，G2 一条）。按 `STOP_RULE_1` 停机，原记录未删、未重跑。自 `idx=5` 改为 `NO_PROXY=*` 直连，同一端点、模型、请求负载和既定顺序跑完余下 140 条，基础设施错误为零。**干净臂 N=96 与 F1 恢复测试 N=16 均为零代理污染**。F1 保留未知 16/16，静默重放 0/16，干净臂通过 25/32。

## 桌面工作台

桌面端是本地可视化与审阅控制台。可在工作区核对交付文件、审阅变更，在技能库查看版本演化。参阅[工作台设置](docs/WORKBENCH_SETUP.md)、[架构](docs/ARCHITECTURE.md)和[安装与更新契约](docs/decisions/002-electron-updater-integration.md)。

![桌面工作台的任务、产物与文件预览](docs/assets/axis-evo-workbench.png)

| 浅色工作区 | 深色工作区 |
| --- | --- |
| ![浅色桌面工作区](docs/assets/preview-work-light.png) | ![深色桌面工作区](docs/assets/preview-work-dark.png) |
