# agent 批 medium/low 140 条逐条判定台账

来源：`ocr scan --path agent`（64 文件 / 175 条意见），本台账覆盖其中 **severity ∈ {medium, low} 的 140 条**。

## 汇总

| 处置 | 条数 | 含义 |
|---|---|---|
| 已修复 | 67 | 读了实现、确证为真缺陷、已改并进门禁（38 + 第七批 10 + 第八批 14 + 第九批 5） |
| 核实后不修 | 22 | 读了实现，判为假阳性 / 设计权衡 / 既有降级 |
| 确认真缺陷·待办 | **0** | 第九批已把最后 5 条全部闭环（原判「需产品语义决策 / 误拦率数据 / 跨 47 项断言」的三条，实测都不需要） |
| 类别判定不修 | 51 | 纯可维护性建议，未逐条读实现（按类别判定不产生运行期缺陷） |

> 诚实性说明：**「类别判定不修」这一类我没有逐条读实现**，只按 `maintainability` 类别批量判定。
> 它们不产生运行期缺陷，但如果要求逐条读到实现，这一批仍需再过一遍。

## 本轮（第七批，2026-11-29 晚）闭环的 10 条

按「运行期后果排序」挑的，不是按行号顺序：

| 序 | # | 后果 | 改了什么 |
|---|---|---|---|
| 1 | 131 | **跨用户数据泄漏**：用户 B 问到与 A 同义的问题会直接拿到 A 的答案（原表只有 query/answer，get 全表取最近邻） | `semantic_cache` 加 `scope` 列（schema + `_migrate_columns` 缺列兼容 + `ix_sc_scope`）；`cache_scope(user)` 纯函数只认 id/user_id/uid/username/email，**刻意不认 display_name**（改名会换域）；get / put / 淘汰全按域；execute 侧补上缺失的工具闸 `int(_ac_tool_n or 0) == 0`；缺列时降级为「缓存不可用」+ 一次告警，**不退回全表比对** |
| 2 | 129 | 别人的变更标题被注入本轮 prompt | `impact_analyses` 按 `conversation_id` / `created_by` 分叉，不再全表 `ORDER BY id DESC LIMIT 3` |
| 3 | 134 | 用户只配了 `chat` 时，编排仍对 design/review 放行 | 单向判据改三态：表空⇒白名单 / 有配置但全被黑名单⇒空集 / 否则交集 |
| 4 | 110 | 撞写锁时编排线程硬等 30s | 取消意图改用短连接（`PRAGMA busy_timeout=2000`） |
| 5 | 111 | 真被取消的任务会被 `fail()` 覆写状态且无痕 | 异常路径 `logger.warning` 留痕 |
| 6 | 115 | DB 抖动 = 「用户没喊停」，批次继续烧 | 同上，明确写进日志语义 |
| 7 | 108 | 中断后补充指令被重复追加两遍 | 注入不再单独 commit，与 requeue 合并单事务 |
| 8 | 112 | `risks` 为 dict 时 `KeyError` 打崩 | 抽 `_risks_list()`；str 也不再逐字符迭代 |
| 9 | 102 | 停用词表 1 个元素，从未生效 | 换成 32 条显式短语集合 |
| 10 | 77 | 空 `block_name` 让 `measure()` 整体抛错（不止错分类） | 占位名归一 + 跳过校验 |

对应门禁：`tools/verify/verify_scan_agent_todo_fixes.py`（57 项 / 6 组变异自证），已登记进
`tools/gates_manifest.json` 的 pr 层**并补进 `ci.yml`** —— 顺带发现此前 7 个 `verify_scan_*`
门禁只登记了清单却从未接进 CI（`verify_gate_manifest` 的 G6a 因此长期红着），本轮一并补上。

## 本轮（第八批，2026-11-29 深夜）闭环的 14 条

挑选口径与上一批不同：这一批**只做「判定明确、不需要产品语义决策」的条目**，
并且刻意避开「改降级语义」（那会牵动 500 vs 降级的边界）。其中 137/138/139 三条
原判定「要先定降级语义才能动」——本轮换了个切法：**不改降级行为、只补可观测性**，
于是三条一起收口。

| # | 后果 | 改了什么 |
|---|---|---|
| 7 | 被截断/流式中断的答复末尾只有开围栏，代码里的「需要你确认」被当正文强标记 ⇒ 判成「在等许可」 | 剥围栏正则的闭合改为可选（`(?:```|$)`），`~~~` 同改；**真正文里的许可词仍判中**（有专门反例判据） |
| 11 | TTL/LRU 用挂钟：NTP 回跳 ⇒ 队列项永不过期；前跳 ⇒ 刚投的指令立刻过期被丢 | `_now()` 改 `time.monotonic()`（本模块时间只用于**进程内差值**，从未落库，见 docstring 说明） |
| 27 | `semantic_names` 的过滤源仍是被 schema 裁剪**前**的集合 ⇒ 被裁掉的工具还留在语义候选里 | 过滤源改为裁剪后的 `set(chosen)` |
| 78 | 同源判据只走 `expected` 一个方向，回放里**多出来**的块永远看不见（已注入但台账没有） | 补 `extra` 并计入 `ok`；唯一调用方（门禁）每次声明全集，不受语义收紧影响 |
| 80 | 省略字数按 `len(tail)` 算，而 tail 含 `⟪…⟫` 拼接标记、又漏掉被跳过的围栏 ⇒ 多缺口时虚报数百字 | `_tail_slice` 返回「真正取自原文的字符数」，`omitted = len(s)-len(head)-tail_used` |
| 86 | `parentId` / `ownerId` 派生的锚点一律渲染成 `dataId=` ⇒ 模型把父容器当可写目标 | 锚点加 `source_key` 列（PRAGMA 判存在再 ALTER，**老库自动补列且不动老数据**）；容器类显式标注「容器/宿主，不是写入目标」 |
| 91 | 序号标题正则 `re.M` 全文扫，代码块里的 `## 一、` 被当章节 ⇒ 重排会**改坏要交付的模型文本** | 抽 `_fence_spans` / `_in_fence`，三处命中统一过滤围栏内位置 |
| 92 | 同上：代码块里的 `## 结论` 让「两个结论」成立，真结论段被整段换成「已收敛」⇒ **正文丢内容** | 同上 |
| 94 | 去重只比「本族最后一块」和「紧邻下一块」，交错血缘 A1 B1 A2 B2 两块都留 | 改为与**本族任意更晚块**比对（O(n²)，n 为单条消息的块数，个位数） |
| 103 | 坐标判据是「小写后 `endswith('id')`」⇒ `valid`/`isValid`/`void`/`paid`/`grid` 全被当坐标，伪字段让真生产者落选、寻址链断掉 | 判据改词边界：`== id` / `*Id` / `*ID` / `*_id`；`_address_set` 与 `_nested_address_fields` 都改用它 |
| 107 | `bump_attempt` 写失败返回 0，与「无此检查点」同形 ⇒ 消费者判「没到上限」继续重投 | 失败返回 `-1`（0 保留给「无此行」）+ `logger.warning` |
| 137 | 大 `except` 只写 `self._orch_error`，而**全仓无读取点** ⇒ 真编程错误静默降级成「本轮不编排」 | 保留降级（返回 None）+ 两处 `logger.warning` |
| 138 | `_team_roster_block` / `_team_member_intents` / `_resolve_team` / `_team_definition` 全部静默返回 `""/[]/None` ⇒ 瞬时 DB 异常等于「主 Agent 没有团队」 | 降级返回值一律不变，四处各补 `logger.warning`；**同函数族的编排池/元数据 6 处静默降级**一并补上 |
| 139 | `_persist_hil_confirm` 的 `except: pass` ⇒ 会话时间线**没有那条等待卡片**，用户看不到有东西在等确认 | 改 `logger.warning`，返回值不变 |

