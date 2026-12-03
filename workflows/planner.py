"""FlowPlannerMixin：编排规划（_summarize_plan/run_planner_plan/_planner_core/_run_task/_delegate_result/_score_bid）。"""
import json
import logging
import re
import time
import uuid
from datetime import datetime
from typing import Any, Optional
from .tools import ToolExecutor

# ★ 2026-11-04：计划**语义**校验（阶段序/完备性/覆盖性/路由声明）。
#   与 `TaskQueue.validate_plan`（结构层：环/重复 key）**正交**，两层都要有：
#   结构层答"能不能跑"，本层答"跑得对不对"。详见 core/plan_guard.py 模块头。
from core.plan_guard import (
    load_pipeline_config,
    mentioned_from_stage_hint,
    render_violations,
    validate_pipeline_plan,
)


def _verify_tool_allow_list() -> list:
    """验收工具允许清单（供 planner 提示词展示）。

    ★ 2026-12-03：**单一真源**是 `agent/harness_gate.READONLY_VERIFY_TOOLS`，
    本函数只做一次惰性读取与排序，绝不另写一份清单 —— 两份清单必然漂移，
    而漂移的后果是"planner 让模型填 A，harness 只认 B"⇒ 验收必然失败。

    惰性导入而非模块级：`agent/__init__` → pipeline → pipeline_parts 存在反向
    引用 `workflows` 的可能，模块级 import 会引入循环；本函数只在构建提示词时调用一次。
    """
    try:
        from agent.harness_gate import READONLY_VERIFY_TOOLS as _allow
        return sorted(_allow)
    except Exception:
        # harness_gate 不可用 ⇒ 返回空列表，提示词里那一句退化成"无可用工具"，
        # 规划仍可进行（只是不强制 verify）。**不阻断规划**是本函数的底线。
        return []


def _dep_closure(dep_keys: set, plan: list, _guard: int = 32) -> set:
    """把直接依赖展开成**传递闭包**（含自身）。`_guard` 防环形 deps 死循环。

    plan 元素形如 {"task_key": "t2", "deps": ["t1"]}；缺失/非法 deps 一律忽略。
    """
    by_key = {}
    for t in (plan or []):
        if not isinstance(t, dict):
            continue
        k = str(t.get("task_key") or "")
        if not k:
            continue
        ds = t.get("deps") or []
        if isinstance(ds, str):
            try:
                ds = json.loads(ds) or []
            except Exception:
                ds = []
        by_key[k] = [str(d) for d in ds if d]
    out = set(dep_keys)
    frontier = set(dep_keys)
    for _ in range(max(1, _guard)):
        nxt = set()
        for k in frontier:
            for d in by_key.get(k, []):
                if d not in out:
                    out.add(d)
                    nxt.add(d)
        if not nxt:
            break
        frontier = nxt
    return out


def _upstream_digest_cap() -> int:
    """上游交付物摘要的字符预算（`delegation.upstream_digest_chars`，默认 900）。

    ★ 2026-11-02：原实现硬编码 `[:400]` —— 实测两个问题：
      ① 切在 ```sysml 代码块中间 ⇒ 下游拿到半份代码 + 半份正文，两半都不可用；
      ② 切在「## 结论」之前 ⇒ 只留过程、丢掉结论，下游据此把上游判定为"缺失"。
    为什么是 900 而不是更大：Anthropic 的实证是子 Agent 只回 1~2k token 摘要；
    摘要的作用是"让下游判断要不要取全文"，不是"把上游正文搬过来"。
    需要全文时走 offload + `tool_result_fetch`（调用点已给引用行）。
    """
    try:
        from core import config as _cfg
        v = int(_cfg.get("delegation", "upstream_digest_chars", 900) or 900)
        return max(200, min(4000, v))
    except Exception:
        return 900


def _protocol_digest(sm) -> str:
    """把子任务的**协议摘要**压成几行「结论级」信息（无协议返回 ""）。

    行业依据：OpenAI Agents SDK / Anthropic 的 handoff 都强调「传结论，不传推理」。
    本仓的协议里恰好已有 struct 化的结论槽（claims[].kind + subject），
    比让下游从正文里自己找结论更可靠 —— 且 subject 已被用于跨子任务冲突检测。
    """
    if not isinstance(sm, dict) or not sm:
        return ""
    parts = []
    st = sm.get("status")
    one = str(sm.get("summary") or "").strip()
    if st or one:
        parts.append("  状态=%s%s" % (st or "?", ("；成果：" + one[:200]) if one else ""))
    cl = sm.get("claims") or []
    if cl:
        _K = {"fact": "已核实", "inference": "推断", "to_verify": "待验证"}
        try:
            _c = sorted(cl, key=lambda c: {"fact": 0, "inference": 1,
                                           "to_verify": 2}.get(str((c or {}).get("kind")),
                                                               "to_verify"))
        except Exception:
            _c = cl
        parts.append("  关键结论：" + "；".join(
            "【%s】%s%s" % (_K.get(str((x or {}).get("kind") or "to_verify"), "待验证"),
                           (str(x.get("subject")) + "：") if (x or {}).get("subject") else "",
                           str((x or {}).get("text") or "")[:120])
            for x in _c[:4] if isinstance(x, dict)))
    rk = sm.get("risks") or []
    if rk:
        parts.append("  风险：" + "；".join(
            "[%s]%s" % ((r or {}).get("level") or "?", str((r or {}).get("title") or "")[:60])
            for r in rk[:3] if isinstance(r, dict)))
    ar = sm.get("artifacts") or []
    if ar:
        parts.append("  产物：" + "；".join(
            "%s《%s》" % ((a or {}).get("kind") or "-", str((a or {}).get("title") or "")[:40])
            for a in ar[:4] if isinstance(a, dict)))
    ms = sm.get("missing") or []
    if ms:
        parts.append("  自报缺口：" + "；".join(str(x)[:50] for x in ms[:4]))
    return "\n".join(parts)


def _pum_budget() -> int:
    """父会话用户原文的总字符预算（配置：context.subtask_parent_msgs_max_chars）。

    为什么单独一个函数：渲染循环需要"剩余预算"，而配置读取失败必须降级到安全默认值，
    不能让上下文构建因配置异常而失败（与 build_subtask_context 的既有降级口径一致）。
    """
    try:
        from core import config as _cfg
        return max(0, int(_cfg.get("context", "subtask_parent_msgs_max_chars", 6000) or 0))
    except Exception:
        return 6000


def build_subtask_context(tk: dict, goal: str, done_items: list = None,
                          artifact_digest: str = "",
                          offload_map: dict = None, plan: list = None,
                          digest_cap: int | None = None,
                          include_rules: bool = True,
                          parent_user_msgs: list = None) -> str:
    """T7 子任务上下文快照：任务定义 + 前置结果摘要 + 会话既有产物 + 交付规范（最小充分上下文）。

    供 _run_task 与 _stream_orchestrated_flow 复用，保证会话编排/画布路径行为一致。
    仅注入与任务相关的上游已完成交付物摘要（各 ≤400 字），控制上下文增长。

    artifact_digest（P0-6，2026-09-30）：会话既有产物摘要（agent/session_artifacts.build_digest）。
    为什么必须在这里下发：子任务走的是 `execute_stream(query, 0, ...)` —— **conversation_id=0**，
    `_load_history` 对子任务等于空。所以多轮产物只能由此显式注入，否则子任务只看得见"本轮目标"、
    看不见"会话已经有什么"（实测会话 514：第 2 轮子任务把上一轮建好的需求模型当成不存在）。
    空串 = 不加段落（与改动前逐字节一致）。

    plan（2026-10-29）：全量计划（含各任务 deps）。给了就把依赖展开成**传递闭包**。
    为什么必须展开：旧实现 `dep_keys = {deps 里的直接依赖}`，于是
    t1(需求) → t2(设计) → t3(报告) 这条链上，**t3 只看得见 t2、完全看不见 t1**
    （实测：t3 快照里 grep 不到 t1 的结论）。多阶段任务的末段恰恰最需要开头的需求约束 ——
    「需求分析、方案设计、代码校验」这类多意图输入必然产生长链，全链断头等于把多意图做废。
    plan=None ⇒ 退化为直接依赖（逐字节兼容旧行为）。

    include_rules（★ 2026-11-15 P0-6）：是否拼入 `core/subtask_rules.render_rules()`
    的「必含规则」段。默认 True —— 方案要求把不可违反的规则**显式**下发给每个子任务；
    置 False ⇒ **逐字节回到改动前**（回退/对照开关，由常驻门禁断言）。
    ⚠️ 不重复 `stream.py` 已有的【交付格式】契约，这里只补跨 Golden Set 12 例的通用红线。
    ⚠️ 规则模块不可用时静默不加段，但绝不让上下文构建失败。
    """
    cfg = tk.get("config") or {}
    if isinstance(cfg, str):
        try:
            cfg = json.loads(cfg) or {}
        except Exception:
            cfg = {}
    parts = []
    parts.append(f"- 任务定义：key={tk.get('task_key')} / title={tk.get('title') or '-'}")
    exp = tk.get("expected_output") or cfg.get("expected_output") or ""
    if exp:
        parts.append(f"- 期望产出：{str(exp)[:200]}")
    # ★ 2026-12-03：**把验收方式提前告知子任务**。
    #   为什么必须显式注入：子任务此前只看到"期望产出"这段自然语言，不知道自己
    #   会被哪个工具验收、用什么参数 ⇒ 交付形式与验收器对不上（例如验收要 SysML 代码
    #   文本，子任务却写了一段散文结论）。planner 拆解时已定下 verify 规格，
    #   这里下发给执行方，让"要交什么"与"怎么验"在同一处对账。
    _vt = str(cfg.get("verify_tool") or "").strip()
    if _vt:
        _va = cfg.get("verify_args")
        try:
            _va_txt = json.dumps(_va, ensure_ascii=False) if isinstance(_va, (dict, list)) else str(_va or "")
        except Exception:
            _va_txt = ""
        parts.append(f"- 验收方式（收尾会真执行）：调用 `{_vt}`"
                     + (f"，参数 {_va_txt[:300]}" if _va_txt else "")
                     + "；交付内容须能让它返回通过")
    deps = tk.get("deps") or []
    if isinstance(deps, str):
        try:
            deps = json.loads(deps) or []
        except Exception:
            deps = []
    dep_keys = {str(d) for d in deps}
    # ★ 2026-10-29：依赖传递闭包（只对给了 plan 的调用方生效）。
    if plan:
        dep_keys = _dep_closure(dep_keys, plan)
    # 按计划顺序输出（稳定：避免同一任务两次执行拿到不同顺序的摘要）
    pre = [it for it in (done_items or []) if it.get("task_key") in dep_keys and it.get("result")]
    if pre:
        parts.append("- 上游交付物摘要：")
        _cap = int(digest_cap or _upstream_digest_cap())
        try:
            from agent.context_compress import smart_excerpt as _sx
        except Exception:
            _sx = None
        for it in pre:
            _key = it.get('task_key')
            _title = it.get('title') or '-'
            # ★ 2026-11-02（改进点②）：**协议结论优先**，正文摘要用围栏安全截断。
            #   为什么先给协议：claims/risks/artifacts 是"结论级"结构，
            #   正是下游判断"要不要取全文、能不能直接用"所需的最少信息；
            #   而正文截断只能给到"过程"，还容易切在代码块中间。
            _pd = _protocol_digest(it.get("summary"))
            _body = str(it.get('result') or '')
            if _sx is not None:
                _snippet, _om = _sx(_body, _cap)
                if _om:
                    _snippet += "\n  （正文已省略 %d 字符%s）" % (
                        _om, "，完整内容见下方 offload 引用" if offload_map else "")
            else:
                _snippet = _body[:_cap] + ("…" if len(_body) > _cap else "")
            parts.append(f"  · {_key}（{_title}）：{_snippet}")
            if _pd:
                parts.append(_pd)
        # ★ 2026-10-20（共享产物工作区·方案1）：摘要只有 400 字，下游曾因只看到片段
        #   把上游交付物误判为"缺失/失败"（会话 9565 t1—t5 全部误报）。完整交付物
        #   已由 worker 落 offload 共享区 —— 这里给**按需取全文的引用**（id + 字符数 +
        #   工具调用指引），下游自行决定要不要读全文。offload_map={task_key: (id, len)}。
        _om = offload_map or {}
        for it in pre:
            _oid = _om.get(str(it.get("task_key")))
            if _oid:
                _oid_v, _oid_len = _oid if isinstance(_oid, tuple) else (_oid, 0)
                if _oid_v:
                    parts.append(
                        f"  · 引用：{it.get('task_key')} 完整交付物（约 {_oid_len} 字符）"
                        f"已存档为 offload #{_oid_v} —— 摘要不够判断时，"
                        f"调用工具 tool_result_fetch（参数 {{\"id\": {_oid_v}}}）取全文，"
                        f"不要凭摘要猜测上游结论。")
    parts.append("- 交付规范：输出需自包含；仅基于给定上下文，禁止虚构；风险/待确认项需显式标注")
    # ★ 2026-11-15 P0-6：必含规则单一真源。插在「交付规范」之后、artifact_digest 之前，
    #   刻意不改下面 `if artifact_digest:` 两行（verify_multiturn_context.py 的 M2 变异锚点）。
    if include_rules:
        try:
            from core.subtask_rules import render_rules as _rr
            parts.append(_rr())
        except Exception:
            pass
    # ★★ 2026-11-19 P0-A：**父会话用户原文**（子任务唯一能看到"用户到底要什么"的通道）。
    #   为什么必须有（conv 999999905 实测）：子任务走 `execute_stream(query, 0)` ⇒
    #   `_load_history` 为空，`artifact_digest` 只有**产物清单**（版本/元素名/关系数），
    #   对 msg#7011 的 8 个需求独有短语命中 **0/8** ⇒ t2 只能反推，
    #   自报「原始提示词未取回」⇒ 最终报告里没有提示词 ⇒ 用户追问"我的提示词呢"。
    #   ⚠️ 只放**用户**消息（助手的中间输出已由 done_items 承担，且噪音大）；
    #     每条截断、总长受配置上限，避免长会话把上下文挤爆。
    if parent_user_msgs:
        _pum_lines = []
        _pum_left = int(_pum_budget())
        for _it in parent_user_msgs:
            if _pum_left <= 0:
                break
            _txt = str((_it or {}).get("content") or "").strip()
            if not _txt:
                continue
            if len(_txt) > _pum_left:
                _txt = _txt[:_pum_left] + "…（已截断）"
            _pum_left -= len(_txt)
            _tag = str((_it or {}).get("label") or "").strip()
            _pum_lines.append(("【%s】" % _tag if _tag else "") + _txt)
        if _pum_lines:
            parts.append(
                "- **用户在本会话中的原始请求原文**（以下逐条照抄，是需求的唯一权威来源；\n"
                "  凡与之冲突的推断一律以原文为准，禁止声称'原始请求未取回'）：")
            for _ln in _pum_lines:
                parts.append("  · " + _ln)
    if artifact_digest:
        parts.append(str(artifact_digest))
    return "\n".join(parts)


