# Axis-Evo 架构

Axis-Evo 以 Electron 托管原版 `web/` Workbench，由 Python 后端在回环地址提供同源页面和认证接口。`src/axis_evo/` 固定于论文基线 `12c789b187a6bf8332b8d5222d00cc0702d4bdc8`，产品层通过既有接口读取和调用 Core。`web_api/agent_store.py` 保持本阶段进入时的实现与持久化契约。

```mermaid
flowchart TD
    E[Electron 主进程] -->|启动与关闭| R[Python 运行时装配]
    E -->|加载本机 Web 地址| W[原版 Workbench]
    W -->|预加载桥接| E
    W -->|同源 HTTP| H[Workbench 与 Runtime HTTP]
    R --> H
    H --> S[Agent、会话与产品服务]
    S --> P[Provider 配置和网络授权]
    S --> D[领域存储与 SQLite 预检]
    P --> V[凭据管理器与操作系统保险库]
    P -->|选定能力| J[隔离模型进程]
    S -->|冻结接口| C[学术 Core]
    S -->|文件交付指令| F[隔离交付进程]
```

## 模块职责和公共入口

| 区域 | 公共入口和职责 |
| --- | --- |
| 桌面宿主 | `apps/desktop` 启动 `examples.windows_preview`，托管 Web 窗口和进程生命周期。Web 通过 `window.axisDesktop` 使用预加载公开的宿主能力。品牌 SFX 由 `pack:installer` 生成，Velopack 是另一个打包入口。 |
| Web 产品界面 | `web/` 持有 Workbench 和三套主题。布局与表现状态留在 Web。`retained/lib/browserData.ts` 和 `workspaceData.ts` 提供响应读取和校验，由各自的客户端直接复用。 |
| 后端装配和 HTTP | `web_api/app.py` 装配依赖。`workbench_http.py` 负责 HTTP 基础传输和静态资源，`runtime_http.py` 负责 Runtime 路由与会话接纳，`agent_http.py` 分发 Agent 路由。会话在入口和写请求读取完 body 后分别检查时效。 |
| Agent 与交付 | `AgentService` 负责 Agent 回合协调与取消，模型子进程返回有界候选。交付子进程写入 Core 账本，`CollaborationService` 复核账本后发布终态和回执。 |
| Provider | `ProviderStore` 维护版本化配置，`provider_network.py` 负责传输和代理准入，`BackendCredentials` 管理密钥。`agent_model_worker_authority.py` 将选中 Provider 的连接权限传给 Agent、Verifier、Agent 演化及 retained Reply。旧 Runtime 与项目演化仍使用各自的严格管理员契约。 |
| 评估与演化 | `agent_evaluation_inputs.py` 捕获评估材料，`agent_evaluation_runner.py` 运行评估并产生证据。`EvolutionSupervisor` 为项目演化先分配队列容量，意图落盘后才允许进程启动。子进程入口是 `evolution_worker.py`，共享描述由 `ProcessSupervisor` 生产。Gate 策略标识由 `agent_evolution_policy.py` 提供。 |
| 数据预检与维护 | `runtime_storage.py` 负责预检、初始化、备份和离线升级。`sqlite_schema.py` 提供 schema 比对和 SQLite 临时命名空间核验，具体迁移、表语义和保留名由各领域拥有。 |

## 状态写入所有权

