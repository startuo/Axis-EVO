# Codex Skills Connect · Phase 1.5 与 Phase 2 契约 v2

扫描和体检只读宿主，区分目录占位、配置启用与会话观测。受控演化需要审批提案、配置预算并在本地 CLI 启动。默认离线模拟。只有显式选择 HTTP 执行器才请求外部模型。宿主改动另需精确摘要审批，回滚限定为原作用域的已用回执。引擎不连接 Codex 内部数据库。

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

## SQLite v2

首次创建空库启用 WAL，所有连接启用 `foreign_keys=ON`。以 `ledger.py` 的 SCHEMA 为 v1 起点。可写打开时，`schema_v2.upgrade` 在 `BEGIN IMMEDIATE` 内复查两个版本号，给 inventory 加列并创建表、索引与触发器。旧行不重建。同步更新 `schema_version(version)` 和 `PRAGMA user_version` 至 2，外键检查失败或 DDL 异常整笔回滚。未知版本或标记不一致时拒绝。只读查询 v1 时仅升级内存副本，无账本时查询空视图。升级后先重新 scan 校准宿主状态，旧清单的 host_enabled 初值为 NULL。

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
| evolution_candidates | candidate_id、run_id、parent_bundle_sha256、candidate_bundle_sha256、hypothesis_json、text_change_ratio、size_ratio、gso_lint_json、staged_rel_path、status。单轮一个候选，保留候选来源及判据 |
| eval_executions | exec_id、run_id、candidate_id、arm、case_id、split、bound_bundle_sha256、passed、unknown_flag、turns、all_tokens、uncached_tokens、wall_ms、receipt_sha256、evidence_level。每项每臂唯一，版本绑定由触发器复查。未决禁止通过 |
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
| axis_skills_evolve_status | runId 可选。按时间倒序分页显示裁决、候选、证据计数、预算用量与两种 Token 指标 |
| axis_skills_profile_plan | profile 必填。分页预览逐项变更，affected 与 planSha256 始终覆盖全计划 |

请求 id 可为整数或 1–128 个可见 ASCII 字符，允许 UUID、冒号和短横线，拒绝控制字符和常见凭据特征。九个工具中只有 propose 可以追加待审提案。没有批准、运行、采用、回滚工具。

`bundleSha256` 用作目录内容标识。`resources` 为 SEP-2640 方向预留的可选资源描述数组，v2 省略。当前只发布 tools 能力，未开放资源读取、Skill 分发、远程安装或任意文件 URI。

桌面只访问默认用户作用域。GET `/api/skills-connect/codex/audit` 和 `/api/skills-connect/proposals` 读取快照及待审清单。GET `/api/skills-connect/evolve/runs` 读取最近五条隔离记录。GET / PUT `/api/skills-connect/mode` 查看或仅提交 mode，保留预算。复用本地 Runtime 会话、Origin、CSRF、响应上限与拒绝未知查询参数的规则。无扫描、审批和宿主改写路由。

## 策略与可替换边界

| 档位 | 当前行为 | 旧工作区对应边界 |
| --- | --- | --- |
| AUDIT_ONLY | 默认。静态体检和人工发起的提案 | OFF、OBSERVE |
| STRICT_GATE | 保存严格门控意向。所有提案仍待审 | AUTO 的门控边界 |
| EVOLVE_SKILL | 受控隔离演化（需配置预算并通过 CLI 审批执行） | 不从旧模式自动升级 |
| META_RSI | Phase 3 预留，执行始终关闭 | 不从旧模式自动升级 |

旧工作区策略仍由原有授权链处理。语义映射不自动同步配置，切换其中之一不改变另一套策略。AUTO 缺少修订模型时，需要改写的候选留在观察阶段。修订模型需要工作区策略的 revisionProfileId 和 revisionProfileRevision 共同绑定。

CLI 预算参数为 `--max-calls`、`--max-tokens`、`--max-cost-micros`。只有 EVOLVE_SKILL 且 maxCalls、maxTokens 为正且 maxCostMicros 非负时 executionEnabled 为 true。仅允许 CLI 发起执行，切换档位不启动任务。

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

每轮只用一套 UTF-8 JSON。按原始字节冻结 SHA-256，保留套件原件供复算。用例 id 唯一，两种 split 均须非空，拒绝重复的规范化问题与种子组合。候选生成只给旧入口和 TRAIN 提问。评测只给该臂入口、单项问题和沙盒种子，不传 case id、split、预期标签或校验逻辑。三臂分别是 NO_SKILL、BASELINE、CANDIDATE。前者入口为空，后两者绑定重新计算的完整目录摘要。每次独立调用，没有对话历史共享。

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

每个用例和每个臂都在新的临时目录从相同 seed 复制启动。执行器只返回相对文件名到完整 UTF-8 文本的 `{"files":{}}` 映射。禁止目录逃逸，禁止执行返回的脚本。mock 识别按行书写的 `axis:upper doc`、lower、strip、sort 等固定转换，先读问题指令再读入口指令。可用下例测试在候选末尾增加 `axis:upper doc` 的作用。

```json
{"track":"DETERMINISTIC_SANDBOX","cases":[
  {"id":"case-a","split":"TRAIN","prompt":"Normalize the first label","seed":{"doc":"pear"},
   "checks":[{"path":"doc","exists":true},{"path":"doc","regex":"^PEAR$"}]},
  {"id":"case-b","split":"HOLDOUT","prompt":"Normalize another label","seed":{"doc":"plum","value.json":"{\"n\":2}"},
   "checks":[{"path":"value.json","jsonField":"n","equals":2},{"path":"doc","command":"read","exitCode":0,"stdout":"PLUM"}]}
]}
```

