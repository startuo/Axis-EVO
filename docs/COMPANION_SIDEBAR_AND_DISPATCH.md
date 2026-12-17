# 伴随侧边栏与 axis-dispatch

主智能体通过本机 stdio 发出任务，Axis-Evo 在已授权的工作区运行。外部委派产生文件改动前，用户逐项在桌面侧边栏决定是否放行。委派使用工作台当前选择的模型，接入真实模型后可能产生费用。

## 从一条任务开始

1. 启动带有桥接功能的 Axis-Evo 桌面版。在完整工作台授权办公目录，选择模型。只读目录可用于资料汇总，生成新文件需要可写目录。
2. 在可信源码根目录用 Python 3.11 或更高版本运行 `python -m web_api.dispatch_mcp config`。命令向标准输出打印两段独立配置，不读取令牌、不改宿主设置。将需要的服务条目合并进对应客户端，保留原有服务。
3. 让主智能体调用 `axis_workspaces_list`，按名称和权限核对目标，使用返回的 `id` 作为 `workspaceId`。调用 `axis_task_submit`，例如把 `prompt` 设为“将本周会议纪要整理为行动项，写入行动项.xlsx”，将 `clientLabel` 设为 `Codex`。保存返回的 `taskId`。
4. 通过 `axis_task_status` 轮询。遇到 `AWAITING_APPROVAL`，切换到 Axis 侧边栏的对应工作区，检查操作与目标路径后点击批准或拒绝。每次点击只处理一项。任务终止后用 `axis_task_result` 取回回执。在侧边栏点击文件可核对内容节选，点击任务标题可回到完整对话。

### 本机接入示例

示例假设源码在 `C:/tools/axis-evo`，解释器在其虚拟环境内。实际安装位置以 `config` 输出为准。`-P` 避免把主智能体的当前目录置于模块搜索路径开头。启动命令为 `python -m web_api.dispatch_mcp [--state-dir <path>] mcp`。

