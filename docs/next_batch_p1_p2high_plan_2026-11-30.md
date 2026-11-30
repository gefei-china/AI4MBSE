# 下一批修复计划：P1 存量 + P2 high 类型

日期：2026-11-30
状态：**计划已定稿；本批不修改生产代码，只做本地提交，暂不推送 GitHub。**

## 1. 范围与数据来源

| 来源 | 规模 | 本计划取用 |
|---|---|---|
| `docs/ocr_scan_services_2026-11-30.json` | 121 文件 / 639 条（critical 9 / high 125 / medium 337 / low 168） | 125 条 high（其中 bug 107 / security 13 / performance 3 / other 1 / maintainability 1） |
| 上一轮优先级定序的 P1 存量 | 2 项 | `register_alternatives_tools` 差集清理、`esc()` 引号注入 |
| 已完成批次 | 第 10 / 11 / 12 批 | 只用于排除重复排期，不在本计划内再修 |

**核实纪律**：扫描意见只是线索。进入修复前每项必须过三关：① 读真实代码确认触发路径；② 用内存库或纯函数实跑复现；③ 写进门禁并做变异自证。任何一条不满足就降回「待分诊」，不写成「确证缺陷」。

## 2. 已修项：明确排除，避免重复排期

以下 high 条目在第 11 / 12 批已闭环，不再进下一批：

- `artifact_materializer.py:54`（字符串往返丢内容）、`:176`（物化幂等）—— 第 11 批已修。
- `rag_rerank.py:63`（空来源 `max()`）—— 第 11 批已修。
- `job_queue.py:418`（`str.sorted`）—— 第 11 批已修（`:422` 租约续期是另一条，保留在 W4）。
- `tools/file_tools.py:231`（错误条目取 `name`）—— 第 11 批已修（`:115` / `:192` 是另两条，保留在 W4）。
- `tools/methodology_profile_tools.py:220`（缺 `rule` 字段）—— 第 12 批已修（`:176` / `:260` 保留在 W4）。
- `tools/register_alternatives_tools.py:297`（发现失败静默）—— 第 11 批已修（`:397` / `:332` 保留在 W4）。
- `knowledge_service.py:512`（时间窗本地墙钟）—— 第 12 批已修（`:77` / `:452` / `:545` 保留在 W1）。

## 3. 波次与顺序

### W1 写入与审批链的数据完整性（下一批最先修，11 项）

共同特征：都是「写入/批准/提交」路径上的作用域、幂等或事务边界缺陷，且已有真实调用入口。

| # | 位置 | 缺陷线索（待读码确认） |
|---|---|---|
| 1 | `knowledge_service.py:545` | 自动批准 UPDATE 只按时间窗，无 `batch_id` / `sysml_version_id` / `source_doc` 限定；并发入库会误批别人的 pending 三元组 |
| 2 | `knowledge_service.py:452` | 失败版本的三元组也进入 `vids`，脏数据被自动批准并提交入图 |
| 3 | `knowledge_service.py:77` | 发布闸门异常被吞成 `disabled/off`，绕过治理直接发布 |
| 4 | `hil_service.py:349` | 批次合并未保存合并项自己的 `idem_key`，重复提交不命中幂等 |
| 5 | `hil_service.py:359` | 合并 UPDATE 异常被吞但仍返回 `batch_merged=True`，写请求静默丢失 |
| 6 | `hil_service.py:358` | JSON 序列化后按 8000 字符切片，可能切成半截 JSON；后续 `loads` 失败回落单条执行 |
| 7 | `hil_service.py:623` | 异常路径无条件 UPDATE，绕过 `status` 条件，覆盖并发决策 |
| 8 | `triple_commit.py:151` | 实体身份只按 name 索引，唯一键是 `(name, entity_type)` 且查询缺 branch，同名异类型/跨分支错配 |
| 9 | `triple_commit.py:161` | 跨批次属性提交走死代码，永远解析不到早前批次的实体 |
| 10 | `triple_commit.py:106` | 不可解析三元组长期占住 `limit` 窗口，后续行饿死 |
| 11 | `triple_commit.py:115` | `BEGIN IMMEDIATE` / `commit()` / `rollback()` 与调用方事务归属不一致 |

**门禁策略**：内存库真跑并发交错场景；断言 UPDATE 的作用域过滤、幂等键、半截 JSON 不落库、身份键含类型与分支；每项配变异自证。

### W2a SWRL 规则执行（8 项）

