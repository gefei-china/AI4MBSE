# AGENTS.md — AI4MBSE 项目导航（给 AI 编码助手看的唯一入口）

> 2026-09-17 建立。**改代码前先读本文件**，它告诉你"改哪个功能只需看哪几个文件"，
> 避免通读 1,541 行 index.html 与全部 40 个阻塞脚本（那是当前 token 成本的最大来源）。
> 禁读区见 `.cursorignore` / `.traeignore` / `.aiignore`（三份内容一致）。

---

## 1. 技术栈与铁律

- 后端：FastAPI + SQLite（`main.py` 只做装配；业务在 `routers/` / `services/` / `repositories/`）
- 前端：**原生 JS，无框架、无构建、无打包**（`static/index.html` + `static/js/mods/01..37-*.js`）
- 铁律 1：前端模块在**全局作用域**，页面用内联 `onclick="fn()"` 调函数 → **改函数名/挪文件会静默失效**，改完必须浏览器验证。
- 铁律 2：**`index.html` 已无任何内联 `<script>` / `<style>`**（2026-09-18 S6 迁完，220,607 → 200,435 字节 / **1,541 行**，42 个 `<script src>`，内联计数均为 0）。
  ⚠️ 行数只作参考：**本文件与各类文档中的行号引用会随每次结构变更持续失效**，定位请写 `模块.符号`（实测 `esc` 在 `01-core.js:16`、`escA` 在 `:18`、`window.toast` 在 `:70`）。
  新增逻辑一律新建 `static/js/mods/NN-xxx.js` 并加 `<script src>`（**注意加载位置**：依赖页面 DOM 的模块要放在该 DOM 之后）。
- 铁律 3：新增/修改后端功能**必须走 `services/` + `repositories/`**，不要在 router 里直接写 SQL（存量 ≈971 处是历史债，只做新老划断）。
- 铁律 4：**私有化离线部署**，不引入外部 CDN / 构建链 / 新依赖。

### 1.1 分层归属（2026-11-25 P1，**改任何模块前先看这里**）

原来 75 个业务模块散在仓库根（1.6 MB），现在已物理归位到 4 个分层包（随后又有 9 个原本住在 `core/` 的应用服务归位到 `services/`，`core/X.py` 留垫片；归属表共 91 条）：

| 层 | 位置 | 内容（示例） | 允许依赖 |
|---|---|---|---|
| 域内核 | `core/domain/` | 本体（`ontology_owl` / `ontology_semantics` / `ontology_reasoning`）、SysML 元模型与校验（`sysml_ast` / `sysml_profile` / `sysml_v2_check`）、`glossary` / `text_normalize` / `ingest_gate` | 只 `core.*` |
| 适配层 | `adapters/` | `graph_db`、`vector_index`、`fts_search`、`semantic_cache`、`mcp_client`、`zhiyuan_client`、`web_tools`、`sandbox` | `core.*` + `database` |
| 应用服务 | `services/` | `knowledge_engine`、`entity_resolver`、`triple_store`、`vector2graph`、`sysml_importer`、`memory_service`、`task_queue`、`hil_service`、`metrics_core`、`governance`、`report_generator` … | `core.*` `adapters.*` `repositories` `database` `llm` `knowledge_pipeline` |
| Agent 工具 | `services/tools/` | 全部 `*_tools.py`（`file_tools` / `sysml_*_tools` …）+ 全部 `register_*.py` | 同上（与 `services` 同层） |

- **根目录同名文件只是 6 行兼容垫片**（`sys.modules[__name__]` 别名），让 `tools/` 750 个脚本、
  85 个门禁/测试、`docs/` 里的旧路径继续可用，且**模块身份唯一**（不会有两份状态）。
  ⇒ **绝对不要往垫片里加代码**，也不要新增根目录业务模块：`verify_layer_ownership.py` 会判红。
