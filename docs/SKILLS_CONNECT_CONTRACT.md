# Codex Skills Connect Phase 3A 契约（axis-skills 3.0.0）

Phase 3A 仅用 mock、假 Codex CLI 和回环 HTTP 桩验证元策略机制，真实跨轮收益留待 Phase 3B 验证。下文的 real 是执行器分桶，开发桩可以走该分支，不构成线上实证。

Phase 2.6 用本地确定性假 CLI 验证 `codex exec` 参数、标准输入、JSONL、最终消息、预算、双轨筛选、采用与回滚。未启动真实 Codex，未消耗订阅额度，未调用远端模型。真实登录态、宿主隔离效果、模型表现和真实用量仍待主控复审后实跑。

扫描和体检只读宿主，区分目录占位、配置启用与会话观测。受控演化需要审批提案、配置预算并在本地 CLI 启动。默认离线模拟。显式选择 HTTP 或 Codex CLI 执行器会发起真实执行，可能产生费用或消耗订阅额度。宿主改动另需精确摘要审批，回滚限定为原作用域的已用回执。引擎不连接 Codex 内部数据库。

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
| `--codex-home` | 默认用户的 `.codex`。读取 `skills/`、`sessions/**/*.jsonl` 和 `config.toml` 中 `skills.config` 的 path、enabled |
| `--agents-home` | 默认用户的 `.agents`。扫描其 `skills/` |
| `--project` | 显式增加该项目的 `.agents/skills`、`.codex/skills` |
| `--archived` | 额外读 Codex 主目录的 `archived_sessions/**/*.jsonl` |
| `--db` | 独立 Axis 账本，默认在 LOCALAPPDATA 或用户的 `.local/share` 下的 `Axis-Evo/SkillsConnect/ledger.sqlite3` |

启动作用域由根目录列表和归档开关共同决定。请求不能指定路径、主机、作用域、会话文件或数据库。账本路径和 SQLite 边车不能落在宿主目录中。拒绝已有链接、重解析点和多硬链接文件。运行环境应由本机用户控制，文件系统检查无法抵御另一个本机进程在检查与打开之间恶意换盘。

只有 `scan` 刷新目录和观测。查询、桌面和 MCP 默认读取最近完成的扫描。最近一份快照的捕获时间表示版本首次记录时间，未变化的版本不重复写入。若日志持续追加，下一次扫描会重读变化的文件。

## 发现、版本和隐私

- 来源别名按 `codex`、`agents`、`project-agents`、`project-codex` 排列。类别为 custom、system、curated、backup。发现第一个含 SKILL.md 的目录即止，嵌套示例作为伴生文件。备份目录和缺少入口的叶目录单列。
- 入口支持 UTF-8 含可选 BOM，解析前 256 行中的 YAML 标量子集。支持简单名称、引号字符串、折叠及字面多行描述。检查缺失字段、空描述、重复字段、命名不符和子集语法错误。复杂 YAML 和宿主实际注入情况不在静态解析范围。
- 单项最多 4096 个目录项，单文件 64 MiB，入口 2 MiB，目录内容合计 256 MiB。递归遇到链接、重解析点、超限、文件变化或读取失败，拒绝将不完整结果当作有效版本。此类记录的 bundle 为空。
- 目录哈希使用未改写的相对文件名，分隔符为 `/`，按 Unicode 码点排序。每个文件一行逻辑记录 `[relativePath, byteLength, sha256Hex]`。整个二维数组按 UTF-8 紧凑 JSON 编码，无 BOM、无尾换行，不转义非 ASCII，求 SHA-256 小写十六进制。空子目录、mtime、权限与绝对路径不参与。入口摘要覆盖原始字节，正文摘要覆盖移除 frontmatter 的 UTF-8 正文。留存清单为相对路径、长度和摘要，敏感或格式不合规的路径分量使用摘要别名。目录快照可以比对，不能据此还原文件内容。
- 扫描使用 `tomllib`，只提取 `[[skills.config]]` 的 path 和布尔 enabled，路径展开 ~、规范化后精确匹配入口文件，Windows 忽略大小写。没有显式布尔值时 hostEnabled 为 null。配置不存在时视为空，链接、重解析点、不能解析的 TOML 会中止操作。扫描遇到同一路径多条配置时取最后一项，计划对歧义目标拒绝写入。
- 旧字段继续以全部有效目录为分母。activeCustomTotal / activeCustomMetadataTokens 仅计有效且未被显式停用的 custom。hostDisabledCount / hostDisabledMetadataTokens 计停用的有效非缓存项。catalogCuratedCount / catalogCuratedMetadataTokens 单列精选缓存。其余包括系统项与无效占位。各栏都是静态词法估算。activeOnly 表示同名组里所有副本都有效、未停用且非缓存。includesCatalog 标记含缓存组。activeKind 重新对组内可用副本分类，少于两份返回 null。activeIdentical / activeForks 统计可用组，包含系统项。
- 同名组按目录哈希划分。一个变体为 IDENTICAL，多个变体为 FORK，同组相同的副本仍可建议去重。`crossRoot` 单列跨授权根的组，同根的精选副本不会充当跨根分叉。正文差异以摘要变化和词法差值表达，禁止返回源码行。
- 只读观测使用 session_meta.payload.id 的 SHA-256。缺少会话标识时用日志相对名摘要。时间统一转 UTC。只留可归属到合法目录的结构化事件。用户明确请求、带名称和路径的技能标签、结构化技能事件、成功读取回执分别为 EXPLICIT_REQUEST、SKILL_TAG、SKILL_EVENT、READ_RECEIPT。裸名称歧义跳过。读取要求受支持的命令、精确路径、同一 call_id 和成功回执。支持 response_item 的 function_call 与 custom_tool_call 及其输出，包括 value 包装的回执。开发者目录清单、助手回复、普通路径提及和失败回执不计。单行超过 4 MiB 或格式损坏时记录跳过数。封装命令、日志缺失或截断可能漏记，一条成功命令回执也不能证明技能被正确执行。
- 扫描账本从不持久化会话原文、命令、输出、代码、描述原文或明文宿主路径。只保留技能标识、受限相对清单、摘要、数值统计、过滤后的触发词、原因码和观测字段。会话摘要可关联同一会话，账本仍属本地私有文件。