独立校验器支持存在性、正则匹配、点分 JSON 字段等值、命令退出码和 stdout 精确比对。command 仅允许 read 和 json 两个固定程序，使用隔离 Python 子进程，5 秒超时，不启 shell，不继承凭据。套件与正则由本地操作者提供。该层隔离文件和任务输入，未实现通用不可信代码的 OS 沙箱。

## 受控演化与门控优先级

1. L2 先通过 `axis_skills_propose` 提交 EVOLVE_HYPOTHESIS 或 PRUNE，绑定当前 skillKey、baseBundleSha256。CLI 在同作用域选择待审项。批准仅许可评测。运行前同时检查档位、预算、提案、最新清单与宿主目录实时哈希。
2. L3 可提交完整 SKILL.md 候选，或由执行器生成。mock 自动生成仅压缩单行描述中的重复词。静态审查借鉴 [SkillOpt](https://arxiv.org/abs/2605.23904) 的文本编辑预算和 [GSO](https://arxiv.org/abs/2609.39148) 的泛化问题分析。阈值为本项目规则。训练专属 ID、私有绝对路径、本机用户名、凭据特征、训练内容断言字面量以及错误入口均触发 REJECT_OVERFIT_LINT。按 SequenceMatcher 对不相等块取两侧较长行数之和，除以两版较大行数并截到 1。超过 0.65 或正文 UTF-8 字节比超过 2.5 触发 REJECT_BLOAT。
3. L4 先 TRAIN 后 HOLDOUT，三臂独立逐例验收。超时、缺少有效回执、异常或不可核验状态置 unknown_flag=1 且 passed=0，拒绝为 REJECT_UNKNOWN_UNRESOLVED。预算超限另记 STOPPED_BUDGET，禁止晋升。确定性留出集上无技能通过率不低于另两臂，且轮数和两类 Token 均不高于基线时为 RETIRE_RECOMMENDED，只提示复核。其余退步按训练质量有无提升分别为 REJECT_OVERFIT、REJECT_REGRESSION。没有收益或哈希未变化为 REJECT_NO_GAIN。沙盒采用要求严格提升留出通过率。只有 PROMOTE_READY 允许进入暂存区。
4. `--dry-run` 仅限 mock，保存模拟裁决，不创建可采用暂存目录。常规通过时在 `<数据库名>.assets/stage/<candidateId>` 保存完整副本。diff 披露文件名、增删行数、词法变化、改动比、膨胀比、原因码与目录摘要，正文只在本地受管目录审阅。采用前精确匹配候选目录哈希与实时父版本，原目录完整备份到 backups 下并核验。v2 唯一允许的变化是 SKILL.md，因此先预测替换单文件后的完整目录哈希，再以同卷 os.replace 原子切换该文件，伴生文件保持原位。回滚复查当前与备份的完整哈希，拒绝外部漂移。文件替换和 SQLite 提交分属两个系统，常规提交失败仅在字节未再变化时补偿。进程强杀后的中间状态须人工核验，禁止盲重放。

```powershell
axis-skills scan
axis-skills proposal list
axis-skills proposal approve <proposalId>
axis-skills mode set EVOLVE_SKILL --max-calls 60 --max-tokens 150000 --max-cost-micros 0
axis-skills mode get
axis-skills evolve run --proposal <proposalId> --suite suite.json --runner mock --candidate-file candidate.md --dry-run
axis-skills evolve run --proposal <proposalId> --suite suite.json --runner mock --candidate-file candidate.md
axis-skills evolve status <runId>
axis-skills evolve diff <candidateId>
axis-skills evolve apply <candidateId> --approve-sha256 <candidateBundleSha256>
axis-skills evolve rollback <applyId>
```

拒绝使用 `axis-skills proposal reject <proposalId>`。不指定 runId 时 status 按时间倒序列出，支持 --offset。CLI 退出 0 表示操作完成，评测结果以 gateVerdict 和 staged 为准，参数、作用域或审批无效退出 1。

## 执行器及预算

mock 按词法计算输入与输出，花费为零。HTTP 须显式选择 `--runner openai` 或 `--runner anthropic`，提供 `--base-url`（含版本前缀）、`--model`、`--micros-per-token`（单 Token 微美元保守上界）。非本机要求 HTTPS 和正单价。仅从进程的 OPENAI_API_KEY 或 ANTHROPIC_API_KEY 取密钥，无重定向与自动重试。默认 --timeout 30 秒，--max-output 2048。外部运行会发送技能入口、提问及需要的文件种子，应由操作者事先核准材料和端点。

预检核算三倍用例数及可选生成调用，HTTP 按提示 UTF-8 字节数加 64 与输出上限预留，生成后用实际候选再核一次。每次请求前检查剩余额度，返回后累计实测 usage。costMicros 按配置上界计算，不代表供应商账单。服务端若报超额会立即停机，已经发出的单次请求无法撤销。无可靠用量时标 usageUnknown，停止继续请求，不把未知解读为零开销。

[OpenAI Chat Completions](https://developers.openai.com/api/docs/guides/prompt-caching) 的 prompt_tokens 已含缓存部分，先扣去 prompt_tokens_details 里的 cached_tokens 与 cache_write_tokens 得 input。[Anthropic Messages](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) 的 input_tokens、cache_read_input_tokens、cache_creation_input_tokens 分列。两者统一为全量上下文与输出 Token `input + cache_read + cache_creation + output` 和非缓存计费 Token `input + output`。分臂指标不含生成调用，预算账单包含生成调用。Rust 换芯必须保留相同的计量、裁决、拒绝路径、计划规范化与备份兼容性。