- 新代码一律写新路径（`from adapters.graph_db import get_writer`）。产品代码里旧路径实测 **0 处**。
- 真正权威的归属表（含每个模块路径 / 是否 CLI / 12 条存量依赖豁免及理由 / 全仓越界基线 6 处（2026-11-25 从 87 分六批收敛 81 处；余 6 处为 database 切库 patch 约束 + 已登记豁免的真反向依赖））：
  **`docs/architecture/layer_ownership.json`**；设计说明见 `docs/architecture/分层归属与约束-20261125.md`；**改 `stream.py` 前必读** `docs/architecture/stream-py拆分规避契约-20261125.md`（105 个门禁读它的源码文本，禁止随意搬方法）。
- ⚠️ 拼仓库根下的资产（`checker.jar` / `sysml.library` / `sysml_models` / `mbse.db` / `integrations/*.json`）
  必须用 `core.paths.repo_root()`，**不要再用 `dirname(abspath(__file__))`** ——搬进子目录后它会指向包目录，
  而"路径错 + 上层 except"= 校验器静默 unavailable（P1 前有 11 个模块这么写）。
- ⚠️ **新建层/新目录后必须登记进 4 处扫描器白名单**，否则该目录会**悄悄从账本里消失而门禁仍绿**：
  `tools/scan_silent_except.py:PRODUCT_DIRS`、`tools/verify/verify_gate_portability.py:APP_DIRS`、
  `tools/verify/verify_no_fake_actor.py:SCAN_DIRS`、`tools/verify/verify_no_mutation_residue.py:_scan_dirs`。
  实测教训：`adapters/` 漏登记 ⇒ 静默兜底总数 2564 → 2508，差的 **56 条正好等于** `adapters` 单独扫出的
  silent 数，看上去像"治理见效"，实际一条都没少。现由 `verify_layer_ownership.py` 的 **[F1]** 强制。

## 2. 功能 → 文件映射（改这个功能，只看这几处）

