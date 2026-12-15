# Codex Skills Connect · Phase 1 契约 v1

本地引擎回答三个不同的问题。目录中有哪些技能，哪些技能在日志中留下了信号，哪些治理建议值得人工检查。它不运行 Skill 附带的代码，不请求模型，不连接宿主数据库，也不修改宿主配置。

## 启动与授权

Python 3.11 及以上可在源码根目录直接运行。

```powershell
python -m web_api.skills_connect scan
python -m web_api.skills_connect audit --days 60
python -m web_api.skills_connect audit --days 30 --json
python -m web_api.skills_connect inspect invoice
python -m web_api.skills_connect diff invoice --a codex --b agents
python -m web_api.skills_connect mode get
python -m web_api.skills_connect mode set STRICT_GATE
python -m web_api.skills_connect codex-config
```

独立安装时，在专用 Python 环境执行 `python -m pip install ./web_api/skills_connect`。构建需要 setuptools，运行只用标准库。确保 Codex 能在 PATH 中找到该环境的 `axis-skills`。先运行 `axis-skills scan`，再将 `axis-skills codex-config` 的输出手工加入宿主配置。

```toml
[mcp_servers.axis_skills]
command = "axis-skills"
args = ["mcp"]
```

该片段使用默认作用域。自定义作用域时，在启动器中给扫描、查询和 MCP 指定同一组参数。配置打印器不输出本机路径。首次扫描前打开的空账本 MCP 需在扫描后重启。

| 启动参数 | 授权范围 |
| --- | --- |
| `--codex-home` | 默认用户的 `.codex`。只读其 `skills/` 和 `sessions/**/*.jsonl` |
| `--agents-home` | 默认用户的 `.agents`。只读其 `skills/` |
| `--project` | 显式增加该项目的 `.agents/skills`、`.codex/skills` |
| `--archived` | 额外读 Codex 主目录的 `archived_sessions/**/*.jsonl` |
| `--db` | 独立 Axis 账本，默认在 LOCALAPPDATA 或用户的 `.local/share` 下的 `Axis-Evo/SkillsConnect/ledger.sqlite3` |

启动作用域由根目录列表和归档开关共同决定。请求不能指定路径、主机、作用域、会话文件或数据库。账本路径和 SQLite 边车不能落在宿主目录中。拒绝已有链接、重解析点和多硬链接文件。运行环境应由本机用户控制，文件系统检查无法抵御另一个本机进程在检查与打开之间恶意换盘。

只有 `scan` 刷新目录和观测。查询、桌面和 MCP 默认读取最近完成的扫描。最近一份快照的捕获时间表示版本首次记录时间，未变化的版本不重复写入。若日志持续追加，下一次扫描会重读变化的文件。

## 发现、版本和隐私

- 来源别名按 `codex`、`agents`、`project-agents`、`project-codex` 排列。类别为 custom、system、curated、backup。发现第一个含 SKILL.md 的目录即止，嵌套示例作为伴生文件。备份目录和缺少入口的叶目录单列。
- 入口支持 UTF-8 含可选 BOM，解析前 256 行中的 YAML 标量子集。支持简单名称、引号字符串、折叠及字面多行描述。检查缺失字段、空描述、重复字段、命名不符和子集语法错误。复杂 YAML、宿主禁用配置和运行时是否注入都不由该解析器证明。
- 单项最多 4096 个目录项，单文件 64 MiB，入口 2 MiB，目录内容合计 256 MiB。递归遇到链接、重解析点、超限、文件变化或读取失败，拒绝将不完整结果当作有效版本。此类记录的 bundle 为空。
- 目录哈希使用未改写的相对文件名，分隔符为 `/`，按 Unicode 码点排序。每个文件一行逻辑记录 `[relativePath, byteLength, sha256Hex]`。整个二维数组按 UTF-8 紧凑 JSON 编码，无 BOM、无尾换行，不转义非 ASCII，求 SHA-256 小写十六进制。空子目录、mtime、权限与绝对路径不参与。入口摘要覆盖原始字节，正文摘要覆盖移除 frontmatter 的 UTF-8 正文。留存清单为相对路径、长度和摘要，敏感或格式不合规的路径分量使用摘要别名。目录快照可以比对，不能据此还原文件内容。
- 同名组按目录哈希划分。一个变体为 IDENTICAL，多个变体为 FORK，同组相同的副本仍可建议去重。`crossRoot` 单列跨授权根的组，同根的精选副本不会充当跨根分叉。正文差异以摘要变化和词法差值表达，禁止返回源码行。
- 只读观测使用 session_meta.payload.id 的 SHA-256。缺少会话标识时用日志相对名摘要。时间统一转 UTC。只留可归属到合法目录的结构化事件。用户明确请求、带名称和路径的技能标签、结构化技能事件、成功读取回执分别为 EXPLICIT_REQUEST、SKILL_TAG、SKILL_EVENT、READ_RECEIPT。裸名称歧义跳过。读取要求受支持的命令、精确路径、同一 call_id 和成功回执。支持 response_item 的 function_call 与 custom_tool_call 及其输出，包括 value 包装的回执。开发者目录清单、助手回复、普通路径提及和失败回执不计。单行超过 4 MiB 或格式损坏时记录跳过数。封装命令、日志缺失或截断可能漏记，一条成功命令回执也不能证明技能被正确执行。
- 从不持久化会话原文、命令、输出、代码、描述原文或明文宿主路径。只保留技能标识、受限相对清单、摘要、数值统计、过滤后的触发词、原因码和观测字段。会话摘要可关联同一会话，账本仍属本地私有文件。