## 证据与测量口径

| 级别 | 解释 |
| --- | --- |
| E0_INSTALLED | 目录占位、备份、入口异常或无法形成完整快照 |
| E1_DISCOVERED | 通过静态发现检查。宿主实际加载状态未知 |
| E2_OBSERVED_ACTIVE | 近 N 天至少一条可归属的请求或读取信号。按技能、会话摘要、时间、信号类型去重 |
| E3_VERSION_BOUND | 评测请求明确绑定目录哈希。NO_SKILL 对照的绑定值为空。未决只能到此级 |
| E4_VERIFIED | 获得合法回执，独立判定通过或失败 |
| E5_CONTROLLED_EVAL | 同一冻结套件三臂完整配对且无未决。此级允许出现负结果 |

在隔离评测中逐条记录最高证据等级，状态里的 E3、E4、E5 计数逐级包含。inventory 和 evidence 只给当前目录哈希已匹配的等级标 RECORDED，缺证据仍为 UNVERIFIED。mock 的证据限于模拟器，不能推断真实模型效果。窗口默认 60 天，可选 1–3650 天。E2 的次数包括请求与读取两类信号，同一次任务可能产生多个信号。未见信号不等于未使用。上层证据不能由下层次数推断。

元数据估算对有效候选逐份统计 name 与 description，正文另计。连续 ASCII 字母数字下划线按一项，其余非空白字符各一项。可能含精选目录和未加载副本，无宿主 tokenizer 或计费测量。高占用未见激活指元数据不低于有效目录均值且窗口内观测为零。静态相似度使用 NFKC、小写、过滤停用词、英文词干和中英二元组的 Jaccard 系数，阈值 0.45，需有共同关键词。相同名称另行处理。

硬规则按归一化行去重，密度为每百个正文词法单位的硬规则数。脚手架占比来自重复或流程套话行的权重，排除硬规则。无硬规则、至少 12 个计分单位且占比达到 70% 标 RETIRE_CANDIDATE。其余达到 40% 或 2400 个计分单位标 BLOATED，其他为 LEAN。指标服务于人工分诊，不推断实际任务质量。

## SQLite v5 与历史账本

首次创建空库启用 WAL，所有连接启用 `foreign_keys=ON`。以 `ledger.py` 的 SCHEMA 为 v1 起点。v1 先经 `schema_v2.upgrade` 增加 inventory.host_enabled、审批和演化表，历史清单的 host_enabled 初值为 NULL，需重新 scan 校准。只读查询 v1 时仅升级内存副本。无账本时查询空视图。对已有 v2、v3、v4 账本，`readonly=True` 或 MCP 的 `existing=True` 均可直接查询，不触发迁移。只有常规可写连接升级至 v5。

v2 的 `UNIQUE(run_id)` 限制每轮一个候选，`UNIQUE(run_id,case_id,arm)` 阻止同题多候选评测，且对照必须绑定候选，无法记录生成前的独立基线。常规可写打开时，`schema_v3.upgrade` 在 `BEGIN IMMEDIATE` 内复核版本，重建 evolution_candidates、eval_executions 及引用候选的 evolve_applies，原列逐行复制，保留历史 candidate_id、回执、审批与回滚链。重建索引和不可变触发器，`schema_version(version)` 和 `PRAGMA user_version` 同步至 3。外键检查或 DDL 失败整笔回滚。未知版本或标记不一致时拒绝。v3 的 runner_kind 仅支持 mock、openai 和 anthropic。

`schema_v4.upgrade` 在 `BEGIN IMMEDIATE` 内复核版本，只给 evolution_runs.runner_kind 增加 `codex-cli`。外键全程开启。重命名前保存三个依赖表和相关索引、触发器的定义，依次重建运行、候选、执行与采用表，按原始顺序复制所有列。反序移除旧表后恢复索引与触发器，避免将历史终态按新插入的运行重新裁决。保留 single_promotion、shared_controls、once_per_candidate，以及审批、终态冻结、候选上限、版本绑定、单一留出候选和不可变回执约束。`PRAGMA foreign_key_check` 通过后，schema_version 和 user_version 同步至 4。任一步失败回滚该事务。v4 是迁移至 v5 的前置版本。

`schema_v5.upgrade` 在 `BEGIN IMMEDIATE` 内仅追加表、索引和触发器，原 v4 表、22 条触发器和 6 个显式索引保持原定义。迁移已有作用域并为新作用域幂等预置 surgical_fix、trigger_precision、compact_generalize 三条 v1 配方和 SYSTEM / BUILTIN_SEED 处置。外键检查通过后同步两个版本标记至 5。异常整体回滚。以下四表拒绝 UPDATE 和 DELETE。