| 我要改… | 前端 | 后端 |
|---|---|---|
| 导航/路由/面包屑/标题 | `js/mods/02-shell.js`、`index.html`（mainnav） | — |
| 命令面板 KBar / 全局快捷键 / 主题 | `js/mods/37-kbar.js` | — |
| toast / 错误浮层 / 全局错误兜底 / alert 桥接 | `js/mods/01-core.js`（唯一实现，S6-4 起） | — |
| 知识域**五个**顶层 Tab（数据看板 / 资料库 / 图谱工作区 / 本体模型 / 术语词典），默认落点=数据看板(kb-a) | `index.html`（`#kbhub-tabs` → chip `kbhub-tab-a/e/d/c/t`）、`js/mods/15-kb.js`（`loadKBTab`） | `routers/knowledge_parts/*` |
| 会话列表 / 新建任务 / 角色快捷 / **澄清作答与中断固化**（`/clarify-answer` 支持 `free_text`、`/messages/partial`、消息接口回传 `pending_clarify`） | `js/mods/03-chat.js`、`12-chatsend.js`、`11-pipeline.js`（澄清卡/提示条/执行详情） | `routers/conversations.py`、`repositories/conversation_repo.py` |
| 左侧「项目」组（项目 = 任务容器；数据来源 = 本地工作空间 / 远端 SSH；项目内任务列表） | `js/mods/41-projects.js`、`index.html`（`#gnav-project`）、`css/gnav.css`（§16/16.1） | `routers/projects.py`、`repositories/project_repo.py`、`database/migrations/columns.py`（`projects.source/workspace/remote`） |
| 消息渲染 / Markdown / 卡片 | `js/mods/05-markdown.js`、`06-cards.js` | `routers/conversations.py` |
| 归一确认（人在回路） | `js/mods/07-norm.js`、`06-cards.js`（入口按钮） | `services/norm_apply.py`、`routers/conversations.py` |
| 文档库（文档上传/列表/生命周期） | `js/mods/20-docs.js` | `routers/meta.py`（`/api/documents/*` 共 20 个端点）、`knowledge_pipeline/ingest.py` |
| 知识库页装载 / 分页组件 | `js/mods/15-kb.js` | `routers/knowledge_parts/*` |
| 本体模型 / 术语词典 | `js/mods/21-ontology.js`、`23-ontform.js`、`18-glossary.js` | `core/domain/ontology_*.py`、`routers/glossary.py` |
| 知识图谱（视图/编辑/推理） | `js/mods/25-graphview.js`、`26-grapheditor.js`、`34-graphtabs.js`、`22-ontgraph.js` | `adapters/graph_db.py`、`services/triple_store.py`、`routers/graph_workspace.py` |
| 分支 / MR / 合并 | `js/mods/27-branch.js`、`24-graph.js` | `repositories/branch_repo.py`、`routers/branches.py` |
| 能力中心（Agent/技能/工具/插件） | `js/mods/28-studio.js`、`30-agents.js`、`36-capability.js` | `plugin_system/*`（插件数据访问层在 **`plugin_system/store/`**，2026-09-18 由 `store.py` 拆包）、`routers/plugins.py`、`routers/studio_parts/*` |
| 影响分析 / 仿真 / 一致性 | `js/mods/09-impact.js` | `services/impact_engine.py` |
| 报告 | `js/mods/13-reports.js` | `services/report_generator.py`、`routers/reports.py` |
| 用户/角色/权限 | `js/mods/31-admin.js` | `routers/users.py` |
| 审计 / 运行监控 | `js/mods/19-governance.js`、`31-admin.js` | `routers/meta.py`、`services/governance.py` |
| Agent 流水线 / 提示词装配 | （运行时，无 UI） | `agent/pipeline_parts/*`（`stream.py` 为 SSE 主路径；`common.py` 是唯一 shared） |
| SysML 解析 / 导入 | `js/mods/14-sysml.js`、`08-sysmlview.js` | `services/sysml_importer.py`、`core/domain/sysml_profile.py` |
| 视图→图谱（v2g） | `js/mods/17-v2g.js` | `services/vector2graph.py` |
| 建表 / 补列 / 数据迁移 | — | `database/migrations/*`（S7-3 起按域分 8 个文件）、`database/schema.py`（**唯一定序编排者**，顺序即语义） |
| 配置 / 参数 | `js/mods/35-ctxconfig.js` | `core/config.py` |
| 记忆（沉淀/召回/遗忘/分层/双时态/周报） | `js/mods/30-agents.js`（项目记忆台账）、`45-memory.js`（如新增页则挂这里） | `services/memory_service.py`（读写与生命周期）、`services/memory_dream.py`（离线做梦+apply 四分支）、`services/memory_scheduler.py`（6h 维护 + 每日做梦调度）、`services/memory_stats.py`（周报口径）、`agent/memory_recall.py`（召回）、`routers/memory_admin.py`（`/api/memory/stats/*`）；门禁 `tools/verify/verify_memory_*.py` |

## 3. 必知的 54 个坑（按任务类型先读分册）

> ★ 2026-12-03 分层：坑位正文已**逐字**迁到 `docs/agent-guide/必知坑位分册.md`，编号不变。
> AGENTS.md 仍是唯一入口；下列场景**必须先读分册**再动手，不得只看本节摘要。

| 任务涉及 | 必读 |
|---|---|
| 前端模块 / 浏览器验证 / 内联 onclick / XSS | 分册坑 1–6、12–13、15、17–23、36、40、46–51 |
| 后端分层 / router / SQL / 迁移 / 新表接入 | 分册坑 7–9、14、19、25、35、37、43 |
| 门禁 / 评测 / 变异自证 / 数字口径 | 分册坑 10–11、24、26–34、38–39、44–45 |
| 起服务 / 配置覆盖 / 日志句柄 / 端口占用 | 分册坑 6–7、31、43、45 |
| 版本控制 / 文档权威 / 已废弃能力 | 分册坑 14、52–54 与本文 §4.1 / §5 / §6 |

**全局铁律仍在 §1**：前端全局作用域、index.html 无内联脚本、后端走 services/repositories、不引外部依赖。
## 4. 起服务 / 验证

```powershell
# 起服务（后台）
Set-Location "C:\Users\gefei\WorkBuddy\2026-08-04-19-05-52\mbse_system"
$env:PYTHONIOENCODING="utf-8"; & ".\.venv\Scripts\python.exe" -X utf8 main.py
# 健康检查
Invoke-WebRequest http://127.0.0.1:8000/api/dashboard -UseBasicParsing
```