[Codex 的 config.toml](https://developers.openai.com/codex/mcp/) 使用独立的服务表。

```toml
[mcp_servers.axis_dispatch]
command = "C:/tools/axis-evo/.venv/Scripts/python.exe"
args = ["-B", "-P", "-m", "web_api.dispatch_mcp", "mcp"]
env = { PYTHONPATH = "C:/tools/axis-evo" }
```

[Antigravity 的 MCP JSON](https://antigravity.google/docs/build-plugins/) 使用本地 stdio 服务条目。

```json
{
  "mcpServers": {
    "axis-dispatch": {
      "command": "C:/tools/axis-evo/.venv/Scripts/python.exe",
      "args": ["-B", "-P", "-m", "web_api.dispatch_mcp", "mcp"],
      "env": { "PYTHONPATH": "C:/tools/axis-evo" }
    }
  }
}
```

桌面和客户端必须使用同一账户、同一状态目录。示例通过环境变量 `AXIS_STATE_DIR` 或 Windows 默认值 `%LOCALAPPDATA%/Axis-Evo/Preview` 定位。若客户端没有继承这些变量，可用 `python -m web_api.dispatch_mcp --state-dir "C:/AxisData/Preview" config` 指定与桌面一致的目录。生成器会把绝对状态目录放入启动参数。请将状态目录放在版本库外，不要复制发现文件或令牌。

## 窗口与内容

`electron-window.json` 保留工作台的普通矩形 `x/y/width/height` 与 `maximized`。进入侧边栏先记录普通矩形，停靠和调宽不覆盖它。返回时根据可用显示器恢复普通矩形及最大化状态。

| 字段 | 默认值 | 约束 |
| --- | --- | --- |
| `windowMode` | `workbench` | `workbench` 或 `sidebar` |
| `sidebarWidth` | 420 | 内容区宽度 360–560 DIP，拖动边缘后防抖保存 |
| `sidebarAlwaysOnTop` | `true` | 仅在侧边栏应用浮动置顶 |
| `sidebarEdge` | `right` | `left` 或 `right`，取当前显示器工作区的全高 |

顶栏和托盘可切换模式及置顶。全局快捷键 `CommandOrControl+Alt+A` 可呼出、聚焦或隐藏已聚焦的侧边栏。注册失败时保留按钮与托盘，退出时注销。预加载桥只在受信主帧受理 `getWindowMode`、`setWindowMode`、`getAlwaysOnTop` 和 `setAlwaysOnTop`。订阅 `onWindowModeChange(listener)` 返回取消订阅函数。

- **任务与审批** 按当前工作区轮询最近 24 轮，过滤副会话和隔离评价。外部来源单独标记。预览先比对 SHA-256。快捷指令走普通本地会话。
- **Skill 库** 重新读取现有体检快照、待审提案及最近的隔离对照。活跃范围依据启用配置，元数据 Token 为静态估算。此操作不会重扫宿主目录或采用候选版本。
- **知识与记忆** 可检索已确认记忆、确认或遗忘候选。Vault 数量来自当前工作区的只读导入记录，不代表实时同步，不写入 Vault。
- 浏览器可用 `?windowMode=sidebar#/agent` 预览布局。该参数不授予桌面审批权限。

## 派单协议 v1

每行一个 UTF-8 JSON-RPC 2.0 消息，含换行不超过 64 KiB，支持字符串和整数请求 ID。先 `initialize`，再 `tools/list` 与 `tools/call`。工具参数禁止未知字段。三个 GET 工具标有 `readOnlyHint`。下表路由均以 `/api/dispatch` 开头。

| 工具 | HTTP | 输入与结果 |
| --- | --- | --- |
| `axis_workspaces_list` | `GET /workspaces` | 空对象。列出已授权共享的非评价工作区，仅含 id、name、authority、revisionProfileBound、evolutionMode |
| `axis_task_submit` | `POST /tasks` | 必填 workspaceId 和 prompt，可选 title、clientLabel。新建独立对话，异步返回 taskId、conversationId、workspaceId、status |
| `axis_task_status` | `GET /tasks/{taskId}` | 仅 taskId。返回阶段、来源、是否待审批及操作摘要，省略审批标识 |
| `axis_task_result` | `GET /tasks/{taskId}/result` | 仅 taskId。终态返回脱敏摘要、artifacts 和 receipt。未结束返回 TASK_NOT_FINISHED |
| `axis_task_cancel` | `POST /tasks/{taskId}/cancel` | 仅 taskId，HTTP 请求体为空对象。协作式停止，已生效的文件操作不会被撤销 |

工作区 ID 为 `workspace_` 加 32 位小写十六进制字符，任务 ID 为 `turn_` 加 32 位小写十六进制字符。非空字符串 prompt、title、clientLabel 上限分别为 12000、80、40 个字符。来源固定为 `external_dispatch`。clientLabel 默认为 MCP，属于调用方自报信息，不能作为认证或客户端隔离依据。

`RUNNING` 包含排队。需要文件变更时进入 `AWAITING_APPROVAL`。最终状态有 `COMPLETED`、`FAILED`（含拒绝、策略阻断和超限）、`CANCELLED` 与 `HALTED_UNKNOWN`。最后一种需要核对原操作，禁止自动重放。取消后仍需轮询终态。文件回执含相对路径、sizeBytes 和 sha256。执行回执含 code、basis、calls 和 successful。模型结束与交付物内容验收分别判断。

## 凭据与审批边界

- 仅桌面运行时启动时原子替换 `<state_dir>/dispatch-bridge.json`，字段为 version、pid、origin、token、startedAt。每次启动生成独立的 256 位随机令牌。Windows 使用当前用户 DPAPI 封装并核对进程与地址，其他平台检查文件属主和私有权限。正常退出时撤销并仅清理本次记录。
- MCP 每次调用核对发现文件、存活进程和固定的 `http://127.0.0.1:<port>`，不跟随重定向、不使用系统代理。桥接路由校验来源地址、Host 和单个 Bearer 头，使用常数时间比较，拒绝 Cookie 与浏览器 Origin。桌面离线、进程过期或令牌无效时工具返回 `isError: true` 与 `AXIS_DESKTOP_OFFLINE`。若提交期间连接中断，先在侧边栏核对任务，避免重复派单。
- 只能访问仍获授权的工作区及其外部委派任务。不接受工作区路径、模型覆盖、现有对话 ID、宿主斜杠指令或任何审批字段。无创建工作区、修改设置、读取凭据或审批路由。外部委派禁用任意命令与浏览器工具。已有固定检查仍按原项目策略执行。
- 每次写入、修改、建目录、移动或删除均先验证参数与写权限，再记录工具及参数指纹、相对路径和一次性审批 ID。覆盖、移动和删除显示高风险。等待期间不提交写入意图。审批时间计入本轮 1200 秒时限。批准后仍检查取消、授权版本、路径、写入围栏及原有文件条件。拒绝、过期或重复决定不能放行。
- 侧边栏通过受会话、同源和 CSRF 校验的工作区接口提交决定。只有 Electron 主进程在侧边栏模式下对本机主帧发出的指定审批 POST 附加独立的临时证明。此证明不进入发现文件、预加载 API 或 MCP。派单令牌无法批准，浏览器预览也无法批准。
- 共享同一账户的客户端若知道某个外部 taskId，可查询或取消该委派。只向可信本地客户端开放。此机制限制桥接接口的权限，无法抵御已控制当前操作系统账户或桌面进程的程序。
