<p align="center">
  <img src="docs/assets/Axis.png" alt="Axis-Evo" width="100%">
</p>

<h1 align="center">Axis-Evo</h1>

<p align="center">
  本地优先的通用 AI Agent 工作台，面向代码与文档交付，提供可核验执行证据、显式审查工作流与受控 Skill 演化。<br>
  <sub>Local-first AI agent workbench for code and document delivery, with auditable execution evidence, explicit review, and controlled skill evolution.</sub>
</p>

<p align="center">
  <img alt="Version" src="https://img.shields.io/badge/version-0.1.0%20Preview%20(M12)-1c1b18?style=flat-square">
  <img alt="Platform" src="https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-376db0?style=flat-square">
  <img alt="Stack" src="https://img.shields.io/badge/stack-Python%203.11%2B%20%2F%20React%2019-5aa878?style=flat-square">
  <a href="https://github.com/startuo/Axis-EVO/tree/academic/thesis-freeze-2026-11-02"><img alt="Academic Freeze" src="https://img.shields.io/badge/thesis%20freeze-12c789b-7c56d4?style=flat-square"></a>
</p>

---

## 核心特性

- **Work-First 三栏工作台**：在同一工作区内完成任务发起、实时过程跟踪、文件浏览与显式 Git 审查（暂存 / 取消暂存 / 撤销 / 提交），支持按快照断点续跑、切页草稿保留，以及 390px 窄屏与深浅双主题适配。
- **多模型批量接入与推理强度控制**：支持 OpenAI 兼容、DeepSeek、Anthropic Messages（含 Qwen4-Max）与本地网关；读取模型列表后可多选批量接入并按端点分组检索，内置 Claude 风格动态推理滑块，并在上下文浮层实时展示提示词缓存的命中、写入与未命中明细。
- **可核验执行与保守故障语义**：任务、工具意图、执行回执与产物统一落盘至本地追加式 SQLite；改写文件强制 `SHA-256` 版本核验；授权项目命令与固定验收运行在无网络、无宿主挂载的 Linux Docker 容器中；结果未确认的操作严格记为 `UNKNOWN`，重启或续跑绝不静默重放。
- **受控 Skill 版本演化**：保留不可变 Skill 版本链，基于任务反馈生成候选修订，通过固定案例与历史反例比较实际产物，再按工作区策略显式采用或回退（真实复杂任务下的稳定质量增益与成本收益仍待持续验证）。
- **独立本地记忆**：`memory.sqlite3` 支持中文检索、冻结会话快照、候选审核与可追溯遗忘。工作台使用 `/remember`、`/forget` 和 `/memory`，也可通过 `axis-memory` CLI 或 stdio MCP 访问同一记忆库。Obsidian 支持脱敏导出及只读挂载规则卡。

![Axis-Evo 三栏工作台展示，包含任务记录、交付产物与右侧文档预览](docs/assets/axis-evo-workbench.png)

---

## 快速开始

### 方式一：Windows 预览安装包（推荐）

直接运行 `Axis-Evo-0.1.0-Preview-M12-Setup.exe`，安装完成后从开始菜单打开 **Axis-Evo**。安装包自带便携 CPython 与已构建前端。工作台在原生 WebView2 窗口打开，支持艺术启动画面、单实例唤起与系统托盘。M10 及以上版本可在「设置 → 版本与更新」手动检查、下载校验和重启安装。安装包未签名，随附 SHA-256 校验。[Windows 预览指南](docs/WINDOWS_PREVIEW.md)

### 独立记忆 CLI 与 MCP

解压 `Axis-Memory-0.1.0-Preview-M12-win-x64.zip`。默认读取 Axis-Evo 用户数据目录，可用 `--db` 指定独立库。MCP 进程用 `--workspace <id>` 或 `--scope global` 锁定作用域，外部提案进入待审队列。

```powershell
.\axis-memory.exe doctor --json
.\axis-memory.exe --workspace "workspace-id" search "冻结基线" --json
.\axis-memory.exe --scope global mcp
```