### 4.1 起服务时最容易出的两个错（2026-10-28 一夜连踩 3 次）

**① 用 shell 重定向把日志写到文件 ⇒ 父 shell 被回收后日志会「瞎掉」**
`python main.py > x.log 2>&1` 起出来的进程，其 stdout 是**父 shell 给的句柄**。
父 shell 被回收后，进程可能仍在应答 200，但**日志从那一刻起停止写入**
（实测：23:57:29 之后无任何输出，而服务一直健康）⇒ 出问题时空有"服务正常"、无任何证据。
规避：让**进程自己**持日志句柄（`open` 后 `os.dup2` 到 fd 1/2），
这样日志只依赖本进程的文件句柄，与父 shell 生死无关。
（本机现成的范例是 `tmp/_serve.py`，但它在 `tmp/` 下、**不进版本库**，
 换机器/清过 tmp 就没有 ⇒ 这两段字面说明才是可迁移的部分。）

**② 端口可能已被别的会话占着 ⇒ 「重启成功」是空操作**
实测：连发 3 次启动，任务回执分别是 `exit 127` / `failed` / `completed`，
而 8000 上跑的其实是**另一个会话**起的进程。若只看"命令跑过了"就宣布重启成功，
后面所有实测都在旧进程的旧代码上做。
规避——**三条一起看，缺一条都不算重启成功**：
1. PID 变了（`netstat -ano | grep :8000`，与重启前对比）；
2. 进程启动时间 > 本次代码的修改时间（`ls -l` 看目标文件 mtime）；
3. **功能证据**：找一个只存在于新代码里的日志行，触发一次真实请求后看它是否从 0 变 1。

**③ 反过来也成立：回执 `failed` / `exit 127` 不代表服务没起来**
上面 ② 与这条看似矛盾，其实是两个不同层面的回执，必须分开看：
- 后台任务的退出码描述的是**那层 shell 包装**的下场（被回收时给 `exit 127`）；
- 服务进程本身是 `exec` 进去的，**可以完全正常地活很久**。
实测：某次启动任务回执 `exit 127`，对应进程从 00:04 连续服务到 08:35（**8.5 小时**，
期间多轮真实请求全部 200、日志持续写入）。
⇒ **不要用后台任务回执判断服务死活**；只认 ①端口 + ②启动时间 + ③功能证据。
（我因为把回执当证据，连续两次得出"服务没起来/被回收"的错误结论。）


- **前端改动必须浏览器验证**（不要只看代码）：`tmp/verify_*.js` 里有现成模板，用 agent-browser 在**一个 node 进程内**串行跑 open→eval→screenshot→close（跨 PowerShell 调用会丢会话）。
- 关键断言：`#mainnav` 导航项与高亮、`.page.on` 页面类名、`#br-cur` 面包屑、`ab("errors")` 为空。
- ⚠️ **验证 payload 的选择器必须限定作用域**：同一类容器可能**同时存在多份**（例：左侧「项目」组里
  每个展开的项目都有自己的 `.gp-tasks`，首屏还会自动展开一个）。`container.querySelector('.gp-tasks')`
  会命中**第一个**（可能是别人的空任务区）→ 断言假失败、甚至 `getComputedStyle(null)` 直接抛错
  （2026-09-24 实测）。正确做法：先定位目标行，再 `rowEl().parentElement.querySelector(...)` 取它自己的块。