| 表 | 绑定及生命周期 |
| --- | --- |
| meta_strategies | 同作用域内 family 与正整数 version 唯一。parent_strategy_id 跨作用域无效。track_scope 为 ALL 或一个具体评测轨道。strategy_sha256 对 `[family,version,parent_strategy_id,instruction]` 以紧凑 JSON、UTF-8、无 ASCII 转义求 SHA-256。版本只增不改。 |
| meta_dispositions | 按 strategy_id 取最新 rowid。新提案首次处置前隐含 CANDIDATE。处置绑定作用域、版本摘要、actor、reason_code 和相应证据。没有虚构的初始审批。 |
| meta_eval_runs | 每轮保存父子版本、执行器、冻结清单摘要、总预算和用量、指标、门控和时间。先写 v4 子运行，再原子追加终态与明细。RUNNING 为保留状态。中断留下的孤立子运行不能作为元晋升回执。 |
| meta_eval_items | 每个完整配对绑定两个不可互换的 run_id、skill_key、套件摘要与裁决。记录双方修订产物的留出通过率差、元数据 Token 差、证据等级和未决标志。缺测差值为 null。 |

| 表 | 列与约束 |
| --- | --- |
| skill_snapshots | id 主键，scope_id、skill_key、name、bundle_sha256、skill_md_sha256、body_sha256、file_manifest_json、host、scope、source_alias、category、file_count、total_bytes、metadata_tokens、body_tokens、health_status、hard_rule_count、scaffolding_ratio、keywords_json、issues_json、captured_at。触发器禁止更新与删除 |
| inventory | (scope_id, skill_key) 主键，snapshot_id 以组合外键指向所属版本。host_enabled 为 NULL、0 或 1。扫描事务整体更新，消失目录退出当前清单 |
| session_cache | (scope_id, file_id) 主键，mtime_ns、size、catalog、dropped。目录映射或解析版本变化时缓存失效 |
| skill_observations | scope_id、file_id、skill_key、session_hash、observed_at、signal_kind、host、evidence_level。关联 session_cache，删除或重读日志时级联替换观测。当前只发出 E2，E0/E1 由当前清单计算 |
| skill_proposals | id、scope_id、proposal_type、target_skill_key、base_bundle_sha256、rationale、status、created_at。相同作用域、类型、技能与基线只允许一份 PENDING。审批决定触发状态单向更新为 APPROVED 或 REJECTED |
| skill_profiles | (scope_id, profile) 主键，enabled_json、disabled_json 为互斥的当前 skill_key 数组。只保存声明 |
| evolution_mode_config | scope_id 主键，mode、max_calls、max_tokens、max_cost_micros。非负整数上限分别为 100、1,000,000、10,000,000 微美元，默认全部为零 |
| proposal_decisions | proposal_id 主键，scope_id、skill_key、base_bundle_sha256 联合绑定提案。decision 限 APPROVED 或 REJECTED，created_at 记录决定时间 |
| profile_applies | apply_id、scope_id、profile、plan_sha256、before_sha256、after_sha256、existed、backup_rel_path、status、created_at、rollback_of。引用原配置方案 |
| eval_suites | suite_id 与 suite_sha256 均为输入 JSON 原始字节 SHA-256。track 限下述两种，train_count、holdout_count 均为正，created_at 记录首次使用 |
| evolution_runs | run_id、scope_id、proposal_id、skill_key、base_bundle_sha256、track、suite_id、runner_kind、dry_run、budget_caps_json、budget_used_json、status、gate_verdict、created_at、finished_at、metrics_json。仅批准记录可启动，终态冻结 |
| evolution_candidates | candidate_id、run_id、parent_bundle_sha256、candidate_bundle_sha256、hypothesis_json、text_change_ratio、size_ratio、gso_lint_json、staged_rel_path、status。同轮至多三个候选，至多一个 PROMOTE_READY。hypothesis_json 包含来源、策略、失败计数、改动摘要、入选标记及实际取得的 TRAIN 指标 |
| eval_executions | exec_id、run_id、candidate_id、arm、case_id、split、bound_bundle_sha256、passed、unknown_flag、turns、all_tokens、uncached_tokens、wall_ms、receipt_sha256、evidence_level。新对照的 candidate_id 为空，按 run、case、arm 共享一份。TRAIN 候选按 candidate_id 区分，整轮 HOLDOUT 只接受一个候选。触发器复查版本绑定和运行状态。未决禁止通过 |
| evolve_applies | apply_id、candidate_id、skill_key、before_bundle_sha256、after_bundle_sha256、backup_rel_path、status、created_at、rollback_of。引用候选和两份目录摘要，每个候选仅可采用一次 |

审批、套件、候选、逐条执行与两类回执只允许追加。回滚新记 ROLLED_BACK 并以唯一 rollback_of 引用 APPLIED。摘要仍按原采用方向保存。触发器保护应用连接中的更新和删除，不能抵御拥有库文件管理权限的外部篡改。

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
| axis_skills_evidence | skill 必填，days 可选。返回分页观测和按当前目录版本绑定的隔离证据 |
| axis_skills_propose | skillKey、baseBundleSha256、proposalType 必填。类型为 PRUNE、RETIRE、DEDUPLICATE、PROFILE_TOGGLE、EVOLVE_HYPOTHESIS。可选 rationale 限 MANUAL_REVIEW、STATIC_BLOAT、SAME_BUNDLE、SCAFFOLD_NO_SIGNAL、HIGH_METADATA_NO_SIGNAL。仅在事务内比对最新已扫描版本、生成 PENDING，不接受自由文本或审批状态 |
| axis_skills_profile | profile 可选。只读配置列表或单场景差异 |
| axis_skills_evolve_status | runId 可选。每轮返回一项，含 diagnostics、candidates、armTotals、metrics、证据与预算。按时间倒序，必要时缩小页长，按 nextOffset 续读 |
| axis_skills_meta_report | 只读。bucket 可选 real、mock、all。section 可选 items（默认）、matrix、priorityQueue。按 offset 和 limit 读单分区，结构化 JSON 上限为 FRAME // 3 字节。无指令、提示、路径或密钥。 |
| axis_skills_profile_plan | profile 必填。分页预览逐项变更，affected 与 planSha256 始终覆盖全计划 |