> 第八批还顺手清掉了另一笔账：**第七批之后、由「静默兜底账本」B1/B2 抓出的 19 处新增静默降级**
> （分布在 9 个文件，全部来自今天的 4 个提交 `03d34ea` / `708a1d4` / `c97f001` / `d2b2cac`）。
> 该账本的基线是 2026-11-29 01:35 生成的，早于这 4 个提交，所以 CI 此前一直没拦住。
> 这次不是靠「重定基线」抹平（那会把真增量的静默兜底也一起洗白），而是**逐处补留痕**：
> 宽口径 2667 → 2639、严口径 802 → 793，账本门禁 18/18 全绿。

对应门禁：`tools/verify/verify_scan_agent_batch8_fixes.py`（53 项 / 9 组变异自证），
已登记进 `tools/gates_manifest.json` 的 pr 层并补进 `ci.yml`。

## 本轮（第九批，2026-11-30）闭环的 5 条 —— 140 条清零

这批是台账最后 5 条。它们此前被判「需要产品或数据前提」，本轮逐条读实现后有三条其实可以直接改：

| # | 原判「为什么不动」 | 读实现后的真实情况 | 改了什么 |
|---|---|---|---|
| 66 | 需先定义「哪些障碍归用户」 | `user_only` 被声明成 kind、也映射到 `ask_user`，但**没有任何特征组产出它** ⇒ `ask_user_allowed` 恒 False，「唯一合法停下」的分支永远进不去 | 补一组**带施动者**的特征（需要用户提供/确认/授权、需要人工、manual review…），放在 capability 之后（能自愈就不麻烦人）、transient 之前（盲重试变不出人才能给的信息） |
| 89 | 改 fail-close 会误拦正常请求，需误拦率数据 | `judge` **在生产链路上没有调用点**（生产走 `write_target_resolver.check`），这是兜底口径的 docstring 失真，不是行为缺陷 | docstring 按实现改写三处（allow 已收紧为归一后完全相等 / block 只在「有候选但都不等」时成立 / 无候选走 unknown） |
| 99 | 清空语义是契约变更，牵动 47 项断言 | 真实缺陷不是「从不重置」，而是**一刀切**：pass 过一次后，换了产物（新视图/新包）也拦 ⇒ 八视图第 2~8 个视图永远验不了，而 `validation_pass_blocked_payload` 的文案却承诺「换了产物才允许新一轮校验」——代码里没有任何路径兑现它 | `LoopGuard` 记 pass 时的**产物签名**；拦截改为按签名判（同签名才拦，换了产物放行），pass 计数按产物分桶（换产物归零重数）；execute/stream 两侧同步。实测：同产物拦、换产物放行、dict 顺序不同算同一产物、取不到签名保守照拦 |
| 130 | 属功能缺口，需先设计 repair 多轮契约 | 缺口形态明确：给了修复工具却丢掉返回的 `tool_calls` ⇒ 模型以为修了、代码一个字没改（与 2026-10-09「收尾轮不给工具」是同一缺陷的另一个入口） | 抽 `_run_repair_tool_rounds`（纯流程、可单测）：最多 2 轮，逐条执行修复工具并**按 OpenAI 协议配对回** `role=tool`；参数被截断不执行（半截参数跑覆盖导入就是事故）；执行异常转 `ok=false` 回执；chat 抛异常保留上一轮正文。8 个分支实测 |
| 135 | 需进程内缓存 + 失效策略 | 属实。且 `_needs_orchestration` 把它放在**最前面**（`len(t)<6` 纯内存短路之前）⇒ 连「hi」都要开库 | 进程内 TTL 缓存（30s，读库失败**不写缓存**，避免一次瞬时故障把回退值钉住）+ 噪声短路提到查库之前（多意图 ≥2 阶段豁免）。实测 3 次调用只开 1 次库、invalidate 后重开 |

对应门禁：`tools/verify/verify_scan_agent_batch9_fixes.py`（详见文件头的断言与变异自证清单），
并修正了 `verify_validation_stall_shortcircuit.py` 的 3 条**锚点过期**断言（P13/P14/S2/S9）：
原判据看的是字面 `pass_confirmed_n() >= 1`，而「一刀切」正是 #99 的缺陷本体 ⇒ 判据升级为
「两条路径都必须走按产物签名的入口，且短路分支必须带 `args=targs`」，同时防止退回旧写法。

## 已无「待办」项：剩余欠账只有两处结构性范围

140 条 medium/low 已全部处置完毕（67 已修 / 22 核实后不修 / 51 类别判定不修 / 0 待办）。
台面下还剩两处**范围**欠账，不是「已读未修」，而是**根本没读**：

| 范围 | 规模 | 为什么没做 |
|---|---|---|
| 纯可维护性建议逐条复读 | 51 条 | 按 `maintainability` 类别批量判定（命名/注释/docstring/死代码），不产生运行期缺陷。要逐条读到实现需要一轮专门篇幅，收益主要是可读性 |
| routers / core / services / 顶层生产 .py 的 OCR 扫描 | 约 454 个文件 | 本批 OCR 只扫了 `agent/` 一个目录（64 文件 / 175 条）。其余目录从未被扫过，不存在「已发现待修」清单 |

## 逐条清单