- 后端改动：`python -m py_compile <files>` + `tools/verify/` 下的脚本；pytest 用 `pytest.ini`（**指向独立测试库，不要连生产 `mbse.db`**）。
- **结构治理（拆分/搬运）必须自证"纯搬运"**：改动前用 `ast.unparse` 把每个顶层函数的源码序列化成指纹，改动后重新生成并**逐字符比对**；`database/migrations.py` → `database/migrations/`（S7-3）即用此法证明 49 个函数零差异。
- ⚠️ **若干验证脚本按"源码文本"断言**，它们对 `agent/pipeline_parts/*.py` 断言**精确子串**（含局部变量名与切片写法）。**拆这些文件时被断言的方法必须留在原文件且文本逐字不变**（禁止改名、禁止重排、禁止重命名局部变量）。
  - 在 `tools/verify/`：`verify_token_budget.py`、`verify_s4_prompt.py`、`verify_s4_toolname.py`、`verify_s4_calls.py`。
  - 在 `tests/manual_verify/`（**注意不是 `tools/verify/`，此前本文件写错过**）：`verify_p1_blocking_smoke.py`、`verify_p1_perf.py`。后者会**以子进程**跑前者并校验其退出码，故前者的失败会连带后者报 `REG` 失败。
  - ✅ 实测（2026-09-23）：**只改模块级 docstring / 顶部注释**（不动任何函数体文本）**不会破坏这些断言**——改完 `*_parts/` 全部头注后，上列 4 个 `tools/verify` 脚本仍全绿（31/33/17/45 项）。风险只在改**函数体**。
  - 两处**存量失败（与本批次无关，2026-09-23 复核于 HEAD）**：`verify_s4_calls.py` 有 3 项关于 `agent/rag.py` top_k 的断言失败（45/48）；`verify_p1_blocking_smoke.py` 的 `C2/C3 e2/e9 已被合并为 deprecated` 失败（24/26，该脚本用**临时库** `%TEMP%/mbse_p1_blocking_smoke.db`，不碰生产库；`C1 auto_merged≥2` 通过 → 是"合并后未置 deprecated"的行为差异，非数据缺失）。**未修**，留待对应线处理。

## 4.1 版本控制（2026-09-18 起必须遵守）

- 仓库已有 git 基线：`master`，标签 **`baseline-20260918`**（= S0–S5 优化完成后的快照）与 **`nav-consolidate-20260918`**；工作区干净。
- ⚠️ **跟踪文件数一律现算，不写死**：本条原写「当前 476 个跟踪文件」，因 `e744982` 拆 `plugin_system/store.py` 为包后未同步而失真（476 → 487）。请用 `git ls-files | wc -l` **现算**（2026-09-18 为 **492**）。同类风险同本文件开头对行号引用的告诫。
- **动高风险代码前先提交**，再开分支：`git switch -c refactor/xxx`；每完成一小步就 commit（提交信息写清"改了什么 + 验证了什么"）。
- **一次提交只装一件事**：改用 `git add <具体路径>`，**不要用 `git add -A`**——多人在同一仓库并行改动时，`-A` 会把别人的改动卷进你的提交。
- 回滚单文件：`git checkout -- <file>`；看基线差异：`git diff baseline-20260918 --stat`。
- **不要把运行期产物交给 git**：`java-runtime/`、`fuseki/`、`data/`、`tmp/`、`outputs/`、`screenshots/`、`static/uploads/`、`static/skill_packages/`、`tools/legacy/`、`*.db`、`*.log`、`*.bak-*`、`*.pres5` 均已在 `.gitignore`（新增此类目录前先补忽略规则，并**记得锚定根目录**，见坑 14）。
- **`__init__.py` 必须入库**：包初始化文件承载着 re-export 与 router 装配，缺了它克隆即崩。反查：`git ls-files '*__init__.py'` 的数量应与磁盘一致。
- **文档/注释引用代码时优先写 `模块.符号`，不要只写行号**：行号随每次结构变更失真（本文件此前就因 `esc/escA` 迁移而留过一条错事实）。必须给行号时，请同时给出符号名。
- **换行符口径（2026-09-24 更正；此前本文件写「`core.autocrlf=false`」是错的，且这条更正**仓库文档一直没跟上**）**：实测生效值是 **`true`**，且**本仓与用户全局都没有设**——来源是**系统级** gitconfig（`git config --show-origin --get core.autocrlf` 可验）。**路径取决于用哪个 git**：本工具链 bash 里的 `git` 报 `…/PortableGit/versions/1.2.0/etc/gitconfig`，另一处实测报 `C:/Program Files/Git/etc/gitconfig` —— **两个都是系统级、值都是 `true`**，别以为其中一个是错的。
  - 机制：`git add` 做 CRLF→LF 归一（**入库 blob 全是 LF**；`git ls-files --eol` 实测 `i/crlf = 0`），`git checkout` 按 CRLF 写回工作区（工作区 114 个 CRLF + 17 个 mixed）。跨 Git 配置的协作方一对比就是**全量 diff**（即 `docs/代码优化遗留事项核查-20260918.md` D-2 那条「混合换行」，此处给出机制解释）。
  - ✅ **在本环境 `git add` 本身是安全的**（归一后入库），本批 41 个文件实测仅 **75 增 46 删**、单文件 1~3 行，**内容未被换行污染**。
  - ⚠️ **不要"照旧文档改回 false"**：那会让所有 CRLF 工作区文件**立刻显示为已修改**（blob 是 LF、工作区是 CRLF，取消归一后逐字节不等）。根治只能加 `.gitattributes`（`* text=auto eol=lf`；因 blob 已全 LF，**不动任何 blob**）；`git add --renormalize .` 属破坏性操作，**必须先问用户**。以上均**未擅自改**，已在 D-2 标为**待拍板**。
  - 判断"某文件 git 认为有没有变"，别信编辑器显示的换行符，用 `git diff --stat` 看规模。
