# Axis-Evo Windows Preview M10

安装程序面向 Windows 10/11 x64，版本为 **0.1.0 Preview M10**。安装包未签名。下载后可用随包的 SHA-256 校验文件。

## 安装和使用

1. 运行 `Axis-Evo-0.1.0-Preview-M10-Setup.exe`。安装范围为当前 Windows 用户，默认程序位置为 `%LocalAppData%\Programs\Axis-Evo`。可在安装时选择其他目录。
2. 从开始菜单打开 **Axis-Evo**。启动窗口在本机随机可用的回环端口运行服务，工作台在默认系统浏览器中打开。可从启动窗口再次点击「打开工作台」。
3. 在「设置 → 工作区」输入已有文件夹的绝对路径，选择权限并确认授权。在「设置 → 模型连接」配置模型，再从 Work 发起任务。内置 DeepSeek 登记使用 Windows 凭据管理器。
4. 关闭 **Axis-Evo 启动窗口**或点击「退出 Axis-Evo」可停止服务。单独关掉浏览器标签页时，本地服务继续运行。

安装包包含应用和 CPython。启动基本工作台无需安装 Python、Node.js、Git、Docker 或 Edge 扩展。

- 隔离命令和固定项目验证需要本机 Docker Desktop 的 Linux 引擎和已授权镜像。Docker 不可用时，界面显示禁用状态。[Docker Desktop Windows 安装指南](https://docs.docker.com/desktop/setup/install/windows-install/)
- Edge 扩展可选。可在 Edge 手动加载安装目录内的 `app/browser/edge-extension`，然后在「技能 → Edge 浏览器」查看连接状态和已附加标签页。
- 自定义 Provider、代理路由和本地模型网关使用管理员配置文件 `%LocalAppData%\Axis-Evo\Preview\network.json`，使用受支持的配置引用。普通 DeepSeek 设置直接在界面完成。[Provider 连接约定](AGENT_PROVIDER.md)

## 数据和升级

数据位于 `%LocalAppData%\Axis-Evo\Preview\data`，启动失败日志位于同级的 `startup.log`。工作区文件保存在原目录。首次启动复用 Runtime 初始化及校验，已有数据库损坏或结构不匹配时停止启动。

覆盖安装前先关闭启动窗口。卸载入口在 Windows「已安装的应用」或「开始 → Axis-Evo → 卸载 Axis-Evo」。卸载只移除安装时登记的程序文件与快捷方式，保留用户数据、工作区、凭据和未登记的文件。开发工作树与安装版使用不同的数据目录。需要迁移时使用明确的备份流程。[存储和启动约定](WORKBENCH_SETUP.md)

从正式 M6.1、M7、M7.1、M8 或 M9.5 原路径覆盖升级时，安装器按版本清单清理已退场前端资源。随 M10 安装的 `app/install-manifest.json` 供后续安装器核对旧资源。旧资源被占用时，检查在复制前结束，关闭占用程序后可重试。

在 M10 中，打开「设置 → 版本与更新」，依次执行「检查更新」「下载并校验」和「重启并安装更新」。确认重启后，应用在原数据目录的 `backups/pre-update-*` 下热备已有的 `agent.sqlite3` 和 `memory.sqlite3`，退出工作台后启动安装器。从 M9.5 首次升级时，先退出 M9.5，再手动运行 M10 Setup。更新验收使用隔离安装和本地 Feed。

## 独立记忆与 Vault 桥

Setup 和 `Axis-Memory-0.1.0-Preview-M10-win-x64.zip` 均包含 `axis-memory.exe`。操作本地库时，用 `--scope global` 指定全局作用域，或用 `--workspace` 指定工作区 ID。传入 `mcp` 即以同样的作用域启动 stdio 服务。`--db` 接受独立 SQLite 文件路径，适合使用临时库试用。

`export-vault --vault <目录>` 写入该 Vault 下的 `Axis-Memory-Export`，只导出打开 Vault 导出权限的已确认条目。`import-vault-rules --vault <目录> <规则路径>` 将规则文件或目录登记为只读待审参考。Vault 配置目录和原笔记保持原样。路径含符号链接或 junction 时拒绝访问。

## 构建和复核

在 Windows x64 开发机上准备普通 CPython 3.11+、`uv`、Node.js 22.12+、npm，以及 Windows 提供的 .NET Framework 4.x C# 编译器。执行以下命令。

```powershell
python desktop/windows/build.py --build-memory-standalone
```

产物默认写到 `.local/m10-build`，包含 Setup.exe、`latest.json`、独立便携包和 `SHA256SUMS.txt`。可用 `--output` 选择新的目录。构建固定 CPython 3.13.17 x64 便携运行库、NSIS 3.11 和带 SHA-256 的 Windows Python 依赖，并编译前端与启动器。重复构建使用 `--skip-npm-ci` 时，构建器核对 Node、锁文件以及依赖树后仍运行生产构建与许可证收集。[CPython 发行记录](https://www.python.org/downloads/release/python-31317/) / [NSIS 源分发](https://sourceforge.net/projects/nsis/files/NSIS%203/3.11/)

图标源为轻量透明标徽 `web/public/axis-mark-light.png`，SHA-256 为 `76ec46b84f59857e3df68751353ad98774998866ee67925b8bf5d78d38b4256f`。Windows 构建生成多尺寸图标。许可材料位于安装目录内的 `app/licenses`、`runtime/packages` 和相应组件目录。[版本与验证摘要](../CHANGELOG.md)
