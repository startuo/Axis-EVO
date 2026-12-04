<p align="center">
  <img src="docs/assets/Axis.png" alt="Axis-Evo" width="100%">
</p>

<h1 align="center">Axis-Evo</h1>

<p align="center">
  本地优先的通用 AI Agent 桌面工作台，面向代码与文档交付，提供可核验执行证据、显式审查工作流、自由多模型接入与受控 Skill 演化。<br>
  <sub>Local-first AI agent desktop workbench for code and document delivery, with auditable execution evidence, explicit review, flexible model connectivity, and controlled skill evolution.</sub>
</p>

<p align="center">
  <img alt="Version" src="https://img.shields.io/badge/version-0.2.0--preview.1-1c1b18?style=flat-square">
  <img alt="Platform" src="https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-376db0?style=flat-square">
  <img alt="Stack" src="https://img.shields.io/badge/stack-Electron%2045%20%2F%20Python%203.13%20%2F%20React%2019-5aa878?style=flat-square">
  <a href="https://github.com/startuo/Axis-EVO/tree/academic/thesis-freeze-2026-11-02"><img alt="Academic Freeze" src="https://img.shields.io/badge/thesis%20freeze-12c789b-7c56d4?style=flat-square"></a>
</p>

---

## 界面一览

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/preview-work-light.png" alt="Axis-Evo 暖纸墨工作台（无边框一体化顶栏）" width="100%">
      <br><sub><b>暖纸墨工作台</b>：无边框 44px 一体化控制栏、居中命令框（Ctrl K）与积云背景</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/preview-work-dark.png" alt="Axis-Evo 暗色工作台" width="100%">
      <br><sub><b>暖黑曜暗色主题</b>：原版暗色工作台与透明原生窗口控件融合</sub>
    </td>
  </tr>
  <tr>
    <td colspan="2" align="center">
      <img src="docs/assets/axis-evo-workbench.png" alt="Axis-Evo 三栏任务交付与右侧办公文档预览" width="100%">
      <br><sub><b>三栏任务交付与审查</b>：SHA-256 产物卡片、右侧 Excel / Word / PDF / 代码实时预览、推理强度与缓存状态</sub>
    </td>
  </tr>
  <tr>
    <td width="58%" align="center">
      <img src="docs/assets/preview-model-connect.png" alt="DSH 风格自由模型接入" width="100%">
      <br><sub><b>自由模型接入</b>：任意 Base URL、四协议切换、本机加密凭据库与系统/自定义代理</sub>
    </td>
    <td width="42%" align="center">
      <img src="docs/assets/preview-installer.png" alt="Axis-Evo 0.2.0 独立安装程序" width="100%">
      <br><sub><b>独立安装程序</b>：无边框暗金向导、SHA-256 载荷自校验与目录选择</sub>
      <br><br>
      <img src="docs/assets/preview-splash.png" alt="Axis-Evo 启动窗" width="84%">
      <br><sub><b>启动加载窗</b>：随本地运行时阶段推进实时同步</sub>
    </td>
  </tr>
</table>

---

## 核心能力

- **无边框桌面工作台（0.2.0 新增）**：Electron 45 承载原版 React 19 + Vite 8 工作台，去除系统白边标题栏，将侧栏头部、工作区状态、居中命令搜索框与 Windows 原生窗口控件融为一体；支持暖纸墨 / 暖黑曜 / 黑曜棱镜（Obsidian Prism）多套主题、系统托盘与原生目录选择器。
- **DSH 风格自由模型接入（0.2.0 新增）**：不再受固定端点白名单或环境变量限制。支持任意 HTTP/HTTPS Base URL 与自动路径补齐（OpenAI 兼容、Anthropic Messages、DeepSeek、通义千问 Token Plan、OpenRouter、硅基流动、Google Gemini、自定义中转站与本地 Ollama / LM Studio）；API Key 在页面内自由输入、覆盖更新或复用，统一加密存入 Windows 凭据管理器（支持 DPAPI 回退，绝不落盘明文到 SQLite）；支持系统代理 / 直连 / 自定义代理及保存前一键拉取 `/models`。
- **Work-First 三栏交付与文件预览**：同一工作区内完成任务发起、实时过程跟踪、显式 Git 审查（暂存 / 取消暂存 / 撤销 / 提交）、双层冻结 `AGENTS.md` 规范编辑，以及内置安全只读预览（DOCX / XLSX / PPTX / PDF / EPUB / RTF / EML / SQLite / 归档与媒体元信息）。
- **可核验执行与保守故障语义**：任务、工具意图、执行回执与交付产物写入追加式 SQLite；文件写入强制 `SHA-256` 版本核验；授权项目命令与固定验收运行在无网络、无宿主挂载的 Linux Docker 容器内；状态未确认的操作严格记为 `UNKNOWN`，重启或续跑绝不静默重放。
- **独立本地记忆与受控 Skill 演化**：`memory.sqlite3` 支持中文检索、冻结会话快照、候选审核、可追溯遗忘以及 `axis-memory` 独立 CLI / stdio MCP；AS-ASE 技能星图串联不可变 Skill 版本链、冲突体检与对照评估（复杂开放任务下的稳定增益仍持续验证中）。

---

## 快速开始

### 方式一：Windows 独立安装包（推荐）

运行 `Axis-Evo-0.2.0-preview.1-Setup.exe`（或解压 `Axis-Evo-0.2.0-preview.1-win-x64-portable.zip`）：