## 证据与测量口径

| 级别 | 解释 |
| --- | --- |
| E0_INSTALLED | 目录占位、备份、入口异常或无法形成完整快照 |
| E1_DISCOVERED | 通过静态发现检查。宿主实际加载状态未知 |
| E2_OBSERVED_ACTIVE | 近 N 天至少一条可归属的请求或读取信号。按技能、会话摘要、时间、信号类型去重 |
| E3_VERSION_BOUND | UNVERIFIED。日志没有把使用绑定到当时的目录哈希 |
| E4_VERIFIED | UNVERIFIED。没有独立验收回执 |
| E5_CONTROLLED_EVAL | UNVERIFIED。没有同条件对照 |

窗口默认 60 天，可选 1–3650 天。E2 的次数包括请求与读取两类信号，同一次任务可能产生多个信号。未见信号不等于未使用。上层证据不能由下层次数推断。

元数据估算对有效候选逐份统计 name 与 description，正文另计。连续 ASCII 字母数字下划线按一项，其余非空白字符各一项。可能含精选目录和未加载副本，无宿主 tokenizer 或计费测量。高占用未见激活指元数据不低于有效目录均值且窗口内观测为零。静态相似度使用 NFKC、小写、过滤停用词、英文词干和中英二元组的 Jaccard 系数，阈值 0.45，需有共同关键词。相同名称另行处理。

硬规则按归一化行去重，密度为每百个正文词法单位的硬规则数。脚手架占比来自重复或流程套话行的权重，排除硬规则。无硬规则、至少 12 个计分单位且占比达到 70% 标 RETIRE_CANDIDATE。其余达到 40% 或 2400 个计分单位标 BLOATED，其他为 LEAN。指标服务于人工分诊，不推断实际任务质量。

## SQLite v1

以 `ledger.py` 的 SCHEMA 为可执行 DDL。首次创建空库启用 WAL，所有连接启用 `foreign_keys=ON`。空库在事务中初始化 `schema_version(version)` 和 `PRAGMA user_version` 为 1。拒绝非本产品的非空库与不匹配版本。后续迁移需版本匹配、事务升级、同步更新两个标记，失败回滚。无账本的查询在内存中给出空视图。

| 表 | 列与约束 |
| --- | --- |
| skill_snapshots | id 主键，scope_id、skill_key、name、bundle_sha256、skill_md_sha256、body_sha256、file_manifest_json、host、scope、source_alias、category、file_count、total_bytes、metadata_tokens、body_tokens、health_status、hard_rule_count、scaffolding_ratio、keywords_json、issues_json、captured_at。触发器禁止更新与删除 |
| inventory | (scope_id, skill_key) 主键，snapshot_id 以组合外键指向所属版本。扫描事务整体更新，消失目录退出当前清单 |
| session_cache | (scope_id, file_id) 主键，mtime_ns、size、catalog、dropped。目录映射或解析版本变化时缓存失效 |
| skill_observations | scope_id、file_id、skill_key、session_hash、observed_at、signal_kind、host、evidence_level。关联 session_cache，删除或重读日志时级联替换观测。当前只发出 E2，E0/E1 由当前清单计算 |
| skill_proposals | id、scope_id、proposal_type、target_skill_key、base_bundle_sha256、rationale、status、created_at。相同作用域、类型、技能与基线只允许一份 PENDING。APPROVED / REJECTED 为审批契约预留 |
| skill_profiles | (scope_id, profile) 主键，enabled_json、disabled_json 为互斥的当前 skill_key 数组。只保存声明 |
| evolution_mode_config | scope_id 主键，mode、max_calls、max_tokens、max_cost_micros。非负整数上限分别为 100、1,000,000、10,000,000 微美元，默认全部为零 |