| 状态 | 权威写入者 | 读取契约 |
| --- | --- | --- |
| Agent 回合与文件工作回执 | `AgentService` 经 `AgentStore` 写入持久事实 | HTTP 查询已持久化结果。进程内取消信号和锁用于同一回合的协调。 |
| 协作交付与不确定结果 | `CollaborationService` 写入协作存储 | `UNKNOWN` 表示目前无法确认副作用。恢复以持久事实和显式证据为准。 |
| Workspace 信息、来源授权与记忆偏好 | `AgentWorkspaces` 将设置、附加来源及撤销写入 Agent 账本。记忆存储写入自己的偏好记录 | 工作区列表和单项详情使用同一投影。材料解析读取当前授权并核对文件系统身份。撤销状态由该工作区各可见来源的最新撤销记录判定。历史 `evolutionMode` 的兼容读取见 ADR 001。 |
| Agent Workspace 演化模式与审批版本 | `AgentEvolution` 写入 `evolution_policy`，`agent_evolution_policy.read_policy` 处理读取 | 专用端点与 Workspace 兼容字段使用同一策略写入者。无策略记录的普通 Workspace 默认为 `OBSERVE`，内部评估 Workspace 默认为 `OFF`。 |
| Provider 配置与激活指针 | `ProviderStore` 写入 `runtime.sqlite3` | 配置是不可变版本，历史快照保持原有摘要。编辑和激活时在写事务内核对 `expectedRevision`。默认指针仍引用配置 ID。进入对话前核对激活回执的 ID、版本和配置摘要。 |
| Provider 密钥与凭据引用 | `BackendCredentials` 写入 OS 保险库和非密钥索引 | 创建和编辑先通过配置及数据库写入约束，再保存密钥。子进程仅接收所选凭据的能力。 |
| Runtime 和 retained 会话 | `runtime_service.py` 与 `conversation_store.py` 按各自契约写入 | Runtime 详情在同一 Web SQLite 快照内读取线程、监督记录与读策略回执。Core 事实和进程观测随后按各自契约读取。 |
| retained Reply | `conversation_replies.ReplyService` 与同模块的终态提交函数 | 子进程返回候选结果，父进程提交终态与回执。 |
| Edge 连接、绑定与浏览器回执 | `EdgeBridge` 拥有进程内连接和绑定，`BrowserStore` 负责持久化意图与回执 | UI 根据浏览器客户端契约展示授权与回执。 |
| 本机展示偏好 | `web/src/lib/appearance.ts` 管理活动偏好。Electron 主进程独占 `electron-window.json` 的跨端口持久化 | `settings.get` 和 `settings.set` 读写同一份偏好。浏览器使用 `axis.appearance.v1`，桌面每次导航先从宿主恢复，`axis.theme.v1` 仅投影生效的明暗值并兼容旧记录。 |
| 产品发布标识 | `web_api/release-meta.json`，由 Python `release_meta.py` 和 Electron 构建读取 | Windows 打包同时投影应用版本及 PE 元组，以 ASAR 摘要绑定下游封装。安装器与更新 Feed 的宿主契约见 ADR 002。 |
| 桌面更新 | `web_api/update_feed.py` 定义清单、格式及容量，两个构建器与客户端下载共用。`DesktopUpdater` 独占本进程的候选版本、下载结果与待重启状态 | `examples.windows_preview` 根据启动参数选择 Feed 和交接能力。Web 只展示后端返回的状态。NSIS 保留安装交接，Electron 仅提供独立 SFX 下载校验。 |
| Electron SFX 安装文件 | `InstallOwnership` 将安装根、相对路径与文件摘要写入 `Uninstall.exe` | 升级和卸载凭清单及摘要清理程序文件。安装载荷拥有同名程序路径，`Preview` 属于本地运行时。Windows 路径核验由两类安装器共享。 |

灵活 Provider 支持任意合规的 HTTP 或 HTTPS Base URL，支持选中凭据、回环无密钥和保存前模型目录发现。直连、系统 HTTP 代理和自定义 HTTP 代理使用现有传输。要求通过 TLS 连接代理的配置可读取和编辑，实际发起请求前返回 `endpoint_policy`。

## 可执行验证

宿主可以从 Web 源码直接引入 `web/src/protocol/appearance.ts` 和 `web/src/protocol/desktop.ts`。前者定义偏好、旧格式转换和按源缓存，后者约定预加载桥。两者只能相互引用且不能构成环路。桌面壳不引入 React 页面或客户端，Web 通过桥调用宿主。

```powershell
python tools/check_architecture.py
python tools/check_architecture.py --dot
npm --prefix web ci
node tools/check_typescript_architecture.mjs --dot
npm --prefix web run typecheck
npm --prefix web run test
npm --prefix web run build
pnpm install --frozen-lockfile
pnpm --filter @axis/desktop typecheck
pnpm --filter @axis/desktop build
```

Python 守卫检查冻结 Core 的提交、暂存及工作区差异，检查 Python 产品导入环路和关键依赖方向。发布标识层独立于产品运行时，更新清单只读取发布标识、基础 JSON 契约与记忆库版本。TypeScript 守卫依据语法树检查产品源码依赖及环路，并拦截 Web 对 Node、Electron 和桌面壳源码的导入。架构 CI 从完整 Git 历史运行两道守卫并构建 Web。本机 pytest、Vitest、Windows 安装与升级分别提供各自的验收证据。

## 决策记录

- [SQLite 核验与状态写入所有权](decisions/001-storage-and-state-authority.md)
- [Electron 安装与更新契约](decisions/002-electron-updater-integration.md)