- 内嵌固定哈希校验的便携 CPython 3.13.17、全部运行依赖与原版 `web/dist`，无需本机预先安装 Python 或 Node.js。
- 安装程序无需管理员权限，默认安装到 `%LOCALAPPDATA%\Axis-Evo`（可在界面自由更改目录），自动生成桌面/开始菜单快捷方式与 `Uninstall.exe`。
- 安装包未进行商业代码签名，随附 `SHA256SUMS.txt` 供校验。

### 方式二：从源码运行桌面端

环境要求：常规 CPython 3.11+（Windows 不支持 Microsoft Store Python）、Node.js 22.14+ 与 pnpm 10+。

```powershell
# 1. 构建原版前端工作台
cd web
npm ci
npm run build
cd ..

# 2. 准备 Python 后端虚拟环境
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[web]"

# 3. 构建并启动 Electron 无边框桌面端
pnpm install
pnpm dev:desktop
```

如需仅以浏览器方式运行本地工作台（只监听 `127.0.0.1`）：

```powershell
.\.venv\Scripts\python.exe -m examples.agent_workspace --data-dir "$env:LOCALAPPDATA\Axis-Evo\Preview\data" --open-browser
```

如需本地重新打包独立安装程序与便携包（输出至 `apps/desktop/release/installer/`）：

```powershell
pnpm pack:installer
```

首次启动后，在 **设置 → 工作区** 授权目标目录，在 **设置 → 模型连接** 填入 Base URL 与 API Key（本地 Ollama 可留空）即可在 **工作台** 开始任务。项目命令与固定验收需本机 Docker Desktop Linux 引擎及授权镜像（未安装时自动禁用）。

---

## 项目结构

```text
Axis-EVO/
├── src/axis_evo/              # 冻结学术核心（12c789b）：事实账本、字节校验、检查点与 Skill 不可变版本链
├── web_api/                   # 产品后端：Agent Runtime、自由 Provider 通道、OS 凭据存储、记忆与 Docker 沙箱
├── web/                       # 原版前端工作台（React 19 + TypeScript + Vite 8 + Tailwind v4）
├── apps/desktop/              # 0.2.0 Electron 45 无边框桌面壳、启动窗、内嵌运行时打包与独立安装器
├── desktop/windows/           # 历史 M12 WebView2 / NSIS 参考实现与固定哈希依赖锁文件
├── browser/edge-extension/    # 可选 Microsoft Edge MV3 扩展（单次标签页读取与审批绑定）
├── examples/                  # 桌面与本地工作台启动入口
├── tools/                     # 架构与冻结核心自动守护脚本（check_architecture.py）
├── docs/                      # 架构文档、使用指南与 README 展示素材
└── CHANGELOG.md               # 版本更新日志
```

### 文档导航

| 文档 | 说明 |
| --- | --- |
| [架构边界与守护](docs/ARCHITECTURE.md) | 0.2.0 分层边界、冻结核心约束与可执行校验命令 |
| [Windows 预览指南](docs/WINDOWS_PREVIEW.md) | 安装、数据目录、独立记忆 CLI/MCP 与本地复核说明 |
| [Agent 工作区指南](docs/AGENT_WORKSPACE.md) | 工作区权限、Docker 沙箱与工具执行边界 |
| [模型连接说明](docs/AGENT_PROVIDER.md) | Provider 协议、代理策略与本地网关说明 |
| [Skill 演化说明](docs/SKILL_EVOLUTION.md) | 不可变版本链、反馈归因与对照评估流程 |
| [更新日志](CHANGELOG.md) | 各里程碑与预览版本的详细变更与验证边界 |

---

## 验证状态与已知边界

| 阶段 / 维度 | 当前状态 | 边界说明 |
| --- | --- | --- |
| `0.2.0-preview.1` 桌面框与自由模型 | `tools/check_architecture.py` 通过（`src/axis_evo` 0 差异）；前端 Vitest 22 文件 244/244 通过、Vite 8 构建通过；后端新增 `test_flexible_providers.py` 与 M7 组 59/59 通过；`Setup.exe` 通过隔离静默安装 → 独立启动 → 卸载闭环 | 本轮未运行全量 3,490+ 后端回归与商用代码签名；线上自动更新 Feed 仍待独立验证 |
| `M12` 全量基线 | 后端 3,490 通过 / 15 跳过，前端 21 文件 243 通过；双层冻结 AGENTS.md、只读办公/归档/EPUB/SQLite 预览与 Skill 批量体检 | 体检使用本地确定性评分；离线缓存匹配使用 PrefixProbe，真实计费折扣待实测 |
| `M10` 独立记忆 CLI / MCP | `memory.sqlite3` v1→v2 热备迁移、Obsidian 托管导出与只读规则卡通过本地回归 | 消融实验在离线夹具上运行（外部请求为 0） |
| 真实模型任务（M7） | `qwen4-max` 在 `python-slugify` 分三段续跑通过 Docker 回归与 8/8 项验收 | 尚未证明跨项目的稳定自主完成率 |

---

## 产品主线与学术归档

产品开发统一收口在 `main`。本科毕业设计《基于大语言模型的技能演化系统的设计与实现》的公开冻结历史由不可变标签 [`academic/thesis-freeze-2026-11-02`](https://github.com/startuo/Axis-EVO/tree/academic/thesis-freeze-2026-11-02)（`12c789b`）永久保存，核心目录 `src/axis_evo/` 保持零改动；工作台内也可通过命令面板打开论文只读展示页查看归档实证与局限。