| 位置 | 缺陷线索 |
|---|---|
| `swrl_materializer.py:65` | 按逗号朴素切分破坏带引号字面量，`hasLabel(?x,"a,b")` 被切成 3 段 |
| `swrl_materializer.py:206` | 常量端点被忽略，`objectProp(SomeConstant,?x)` 匹配所有同谓词关系 |
| `swrl_materializer.py:220` | 常量主语在数据属性原子里未过滤，遍历所有实体 |
| `swrl_materializer.py:231` | 第二个变量已绑定时被覆盖，join 产生笛卡尔式伪事实 |
| `swrl_materializer.py:250` | 未绑定头变量回退成原始文本 `'?x'`，生成伪事实 |
| `swrl_engine.py:328` | 缺 JPype 就提前返回，纯 SQL 的确定性回退路径被整个禁用 |
| `swrl_engine.py:398` | 跨规则按三元组去重，后一条规则的事实被吞，计数与清理口径失真 |
| `swrl_engine.py:439` | 清理范围取自请求参数而规则表已过滤失效 id，误删在役事实 |

**门禁策略**：纯函数级断言解析/绑定/连接语义；无 JPype 环境下真跑回退路径；覆盖计数与清理范围。

### W2b 本体迁移正确性（4 项）

| 位置 | 缺陷线索 |
|---|---|
| `ontology_migration.py:88` | `_xsd_convert` 把 `None` 写成字符串 `"None"`，且缺 `date` / `dateTime` 分支 |
| `ontology_migration.py:511` | op payload 缺 `domain_classes`，dry-run 估算与 apply 实际范围不一致 |
| `ontology_migration.py:148` | `limit_per_kind` 切的是合并后清单，基数类违规被前几类挤掉 |
| `ontology_migration.py:584` | `failed` 行被当成已存在，重建同一计划时全部跳过，plan_id 变 0 |

**门禁策略**：临时库 dry-run 与 apply 对齐；四组变异自证。

### W3 重规划、编排与身份（12 项）

- `replan_confirm.py:181`（`confirm_id` 未校验，总取 `arr[-1]`）、`:181`（pop 与写回分两次加锁，存在并发空窗）、`:130`（同秒两次 `open_` 生成相同 id）。
- `replan_redraw.py:203`（已取消任务被重画重跑）、`:220`（失败原因追加后被 `[:1000]` 截断，重派拿不到新信息）、`:545`（LLM 入口缺同款终态过滤）。
- `orch_supervisor.py:307`（闭包捕获循环变量 `mode`）、`:225`（预算只算一次，可超额自动续跑）、`:333`（工作线程在事务提交前启动）。
- `entity_resolver.py:82`（配置阈值被 staging_fuse 默认值恒覆盖）、`:116`（忽略 branch 维度）、`:446`（半合并脏数据无法整体回滚）。

**门禁策略**：并发时序夹具 + 同秒 id 唯一性 + 预算边界 + 分支维度过滤 + 回滚完整性。

### W4 工具安全与 P1 前端（P1 2 项 + high 6 项）

| 项 | 位置 | 缺陷线索 |
|---|---|---|
| P1-1 | `register_alternatives_tools.py:397` | 差集清理删掉所有非本次计算出的绑定，包括运维手工添加的绑定 |
| P1-1 | `register_alternatives_tools.py:332` | 运维在前端可编辑的默认策略行，每次重跑被无条件 UPDATE 覆盖 |
| high | `tools/file_tools.py:115` | 白名单目录内符号链接可逃逸到数据库/配置路径（用 `abspath` 而非 `realpath`） |
| high | `tools/file_tools.py:192` | `deny_roots` 默认空串，注释声称默认拒绝系统目录 |
| high | `tools/methodology_profile_tools.py:176` | `doc_ids` 传字符串时逐字符迭代，读错文档 |
| high | `tools/methodology_profile_tools.py:260` | 阶段切片精确匹配与 `STAGE_SLICES` 的点分子键不一致 |
| high | `job_queue.py:422` | 长作业全程不续租，默认租约 300s，第二个 worker 可重复执行 |
| high | `rag_rerank.py:206` | 导入异常时跳到 `_pid` 使用点，名称未定义 |
| P1-2 | `static/js/mods/01-core.js:16` 及 21 文件 / 101 处 | `esc()` 不转义引号，内联处理器存在存储型跨站脚本 |

**门禁策略**：符号链接逃逸与拒绝默认值用临时目录实跑；重注册保留手工绑定；前端项须先定中央转义策略，再用真实浏览器验证渲染与交互，单独一批交付。

## 4. 未排期部分的处理

125 条 high 中，上表明确列出 41 条（W1 11 / W2a 8 / W2b 4 / W3 12 / W4 6）。其余 84 条尚未逐条读实现，状态是**待分诊**，不是「已确认有缺陷」也不是「已决定不修」。每完成一波后，用同一判据（真实触发路径 + 可实跑复现 + 可变异自证）从剩余项里挑下一波，避免把扫描器意见直接当工单。

## 5. 本批动作与边界

- 本文件是下一批的排期依据，写完后**仅本地提交**，按用户要求暂不推送 GitHub。
- 不修改任何生产代码、不新增门禁、不改 manifest / CI。
- 服务已用项目自带解释器启动在 `127.0.0.1:8000`，健康检查 `GET /api/dashboard` 返回 200；该操作不产生代码差异。