# ══════════════════════════════════════════════════════════════════════════════
# 交付体裁：**索取类目标必须有「直接答案区」**
#
# 事故（conv 999999905，2026-11-19）：用户问「帮我优化提示词并验证效果」，
# 计划里 t3 的验收判据明写「优化版提示词模板**全文**（分节…），**可直接投喂使用**」；
# 但 t5 是「汇报体」任务，汇总 LLM 按报告体裁整合 ⇒ 最终 10,304 字报告里
# 「## 二、设计：优化后提示词模板（t3）」只有「2.1 模板结构 / 2.2 核心约束条款」，
# **成品全文一个字都没有**。紧接着用户追问「我的提示词呢」（msg#7015）——
# 这是「汇总把主交付物写丢了」，不是模型没产出（t3 的 result 里是完整的）。
#
# 修法分两层（缺一不可）：
#   ① 提示词层：明确告诉汇总「必须先给直接交付区」，并要求逐字完整；
#   ② **代码层兜底**：LLM 不听话是常态（本仓反复验证过），所以汇总出口要判
#      「成品到底在不在里面」—— 用**行级覆盖率**做判据，低到阈值以下就把原文
#      前置成一个独立小节。判据是「摘要里出现了原文的行」，与体裁、措辞无关。
# ══════════════════════════════════════════════════════════════════════════════

#: 验收判据里出现这些词 ⇒ 该子任务承诺的是「**成品本体**」（而非分析/摘要）。
#: 刻意不收录「报告/清单/表格」——那些是汇总本来就会写的体裁，收录会把普通任务也判成
#: "必须有直接交付区"，等于每轮都前置原文（既冗余又推高成本）。
_DIRECT_DELIVER_MARKS = ("全文", "完整版", "完整内容", "完整原文", "原文",
                         "逐字", "可直接使用", "可直接投喂", "可直接复制",
                         "可直接运行", "成品")

#: 成品的最短长度。低于它不可能是「一个可用的成品」（一句话结论不适用本节）。
_DIRECT_DELIVER_MIN_CHARS = 400

#: 流式路径给汇总的交付物是「结构化摘要 + 【完整交付物】正文」（见 stream.py），
#: 覆盖率必须只算**正文**部分，否则摘要里那些「状态/风险/证据」行会把覆盖率虚高。
_DELIVER_MARKER = "【完整交付物】"

#: **层 1（最强）**：明确的「可交付」承诺 —— 用户拿它就能直接用。
#: 与体裁无关（代码/提示词/清单/表格都算），所以它是跨场景最稳的信号。
_DIRECT_READY_MARKS = ("可直接使用", "可直接投喂", "可直接导入", "可直接复制",
                       "可直接运行", "可直接投", "直接投喂", "拿来即用", "开箱即用")

#: **层 2**：完整性承诺 —— 说明要的是「本体全文」而不是摘要。
#: ⚠️ 刻意不收录「清单/表格/报告」：那些是汇总本来就会写的体裁，收了会把普通任务也判成
#:   「必须有直答区」，等于每轮都前置原文（真库实测：会从 5 条涨到 100+ 条）。
_DIRECT_FULL_MARKS = ("全文", "完整版", "完整内容", "完整原文", "完整代码",
                      "完整清单", "逐字", "定稿", "最终版", "最终稿", "原文照录")

#: **层 3（形态）**：大体量代码交付。阈值来自真库分布 —— 交付型代码块的
#: 代码占比中位数 0.74，而「带代码示例的报告」在 0.4~0.5 徘徊。
#: 标定：真库交付型代码块 code 占比中位数 0.74；「带代码示例的报告」0.4~0.5。
#: 体量下限取 1500 字 —— 真库最短的真代码交付是 1356 字，原来取 3000 会把
#: 2000 字左右的代码交付漏掉（门禁 B4 就是被这个门槛卡出来的）。
_CODE_HEAVY_RATIO = 0.55
_CODE_HEAVY_MIN_CHARS = 1500
#: 成品**代码文件**几乎不含 markdown 标题（真库 #3065 head=0.02、#3056 head=0.00），
#: 而「报告里的代码段」标题密度高（head 中位数 0.13）⇒ head 比体量更稳。
_CODE_HEAVY_MAX_HEAD = 0.15

#: 报告体小节标题词。命中多 ⇒ 这是分析/汇报体裁，**不是成品**（层 1/2 也否决）。
_REPORT_SECTION_WORDS = ("摘要", "结论", "建议", "归因", "复盘", "风险",
                         "后续", "总结", "背景", "体会", "下一步", "行动项", "对比说明")


def _task_meta_for(plan, key) -> dict:
    """按 task_key 从 plan 里取 (expected_output, title)。plan 的键可能是 key/task_key。"""
    for t in (plan or []):
        if not isinstance(t, dict):
            continue
        if str(t.get("key") or t.get("task_key") or "") != str(key or ""):
            continue
        cfg = t.get("config") if isinstance(t.get("config"), dict) else {}
        eo = cfg.get("expected_output") or t.get("expected_output") or ""
        return {"expected_output": str(eo), "title": str(t.get("title") or "")}
    return {"expected_output": "", "title": ""}


def _deliver_body(text: str) -> str:
    """取出交付物正文（剥掉流式摘要前缀）。"""
    t = str(text or "")
    i = t.find(_DELIVER_MARKER)
    return (t[i + len(_DELIVER_MARKER):] if i >= 0 else t).strip()


def _form_profile(text: str) -> dict:
    """交付物的文本形态画像（**与措辞无关**，只看结构）。

    返回 `{code, head, report}`：
      · `code`   围栏代码块占比（含围栏行本身）—— 交付型代码块真库实测中位数 0.74；
      · `head`   标题行占比；
      · `report` 标题里含「结论/建议/归因/复盘…」的比例 —— 报告体的强特征。

    为什么不用它当**主**判据：本系统子任务天然产出 SysML 代码，
    `code>=0.35` 会命中 76% 的样本（实测），失去区分度。它只用于**层 3 兜底**与**报告体否决**。
    """
    lines = [l for l in str(text or '').splitlines() if l.strip()]
    if not lines:
        return {"code": 0.0, "head": 0.0, "report": 0.0}
    inside = False
    code = 0
    for l in lines:
        s = l.strip()
        if s.startswith("```"):
            inside = not inside
            code += 1
            continue
        if inside:
            code += 1
    heads = [l for l in lines if re.match(r"^#{1,4}\s", l)]
    report = (sum(1 for l in heads if any(k in l for k in _REPORT_SECTION_WORDS))
              / float(len(heads))) if heads else 0.0
    return {"code": code / float(len(lines)), "head": len(heads) / float(len(lines)),
            "report": report}


def _is_report_body(prof: dict) -> bool:
    """报告体：小节大半是「结论/建议/归因/复盘」，且几乎没有代码。

    真库例：`#3066「校验报告：verdict=pass…」` code=0.04 report=1.00；
            `#3064「结构化报告：…归因、…结论与…建议」` code=0.00 report=0.50。
    这两个都**不该**被前置（前置等于把 5000 字分析塞到正文顶部）。
    """
    return prof["report"] >= 0.5 and prof["code"] < 0.2


def pick_direct_deliverable(done_items, plan):
    """挑出「必须逐字出现在最终正文里」的那份成品。无则 None。

    ## 分层判据（顺序即优先级，命中高层就不再往低层找）
      层 1 `_DIRECT_READY_MARKS`  —— 「可直接使用/投喂/导入/复制/运行」：最精确；
      层 2 `_DIRECT_FULL_MARKS`   —— 「全文/完整版/逐字/定稿」：说得清要本体；
      层 3 形态                  —— 代码占比 ≥0.55 且 ≥3000 字（大体量代码交付）；
      否决                       —— 报告体（小节大半是结论/建议），层 1/2 也否决。

    ## 为什么必须分层而不是加权求和（实测两次翻车）
      · 只按「代码占比」取最高 ⇒ 事故轮会选 t1（10711 字 SysML 补齐代码）
        而不是用户追问的 t3（5556 字提示词模板）——因为本系统到处都是代码；
      · 只按「汇总覆盖率最低」⇒ 会选 t2（7945 字问题清单，cov=0.000）
        ——它比 t3 更长，但用户要的不是它。
      ⇒ 只有「**可交付**」这个措辞（用户拿起来就能用）能精确指向「用户要的那个东西」。

    同层多个候选：取更长的（信息量更大），再取代码占比更高的（更像成品）。
    """
    cands = []
    for it in (done_items or []):
        if not isinstance(it, dict):
            continue
        body = _deliver_body(it.get("result") or "")
        if len(body) < _DIRECT_DELIVER_MIN_CHARS:
            continue
        meta = _task_meta_for(plan, it.get("task_key"))
        eo = meta["expected_output"]
        prof = _form_profile(body)
        if _is_report_body(prof):
            continue
        lvl = 0
        marks = []
        if any(m in eo for m in _DIRECT_READY_MARKS):
            lvl = 1
            marks = [m for m in _DIRECT_READY_MARKS if m in eo]
        elif any(m in eo for m in _DIRECT_FULL_MARKS):
            lvl = 2
            marks = [m for m in _DIRECT_FULL_MARKS if m in eo]
        elif (prof["code"] >= _CODE_HEAVY_RATIO
              and len(body) >= _CODE_HEAVY_MIN_CHARS
              and prof["head"] <= _CODE_HEAVY_MAX_HEAD
              # ★ 2026-11-19 实测**否决过一版**：曾允许「eo 为空时只凭形态判」，
              #   放开后全库前置率从 28.9% 飙到 **69.4%**（L3 命中 78/121）——
              #   因为本系统子任务天然产出 SysML 代码，「代码占比高」在这里**没有区分度**
              #   （前面已量化：code≥0.35 命中 76%）。盲目把 20000 字代码前置到正文顶部，
              #   比「不前置」更糟：正文会被代码淹没，用户反而看不到结论。
              #   ⇒ eo 为空 = **没有承诺** ⇒ 不判（宁缺不乱）。
              #   这是**已知保护盲区**：历史 280 条 eo 空的任务不在兜底范围内；
              #   新数据已由 `create_plan` 从 title 推导最小验收判据（task_queue.py 的
              #   _noexp 兜底），不会再空。正确修法是补数据，不是让判据瞎猜。
              and eo.strip()
              and any(m in eo for m in ("代码", "源码", "片段", "包"))):
            lvl = 3
            marks = ["code:%.2f" % prof["code"]]
        if not lvl:
            continue
        cands.append({"task_key": it.get("task_key"),
                      "title": meta["title"] or it.get("title") or it.get("task_key"),
                      "text": body, "marks": marks, "level": lvl,
                      "code_ratio": round(prof["code"], 3),
                      "expected_output": eo, "chars": len(body)})
    if not cands:
        return None
    cands.sort(key=lambda c: (c["level"], -c["chars"], -c["code_ratio"]))
    return cands[0]

def _norm_for_match(s: str) -> str:
    """覆盖率比较用的归一化：去 markdown 修饰符与全部空白。

    为什么去 markdown：汇总 LLM 会重排加粗/列表标记，同一句话因此「看起来不一样」；
    只比**文字本身**才稳定。副作用是 `REQ-1` 与 `REQ1` 等价 —— 两侧同等处理，不影响判定。
    """
    s = str(s or "")
    for ch in "*`_>#|\u3000":
        s = s.replace(ch, "")
    return "".join(s.split())