- 完整约定与回滚演练见 `docs/版本控制使用约定-20260918.md`。

## 5. 文档索引（哪些是权威）

| 想看 | 读这个 |
|---|---|
| 54 个坑位正文（§3 逐字分册） | `docs/agent-guide/必知坑位分册.md` |
| 用户级 mbse 技能何时用 / 何时不用 | `docs/agent-guide/技能使用边界.md` |
| 记忆与权威约束的边界 | `docs/agent-guide/记忆权威边界.md` |
| 代码优化计划（token 成本 / 结构治理 / 移除清单 / 执行记录） | `docs/代码优化方案-20260917.md` |
| 导航结构现状与残留审计 | `docs/导航结构与整合残留审计-20260917.md` |
| 资料库按文件结构管理设计方案 | `docs/资料库-文件结构管理设计方案-20260917.md` |
| 项目（工程）入口调研与设计方案 | `docs/项目工程入口-调研与设计方案-20260917.md` |
| 议题 3/4 实施记录 | `docs/议题3-4实施记录与交付索引-20260917.md` |
| 已过期/被取代的方案 | `docs/_archive/`（**不要**把归档文档当现状依据） |

## 6. 已废弃能力（不要再实现一遍）

- **独立导航项「术语词典」「本体模型」「AI 建模」已移除**（2026-09-18）：知识域收敛为单一导航项「知识中心」，
  内容改为页内顶层 Tab（`#kbhub-tabs` 共 **5** 个：数据看板 / 资料库 / 图谱工作区 / 本体模型 / 术语词典，默认落点 kb-a）；
  建模入口统一由「＋ 新建任务」承担。
  术语词典是 `kb-c` 的**显式子态**：进入前须置 `window._kbCtxTerms = true`，`15-kb.js` 据此分流；
  其余入口（深链 / 侧栏 / 角色快捷）一律落「本体模型」。详见 `docs/导航收敛-术语词典与本体模型并入知识中心-20260918.md`。
- 消息级「⚠ 需要确认 · SysML 产物入库」审批卡 —— 2026-09-17 移除，入库真实入口是 **图谱工作区 · 版本历史 →「📦 工程入库」**。
- 单版本「入库」入口（`14-sysml.js` 顶部注释）—— 归档动作已收敛为工程级一次性操作。
- `register_zhiyuan_agent.py` —— 2026-09-17 删除（一次性脚本，效果已落库 agents id=275；权威定义见 `docs/_archive/zhiyuan_mgmt-agent-snapshot-20260917.json`）。
- 「合并队列」页与「模型配置」独立页 —— 已并入 `kb-d` / `studio/st-model`。
- `database/migrations.py` 单文件 —— 2026-09-18 S7-3 拆为 `database/migrations/` 包（按域 8 文件 + `__init__.py` 显式 re-export 全部 49 个符号）；**不要再往单文件里加迁移**。