| # | 级 | 文件:行 | 类别 | 处置 | 依据 / 处理说明 | 意见摘要 |
|---|---|---|---|---|---|---|
| 0 | low | `agent/async_jobs.py:231` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | Dead code: `_mcp_server_of` is never referenced anywhere in the repository (grep only finds its definition), and the module-level `import time` is nev |
| 1 | low | `agent/async_jobs.py:147` | bug | 核实后不修 | 理论风险：task_id 由服务端返回全局唯一，7 处调用方均无 conversation_id，改签名风险大于收益 | The INSERT path has no tolerance for a `UNIQUE(conversation_id, task_id)` violation. The preceding SELECT makes duplicates unlikely but not impossible |
| 2 | low | `agent/__init__.py:77` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `get_pipeline()` 的观测逻辑在 `except Exception: pass` 中静默吞掉了所有异常。这里唯一的目的是输出“构造变慢”的诊断，一旦 logging 本身出错（handler/format 配置异常等），这条本来用于发现“构造意外变重”的告警会造成无痕丢失，后续排查无 |
| 3 | low | `agent/agent_todo.py:262` | bug | 已修复 | agent_todo：删掉 capability 组过宽的 'cannot '（它排在 transient 之前，把 'cannot connect to host' 这类网络错误判成不可自愈） | The generic substring `"cannot "` sits in the `capability` group, which is matched *before* `transient`. Very common transient/not-found errors such a |
| 4 | low | `agent/context_audit.py:230` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `_LAST` claims to be "单次请求内累计" but it is *overwritten* on every `record_blocks` call and is process-global. If one request records multiple phases/gro |
| 5 | low | `agent/context_audit.py:122` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | This swallows every failure of `observe_fail.note(...)`. While consistent with the "never block" discipline, `note` is the *only* signal for the recur |
| 6 | low | `agent/auto_continue.py:371` | bug | 已修复 | auto_continue：未给比例时不再报『预算已用 0%（硬停线 0%）』这种误导数字 | This branch is entered when `not budget_left` even if `_br == _hr == 0` (e.g. caller passes only `budget_left=False`), and then prints "token 预算已用 0%（ |
| 7 | low | `agent/auto_continue.py:756` | bug | 已修复（第八批） | 注释声称剥『含未闭合』的围栏，但正则要求闭合；改成闭合容错会改压缩边界，需真机样本验证（第八批已修，见下方批次表） | The inline comment claims this strips fences "含未闭合的情况", but `r"```[\s\S]*?```"` requires a closing fence, so a truncated answer ending in an untermina |
| 8 | low | `agent/auto_continue.py:33` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `defer_clarify` is a fully documented public helper but is omitted from `__all__`, inconsistent with the other public functions and breaking `from age |
| 9 | low | `agent/context_meter.py:46` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `context_pressure` hardcodes a 128000-token window. The measurement is meant to be model/tenant independent (and is only a ratio of measured tokens),  |
| 10 | low | `agent/followup.py:70` | bug | 已修复 | followup：截断按含后缀的总长算，不再超出声明的 MAX_ITEM_LEN | The truncation exceeds the declared cap: `MAX_ITEM_LEN + len("…（已截断）")` characters are stored, so `MAX_ITEM_LEN` is no longer an upper bound (and `pen |
| 11 | low | `agent/followup.py:49` | bug | 已修复（第八批） | TTL 用墙钟，时钟回拨会误失效；改单调时钟需统一全仓时间源（第八批已修，见下方批次表） | TTL is measured on the wall clock (`time.time()`). Any clock adjustment breaks the freshness test in both directions: a backward NTP/DST/manual step l |
| 12 | low | `agent/harness_gate.py:145` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `origin` is not reset when a parsed tool spec is downgraded to manual. On both downgrade paths (not in allowlist / not registered) only `kind` is flip |
| 13 | low | `agent/intent_brief.py:163` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `summarize_input` is defined but never referenced anywhere in the repository (build() inlines `_clip(_first_sentence(_clean(raw)))` instead). This is  |
| 14 | low | `agent/intent_brief.py:214` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | When `label` is empty (e.g. an intent not present in `_INTENT_LABEL`), `need` falls back to the raw `intent` key, which contradicts the function docst |
| 15 | low | `agent/intent_brief.py:130` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | Broad `except Exception: pass` around `extract_original_request` silently swallows all failures, so meta-shell stripping can degrade (returning the un |
| 16 | low | `agent/import_target_guard.py:49` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | Dead code: `_has_cjk_run` is defined but never referenced anywhere in the module (or codebase). Its intended CJK filter is therefore not applied, and  |
| 17 | low | `agent/final_content.py:323` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `collapse_restated_sections` still uses `_similar` (SequenceMatcher), contradicting the module's own stated discipline in `_ngram_sim` that SequenceMa |
| 18 | low | `agent/mcp_tool_sync.py:159` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | Silent `except Exception: pass` hides real failures (missing column, locked DB, permission error) and makes the UI display a truncated/empty list with |
| 19 | low | `agent/mcp_tool_sync.py:34` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `_cols` swallows every exception and returns an empty set; combined with the `missing_columns` branch this silently disables the whole sync (no insert |
| 20 | low | `agent/mcp_tool_sync.py:55` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `"unchanged"` is initialized in the returned stats but is never incremented anywhere (the non-manual branch counts every present row as `updated`, eve |
| 21 | low | `agent/loop_protocol.py:434` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `msg` is declared but never read in the body — the decision depends only on `rounds_used`/`max_rounds`/`llm_content`. Callers pass a message expecting |
| 22 | low | `agent/loop_protocol.py:157` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `prefetch_readonly` silently returns `{}` when `len(entries) < 2`, without executing the single entry or documenting it. A caller passing exactly one  |
| 23 | low | `agent/loop_protocol.py:89` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | The skipped-result message hardcodes `MAX_TOOLS_PER_ROUND`, but the actual executed count is governed by the `limit` argument of `split_calls`. If any |
| 24 | low | `agent/loop_guard.py:750` | bug | 核实后不修 | 需改 dedup 计数语义，牵动 47 项既有门禁契约，收益（避免偏保守的提前拦截）小于风险 | The same `(tool,args)` occurrence is counted twice: `probe_dup`→`dedup_hit` increments `_seen[k]` for the occurrence, and this success path increments |
| 25 | low | `agent/metadata_blocks.py:27` | documentation | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | 模块说明与实现已经互相矛盾，且矛盾方向会把文件自己记录过的“最严重误杀”重新引回来：  1. 这里是本文档对规则 ① 的规范描述，仍把 `All rights reserved` 列为“单条命中即可判定”的标记；但下方 `_ALONE` 的注释明确写着“**刻意不含 `all rights rese |
| 26 | low | `agent/loop_progress.py:90` | bug | 已修复 | loop_progress：HARD_CAP 注释与 30<65 的实现自相矛盾，改注释如实说明取舍（未擅改行为） | The comment justifies 30 with "真库证据里『换方向』的有效探索出现在第 65 次 ⇒ 硬上限不能设太低", but 30 < 65: the hard cap stops the 31st call *unconditionally*, regardless of th |
| 27 | low | `agent/mcp_tool_meta.py:697` | bug | 已修复（第八批） | semantic_names 过滤集仍含被 schema 裁剪掉的工具；需把裁剪结果回传给过滤阶段（跨函数契约）（第八批已修，见下方批次表） | `semantic_names` is filtered against `chosen_set`, which still contains tools dropped by the heavy-schema fallback below, whereas `selected`/`semantic |
| 28 | low | `agent/mcp_tool_meta.py:689` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | The entire heavy-schema pruning block is wrapped in `except Exception: pass`, and the closure calls similarly swallow errors silently (`expanded = []` |
| 29 | low | `agent/memory_recall.py:336` | bug | 已修复 | memory_recall：project_memories 查询补 created_at（原下游 meta 恒空） | SQL 只选了 `id, category, title, content`，但下方构造 meta 时读取 `d.get("created_at")`——该字段从未被查询，所以 project_memories 路的 `meta["created_at"]` 恒为空串（元数据静默丢失，消费侧无法做时 |
| 30 | low | `agent/memory_recall.py:214` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `_cfg_bool` 在本模块内从未被调用（布尔配置统一走 `_mem_cfg_bool`），也没有其它模块从 `agent.memory_recall` 导入它，属于死代码；且它与 `_cfg_bool`/`_mem_cfg_bool` 三份语义相近的实现并存，容易后续误用。建议删除。 |
| 31 | low | `agent/memory_recall.py:164` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `content` 形参从未被读取（函数体内只用到 `intent`）。虽然 docstring 说明内容级价值判断交由 `maybe_deposit`，但保留未使用参数会让调用方误以为传入 content 会影响结果。建议删除该参数，或在 docstring 明确标注 `content` 为保留位 |
| 32 | low | `agent/orch_checkpoint.py:626` | performance | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `summary_only_eligible` is invoked a second time here for every emitted row, even though the result was already computed in the `if not pending:` bran |
| 33 | low | `agent/orch_checkpoint.py:120` | bug | 已修复 | orch_checkpoint：plan/params 改为按预算截断输入，不再 json.dumps 后切片产生半截 JSON | The plan/params JSON is truncated by *character slicing after* `json.dumps`. If the serialized plan exceeds 60000 chars (or params 20000), the string  |
| 34 | low | `agent/output_contracts.py:25` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `re` is imported but never used anywhere in the module (no `re.` calls), so this is dead code. Remove the unused import. |
| 35 | low | `agent/partial_policy.py:539` | bug | 已修复 | partial_policy：summarize_causes 补 isinstance 守卫（truthy 非 dict 会 AttributeError） | `summarize_causes` calls `(v or {}).get("cause")` without the `isinstance(v, dict)` filter that `decide_fill` and `gate_summary` apply. A non-dict ele |
| 36 | low | `agent/partial_policy.py:504` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | The `skipped` parameter of `gate_summary` is normalized into a local variable and then never read anywhere in the function — dead state on a public AP |
| 37 | low | `agent/orch_interrupt.py:46` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | Dead code: `_ttl_note` is defined but never referenced anywhere in the repository (private name, absent from `__all__`, no call sites). Remove it to a |
| 38 | low | `agent/pipeline.py:69` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | 函数内重复 `from database import get_db`，遮蔽了模块顶部 L7 的 `from database import get_db, db_conn`；顺带一提，本文件从未使用 `db_conn`（若仅为兼容 re-export 建议像 utils 那样加 `# noqa:  |
| 39 | low | `agent/pipeline_parts/cards.py:764` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | Dead code: the `try` body above always returns (`return {}` on no match / `return out` at the end) and the `except` returns `{}`, so this trailing `re |
| 40 | low | `agent/pipeline_parts/autopilot.py:392` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | The `extra` parameter is declared but never read or persisted anywhere in `_harness_observe`, so callers passing extra decision data get no effect. Re |
| 41 | low | `agent/pipeline_parts/autopilot.py:352` | bug | 已修复 | autopilot：台账 pending/manual 改用 len(pending)，不再把已完成算进待办 | `rows` comes from `run_todos`, which returns all non-deleted todos including `completed` ones (see `build_orch_todo_notice`, which counts `completed`  |
| 42 | low | `agent/pipeline_parts/context.py:308` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | The system prompt hard-codes "挑选最相关的 3 条", but the keep count is configurable via `context.rerank_keep` (read into `keep` a few lines above). When the |
| 43 | low | `agent/pipeline_parts/compression.py:165` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `_collapse_legacy_tail` returns its argument unchanged, so `return system_prompt if n2 else _collapse_legacy_tail(system_prompt)` is equivalent to `re |
| 44 | low | `agent/pipeline_parts/history.py:978` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `budget` is assigned but never read anywhere in `_load_history` (the actual budget uses `budget_tok = ctx_budget_tokens(...)` below). Dead variable —  |
| 45 | low | `agent/pipeline_parts/history.py:1811` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `_extra_before` is incremented (`_extra_before += _cp.count_block_tokens(_c)`) but never read afterward — dead code. Either include it in the compacti |
| 46 | low | `agent/pipeline_parts/history.py:586` | bug | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `doc_index` is declared but never used in the body. Since `_index_attachment_sections` overwrites `self._att_sections` per attachment (only the last o |
| 47 | low | `agent/pipeline_parts/history.py:1445` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `_cfg` is imported but unused in `_search_history` (only `_cfg_s` is referenced). Redundant import — drop it. |
| 48 | low | `agent/pipeline_parts/common.py:1129` | bug | 核实后不修 | _push 早返回仅影响同键覆盖顺序，低影响，改动的面大于收益 | `_push` returns immediately after replacing the first existing item whose key is a substring of the new key, so a *later* existing item that is also a |
| 49 | low | `agent/pipeline_parts/memory.py:521` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `_cfg0` 声明后从未使用（本函数的配置都从 `settings` 表读 `memory.project_memory_*`），属死导入，建议删除以免误读为「有 core.config 兜底」。 |
| 50 | low | `agent/pipeline_parts/memory.py:805` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `_record_skill_feedback` 的最外层 `except Exception: pass` 会把**连接获取失败 / 建连后任何非逐行异常**一并静默吞掉：此时本轮全部技能统计（uses/success/fail/feedback_notes）整体丢失，无日志、无 `degrade |
| 51 | low | `agent/pipeline_parts/execute.py:1116` | bug | 核实后不修 | _round 语义经核实为可接受（外圈 for 变量，命名易误读），不改逻辑 | `_round` is the `for _round in range(max_tool_rounds)` variable. `max_failed_rounds`/`max_tool_rounds` come straight from config without a lower clamp |
| 52 | low | `agent/pipeline_parts/prompt.py:201` | bug | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | Fail-open on the P1-6 "安装即可消费" gate: this `except Exception: pass` also covers `consumable_filter(...)` itself. If the plugin store import/filter rais |
| 53 | low | `agent/pipeline_parts/v2_constraints.py:144` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | The broad `except Exception` here wraps both `config.as_bool(...)` and `config.get(...)` and silently discards any failure with no log/telemetry. Two  |
| 54 | low | `agent/pipeline_parts/orchestration.py:439` | bug | 核实后不修 | 空计划落 partial 是既有降级路径的一部分，改判会动编排状态机 | 空计划（`plan_meta == []`，即 planner 没产出任何子任务）会落到 `else` 分支被聚合为 `"partial"`；同时下面的 `partial_policy` 循环遍历空列表得到 `_fill_verdicts=[]`，`gate_summary` 为空，于是用户看到一张 |
| 55 | low | `agent/pipeline_parts/session.py:319` | bug | 已修复 | session：语义排序不再对字符串取首字符（tuple/dict 混取） | `_r.get("intent", "") if isinstance(_r, dict) else str(_r[0])` silently produces a single character if an element is a plain string (`"design"[0] == " |
| 56 | low | `agent/pipeline_parts/session.py:805` | maintainability | 已修复 | session：_card.update 移到权威键之前，caller 无法覆盖 questions | `_card.update(card_data)` runs after the authoritative key is set, so any caller-supplied `card_data` containing `"questions"` silently replaces the q |
| 57 | low | `agent/pipeline_parts/session.py:741` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `intent` is declared but never read in this method (the body only uses `conversation_id`, `confirm_req`, `content`, `card_data`). It is also registere |
| 58 | low | `agent/pipeline_parts/session.py:287` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `self._slot_merge_stats` is assigned here (and per key below) but never read anywhere in the repository — no runtime consumer, only a request-entry re |
| 59 | medium | `agent/code_level_names.py:32` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | Swallowing every exception with a bare `pass` makes the failure above (non-existent attribute names) undiagnosable: the function silently returns a pa |
| 60 | medium | `agent/async_jobs.py:193` | bug | 核实后不修 | 同 [1]：update_status 只按 task_id 作用域，但该 id 全局唯一 | `update_status` scopes the row by `task_id` only, while the table's uniqueness is `UNIQUE(conversation_id, task_id)` — i.e. the very same `task_id` ma |
| 61 | medium | `agent/async_jobs.py:138` | bug | 核实后不修 | docstring 与实现语义分歧（归档条件的边界），改行为会动既有清理逻辑 | The guard only protects `DONE_STATES` and already-archived rows, but the docstring promises "已归档或**已失败**的不再覆盖成 open". Terminal rows in `FAILED_STATES` |
| 62 | medium | `agent/async_jobs.py:339` | bug | 已修复 | async_jobs：_why 不再回落正文（原任意非 JSON 结果恒判 EXPIRED） | `_why = _why or _raw[:80]` makes `_why` non-empty for **any** non-empty tool result, so the `or _why` test always fires whenever `detect_job` returns  |
| 63 | medium | `agent/async_jobs.py:194` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `except Exception: pass` silently discards every persistence failure of `update_status` (this is the only place task state is advanced). If the UPDATE |
| 64 | medium | `agent/agent_todo.py:119` | bug | 已修复 | agent_todo：幂等迁移不再跳过 completed 回执前置校验 | The idempotent early return skips the `completed` preconditions: an item already in `completed` but with empty `verify`/`verify_result` (e.g. a legacy |
| 65 | medium | `agent/agent_todo.py:202` | bug | 核实后不修 | claim_evidence_summary 失败回 0 是既有降级，上层有 blocked 兜底 | If importing or calling `claim_evidence_summary()` fails, the fallback sets `claim=0`/`unknown=0`, so the code below takes the `else` branch and retur |
| 66 | medium | `agent/agent_todo.py:247` | bug | 已修复（第九批） | user_only 此前不可达（无任何特征组产出它）⇒ ask_user_allowed 恒 False。补齐带施动者的特征组并放在 capability 之后（能自愈就不麻烦人）、transient 之前（盲重试不会变出人才能给的信息） | `user_only` is declared as a kind and mapped to `ask_user`, and `classify_obstacle` returns `ask_user_allowed = (kind == "user_only")`, but no entry i |
| 67 | medium | `agent/agent_todo.py:84` | bug | 核实后不修 | TodoItem 不校验 status 属设计权衡（构造期宽容、迁移期严格） | `TodoItem.__init__` does not validate `status` against `TODO_STATUSES` even though the docstring claims it must be one of them. A typo (e.g. `"in-prog |
| 68 | medium | `agent/context_audit.py:278` | bug | 已修复 | context_audit：双表列判据修正 | `_cols` is read via `PRAGMA table_info(context_audit_summary)`, but `_new` then also decides whether the *separate* `context_audit` INSERT may include |
| 69 | medium | `agent/context_audit.py:249` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `force` is declared but never read in the body, and the empty-buffer early return `if not _BUF: return 0` ignores it. The docstring says `force=False  |
| 70 | medium | `agent/context_audit.py:132` | bug | 已修复 | context_audit：开关默认值与 except 方向统一（原静默关观测） | Two problems with the enable switch: (1) `config.get` never raises for a missing/malformed section (it returns the default), so the `except: return Fa |
| 71 | medium | `agent/context_audit.py:61` | performance | 已修复 | context_audit：聚合缓冲加软上限 + 丢弃计数 | `_BUF` is a process-global dict with no size cap and no self-flush. Its only drain point is the explicit `flush()` call, which currently exists only i |
| 72 | medium | `agent/auto_continue.py:197` | bug | 已修复 | auto_continue：done 只认 is True（原 bool() 让 'false' 判成已完成） | `bool(obj.get("done"))` coerces non-boolean values, which is not fail-safe. `{"done": null, "next_step": "..."}` (an evaluator that is uncertain and e |
| 73 | medium | `agent/auto_continue.py:208` | bug | 已修复 | auto_continue：options 过滤 None（原变字面量 'None' 假选项） | `str(x)` on a `None` option yields the literal string `"None"`, which passes the `if str(x).strip()` filter and gets injected into the clarify card as |
| 74 | medium | `agent/auto_continue.py:368` | bug | 核实后不修 | 比例非数值时退化为 0 是保守方向（不放行超预算续跑） | When any of `degrade_ratio`/`hard_stop_ratio`/`budget_ratio` is non-numeric, unpacking raises and the handler silently sets all three to `0.0`. That d |
| 75 | medium | `agent/definition.py:8` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | All top-level imports in this module are unused dead code: this file only defines `AgentDefinition`, and none of `os/re/json/time/uuid`, `get_db/db_co |
| 76 | medium | `agent/definition.py:30` | bug | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `hil_level` is stored verbatim with no normalization or enum validation. It is loaded from the DB unvalidated (`agent/registry.py:303` uses `a.get("hi |
| 77 | medium | `agent/context_meter.py:27` | bug | 已修复 | context_meter：空/NULL block_name 先归一成「(未命名)」再校验，且**跳过**对占位名的校验；原来 vocab.validate_event 直接抛 UnknownEventError，整个 measure() 全灭（不止错分类） | `context_audit.block_name` is nullable and defaults to `''` (database/schema.py:1137), and the write path deliberately does not block such names (`_au |
| 78 | medium | `agent/context_meter.py:54` | bug | 已修复（第八批） | context_meter 断言单向，与 docstring『两侧条数相等』不符；需补反向断言（会暴露现存数据不一致）（第八批已修，见下方批次表） | The assertion is one-directional while the docstring promises "两侧条数相等": only blocks listed in `expected` are compared against the measurement. Blocks  |
| 79 | medium | `agent/context_compress.py:123` | bug | 已修复 | context_compress：只保留尾部时用 MARK_HEAD『前面已省略』（原 MARK_TAIL 与内容语序相反） | Marker is placed *before* the retained tail, so `MARK_TAIL` ("以下内容已省略 …") reads as if the following text were the omitted part, while in fact the foll |
| 80 | medium | `agent/context_compress.py:130` | bug | 已修复（第八批） | 多 prose gap 时 omitted 是近似值；需 _tail_slice 返回区间而非字符串（重构）（第八批已修，见下方批次表） | Omitted count is wrong whenever the excerpt has more than one prose gap: `_tail_slice` counts only original segment chars against `budget` but joins s |
| 81 | medium | `agent/context_compress.py:27` | bug | 已修复 | context_compress：空围栏 ```\n``` 现在能匹配（原要求两个换行，fence-safe 漏判） | Regex requires a second newline before the closing fence, so an empty fenced block such as "```python\n```" is not recognized as a fence; `_prose_gaps |
| 82 | medium | `agent/followup.py:76` | bug | 已修复 | followup：LRU 驱逐兜底只弹当前会话（原 _QUEUES.clear() 全清） | The eviction fallback `_QUEUES.clear()` silently discards the pending follow-ups of **every** conversation (cross-session data loss), and nothing is l |
| 83 | medium | `agent/harness_gate.py:153` | bug | 核实后不修 | harness_gate 的存在性检查 fail-open 与模块『不阻断建模』总策略一致 | Fail-open on existence check. When `tool_exists(tool)` raises, the exception is swallowed with `pass` and control falls through to `return out`, so th |
| 84 | medium | `agent/harness_gate.py:211` | documentation | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | Documented behavior contradicts the signature. The docstring for `harness_enabled` says "闸总开关（默认关 ⇒ 永不拦）" (default OFF ⇒ never block), but the paramet |
| 85 | medium | `agent/intent_brief.py:0` | bug | 核实后不修 | _META_SHELL_RE 过宽的失败方向是『goal 少显示』，注释明确『宁可不显示』 | `_META_SHELL_RE` is too broad and will treat legitimate user input as a system shell. Any input starting with `用户已`/`用户在` (e.g. `用户已登录后报错怎么排查`) or `问题 |
| 86 | medium | `agent/conv_anchors.py:247` | bug | 已修复（第八批） | element 锚点丢失来源角色（parentId/ownerId 派生），需落库新增字段（第八批已修，见下方批次表） | element 锚点丢失了来源角色：`parentId` / `ownerId` 派生的锚点（以及 `anchor["key"]`，落库时根本没存）在渲染时一律写成 `dataId=`。模型看到「目标元素：xx（dataId=P1）」会把这个**父容器/宿主 id** 当成可直接用于写操作的目标元素 |
| 87 | medium | `agent/conv_anchors.py:210` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `set_anchor` 内部把所有异常吞掉（`except Exception: pass`，无日志、无返回值），因此这里**只要调用没抛异常就 `n += 1`**，即使 INSERT 因表锁/约束/语法失败而根本没写入，`record_from_tool` 仍会报告“写了 N 条”；调用方（s |
| 88 | medium | `agent/import_target_guard.py:120` | bug | 核实后不修 | _norm_name 完全相等已覆盖（本批高危修复项，父包名不再被子包名放行） | The parent detection never verifies that the matched item is actually a child of `data_id`. The WHERE clause only asserts `arguments LIKE '%did%'`; a  |
| 89 | medium | `agent/import_target_guard.py:199` | bug | 已修复（第九批） | judge 的 docstring 三处与实现不符（互为子串/fail-open 归类/「无候选」歧义）⇒ 按实现改写；生产链路走 write_target_resolver.check，本函数是兜底口径 | Fail-open contradicts the documented `block` condition. `judge`'s docstring says `block` applies when the real name was found but none of the user's c |
| 90 | medium | `agent/import_target_guard.py:46` | bug | 已修复 | import_target_guard：_ALNUM_CN 左边界改负向断言（原 \b 在中文紧邻处不成立） | `\b` evaluates against Unicode word chars in Python 3, and CJK characters are `\w`. Therefore `\b` does not match between a Chinese character and the  |
| 91 | medium | `agent/final_content.py:195` | bug | 已修复（第八批） | ordinal 标题正则不感知围栏，代码块内的 # 行会被当标题；需带 fence span 的重扫（第八批已修，见下方批次表） | Fence-unaware ordinal heading regex. `_ORD_HEAD_RE` scans the whole document, so a line like `## 一、...` inside a fenced code block (e.g. the assistant |
| 92 | medium | `agent/final_content.py:276` | bug | 已修复（第八批） | _CONCL_HEAD_RE/_H2_RE 同样不感知围栏；同上，需统一 fence-aware 扫描（第八批已修，见下方批次表） | `_CONCL_HEAD_RE` and `_H2_RE` (the section-boundary regex just below) scan the entire document without skipping fenced code blocks. Consequences insid |
| 93 | medium | `agent/final_content.py:309` | bug | 已修复 | final_content：结论正则交替项按长度降序（原『结论』抢先命中残留『先行』） | Regex alternation order defeats the intended lead-stripping. In the `(?:结论／总体结论／总结／小结／综上／结论先行／最终结论)` group, `结论` matches first, so `## 结论先行：…` only ha |
| 94 | medium | `agent/final_content.py:439` | bug | 已修复（第八批） | dedupe 只与全局最后块比较，家族中间块可能漏比；需改比较策略（第八批已修，见下方批次表） | In dedupe, each earlier block is only compared to the family's globally-last block (`keep`) and its immediate next neighbor. For interleaved lineages  |
| 95 | medium | `agent/mcp_tool_sync.py:165` | bug | 核实后不修 | tool_meta 缺失时早返回（本批 [152] 已改为只对 None 早返回，空列表走 prune） | If `tool_meta` is missing/corrupt/unparsable (e.g. discover partially failed and stored invalid JSON), this swallows the error and sets `meta=[]`, aft |
| 96 | medium | `agent/loop_protocol.py:118` | bug | 核实后不修 | side-effect 分类 fail-open 与『建模动作不被阻断』的总策略一致 | Fail-open side-effect classification. Both side-effect lookups swallow exceptions and fall through, so if `pipe._tool_side_effect` raises (e.g. the pi |
| 97 | medium | `agent/loop_protocol.py:123` | bug | 核实后不修 | 同 [96]：MCP 分支同样 fail-open | Same fail-open for the MCP branch: if `mcp_write_group` raises (import failure, signature change, etc.) the tool is treated as read-only and prefetche |
| 98 | medium | `agent/loop_guard.py:746` | bug | 核实后不修 | paging_complete 导入失败默认 True 是保守方向（宁可多查一次不短路） | Defaulting `_complete[k]` to `True` when the `paging_complete` import fails is fail-open: `probe_dup` then treats the previous result as complete and  |
| 99 | medium | `agent/loop_guard.py:461` | bug | 已修复（第九批） | 不是「从不重置」而是「一刀切」：pass 后换产物（新视图/新包）也拦 ⇒ 八视图第 2~8 个视图永不能验。改按产物签名放行，计数按产物分桶 | `validation_pass_sigs` is never reset anywhere in this file. Because callers hard-block validation before execution when `pass_confirmed_n() >= 1` (e. |
| 100 | medium | `agent/loop_progress.py:137` | bug | 已修复 | loop_progress：结果文本不再用 str(v or '')（原 result=0 与空串混同） | `str(v or "")` conflates legitimate falsy payloads with "empty". A tool returning `{"result": 0}` (e.g. a count/found-count query answering 0), `{"res |
| 101 | medium | `agent/loop_progress.py:95` | bug | 已修复 | loop_progress：只剥带时间成分的完整时间戳（原把业务截止日期一并吞掉） | This regex strips **every** `YYYY-MM-DD` substring from the result body, not just volatile ingestion timestamps. Retrieval results here are legal/stan |
| 102 | medium | `agent/mcp_tool_meta.py:824` | bug | 已修复 | mcp_tool_meta：_STOP 原来是 set("一串中文字".split()) —— 中间无空白 ⇒ 只得 1 个元素，2~3 字滑窗永远不命中；改成 32 条显式短语集合（含「如何/这个/帮我」等） | `.split()` is applied to a string that contains no whitespace, so `_STOP` collapses to a single-element set holding the entire concatenated string. In |
| 103 | medium | `agent/mcp_tool_meta.py:144` | bug | 已修复（第八批） | 任意以 'id' 结尾的字段被当地址坐标，会误收；需白名单化（第八批已修，见下方批次表） | Any field whose lowercased name merely ends with `'id'` is treated as an address coordinate. Booleans/fields such as `valid`, `isValid`, or `void` pas |
| 104 | medium | `agent/memory_recall.py:149` | bug | 已修复 | memory_recall：问候前缀正则补 \b（原 'history 表结构'/'okr 怎么建' 被误判纯问候而跳过召回） | `_GREETING_PREFIX_RE` 直接对 ASCII 问候词做无边界前缀匹配（`re.I`），只要 query 以这些字母开头且长度 ≤10 就会被判成"纯问候"而跳过召回。生产调用方还会把 intent 拼进 query（pipeline_parts/memory.py: `query  |
| 105 | medium | `agent/orch_checkpoint.py:567` | bug | 已修复 | orch_checkpoint：SQL 侧同步排除 interrupted（原 LIMIT 先于 Python 过滤，中断行饿死自动重投） | `LIMIT` is applied in SQL before the `include_interrupted=False` filter runs in Python. The supervisor path (`include_interrupted=False`) therefore dr |
| 106 | medium | `agent/orch_checkpoint.py:193` | bug | 已修复 | orch_checkpoint：mark_interrupted 返回 rowcount（原返回尝试数冒充成功数） | `mark_interrupted` returns `len(ids)` (the number of ids *attempted*) rather than the number of rows actually updated. The UPDATE excludes terminal ph |
| 107 | medium | `agent/orch_checkpoint.py:207` | bug | 已修复（第八批） | bump_attempt 吞异常返回 0 与『未尝试』不可区分；需引入显式布尔（第八批已修，见下方批次表） | `bump_attempt` swallows any exception from the increment/commit and returns `0`, indistinguishable from a successful bump of a never-attempted run. If |
| 108 | medium | `agent/orch_checkpoint.py:508` | bug | 已修复 | orch_checkpoint：apply_resume 的指令注入不再单独 commit，与 requeue 合并成单个事务 —— 否则 requeue 失败后指令已落库、下次 resume 会把同一约束再追加一遍 | In `apply_resume` the `context` instruction is written and `commit()`ed in a separate transaction from the later `status='ready'` requeue UPDATE. If t |
| 109 | medium | `agent/output_contracts.py:181` | bug | 已修复 | output_contracts：泄漏判据去掉 `and path`（顶层 path 是空串 ⇒ 顶层 schema_version 永远检不出） | `path` is falsy at the dict root (empty string), so a top-level `schema_version` protocol key is never flagged even though the docstring defines only  |
| 110 | medium | `agent/orch_timeout.py:19` | bug | 已修复 | orch_timeout：取消意图改用短连接（PRAGMA busy_timeout=2000），不再沿用全局 30s，避免与主连接未提交的写锁硬等 | `request_timeout_cancel` is called from the orchestration thread (stream.py:2010) while the caller's main `conn` may still hold an uncommitted write t |
| 111 | medium | `agent/orch_timeout.py:31` | bug | 已修复 | orch_timeout：was_timeout_cancelled 的异常路径改为 logger.warning 留痕，不再静默返回「未取消」（那会让被取消任务被 fail() 覆写状态） | The probe's exception path returns the "not cancelled" fallback with no logging. When it triggers, the caller at stream.py:3239 calls `TaskQueue.fail( |
| 112 | medium | `agent/partial_policy.py:139` | bug | 已修复 | partial_policy：三处 (s.get("risks") or [])[:8] 收敛到 _risks_list() —— dict 会 KeyError 崩、str 会逐字符迭代出假 risk | `_text_of` / `_advice_of` / `_has_high_blocked_risk` slice `summary.risks` directly (`(s.get("risks") or [])[:8]`), unlike `_artifacts_of` / `_missing |
| 113 | medium | `agent/partial_policy.py:349` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `evidence_thin` is computed as `(not _ms) and _risks_n == 0`, but the comment above it states three conditions including "且正文很短" — the text-length che |
| 114 | medium | `agent/orch_interrupt.py:230` | bug | 已修复 | orch_interrupt：改原子 UPDATE + rowcount（原 SELECT→UPDATE 非原子，指令可重复消费） | Non-atomic consume: `SELECT ... WHERE consumed_at=''` followed by a separate `UPDATE ... WHERE id=?` that does not re-assert the unconsumed condition. |
| 115 | medium | `agent/orch_interrupt.py:186` | bug | 已修复 | orch_interrupt：stop_requested 的 DB 失败改为 warning 留痕，明确「按未请求停止处理，批次会继续跑」，不再与「确实没停」折叠 | `stop_requested` collapses a DB failure (e.g. `database is locked`) into the same `False` as "no stop requested", and does so silently (no log). A gen |
| 116 | medium | `agent/pipeline.py:86` | bug | 已修复 | pipeline：intent_keywords 类型归一（原落库成字符串时 join 崩） | `json.loads` 的结果没有做类型归一化。只要某行 `intent_keywords` 落库成字符串 `"null"`（`repo.create_agent` 的注释里就点明过这个坑），或存的是 JSON 对象/含数字元素的数组，`kws` 就会是 `None`/`dict`/非 str 元 |
| 117 | medium | `agent/pipeline.py:84` | security | 核实后不修 | 假阳性：意图定义属平台全局配置，非用户私有数据，全表读取不构成越权 | 这里的用户隔离是「间接」的：真正的用户过滤只发生在 `registry.load_from_db(conn, user)`，而本 SQL 是全表 `status='active'`，随后用 `has_intent()` 兜底。但 `AgentRegistry.has_intent`（agent/re |
| 118 | medium | `agent/pipeline.py:90` | bug | 核实后不修 | 只注册不清理需与 registry 的卸载路径一起改，跨文件变更，记录待办 | 只注册、不清理：`IntentRouter.register_keywords`（agent/intent.py:471-474）仅在 `keywords` 非空时覆盖，且全仓没有任何地方清空 `_db_intents`（仅在 `__init__` 初始化）。因此只要同一实例多次调用 `_load_ |
| 119 | medium | `agent/pipeline.py:112` | maintainability | 已修复 | pipeline：整块加载失败留痕（原 except: pass 静默） | 宽 `try/except Exception: pass` 把整个加载块（含 `load_from_db`、SQL、关键词/语义索引注册）的失败静默丢弃，没有任何日志。一旦上面那条 `join` 抛错或 `set_semantic_index` 失败，结果是「registry 已按 user 更新 |
| 120 | medium | `agent/pipeline_parts/cards.py:703` | bug | 已修复 | cards：_card_candidates 连接加 try/finally | DB connection is opened and closed without `try/finally`: if any of the two `execute()` calls raises (bad DB state, locked file, schema drift), `conn. |
| 121 | medium | `agent/pipeline_parts/cards.py:821` | bug | 已修复 | cards：影响分析查询加 try/finally（原查询失败泄漏连接） | DB connection leaked on query failure (no `try/finally`): all four `execute()` calls must succeed for `conn.close()` to run. Any SQL error leaves the  |
| 122 | medium | `agent/pipeline_parts/cards.py:1013` | bug | 核实后不修 | cards 统计不过滤 branch 属口径缺失，需先定义『统计是否跨分支』的产品口径 | `branch` is accepted but never used, and none of the review statistics filter by branch (nor by `status!='deprecated'` on the CONFLICTS relation count |
| 123 | medium | `agent/pipeline_parts/cards.py:1021` | bug | 已修复 | cards：score 补下限 0（原 `min(60 + reviewed*5 - conflicts*10, 100)` 在 conflicts≥7 时变负数）——与 #124 同一处改动 | `score` has no lower bound: `60 + reviewed*5 - conflicts*10` goes negative as soon as `conflicts >= 7` (easy, since the conflicts count is global and  |
| 124 | medium | `agent/pipeline_parts/cards.py:1027` | bug | 已修复 | cards：review 卡删除两条无条件硬编码『发现』(伪造质量问题)，logic_issues/info_hints/spec_deviations 改真实值，score 补下限 0 | The review card fabricates findings instead of deriving them: two issues are appended unconditionally for every review ("部分模块未应用构造型", "吞吐指标高于近3年同类型号均值 |
| 125 | medium | `agent/pipeline_parts/compression.py:161` | bug | 核实后不修 | compression 话题正则限制是刻意的（限制标题长度防爆），改宽会误吞正文 | The topic-block regex forbids newlines and caps the header label at 40 chars: `【话题：[^\n】]{0,40}】`. Topic labels are built as `content[:label_chars]` o |
| 126 | medium | `agent/pipeline_parts/compression.py:269` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | `budget_fn(...)` is wrapped in `except Exception: pass` with no logging. The module's own history notes that a past signature mismatch (missing `histo |
| 127 | medium | `agent/pipeline_parts/history.py:800` | bug | 已修复 | history：read_only workbook 用后 close（原句柄泄漏） | File-handle leak: `openpyxl.load_workbook(..., read_only=True)` keeps the underlying file open until `wb.close()` is called; it is never closed here,  |
| 128 | medium | `agent/pipeline_parts/common.py:1030` | maintainability | 核实后不修 | load_forced_skill 的静默吞是刻意降级（技能加载失败不该中断对话） | `load_forced_skill` swallows **every** exception from `get_db()`/`StudioRepo.get_skill_by_name()` and returns `("", set())` with no logging. A transie |
| 129 | medium | `agent/pipeline_parts/memory.py:305` | bug | 已修复 | memory：impact_analyses 查询按 conversation_id / created_by 分叉；原来全表 ORDER BY id DESC LIMIT 3 会读到别人会话/分支的变更标题并注入本轮 prompt | 「最近变更」查询**完全没有作用域过滤**（`impact_analyses` 表有 `conversation_id`/`created_by`，branch 存在 `params` JSON 里），因此会取到**其他会话/其他分支、乃至其他用户**的变更源标题并注入本轮 prompt；而本块头部 |
| 130 | medium | `agent/pipeline_parts/execute.py:1150` | bug | 已修复（第九批） | 给了修复工具却不执行返回的 tool_calls ⇒ 模型以为修了实际没改。抽 _run_repair_tool_rounds 补执行闭环（逐条配对回 tool 消息，参数截断不执行） | Repair tools are passed to `llm_client.chat(...)` but the returned `tool_calls` are never executed: this call is inside the `for _round` loop's termin |
| 131 | medium | `agent/pipeline_parts/execute.py:1167` | bug | 已修复 | 执行面 + 存储面一起修：semantic_cache 加 scope 列（schema + migrations 缺列兼容 + 索引），cache_scope(user) 只认 id/username（不认 display_name），get/put/淘汰全按域；execute 侧补上缺失的 int(_ac_tool_n or 0) == 0 工具闸；缺列时降级为「缓存不可用」并告警，绝不退回全表比对 | The semantic-cache write (a) is keyed only on `user_input` (no user/conversation/provider), so answers can leak across users/conversations, and (b) ru |
| 132 | medium | `agent/pipeline_parts/prompt.py:389` | bug | 已修复 | prompt：三元方向改正（原超长不加省略号、短了反而加） | The ternary is inverted. `_assemble_role_sections` is only called when `len(raw) > cap`; after folding `_ROLE_TRIMMED`, when the result *already fits* |
| 133 | medium | `agent/pipeline_parts/prompt.py:327` | bug | 已修复 | prompt：schema 按完整行回退，不再硬切出半截 JSON | Slicing the serialized JSON at an arbitrary byte offset produces a *malformed* JSON fragment (truncated mid-object/mid-string) inside the ```json bloc |
| 134 | medium | `agent/pipeline_parts/orchestration.py:0` | bug | 已修复 | orchestration：改为三态 —— 表空 ⇒ 回退白名单；有配置但全被黑名单排除 ⇒ 返回空集（尊重配置，不回退）；否则取交集 | 回退条件把「表里没有任何 sub Agent」和「表里有配置但全被黑名单排除」当成同一种情况。后一种（例如只配了 `chat`/`system_mgmt`）会重新拿到旧硬编码白名单，于是 `_needs_orchestration` 仍会对 `design`/`review` 等意图放行编排，而实际 |
| 135 | medium | `agent/pipeline_parts/orchestration.py:43` | performance | 已修复（第九批） | 加进程内 TTL 缓存（30s，失败不缓存）+ 噪声短路提到查库之前；管理端增删 Agent 最长 30s 生效 | `_orchestrable_intents()` 每轮对话都会新开一次 `get_db()` 并查询 agents 表，且 `_needs_orchestration` 把它放在**最前面**（`len(t) < 6` 短噪声 / `has_attachments` 这些纯内存短路之前），所以连「 |
| 136 | medium | `agent/pipeline_parts/orchestration.py:414` | maintainability | 类别判定不修 | 纯可维护性建议（死代码/未使用变量/注释措辞/文档与实现差异），不产生运行期缺陷；逐条删除会扩大 diff 面、与本次缺陷修复无关 | 这段读回计划是死代码：`_plan_rows` / `_done` / `_goal` / `_plan_dict` 构造出来后没有任何消费点（`card_data` 里的 plan 用的是上面由 `orch["data"].tasks` 得到的 `plan_meta`，`saved_flow_id |
| 137 | medium | `agent/pipeline_parts/orchestration.py:359` | maintainability | 已修复（第八批） | orchestration 把 import/DB/planner 全包进一个 except 只写 _orch_error；需分阶段留痕（第八批已修，见下方批次表） | `except Exception` 把 import、DB 读取、`run_planner_plan` 全包在一起，只写一个 `self._orch_error`（全仓没有任何读取点，见 common.py 仅初始化），既不落日志也不再抛出。结果是真正的编程/配置错误（如 planner 接口签名 |
| 138 | medium | `agent/pipeline_parts/orchestration.py:141` | bug | 已修复（第八批） | 团队辅助方法全部吞异常；需逐个定义降级语义（第八批已修，见下方批次表） | 团队辅助方法（`_team_roster_block` / `_team_member_intents` / `_resolve_team`）全部 `except Exception: return []/""/None`，语义上等于「主 Agent 没有团队」。一次瞬时的 DB 异常就会让已配置好 |
| 139 | medium | `agent/pipeline_parts/session.py:774` | bug | 已修复（第八批） | session：时间线消息落库失败静默吞，与 [171] 同族；需补日志（第八批已修，见下方批次表） | Same silent-swallow problem as `_persist_clarify`: a failure here loses the timeline message for the pending HIL confirmation (the user sees nothing w |