def deliverable_coverage(primary_text: str, summary_text: str, sample: int = 40) -> float:
    """成品正文的**行级覆盖率**：正文里有多少比例的实质行出现在汇总中。"""
    lines = []
    for ln in str(primary_text or "").splitlines():
        if len(_norm_for_match(ln)) >= 10:
            lines.append(ln)
    if not lines:
        return 0.0
    if len(lines) > sample:
        step = max(1, len(lines) // sample)
        lines = lines[::step][:sample]
    hay = _norm_for_match(summary_text)
    hit = sum(1 for ln in lines if _norm_for_match(ln) in hay)
    return hit / float(len(lines))


def _direct_min_cov() -> float:
    try:
        from core import config as _c
        return float(_c.get("delegation", "direct_delivery_min_cov", 0.6) or 0.6)
    except Exception:
        return 0.6


def ensure_direct_delivery(content: str, primary, min_cov: float = None):
    """汇总出口兜底：成品没进正文 ⇒ 把原文前置成「直接交付物」小节。

    决策（是否前置/收敛）直接作用于返回正文本身——本函数不落任何无人读取的状态字段。
    """
    info = {"applied": False, "coverage": 0.0, "reason": ""}
    if not content or not primary:
        info["reason"] = "no_content_or_primary"
        return content, info
    body = _deliver_body(primary.get("text") or "")
    if len(body) < _DIRECT_DELIVER_MIN_CHARS:
        info["reason"] = "primary_too_short"
        return content, info
    cov = deliverable_coverage(body, content)
    info["coverage"] = round(cov, 3)
    if cov >= (min_cov if min_cov is not None else _direct_min_cov()):
        info["reason"] = "present"
        return content, info
    _title = str(primary.get("title") or primary.get("task_key") or "交付物").strip()
    head = ("## 直接交付物：%s\n\n"
            "> 本小节是该交付物的**完整原文**（未改写、未压缩），可直接使用；"
            "后文为分析与验证说明，同一内容不再重复展开。\n\n%s\n\n---\n\n"
            % (_title, body))
    info.update({"applied": True, "reason": "low_coverage",
                 "chars": len(body), "task_key": primary.get("task_key")})
    return head + str(content), info

class FlowPlannerMixin:
    """FlowExecutor 编排规划器拆分（解耦拆分：原 workflows.py 单体类方法）。"""

    @staticmethod
    def _summarize_item_budget(n_items: int) -> int:
        """汇总输入：**单项**字符预算（本轮总预算按子任务数均分，夹在 floor 与 item 上限之间）。

        2026-09-20 新增。此前 `_summarize_plan` 把每个子任务交付物硬编码截到 **500 字符**，
        而实测交付物 1,260 / 4,000 / 4,000 字符 → 丢弃率 60.3% / 87.5% / 87.5%，
        质量评审据此如实报「交付物不完整」（会话 368）。改为预算化后：
          ① 与配置解耦（`delegation.summary_*`）；② 子任务变多时不会"每个都看不清"；
          ③ `summary_item_max_chars <= 0` = 不限长（整份交付物进汇总，供大上下文模型）。
        """
        from core import config as _cfg
        try:
            item_max = int(_cfg.get("delegation", "summary_item_max_chars", 1600) or 1600)
            total = int(_cfg.get("delegation", "summary_total_chars", 12000) or 12000)
            floor = int(_cfg.get("delegation", "summary_floor_chars", 600) or 600)
        except Exception:
            item_max, total, floor = 1600, 12000, 600
        if item_max <= 0:
            return 0                      # 不限长
        if total <= 0:
            return item_max
        n = max(int(n_items or 1), 1)
        return max(floor, min(item_max, total // n))

    @staticmethod
    def _head_tail_clip(text: str, cap: int) -> str:
        """头尾采样：cap<=0 原样返回；超限保留**头 60% + 尾 40%**（中间标注已省略）。

        为什么不是"只留头"（`_truncate_budget(keep_head=True)` 的语义）：交付物的
        「结论 / 方案对比 / 风险与待确认」在**尾部**，只留头会把结论整段丢掉 —— 会话 368
        的门禁缺口正是这一形态（t2 可见文本止于「给出三个方案」，三个方案的内容与选择结论全丢）。

        ★ 2026-11-04：切口**按围栏边界对齐** —— 绝不把 ``` 围栏从中间切开。
          为什么：切口落在围栏内部时，裁出的头/尾两段各自带着半个围栏，拼回去 ``` 数量变奇数
          ⇒ 下游 markdown 渲染把后续正文**全吞进代码块**。真库实证 conv 990408 / msg 5761：
          21432 字正文里围栏 13 个（**奇数**），最后一段 ```sysml 没闭合，
          尾部的「连接已中断」提示直接落进了代码块内部。

        ⚠️ **本函数必须零外部依赖**（只用内置字符串操作）：
          `tools/verify/verify_subtask_isolation.py` 的变异自证会把本函数源码
          `exec` 到一个**空命名空间**里执行（那里没有 `re`、没有 `FlowPlannerMixin`）——
          用到模块级名字就会 NameError，门禁自身先崩。
          ⇒ 围栏扫描用 `str.find` 而非 `re.finditer`；对齐逻辑内联，不抽成独立方法。
        """
        t = str(text or "")
        if cap <= 0 or len(t) <= cap:
            return t
        mark = "\n…（中间省略，已按头尾采样保留结论）…\n"
        head = int(cap * 0.6)
        tail = cap - head
        if tail <= 0:
            return t[:cap] + "\n…（超预算已裁剪）"
        # 围栏起点列表（成对：fences[0]-fences[1] 是一个代码块）
        fences, _pos = [], 0
        while True:
            _i = t.find("```", _pos)
            if _i < 0:
                break
            fences.append(_i)
            _pos = _i + 3
        spans = [(fences[k], fences[k + 1]) for k in range(0, len(fences) - 1, 2)]
        # ⚠️ 2026-11-04 实测补丁：**悬空的尾部开围栏**（围栏数为奇数）不在任何配对 span 里。
        #   真库 msg 5761 正是 13 个（奇数）—— 末段 ```sysml 未闭合 ⇒ 若只按配对 span 对齐，
        #   tail 切口会正好落进这段悬空围栏，裁出来仍然不配对（端到端实测抓到的真缺口）。
        #   ⇒ 把悬空开围栏当作"延伸到文末"的 span 一并纳入对齐。
        if len(fences) % 2 == 1:
            spans.append((fences[-1], len(t)))

        def _align(cut, toward_head):
            """把切口移到围栏边界（不切开围栏）。
            toward_head=True  → 回退到围栏开头（用于 head 段末尾）
            toward_head=False → 前移到围栏结尾（用于 tail 段开头）
            ⚠️ 若外扩会让该段变空（围栏紧贴文本端），则**整体保留该围栏** ——
               宁多留不可少留（少留会把结论整段丢掉，I2 门禁守的就是这条）。"""
            for _s, _e in spans:
                if _s < cut < _e:
                    if toward_head:
                        return _s if _s > 0 else _e
                    return _e if _e < len(t) else _s
            return cut

        h_end = _align(head, True)
        t_start = _align(len(t) - tail, False)
        if h_end >= t_start:            # 对齐后两段交叉 ⇒ 退回原切口（不制造新的破坏）
            h_end, t_start = head, len(t) - tail
        out = t[:h_end] + mark + t[t_start:]
        # 最后一道保险：输出围栏数必须为偶数（悬空开围栏在这里被显式闭合）。
        # 只在确为奇数时动手 —— 正常文本一字不加。
        if out.count("```") % 2 == 1:
            out += "\n```\n"
        return out

    def _archived_artifacts_facts(self, done_items: list | None = None) -> str:
        """本轮**产物事实**清单（供汇总注入）。查不到 ⇒ 返回 ""（不注入）。

        ## ⚠️ 时序陷阱（第一版写错的地方，务必别再踩）
        `_summarize_plan` 运行在 `_archive_artifacts` **之前**（planner:887 早于
        orchestration:516 的落库段）⇒ 汇总时**本轮产物还没入库**，
        只查 `artifacts` 表会恒为空。第一版就是这么写的，等于没注入。
        ⇒ 因此本方法分两路：
          ① **已归档**（工具结果取回的文件等）：查 `artifacts WHERE id>artifact_mark`；
          ② **待归档**（子任务交付物里的 ```sysml 代码块）：用与归档**同一套命名逻辑**
             （`_resolve_code_artifact_title`）**预测**出标题/文件名/版本号 ——
             只读、不写库（预写会造成 message_id 不同 ⇒ 与正式归档重复入库）。
        两路合并后交给汇总，汇总才能既不说"未落库"、也不编造 id。

        判据来源：
          · 已归档：`artifacts.id > artifact_mark`（本轮开始前 MAX(id)）且属本会话；
          · 待归档：`_extract_code_blocks` 取 lang ∈ {sysml,kerml,sysmlv2,kerml2} 的块。
        """
        ctx = getattr(self, "_orch_ctx", None) or {}
        conv = int(ctx.get("conv_id") or 0)
        mark = int(ctx.get("artifact_mark") or 0)
        if not conv:
            return ""
        lines = []

        # ── ① 已归档（真实入库的）──
        try:
            from database import get_db
            c = get_db()
            try:
                rows = c.execute(
                    "SELECT id, kind, title, filename, meta, "
                    "       length(COALESCE(preview_content,'')) AS clen "
                    "FROM artifacts WHERE conversation_id=? AND id>? ORDER BY id",
                    (conv, mark)).fetchall()
            finally:
                c.close()
            for r in rows:
                try:
                    meta = json.loads(r["meta"] or "{}")
                except Exception:
                    meta = {}
                extra = []
                if str(meta.get("version_label") or "").strip():
                    extra.append("版本 " + str(meta["version_label"]).strip())
                if str(r["filename"] or "").strip():
                    extra.append("文件 " + str(r["filename"]).strip())
                if int(r["clen"] or 0):
                    extra.append("%d 字符" % int(r["clen"]))
                lines.append("· [%s] %s%s（已入库）"
                             % (r["kind"], r["title"],
                                ("（%s）" % "，".join(extra)) if extra else ""))
        except Exception:
            pass

        # ── ② 待归档（子任务交付物里的 SysML 代码块，预测命名）──
        #   注意：只列**最后一个**非空代码块所属的产物 —— 与归档口径一致
        #   （同一轮多份中间版本在正文里被 dedupe，最终只留最后一版）。
        try:
            from agent.utils import _extract_code_blocks, _resolve_code_artifact_title
            from database import get_db
            _seen = set()
            _last_code = ""
            for it in (done_items or []):
                _txt = str(it.get("result") or "")
                if not _txt:
                    continue
                for b in _extract_code_blocks(_txt, limit=5):
                    if str(b.get("lang") or "").lower() in ("sysml", "kerml", "sysmlv2", "kerml2"):
                        _last_code = b.get("code") or ""
            if _last_code.strip() and not lines:
                c = get_db()
                try:
                    # 预测版本号：与 `_archive_sysml_version` 同口径（会话内计数 +1）
                    _n = c.execute(
                        "SELECT COUNT(*) AS n FROM sysml_versions WHERE conversation_id=?",
                        (conv,)).fetchone()["n"]
                    _vlabel = "v0.%d" % (int(_n or 0) + 1)
                    _vt, _vf, _vm = _resolve_code_artifact_title(
                        c, conv, _last_code, _vlabel, "sysml")
                    lines.append("· [code] %s（版本 %s，文件 %s，%d 字符）（本轮结束时自动入库）"
                                 % (_vt, _vlabel, _vf, len(_last_code)))
                finally:
                    c.close()
        except Exception:
            pass

        return "\n".join(lines)

    def _summarize_plan(self, done_items: list, plan: list, provider_id=None) -> str:
        """P1-1 计划总结节点：多个子任务交付物 → LLM 结构化整合；LLM 不可用/失败 → 拼接降级。

        ★ 2026-11-02（米爸「最终正文只承载最后确定的代码」）：两条出口（LLM 整合 / 拼接降级）
        都过一遍 `dedupe_interim_code_blocks` —— 各子任务交付物**各自带一份完整模型代码**，
        原样进最终正文就是「同一模型的多份版本代码块叠在一起」（真库实证 conv 9999/msg 5689：
        3 份 ```sysml，32308 字）。中间版本在子任务执行卡本就可见，正文收敛为最后确定版。
        """
        if len(done_items) < 2:
            return ""
        _cap = self._summarize_item_budget(len(done_items))
        # ★★ 2026-11-13（P1）：**把"本轮已归档的产物"作为不可争辩的事实注入汇总**。
        #   为什么必须做（真机 990730/990731/990734 三连实证）：
        #     产物库里每轮都有 3 条（SysML 视图 ×2 + 代码 v0.1），但汇总报告写了 7 处
        #     「产物保存工具缺失 / 未完成产物落库 / 无 artifact id」——报告与产物面板
        #     直接矛盾，用户不知道该信哪个。根因是子任务自述"没保存"被汇总当成事实，
        #     而汇总**看不到** artifacts 表（正文里没有这条信息）。
        #   ⇒ 汇总前查一次库，把真实产物列成清单贴进 prompt，并明确要求"以清单为准"。
        #   分界用 `artifact_mark`（本轮开始前的 MAX(id)），精确锁定本轮新增。
        _art_facts = self._archived_artifacts_facts(done_items)
        # ★ 2026-11-19：先判「本轮有没有承诺过成品全文」（事故见模块级 HELPERS 段）。
        _primary = pick_direct_deliverable(done_items, plan)
        _direct_rule = ""
        if _primary:
            _direct_rule = (
                "7) 【交付体裁·硬要求】子任务「%s」的验收判据要求交付"
                "**%s**（原判据：%s）。报告的**第一个小节**必须是 "
                "`## 直接交付物：<标题>`，把该成品**逐字完整**贴出；"
                "禁止用「结构说明」「要点摘录」「见上文」替代、禁止只贴片段；"
                "后续小节只做分析与验证，不得重复粘贴同一成品。\n"
                % (str(_primary.get("title") or _primary.get("task_key") or "")[:40],
                   {1: "可直接使用的成品", 2: "完整本体（全文）", 3: "大体量代码交付"}
                   .get(int(_primary.get("level") or 2), "完整本体"),
                   str(_primary.get("expected_output") or "（未写）")[:80]))
        try:
            from llm import llm_client
            items_txt = "\n".join(
                f"[{it.get('task_key')}] {it.get('title')}（{it.get('agent_id') or '-'}）\n"
                + self._head_tail_clip(it.get('result') or '', _cap)
                for it in done_items)
            prompt = (
                "你是 MBSE 团队任务汇总专家。将以下多个已完成子任务的交付物整合成一份结构化最终报告："
                "1) 按逻辑顺序组织（需求→设计→分析→结论）；2) 只基于给定交付物整合，禁止补充虚构事实；"
                "3) 用标题分节；4) 交付物中的风险/待确认/缺失信息必须在报告对应小节显式标注，不得当作已确认事实；"
                "5) 末尾给出总体结论与后续建议。"
                "6) 若多个交付物包含**同一模型/同一数据的多个版本代码或视图**，最终报告只保留"
                "最后一个确定版本的完整代码；早期版本用一句话说明演进关系即可，**不要重复粘贴**"
                "（各版本已在执行过程卡的实时输出中可见）。\n\n"
                # ↓ P1 注入段：产物事实优先于子任务自述
                + _direct_rule
                + (_art_facts and (
                    "【产物库事实 · 以此为准，优先级高于任何子任务自述】\n"
                    + _art_facts
                    + "\n★ 上述产物**已经真实存在于产物库**（含文件名与版本号）。"
                    "若任何子任务声称『没有保存工具 / 未完成落库 / 无 artifact id』，"
                    "那是它**看不到自动归档机制**造成的误判，**不得**写进报告；"
                    "报告中关于产物落库状态的结论必须以本清单为准，"
                    "并提示用户到产物面板查看或下载。\n\n") )
                + "子任务交付物：\n" + items_txt)
            # 2026-09-17 S4：汇总环节加输出上限 —— 实测 plan_summary 平均 completion 7,470，
            # 是单任务里最贵的输出之一。上限取 3000（而非更激进的 1500）：本环节产出的是
            # **用户可见的最终报告**，而采纳判定很宽（下方 `len(content) > 80` 即采纳），
            # 截断后的短文本会被当成正常结果 —— 宁可少省一点也不要把报告砍半。
            # 3000 相比均值 7,470 仍省 60%+，需要更省时按 `refine/planner` 场景再下调。
            # 2026-09-20：改为可配置（`delegation.summary_max_tokens`，**默认仍 3000 = 不改行为**）。
            # 判据：若质量评审报「报告在结论前中断」，先升它；若报「交付物不完整」则是**输入**被切
            # （见 `_summarize_item_budget` / `_head_tail_clip`）——两者症状相似、修法不同，别混改。
            try:
                from core import config as _cfg2
                _mt = int(_cfg2.get("delegation", "summary_max_tokens", 3000) or 3000)
            except Exception:
                _mt = 3000
            resp = llm_client.chat([{"role": "user", "content": prompt}],
                                   provider_id=provider_id, max_tokens=_mt, _intent="plan_summary")
            content = ((resp.get("choices") or [{}])[0].get("message", {}) or {}).get("content", "")
            if content and len(content) > 80:
                # ★ 2026-11-02：LLM 整合也可能把各版本的代码原样带出来（prompt 只是软约束）⇒ 出口统一收敛
                from agent.final_content import (dedupe_interim_code_blocks as _dedupe,
                                                 collapse_restated_sections as _collapse,
                                                 normalize_ordinal_headings as _ordfix)
                content, _n = _dedupe(content)
                # ★ 2026-11-19（msg#7039）：段级收敛重复的「结论」小节。
                #   续跑/重规划会把同一件事用不同措辞讲几遍，块级去重管不到正文。
                content, _nsec = _collapse(content)
                # ★ 2026-11-04：整合退化成拼接时，各份报告会各自从「一、」重开
                #   （真库 msg 5761：`## 一、结论先行` 出现 2 次、`二` 排在 `六` 之后）
                #   ⇒ 只重排**序号**，不删任何标题文字（判据见函数文档）。
                content, _no = _ordfix(content)
                # ★ 2026-11-19：体裁兜底 —— LLM 仍可能按「报告体」把成品写丢
                #   （conv 999999905 实证：10,304 字报告里没有提示词全文）。
                #   这里按**行级覆盖率**判「成品在不在」，低就把原文前置。
                #   ⚠️ 必须放在 dedupe/ordfix **之后**：那两步会改正文，先算覆盖率会失真。
                if _primary:
                    try:
                        content, _dd = ensure_direct_delivery(content, _primary)
                        # 前置后可能和报告里已有的（截断）同一份代码并存 ⇒ 再收敛一次。
                        # dedupe 保留**更长**的那份，所以留下的一定是全文；不重跑就会
                        # 出现「同一模型两份代码块」（本仓 2026-11-02 已固化的不变式）。
                        if _dd.get("applied"):
                            content, _n2 = _dedupe(content)
                            if _n2:
                                _dd["deduped"] = int(_n2)
                        pass
                    except Exception:
                        pass
                else:
                    pass
                return content.strip()
        except Exception:
            pass
        # 降级出口：拼接会把每份交付物**原文全量**带出 ⇒ 不需前置直答区，但要留痕
        #（2026-12-01 OCR P2：_last_direct_delivery 全仓零读取点，已删除；
        #  直答区是否前置的唯一事实源是**正文本身**，不经由无人消费的字段。）
        # 拼接降级出口：各交付物的完整代码必然全量带入 ⇒ 必须收敛（同上）
        try:
            from agent.final_content import (dedupe_interim_code_blocks as _dedupe,
                                             collapse_restated_sections as _collapse,
                                             normalize_ordinal_headings as _ordfix)
            _joined = "\n\n".join(f"## {it.get('title')}\n{(it.get('result') or '').strip()}" for it in done_items)
            _joined, _n = _dedupe(_joined)
            # 拼接降级同样可能堆出多份「结论」⇒ 段级再收一次（幂等，命中才动）
            _joined, _nsec = _collapse(_joined)
            # 拼接降级**必然**产生序号回退（每份交付物自带「一、二、三」）⇒ 这里最需要重排
            _joined, _no = _ordfix(_joined)
            return _joined
        except Exception:
            return "\n\n".join(f"## {it.get('title')}\n{(it.get('result') or '').strip()}" for it in done_items)

    def run_planner_plan(self, goal: str = "", agents=None, max_tasks: int = 6, parallel: bool = True,
                         provider_id=None, run_id: int = 0, conn=None, attachments=None, pool=None,
                         conversation_id: int = 0, team_prompt: str = "",
                         branch: str = "dev", user: dict | None = None,
                         stage_hint: list | None = None,
                         main_agent: str = "",
                         parent_user_msgs: list | None = None) -> dict:
        """P0-1/P1-1/P1-2 Planner-Executor 服务（会话入口自动编排 / Flow planner 节点共用）。

        - LLM 计划生成：目标 → 子任务 DAG（key/title/agent/deps/task_type），
          注入已发布技能池（P1-2：任务可带 skill 字段指定技能）
        - Mock/解析失败 → 单 Agent 直跑降级（确定性保持）
        - agent_tasks DAG 执行（ready 并行 ≤3，失败 blocked 人工介入）
        - 多子任务 LLM 总结（P1-1），降级拼接
        - attachments：会话上传附件随编排透传（子任务执行时注入，避免丢附件）
        - pool（Task 5）：外部注入的编排候选池（如 pipeline._orch_pool 结果）；非空时覆盖 agents
          作为「可用 Agent 池」，向后兼容（不传 = 用 agents/内置旧池）。
        - team_prompt（C2，2026-10-07）：团队模式注入的「主 Agent 拆解规则 + 成员名册」。
          此前 pool 只给意图名，planner 分不清「结构视图生成」与「需求视图生成」，
          也不知道 SysML v2 八视图依赖顺序 ⇒ 拆解质量不可控（同一 query 可能两次不同）。
          为空 = 不注入（向后兼容，非团队模式行为完全不变）。
        返回 {"content","plan","task_summary","degraded","data","llm","latency_ms"}。
        """
        from database import get_db
        own = conn is None
        conn = conn or get_db()
        try:
            return self._planner_core(goal, agents, max_tasks, parallel, provider_id, run_id, conn,
                                      attachments, pool, conversation_id, team_prompt,
                                      branch=branch, user=user, stage_hint=stage_hint,
                                      main_agent=main_agent,
                                      parent_user_msgs=parent_user_msgs)
        finally:
            if own:
                try:
                    conn.close()
                except Exception:
                    pass

    def _planner_core(self, goal: str, agents, max_tasks: int, parallel: bool,
                      provider_id, run_id: int, conn, attachments=None, pool=None,
                      conversation_id: int = 0, team_prompt: str = "",
                      branch: str = "dev", user: dict | None = None,
                      stage_hint: list | None = None,
                      main_agent: str = "",
                      parent_user_msgs: list | None = None) -> dict:
        """Planner-Executor 核心（run_planner_plan 的连接由外层管理）。

        pool（Task 5）：外部传入的编排候选池意图名列表（pipeline._orch_pool 结果），
        非空时覆盖 agents 作为「可用 Agent 池」；None/空 = 用 agents/内置旧池（向后兼容）。
        team_prompt（C2）：团队模式注入的拆解规则与成员名册，追加在计划 prompt 末尾。
        """
        from llm import llm_client
        from services.task_queue import TaskQueue
        from agent import AgentPipeline
        # ⚠️ 别名必须与函数内所有局部变量/循环变量**不重名**：本函数下方有
        #    `for _t in plan:`（写范围注入），循环结束后 `_t` 变成 dict
        #    ⇒ 后面 `_t.time()` 抛 AttributeError: 'dict' object has no attribute 'time'。
        #    这是**必然崩**（只要 plan 非空且进入写范围注入分支），不是偶发。
        import time as _tm
        t0 = _tm.time()
        # ★★ 2026-11-06：**编排子任务必须继承主 Agent 的 MCP 能力**（conv 990480 实证）。
        #   断链：本文件下面 `pipe = AgentPipeline()` 每次新建实例，从没人设
        #   `pipe._team_main_agent` ⇒ 子任务只用**成员自己**绑定的 MCP。
        #   实测团队 7 个成员中 5 个零 MCP（impact / report_generation / knowledge_qa /
        #   chat / model_validation_repair）⇒ 编排路径下这些成员读不到任何平台数据，
        #   与"直行路径能继承"形成**同一次请求两条路径结论不同**的分裂。
        #   语义依据与 `pipeline_parts/tools.py:240`（直行继承）同源：
        #   用户选主 Agent 就是选了它的平台对接能力，分派只该改"谁思考"。
        #   开关 `agent.team_member_inherit_mcp`（与直行共用），置 False 逐字节回退。
        self._orch_main_agent = (main_agent or "").strip()
        goal = goal or "执行该团队任务并汇总结果"
        if agents is None:
            agents = ["requirement_analysis", "design", "impact", "review", "report_generation", "knowledge_qa"]
        if isinstance(agents, str):
            agents = [x.strip() for x in agents.split(",") if x.strip()]
        # Task 5：外部注入的动态编排池优先（覆盖 agents 旧池），保证编排池与 pipeline 动态 discover 一致
        if pool:
            if isinstance(pool, str):
                pool = [x.strip() for x in pool.split(",") if x.strip()]
            if pool:
                agents = list(pool)
        # ★ 2026-11-19（写入范围治理，见 core/write_scope.py 模块头）：
        #   真机 conv 999999905 —— 用户只要文本，planner 却把 t4 分派给
        #   「智源数据读写agent」⇒ 该子任务去查工程三元组、尝试写入 ⇒ MCP 502
        #   ⇒ 整轮变成「⏸ 暂停等你确认」，用户要的提示词全文始终没拿到。
        #   根因是**候选池里有一个名字带「读写」却零专长描述的 Agent**（id=1032，
        #   capabilities=[]），模型只能凭名字猜。靠提示词说不听（本仓反复验证），
        #   所以在**池这一层**做确定性剔除。
        #   ⚠️ 剔除只影响「模型看到哪些候选」：被剔除的 Agent 仍是 active，
        #      模型若执意点名它，`create_plan` 不会因此失败（不会连带整批降级）。
        from core.write_scope import scan_write_intent as _swi
        from core.write_scope import split_pool as _split_pool
        from core.write_scope import readonly_task_note as _rtn
        _wr = _swi(goal)
        _wr_verdict = str(_wr.get("verdict") or "unknown")
        _write_why = str(_wr.get("reason") or "")
        _write_dropped = []
        # ★ 2026-11-19 三态：**只有 no 才剔除**。
        #   unknown（真库 74%）里仍有 1.2% 是真写入（「把那个包删掉」这类口语指令
        #   没写「删除」二字）⇒ 剔除池会让它找不到能干活的 Agent；
        #   而剔池对 unknown 的收益本来就小（写类 Agent 只是「可能被误派」，不是必然）。
        if _wr_verdict == "no":
            agents, _write_dropped = _split_pool(agents, False)
        pool_txt = "、".join(agents)
        max_tasks = max(1, min(int(max_tasks or 6), 12))

        # P1-2 技能池注入（已发布技能 + 依赖链）
        skill_pool_txt = ""
        try:
            rows = conn.execute("SELECT name, description, dependencies FROM skills WHERE status='published'").fetchall()
            if rows:
                lines = []
                for r in rows:
                    try:
                        deps = json.loads(r["dependencies"] or "[]")
                        dn = ",".join((d.get("name") if isinstance(d, dict) else str(d)) for d in deps)
                    except Exception:
                        dn = ""
                    lines.append(f"- {r['name']}: {(r['description'] or '')[:60]}{'（依赖: ' + dn + '）' if dn else ''}")
                skill_pool_txt = "\n可用技能（已发布，任务可带 skill 字段指定执行技能）：\n" + "\n".join(lines) + "\n"
        except Exception:
            pass

        # P0-6（2026-09-30）：会话既有产物摘要（只读；会话由调用方显式给 conversation_id）。
        # 注意不要用 run_id 顶替 —— run_id 只是"本轮编排批次号"，会话入口传 0（见 _try_orchestrate）。
        artifact_digest = ""
        if conversation_id:
            try:
                from agent.session_artifacts import build_digest
                artifact_digest = build_digest(conn, conversation_id)
            except Exception:
                artifact_digest = ""

        # 1) LLM 计划生成
        plan = []
        # 2026-11-29：下方不再调用 .format(n=...)，JSON 示例花括号改回单花括号
        # （此前为 format 二次解析转义成 {{ }}，去掉 format 后若保留会输出双花括号）。
        # ★ P4 replanning（2026-10-21）：每个任务标注 `config.required` —— 该任务
        #   产出是否为**达成目标所必需**。这是 early_stop（提前收敛）的唯一判据来源：
        #   required 全 done 且零 failed ⇒ 可放弃剩余非必需任务提前收尾。
        #   ⚠️ 不标注就没有判据 —— early_stop 对无标注图恒不动作（保守：不猜目标边界）。
        prompt = (
            "你是任务规划器。把目标分解为可并行/串行执行的子任务清单，只输出 JSON：\n"
            '{"tasks": [{"key": "t1", "title": "子任务描述", "agent": "Agent 名",'
            ' "deps": ["前置任务key列表，无则[]"], "task_type": "agent",'
            ' "context": "子任务必需上下文(精简事实，不复制用户全文，可空)",'
            ' "expected_output": "完成标准/期望输出格式(必填：写清**可核查**的验收判据，如「validate 返回 n_hard=0」或「输出包含 5 个用例视图」)",'
            ' "verify_tool": "可自动执行验收的只读工具名(见下，无合适的填空串)",'
            ' "verify_args": {"该工具的JSON参数对象，无则{}}",'
            ' "config": {"required": true},'
            ' "tools": ["允许的工具白名单(可空，空=继承该 Agent 默认绑定)"],'
            ' "skills": ["指定技能(可空)"]}]}\n'
            f"可用 Agent 池：{pool_txt}\n"
            "task_type 可选 agent（走 Agent 完整管线）或 react（多步思考-工具求解）或 llm（纯生成）。\n"
            # ★ 2026-12-03：**验收规格前移到拆解阶段**。
            #   为什么必须在这里定，而不是让子任务临场写 todo：
            #   真库 `harness_decisions` 718 条里 416 条（58%）的 reason 是
            #   「无待办 ⇒ 无验收条件，不拦」、149 条（21%）是「无会话归属 ⇒ 闸不适用」
            #   ⇒ **79% 的 harness 决策根本没有验收条件可判，硬拦闸在空转**。
            #   根因是 verify 规格由子任务模型临场自由书写（`agent_todos` 761 条 verify
            #   全是自然语言，44% 被旧解析器误当工具名去调），遵循率不可控。
            #   ⇒ planner 拆解时就把「用什么工具、什么参数验」定下来，子任务只负责达成。
            f"{skill_pool_txt}"
            # 2026-11-29 OCR 审查（high）：原在此处拼 f-string 后对整个串调用
            # `.format(n=max_tasks)`，而 goal/pool_txt/skill_pool_txt 含用户文本和
            # `{placeholder}`（本模块正是优化提示词模板的）⇒ 二次解析抛 KeyError，
            # 且不在 try 内 ⇒ 整个规划调用崩溃。改为直接内联 n，不再二次解析。
            f"要求：任务数 1~{max_tasks} 个；每个任务只交付一个明确成果；有依赖关系的用 deps 表达；"
            "context 只写该任务必需的事实与输入引用（上下文隔离，避免膨胀）；"
            "**每个任务都要写 expected_output**（下游据此把完成标准注入子任务，缺失即失去验收依据）；"
            "**每个任务都要尽量写 verify_tool**（能自动验的必须写；见下方允许清单）。"
            "verify_tool 只允许以下**只读**工具，写类工具会被拒绝执行："
            + "、".join(_verify_tool_allow_list()) + "。"
            "verify_args 必须是能直接执行的 JSON 对象（如 {\"code\": \"package P{...}\"}）；"
            "无法确定参数时**留空 verify_tool**，不要编造参数（编造会把验收变成必然失败）。"
            "若本任务只能人工判断（如「方案是否合理」），verify_tool 留空串，harness 会按人工验收处理；"
            "config.required 标注该任务产出是否为达成目标所必需（true=必需，false=可选/增强）；"
            "不要输出其他文字。\n"
            f"目标：{goal}"
        )
        # ★ 2026-11-19：把「本轮要不要写入平台」明说给规划器（判定见 core/write_scope）。
        #   为什么仍要说一遍（既然池里已剔除）：模型可能凭常识补一个写类 Agent 名字，
        #   而任务标题里的「增量验证/写入」措辞会一路透传到子任务提示词。
        if _wr_verdict == "yes":
            prompt += (
                "\n★ 本轮用户**明确要求写入平台**（识别到「%s」）⇒ 涉及写入的任务必须写明"
                "目标工程/分支与写入对象，expected_output 写清「确认单里要看到什么」，"
                "并标 config.required=true；写入会被暂存到人工确认，不要把它当成已生效。"
                % _write_why)
        elif _wr_verdict == "no":
            prompt += (
                "\n★ 本轮用户**明确不需要写入平台**（识别到否定「%s」）⇒ **禁止**规划任何"
                "「写入/导入/同步到智源/落库/上传到平台」类任务；也不要派给「读写」类 Agent。"
                "用户要的是**文本交付**：把成品写进正文即可，平台侧一律只读。"
                "（若某任务确需平台数据，只能只读查询，并在 expected_output 里说明如何降级；"
                "不得因取不到数据而中断整轮。）" % _write_why)
        else:
            prompt += (
                "\n★ 本轮用户**没有说明**是否要写入平台 ⇒ **默认只读**：不要为了「取基线/拿坐标」"
                "去规划查询工程三元组、包树、模型元素这类前置任务；"
                "用户要什么就交什么文本，平台数据只是可选参考。"
                "（若某任务确实必须写入，先在 plan 里把该任务 title 写成「写入 …」并在"
                "expected_output 里说明确认单要看到什么，让它显式可见，不要藏在「验证」名义下。）")
        # P0-6：摘要追加在 `.format()` **之后** —— 摘要里可能含 { }（元素名/JSON 片段），
        # 放进被 format 的模板会 KeyError。无产物 → 不加段落。
        if artifact_digest:
            prompt += (
                "\n" + artifact_digest + "\n"
                "若「本会话既有产物」非空且与本目标相关：任务必须**在既有产物上做增量** —— "
                "title 写明增量的对象（如「在既有需求模型 v0.1 上补充参与者」），"
                "context 写清引用哪个既有版本/元素；禁止规划「从零分析/重新建立」类任务。\n")
        # ★ 2026-10-29：多意图阶段序约束。**与流式路径同口径、同样放在 `.format()` 之后**
        #   （阶段原句可能含 { }，放进被 format 的模板会 KeyError）。
        #   此前只有流式路径注入 stage_hint，非流式（Flow 节点/试跑）没有 ⇒ 同一句
        #   「需求分析、方案设计、代码校验」流式会按 3 阶段排 deps、非流式不会。
        #   stage_hint 为空 ⇒ 不加段落（逐字节回到旧行为）。
        if stage_hint:
            prompt += (
                "\n★ 用户明确要求按以下**阶段顺序**执行，请让 plan 的任务顺序与 deps 与该序列对齐"
                "（同一阶段的任务可并行；某阶段在本目标下确实无意义可跳过，但不得乱序）："
                + " → ".join(str(x) for x in stage_hint))
        # C2（2026-10-07）：团队定义注入。**放在 `.format()` 之后** —— 名册里含中文括号与
        # 可能的 { }，放进被 format 的模板会 KeyError（与 artifact_digest 同理）。
        if team_prompt:
            prompt += "\n" + team_prompt + "\n"
        try:
            resp = llm_client.chat([{"role": "user", "content": prompt}], provider_id=provider_id, _intent="planner")
            raw = ((resp.get("choices") or [{}])[0].get("message", {}) or {}).get("content", "")
            data = AgentPipeline._parse_json_block(raw) if raw else None
            # P0：委派协议字段（context/expected_output/tools/skills）收进 config，随任务落库透传
            # ★ 2026-12-03：`verify_tool` / `verify_args` 一并收进 config ——
            #   子任务执行时由 `build_subtask_context` 注入提示、由 harness 收口时读取。
            #   只接受**只读白名单**内的工具名：模型填了写类/不存在的工具 ⇒ 直接丢弃并留空，
            #   否则 harness 会拿它去执行（本仓已因"把自然语言/写类工具当 verify"出过事：
            #   `未知工具: JSON` 空转、重复写库、收尾主动弹问）。
            _allow = set(_verify_tool_allow_list())
            plan = []
            for _task in ((data or {}).get("tasks") or []):
                if not isinstance(_task, dict) or not _task.get("key"):
                    continue
                _cfg = dict(_task.get("config") or {})
                for _k in ("context", "expected_output", "tools", "skills"):
                    if _task.get(_k) not in (None, "", [], {}):
                        _cfg[_k] = _task[_k]
                # 验收规格：白名单校验 + 参数必须是 dict
                _vt = str(_task.get("verify_tool") or "").strip()
                _va = _task.get("verify_args")
                if _vt and _allow and _vt not in _allow:
                    _cfg["verify_rejected"] = "verify_tool=%s 不在只读白名单内，已丢弃" % _vt[:60]
                    _vt = ""
                if _vt:
                    if isinstance(_va, str):
                        try:
                            _va = json.loads(_va)
                        except Exception:
                            _va = None
                    _cfg["verify_tool"] = _vt
                    _cfg["verify_args"] = _va if isinstance(_va, dict) else {}
                _task["config"] = _cfg
                plan.append(_task)
        except Exception:
            plan = []

        # 2) 降级：计划解析失败 → 单 Agent 直跑
        if not plan:
            # 2026-12-01 OCR P2：`agents[0]` 原在 try 外裸取 ⇒ 空候选池直接 IndexError
            # 冒出 planner（调用方只拿到 500）。空池降级为无 forced_intent（走意图识别）。
            pipe = AgentPipeline()
            pipe._load_db_agents()
            direct = agents[0] if agents else ""
            try:
                # 2026-12-01 OCR P2：降级路径原硬编码 branch='dev'、attachments=[]、
                # 丢 user ⇒ 降级后的单 Agent 与正常路径拿到不同的分支/附件/用户上下文。
                # 与正常路径同参透传，口径一致。
                out = pipe.execute(goal, 0, branch, provider_id, attachments or [],
                                   dry_run=True, forced_intent=direct or None, user=user)
                content = (out.get("content") or "").strip()
                llm = out.get("llm") or {}
            except Exception as e:
                content = f"执行失败: {str(e)[:150]}"
                llm = {}
            return {"content": content, "plan": [], "task_summary": {"counts": {}, "total": 0, "items": []},
                    "degraded": True, "data": {"degraded": True, "direct_agent": direct, "warnings": []},
                    "llm": llm, "latency_ms": int((_tm.time() - t0) * 1000)}

        # 3) 计划后技能校验（P1-2）
        warnings = []
        # 写入范围剔除必须可见（本仓纪律：静默丢弃 = bug）
        if _write_dropped:
            warnings.append(
                "写入范围：本轮未要求写入平台，已把 %d 个写类 Agent 从候选池剔除（%s）"
                % (len(_write_dropped), "、".join(_write_dropped[:3])))
            logging.getLogger("mbse.planner").info(
                "[write_scope] 剔除写类 Agent: %s", ", ".join(_write_dropped))
        for t in plan:
            sk = t.get("skill") or (t.get("config") or {}).get("skill")
            if sk:
                row = conn.execute("SELECT status FROM skills WHERE name=?", (sk,)).fetchone()
                if not row:
                    warnings.append(f"技能 {sk} 不存在（任务 {t.get('key')}）")
                elif row["status"] != "published":
                    warnings.append(f"技能 {sk} 未发布（任务 {t.get('key')}）")

        # 3c) 写入范围守卫（2026-11-19 三态版）。
        #
        #     为什么从「只给写类 Agent 的任务加约束」改成「**所有任务**都加」：
        #     真机 t4 的 Agent（id=1032）绑定工具 write=0，写能力走 **MCP**
        #     （MCP 工具不在 tools 表）⇒ 按 Agent 判断永远判不出来。
        #     而任何 Agent 都可能继承主 Agent 的 MCP（`_orch_main_agent`）⇒
        #     只读约束必须落在**任务**上，而不是落在「谁执行」上。
        _ro_note = _rtn(_wr_verdict)
        if plan and _ro_note:
            _wa = []
            for _t in plan:
                if not isinstance(_t, dict):
                    continue
                _cfg_t = _t.get("config") if isinstance(_t.get("config"), dict) else {}
                _ctx_old = str(_cfg_t.get("context") or "")
                if "【写入范围" in _ctx_old or "【写入范围" in str(_t.get("context") or ""):
                    continue
                _cfg_t["context"] = (_ctx_old + _ro_note).strip()
                _t["config"] = _cfg_t
                from core.write_scope import is_write_agent as _iwa
                if _iwa(_t.get("agent")):
                    _wa.append(str(_t.get("agent") or ""))
            if _wa:
                warnings.append(
                    "计划含写类 Agent 任务（%s）—— 本轮写入范围为「%s」，已注入只读约束"
                    "（执行侧会拒写，不会静默落库）" % ("、".join(sorted(set(_wa))[:3]), _wr_verdict))
                logging.getLogger("mbse.planner").warning(
                    "[write_scope] verdict=%s 计划含写类 Agent: %s", _wr_verdict, _wa)

        # 3b) 计划**语义**校验（2026-11-04）：阶段序 / 完备性 / 覆盖性 / 路由声明。
        #
        #     ⚠️ 与 `TaskQueue.validate_plan`（结构层：空 key/重复 key/自环/环）**不重叠**。
        #        结构层在 `create_plan` 内跑并抛异常；本层只做语义，且**默认不阻断**。
        #
        #     为什么必须有这一层：`agents.id=160` 的 prompt 写着「阶段顺序固定…不得跳步、
        #     不得倒序」，但全仓没有一处校验 —— 模型真倒序了只会按它给的 deps 执行。
        #     与「名册漂移导致派给零工具 Agent 却照标 done」是同一类病：**约束只在提示词里**。
        #
        #     默认 mode=warn（读 `generate_rules.pipeline_guard_mode`）⇒ 只让违规**可见**；
        #     要收紧成拦截，改那条规则为 `block` 即可，**不必改代码**。
        _plan_guard = None
        _pg_blocked = False
        try:
            from services.task_queue import resolve_agent_name as _resolve_agent
            _pgcfg = load_pipeline_config(conn)
            _plan_guard = validate_pipeline_plan(
                plan,
                stage_order=_pgcfg.get("stage_order"),
                required_stages=_pgcfg.get("required_stages"),
                mentioned_stages=mentioned_from_stage_hint(stage_hint),
                # 传解析器 ⇒ 才会校验路由；不传就跳过（不猜）
                resolve=lambda _n: _resolve_agent(conn, _n),
                mode=_pgcfg.get("mode"),
            )
            _plan_guard["config_source"] = _pgcfg.get("source")
            if _plan_guard.get("violations"):
                _pg_msg = render_violations(_plan_guard["violations"])
                warnings.append("计划校验：" + _pg_msg)
                logging.getLogger("mbse.planner").warning(
                    "计划语义校验发现 %d 项问题（mode=%s）：%s",
                    len(_plan_guard["violations"]), _plan_guard.get("mode"), _pg_msg)
            _pg_blocked = bool(_plan_guard.get("blocked"))
        except Exception as _e:
            # 兜底必须留痕：校验器自身崩了，绝不能变成"静默无问题"
            logging.getLogger("mbse.planner").warning(
                "计划语义校验异常（已跳过，不影响执行）：%s", str(_e)[:200])
            warnings.append("计划校验器异常，已跳过：%s" % str(_e)[:120])

        if _pg_blocked:
            _errs = [v for v in (_plan_guard or {}).get("violations", [])
                     if v.get("severity") == "error"]
            _err_txt = render_violations(_errs)
            logging.getLogger("mbse.planner").error(
                "计划语义校验未通过（mode=block），已中止执行：%s", _err_txt)
            return {
                "content": ("计划未通过语义校验，已中止执行（mode=block）：\n"
                            + "\n".join("· " + (v.get("message") or "") for v in _errs[:6])
                            + "\n\n把 `generate_rules.pipeline_guard_mode` 改回 `warn` 可先观察后收紧。"),
                "plan": plan, "task_summary": {"counts": {}, "total": 0, "items": []},
                "degraded": True,
                "data": {"degraded": True, "blocked_by": "plan_guard",
                         "warnings": warnings, "plan_guard": _plan_guard},
                "llm": {}, "latency_ms": int((_tm.time() - t0) * 1000),
            }

        # 4) DAG 执行（agent_tasks 队列）
        # P0-7（2026-09-30）：会话入口此前恒传 run_id=0 → 所有批次共用 0、各自 clear_run 互相覆盖；
        # 且 `_finish_orchestrated` 按 conversation_id 读回 → 非流式路径**读不到自己的计划**
        # （"沉淀可复用工作流"静默失效）。现：未显式给批次号时分配独立号，显式给（Flow 节点重跑）
        # 才沿用 clear_run 语义，行为向后兼容。
        _given_run_id = int(run_id or 0)
        run_id = _given_run_id or TaskQueue.new_run_id(conn)
        # ★★ 2026-11-13（真机 conv 990731 实证）：**本轮的编排坐标**。
        #   为什么要存到 self：`_run_task` 是独立方法、签名里没有 run_id/conversation_id，
        #   而子任务执行必须知道"我属于哪个 run / 哪个会话"——
        #   否则编排写操作会既无法暂存（`_tool_run_ctx=0`）也无法把确认单归属到用户的会话
        #   （真机实测：确认单 #104 的 conversation_id=0 ⇒ 用户在 UI 里根本看不到这张单）。
        #   同一轮内 run_id/conv_id 恒定，并行子任务共享 ⇒ 存实例属性无竞态。
        self._orch_ctx = {"run_id": int(run_id or 0),
                          "conv_id": int(conversation_id or 0),
                          # 写入范围三态（子任务执行侧据此决定拦不拦；见 core/write_scope）
                          "write_verdict": _wr_verdict}
        # ★ 2026-11-13（P1）：记录本轮**开始前**的产物最大 id 作为分界。
        #   为什么用 id 分界而不是时间窗：时间戳精度只到秒，同一秒内多轮会串；
        #   而 artifacts.id 单调递增，`id > mark` 精确等于"本轮新增的产物"。
        #   用途见 `_summarize_plan` 的产物事实注入（解决报告与产物库自相矛盾）。
        try:
            _mw = conn.execute("SELECT COALESCE(MAX(id),0) AS m FROM artifacts").fetchone()
            self._orch_ctx["artifact_mark"] = int((_mw["m"] if _mw else 0) or 0)
        except Exception:
            self._orch_ctx["artifact_mark"] = 0
        executed = []
        _plan_error = ""   # ★ 2026-11-04：落库/执行中断的真实原因（此前被 except 吞掉）
        _done_items = []   # T7：已完成子任务结果（供依赖任务注入上下文快照）
        # ★ 2026-12-01（OCR high）：`_replan_notes` / `_done_lats` 原先在 try **内部**
        #   初始化，却在 return 的 data 里无条件读取 ⇒ 只要 try 里在它们之前就抛
        #   （如 `TaskQueue.clear_run` 失败），降级响应本应返回 degraded，实际直接
        #   抛 NameError ⇒ 调用方拿到 500 而不是「计划失败但已有结论」。
        #   与 `executed` / `_plan_error` 同置 try 之前，任何路径都有值。
        _replan_notes: list = []   # 决策摘要（进 data，供审计/前端展示）
        _done_lats: list = []      # done 任务耗时（M4 预算偏离的滑动窗口）
        try:
            if _given_run_id:
                TaskQueue.clear_run(conn, run_id)
            # ★ 2026-11-26：**与流式路径同一段接线** —— 分派打分留痕不能只有一条编排路径有。
            #
            #   真机证据（2026-11-26 跑真实对话后查库）：
            #     · 流式 `/chat/stream` 落库的任务：`config` 里有 assign_score /
            #       capability_match / load_snapshot（全库 367 行有值，全是这条路径产生的）；
            #     · 非流式 `/chat`（走本函数）落库的任务：`config` 里**一个都没有**。
            #   ⇒ 同一张 `agent_tasks` 表混着「有留痕」和「无留痕」两种行，
            #     看板把两批混在一起算 ⇒ 平均分被 0 拉低，「这次为什么派给它」
            #     在非流式侧**根本无法回答**（而这条路径承担 Flow 节点 / 试跑 / 直调）。
            #   这是「同一语义在多处各写一份，最后必然对不上」的典型：
            #     接线的**开关**与**权重**都只有一份（config `agent_assignment`），
            #     但**调用点**只写在了流式那一侧。
            #   ⚠️ 只在候选能力等价时改派，且失败不得阻断编排 —— 与 stream.py 完全同口径。
            try:
                from core.config import get as _cfg_aa_ns
                _aa_on_ns = bool(_cfg_aa_ns("agent_assignment", "enabled", True))
            except Exception:
                _aa_on_ns = True
            if _aa_on_ns and plan:
                try:
                    from services.assignment_integration import _assign_load_aware as _ala_ns
                    plan = _ala_ns(plan)
                except Exception:
                    # 分派增强失败不影响编排（它只做择优与留痕）
                    pass
            TaskQueue.create_plan(conn, run_id, plan, assigned_by="session",
                                  conversation_id=int(conversation_id or 0))
            guard = 0
            # ── P4 replanning（2026-11-04）：**与流式路径同一个决策器** ────────────
            #   为什么补在这里：此前 `replanning` 全套只挂在流式主循环
            #   （`agent/pipeline_parts/stream.py`），非流式（Flow 节点 / 试跑 / 直调）
            #   **一行都没有** —— 同一句话走流式会「观察→重评估→调计划」，走非流式不会。
            #   闸门与节奏统一读 `services/replan_loop`（21 个键的唯一出处）；
            #   **应用动作**各自实现（流式发 SSE 事件，这里写回 executed / 返回 data），
            #   那是呈现差异，不是第二套判定。
            _rl = None
            try:
                from services.replan_loop import ReplanLoop, make_decision_writer
                _rl = ReplanLoop(
                    conn=conn, conversation_id=int(conversation_id or 0),
                    run_id=int(run_id or 0), goal=goal, provider_id=provider_id,
                    write_decision=make_decision_writer(
                        conn, conversation_id=int(conversation_id or 0),
                        run_id=int(run_id or 0)))
            except Exception as _e:
                # 兜底必须留痕：决策器不可用 ≠ 本次编排没问题，只是没做重规划。
                logging.getLogger("mbse.planner").warning(
                    "重规划决策器不可用（已跳过重规划，执行不受影响）：%s", str(_e)[:160])
                _rl = None
            # _replan_notes / _done_lats 已在 try 之前初始化（见上），此处不再重复定义——
            # 一旦在此重新初始化为空，反而会把 try 前已有的决策摘要清掉。
            while TaskQueue.pending_count(conn, run_id) > 0 and guard < 200:
                guard += 1
                # ── P4 边界点：本批产出刚落库，是「计划还健康吗 / 目标达成了吗」
                #    的天然检查点（与流式路径同点，不打断任何 in-flight 任务）──
                if _rl is not None:
                    try:
                        _decs = _rl.decide(_done_items, TaskQueue.tasks(conn, run_id),
                                           latencies_ms=_done_lats)
                    except Exception as _e:
                        _decs = []
                        logging.getLogger("mbse.planner").warning(
                            "重规划决策异常（已跳过本边界）：%s", str(_e)[:160])
                    _stop_loop = False
                    for _d in _decs:
                        _act = str(_d.get("action") or "none")
                        if _act == "early_stop":
                            _ck = set(_d.get("cancel_keys") or [])
                            for _tk2 in TaskQueue.tasks(conn, run_id):
                                if (str(_tk2.get("task_key") or "") in _ck
                                        and str(_tk2.get("status") or "")
                                        in ("planned", "ready")):
                                    TaskQueue.cancel(
                                        conn, int(_tk2["id"]),
                                        "目标已达成提前收敛（主动放弃非必需任务）")
                                    executed.append({"key": _tk2.get("task_key"),
                                                     "title": _tk2.get("title"),
                                                     "agent": _tk2.get("agent_id"),
                                                     "ok": False, "skipped": True})
                            _replan_notes.append({"action": "early_stop",
                                                  "reason": _d.get("reason") or "",
                                                  "skipped": sorted(_ck)})
                            warnings.append("重规划：目标已达成提前收敛，放弃 %d 个非必需任务（%s）"
                                            % (len(_ck), ",".join(sorted(_ck)[:5])))
                            _stop_loop = True
                        elif _act == "stop":
                            for _tk3 in TaskQueue.tasks(conn, run_id):
                                if str(_tk3.get("status") or "") in ("planned", "ready"):
                                    TaskQueue.block(conn, int(_tk3["id"]),
                                                    "预计耗时超时间预算（M4 巡检）")
                            _replan_notes.append({"action": "stop",
                                                  "reason": _d.get("reason") or ""})
                            warnings.append("重规划：M4 时间预算不足，已停止剩余任务")
                            _stop_loop = True
                        elif _act == "refine":
                            # S10 ⇒ T2-light：只改剩余任务的 context（不追行、不改拓扑）。
                            # 文案与流式路径同款，便于日志/审计统一检索。
                            _note = ("\n【重规划 r1·巡检精修】%s。请按此调整后续执行重点。"
                                     % str(_d.get("reason") or "")[:300])
                            _n_touch = 0
                            for _tk4 in TaskQueue.tasks(conn, run_id):
                                if str(_tk4.get("status") or "") not in ("planned", "ready"):
                                    continue
                                try:
                                    conn.execute(
                                        "UPDATE agent_tasks SET context=? WHERE id=?",
                                        ((str(_tk4.get("context") or "") + _note)[:1000],
                                         int(_tk4["id"])))
                                    _n_touch += 1
                                except Exception:
                                    pass
                            if _n_touch:
                                conn.commit()
                            _replan_notes.append({"action": "refine",
                                                  "reason": _d.get("reason") or "",
                                                  "touched": _n_touch})
                            if _n_touch:
                                warnings.append("重规划：巡检发现健康度超阈，已对 %d 个剩余任务"
                                                "追加上下文说明" % _n_touch)
                        else:
                            # action=none 也留痕（「为什么不动」与「为什么动」同等重要），
                            # 但不进 warnings —— "计划健康"不是警告。
                            _replan_notes.append({"action": "none",
                                                  "reason": _d.get("reason") or ""})
                    if _stop_loop:
                        break
                # ★ 早停开时：同批里若既有必需又有非必需任务，本轮**只派必需任务**
                #   （否则可选任务与最后一个必需任务同批跑完 ⇒ 早停永远无事可做，
                #    扇出型计划下这条能力等于没开）。关早停时行为不变。
                ready = TaskQueue.ready_tasks(
                    conn, run_id,
                    defer_optional=bool(_rl is not None and _rl.g.get("early_stop")))
                if not ready:
                    for tk in TaskQueue.tasks(conn, run_id):
                        if tk["status"] in ("planned", "ready"):
                            TaskQueue.block(conn, tk["id"], "依赖任务失败，无法推进")
                    break
                if parallel and len(ready) > 1:
                    from concurrent.futures import ThreadPoolExecutor, TimeoutError as _FTTimeout
                    from core import config as _cfg
                    _wt = int(_cfg.get("delegation", "worker_timeout_s", 120))
                    pool = ThreadPoolExecutor(max_workers=min(len(ready), 3))
                    # 2026-12-01 OCR P2：并行 worker 原共享主连接 ⇒ 多线程在同一 conn 上
                    # 写入/commit 交错（SQLite 连接非线程安全），任务状态可能写坏。
                    # 每个 worker 独立开连接，跑完统一关闭。
                    from database import get_db as _gdb_par
                    _worker_conns = []
                    try:
                        # T7：注入已完成的依赖结果摘要（跨线程只读共享 _done_items 快照）
                        # 2026-10-29：plan 一并传入 → 依赖按传递闭包展开（长链不再断头）；
                        #   branch/user 透传（此前 branch 硬编码 "dev" ⇒ 非 dev 分支的知识库检索范围错、
                        #   user=None ⇒ 子任务无用户上下文、Skill 角色过滤失效）。
                        # ★ 2026-11-03：改用 `submit_with_ctx` —— 裸 submit 不继承 ContextVar，
                        #   子任务内的 LLM 调用会丢掉 conversation_id/run_id（真库 75 条实证），
                        #   且因 trace_id 为空触发 `begin_trace(0)` 把一次编排拆成多条链。
                        from core.audit import submit_with_ctx as _swc
                        for _ in ready:
                            _worker_conns.append(_gdb_par())
                        _futs = [_swc(pool, self._run_task, tk, goal, _worker_conns[i], attachments,
                                      list(_done_items), artifact_digest,
                                      plan, branch, user, parent_user_msgs)
                                 for i, tk in enumerate(ready)]
                        results_list = []
                        for _f in _futs:
                            try:
                                results_list.append(_f.result(timeout=_wt))
                            except _FTTimeout:
                                results_list.append(("", {}, False, f"子任务执行超时(>{_wt}s)"))
                            except Exception as _e:
                                results_list.append(("", {}, False, f"{type(_e).__name__}: {str(_e)[:120]}"))
                    finally:
                        # 2026-12-01 OCR P2：原上下文管理器退出时
                        # shutdown(wait=True) ⇒ 任何一个 worker 挂死都会把 planner 一起挂死
                        # （超时只让本轮拿不到结果，不阻止线程继续占用）。改为
                        # wait=False + cancel_futures：排队中的任务取消、在跑的不等，
                        # planner 按超时口径继续推进；连接无条件关闭。
                        pool.shutdown(wait=False, cancel_futures=True)
                        for _wc in _worker_conns:
                            try:
                                _wc.close()
                            except Exception:
                                pass
                else:
                    results_list = [self._run_task(tk, goal, conn, attachments, list(_done_items),
                                                   artifact_digest, plan, branch, user,
                                                   parent_user_msgs) for tk in ready]
                for tk, rr in zip(ready, results_list):
                    tk_res, meta, ok, err = rr
                    if ok:
                        TaskQueue.complete(conn, tk["id"], tk_res, meta,
                                           latency_ms=int(meta.get("latency_ms", 0)))
                        _done_items.append({"task_key": tk["task_key"], "title": tk["title"],
                                            "result": tk_res, "status": "done"})
                        # M4 预算偏离需要真实耗时窗口（与流式路径 _done_lats 同口径）
                        _done_lats.append(int(meta.get("latency_ms", 0) or 0))
                    else:
                        TaskQueue.fail(conn, tk["id"], err)
                    TaskQueue.release_deps(conn, run_id, tk["task_key"])
                    executed.append({"key": tk["task_key"], "title": tk["title"],
                                     "agent": tk["agent_id"], "ok": ok})
        except Exception as e:
            # ★ 2026-11-04：原来只 `executed.append({"error": ...})` 就完了 —— 而 `executed`
            #   既不进 content 也不进 data，于是 `create_plan` 抛的**具体原因**（例如
            #   "计划引用了无法解析的 Agent：xxx"）被彻底吞掉，用户只看到
            #   "（计划已执行，但无成功交付物）" 这句**误导性**文案。
            #   改：留全量到 `_plan_error`，进 content 与 data。日志同时落一条 error。
            _plan_error = str(e)[:400]
            executed.append({"error": _plan_error})
            logging.getLogger("mbse.planner").error("计划落库/执行中断：%s", _plan_error)

        # 5) 汇总 + P1-1 总结节点
        summ = TaskQueue.summary(conn, run_id)
        done_items = [it for it in summ["items"] if it.get("status") == "done"]
        fail_items = [it for it in summ["items"] if it.get("status") in ("failed", "blocked")]
        # ★★ 2026-11-13（补上非流式编排的**静默丢失**）：汇总前把子任务暂存的写请求
        #   批量挂人工确认队列，与流式路径 `stream.py:3029` 完全同口径。
        #
        #   为什么必须补：上一轮在 `_run_task` 给子任务实例补齐了
        #   `_orch_subtask/_tool_run_ctx/_tool_task_key`，写工具因此会走「暂存」而不是
        #   「逐个中断」—— 但 `batch_queue_confirmations` **只在流式路径调用过一次**，
        #   非流式（本文件 / `execute.py` / `orchestration.py`）一处都没有
        #   ⇒ 写请求永远躺在 `subtask_artifacts`，既不执行也不生成确认单，
        #   ⇒ 用户完全看不到，"静默丢弃"（与本仓既有教训同族）。
        #   影响面：`import_sysml_text` / `create_model_elements` 等真正的平台写入；
        #   `save_artifact` 尚有自动归档兜住产物，但平台侧的写动作会丢。
        #   位置刻意与流式一致：**汇总之前**，让汇总能看见"有几个写操作待确认"。
        try:
            from services.artifact_materializer import batch_queue_confirmations as _bqc
            from database import get_db as _gdb_b
            _oc = getattr(self, "_orch_ctx", None) or {}
            _qc = _gdb_b()
            try:
                _n_queued = _bqc(_qc, int(run_id or 0),
                                 conversation_id=int(_oc.get("conv_id") or conversation_id or 0))
            finally:
                _qc.close()
        except Exception as e:
            # 2026-12-01 OCR P2：fail-open 不等于无痕 —— 写确认队列失败时子任务里
            # 暂存的**平台写入**不会进人工确认单，表现为"写操作没生效"，必须可归因。
            _n_queued = 0
            logging.getLogger("mbse.planner").warning(
                "汇总前批量入队写确认失败（本轮暂存写操作未入队，run=%s）: %s",
                int(run_id or 0), str(e)[:200])
        if _n_queued:
            # 2026-12-01 OCR P2：编排可观测点统一走 logger（原 print 在服务部署下
            # 不进日志聚合，与 write_scope 的 logger 口径不一致）。
            logging.getLogger("mbse.planner").info(
                "[orch-batch] run=%d 汇总前批量入队 %d 个写操作",
                int(run_id or 0), _n_queued)
        if len(done_items) >= 2:
            content = self._summarize_plan(done_items, plan, provider_id)
        else:
            content = "\n\n".join(f"## {it.get('title')}\n{(it.get('result') or '').strip()}" for it in done_items) \
                or (("计划未执行 —— %s" % _plan_error) if _plan_error
                    else "（计划已执行，但无成功交付物）")
        # T4：反思闭环——汇总后质量评审 → 未达标修订（与流式编排行为一致，复用 RefineGate）
        reflection_meta = None
        if done_items:
            from workflows.refine import RefineGate
            _ref = RefineGate.run(content, goal, done_items, plan, provider_id)
            reflection_meta = {
                "enabled": True, "rounds": _ref.get("rounds", 0), "score": _ref.get("score"),
                "passed": bool(_ref.get("passed", True)), "issues": _ref.get("issues", []),
                "advice": _ref.get("advice", ""),
                "provider": (_ref.get("llm") or {}).get("provider", "-"),
                "degraded": bool(_ref.get("degraded", False)),
            }
            content = _ref.get("content") or content
        # 2026-09-20：与**流式**编排对齐——汇总/反思都可能丢掉子任务交付的 V2 代码，而
        # `_finish_orchestrated` 只投影视图、不做补回（此前非流式路径因此可能整体交不出模型）。
        # 放在反思之后：反思若改写了正文，这里再把代码补回。
        try:
            content = AgentPipeline._ensure_sysml_blocks(content, done_items)
        except Exception:
            pass
        prefix = (f"Planner 计划 {summ['total']} 个子任务，完成 {len(done_items)}，失败/阻塞 {len(fail_items)}。\n"
                  + (("警告：" + "；".join(warnings) + "\n") if warnings else ""))
        return {
            "content": content, "plan": plan, "task_summary": summ, "degraded": False,
            "run_id": run_id,   # P0-7：把批次号交回调用方（`_finish_orchestrated` 据此读回自己的计划）
            "data": {"plan": plan[:max_tasks], "task_total": summ["total"], "task_done": len(done_items),
                     "task_failed": len(fail_items), "warnings": warnings,
                     "plan_guard": _plan_guard,          # ★ 计划语义校验明细（审计/前端展示）
                     "plan_error": _plan_error or None,  # ★ 落库/执行中断的真实原因（非空即未跑成）
                     # ★ 2026-11-04：重规划决策摘要（与流式路径同源决策器；空列表=本边界未动）
                     "replan": _replan_notes,
                     "reflection": reflection_meta,
                     "tasks": [{"key": it.get("task_key"), "title": it.get("title"),
                                "agent": it.get("agent_id"), "status": it.get("status")} for it in summ["items"]]},
            "llm": {}, "latency_ms": int((_tm.time() - t0) * 1000),
        }

    def _run_task(self, tk: dict, goal: str, conn, attachments=None, done_items: list = None,
                  artifact_digest: str = "", plan: list = None, branch: str = "dev",
                  user: dict | None = None,
                  parent_user_msgs: list | None = None) -> tuple:
        """执行单个计划任务（agent | react | llm | tool），返回 (result, metadata, ok, error)。

        P0 委派协议：config 支持 context/expected_output/tools/skills——
        - context 注入子任务 prompt（上下文隔离，只传必需事实）
        - expected_output 提示完成标准
        - tools 白名单 → 子 Agent 最小权限（Worker ⊆ Supervisor）
        metadata 为结构化 DelegateResult（status/conclusion/evidence/risks/missing_info/next_steps），
        供汇总与下游按 status 判断成功/失败。
        注意：agent_tasks.config 为 TEXT 列（JSON 字符串），此处统一解析为 dict。
        attachments：会话上传附件透传（子任务执行时注入 prompt，避免丢附件）。
        parent_user_msgs：父会话用户原文（P0-A 通道；不传则子任务自报「原始请求未取回」）。
        """
        t0 = time.time()
        try:
            ttype = tk.get("task_type", "agent")
            cfg = tk.get("config") or {}
            if isinstance(cfg, str):
                try:
                    cfg = json.loads(cfg) or {}
                except Exception:
                    cfg = {}
            # P0/P1b-2：委派协议五字段（task 标题 + context 必需事实 + expected_output 完成标准）
            # context/expected_output 来源：优先 agent_tasks 独立列（planner 落库），cfg 兜底兼容旧计划
            title = tk.get("title", "")
            context = str(tk.get("context") or cfg.get("context") or "").strip()
            expected_output = str(tk.get("expected_output") or cfg.get("expected_output") or "").strip()
            tools_wl = cfg.get("tools") or None
            if isinstance(tools_wl, str):
                tools_wl = [x.strip() for x in tools_wl.split(",") if x.strip()]
            query = cfg.get("query") or f"{title}\n团队目标：{goal}"
            # T7：任务上下文快照（任务定义 + 前置依赖结果摘要 + 交付规范），注入隔离窗口
            # 2026-10-29：带 plan ⇒ 依赖按**传递闭包**展开（否则 t1→t2→t3 的链上 t3 看不见 t1）
            _ctx_block = build_subtask_context(tk, goal, done_items, artifact_digest=artifact_digest,
                                               plan=plan, parent_user_msgs=parent_user_msgs)
            if _ctx_block:
                query = f"[任务上下文快照]\n{_ctx_block}\n\n[任务]\n{query}"
            if context:
                query += f"\n\n任务上下文（只读，勿编造上下文外事实）：\n{context[:2000]}"
            if expected_output:
                query += f"\n\n期望输出/完成标准：\n{expected_output[:1000]}"
            # ★ 2026-11-02（改进点①，与流式路径同口径）：附件按需注入。
            #   非流式路径原本也是 `attachments or []` 全量透传 —— 两条路径必须同源，
            #   否则"同一个任务走流式/非流式拿到不同资料"，是更隐蔽的口径分裂。
            _sub_att, _att_manifest = attachments or [], ""
            try:
                from agent.context_compress import plan_subtask_attachments as _plan_att
                from core.config import get as _cfg_am2
                _sub_att, _att_manifest = _plan_att(
                    attachments or [],
                    declared=(cfg.get("attachments")
                              if isinstance(cfg.get("attachments"), list) else None),
                    mode=str(_cfg_am2("delegation", "attachments_mode", "auto") or "auto"))
            except Exception:
                _sub_att, _att_manifest = attachments or [], ""
            if _att_manifest:
                query += "\n\n" + _att_manifest
            if ttype == "agent":
                from agent import AgentPipeline
                pipe = AgentPipeline()
                # ★ 2026-11-06：继承主 Agent 的 MCP（见 _planner_core 顶部注释）
                _ma = getattr(self, "_orch_main_agent", "") or ""
                if _ma:
                    pipe._team_main_agent = _ma
                pipe._load_db_agents()
                # ★★ 2026-11-13（**这是 A 项修复真正的缺口**，真机 990731 实测）：
                #   非流式编排在 planner 里 new 一个 AgentPipeline 跑子任务，此前
                #   **从不设** `_orch_subtask` ⇒ `_exec_tool_call` 的「写请求暂存」分支
                #   永远进不去 ⇒ 写产物（save_artifact）直接落到统一确认闸
                #   ⇒ **每个子任务各自被中断**，与流式路径（`stream.py::_run_subtask`
                #   里设 `_orch_subtask=True`）**行为相反**。
                #   真机铁证：日志 `[HILGATE-ENTER] tool=save_artifact orch=None wl=Y`
                #   （`wl=Y` 证明确实是受限子任务，但 `_orch_subtask` 属性**根本不存在**），
                #   同批确认单 `conversation_id=0` ⇒ 用户界面看不到这张待确认单。
                #   ⇒ 两套编排实现漂移：流式有暂存、非流式没有。此处补齐，使两路同源。
                _oc = getattr(self, "_orch_ctx", None) or {}
                pipe._orch_subtask = True
                pipe._tool_run_ctx = int(_oc.get("run_id") or tk.get("run_id") or 0)
                pipe._tool_task_key = str(tk.get("task_key") or "")
                pipe._orch_conv_id = int(_oc.get("conv_id") or 0)   # execute 里兜底成 _tool_conv_ctx
                # ★ 2026-11-19（写入范围，执行侧确定性闸）：`no` 时子任务的写类工具
                #   直接拒执行（不暂存、不入队、不落库）。依据：真库 12 条判 no 的消息
                #   之后**零**平台写入 ⇒ 硬拦零误伤。`unknown` 不拦（1.2% 会误伤）。
                pipe._orch_readonly = (_oc.get("write_verdict") == "no")
                # P1-2：任务 config.skill 指定技能 → 强制注入（仅当技能存在且已发布）
                skill_name = cfg.get("skill") or None
                if skill_name:
                    row = conn.execute("SELECT name FROM skills WHERE name=? AND status='published'", (skill_name,)).fetchone()
                    if not row:
                        skill_name = None
                out = pipe.execute(query, 0, branch, None, _sub_att, dry_run=True,
                                   forced_intent=tk.get("agent_id") or None, skill_name=skill_name,
                                   user=user, tools_whitelist=tools_wl)
                content = (out.get("content") or "").strip()
                llm = out.get("llm") or {}
                # 2026-12-01 OCR P2：空 content 原样记 ok=True ⇒ provider 失败/空回复
                # 被当成功交付，进汇总与质量门禁产出空白章节。空 = 失败并带上文。
                _ok = bool(content)
                meta = self._delegate_result(content, status="done" if _ok else "failed",
                                             provider=llm.get("provider", "-"),
                                             used_mock=llm.get("used_mock", True),
                                             latency_ms=int((time.time() - t0) * 1000))
                return content, meta, _ok, "" if _ok else "子任务返回空内容"
            if ttype == "react":
                # ★ 2026-11-04（react 方案 A）：**委托主链路 Agent 执行**，不再自带工具循环。
                #
                #   旧实现 `self._exec_react(...)` 是「文本 JSON + 正则提取 + 自己拼观察」的
                #   **第二个工具循环**，与主链路 `execute.py` 的原生 tool-calling 循环平行：
                #     · 不读 `agent`（docstring 却声称由它驱动）⇒ 声明的执行主体是假的；
                #     · 不走 `_exec_tool_call` 的 HIL 闸 ⇒ 写类工具可绕过人工确认；
                #     · 靠模型自觉输出 `finish` 或耗尽步数 ⇒ 不写 finish 就白烧步数。
                #   改为委托后，react 只保留它真正独有的两件事：
                #     ① 工具白名单（最小权限，Worker ⊆ Supervisor）；② 轮次上限（受限多步求解）。
                #   依据：docs/react执行器-标杆调研与落地方案-20261104.md。
                from agent import AgentPipeline
                pipe = AgentPipeline()
                # ★ 2026-11-06：继承主 Agent 的 MCP（见 _planner_core 顶部注释）
                _ma = getattr(self, "_orch_main_agent", "") or ""
                if _ma:
                    pipe._team_main_agent = _ma
                pipe._load_db_agents()
                # ★★ 2026-11-13：同上（react 分支）—— 委托主链路后它同样会调 `_exec_tool_call`，
                #   缺这三行就等于"react 子任务的写操作仍会逐条中断"。
                _oc = getattr(self, "_orch_ctx", None) or {}
                pipe._orch_subtask = True
                pipe._tool_run_ctx = int(_oc.get("run_id") or tk.get("run_id") or 0)
                pipe._tool_task_key = str(tk.get("task_key") or "")
                pipe._orch_conv_id = int(_oc.get("conv_id") or 0)   # execute 里兜底成 _tool_conv_ctx
                pipe._orch_readonly = (_oc.get("write_verdict") == "no")
                _react_agent = str(tk.get("agent_id") or cfg.get("agent") or "").strip()
                # ⚠️ 不要写 `int(cfg.get("max_steps") or 5)`：`0` 是 falsy ⇒ 显式传 0 会被
                #    静默变成 5（"猜一个默认值"），而调用方本意是"最小轮次"。
                #    显式判空 + 越界夹取，语义才闭合。
                _raw_steps = cfg.get("max_steps")
                if _raw_steps in (None, ""):
                    _react_steps = 5
                else:
                    try:
                        _react_steps = max(1, min(int(_raw_steps), 10))
                    except (TypeError, ValueError):
                        _react_steps = 5
                out = pipe.execute(query, 0, branch, None, _sub_att, dry_run=True,
                                   # 不填 agent ⇒ forced_intent=None ⇒ 走意图识别
                                   # （`create_plan` 注释已明确这是编排的合法用法）
                                   forced_intent=_react_agent or None,
                                   user=user, tools_whitelist=tools_wl,
                                   max_tool_rounds=_react_steps)
                content = (out.get("content") or "").strip()
                llm = out.get("llm") or {}
                # 2026-12-01 OCR P2：空 content 不再计成功（与 agent 分支同口径）。
                _rok = bool(content)
                meta = self._delegate_result(content, status="done" if _rok else "failed",
                                             provider=llm.get("provider", "-"),
                                             used_mock=llm.get("used_mock", True),
                                             latency_ms=int((time.time() - t0) * 1000))
                return content, meta, _rok, "" if _rok else "react 子任务返回空内容"
            if ttype == "llm":
                from llm import llm_client
                resp = llm_client.chat([{"role": "user", "content": query}],
                                       provider_id=cfg.get("provider_id"), _intent="task_llm")
                content = ((resp.get("choices") or [{}])[0].get("message", {}) or {}).get("content", "")
                # 2026-12-01 OCR P2：同上，空回复不计成功。
                _lok = bool((content or "").strip())
                meta = self._delegate_result(content, status="done" if _lok else "failed",
                                             latency_ms=int((time.time() - t0) * 1000))
                return content, meta, _lok, "" if _lok else "llm 子任务返回空内容"
            if ttype == "tool":
                executor = ToolExecutor(conn)
                # 2026-12-01 OCR P2：批次号在 `_orch_ctx`（实例属性 `run_id` 恒 0）；
                # branch 用**调用方传入**的 branch（原实现读 plan JSON 的 `cfg['branch']`，
                # 计划没写就落到 'dev' ⇒ 非 dev 分支的工具子任务查错库）。
                executor._flow_run_id = int((getattr(self, "_orch_ctx", None) or {}).get("run_id")
                                            or getattr(self, 'run_id', 0) or 0)
                r = executor.execute(cfg.get("tool", "graph_retrieve"), cfg.get("arguments") or {},
                                     branch)
                content = str(r.get("result", ""))
                ok = bool(r.get("ok"))
                meta = self._delegate_result(content, status="done" if ok else "failed")
                return content, meta, ok, "" if ok else content
            # 2026-11-29 OCR 审查（medium）：原返回 ok=True + 空结果，
            # TaskQueue.complete 会把未知类型的任务标记完成 ⇒ 该任务从未执行却算成功。
            return "", {}, False, f"未知任务类型 {ttype}"
        except Exception as e:
            return "", {}, False, f"{type(e).__name__}: {str(e)[:150]}"

    @staticmethod
    def _delegate_result(content: str, status: str = "done", provider: str = "-",
                         used_mock: bool = True, latency_ms: int = 0) -> dict:
        """P0-2 结构化委派结果（DelegateResult）：status/conclusion/evidence/risks/missing_info/next_steps。

        规则兜底：结论取交付物文本；risks 从内容中粗提取风险段落关键词所在行。
        上游总结/评审据此判断成功、失败、缺失，不再把猜测当事实。
        """
        content = (content or "").strip()
        risks = []
        for line in content.splitlines()[:60]:
            if any(kw in line for kw in ("风险", "注意", "警告", "⚠", "不确定", "待确认")):
                risks.append(line.strip()[:200])
        return {
            "status": status,
            "conclusion": content[:2000],
            "evidence": [],
            "risks": risks[:5],
            "missing_info": [],
            "next_steps": [],
            "summary": content[:300],
            "provider": provider,
            "used_mock": used_mock,
            "latency_ms": latency_ms,
        }

    @staticmethod
    def _score_bid(content: str, worker: str) -> int:
        """启发式投标评分（Mock/无 LLM 环境可用；内容长度 + 领域关键词）。"""
        if not content:
            return 0
        s = len(content)
        for kw in ("方案", "设计", "考虑", "分析", "需求", "约束", "接口", "实现", "建议", "风险"):
            if kw in content:
                s += 10
        return s

    # ── P3：reflection 反思节点（质量评估，配合循环边实现"行动→评估→改进"闭环）──