请求 id 可为整数或 1–128 个可见 ASCII 字符，允许 UUID、冒号和短横线，拒绝控制字符和常见凭据特征。十个工具中只有 propose 可以追加待审提案。没有批准、运行、采用、回滚工具。

`bundleSha256` 用作目录内容标识。`resources` 为 SEP-2640 方向预留的可选资源描述数组，当前省略。当前只发布 tools 能力，未开放资源读取、Skill 分发、远程安装或任意文件 URI。

桌面只访问默认用户作用域。GET `/api/skills-connect/codex/audit` 和 `/api/skills-connect/proposals` 读取快照及待审清单。GET `/api/skills-connect/evolve/runs` 读取最近五条隔离记录。CodexAudit 可展开查看基线失败分布、各策略训练分数、入选结果、留出集三臂与两种 Token 的配对变化。GET `/api/skills-connect/meta/report` 只读展示版本、处置、真实与模拟分桶及推荐队列。GET / PUT `/api/skills-connect/mode` 查看或仅提交 mode，保留预算。复用本地 Runtime 会话、Origin、CSRF、响应上限与拒绝未知查询参数的规则。无扫描、审批和宿主改写路由。

## 策略与可替换边界

| 档位 | 当前行为 | 旧工作区对应边界 |
| --- | --- | --- |
| AUDIT_ONLY | 默认。静态体检和人工发起的提案 | OFF、OBSERVE |
| STRICT_GATE | 保存严格门控意向。所有提案仍待审 | AUTO 的门控边界 |
| EVOLVE_SKILL | 受控隔离演化（需配置预算并通过 CLI 审批执行） | 不从旧模式自动升级 |
| META_RSI | 跨轮自适应选策。元评测与晋升均需显式 CLI 操作 | 不从旧模式自动升级 |

旧工作区策略仍由原有授权链处理。语义映射不自动同步配置，切换其中之一不改变另一套策略。AUTO 缺少修订模型时，需要改写的候选留在观察阶段。修订模型需要工作区策略的 revisionProfileId 和 revisionProfileRevision 共同绑定。

CLI 预算参数为 `--max-calls`、`--max-tokens`、`--max-cost-micros`。只有 EVOLVE_SKILL 或 META_RSI 档位且 maxCalls、maxTokens 为正且 maxCostMicros 非负时 executionEnabled 为 true。返回 `executionRequires=EXPLICIT_CLI` 和 `reserved=[]`。切换档位不启动后台任务。

Rust 替换时保留 CLI 命令、退出码、SQLite 表和迁移规则、授权根顺序与键算法、清单编码、隐私投影、证据语义、工具参数与 JSON 返回结构。可替换文件遍历、索引、解析和进程实现。桌面 HTTP 桥当前直接调用 Python 查询层，迁移时需要保留此适配层或接入本地进程。独立可执行文件覆盖 CLI 与 stdio 入口不会自动切换桌面后端。

## 本地 Profile 与精确审批

用 `inspect` 的 skillKey 区分同名副本。以下为 PowerShell 操作顺序。带写入的步骤需在本机逐条人工确认。扫描授权、账本路径与作用域各次保持一致。

```powershell
axis-skills profile set focus --disable <skillKey> --enable <anotherSkillKey>
axis-skills profile plan focus
axis-skills profile apply focus --approve-plan <planSha256>
axis-skills profile rollback <applyId>
```

计划预览返回受影响数量与 skillKey、from、to、action，不输出配置原文。from 为 null 表示没有显式开关。baseConfigSha256 与 afterConfigSha256 对精确字节求摘要。文件缺失时取空字节摘要并单列 configExists。planSha256 对 `[scopeId, profileDeclaration, planWithoutHash]` 的 UTF-8 紧凑 JSON 求 SHA-256，键排序、非 ASCII 转义，变动按 skillKey 排序。

应用时重算完整计划，禁止空计划、过期审批与缩写摘要。只处理独立的 `[[skills.config]]` 数组表，保留注释、排序、BOM 和已有换行。更新布尔值或追加缺失的受管项，拒绝无法安全定位的内联写法。写前重新用 tomllib 解析，核对完整 path/enabled 投影。原始字节先备份到账本同级 `<数据库名>.assets/profiles/<applyId>`。Windows 以当前用户 DPAPI 保护，其他系统将等长随机份额置于 shares，两份私有文件均需保管。备份解密复核后才可换入同目录临时文件。紧邻 os.replace 重新核对原文件字节，外部漂移即拒绝。回滚同时核验现态与备份摘要，原先不存在的文件恢复为不存在。整个流程不移动 Skill。再次 scan 后更新体检口径。

## 双轨评测套件

每轮只用一套 UTF-8 JSON。按原始字节冻结 SHA-256，保留套件原件供复算。用例 id 唯一，两种 split 均须非空，拒绝重复的规范化问题与可见种子组合。只改隐藏测试不能构造新的留出样本。修订请求只含固定指令、策略、旧入口与 TRAIN 基线失败摘要。评测请求只给该臂入口、单项问题和可见种子，不传 case id、split、预期标签或校验逻辑。三臂分别是 NO_SKILL、BASELINE、CANDIDATE。前者入口为空，后两者绑定重新计算的完整目录摘要。每次独立调用，没有对话历史共享。