路径取绝对规范化形式，Windows 使用 normcase。`scope_id` 是上述来源顺序的根路径与布尔字面量 True 或 False 用 NUL 连接后求 UTF-8 SHA-256。`skill_key` 为来源别名、短横线和技能目录相对路径的 SHA-256 前 24 个十六进制字符。快照与观测按此键关联，不能反推历史版本。

## CLI、MCP 与桌面边界

`profile set <场景> --enable <skillKey> --disable <skillKey>` 允许重复列出键。`profile list` 与 `profile export <场景>` 输出声明差异，不写宿主。`diff` 可按来源、快照编号、skillKey 或完整目录摘要选择 A/B，默认按当前优先、编号倒序取两份。`inspect` 展示当前证据与各来源历史清单。

MCP 为 UTF-8 行分隔 JSON-RPC 2.0。每帧含换行上限 65,536 字节，超长帧排空后继续读取。initialize 协商版本，支持 ping、tools/list、tools/call。通知不回包。参数对象均禁用额外属性，校验类型、枚举与整数范围。列表从 offset=0 开始，默认 limit=8，上限 12，返回 count 与 nextOffset。只写提案的工具除外。响应同时给出 structuredContent 和文本 JSON。解析错误 -32700，协议错误 -32600，参数或越权 -32602，未初始化 -32002，结果过大 -32001。

| 工具 | 参数与结果 |
| --- | --- |
| axis_skills_inventory | days 可选。分页目录、来源、证据、bundleSha256 和健康度 |
| axis_skills_audit | days、section 可选。summary 及 top15、duplicates、conflicts、backups、zombies、zeroSignal 或 suggestions |
| axis_skills_inspect | skill 必填。默认返回版本，指定整数 version 查看该版本的分页清单 |
| axis_skills_diff | skill 必填，a、b 为可选字符串选择器。返回正文变化和文件增删改 |
| axis_skills_evidence | skill 必填，days 可选。返回分页观测与未验证等级 |
| axis_skills_propose | skillKey、baseBundleSha256、proposalType 必填。类型为 PRUNE、RETIRE、DEDUPLICATE、PROFILE_TOGGLE、EVOLVE_HYPOTHESIS。可选 rationale 限 MANUAL_REVIEW、STATIC_BLOAT、SAME_BUNDLE、SCAFFOLD_NO_SIGNAL、HIGH_METADATA_NO_SIGNAL。仅在事务内比对最新已扫描版本、生成 PENDING，不接受自由文本或审批状态 |
| axis_skills_profile | profile 可选。只读配置列表或单场景差异 |

`bundleSha256` 用作目录内容标识。`resources` 为 SEP-2640 方向预留的可选资源描述数组，v1 省略。当前只发布 tools 能力，未开放资源读取、Skill 分发、远程安装或任意文件 URI。

桌面只访问默认用户作用域。GET `/api/skills-connect/codex/audit` 和 `/api/skills-connect/proposals` 读取快照及待审清单。GET / PUT `/api/skills-connect/mode` 查看或仅提交 mode，保留预算。复用本地 Runtime 会话、Origin、CSRF、响应上限与拒绝未知查询参数的规则。无扫描、审批和宿主改写路由。

## 策略与可替换边界

| 档位 | 当前行为 | 旧工作区对应边界 |
| --- | --- | --- |
| AUDIT_ONLY | 默认。静态体检和人工发起的提案 | OFF、OBSERVE |
| STRICT_GATE | 保存严格门控意向。所有提案仍待审 | AUTO 的门控边界 |
| EVOLVE_SKILL | 预留隔离实验 | 不从旧模式自动升级 |
| META_RSI | 预留元技能优化 | 不从旧模式自动升级 |

旧工作区策略仍由原有授权链处理。语义映射不自动同步配置，切换其中之一不改变另一套策略。AUTO 缺少修订模型时，需要改写的候选留在观察阶段。修订模型需要工作区策略的 revisionProfileId 和 revisionProfileRevision 共同绑定。

CLI 预算参数为 `--max-calls`、`--max-tokens`、`--max-cost-micros`。任意档位均返回 executionEnabled=false。Phase 2 可消费已人工批准的 EVOLVE_HYPOTHESIS，在独立工作副本重核目录摘要、冻结对照与预算，再绑定 E3 版本、收集 E4 验收和 E5 对照。快照清单不含可恢复源码，执行前必须重新取得授权内容。Phase 1 没有执行、批准、自动替换或递归优化路径。

Rust 替换时保留 CLI 命令、退出码、SQLite 表和迁移规则、授权根顺序与键算法、清单编码、隐私投影、证据语义、工具参数与 JSON 返回结构。可替换文件遍历、索引、解析和进程实现。桌面 HTTP 桥当前直接调用 Python 查询层，迁移时需要保留此适配层或接入本地进程。独立可执行文件覆盖 CLI 与 stdio 入口不会自动切换桌面后端。
