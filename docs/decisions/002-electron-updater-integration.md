# ADR 002　Electron 安装与更新契约

发布版本契约已实施。更新接管、安装目录保护与真实升级待联调验收。

## 已核对的契约

| 项目 | 当前证据 |
| --- | --- |
| 安装器大小 | 并行交接的 `Axis-Evo-0.2.0-preview.1-Setup.exe` 为 188,906,922 B，约 180.16 MiB。 |
| 旧更新器 | `web_api/updater.py` 校验 Feed 中的 128 MiB 上限，`desktop/windows/AxisLauncher.cs` 也独立校验 128 MiB。 |
| 命令和宿主 | NSIS 宿主接收 `AXIS_APPLY_UPDATE`，使用 `/S` 和 `/D=`。Electron SFX 使用 `--silent` 和 `--dir=`。Electron 启动路径目前负责启动阶段和就绪，缺少对应的更新信号处理。 |
| Feed 生产 | 旧 NSIS 构建脚本生成 `latest.json`。Electron SFX 打包链缺少匹配的 manifest 生产者。 |
| 版本来源 | `web_api/release-meta.json` 驱动 Electron 主进程与预加载、包内应用版本、后端和安装器。Electron 对默认及显式 Feed 都传宿主版本；旧启动器无版本参数时使用后端发布元数据。Windows 打包校验 ASAR 应用版本并记录摘要，SFX 与 Velopack 复核后再封装。 |
| 数据目录 | 并行交接中的 Electron 默认状态根是 `%LOCALAPPDATA%\Axis-Evo\Preview`，Python SQLite 数据位于其 `data` 子目录。默认安装根 `%LOCALAPPDATA%\Axis-Evo` 会被现有卸载实现递归删除，包含默认状态根。 |
| 升级前热备 | Python 在交接前检查存在的 Agent、记忆和 Runtime SQLite 库，各自取得一致的快照并通过完整性检查。任一库失败都会拦截交接。后续宿主仍需保证备份位置在升级和卸载期间可用。 |

## 建议的契约

1. 由 `web_api/release-meta.json` 提供版本与发布通道。Feed 为具体宿主和安装器格式声明能力，发布时记录实际字节数、SHA-256、安装器名称、来源与数据兼容下限。
2. 保留 NSIS 命令和 128 MiB 兼容规则。Electron SFX 独立使用 256 MiB 作为待实测的初始上限。双方以精确大小和摘要验收，超过上限或实物与 Feed 不符都应拒绝。
3. Electron 在确认选中 SFX、目标路径与摘要后，先收口后端写入，再由宿主启动正确的静默升级命令并记录结果。已下载、已交接、安装结束分别留痕。
4. 安装目录与持久数据目录使用无包含关系的默认路径，迁移既有目录时先验证数据与凭据可恢复。卸载按安装拥有的文件清单删除，验收时验证数据与用户文件都保留。

## 放行证据

在隔离 Windows 环境验证旧 NSIS 与 Electron 的 Feed 匹配、大小与签名策略、空环境启动、真实 SFX 安装和同版本链升级。备份和恢复覆盖 `runtime.sqlite3`、Agent 与记忆持久库，以及凭据索引和系统保险库中的同一用户引用。默认与自定义路径都应做卸载保留数据测试，自定义路径放置独立哨兵文件。失败升级应留下可诊断结果并能重新启动或恢复。当前治理收到的是实际安装器体积与源代码审查证据。