响应必须是一个完整 JSON 对象或单个包住全部响应的代码围栏（无语言或 json）。拒绝前后说明、多个块、重复键、错误类型、多余字段和不合法路径，记 `unknown_flag=1`。只忽略上游协议独立标记的思考块，不从混合正文中猜测结果。

### TRIGGER_ROUTE

每个 split 同时包含正负例。expectedRoute 仅供正例，必须指向现有伴生文件。执行器返回 `{"trigger":true,"route":"references/dev.md"}` 等对象，无路由时 route 为 null。mock 使用描述与提问的中英文关键词交集判触发，再按正文含 references 路径行的匹配词数选路。它衡量静态路由行为，不能替代宿主真实调用率。

```json
{"track":"TRIGGER_ROUTE","cases":[
  {"id":"dev-a","split":"TRAIN","prompt":"github issue","shouldTrigger":true,"expectedRoute":"references/dev.md"},
  {"id":"other-a","split":"TRAIN","prompt":"bake bread","shouldTrigger":false},
  {"id":"dev-b","split":"HOLDOUT","prompt":"github repository","shouldTrigger":true,"expectedRoute":"references/dev.md"},
  {"id":"other-b","split":"HOLDOUT","prompt":"weather forecast","shouldTrigger":false}
]}
```

召回率的分母为正例数，误触发率的分母为负例数，路由准确率的分母为指定路径的正例数。漏触发的路由正例也记错。无路由标签时路由准确率为 null。通过率需同时命中触发标签与适用的路由。留出集三项和通过率均不得退步，正例召回必须大于零，且至少一项质量提升或 name + description 元数据估算下降。

### DETERMINISTIC_SANDBOX

每个用例和每个臂都在新的临时目录从相同 seed 复制启动。执行器只返回相对文件名到完整 UTF-8 文本的 `{"files":{}}` 映射。禁止目录逃逸，返回的文件不能作为命令运行。只有下述 unittest 校验会装入受限的解题函数。mock 识别按行书写的 `axis:upper doc`、lower、strip、sort 等固定转换，先读问题指令再读入口指令。可用下例测试在候选末尾增加 `axis:upper doc` 的作用。

```json
{"track":"DETERMINISTIC_SANDBOX","cases":[
  {"id":"case-a","split":"TRAIN","prompt":"Normalize the first label","seed":{"doc":"pear"},
   "checks":[{"path":"doc","exists":true},{"path":"doc","regex":"^PEAR$"}]},
  {"id":"case-b","split":"HOLDOUT","prompt":"Normalize another label","seed":{"doc":"plum","value.json":"{\"n\":2}"},
   "checks":[{"path":"value.json","jsonField":"n","equals":2},{"path":"doc","command":"read","exitCode":0,"stdout":"PLUM"}]}
]}
```

原校验继续支持 exists、regex、jsonField 配合 equals、command 配合 exitCode 和 stdout。command 只接受 read 和 json 两个固定程序。新增两种检查可放在同一用例的 checks 数组中。

```json
[
  {"path":"solution.py","ast_syntax":true},
  {"path":"tests/test_add.py","unittest":true}
]
```

- ast_syntax 解析并编译指定 Python 文件，不运行文件。语法错误判失败。
- unittest 必须指向该题 seed 内的相对 .py 文件。测试源码不进模型输入，禁止回写，运行前核对原字节。测试可导入 unittest.TestCase 和沙盒顶层模块，如 `from solution import add`，用 test 开头的方法检查纯函数。至少执行一项，不允许跳过。
- 固定程序通过 `_program` 以 `-I -S -B` 启动，工作目录为临时副本，每次最多 5 秒。只传可用的 SystemRoot 和 WINDIR，不启 shell。解题模块从内存载入，限制 AST、导入和内置函数，用审计钩子拒绝文件、网络和子进程访问。超时和隔离策略拒绝标为未决。仅支持受限 Python 子集，不能当作任意恶意代码的 OS 级沙箱。套件、种子与正则须由本地操作者审查。

## 受控演化与门控优先级