Vault 桥由用户显式指定目录。`export-vault --vault <目录>` 只导出已授权条目，`import-vault-rules --vault <目录> <规则路径>` 只读索引规则卡。[目录约束与用法](docs/WINDOWS_PREVIEW.md#独立记忆与-vault-桥)

### 方式二：源码运行

要求常规 CPython 3.11+（Windows 不支持 Microsoft Store Python）与 Node.js 22.12+：

```powershell
# 1. 构建前端
cd web
npm ci
npm run build
cd ..

# 2. 创建虚拟环境并安装本地运行依赖
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[web]"

# 3. 启动本地工作台（仅监听 127.0.0.1）
.\.venv\Scripts\python.exe -m examples.agent_workspace --data-dir "$env:LOCALAPPDATA\AxisEvo\data" --open-browser
```

首次进入后，在 **设置 → 工作区** 授权目标目录，在 **设置 → 模型连接** 配置模型即可在 **Work** 发起任务。项目命令与固定验收需本机 Docker Desktop Linux 引擎及用户授权镜像（缺失时自动禁用）；Edge 浏览器扩展为可选组件。

---

## 项目结构

公开仓库仅保留项目本体与核心使用文档，构建日志、过程报告与验收证据均保存在本地归档：

```text
Axis-EVO/
├── src/axis_evo/              # 冻结执行核心：事实账本、字节校验、检查点与 Skill 不可变版本链
├── web_api/                   # 产品后端：Agent Runtime、读写分槽并发控制、Provider 协议与 Docker 沙箱
├── web/                       # Work-first 前端工作台（React 19 + TypeScript + Vite）
├── desktop/windows/           # Windows 原生启动器（C#）、NSIS 安装配置与便携构建脚本
├── browser/edge-extension/    # 可选 Microsoft Edge MV3 扩展（单次标签页读取与审批绑定）
├── examples/                  # 公开启动入口与独立演示脚本
├── third_party/               # 第三方 Skill 示例与对应开源许可
├── docs/                      # 用户与部署指南（核心文档 + 品牌资源）
├── CHANGELOG.md               # 阶段精简更新日志
├── THIRD_PARTY_NOTICES.md     # 第三方开源组件声明
└── pyproject.toml             # Python 包与可选依赖定义
```

### 文档导航

| 文档 | 说明 |
| --- | --- |
| [Windows 预览指南](docs/WINDOWS_PREVIEW.md) | 安装包使用、覆盖升级、数据目录与本地构建复核 |
| [Agent 工作区指南](docs/AGENT_WORKSPACE.md) | 源码启动、工作区权限、Docker 沙箱与工具边界 |
| [模型连接说明](docs/AGENT_PROVIDER.md) | 受支持的 Provider 协议、网络路由与本地网关配置 |
| [Skill 演化说明](docs/SKILL_EVOLUTION.md) | 不可变版本链、反馈归因与对照评审流程 |
| [开发环境搭建](docs/WORKBENCH_SETUP.md) | 存储初始化、前后端联调与运维约定 |
| [更新日志](CHANGELOG.md) | 各阶段的新增、优化、修复与移除摘要 |

---

## 验证状态与已知边界（M12）

| 维度 | 当前状态 | 边界说明 |
| --- | --- | --- |
| M12 收官 | 双层冻结 AGENTS.md、安全只读文件预览、Skill 批量体检与星图冲突治理、重复记忆检索收敛、数字预览版清单兼容。生产主入口 445,454 B，Vitest 243 项通过，Edge 三主题双视口通过 | 体检使用本地确定性评分，演化裁决沿用固定检查。M12 缓存验证使用离线 PrefixProbe |
| M10.1 前端重构与思考透传 | 生产主入口由 646,352 B 降至 440,539 B（21 文件 243 项 Vitest 全绿）；渐进式审查栏、左置会话大纲、记忆/技能页重构与助手思考摘要透传（上限 16 KiB，零暴露 `_anthropicBlocks`）落地 | 仅调整前端展示与只读摘要投影，不触碰 `src/axis_evo`、`agent.sqlite3` 与 Provider 请求前缀 |
| M9.5 分包与 Skill 演化 | 生产入口由 749,807 B 降至 643,993 B。固定检查约束 Skill 修订和剪枝，隔离对照记录裸跑结果和评审位置交换的一致性 | 使用本地确定性模型回放。付费模型消融和实际计费用量待独立运行 |
| 自动化回归 | TypeScript 0 错误、Vitest 21 个文件 243 项通过，生产构建通过。M12 专项后端 27/27 通过（M12 全量基线 3,490 通过 / 15 跳过） | 本机跳过项涉及 Windows 符号链接权限、POSIX FIFO 与未公开历史夹具 |
| M10 记忆 | 独立 CLI/MCP、v1 → v2 热备迁移、Vault 规则索引与遗忘撤回通过本地回归。生产主入口 646,352 B | 消融在 18 条与 78 条噪声记忆夹具上离线运行，外部请求为 0。真实 Provider 缓存折扣和模型成本待测 |
| Windows 预览交付 | Windows 11 使用本地 Feed 和 M10 启动器桥接验证 M9.5 → M10 原地升级。锁文件时拒绝覆盖，篡改时删除 `.part`，升级前热备两库。新版启动 HTTP 200，16 个旧资源退场，卸载保留数据 | M9.5 客户端首次升级直接运行 M10 安装包。线上 Releases Feed 与全新裸机 Windows 10 尚未实测。安装包未代码签名 |
| 真实模型代码任务（M7） | `qwen4-max` 在 `python-slugify` 分三段续跑（12 次请求，缓存命中 29.24%），产物通过独立 Docker 回归与新增 8/8 项验收 | 模型段触发授权预算门禁停止；尚未证明跨项目的稳定自主完成率 |
| 提示词缓存优化（M8.6） | 10 轮混合任务的 19 个可比较请求中，本地离线前缀平均匹配率由 89.82% 升至 100.00%。前端分别显示前缀稳定率与 Provider 缓存用量 | Anthropic、百炼、OpenAI 与 DeepSeek 请求格式已完成离线验证。实机缓存命中率与计费仍待验证 |
| M9 任务闭环 | 18 项本地基准中，M8.6 和 M9 均通过 8/8 项正常任务。M9 拦住 6/6 次虚假完成和 3/3 次语义停滞，37 个可比较前缀均为 100% | 使用确定性模型回放，固定检查实际运行于 Docker。未运行付费模型或服务端缓存压测 |
| M8 多模态与办公预览 | Windows Edge 验证 1440px 亮暗主题及 390px 暗主题、办公文档联动与更新后的无闪烁刷新 | 图片 Provider 双协议与缓存断点通过离线契约验证。实机缓存复验因本机缺少可用凭据跳过 |
| M8.5 主题与长对话阅读 | Windows 11 Edge 验证 1440px 和 390px 的 Axis 默认、深空黑曜与白昼冷晶。覆盖刷新持久化、代码顶栏 0px 贴顶和右键办公预览。合体版在两种宽度下验证黑曜棱镜浅水试管悬停浮层同时显示缓存命中率和前缀稳定率 | 使用生产构建、本机 Python 运行时与离线 Provider 夹具 |

---

## 产品主线与学术归档

产品源码统一维护在 `main`。本科毕业设计《基于大语言模型的技能演化系统的设计与实现》的公开冻结历史由不可变标签 [`academic/thesis-freeze-2026-11-02`](https://github.com/startuo/Axis-EVO/tree/academic/thesis-freeze-2026-11-02)（`12c789b`）独立保存，核心目录 `src/axis_evo/` 保持零改动；也可在工作台内打开「毕业设计只读展示」查看公开研究记录与证据局限。
