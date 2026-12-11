# ADR 002　Electron 安装与更新契约

发布版本与 SFX 安装文件归属已实施。Electron 自动更新接管、正式 Feed 与跨宿主迁移待联调。

## 已核对的契约

| 项目 | 当前证据 |
| --- | --- |
| 安装器大小 | 并行交接的 `Axis-Evo-0.2.0-preview.1-Setup.exe` 为 188,906,922 B，约 180.16 MiB。 |
| 旧更新器 | `web_api/updater.py` 校验 Feed 中的 128 MiB 上限，`desktop/windows/AxisLauncher.cs` 也独立校验 128 MiB。 |
| 命令和宿主 | NSIS 宿主接收 `AXIS_APPLY_UPDATE`，使用 `/S` 和 `/D=`。Electron SFX 使用 `--silent` 和 `--dir=`。Electron 启动路径目前负责启动阶段和就绪，缺少对应的更新信号处理。 |
| Feed 生产 | 旧 NSIS 构建脚本生成 `latest.json`。Electron SFX 打包链缺少匹配的 manifest 生产者。 |
| 版本来源 | `web_api/release-meta.json` 驱动 Electron 主进程与预加载、包内应用版本、后端和安装器。Electron 对默认及显式 Feed 都传宿主版本；旧启动器无版本参数时使用后端发布元数据。Windows 打包校验 ASAR 应用版本并记录摘要，SFX 与 Velopack 复核后再封装。 |
| 数据目录 | Electron 默认状态根为 `%LOCALAPPDATA%\Axis-Evo\Preview`，Python SQLite 数据位于其 `data` 子目录。SFX 将安装根下的 `Preview` 保留给运行时。 |
| SFX 安装文件归属 | 安装成功后在 `Uninstall.exe` 中原子发布与安装根绑定的文件清单及摘要。升级替换载荷中的同名程序路径，清理上一版退场文件时核对摘要。卸载也按清单和摘要清理，保留未登记文件、用户改过的退场文件及现存目录。 |
| SFX 恢复与并发 | 没有归属清单的旧 SFX 可用新版原位覆盖，旧状态和没有归属记录的退场文件保留。新版卸载需要有效清单。逐文件替换后才发布新清单，处于部分升级时可重试同一安装包。同一 Windows 会话中的 SFX 串行修改安装文件和固定系统入口。 |
| 升级前热备 | Python 在交接前检查存在的 Agent、记忆和 Runtime SQLite 库，各自取得一致的快照并通过完整性检查。任一库失败都会拦截交接。后续宿主仍需保证备份位置在升级和卸载期间可用。 |

## 建议的契约

1. 由 `web_api/release-meta.json` 提供版本与发布通道。Feed 为具体宿主和安装器格式声明能力，发布时记录实际字节数、SHA-256、安装器名称、来源与数据兼容下限。
2. 保留 NSIS 命令和 128 MiB 兼容规则。Electron SFX 独立使用 256 MiB 作为待实测的初始上限。双方以精确大小和摘要验收，超过上限或实物与 Feed 不符都应拒绝。
3. Electron 在确认选中 SFX、目标路径与摘要后，先收口后端写入，再由宿主启动正确的静默升级命令并记录结果。已下载、已交接、安装结束分别留痕。
4. 跨宿主迁移先决定默认安装目录与数据根是否迁移，并验证数据、凭据、注册表与快捷方式可恢复。旧 NSIS 和 SFX 使用不同的默认目录及卸载注册项，显式选中同一个目录还会竞争同名卸载器。

## 放行证据

真实 SFX 在隔离 Windows 目录通过安装、原位升级和卸载，覆盖默认布局、自定义路径、本地 SQLite 与用户文件、锁定文件重试和实际 Electron 包文件。旧 NSIS 的前端资产清理由实际辅助程序验证。

正式放行仍需验证匹配的 Feed、签名策略、Electron 正常启动与更新交接、实际系统入口和跨宿主迁移。备份与恢复覆盖 `runtime.sqlite3`、Agent 与记忆持久库，以及凭据索引和系统保险库中的同一用户引用。