1. L2 先通过 `axis_skills_propose` 提交 EVOLVE_HYPOTHESIS 或 PRUNE，绑定当前 skillKey、baseBundleSha256。CLI 在同作用域选择待审项。批准仅许可评测。运行前同时检查档位、预算、提案、最新清单与宿主目录实时哈希。
2. 预留整轮预算。自动模式先检查旧入口，再运行一次 TRAIN 的 BASELINE。只汇总症状、次数和固定解释，包括 MISSED_TRIGGER、FALSE_POSITIVE、WRONG_ROUTE、CHECK_FAILED、PARSE_ERROR 和 UNVERIFIED。不将题目、种子、用例编号、正则、断言、路径或 HOLDOUT 内容作为修订反馈。无法核实用量时立即停止。
3. `--candidates N` 默认 1，允许 1 至 3。普通 EVOLVE_SKILL 默认依次采用仍可信的 surgical_fix（局部修订）、trigger_precision（收紧触发和路由）、compact_generalize（精简泛化）。内置配方的 mock 只做描述去重与空行压缩，可能产生同内容候选。生成入口允许裸 Markdown 或单个外层围栏（无语言、md 或 markdown），必须通过 frontmatter 且保留原 name。`--candidate-file` 只接受一个完整入口，跳过模型修订，先审查再评测。
4. 静态审查借鉴 [SkillOpt](https://arxiv.org/abs/2605.23904) 的文本编辑预算和 [GSO](https://arxiv.org/abs/2609.39148) 的泛化问题分析。阈值为本项目规则。训练专属 ID、私有绝对路径、本机用户名、凭据特征、训练内容断言字面量以及错误入口均触发 REJECT_OVERFIT_LINT。按 SequenceMatcher 对不相等块取两侧较长行数之和，除以两版较大行数并截到 1。超过 0.65 或正文 UTF-8 字节比超过 2.5 触发 REJECT_BLOAT。
5. 共享一次 TRAIN 对照。静态审查通过的候选逐一测 TRAIN。候选或对照有未决，或候选相对基线在通过率、适用的召回率、误触发率、路由准确率任一项退步，都不能入选。在剩余候选中按通过率、适用的路由质量（高召回、低误触发、高路由准确率）、较低元数据估算、较小改动比依次比较，完全同分取生成顺序在前者。合格落选记 TRAIN_NOT_SELECTED。
6. 没有胜者就不请求 HOLDOUT。否则锁定一个胜者，在 HOLDOUT 分别运行 NO_SKILL、BASELINE、CANDIDATE 各一次。失败、未决或退步都不再换候选。锁定范围为本轮 runId，跨轮重用留出集仍需实验者管控。超时、缺少有效回执、异常或不可核验状态置 unknown_flag=1 且 passed=0，相关配对拒绝为 REJECT_UNKNOWN_UNRESOLVED。预算超限另记 STOPPED_BUDGET，禁止晋升。确定性留出集上无技能通过率不低于另两臂，且轮数和两类 Token 均不高于基线时为 RETIRE_RECOMMENDED，只提示复核。其余退步按训练质量有无提升分别为 REJECT_OVERFIT、REJECT_REGRESSION。没有收益或哈希未变化为 REJECT_NO_GAIN。沙盒采用要求严格提升留出通过率。只有 PROMOTE_READY 允许进入暂存区。
7. `--dry-run` 仅限 mock，保存模拟裁决，不创建可采用暂存目录。常规通过时在 `<数据库名>.assets/stage/<candidateId>` 保存完整副本。diff 披露文件名、增删行数、词法变化、改动比、膨胀比、原因码与目录摘要，正文只在本地受管目录审阅。采用前精确匹配候选目录哈希与实时父版本，原目录完整备份到 backups 下并核验。唯一允许的变化仍是 SKILL.md，因此先预测替换单文件后的完整目录哈希，再以同卷 os.replace 原子切换该文件，伴生文件保持原位。回滚复查当前与备份的完整哈希，拒绝外部漂移。文件替换和 SQLite 提交分属两个系统，常规提交失败仅在字节未再变化时补偿。进程强杀后的中间状态须人工核验，禁止盲重放。

```powershell
axis-skills scan
axis-skills proposal list
axis-skills proposal approve <proposalId>
axis-skills mode set EVOLVE_SKILL --max-calls 60 --max-tokens 150000 --max-cost-micros 0
axis-skills mode get
axis-skills evolve run --proposal <proposalId> --suite suite.json --runner mock --candidates 3 --dry-run
axis-skills evolve run --proposal <proposalId> --suite suite.json --runner mock --candidate-file candidate.md --dry-run
axis-skills evolve run --proposal <proposalId> --suite suite.json --runner mock --candidate-file candidate.md
axis-skills evolve status <runId>
axis-skills evolve diff <candidateId>
axis-skills evolve apply <candidateId> --approve-sha256 <candidateBundleSha256>
axis-skills evolve rollback <applyId>
```

拒绝使用 `axis-skills proposal reject <proposalId>`。不指定 runId 时 status 按时间倒序列出，支持 --offset。CLI 退出 0 表示操作完成，评测结果以 gateVerdict 和 staged 为准，参数、作用域或审批无效退出 1。

### 状态与证据

`evolve status`、`axis_skills_evolve_status` 与桌面查询按 runId 聚合，均不返回原始问题、模型输出、密钥或代理地址。

| 字段 | 口径 |
| --- | --- |
| diagnostics | 基线 TRAIN 失败计数。未生成候选时仍保留已取得的诊断 |
| candidates | 按生成顺序列出 candidateId、目录摘要、strategy、selected、train、verdict、lint 与 staged。历史无策略记录标 legacy。selected 只表明入选留出集 |
| metrics | TRAIN 与 HOLDOUT 的逐臂结果。候选臂仅指胜者。没有完整留出集时省略 HOLDOUT |
| armTotals | 汇总各臂实际执行次数、通过、未决、两类 Token 与轮次。候选臂包括所有参评候选，分母可与对照不同，不用于配对增益 |
| evidence | E3 包含全部评测行，E4 排除未决。只有胜者与共享对照形成的完整无未决配对可到 E5，落选候选最多 E4 |

## 执行器及预算

### Codex CLI

在已批准提案的作用域运行。以下命令可能消耗真实订阅额度。省略 `--model` 时由 Codex 选择默认模型。`--dry-run` 仍仅允许 mock。无论执行器如何选择，采用都须另行审批。

```powershell
axis-skills evolve run --runner codex-cli --proposal <proposalId> --suite suite.json --candidates 3
axis-skills evolve status <runId>
```

- 显式 `--codex-bin <path>` 指定的文件无效时直接拒绝。未指定时先查 `shutil.which("codex")`，再从 `%LOCALAPPDATA%\OpenAI\Codex\bin\*\codex.exe` 选修改时间最新的有效文件。只执行受信任的本地普通可执行文件。拒绝 UNC、重解析点、链接和 Windows 网络盘。Windows 只接受 .exe，避免批处理通过命令解释器启动。路径检查不校验发行者签名。
- 每次调用新建空目录，同时用于子进程 cwd 和 `-C`。末条消息文件位于该空目录外的同一临时父目录。以参数数组和 `shell=False` 启动，UTF-8 提示只经 stdin 输入。命令末尾的 `-` 固定保留。

```text
codex exec --ephemeral --ignore-user-config --ignore-rules --no-subagents -s read-only -C <empty_cwd> --skip-git-repo-check --color never --json -o <last_msg_path> [-m <model>] -
```

- 三臂和修订请求均使用上述参数。隔离目标是禁用持久会话、用户配置、规则和子智能体，减少本地 Skill、MCP 与工作区上下文对盲测的干扰。Axis 不读取、复制或解析 auth.json。子进程从受限环境继承 CODEX_HOME 等登录定位信息，由 Codex 自行处理登录。`--codex-home` 仅指定被审查的技能根。只读参数和空目录不构成操作系统级沙箱。
- 仅显式传入下述回环 `--proxy` 时给子进程设置 HTTP_PROXY 和 HTTPS_PROXY，不继承代理或 API Key，不改父进程。超时默认 120 秒，范围为大于 0 且不超过 300 秒。拒绝 HTTP 专用的 base-url 和非零 temperature。禁止向 MCP 传入二进制位置或启动参数。
- 仅使用 `-o` 的非空 UTF-8 内容作答，逐行解析 stdout 事件。两份输出分别限 4 MiB，stderr 丢弃。必须恰好有一个带有效 usage 的 turn.completed。出现 turn.failed、error、格式冲突、重复完成、用量缺失、超时、非零退出或输出异常即标 usageUnknown 并停止，禁止重试或晋升。未知用量不计入已确认的 Token 合计，不能解读为零耗用。
- usage 须包含 input_tokens 与 output_tokens，cached_input_tokens 缺省为零。显式 null 按零处理，其余只接受非负整数，缓存量不得大于输入量。全量上下文与输出 Token 为 `input_tokens + output_tokens`，非缓存计费 Token 为 `input_tokens - cached_input_tokens + output_tokens`。不重复计入缓存。订阅模式 `--micros-per-token` 默认为零，费用估算为零仍可能消耗额度。
- CLI 和 MCP 的状态记录均返回 `runnerKind: "codex-cli"`、预算、候选和逐臂指标，不保存启动路径、原始提示、事件流、代理地址或登录信息。桌面标为 Codex CLI，和 mock 的离线词法估算分开说明。

### 离线模拟与 HTTP

mock 按词法计算输入与输出，花费为零。HTTP 须显式选择 `--runner openai` 或 `--runner anthropic`，提供 `--base-url`（含版本前缀）、`--model`、`--micros-per-token`（单 Token 微美元保守上界）。非本机要求 HTTPS 和正单价。仅从进程的 OPENAI_API_KEY 或 ANTHROPIC_API_KEY 取密钥，无重定向与自动重试。默认 --timeout 30 秒，--max-output 2048。`--temperature` 取 0.0 到 1.0（含端点），默认 0.0，写入两类 HTTP 请求体。外部运行会发送技能入口、提问及需要的文件种子，应由操作者事先核准材料和端点。

HTTP 默认用 `ProxyHandler({})` 直连，忽略系统代理。仅当显式传入 `--proxy http://127.0.0.1:<port>` 时经本机代理。主机只允许 127.0.0.1、localhost（固定映射至 127.0.0.1）或 [::1]，端口 1 至 65535。仅支持 http 代理，不接受用户信息、路径、查询串和片段。代理仅驻留进程内，不进入账本、日志或回执。HTTPS 目标通过 CONNECT 建立隧道，失败不绕过代理重试。

### 整轮预算与实测用量

设 T 为 TRAIN 题数、H 为 HOLDOUT 题数。自动生成 N 个候选的调用上界为 `N + (2 + N) × T + 3 × H`，指定文件为 `3 × (T + H)`。首个请求前按最坏路径核对调用、全量 Token 和成本三项硬上限，预检超额记 STOPPED_BUDGET，发送零请求。HTTP 与 Codex CLI 每次预留提示 UTF-8 字节数、64 的封装余量和输出上限。Codex CLI 的 `--max-output` 仅用于 Axis 预检和候选长度限制，固定启动参数不向上游设置输出硬限。每次 exec 计一次调用，内部模型请求数和附加上下文由官方客户端决定。修订提示按完整诊断词表估算，每次代入未知候选时另预留 `min(2 MiB, 4 × max_output)` 字节的 JSON 转义后内容，超过该限额的候选在评测前拦截。每次请求前检查剩余额度，返回后累计实测 usage。costMicros 按配置上界计算，不代表供应商账单。服务端若报超额会立即停机，已经发出的单次请求无法撤销。无可靠用量时标 usageUnknown，停止继续请求，不把未知解读为零开销。

[OpenAI Chat Completions](https://developers.openai.com/api/docs/guides/prompt-caching) 的 prompt_tokens 已含缓存部分，先扣去 prompt_tokens_details 里的 cached_tokens 与 cache_write_tokens 得 input。缺失或为 null 的详情按无已报告缓存处理。[Anthropic Messages](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) 的 input_tokens、cache_read_input_tokens、cache_creation_input_tokens 分列。响应按原顺序拼接所有 text 块，跳过 thinking 块。两者统一为全量上下文与输出 Token `input + cache_read + cache_creation + output` 和非缓存计费 Token `input + output`。分臂指标不含生成调用，预算账单包含生成调用。Rust 换芯必须保留相同的计量、裁决、拒绝路径、计划规范化与备份兼容性。

## META_RSI 的配方、选策与人审

被修订的对象仅为版本化指令。引擎不执行配方中的代码，不给修订模型开放源码修改、测试修改、审批或部署能力。已批准的新配方可再作为父版本提出下一代。选择依据随可核验回执更新，无定时训练或后台演化。

### 从诊断到下一轮选策

- `meta report --bucket real|mock|all` 默认 all。items 列出处置、版本摘要和分桶统计，matrix 按策略、轨道、主症状给出试验数、门控胜率、平均留出通过率增益、平均元数据 Token 变化与拒绝计数。priorityQueue 从启用且有效的自定义快照中优先选未参评项，再按基线诊断轮数和元数据占用降序取前十。合并视图的队列仅参考 real，桌面显示前五。
- mock 只看 mock。real 汇总 codex-cli、openai、anthropic。仅纳入相同作用域、非干跑、已结束且无未决的版本化 E4/E5 试验。指定文件不归功于任何配方。v3/v4 有明确内置名称的历史自动修订可归入对应 v1。静态膨胀拦截只计有已核实基线的拒绝次数，不计为试验。落选者不分摊胜者的留出增益。未测均值为 null。
- META_RSI 默认启用自适应调度。EVOLVE_SKILL 可用 `evolve run --policy adaptive` 显式启用。只在当前轨道可用的 TRUSTED 版本中选至多 N 条。先按最贵的 N 条预检，再依据 TRAIN 基线出现最多的症状打分，同频按固定词表顺序，无失败记 NONE。相同症状少于两次时，回退到该策略同桶同轨道的全部试验。
- 设 n 为该策略匹配的试验数，N 为池内匹配数之和，w 为 PROMOTE_READY 次数，b 为过拟合及退步次数，g 为已测留出通过率增益的均值（评分中无实测时取 0）。得分为 `(w+1)/(n+2) + g + sqrt(2*ln(N+1)/(n+1)) - b/(n+1)`。同分按插入顺序。每一候选的 hypothesis_json.policySnapshot 固化分桶、轨道、主症状、回退键、版本 ID、摘要、分数、名次和全排序。可用 `evolve diff <candidateId>` 核对全排序。
- 连续坏账自上次 TRUSTED 起按策略跨轨道统计。每次 real 的 REJECT_REGRESSION 或 REJECT_OVERFIT 加一，无退步的 E5 清零，TRAIN_NOT_SELECTED 不清零。第三次在子运行完成事务内追加 SYSTEM / AUTO_DEGRADED_3_STRIKES 并绑定 runId，之后仅在仍可信的父版本、内置和其他合格策略中调度。最后一个通用内置兜底不会自动降级。mock 不影响 real 排名或计数。

### 元留出操作

所有命令使用相同账本与作用域。先 scan 并分别批准当前目录版本的 EVOLVE_HYPOTHESIS 或 PRUNE 提案。普通评测批准不授权采用。下例使用离线 runner。占位符由本地报告和上一条命令输出提供。

```powershell
axis-skills mode set META_RSI --max-calls 100 --max-tokens 1000000 --max-cost-micros 0
axis-skills meta report --bucket all
axis-skills meta propose --family precise --parent <strategyId> --track ALL --instruction-file recipe.txt
axis-skills meta eval --strategy <childId> --manifest meta_manifest.json --runner mock
axis-skills meta approve <childId> --approve-sha256 <strategySha256> --allow-mock
axis-skills meta rollback <childId>
```

手工文件与 `--runner` 二选一。模型生成只接收同桶父版本的固定症状和裁决计数。配方按 UTF-8 限制 2048 字节，检查隐私、路径、已知用例标识和基准字面量，加载实际套件时再检查两侧 ID 和断言。mock 仅模拟有限的文本操作，含明确请求 Remove filler 时删除描述中的 please 和 kindly。生成式提案和元评测都要求 META_RSI 及可用预算，执行器参数与普通演化相同。

```json
{"pairs":[
  {"skillKey":"<firstKey>","suitePath":"suites/first.json"},
  {"skillKey":"<secondKey>","suitePath":"suites/second.json"}
]}
```

清单至多 64 KiB，2 至 32 对，文件相对清单目录解析。校验各套件、轨道、来源版本、引用和审批，拒绝重复技能、套件或规范化问题与可见种子组合。清单摘要为有序的 `[[skillKey,baseBundleSha256,suiteSha256],...]` 规范 JSON 哈希。调用之前冻结内存输入，按全体配对预检总预算。每对共用执行器配置、任务种子、原始目录版本和总预算，分别固定父、子配方独立执行一次完整筛选，不生成 stage。模型服务端随机性不受此种子保证。内置版本重新验证时以仍可信的内置版本为基线。

超预算记 STOPPED_BUDGET，预检失败为零调用。缺对、未决、版本处置漂移均不得晋升。候选退步、过拟合（含静态过拟合拦截）和膨胀总次数不得高于父版本，且门控胜场须更多。胜场持平时，要求候选上述坏账为零、各对均有留出实测、通过率不降且元数据不增，至少一项严格改善。跨轮重复使用相同题库的污染仍需实验者独立控制。

批准时校验精确摘要、同作用域最新适用 PROMOTE_READY 回执、父版本状态及处置时间。默认拒绝 mock-only 证据。`--allow-mock` 仅用于开发验证，获批版本标记 mockOnly，不能调度到 real。真实启用需另做非 mock 的配对评测并重新审批。手工回滚只允许已晋升的 PROPOSED 版本且父版本仍可信，追加 HUMAN / MANUAL_ROLLBACK，状态变为 RETIRED。自动降级或回滚后，旧回执无法重用。MCP 和桌面均无元策略执行、审批或回滚入口。
