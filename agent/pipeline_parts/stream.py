# -*- coding: utf-8 -*-
"""AgentPipeline Mixin：流式执行：编排流 SSE / 直接流式 execute_stream。

由 tools/split_pipeline.py 从 agent/pipeline.py 机械切分而成；⚠️ 切分脚本**已一次性执行完毕、不可重跑**—— 此后本文件按普通源码维护（方法体与其它模块一样可直接改）。

⚠️ 路径活跃度（2026-10-02 P1-26 审计）——**本文件是「主路径」，生产唯一入口**：
  · `routers/conversations.py:208` 的 `POST /api/conversations/{id}/chat/stream` → `execute_stream`；
  · 前端 `static/js` 全仓**只有这一处** chat 请求（`11-pipeline.js` / `12-chatsend.js`）；
  · 编排子任务也走本文件（`stream.py:156` / `:295` 调 `execute_stream(query, 0, ...)`）。
  ⇒ **面向用户行为/质量的改动（prompt / 检索 / 落库 / 记忆 / 编排）请以本路径为准做验证**；
    对等文件 `execute.py`（非流式）是冷路径，前端不调用（见其文件头）。
  ⇒ system_prompt 的**顺序**已由 `common.assemble_system_prompt` 收敛为单一真源，
    两条路径只收集块内容 —— 改 prompt 结构时**不要再在本文件内联拼接**（有守护脚本拦截）。
"""
from .common import *
from core.audit import audit, audit_user
from . import tool_offload as _tool_offload  # P1-4：大工具结果 offload（引用块+按需重读）
import queue as _queue  # 编排子任务事件的**实时**转发通道（见 _stream_orchestrated_flow 的 _evq）
import asyncio  # ★ 2026-10-29：`except asyncio.CancelledError`（客户端断开的真实异常类型）
from contextlib import nullcontext  # P0-b：_turn_cm 无 tracer 时的零开销占位


def _collapse_intermediate_artifacts(content: str) -> tuple:
    """编排正文只留**最终产物**；中间版本移入过程区（2026-11-20）。

    真机 conv 999999952：汇总正文里同时出现两个 SysML 围栏（174 行旧版 +
    138 行最终版）、两棵包树、一张写入确认单 —— 用户要的是"最终正文只给最终正确
    的，中间环节作为过程性内容展示"。

    规则（保守，只处理明显过程物，不碰普通 Markdown 代码）：
      · ≥2 个 ```sysml 围栏 ⇒ 只保留**最后一个**（汇总/反思后它即最终交付），
        前面的替换为一行折叠提示；
      · 树形缩进围栏（`├──` / `└──`）与带"确认单"字样的 json 围栏也折叠；
      · 被折叠的原文**一字不丢**地返回，供 card_data.exec.process_artifacts 保存。
    """
    import re as _re
    text = str(content or "")
    pattern = _re.compile(r"```([A-Za-z0-9_+-]*)\n([\s\S]*?)```")
    blocks = list(pattern.finditer(text))
    if not blocks:
        return text, []
    sysml_idx = [i for i, m in enumerate(blocks)
                 if str(m.group(1) or "").lower() in ("sysml", "sysml v2")]
    _last_sysml = sysml_idx[-1] if len(sysml_idx) >= 2 else -1
    saved, out, last = [], [], 0
    for i, m in enumerate(blocks):
        lang = str(m.group(1) or "")
        body = m.group(2) or ""
        # 多块 sysml：除**最后一块**（最终版）外全部折叠
        fold = bool(_last_sysml >= 0 and i in sysml_idx and i != _last_sysml)
        if lang == "" and ("├──" in body or "└──" in body):
            fold = True
        if lang.lower() == "json" and "确认单" in body:
            fold = True
        out.append(text[last:m.start()])
        if fold:
            saved.append({"lang": lang, "text": body, "index": i})
            out.append("> 【中间版本已折叠：完整内容见「执行过程」】")
        else:
            out.append(m.group(0))
        last = m.end()
    out.append(text[last:])
    return "".join(out), saved


#: 祈使式确认（用户必须拍板才能继续）——**故意只收祈使句**。
#: ★ 2026-11-20（用户反馈「AI 输出中有项用户询问确认的描述，结果并未出现澄清卡片，
#:   这个问题屡次出现」）：模型常把"请你确认"写在正文里而不调 `ask_user`，
#:   于是正文有请求、界面无卡片、用户无处作答 ⇒ 只能自己另起一句追问。
#: 必须排除的两类（否则会误触发，把报告内容当成交互请求）：
#:   ① 报告里的「缺口与待确认项」清单（陈述式："待确认：xxx"）；
#:   ② 自我说明（"已按…不需确认"）。
_PROSE_CONFIRM_PAT = (
    "请你确认", "请你拍板", "需要你确认", "需要您确认", "需你确认",
    "待你确认", "等你确认", "请确认后", "你确认一下", "请您确认",
    "需要你拍板", "需要你指定", "请你指定", "确认后我再", "确认后我会继续",
)
#: 明显是陈述/否定的上下文 ⇒ 不算交互请求（在命中点附近出现即排除）
_PROSE_CONFIRM_NEG = (
    "不需确认", "无需确认", "不需要你确认", "已确认", "待确认：", "待确认项",
    "确认单已备齐",
)


def detect_prose_confirm(text: str, *, has_card: bool = False,
                         max_scan_tail: int = 1200) -> dict | None:
    """正文里的祈使式确认 → 一张澄清卡（★ 2026-11-20）。

    返回 `{question, options, context}` 或 None。**纯函数**，便于单测与门禁。

    设计取舍（为什么不是"见到'确认'就发卡"）：
      · 只扫**尾部** `max_scan_tail` 字符 —— 交互请求总是在结论之后提出；
        扫全文会把报告正文里的「待确认项」全部误判成交互；
      · 只认**祈使式**短语（"请你确认/需要你拍板"），不认陈述式（"待确认：…"）；
      · `has_card=True`（本轮已有澄清/确认卡）直接返回 None —— 不重复弹卡；
      · 选项按"继续 / 改动 / 取消"三档给，**允许自定义输入**（真实答案往往是具体内容）。
    """
    s = str(text or "")
    if has_card or not s.strip():
        return None
    tail = s[-int(max_scan_tail):] if max_scan_tail > 0 else s
    hit = ""
    for p in _PROSE_CONFIRM_PAT:
        if p in tail:
            hit = p
            break
    if not hit:
        return None
    # 命中点附近若是陈述式说明（"待确认项" / "无需确认"）⇒ 不算
    i = tail.find(hit)
    near = tail[max(0, i - 40): i + len(hit) + 40]
    if any(n in near for n in ("不需确认", "无需确认", "不需要你确认", "已确认",
                              "待确认：", "待确认项", "不需要你拍板")):
        return None
    # ★ 2026-11-20（米爸反馈：system_mgmt 连出两张相同确认卡）：
    #   模型在**解释自己的确认规则**（"需要你确认的只有写操作；技术故障不会拿来问你"）
    #   时会说出命中短语，但那不是对用户的交互请求。特征是命中点之后跟着
    #   "不会/只/仅/属于…" 的泛化元说明，而非本次任务的具体待决项。
    #   只看命中后文 120 字，避免误伤"请你确认后执行"这类真请求。
    after = tail[i + len(hit): i + len(hit) + 120]
    if any(n in after for n in (
            "不会拿来问你", "不拿来问你", "不用来问你", "不会问你", "不会来找你",
            "属于高风险", "需等待用户确认", "等待用户确认", "才执行", "才会执行",
            "才继续", "才动手", "才发起", "才进行")):
        return None
    # 取命中所在句作为问题（去掉 Markdown 记号，避免卡片里出现 ** 或 ###）
    import re as _re
    seg = tail[i: i + 199]
    for sep in ("。", "\n", "！", "？"):
        j = seg.find(sep)
        if j > 0:
            seg = seg[:j]
            break
    q = _re.sub(r"[*#>`\-]{1,4}", "", seg).strip() or hit
    return {
        "id": "q_prose_confirm",
        "question": q[:180],
        "options": ["按当前方案继续", "我要改几处（下面补充）", "先不继续"],
        "allow_custom": True,
        "context": "该确认来自正文中的询问（模型未调用确认工具，系统已自动成卡）",
    }


def _attach_usage_summary(card_obj: dict, content: str, usage: dict) -> dict:
    """把本轮 usage + 结论速览**在落库前**写进 card_data（2026-11-20）。

    为什么不能只靠前端 done 事件：done 是一次性 SSE，刷新后就没了；而此前
    `build_message_summary` 只在用户手点「生成结论」时才写库 ⇒ 用户反馈
    「输出完成后整体时间与 token 统计不见了」。这里让统计随消息一起固化，
    刷新/历史还原都能看到，且失败时只丢诊断信息、不影响正文落库。
    """
    if not isinstance(card_obj, dict):
        return card_obj
    card_obj["usage"] = dict(usage or {})
    try:
        from agent.pipeline_parts.cards import CardMixin
        _sum = CardMixin.build_message_summary(card_obj, content)
        if _sum:
            card_obj["summary"] = _sum
    except Exception:
        pass
    return card_obj


def _gates_safe():
    """执行闸生效值快照（**诊断用，永不抛**）。

    ★ 2026-10-28：本函数存在的唯一理由是"诊断信息不得带崩主流程"。
      第一次实现直接在卡片字典里写 `_gates_snapshot()`（函数名还写错了），
      实测 conv 9728：落库阶段 `NameError` ⇒ 整条消息的卡片装配中断，
      只能走 `_persist_partial_stream` 兜底存正文、卡片退化成 `[]`。
      ⇒ 诊断数据必须包在 try 里，取不到就给 None。
    """
    try:
        return gates_snapshot()
    except Exception:
        return None


def _gen_stage_name(intent, agent_def) -> str:
    """「生成」环节的 stage 名（2026-10-20 用户反馈：纯问答轮也显示「生成与校验」）。

    ★口径：环节名必须忠实反映该轮实际发生的事。「校验」指 SysML v2 校验器
    闭环（sysml_v2_validate），只有产码轮才真会跑；knowledge_qa / chat 等纯问答轮
    也叫「生成与校验」就是名不副实——用户由此合理怀疑环节是写死的（同批反馈里
    「知识库检索节点是不是写死的」是同一类困惑：环节名与实际内容对不上）。

    判定（与产码判定同一事实来源）：
      1) intent 在产码白名单（编排多阶段合成 intent 时的兜底）；
      2) 或 agent_def 绑定了 sysml_v2_validate（PromptMixin._is_v2_code_agent，
         单一事实来源 = agent_tools 绑定，新建产码 Agent 自动纳入）。
    任一命中 -> 「生成与校验」；否则 -> 「生成汇总」。
    """
    try:
        if str(intent or "") in _code_stages():
            return "生成与校验"
        from agent.pipeline_parts.prompt import PromptMixin as _PM
        if agent_def is not None and _PM._is_v2_code_agent(agent_def):
            return "生成与校验"
    except Exception:
        return "生成与校验"     # 判定失败回旧行为（宁可保守，不改名）
    return "生成汇总"


def _backfill_done_items(conn, run_id: int, done_items: list) -> int:
    """把「库里已完成、但本轮没执行」的子任务补回 `done_items`（2026-11-18 R2）。

    ★ 为什么必须有（真库实证 run 990260）：
      「只重做汇总」的续跑路径下，全部子任务已是 `done` ⇒ 编排主循环
      `while TaskQueue.pending_count(conn, run_id) > 0` **一次都不进**
      ⇒ `done_items` 恒为 `[]` ⇒ 汇总落到
      `or "（计划已执行，但无成功交付物）"`（msg#6986 实证，15 字）。
      而 DB 里 t1/t2 的交付物分别是 **7637 / 3854 字** ——
      **数据在场，汇总侧看不见**（与「静默丢弃」同族：不是没产出，是没接上）。

    ⚠️ 只补 `task_key` **不在** `done_items` 里的：
        本轮真跑过的以本轮为准（绝不覆盖），避免把旧结果顶掉新结果。
    ⚠️ 只认 `status='done'` 且 `result` 非空的（失败/空交付不假装成功）。
    ⚠️ 永不抛：任何异常返回 0，绝不因回填失败而阻断汇总。

    返回补进来的条数。
    """
    if not run_id:
        return 0
    try:
        have = {str(it.get("task_key") or "") for it in (done_items or [])}
        rows = conn.execute(
            "SELECT task_key, title, agent_id, result, status, summary_json "
            "FROM agent_tasks WHERE run_id=? AND status='done' "
            "  AND COALESCE(result,'') <> '' ORDER BY seq, id",
            (int(run_id),)).fetchall()
    except Exception:
        return 0

    def _g(row, key, idx):
        """行取值：兼容 sqlite3.Row / dict / tuple 三种返回形态。"""
        try:
            return row[key]
        except Exception:
            try:
                return row[idx]
            except Exception:
                return None

    added = 0
    for idx, r in enumerate(rows or []):
        try:
            tkey = str(_g(r, "task_key", 0) or "")
            if not tkey or tkey in have:
                continue
            _sm = None
            try:
                import json as _j
                _raw = _g(r, "summary_json", 5) or ""
                _sm = _j.loads(_raw) if _raw.strip() else None
                if not isinstance(_sm, dict):
                    _sm = None
            except Exception:
                _sm = None
            done_items.append({
                "task_key": tkey,
                "title": _g(r, "title", 1) or "",
                "agent_id": _g(r, "agent_id", 2) or "",
                "result": _g(r, "result", 3) or "",
                "status": "done",
                "summary": _sm,
                "result_offload_id": 0,
                "proto_status": (_sm or {}).get("status"),
                "backfilled": True,      # 留痕：这条来自库回填，不是本轮执行
            })
            have.add(tkey)
            added += 1
        except Exception:
            continue
    return added


def _gen_stage_detail(content: str, sysml_views: dict | None = None) -> str:
    """「生成与校验」环节的**产出概览**（2026-11-18，米爸「知道每个环节做了什么、输出什么」）。

    ★ 为什么需要：此前该 stage 的 done 事件**不带任何 detail** ⇒
      前端折叠态头部只剩「✍️ 生成与校验 ✓ 完成」，用户看不出这一环产出了什么
      （米爸原话：「现在看不懂实现过程」）。

    口径（全部来自**本轮真实产物**，不臆造）：
      · 正文长度（字符数）
      · SysML v2 代码块数（```sysml 围栏计数）
      · 投影出的视图数（结构化视图，由 _gen_sysml_views 产出）
      · 校验判据（views["check"].verdict，取自 checker.jar 的三路计数）

    ⚠️ **永不抛**：诊断数据取不到就给 None，绝不能因摘要失败而崩掉主链路。
    """
    try:
        txt = str(content or "")
        parts = []
        if txt.strip():
            parts.append("产出正文 %d 字" % len(txt))
        n_code = txt.count("```sysml")
        if n_code:
            parts.append("SysML 代码块 %d 段" % n_code)
        try:
            vs = (sysml_views or {}).get("views") or {}
            # ⚠️ 必须是 dict —— 实测畸形输入 {"views": "notadict"} 时，
            #   直接迭代字符串会得到 "视图 8 个（n、o、t、a）" 这种**错误信息**
            #   （不崩，但会骗用户）。此处显式判型，非法则跳过该段。
            if not isinstance(vs, dict):
                vs = {}
            if vs:
                parts.append("视图 %d 个（%s）" % (
                    len(vs), "、".join(str(v) for v in list(vs)[:4])))
            chk = (sysml_views or {}).get("check") or {}
            if not isinstance(chk, dict):
                chk = {}
            vd = chk.get("verdict")
            if vd:
                extra = []
                for k, lbl in (("lexical", "词法"), ("syntax", "语法"), ("semantic", "语义")):
                    if chk.get(k) is not None:
                        extra.append("%s %s" % (lbl, chk.get(k)))
                parts.append("校验 %s%s" % (vd, ("（" + " / ".join(extra) + "）") if extra else ""))
        except Exception:
            pass
        return " · ".join(parts)
    except Exception:
        return ""


def _code_stages() -> set:
    """产码阶段集合。真实来源 `agents.is_code_stage`（`core.agent_catalog`，带缓存）；
    读不到回落 `_CODE_STAGE_INTENTS` 兜底常量。"""
    try:
        from services.agent_catalog import code_stages
        got = code_stages()
        if got:
            return set(got)
    except Exception:
        pass
    return set(_CODE_STAGE_INTENTS)


#: 产码意图**兜底**清单（编排多阶段合成 intent 时的兜底；细则以 `_is_v2_code_agent` 的绑定判据为准）
#: ⚠️ 2026-11-04：已降级为兜底，真实来源是 `agents.is_code_stage`。
#:   同时**清掉了 2 个幽灵名**：`multi_design` 与 `sysml_view_generation` 在 `agents` 表
#:   根本不存在（实测 0 行）—— 留着它们等于让"产码判定"依赖两个不存在的 Agent。
_CODE_STAGE_INTENTS = {
    "design", "architecture_skeleton", "view_expansion",
    "model_validation_repair",
}


def _turn_cm(tracer, turn_no):
    """P0-b（2026-10-25）M2：ReAct 轮的 turn span 上下文管理器。

    为什么用 with 包整轮而不是开闭配对：循环体有 10+ 个出口（break×6 /
    continue×2 / 异常上抛），逐个补 close 必然漏（同 _stream_orchestrated_traced
    "三类出口逐个补 finally 必然漏"的判据）；with 的 __exit__ 在
    break/continue/GeneratorExit（生成器被关闭）三条路径上都保证闭 span。
    无 tracer（编排子任务流/关闭开关）⇒ nullcontext，零开销。
    """
    if tracer is None:
        return nullcontext()
    return tracer.turn(turn_no)


#: `exec` 快照里"有内容"的判定键（任一非空 ⇒ 视为有快照）
_EXEC_MEAT_KEYS = ("reasoning", "notices", "tools", "agent")

#: 保留最近 N 轮的**工具结果原文**，更早的轮次只留"可寻址摘要"（2026-10-30）。
#: 为什么需要（真机 conv 9779 13:27 那轮）：原实现把上一轮所有工具结果整条抹空，
#: 连 offload 编号一起抹 ⇒ 模型从第 3 轮起拿不到任何明细、也没法按编号重读，
#: 只能猜编号/重查 ⇒ 撞 max_failed_rounds=3 ⇒ 用户看到"人工确认后无辜终止"。
#: N=1 的含义：**上一轮的原文永远保留**（多步核对最需要的就是它），
#: 再早的轮次换成 {工具名, offload_id, head 400 字, 重读指引}。
#: 设为 0 即回到旧行为（逐轮抹空）—— 保留开关是为了出问题能快速回退。
try:
    from core import config as _cfg_kr
    _KEEP_TOOL_ROUNDS = int(_cfg_kr.get("agent", "tool_result_keep_rounds", 1) or 0)
except Exception:                    # noqa: BLE001
    _KEEP_TOOL_ROUNDS = 1
if _KEEP_TOOL_ROUNDS < 0:
    _KEEP_TOOL_ROUNDS = 0



def _partial_exec_card(scope: dict):
    """异常/断开/取消时随消息落库的 `exec` 快照（与成功路径**同构**）。

    ★ 2026-10-30（用户反馈「刷新后这么多环节的内容都不见了」）：
      成功轮把 `exec`（reasoning / notices / tools / brief / gates）写进 card_data，
      前端历史还原**只认它**（`05-markdown.js` 的 `_procHtmlNow`）；
      而固化路径的 card_data 写死 `"{}"` ⇒ 失败轮跑过的意图识别 / 工具调用 / 阶段
      **刷新即全部蒸发**（真机 conv 9779 msg 5262：card_data=`{}`，
      而同轮 SSE 里已有 22 次工具事件）。
      同一份"执行过程"两条出口只存了一条 —— 这是路径不对称，不是"失败轮本来就没过程"。

    ## 为什么参数是 `scope` 而不是五个形参
    本函数服务于**三个不同位置的 except**（CancelledError / GeneratorExit / Exception），
    它们与 `exec_*` 累加器之间存在"可能尚未执行到"的先后关系：
    异常可能发生在 `exec_tools = []` **之前**（如意图路由阶段），此时裸引用必然 NameError
    —— 而本函数是"保住用户已看到内容"的最后一环，**它自己绝不能成为新的失败点**
    （同文件 `_interim_exec_card` 注释里记着这个坑：闭包读未赋值变量把整轮打挂）。
    传 `locals()` 进来，缺键即 None，天然 fail-safe。

    ⚠️ 只在 `execute_stream` 内调用（需要同一作用域的 `locals()`）；
       `locals()` 在**嵌套函数**里只看得到自己的局部变量，别挪进闭包。
    """
    _g = scope.get
    _out = {}

    def _safe(fn, default=None):
        try:
            return fn()
        except Exception:              # noqa: BLE001
            return default

    _rs = _g("exec_reasoning")
    _out["reasoning"] = _safe(lambda: "".join(_rs or [])[:8000] or None)
    _nt = _g("exec_notices")
    _out["notices"] = _safe(lambda: (_nt or [])[:60] or None)
    _out["tools"] = _safe(lambda: _g("exec_tools") or None)
    _ag = _g("agent_def")
    _out["agent"] = _safe(lambda: _ag.name)
    _self = _g("self")
    _out["brief"] = _safe(lambda: getattr(_self, "_last_intent_brief", None) or None)
    _out["gates"] = _safe(lambda: _gates_safe())
    # ★ 2026-11-19 P1-1：中断固化也要保住历次 attempt（与成功路径同构）。
    #   此前只收 reasoning/notices/tools，attempts 只在终态落库点注入 ⇒
    #   流式中途断开/重启恢复的那条消息过程区没有历史尝试，用户以为只跑了一遍。
    #   `_ac_attempts` 与三个固化点同属 execute_stream 作用域，`locals()` 直接可见；
    #   异常发生在它初始化（第 5807 行）之前时 `_g` 返回 None ⇒ 天然 fail-safe。
    _ats = _g("_ac_attempts")
    if _ats:
        _out["attempts"] = _safe(lambda: list(_ats))
    if not any(_out.get(k) for k in _EXEC_MEAT_KEYS):
        return None                    # 全空 ⇒ 无快照，让固化的文案如实说"未能留存"
    return _out


def _best_partial(full_content, llm_content, orch_acc, streamed_acc) -> str:
    """中断时**该固化哪段**：返回"能最完整代表用户已看到内容"的那一份。

    ★ 2026-10-27（用户反馈「中途执行失败后之前输出的内容没有任何展示」）：
    判据不是"最新一轮写了什么"，而是**"用户屏幕上到底出现过什么"**。三个来源各有盲区：

    | 来源 | 覆盖 | 盲区 |
    |---|---|---|
    | `_full_content + llm_content` | 跨续跑轮的完整产出 | 续跑复位/补充指令重置时，**前一段**已流出的内容不在其中 |
    | `_orch_acc`（编排路径 token） | 编排流的逐字产出 | 直行路径为空 |
    | `_streamed_acc`（本轮所有 token） | **真的发给过用户的每一个字** | 含被重置掉的过程性叙述（但那正是用户看到的东西）|

    所以取**长度更大者**（而非固定优先级）：短的那个必然是被清空/被截断的记录，
    长的是更完整的现场。实测病灶（conv 9629 15:34:39「写入工程」轮）：前两源皆空
    （旧代码 llm_content 在流循环结束后才赋值 ⇒ 中途异常时为空），只有固化 0 条。
    """
    _norm = (((full_content + "\n\n" + llm_content) if full_content else llm_content)
             or "".join(orch_acc or [])
             or "")
    _streamed = (streamed_acc[0] if streamed_acc else "") or ""
    return _streamed if len(_streamed) > len(_norm) else _norm


def _write_op_detail(result_text: str) -> str:
    """从写操作回执里抽一句人可读摘要（供收尾提示）。

    ⚠️ 刻意**不抽业务字段**（dataId / status 等）：不同 MCP 后端的字段名不统一
    （`operationId` / `semanticStatus` / `status` …），硬抽字段名必然漏或错。
    ⇒ 只取**有界长度的原文片段**，让模型自己读出成功标识。
    """
    _t = str(result_text or "").strip()
    if not _t:
        return ""
    return (_t[:180] + "…") if len(_t) > 180 else _t


def _is_write_tool(pipe, name: str) -> bool:
    """判断一个工具是否是**写类**（含 MCP 工具）。

    - 本地工具：查 `tools.side_effect`（write / destructive）。
    - MCP 工具：**不在 tools 表** ⇒ `_tool_side_effect` 恒返回 "read" ⇒ 必须另行判定；
      用 `agent.mcp_tool_meta.mcp_write_group`（按工具名动词族识别，零硬编码）。
    """
    try:
        _se = pipe._tool_side_effect(name)
    except Exception:
        _se = "read"
    if _se in ("write", "destructive"):
        return True
    try:
        from agent.mcp_tool_meta import mcp_write_group
        return bool(mcp_write_group(name))
    except Exception:
        return False


class StreamMixin:
    """流式执行：编排流 SSE / 直接流式 execute_stream。"""

    def _stream_orchestrated_traced(self, user_input, conversation_id, branch, intent, agent_def,
                                    hil_level, kb_tags, attachments, slots, user, provider_id,
                                    team_forced: bool = False, stage_hint=None,
                                    resume_run_id: int = 0, team_def: dict | None = None) -> iter:
        """观测性 trace 包装层（2026-10-20，Task #43；与 _stream_orchestrated_flow 同签名）。

        为什么包一层而不把 flush 写进 body：body 有**三类出口**（正常 done /
        非法计划早退 / 异常上抛）且内部 20+ 处 yield —— 逐个补 finally 必然漏。
        wrapper 用 `yield from` + finally 把「span 落库」收敛成**一处**，
        且对三个调用点只是换个方法名。

        ⚠️ body 的方法名**不能改**（必须留在 `_stream_orchestrated_flow`）：
        三个门禁按名做 AST/源码断言 —— verify_orch_run_id_scope 的 C1 要求
        `run_id` 的局部赋值在其函数体内；verify_orch_reliability /
        verify_multiturn_context 对它做 src_of + 变异孪生驱动。改名 = 一次
        打破三道门禁（实测过它们的判据后才选此结构）。

        span 生命周期：body 内开/关（内存收集器）→ 本层流尾 flush（独立连接、
        一次事务）。flush 失败只丢观测数据，绝不影响用户拿结果（观测旁路铁律）；
        开关 orch_span.enabled=False 时全链路零开销。
        """
        from services.orch_span import SpanCollector
        _spans = SpanCollector()
        try:
            yield from self._stream_orchestrated_flow(
                user_input, conversation_id, branch, intent, agent_def,
                hil_level, kb_tags, attachments, slots, user, provider_id,
                team_forced=team_forced, stage_hint=stage_hint,
                resume_run_id=resume_run_id, team_def=team_def, _spans=_spans)
        finally:
            try:
                from database import get_db as _span_gdb
                _sc = _span_gdb()
                try:
                    _spans.flush(_sc)
                    _sc.commit()
                finally:
                    _sc.close()
            except Exception:
                pass

    def _stream_orchestrated_flow(self, user_input, conversation_id, branch, intent, agent_def,
                                  hil_level, kb_tags, attachments, slots, user, provider_id,
                                  team_forced: bool = False, stage_hint=None,
                                  resume_run_id: int = 0, team_def: dict | None = None,
                                  _spans=None) -> iter:
        """P0-1 真流式编排：计划生成 → 子任务逐个串行流式执行（实时推送思考/工具/文本增量）
        → LLM 汇总 → 落库 → done。

        解决"编排 53s 无事件一次性输出"问题：每个子任务执行时实时转发其 token/reasoning/tool 事件，
        前端可看到完整工程执行过程（需求分析 Agent → 方案设计 Agent → …逐个进行）。
        team_forced: 团队模式——主 Agent（团队负责人）负责意图识别/任务拆分/计划制定/任务分派/内容整合输出，
        planner prompt 注入团队负责人职责视角。
        stage_hint: P0-4（2026-09-24）——多阶段意图序列（`IntentRouter.detect_multi`）。非空时作为
        **高优先阶段序约束**注入 planner prompt，使 plan 顺序贴合用户表述；此前该信号仅发 SSE 供展示
        （识别出 ['requirement_analysis','design'] 却不驱动任何决策）。
        2026-09-25：元素形式为 `"{意图}（{该阶段原句}）"` —— 带上原句后 planner 才知道每阶段
        具体做什么（只给意图名会丢失对象/范围）。
        resume_run_id: P0-2 持久执行（2026-10-03）——非 0 时**从既有检查点恢复**而非重新规划：
          计划不再问 LLM（避免第二次模型调用给出不同拆分）、既有 `agent_tasks` 里
          已 `done` 的任务直接复用结果，只补跑没做完的（幂等，防重复写实体）。
          与 LangGraph checkpointer 同语义：同一张图 + 恢复的状态，而非"再跑一次"。
        team_def: C2（2026-10-07）—— 完整团队定义。team_forced 时把主 Agent system_prompt
          （拆解规则 + 八视图依赖顺序）与成员名册（capabilities + 触发词）注入 planner prompt。
          此前只注入「可用 Agent 池」的意图名，8 个「XX视图生成」近义成员无法区分。
        _spans: Task #43（2026-10-20）观测性 trace 的内存 span 收集器 —— 由
          `_stream_orchestrated_traced` 包装层创建、并在流尾负责 flush；本方法只负责
          开/关。**None 时全部插桩退化为 no-op**（门禁孪生驱动/直调本方法的路径
          不受影响；这也是插桩全部写成 `if _spans` 守卫的原因）。
        """
        from llm import llm_client
        from services.task_queue import TaskQueue
        # ★ 2026-11-10（可中断）：中断探针的两个纯函数。
        #   刻意只导入**函数**而不是模块别名：`models.py` 那条 G0 静态哨兵会把
        #   `try: import X as _y / except: _y = None` 判成"模块别名被遮蔽"
        #   （那是 ws 变 UnboundLocalError 的经典形态），导入函数则无此歧义。
        from agent.orch_interrupt import (stop_requested as _int_stop,
                                          latest_instruction as _int_ins)
        from agent import AgentPipeline as _AP
        from database import db_conn, get_db
        import time as _t
        t0 = _t.time()
        # P0-7（2026-09-30）：run_id 此前直接用 conversation_id，`clear_run` 于是每轮把**上一轮计划
        # 整批删掉**（实测会话 514：run=514 的 5 行被新一轮 6 行覆盖）→ 计划无历史、不可审计。
        # 现改为独立的编排批次号（下面落计划时就地分配），归属会话记在 agent_tasks.conversation_id。
        run_id = 0
        # Task #43（2026-10-20）观测性 trace：span 内存 id（0=未开/收集器关闭）。
        # 在函数顶部初始化 ⇒ 任何提前出口（含降级直行）引用都不会 NameError。
        _run_sid = 0
        _plan_sid = 0
        reflection_meta = None   # P0-1（T3）：反思闭环评审轨迹（降级分支默认 None）
        # ★ 2026-11-10（可中断）：必须在**函数顶部**初始化。
        #   收尾段（聚合状态降级、终态选择、交付正文标注）无条件读它，
        #   而"计划为空 ⇒ 单 Agent 直行"那条分支根本不进编排主循环 ——
        #   只在循环前赋值就会在降级路径上抛 NameError（本仓已因同类问题
        #   `_gate_gaps` 崩过一整轮，见下方 2026-11-04 的注释）。
        _interrupt_hit = False
        goal = user_input or "执行该团队任务并汇总结果"
        # Task 10：汇总消费结构化摘要——编排三态（full/partial/failed），降级/单 Agent 直行恒 full
        _agg_status = "full"
        # P1-2：run 级预算（函数级默认值，降级/单 Agent 直行分支同样可用，供 done 事件 run_budget）
        _max_tasks = getattr(self, "_ORCH_MAX_TASKS", 6)
        run_token_budget = getattr(self, "_orch_token_budget", getattr(self, "_ORCH_TOKEN_BUDGET", 200000))
        run_tokens = 0
        budget_hit = False
        executed_count = 0
        # 1) 规划提示
        # 2026-09-23：此处原有写死的「知识库检索 done/retrieved=False」阶段事件。它无条件出现、
        # 与真实检索无关（编排模式下子任务的 stage 事件不外传，见子任务事件转发只收
        # token/reasoning/tool/done），会让用户看到一个从未真正执行过的「知识库检索·未引用」环节。
        # 现不再预发该阶段：检索真实性由各子任务按其 Agent 的 kb_required 决定。
        yield {"type": "stage", "name": _gen_stage_name(intent, agent_def), "status": "run"}
        yield {"type": "progress", "kind": "progress",
               "delta": "（自动编排）检测到多 Agent 协作需求，正在规划子任务…"}
        conn = get_db()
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
        # Task 5：编排候选池动态化——discover 动态池（带各 Agent 专长描述）替换旧固定 _ORCH_AGENTS
        # 委派候选收敛（主/子 Agent 团队）：主 Agent 编排时仅团队成员 + 自身可被委派
        pool_lines = self._orch_pool_desc_lines(conn)
        team_members = self._team_member_intents(agent_def)
        if team_members:
            _self_intent = getattr(agent_def, "intent_name", None) or agent_def.name
            allowed = set(team_members) | {_self_intent}
            pool_lines = [l for l in pool_lines
                          if l[2:].split(":")[0].strip() in allowed]
        # ★ 2026-10-13（B1-4）：补齐 `expected_output` / `tools` / `skills` 三个字段。
        #   背景（对标取证）：实测 `agent_tasks.expected_output` **222 行里只有 1 行有值（0.5%）**，
        #   而 DDL 有列、`create_plan` 会落库、`build_subtask_context` 会把它作为
        #   「期望产出」注入子任务 prompt —— **整条消费链都在，只缺 planner 让 LLM 产出它**。
        #   根因不是漏落库，是**主路径的 plan_prompt 只列了 5 个字段**，
        #   而非流式的 `workflows/planner.py:227-240` 列了 8 个 ⇒ 两套 prompt 漂移。
        #   主路径是前端唯一入口（`routers/conversations.py::chat_stream`），
        #   所以 99.5% 的任务实际没有完成标准。
        #   ⚠️ 字段顺序与措辞对齐非流式版，避免两套语义再漂。
        plan_prompt = (
            "你是任务规划器。把目标分解为可并行/串行执行的子任务清单，只输出 JSON：\n"
            '{"tasks": [{"key": "t1", "title": "子任务描述", "agent": "Agent 名",'
            ' "deps": ["前置任务key列表，无则[]"], "task_type": "agent",'
            ' "context": "该任务必需的上下文/输入引用(精简事实，可空)",'
            ' "expected_output": "该子任务的完成标准（可验证的交付物描述，50字内）",'
            ' "config": {"required": true},'
            ' "tools": ["允许的工具白名单(可空，空=继承该 Agent 默认绑定)"],'
            ' "skills": ["指定技能(可空)"]}]}\n'
            f"可用 Agent 池：\n" + "\n".join(pool_lines) + "\n"
            # ★ 2026-10-29（P0-1 配套，两处 prompt 同改）：**禁止自创 Agent 名**。
            #   实测 24% 的 agent_tasks 指向解析不到的名字（已停用的旧名、被改名的旧名、
            #   planner 凭印象编出的中文名）。此前 prompt 只给池、无硬约束；而下游
            #   `registry.get()` 对未知名字是**静默回落**（通用问答Agent，无工具）
            #   ⇒ 任务"跑完"但什么都没做。这里把约束显式化。
            #   ⚠️ 与团队模式那处 prompt 逐字一致，避免两套措辞再漂（本仓已有先例）。
            "⚠️ agent 字段**必须从上面「可用 Agent 池」里原样复制**（区分大小写，不要翻译成中文，"
            "不要使用你记忆里的旧名字）。池中没有合适的就**留空字符串**（系统会自动选），"
            "**严禁自创或拼写近似的名字** —— 无法解析的名字会让整个计划被拒。\n"
            "task_type 可选 agent（走 Agent 完整管线）或 react（多步思考-工具求解）或 llm（纯生成）。\n"
            f"{skill_pool_txt}"
            f"要求：任务数 1~{self._ORCH_MAX_TASKS} 个；每个任务只交付一个明确成果；"
            "有依赖关系的用 deps 表达；context 只写该任务必需的事实与输入引用（上下文隔离，避免膨胀）；"
            "**每个任务都要写 expected_output**（下游据此把完成标准注入子任务，缺失即失去验收依据）；"
            "config.required 标注该任务产出是否为达成目标所必需（true=必需，false=可选/增强，"
            "required 全完成即可提前收敛收尾）；"
            "不要输出其他文字。\n"
            f"目标：{goal}"
        )
        if team_forced:
            # 团队模式：主 Agent（团队负责人）统一调度视角——意图识别 → 拆解 → 计划 → 分派 → 汇总
            # C2（2026-10-07）：拆解规则取 team_def.system_prompt **全文**。
            # 此前是 `agent_def.system_prompt[:300]` —— 主 Agent 的 prompt 补齐后长1354B，
            # 300 字截断恰好切在「拆解规则」中间（规则 1-2 保留、3-6 与输出格式全丢），
            # 而规则 3（生成≠校验）、5（不虚构能力）正是编排最需要的那几条。
            # 仍保留 8000B 上限防御异常超长 prompt（2026-10-27 截断清单 P2-C2：4000 → 8000；
            #   真库最大 agents.system_prompt = 7,981 字符 ⇒ 8000 对现有资产实际不裁）。
            _lead_sp = ((team_def or {}).get("system_prompt") or agent_def.system_prompt or "").strip()[:8000]
            # 成员名册（capabilities + 触发词）——近义成员（结构视图 vs 需求视图）的唯一区分依据
            _team_roster = ""
            if team_def:
                try:
                    from agent import team_router as _tr
                    _team_roster = _tr.roster_block(team_def)
                except Exception:
                    _team_roster = ""
            plan_prompt = (
                "你是主 Agent 团队负责人（" + (agent_def.name or intent) + "）。\n"
                "你的完整职责链路：\n"
                "① 意图识别：先判断用户任务的真实意图与目标，不要机械复述用户原文；\n"
                "② 任务拆分与计划制定：把目标拆解为清晰子任务并制定执行计划；\n"
                "③ 任务分派：把子任务分派给可用 Agent 池中的成员执行（可并行/串行，用 deps 表达依赖）；\n"
                "④ 内容整合输出：所有子任务完成后，汇总校验成员交付物，输出结构完整、结论清晰的最终答复。\n"
                + (f"你的团队定位：{_lead_sp}\n" if _lead_sp else "") +
                "现在开始：只输出 JSON 计划，格式如下：\n"
                # ★ 2026-11-09（P0-1 字段对齐）：团队模式模板补 `expected_output` / `tools` / `skills`。
                #   背景（实测）：团队模式 run 990209~990216 连续 8 个 run 的
                #   `agent_tasks.expected_output` **全为 0%**，而同期普通编排 run 990207/990208
                #   是 100% —— 差异**只**来自这里少列了 3 个字段：`create_plan` 直接读顶层
                #   `expected_output` 落库，prompt 不产出 ⇒ 库里必空 ⇒ 子任务无验收依据。
                #   这是第三次同族漂移（`stream.py:352` 注释已记录前两次），
                #   本处与主路径（本文件 363-384）、非流式（`workflows/planner.py:485-495`）
                #   必须**字段集合恒等**；判据见 `tools/verify/verify_plan_prompt_parity.py`。
                '{"tasks": [{"key": "t1", "title": "子任务描述", "agent": "Agent 名",'
                ' "deps": ["前置任务key列表，无则[]"], "task_type": "agent",'
                ' "context": "该任务必需的上下文/输入引用(精简事实，可空)",'
                ' "expected_output": "该子任务的完成标准（可验证的交付物描述，50字内）",'
                ' "config": {"required": true},'
                ' "tools": ["允许的工具白名单(可空，空=继承该 Agent 默认绑定)"],'
                ' "skills": ["指定技能(可空)"]}]}\n'
                f"可用 Agent 池：\n" + "\n".join(pool_lines) + "\n"
                + ((f"团队成员名册（agent 字段必须**逐字取自**下列 name）：\n{_team_roster}\n")
                   if _team_roster else "") +
                "task_type 可选 agent / react / llm。\n"
                "⚠️ agent 字段**必须从上面「可用 Agent 池」里原样复制**（区分大小写，不要翻译成中文，"
                "不要使用你记忆里的旧名字）。池中没有合适的就**留空字符串**（系统会自动选），"
                "**严禁自创或拼写近似的名字** —— 无法解析的名字会让整个计划被拒。\n"
                f"要求：任务数 1~{self._ORCH_MAX_TASKS} 个；每个任务只交付一个明确成果；"
                "有依赖关系的用 deps 表达；context 只写该任务必需的事实与输入引用（上下文隔离，避免膨胀）；"
                "**每个任务都要写 expected_output**（下游据此把完成标准注入子任务，缺失即失去验收依据）；"
                "config.required 标注该任务产出是否为达成目标所必需（true=必需，false=可选/增强，"
                "required 全完成即可提前收敛收尾）；"
                "不要输出其他文字。\n"
                f"目标：{goal}"
            )
        # P0-4（2026-09-24）：multi_intent 从「仅展示」升级为「驱动计划」——
        # 用户的多阶段表述（如「先做需求分析，再输出 SysML 视图」）此前只发 SSE 事件供前端展示，
        # 对 plan 生成零影响（实测：识别出 ['requirement_analysis','design'] 却仍由 planner 自由发挥）。
        # 现把阶段序列作为**高优先阶段序约束**注入 → plan 的任务顺序与 deps 与之对齐（同阶段可并行）。
        # 注意：在构造完 plan_prompt 之后追加，不进 f-string 内部（避免与 JSON 示例花括号冲突）。
        # P0-6（2026-09-30）：会话既有产物摘要 —— 让 planner 知道"这个会话已经有什么"。
        # 实测（会话 514 第 2 轮，tmp/mt_ctx/probe_planner_digest_ab.py）：
        #   无摘要 → 「梳理现有需求数据模型…差距分析」（从零盘点，事实词命中 1 = 只有"参与者"）；
        #   补摘要 → 「在既有 SysML 需求模型 v0.1 上补充参与者信息需求定义」
        #            （context 引用 IRRequirement/ir1~ir4/需求图，事实词命中 9）。
        # 无产物会话 digest 为 "" → 此处完全不加段落（提示词逐字节不变）。追加而非插进
        # plan_prompt 的 f-string 内部：摘要可能含 { }，与 JSON 示例花括号无冲突但可读性更差。
        _digest = ""
        try:
            from agent.session_artifacts import build_digest
            _digest = build_digest(conn, conversation_id)
        except Exception:
            _digest = ""
        # ★★ 2026-11-19 P0-A：父会话**用户**原文（见 planner.build_subtask_context 的说明）。
        #   只取 user 角色；`load_parent_user_msgs` 内部已排除"最新一条=本轮输入"
        #   （本轮输入走 goal/query，重复注入只会让子任务误以为是另一条需求）。
        _parent_user_msgs = []
        try:
            from agent.session_artifacts import load_parent_user_msgs
            _parent_user_msgs = load_parent_user_msgs(conn, conversation_id)
        except Exception:
            _parent_user_msgs = []
        # ★ 2026-11-19（写入范围三态）：与非流式 `workflows/planner.py` **同口径**，
        #   判定唯一出处是 `core/write_scope.scan_write_intent`（别在两处各写一份 ——
        #   本仓「同一语义两处各写一份判定必然错位」的教训已经发生过多次）。
        #   真机依据：conv 999999905 用户只要文本，却规划出「查工程三元组」的任务
        #   ⇒ MCP 502 ⇒ 另一个子任务 ask_user 打断整轮，用户要的提示词全程没拿到。
        try:
            from core.write_scope import scan_write_intent as _swi
            _wr = _swi(user_input)
        except Exception:
            _wr = {"verdict": "unknown", "reason": "scan_error"}
        self._wr_verdict = str(_wr.get("verdict") or "unknown")
        if self._wr_verdict == "yes":
            plan_prompt += (
                "\n★ 本轮用户**明确要求写入平台**（识别到「%s」）：涉及写入的任务要写明"
                "目标工程/分支与写入对象，expected_output 写清「确认单里要看到什么」；"
                "写入会被暂存到人工确认，不要当成已生效。" % str(_wr.get("reason") or ""))
        elif self._wr_verdict == "no":
            plan_prompt += (
                "\n★ 本轮用户**明确不需要写入平台**：禁止规划任何写入/导入/同步/落库类任务，"
                "也不要派给「读写」类 Agent；平台侧一律只读，取不到数据不得中断。" )
        else:
            plan_prompt += (
                "\n★ 本轮用户**没有说明**是否要写入平台 ⇒ **默认只读**：不要为了「取基线/拿坐标」"
                "去规划查询工程三元组、包树、模型元素这类前置任务；用户要什么就交什么文本。"
                "（若确实必须写入，把该任务 title 直接写成「写入 …」让它显式可见。）")
        if _digest:
            plan_prompt += (
                "\n" + _digest + "\n"
                "若「本会话既有产物」非空且与本目标相关：任务必须**在既有产物上做增量** —— "
                "title 写明增量的对象（如「在既有需求模型 v0.1 上补充参与者」），"
                "context 写清引用哪个既有版本/元素；禁止规划「从零分析/重新建立」类任务。\n")
        if stage_hint:
            plan_prompt += (
                "\n★ 用户明确要求按以下**阶段顺序**执行，请让 plan 的任务顺序与 deps 与该序列对齐"
                "（同一阶段的任务可并行；某阶段在本目标下确实无意义可跳过，但不得乱序）："
                + " → ".join(str(x) for x in stage_hint)
            )
        plan = []
        # ★ 2026-10-20（Task #43 观测性 trace）：plan span —— 覆盖「检查点恢复 /
        #   planner 调用 / 负载感知分派」整段。在恢复分支**之前**开：两条路径
        #   （resume 复用计划 vs 新规划）走同一 span，source 在 meta 里区分。
        _plan_sid = _spans.open("plan", "任务规划") if _spans else 0
        # ── P0-2 持久执行：恢复分支（resume_run_id 非 0 时**不调用 planner**）─────────────
        # 为什么必须绕开 planner：resume 的核心是"按原计划继续"。若再问一次 LLM，
        # 得到的拆分几乎必然不同（temperature + 会话摘要已变），于是旧 run 里已 done 的
        # 任务与新 plan 对不上 —— 复用结果的前提（task_key 一致）直接失效。
        _resume_ck = None
        if resume_run_id:
            try:
                from agent.orch_checkpoint import load as _ck_load
                _resume_ck = _ck_load(conn, int(resume_run_id))
            except Exception:
                _resume_ck = None
            if _resume_ck:
                # 用检查点里记录的坐标系覆盖入参：确保这一轮写的是**同一个分支**、
                # 调的是**同一个 provider**（半程换模型会让前半轮的交付物风格/口径断裂）
                branch = _resume_ck.get("branch") or branch
                try:
                    _rp = int(_resume_ck.get("provider_id") or 0)
                    if _rp > 0:
                        provider_id = _rp
                except Exception:
                    pass
                if not (user_input or "").strip() and (_resume_ck.get("user_input") or ""):
                    user_input = _resume_ck["user_input"]
                    goal = user_input
                # 把检查点里保真的原始计划作为 truthy 的 plan，使流程走"已有计划"分支；
                # 下方 step 3 见 _resume_ck 即跳过 create_plan（任务行已在库里）
                plan = list(_resume_ck.get("plan") or [])
                yield {"type": "stage", "name": "检查点恢复", "status": "done"}
                yield {"type": "progress", "kind": "progress",
                       "delta": "（断点续跑）已从检查点恢复编排批次 #%s，复用已完成子任务，"
                                "仅补跑未完成部分…" % resume_run_id}
        if _resume_ck and not plan:
            # 检查点存在但计划为空（异常数据）：退回常规规划，不让用户卡在空计划
            _resume_ck = None
        if not _resume_ck:
            try:
                resp = llm_client.chat([{"role": "user", "content": plan_prompt}], provider_id=provider_id, _intent="planner")
                raw = ((resp.get("choices") or [{}])[0].get("message", {}) or {}).get("content", "")
                data = _AP._parse_json_block(raw) if raw else None
                plan = [t for t in ((data or {}).get("tasks") or []) if isinstance(t, dict) and t.get("key")]
            except Exception:
                plan = []
            # ★ 2026-11-18（G08 事故）：用户点名的交付物（报告/建议/评分/对照表…）
            #   对应的任务**不得**被 planner 误标为可选后遭 early_stop 取消。
            #   只加严 required，不替 early_stop 做决策；留痕进 config.required_reason。
            if plan:
                try:
                    from services.replan_health import protect_explicit_required as _per
                    _locked = _per(plan, goal)
                    if _locked:
                        import logging as _lgp2e
                        _lgp2e.getLogger("mbse.planner").warning(
                            "计划护栏：%d 个用户点名交付物任务已强制 required：%s",
                            len(_locked), ",".join(_locked[:8]))
                except Exception:
                    pass

        # ★ 2026-10-13（B1-7）：**负载感知分派** —— planner LLM 选好 Agent 名之后，
        #   用确定性打分器补做两件事：
        #     ① 打分**留痕**（assign_score / load_snapshot 落库）—— 此前这两列 0/222 有值，
        #        导致"这次为什么派给它"**无法回答**（文章工程要点③要的正是这个）；
        #     ② **只在候选能力等价时**按负载做择一 —— planner 已经做了语义选择，
        #        确定性打分器不该推翻它（实测若强行改派，准确率反而低于 planner）。
        #   ⚠️ 只改派的条件极严：**多个候选的专长匹配度并列最高**（差值 < 1e-9）。
        #      不满足 ⇒ 保留 planner 的选择，仅记录分数。
        #   ⚠️ 权重与匹配口径的标定实测见 `services/assignment.py` 模块 docstring
        #      （含"原词表只覆盖 12% 真实词条"与"bigram 降级 embedding 无区分度"两条证据）。
        #   开关 `agent_assignment.enabled` 关闭 ⇒ 完全退回改动前行为（不计算、不改派）。
        try:
            from core.config import get as _cfg_aa
            _aa_on = bool(_cfg_aa("agent_assignment", "enabled", True))
        except Exception:
            _aa_on = True
        if _aa_on and plan:
            try:
                from services.assignment_integration import _assign_load_aware
                plan = _assign_load_aware(plan)
            except Exception:
                # 分派增强失败**不得影响编排**（它只是择优与留痕，不是门禁）
                pass
        # plan span 收口（幂等：非法计划早退路径的 error 收口先到则以那次为准）。
        # status 语义 = 步骤是否正常完成：拿到非空计划 ok，空计划 error（规划失败）。
        if _spans and _plan_sid:
            _spans.close(_plan_sid, "ok" if plan else "error",
                         {"source": "checkpoint" if _resume_ck else "planner",
                          "tasks": len(plan)})

        # 2) 降级：计划失败 → 单 Agent 流式直行
        # ★ 2026-11-04：两个审计字段必须在**分支之前**初始化 —— 降级分支（plan 为空 ⇒ 单 Agent
        #   直行）不经过建计划段；只在 else 里初始化会让卡片组装 UnboundLocalError
        #   （与 `_gate_gaps` 同一类地雷：变量只在某条分支赋值）。
        _plan_guard_info = None
        _replan_events: list = []
        if not plan:
            direct = "requirement_analysis"
            try:
                sub = type(self)()  # 拆包后避免循环导入：type(self)==AgentPipeline
                sub._load_db_agents(user)
                _sub = sub.execute_stream(goal, 0, branch, provider_id, attachments or [],
                                          forced_intent=direct, user=user, dry_run=True,
                                          session_conv_id=conversation_id)
                _sub_content = ""
                for ev in _sub:
                    _et = ev.get("type")
                    if _et == "token":
                        _sub_content += ev.get("delta") or ""
                        yield ev
                    elif _et in ("reasoning", "progress"):
                        # #10 拆型：系统进度提示独立为 progress 事件，透传规则与原 reasoning 相同
                        yield ev
                    elif _et == "tool":
                        ev = dict(ev); ev["name"] = f"t1:{ev.get('name','')}"
                        yield ev
                    elif _et == "done":
                        if not _sub_content:
                            _sub_content = ((ev.get("data") or {}).get("content") or "")
                orch_content = _sub_content or "（编排降级：单 Agent 直行完成）"
                degraded = True
                orch_tasks = []
                subtasks = []
                done_items = []   # 降级直行：无子任务交付物（供下方 _ensure_sysml_blocks 引用）
                saved_flow_id = None
            except Exception as e:
                orch_content = f"编排执行失败: {str(e)[:150]}"
                degraded = True
                orch_tasks = []
                subtasks = []
                done_items = []
                saved_flow_id = None
        else:
            # 3) 落计划 + 串行执行（子任务逐个流式）
            degraded = False
            try:
                if _resume_ck:
                    # P0-2 resume：**不重建计划**。任务行（含已 done 的结果）已在库里，
                    # 直接沿用原批次号；此时 `ready_tasks` 只会挑出未完成任务 → 天然幂等。
                    run_id = int(resume_run_id)
                    # ★ Task #43：run span（根）—— run_id 落定后才能开（span 按批次号归档）。
                    if _spans:
                        _spans.bind(run_id, int(conversation_id or 0))
                        _run_sid = _spans.open("run", "run #%d" % run_id,
                                               meta={"resume": True})
                    try:
                        from agent.orch_checkpoint import touch as _ck_touch, bump_attempt as _ck_bump
                        _ck_bump(conn, run_id)
                        _ck_touch(conn, run_id, "executing")
                    except Exception:
                        pass
                else:
                    # P0-7：分配独立批次号（新号无残留，故不再 clear_run —— 那正是覆盖历史的原因）
                    run_id = TaskQueue.new_run_id(conn)
                    # ★ Task #43：run span（根）—— 新批次在此开根 span，其余五类
                    #   （plan/task/summary/reflection/views）全部挂在它下面。
                    if _spans:
                        _spans.bind(run_id, int(conversation_id or 0))
                        _run_sid = _spans.open("run", "run #%d" % run_id)
                    # ★ 2026-10-13（B1-8）：落计划前检依赖环。
                    #   `create_plan(strict=True)` 会对非法图抛 ValueError（环 / 自环 / 空 key / 重复 key）。
                    #   此处**不吞异常**：非法计划继续往下跑就是"静默全阻塞"（ready_tasks 恒空 →
                    #   主循环 break → 界面上什么都没发生），那正是本条要修的病。
                    #   但也不让它裸抛给用户看栈——落一条 blocked 任务行，让这次编排
                    #   **明确终止且可在库里查到原因**（status=blocked + error），而不是静默消失。
                    #   降级路径与门禁脚本可用 strict=False 显式取旧行为。
                    try:
                        # ── 计划**语义**校验（2026-11-04，与 `_planner_core` 同一校验器）──
                        #   ⚠️ 此前本校验只接在非流式 `_planner_core`，而**流式主路径不走它**
                        #   （`_stream_orchestrated_flow` 自己建计划）—— 于是"一处接线覆盖四路"
                        #   是假的：真实用户的 SSE 会话从未校验过阶段序/完备性。
                        #   本段补齐：默认 mode=warn 只让违规**可见**（progress 事件 + 日志）；
                        #   mode=block 时抛 ValueError，走下方既有"非法计划早退"通道
                        #   （落 blocked 行 + span 收口，不静默）。
                        try:
                            from core.plan_guard import (
                                load_pipeline_config as _load_pg,
                                mentioned_from_stage_hint as _mentioned_pg,
                                render_violations as _render_pg,
                                validate_pipeline_plan as _validate_pg,
                            )
                            from services.task_queue import resolve_agent_name as _resolve_pg
                            _pgcfg = _load_pg(conn)
                            _pg = _validate_pg(
                                plan,
                                stage_order=_pgcfg.get("stage_order"),
                                required_stages=_pgcfg.get("required_stages"),
                                mentioned_stages=_mentioned_pg(stage_hint),
                                resolve=lambda _n: _resolve_pg(conn, _n),
                                mode=_pgcfg.get("mode"),
                            )
                            _plan_guard_info = _pg      # ★ 进 card_data（前端/审计可见）
                            if _pg.get("violations"):
                                _pgmsg = _render_pg(_pg["violations"])
                                import logging as _lgpg
                                _lgpg.getLogger("mbse.planner").warning(
                                    "计划语义校验发现 %d 项问题（mode=%s）：%s",
                                    len(_pg["violations"]), _pg.get("mode"), _pgmsg)
                                yield {"type": "progress", "kind": "progress",
                                       "delta": "（计划校验）%s" % _pgmsg[:300]}
                            if _pg.get("blocked"):
                                _pgerrs = [v for v in _pg.get("violations") or []
                                           if v.get("severity") == "error"]
                                raise ValueError("计划语义校验未通过（mode=block）："
                                                 + _render_pg(_pgerrs))
                        except ValueError:
                            raise            # block 档要真的终止（交给下方 except 收口）
                        except Exception as _pge:
                            # 兜底必须留痕：校验器自身崩了，不能变成"静默无问题"
                            import logging as _lgpg2
                            _lgpg2.getLogger("mbse.planner").warning(
                                "计划语义校验异常（已跳过，不影响执行）：%s", str(_pge)[:200])
                        TaskQueue.create_plan(conn, run_id, plan, assigned_by="session",
                                              conversation_id=int(conversation_id or 0))
                    except ValueError as _vde:
                        try:
                            conn.execute(
                                "INSERT INTO agent_tasks (run_id, task_key, title, agent_id, task_type,"
                                " config, deps, status, assigned_by, seq, error, conversation_id)"
                                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                                (run_id, "_plan_invalid", "计划依赖图非法", "", "agent",
                                 "{}", "[]", "blocked", "session", 0, str(_vde)[:500],
                                 int(conversation_id or 0)))
                            conn.commit()
                        except Exception:
                            pass
                        # ★ Task #43：非法计划早退 —— plan/run 两个 span 以 error 收口
                        #   （不依赖 flush 的未闭合兜底：那条路径 status 虽也是 error，
                        #    但带不上具体原因，排障时"为什么错"仍要翻事件流）。
                        if _spans:
                            if _plan_sid:
                                _spans.close(_plan_sid, "error", {"reason": "plan_invalid"})
                            if _run_sid:
                                _spans.close(_run_sid, "error", {"reason": "plan_invalid"})
                        yield {"type": "stage", "name": _gen_stage_name(intent, agent_def), "status": "done"}
                        yield {"type": "error",
                               "data": "计划依赖图存在环或结构非法，本次编排已中止：%s" % _vde}
                        return
                    # P0-2 持久执行：落检查点 —— 崩溃后据此重进这张图（写失败静默，旁路不阻断编排）
                    try:
                        from agent.orch_checkpoint import save as _ck_save
                        _ck_save(conn, run_id, conversation_id=int(conversation_id or 0),
                                 phase="planned", user_input=user_input or goal or "",
                                 intent=str(intent or ""), branch=str(branch or ""),
                                 provider_id=int(provider_id or 0),
                                 skill_name=str(getattr(self, "_ck_skill", "") or ""),
                                 team=str(getattr(self, "_ck_team", "") or ""), plan=plan)
                    except Exception:
                        pass
                # P0-c：编排 run 号纳入链路上下文 —— 本 run 内所有子任务的 LLM 调用可聚合
                try:
                    from core.audit import bind_trace
                    bind_trace(run_id=int(run_id or 0))
                except Exception:
                    pass
            except Exception:
                pass
            done_items, orch_tasks = [], []
            subtasks = []   # P0-2：子任务轨迹（实时事件 + card_data.exec 持久化）
            guard = 0
            # ★ P4：提前收敛标记（汇总段据此显式标注"主动放弃"≠ partial；
            #   初值 False ⇒ 默认路径逐字不变）。
            _early_stopped = False
            _es_cancel_keys = []
            # ★ P4：M4 巡检停手标记（S9 语义：预计耗时超时间预算 ⇒ 停，不重画）。
            _m4_stopped = False
            # ── Task 7：执行层并发与可靠性（per-agent 信号量 / 子任务超时 / 自动重试 / run 预算护栏）──
            import threading as _th
            from concurrent.futures import ThreadPoolExecutor as _TPE, as_completed as _ac, wait as _wait
            def _submit_with_ctx(pool, fn, *args):
                """P0-c：ThreadPoolExecutor.submit 不会继承 ContextVar —— 显式 copy_context，
                否则子任务线程里发生的 LLM 调用会丢掉 conversation_id/run_id/trace_id 归属。

                ★ 2026-11-03：实现收口到 `core.audit.submit_with_ctx`。
                本文件曾**只定义不使用**（主路径用了、补跑路径用裸 `pool.submit`）
                ⇒ 真库 75 条 usage 的 conv/run 归零。现在统一委托，避免两份实现漂移。
                """
                from core.audit import submit_with_ctx as _swc
                return _swc(pool, fn, *args)
            # ★ 2026-12-03：并行上限改为**可配置**（`agent.orch_max_workers`），
            #   默认仍是 3 —— **刻意不放宽**。
            #   为什么不能凭"调大并发就更快"直接调大：
            #   执行线程里除了 LLM/工具 I/O，还会写 `agent_tasks`（状态/结果/心跳）。
            #   SQLite 是**单写者**，`orch_timeout.py` 的 `_CANCEL_LOCK_WAIT_S=2.0`
            #   就是被这件事逼出来的（主线程持写事务时，独立连接拿锁要等到
            #   busy_timeout 耗尽）。实测每个 run 平均 3.67 个任务（181 run / 665 任务），
            #   在当前任务规模下 3 已经接近串行，再调大只会让多个线程抢同一把写锁。
            #   ⇒ 放量前必须先做「并行执行 + 串行落库」（DB 写收敛到单写者），
            #     否则调大只是把等待从 CPU 挪到锁上。此项留作后续架构改造的前置条件。
            try:
                from core import config as _wcfg
                _max_workers = max(1, min(12, int(
                    _wcfg.get("agent", "orch_max_workers", 3) or 3)))
            except Exception:
                _max_workers = getattr(self, "_ORCH_MAX_WORKERS", 3)
            _timeout = getattr(self, "_ORCH_SUBTASK_TIMEOUT", 120)      # 子任务 wall-clock 超时（秒，旧口径）
            # P0-7：超时判据改为「停滞为主 + 硬上限兜底」，两者均接 config（现场可调，不必改代码）
            try:
                from core import config as _ocfg
                _idle_timeout = int(_ocfg.get("delegation", "subtask_idle_timeout_s", 150) or 150)
                _hard_timeout = int(_ocfg.get("delegation", "subtask_timeout_s", _timeout) or _timeout)
            except Exception:
                _idle_timeout, _hard_timeout = 150, int(_timeout or 120)
            _max_retries = getattr(self, "_ORCH_MAX_RETRIES", 1)        # 自动重试次数上限
            _backoff = getattr(self, "_ORCH_RETRY_BACKOFF", 1)          # 重试退避基数（秒）
            # ★ P1 replanning（2026-10-21，v2 §7 P1）：T1 补跑开关 + 每 key 补跑记账。
            #   `_t1_retried` 是**进程内**集合（防"补跑→再失败→再补跑"）：
            #   resume 语义下 failed 是终态、不再派发，进程重启后无需跨进程持久
            #   （与无进展检测同口径：谱系级判定活在单次编排内）。
            #   读取失败按默认 True（配置不可用时不改变 P1 默认行为）。
            #   ⚠️ 可选依赖一律走「导入成功标志位」而非 `X = None` 兜底 ——
            #   后者踩 e2e G0 别名遮蔽判据（import 绑定后被赋值覆盖仍当模块用）；
            #   2026-10-21 同批修掉 _worker 的 _fc 同型历史 hit（B1-6 遗留）。
            try:
                from core import config as _rcfg
                # ★ 2026-11-04：**21 个 replanning 闸门统一从
                #   `services.replan_loop.gates()` 读**（唯一出处，P1~P4 共用）。
                #   为什么改：这些键此前在此处内联读一遍，而非流式路径
                #   （`workflows/planner.py::_planner_core`）一行都不读 ⇒
                #   「新增一个闸门键时必有一边漏读」。本仓已因
                #   「`AgentRegistry.resolve` 与 `resolve_agent_name` 口径分裂」付过代价。
                #   变量名保持不变（下游大量引用），只是改由单一出处赋值；
                #   读配置失败 ⇒ 回落 GATE_DEFAULTS（全关/保守值），与旧兜底同口径。
                from services.replan_loop import gates as _replan_gates, llm_actions as _replan_acts
                _rl_gates = _replan_gates(_rcfg)
                _retry_once = bool(_rl_gates.get("retry_once", True))
            except Exception:
                _rl_gates = {}
                _retry_once = True
            _t1_retried = set()          # 本次编排已 DAG 级补跑过的 task_key
            # ★ P2：重画尝试台账 `{key: [失败指纹, ...]}`（进程内）。
            #   为什么必须有它：T2-轻是**同 key 原地重派**（UPDATE 而非追行），
            #   所以一个 key 在库里**永远只有一行** —— 从 `agent_tasks` 快照读
            #   失败历史，读到的永远是"当前这一次"，无进展检测（同因第 2 次）
            #   形同虚设。台账记的是"本次编排 we've 试过几遍、每次的失败原因"。
            #   口径同 `_t1_retried`：谱系级判定活在单次编排内（resume 下
            #   failed 是终态不再派发，进程重启后不会重复触发）。
            _redraw_hist = {}
            try:
                from services import replan_signal as _rs
                _RS_OK = True
            except Exception:
                _RS_OK = False           # 信号模块不可用 ⇒ T1 退化为旧行为（不补跑）
            try:
                from services import failure_class as _fc_main
                _FC_MAIN_OK = True
            except Exception:
                _FC_MAIN_OK = False
            # ★ P2 replanning（2026-10-21，v2 §4.10）：差量重画的模块与开关。
            #   `_redraw_rounds` 记录**本次编排已重画过几轮**（进程内，与 _t1_retried
            #   同口径：谱系级判定活在单次编排内；resume 语义下 failed 是终态不再派发）。
            #   读取失败一律取**保守值**（enabled=False / no_progress_stop=True）：
            #   配置不可用时行为退化为 P1 原逻辑，绝不"因读不到配置就开重画"。
            try:
                from services import replan_redraw as _rr
                _RR_OK = True
            except Exception:
                _RR_OK = False
            _redraw_rounds = 0
            # 闸门已在上面（`_rl_gates`）一次性读出，此处不再重复读取。
            _rp_enabled = bool(_rl_gates.get("enabled", False))
            _rp_on_stall = bool(_rl_gates.get("redraw_on_stall", True))
            _rp_light = bool(_rl_gates.get("redraw_light", True))
            _rp_heavy = bool(_rl_gates.get("heavy_redraw", False))
            _rp_skip = bool(_rl_gates.get("skip_leaf", False))
            _rp_noprog = bool(_rl_gates.get("no_progress_stop", True))
            _rp_rounds = int(_rl_gates.get("max_redraw_rounds", 1) or 1)
            _rp_ratio = float(_rl_gates.get("redraw_expand_ratio", 1.5) or 1.5)
            # ★ P3 replanning（2026-10-21，v2 §4.7/§4.8）：DAG 级用户指令 + 确认卡。
            #   可选依赖同样走「导入成功标志位」（同 P1/P2 的 _RS_OK/_RR_OK 纪律）。
            #   `_directive_seen` = 本次编排已评估过的指令指纹（进程内）：
            #   同一条指令在多个迭代边界被反复看到时**只评估一次** ——
            #   否则「补一句『改成表格』」会在每个迭代都重派一遍所有目标任务。
            #   口径同 `_t1_retried`/`_redraw_hist`：谱系级判定活在单次编排内。
            try:
                from services import replan_directive as _rdir
                _RDIR_OK = True
            except Exception:
                _RDIR_OK = False
            try:
                from services import replan_confirm as _rcfm
                _RCFM_OK = True
            except Exception:
                _RCFM_OK = False
            _directive_seen = set()
            _rp_uidir = bool(_rl_gates.get("user_directive", False))
            _rp_confirm = bool(_rl_gates.get("user_confirm_redraw", False))
            _rp_cttl = int(_rl_gates.get("confirm_ttl_sec", 60) or 60)
            _rp_touch = int(_rl_gates.get("directive_max_touch", 3) or 3)
            _rp_llm = bool(_rl_gates.get("llm_redraw", False))
            # ★ P4 replanning（2026-10-21，v2 §4.4）：健康巡检 + 提前收敛 + 三动作。
            #   可选依赖同款「导入成功标志位」纪律；配置读取失败一律取**保守值**
            #   （health_probe/early_stop/llm_actions 全关或锁 replace）——
            #   绝不"因读不到配置就开巡检/放开动作"（与 P2 的 enabled=False 兜底同族）。
            #   `_hp_*` 是巡检节奏的进程内水位（done 计数 + 上次巡检时刻 +
            #   滑动耗时窗口），口径同 `_t1_retried`/`_redraw_hist`：谱系级判定
            #   活在单次编排内（resume 语义下新 run 重新起算）。
            try:
                from services import replan_health as _rh
                _RH_OK = True
            except Exception:
                _RH_OK = False           # 巡检模块不可用 ⇒ 整体退化为 P3 行为
            _rp_hp = bool(_rl_gates.get("health_probe", False))
            _rp_hpllm = bool(_rl_gates.get("health_probe_llm", False))
            _rp_early = bool(_rl_gates.get("early_stop", False))
            # ⚠️ 不再写 `int(x or 3)`：0 是**合法值**（=「按任务数判永不触发」），
            #    被 `or` 吞成 3 就等于「显式配置静默失效」。判空收在 gates() 里。
            _rp_pe_tasks = int(_rl_gates.get("probe_every_tasks", 3) or 0)
            _rp_pe_sec = int(_rl_gates.get("probe_every_sec", 60) or 0)
            _rp_pe_budget = int(_rl_gates.get("probe_time_budget_sec", 1800) or 0)
            try:
                _rp_llm_acts = _replan_acts(_rl_gates)
            except Exception:
                _rp_llm_acts = ("replace",)
            _hp_done_mark = 0              # 上次巡检时的 done_items 水位
            _hp_last_ts = _t.time()        # 上次巡检时刻（M4/节奏用）
            _hp_t0 = _t.time()             # 编排主循环起点（M4 的 run 耗时基准）
            _done_lats = []                # done 任务实际耗时（ms，M4 滑动窗口）

            def _write_decision(source, decision, *, round_no=0, gates=None,
                                tokens=0, latency_ms=0):
                """P4：重规划决策记录落 `replan_decisions`（v2 §4.6，真库 SQL 聚合用）。

                与 replan span **同源同点**（span 管时序/成本，本表管可聚合的决策
                语义）。旁路铁律：写失败只丢记录不阻断编排； signals 归一化各类
                decision 的形状（failure/stall/redraw 是信号 dict 列表，
                directive 是 basis 列表，health 是 S10 信号列表）。
                """
                try:
                    _sigs = decision.get("signals")
                    if isinstance(_sigs, list) and _sigs and isinstance(_sigs[0], dict):
                        _sig_txt = ["%s:%s%s" % (s.get("id"), s.get("key"),
                                                 (":" + str(s.get("detail") or "")[:40])
                                                 if s.get("detail") else "")
                                    for s in _sigs]
                    elif isinstance(_sigs, list):
                        _sig_txt = [str(s)[:60] for s in _sigs]
                    else:
                        _sig_txt = [str(x)[:60] for x in (decision.get("basis") or [])]
                    conn.execute(
                        "INSERT INTO replan_decisions (conversation_id, run_id, "
                        "source, round, signals, level, action, reason, gates, "
                        "metrics, tokens, latency_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (int(conversation_id or 0), int(run_id or 0),
                         str(source or "")[:40], int(round_no or 0),
                         json.dumps(_sig_txt, ensure_ascii=False),
                         str(decision.get("level") or "")[:20],
                         str(decision.get("action") or "")[:20],
                         str(decision.get("reason") or "")[:500],
                         json.dumps(gates or {}, ensure_ascii=False),
                         json.dumps(decision.get("metrics") or {},
                                    ensure_ascii=False)[:2000],
                         int(tokens or 0), int(latency_ms or 0)))
                    conn.commit()
                except Exception:
                    pass
            # per-agent 信号量：按 registry.discover 的 max_concurrency 建（缺省 2；无 discover 数据 → 不限流）
            agent_sems = {}
            try:
                for _d in self.registry.discover(conn):
                    _mc = int(_d.get("max_concurrency") or 2)
                    agent_sems[_d["intent"]] = _th.Semaphore(max(1, _mc))
            except Exception:
                agent_sems = {}

            def _run_subtask(tk):
                """子任务真实执行（T8 受控上下文 + 事件收集 + token 记账）。返回 9 元组
                （tkey, ttitle, ok, sub_res, evs, err, latency_ms, tok_used, summary_proto）。

                token 记账：优先取 done 事件 data.meta/data.llm.token_count（llm/ 层回填）；
                无则按输出文本 len//2 估算兜底（与 llm/ 层 Mock 估算口径一致）。

                Task 9（隔离命名空间 + 摘要协议收发）：
                - 命名空间：sub._ns_ctx=f"{run_id}:{tkey}"（供后续检索/记忆过滤使用）；
                  execute_stream 签名无 kb_scope 参数（检索 scope 由 Agent 定义 kb_scope 决定），
                  故 kb_scope 透传跳过，仅把 config.kb_scope 存为 sub._ns_kb_scope 供后续消费。
                - 附件按需注入：config.attachments 白名单优先（仅传 run 级附件中匹配项）；
                  config 未声明 → 传全部 run 级附件（保持旧行为，兼容存量编排）。
                - 摘要协议：结果 dict→validate / 纯文本→normalize_text 兼容解析；
                  sanitized 协议结构写回 agent_tasks.summary_json（独立连接容错 UPDATE）；
                  协议 status=failed → ok=False；done_items 附带 summary 供 Task 10 汇总消费。
                """
                tkey = tk.get("task_key") or "t"
                ttitle = tk.get("title") or tkey
                # P0-c：子任务标识进链路上下文（本线程独立 context，不污染兄弟子任务）
                # ★ 2026-11-03（纵深防御）：**不要只 bind sub_task_key**。
                #   `ContextVar` 不跨线程传播 —— 若本函数被裸 `pool.submit` 提交，
                #   进入时上下文是**空的**，只补 sub_task_key 会让 conversation_id/run_id
                #   双双丢失（真库 75 条 usage 实证），并因 trace_id 为空触发
                #   `begin_trace(0)` **新开一条链**（一次编排碎成 N+1 条）。
                #   ⇒ 这里显式带上父轮次归属，与主路径 `submit_with_ctx` 双保险。
                try:
                    from core.audit import inherit_trace as _inherit
                    _inherit(sub_task_key=tkey,
                             conversation_id=(int(conversation_id) if conversation_id else None),
                             run_id=(int(run_id) if run_id else None))
                except Exception:
                    pass
                _hb[tkey] = _t.time()   # P0-7：活性心跳（置位即表示"已启动"，worker 的停滞超时据此判定）
                # 改进点②：初始化「是否取回上游全文」记录（见 _sub_meta 定义处的设计说明）
                try:
                    _sub_meta[tkey] = {
                        "fetched": False,
                        "up_off": len([_k for _k in (_orch_offloads or {}) if _k != tkey]),
                    }
                except Exception:
                    pass
                cfg = tk.get("config") or {}
                if isinstance(cfg, str):
                    try:
                        cfg = json.loads(cfg) or {}
                    except Exception:
                        cfg = {}
                # Task 9：附件按需注入——config.attachments 白名单优先；未声明时按
                # `delegation.attachments_mode` 判定（2026-11-02 米爸改进点①）。
                #
                # ★ 为什么不再"未声明就全量透传"（行业依据）：
                #   · Google ADK：artifacts **按名引用**，working context 是 compiled view；
                #     「Share memory by communicating, don't communicate by sharing memory」；
                #   · Claude Code subagent：子上下文由**显式 allow-list** 组装；原文
                #     "当你想要『全都传过去以防万一』时，那说明子任务边界没定义清楚"。
                #   原实现把 run 级附件无差别灌给每个子任务 ⇒ 5 个附件 × 每个子任务
                #   最多 8000 字符 ⇒ 与任务无关的噪音挤掉真正的任务上下文。
                #   auto 模式：图片直传（视觉无法按需读取）+ 小规模文本全传，
                #   其余只给**清单**（文件名/doc_id/体积 + read_attachment_section 取回指引）。
                _cfg_att = cfg.get("attachments")
                _att_manifest = ""
                try:
                    from agent.context_compress import plan_subtask_attachments as _plan_att
                    from core.config import get as _cfg_am
                    _amode = str(_cfg_am("delegation", "attachments_mode", "auto") or "auto")
                    _sub_att, _att_manifest = _plan_att(
                        attachments or [],
                        declared=(_cfg_att if isinstance(_cfg_att, list) else None),
                        mode=_amode)
                except Exception:
                    # 规划层失败 → 退回旧行为（不阻断子任务）
                    _sub_att = attachments or []
                    _att_manifest = ""
                if _att_manifest:
                    # 清单随 query 下发（位置在 T7 快照之后、协议契约之前，见下）
                    pass
                query = cfg.get("query") or f"{ttitle}\n团队目标：{goal}"
                # ★★ 2026-10-30（长任务治理·缺口2）：**重试必须缩小规模，而不是重跑同一件事**。
                #   为什么（真库归因）：重试是"同 key 原地重派"（UPDATE agent_tasks），
                #   `tk` 原样复用 ⇒ 同样的 prompt、同样的产出预期 ⇒ 上次 240s 超时，
                #   这次几乎必然同样超时。这是"用同一把钥匙开同一把坏锁"。
                #   行业判据（Temporal / durable execution）：*"If an operation doesn't fit
                #   into the allotted budget, make it smaller rather than giving it more time."*
                #   ⇒ 重试时显式要求"缩小范围、先给最小可用结果"。
                #   ⚠️ 不改变任务目标（`title`/`expected_output` 不动）——只约束**贪心程度**，
                #   否则会变成"换个活干"，汇总时对不上。
                _rc = int(tk.get("retry_count") or 0)
                if _rc > 0:
                    query = (
                        "【第 %d 次尝试 · 上次因执行时间到点被中断】\n"
                        "请**缩小范围**：优先产出可独立使用的最小完整结果，"
                        "不要追求完整覆盖、不要为了凑齐而反复调工具。\n"
                        "若某部分依赖外部数据但取不到，**直接说明缺口**并给出可执行的下一步，"
                        "而不是继续尝试。\n\n%s" % (_rc + 1, query))
                # T7：任务上下文快照（任务定义 + 前置依赖结果摘要 + 交付规范）
                try:
                    from workflows.planner import build_subtask_context
                    # 2026-10-29：带 plan ⇒ 依赖按**传递闭包**展开（与非流式 _run_task 同口径）。
                    #   此前两处都只取直接依赖 ⇒ t1→t2→t3 长链上 t3 看不见 t1，
                    #   而多意图输入（需求→设计→校验）最容易产生这种长链。
                    _tctx = build_subtask_context(tk, goal, list(done_items),
                                              artifact_digest=_digest,
                                              offload_map=dict(_orch_offloads),
                                              plan=plan,
                                              parent_user_msgs=_parent_user_msgs)
                    if _tctx:
                        query = f"[任务上下文快照]\n{_tctx}\n\n[任务]\n{query}"
                except Exception:
                    pass
                # P0-6（2026-09-30）：planner 写的 context 此前在流式路径**只落库不消费**
                # （`agent_tasks.context` 有值、子任务 query 里没有；非流式 `_run_task`
                # 早就注入了，见 workflows/planner.py）。不同步补上，"在既有产物上做增量"
                # 这条指令就到不了执行者手上 —— 与"摘要只进 planner"是两件事。
                _plan_ctx = str(tk.get("context") or cfg.get("context") or "").strip()
                if _plan_ctx:
                    query += f"\n\n任务上下文（只读，勿编造上下文外事实）：\n{_plan_ctx[:2000]}"
                # ★ 2026-11-02（改进点①）：附件清单（未内联部分的可见引用）。
                #   放在任务本体之后、协议契约之前 —— 模型先看清"任务是什么、有哪些资料
                #   可查"，再被要求按协议交付；顺序反了会把协议当成任务的一部分。
                if _att_manifest:
                    query += "\n\n" + _att_manifest
                # ★ 2026-10-13（批次二 P2-2）：**把交付协议契约注入子任务 query**。
                #   真库实证（2026-10-12 只读）：`summary_json` 的
                #   `artifacts`/`evidence`/`risks` 三数组**非空率 0%**（180 行全空）——
                #   而 `services/subtask_protocol.py::validate` 会**按 schema 校验**这三个数组。
                #   根因不是校验太松，而是**没有任何地方要求子 Agent 输出这个格式**：
                #   全仓搜 `schema_version` 只在 registry 的协议版本协商里出现，
                #   子 Agent 的 prompt 里**根本没有这段契约** ⇒ 模型只能返回纯文本，
                #   于是永远走 `normalize_text`（三数组恒空）。**要一个字段有值，
                #   得先有人要求它有值。**
                #   ⚠️ 措辞刻意保留"正文在前、JSON 在最后"：直接让模型只吐 JSON 会毁掉
                #     面向用户的可读交付物（`sub_res` 是要展示和汇总的正文）。
                #   ⚠️ 开关可关（关 = 回到改动前行为），避免协议要求干扰个别纯生成型子任务。
                try:
                    from core.config import get as _cfg_sp
                    _sp_on = bool(_cfg_sp("subtask_protocol", "inject_contract", True))
                except Exception:
                    _sp_on = True
                if _sp_on:
                    query += (
                        "\n\n【交付格式】先用自然语言给出完整正文（用户要看的成果），"
                        "然后**另起一段**，以单个 JSON 对象结尾（用于结构化归档，勿把 JSON 混进正文）：\n"
                        '{"schema_version":1,"status":"full|partial|failed",'
                        '"summary":"一句话成果","artifacts":[{"kind":"document|model|code|view|report|other",'
                        '"title":"产物标题","ref":"产物定位或名称"}],'
                        '"evidence":[{"source":"graph|vector|attachment","ref":"引用位置","basis":"verified|derived|asserted"}],'
                        '"risks":[{"level":"high|mid|low","title":"风险名","desc":"描述","advice":"缓解建议"}],'
                        '"claims":[{"text":"结论一句话","kind":"fact|inference|to_verify",'
                        '"subject":"这条结论讲的对象/指标名"}],'
                        '"confidence":0.0}\n'
                        "规则：artifacts 列出**本次真实产出的可交付物**（无则 []）；"
                        "evidence 列出支撑结论的依据，并给每条标 basis："
                        "**verified**=有可复核引用（图谱实体/需求 id/校验器输出/附件路径）、"
                        "**derived**=由已验证事实推出、**asserted**=无引用的直接断言（最不可靠）；"
                        "没查证过的**一律写 asserted**，不要为显得可信而标 verified；"
                        "★ claims 列出本次任务得出的**关键结论**（给人看的，不是日志）："
                        "kind 三档 —— **fact**=第三方可独立复核（引了具体 id/路径/校验器输出）、"
                        "**inference**=由若干 fact 推出、**to_verify**=你**明确知道还没验证**"
                        "（如「推测上游接口可能返回 3 个字段，但未查证」）；"
                        "**subject 必填**且要写对象名（如「转发器接口字段数」），"
                        "系统据此检出多个子 Agent 对同一对象是否给出了互斥取值；"
                        "拿不准该归哪一档就写 to_verify，**诚实标注不会被扣分**；"
                        "risks 用 level/title/desc/advice 四字段"
                        "（level 取 high|mid|low，title 是一句话风险名，desc 是描述，"
                        "advice 是缓解建议）——**字段名必须是这四个**，写错会被校验器丢弃；"
                        # ★ 2026-10-22：missing[] 从"顺带一提"升为**硬约束**。
                        # 它是补齐判定器的**第一判据**（agent/partial_policy.py 的 classify_partial
                        # 优先读它，而不是从正文里正则猜"有没有说没校验"）。
                        # 真库实测：写了的 missing 如「模型校验结果（未执行 sysml_v2_validate）」
                        # 能直接判成"客观缺口、可自动补"；没写就只能靠猜，猜错方向就是
                        # 该补的不补 / 不该补的白补 token。
                        "**status=partial 或 failed 时必须写 missing[]**，逐条列出缺什么"
                        "（缺的产物 / 数据 / 步骤 / 结论）；"
                        "missing 与 risks 的分工：**missing=缺什么，risks=已有什么风险及缓解建议**，"
                        "两者都要写、不要互相替代。"
                        # ★ 关键区分：缺"自己能补的"与缺"要外部给的"处置完全不同
                        # （前者自动补跑，后者补跑一百次也一样，转人工）。所以要求模型
                        # 把两类都如实写进 missing —— 判定器会按条目里的主语分流。
                        "特别注意：缺**自己就能补的**（如某一步校验没跑、某个产物没落盘）"
                        "与缺**需要客户/用户/外部提供的**（如名单、口径、指标区间、基线数据）"
                        "都必须如实写进 missing，不要因为「怕显得没做完」而省略。"
                    )
                skill_name2 = cfg.get("skill") or None
                evs, sub_res, sub_has_token = [], "", False
                _sub_err = ""   # ★ 2026-11-04：error 事件的真实死因（原为永久空串）
                # ★ 2026-11-13：本子任务是否**因等人而中断**（confirm / clarify / ""）。
                #   与 `_sub_err` 分开：那是"出错"，这是"等人"——两者都算未完成，
                #   但归因完全不同（修法不同：一个改代码/重试，一个去点确认单）。
                _sub_pending, _sub_pending_note = "", ""
                tok_used = 0
                _t0 = _t.time()

                def _cancel_probe(task_id):
                    """#19 协作式中止探针：**每次开独立连接**查一次 status。

                    ⚠️ **必须独立连接**：主路径的 `conn` 可能正持有未提交事务
                       （写操作暂存），在它上面再查会：
                       ① 读到未提交数据 ② 长期占用连接 ⇒ 与 B1-3 修过的
                       "悬挂事务"同型。⇒ 宁可多一次短连接，也不碰主连接。
                    ⚠️ 任何异常都当"未取消"（fail-safe 方向 = 继续跑，
                       因为误判成取消会**丢掉用户要的东西**）。
                    """
                    try:
                        _c = get_db()
                        try:
                            return bool(TaskQueue.is_cancel_requested(_c, task_id))
                        finally:
                            _c.close()
                    except Exception:
                        return False

                try:
                    sub = type(self)()  # 拆包后避免循环导入：type(self)==AgentPipeline
                    sub._load_db_agents(user)
                    # T8：编排子任务写操作受控上下文（_exec_tool_call 据此暂存写请求，汇总后统一确认）
                    sub._orch_subtask = True
                    # ★ 2026-11-19（写入范围三态 · 执行侧闸）：`no` 时写类工具直接拒执行。
                    #   与 `workflows/planner.py` 两处子任务实例化同口径。
                    sub._orch_readonly = (getattr(self, "_wr_verdict", "unknown") == "no")
                    sub._tool_run_ctx = int(run_id or 0)
                    sub._tool_task_key = tkey
                    # ★ P0-3（2026-10-27）：子任务**沿用外层 trace**（不新开 ——
                    #   否则一次编排会碎成 N 个 trace，整轮成本无法聚合）。
                    #   两级取值：外层实例 → 当前 ContextVar（子任务线程可能拿不到实例属性）。
                    try:
                        from core.audit import trace_context as _tc3
                        sub._tool_trace_id = (getattr(self, "_tool_trace_id", "")
                                              or str((_tc3() or {}).get("trace_id") or ""))
                    except Exception:
                        sub._tool_trace_id = getattr(self, "_tool_trace_id", "") or ""
                    # Task 9：隔离命名空间 run:tkey + kb_scope 预留
                    # （execute_stream 无 kb_scope 参数 → 跳过透传；存属性供后续检索/记忆过滤消费）
                    sub._ns_ctx = f"{run_id}:{tkey}"
                    if isinstance(cfg.get("kb_scope"), dict) and cfg.get("kb_scope"):
                        sub._ns_kb_scope = dict(cfg["kb_scope"])
                    try:
                        # 共享产物工作区：把上游交付物引用挂到子任务实例上——
                        # tools.py 构建 tools_def 定稿时据此注入 tool_result_fetch（供下游取全文）
                        if _orch_offloads:
                            sub._orch_result_offloads = dict(_orch_offloads)
                        # ★ 2026-10-30：`session_conv_id` = 父会话。
                        #   子任务的 messages 仍不落库（conversation_id=0 语义不变），
                        #   但 todo_write / 工具留痕 / HIL 归属到**用户真正在看的会话**。
                        #   修前实测：conv=0 的工具留痕 1478 条，且 todo_write 一律
                        #   「无会话上下文」⇒ 失败轮累计 ⇒ 人工确认后必被强制收尾。
                        for ev in sub.execute_stream(query, 0, branch, provider_id, _sub_att,
                                                     forced_intent=tk.get("agent_id") or None,
                                                     skill_name=skill_name2, user=user, dry_run=True,
                                                     session_conv_id=conversation_id):
                            _hb[tkey] = _t.time()   # P0-7：任何产出（token/reasoning/tool）都算"活着"
                            # ★ 2026-10-30：同步刷新"活到哪儿了"的快照（超时兜底要用）。
                            #   每帧都写：超时判定的粒度是 2s 轮询，慢了就会丢最后一段。
                            #   只存正文（sub_res），不存事件流 —— 上限由 `_hb_text_cap` 兜住，
                            #   防止某个子任务产出几十万字把内存吃满。
                            if len(sub_res) <= _hb_text_cap:
                                with _hb_lock:
                                    _hb_text[tkey] = sub_res
                            # ★ 2026-10-14（#19 健壮性）：**协作式中止探针**。
                            #   每收到一个产出就问一次"这个任务被取消了吗"，命中即 `break`
                            #   —— 正在飞行的那一次 LLM 调用会跑完，但**后续步骤全部跳过**
                            #   ⇒ 从"永远卡住"变成"最多多等一轮"。
                            #   ⚠️ 探针自带 try（`is_cancel_requested` 内部也不抛）：
                            #     它跑在**产出热路径**上，抛异常就成了新的崩溃源。
                            try:
                                if _cancel_probe(tk["id"]):
                                    _hb.pop(tkey, None)
                                    break
                            except Exception:
                                pass
                            _et = ev.get("type")
                            if _et == "token":
                                sub_has_token = True
                                sub_res += ev.get("delta") or ""
                                # ★ 2026-10-20（用户报"过程性内容全堆在最下面"）：token 必须
                                #   带 key 才会被前端归到对应子任务卡（11-pipeline.js 的
                                #   handleSSE：ev.key 有值 → subOutput[tkey] 实时输出区；
                                #   无值 → 最终正文区）。reasoning/tool 两支早已注入归属
                                #   （V2.6 / name 前缀），唯独 token 漏了 ⇒ 所有子任务的
                                #   实时产出都流进底部正文，"过程与结果糊成一片"——正是
                                #   2026-09-26 注释里声称已解决的旧问题在 token 支上的残留。
                                ev = dict(ev); ev["key"] = tkey
                                evs.append(ev)
                                _evq.put(ev)          # 实时转发（就地输出）
                            elif _et in ("reasoning", "progress"):
                                # #10 拆型：progress（系统提示）与 reasoning 同路透传；
                                # key 标记对 notice 无害（procAddSystemNotice 以文案为键）
                                ev = dict(ev); ev["key"] = tkey   # V2.6：子任务思考归属标记（前端归组展示）
                                evs.append(ev)
                                _evq.put(ev)
                            elif _et == "tool":
                                # ★ 2026-11-02（改进点②）：记录"下游是否真去读了上游全文"。
                                #   `tool_result_fetch` 是唯一能取回 offload 全文的通道；
                                #   成功调用过即视为"按需取用已发生"。只记事实，不改行为。
                                try:
                                    _nm_raw = str(ev.get("name") or "")
                                    if (_nm_raw == "tool_result_fetch"
                                            and ev.get("ok") is not False
                                            and _sub_meta.get(tkey) is not None):
                                        _sub_meta[tkey]["fetched"] = True
                                except Exception:
                                    pass
                                e2 = dict(ev); e2["name"] = f"{tkey}:{e2.get('name','')}"
                                evs.append(e2)
                                _evq.put(e2)
                            elif _et == "skill":
                                # ★ 2026-11-20（用户要求「skill 要在对应环节标识出来」）：
                                #   子任务的 skill 事件此前**无分支 ⇒ 被丢弃**，于是历史回放里
                                #   每个子任务都不知道用了哪些技能。这里记到 _sub_meta，
                                #   随 subtask 事件落库（前端在子任务卡上标技能徽章）。
                                _sn = [str(x) for x in (ev.get("names") or []) if str(x)]
                                if _sn:
                                    _sm = _sub_meta.setdefault(tkey, {})
                                    _sm["skills"] = list(dict.fromkeys(
                                        list(_sm.get("skills") or []) + _sn))
                                e3 = dict(ev); e3["key"] = tkey
                                evs.append(e3)
                                _evq.put(e3)
                            elif _et in ("clarify_ask", "hil_confirm"):
                                # ★ 2026-11-20：子任务的确认/澄清事件此前**无分支 ⇒ 被丢弃**。
                                #   不直接转发到前端（5 个子任务同时问会弹 5 张卡），
                                #   只登记到 run 级 pending，由编排层汇总后发唯一一张。
                                with _orch_pending_lock:
                                    if tkey not in _orch_pending:
                                        _orch_pending[tkey] = {
                                            "questions": list(ev.get("questions") or []),
                                            "title": str(ev.get("title") or ""),
                                            "kind": "clarify" if _et == "clarify_ask" else "confirm",
                                            "source": str(ev.get("source") or "ask_user"),
                                        }
                            elif _et == "done":
                                ddata = ev.get("data") or {}
                                # ★★ 2026-11-13（conv 990727 / run 990225 归因）：
                                #   done 帧的 `content` **有两种语义**，此前被混为一谈：
                                #     ① 真正的子任务交付正文；
                                #     ② HIL 确认闸 / 澄清闸的**中断提示文案**
                                #        （"写操作已进入人工确认队列" / "AI 执行中需要你确认"）。
                                #   原实现 `if not sub_res: sub_res = ddata.get("content")`
                                #   无差别兜底 ⇒ ②被当成正文 ⇒ `ok=True`、`status=done`
                                #   ⇒ 下游 t2/t3 看到"有产出"，实际一个字都没有
                                #   ⇒ 汇总只能写"t1、t2 尚未体现实质性完成结果"，
                                #   用户感知为「生成用例视图失败」。
                                #   修法：先认中断标志，**中断不取 content 当正文**。
                                _pend_kind = ""
                                if ddata.get("hil_confirm"):
                                    _pend_kind = "confirm"
                                elif ddata.get("clarify_asked"):
                                    _pend_kind = "clarify"
                                if _pend_kind:
                                    _sub_pending = _pend_kind
                                    # 兜底：某些路径只发 done 不发 clarify_ask（如 execute
                                    # 的 dry_run 直返），问题清单只能从 done.data 里取。
                                    with _orch_pending_lock:
                                        if tkey not in _orch_pending:
                                            _orch_pending[tkey] = {
                                                "questions": list(ddata.get("questions") or []),
                                                "title": "",
                                                "kind": "confirm" if _pend_kind == "confirm" else "clarify",
                                                "source": str(ddata.get("clarify_source") or "ask_user"),
                                            }
                                    _pcid = int(ddata.get("confirmation_id") or 0)
                                    if _pend_kind == "confirm":
                                        _sub_pending_note = (
                                            "等待人工确认（确认单 #%d），本子任务未产生交付物" % _pcid
                                            if _pcid else "等待人工确认，本子任务未产生交付物")
                                    else:
                                        _sub_pending_note = "等待用户澄清回答，本子任务未产生交付物"
                                elif not sub_res:
                                    sub_res = ddata.get("content") or ""
                                _m = ddata.get("meta") or ddata.get("llm") or {}
                                if isinstance(_m, dict):
                                    _tc = _m.get("token_count")
                                    if isinstance(_tc, (int, float)) and _tc > 0:
                                        tok_used = int(_tc)
                            # ★ 2026-11-04（conv 990403 完整一轮真机实证）：**error 事件必须接住**。
                            #   execute_stream 顶层 except 会把异常转成
                            #   `{"type":"error","message":...}`（约 7119 行）而非抛出 ——
                            #   此前本循环不认识这个类型 ⇒ 事件被静默丢弃 ⇒
                            #   子任务以 ok=False + **空错误** 收场，DB 里只剩兜底文案
                            #   「子任务未产生输出」（真机 t2 实测：真实死因是
                            #   "LLM API 400: tool_calls 配对缺失"，完全不可见）。
                            #   修法：捕获 → 记 _sub_err → 随返回值第 6 位带出
                            #   （失败分类器 / replan 决策 / DB error 列终于拿到真因）。
                            elif _et == "error":
                                _sub_err = str(ev.get("message") or "子任务流异常终止")
                                evs.append(dict(ev))
                        ok = bool(sub_res.strip()) or sub_has_token
                        # ★ 2026-11-13：**中断必须如实标记**，不能让下游把"在等人"当"已完成"。
                        #   · 没有任何真实产出 ⇒ ok=False（否则汇总会基于空气泡写结论）；
                        #   · 已有部分 token 正文 ⇒ 保留 ok=True（部分产出仍可用于汇总），
                        #     但 error 字段仍写明"待确认"，避免被当成完整交付。
                        if _sub_pending:
                            if not str(sub_res or "").strip():
                                ok = False
                            _sub_err = _sub_err or ("pending_%s: %s" % (_sub_pending, _sub_pending_note))
                        if not tok_used:
                            tok_used = max(len(str(sub_res)) // 2, 0)   # 估算兜底：len(输出文本)//2
                        # Task 9：摘要协议收发——结果 dict→validate；纯文本（旧格式）→normalize_text 兼容解析
                        _summary_proto = None
                        try:
                            from services.subtask_protocol import validate as _sp_validate, \
                                normalize_text as _sp_normalize, \
                                extract_protocol_json as _sp_extract, \
                                strip_protocol_json as _sp_strip
                            _s0 = str(sub_res or "").strip()
                            # ★ 2026-10-13：改用 `extract_protocol_json`（能处理「正文 + 尾部 JSON」）。
                            #   原写法只试 `startswith("{")`，对"正文在前"的形态恒为 False
                            #   ⇒ 注入契约后仍拿不到三数组（实测踩到的真缺口）。
                            _parsed = _sp_extract(_s0)
                            _proto_src = "parsed" if isinstance(_parsed, dict) else ""
                            # 补格式失败原因（空串=没试过；非空=试过但没成）——
                            #   必须定义在**两支之前**，否则 normalize_text 支会 NameError
                            _rp_err = ""
                            # ★ 2026-11-02（改进点③）：协议缺失 → **一次性补格式**。
                            #   为什么要重试：协议是三数组（artifacts/evidence/risks/claims）
                            #   的唯一来源，缺失即整批降级为 normalize_text（三数组恒空）。
                            #   为什么不重跑子任务：正文已产出，缺的只是"按 schema 再陈述一遍"的
                            #   归纳动作 —— 一次 ≤700 token 的补交即可，成本≈重跑的 1/10。
                            #   判据：只做**一次**；正文 ≥200 字才有归纳价值；可配置关闭。
                            if not isinstance(_parsed, dict) and len(_s0) >= 200:
                                try:
                                    from core.config import get as _cfg_rp
                                    _rp_on = bool(_cfg_rp("subtask_protocol", "json_repair", True))
                                except Exception:
                                    _rp_on = True
                                if _rp_on:
                                    try:
                                        from llm import llm_client as _lc_rp
                                        from services.subtask_protocol import (
                                            build_repair_prompt as _sp_prompt)
                                        # ⚠️ max_tokens 取 1800（不是 700）：
                                        #   实测带思考的默认模型会把预算吃在 reasoning 上 ⇒
                                        #   `finish_reason=length` + content 空。
                                        #   已在 `thinking_policy.off` 关掉本 intent 的思考，
                                        #   这里再留足余量做纵深防御（配置被改也不会静默失效）。
                                        _rr = _lc_rp.chat(
                                            [{"role": "user",
                                              "content": _sp_prompt(_s0)}],
                                            provider_id=provider_id, max_tokens=1800,
                                            _intent="subtask_protocol_repair")
                                        _ch_rp = (_rr.get("choices") or [{}])[0] or {}
                                        _rc2 = ((_ch_rp.get("message") or {}).get("content") or "")
                                        _p2 = _sp_extract(_rc2 or "")
                                        if isinstance(_p2, dict):
                                            _parsed = _p2
                                            _proto_src = "repaired"
                                        else:
                                            # 失败要**留下原因**（否则又是一处静默）：
                                            # finish_reason=length 说明预算被吃光，与"模型不配合"不同源
                                            _rp_err = "finish=%s len=%d" % (
                                                _ch_rp.get("finish_reason") or "-", len(_rc2))
                                    except Exception as _e_rp:
                                        _rp_err = "%s" % type(_e_rp).__name__
                            if isinstance(_parsed, dict):
                                _pr = _sp_validate(_parsed)
                                _summary_proto = _pr.get("sanitized")
                                if isinstance(_summary_proto, dict):
                                    # 协议来源随结构落库：'parsed'=模型自己给的 /
                                    # 'repaired'=补格式补上的 / 'missing'=只有纯文本兜底。
                                    # 这是"协议是否按契约交付"的唯一可证伪标记。
                                    _meta_p = _summary_proto.get("meta")
                                    if not isinstance(_meta_p, dict):
                                        _meta_p = {}
                                    _meta_p["protocol_source"] = _proto_src or "parsed"
                                    if not _pr.get("ok"):
                                        _meta_p["validate_reason"] = str(
                                            _pr.get("reason") or "")[:120]
                                    _summary_proto["meta"] = _meta_p
                                # ★ P0-4（2026-10-30）：**引用可回查** —— 只降不升。
                                #   为什么必须在这一行（而不是汇总/评审处）：
                                #     `summary_json` 是下游唯一的协议真源（物化 → 汇总 → 评审），
                                #     若把未校验的 `verified` 写进去，三条下游都会采信它，
                                #     事后再改也追不回来（同一份数据存在两处口径）。
                                #   为什么"降级"而不"丢弃"：内容一字不动，只改信任标记 ——
                                #     丢弃是信息损失，判失败会让整批降级（连带损失）。
                                #   详见 `services/evidence_check.py` 模块头（含三条判据与边界）。
                                if _summary_proto:
                                    try:
                                        from services.evidence_check import enforce as _ev_enforce
                                        _c_ev = get_db()
                                        try:
                                            _ev_enforce(_c_ev, _summary_proto)
                                        finally:
                                            _c_ev.close()
                                    except Exception:
                                        pass
                            else:
                                _summary_proto = _sp_normalize(sub_res)
                                # ★ 2026-11-02：纯文本兜底必须**自报**「协议缺失」，
                                #   否则下游看到的是"一份完整摘要"，而三数组其实全空
                                #   —— 这正是本仓反复栽过的"空字段看起来像已检查无问题"。
                                if isinstance(_summary_proto, dict):
                                    _m2 = _summary_proto.get("meta")
                                    if not isinstance(_m2, dict):
                                        _m2 = {}
                                    _m2["protocol_source"] = "missing"
                                    if _rp_err:
                                        # 补格式**试过但没成**——与"压根没试"必须可区分
                                        _m2["protocol_repair_error"] = str(_rp_err)[:120]
                                    _summary_proto["meta"] = _m2
                            # ★ 2026-11-04：协议 JSON **从正文里删掉**（"抽出来"还不够）。
                            #   真库实证 conv 990408 / msg 5761（21432 字）：3 段协议 JSON 全留在正文 ⇒
                            #     ① 用户看到**裸露**的 JSON（无结构、无代码块收敛）；
                            #     ② 汇总输入按 summary_item_max_chars(1600) 头尾裁剪，协议 JSON 正好在
                            #        交付物**尾部** ⇒ 必被保留 ⇒ LLM 拿到三份残缺交付物，
                            #        "整合"退化成**拼接** ⇒ 正文出现多组「一、二、三」章节标题；
                            #     ③ dedupe_interim_code_blocks 只处理**围栏代码块**，围栏外的 JSON 永不被收敛。
                            #   剥离后的 sub_res 才是"给人看的正文" —— 它会流入落库 / 汇总 / UI 摘要。
                            #   ⚠️ 放在 if/else **之外**：不新增任何分支配对，原兜底路径
                            #      （协议解析失败 ⇒ normalize_text）完全不受影响；
                            #      解析不出协议时 strip 返回 None ⇒ 原样不动（宁可漏删也不能删错正文）。
                            try:
                                _clean_body, _stripped = _sp_strip(_s0)
                                if _stripped is not None:
                                    sub_res = _clean_body
                            except Exception:
                                pass
                            # 协议状态 → 子任务成功标志：failed→fail（现状 tk_ok 判定保留兼容）
                            if _summary_proto and _summary_proto.get("status") == "failed":
                                ok = False
                            # ★★ 2026-11-13（B 项）：因等人而中断 ⇒ 摘要协议必须**如实降级**。
                            #   为什么必须动协议而不是只改 ok：`summary_json` 是下游**唯一**的
                            #   协议真源（物化 → 汇总 → 评审三处都只认它）。若不在这里标注，
                            #   下游拿到的是一份"看起来正常"的摘要（status=full、missing=[]）
                            #   ⇒ 汇总报告只能写"t1、t2 尚未体现实质性完成结果"这种含糊结论，
                            #   用户看不出"是在等你自己点确认"。
                            #   ⇒ 强制 status=failed（无可交付物）+ missing[] 写清真实原因，
                            #     并记 `meta.pending_kind` 供前端/审计区分「等人」与「出错」。
                            if _sub_pending:
                                if not isinstance(_summary_proto, dict):
                                    # 归一化失败也不能丢信息：造一份最小可判协议
                                    _summary_proto = {"schema_version": 1, "status": "failed",
                                                      "summary": "", "artifacts": [],
                                                      "evidence": [], "risks": [], "claims": [],
                                                      "missing": [], "confidence": 0.0,
                                                      "meta": {"protocol_source": "missing"}}
                                _summary_proto["status"] = "failed"
                                _miss = _summary_proto.get("missing")
                                if not isinstance(_miss, list):
                                    _miss = []
                                if _sub_pending_note and _sub_pending_note not in _miss:
                                    _miss.append(_sub_pending_note)
                                _summary_proto["missing"] = _miss[:20]
                                _m3 = _summary_proto.get("meta")
                                if not isinstance(_m3, dict):
                                    _m3 = {}
                                _m3["pending_kind"] = _sub_pending
                                _summary_proto["meta"] = _m3
                                ok = False
                        except Exception:
                            _summary_proto = None
                        # 协议结构写回 agent_tasks.summary_json（独立连接容错 UPDATE，参照 T7 token 写回）
                        if _summary_proto:
                            try:
                                _c9 = get_db()
                                try:
                                    _c9.execute("UPDATE agent_tasks SET summary_json=? WHERE id=?",
                                                (json.dumps(_summary_proto, ensure_ascii=False), tk["id"]))
                                    _c9.commit()
                                finally:
                                    _c9.close()
                            except Exception:
                                pass
                        # ★ 2026-10-13（批次二 P2-1/P2-2）：把协议三数组**物化**到 subtask_artifacts。
                        #   为什么必须物化（真库实证，2026-10-12 只读）：
                        #     · `subtask_artifacts` **0 行** —— 此前**只有** 写操作暂存
                        #       （`store_write_request`，tools.py:544）会写它，而那条路径要求
                        #       `is_write_tool` 命中 5 个硬编码名字，真库 10 个 write 工具里
                        #       只有 5 个在白名单 ⇒ 交付类产物**从无路径进表**；
                        #     · `summary_json` 的 `artifacts/evidence/risks` 三数组
                        #       **非空率 0%**（180 行全空）—— 协议结构写了，但**没有第二份可检索的实体化数据**，
                        #       汇总段只能读 summary 文本，下游无法按产物/证据做检索与统计。
                        #   物化后：① 交付物从"只在 JSON 里"变成"库里有行、可查询"；
                        #   ② 汇总/审计能按 kind 聚合，不必解 JSON。
                        #   ⚠️ 只物化**非空**的数组项；`store()` 内部已对非 dict 做容错。
                        #   ⚠️ 物化失败**不得影响子任务成败**（它只是可观测层，不是门禁）。
                        if _summary_proto:
                            try:
                                _arts = []
                                # 开关：materialize 关 ⇒ 不物化（只留在 summary_json）
                                from core.config import get as _cfg_mat
                                _mat_on = bool(_cfg_mat("subtask_protocol", "materialize", True))
                                for _k, _kind, _title_keys in (("artifacts", "artifact", ("title", "ref", "name")),
                                                       ("evidence", "evidence", ("source", "ref", "title")),
                                                       ("risks", "risk", ("title", "desc", "advice"))):
                                    if not _mat_on:
                                        break
                                    for _item in (_summary_proto.get(_k) or []):
                                        if isinstance(_item, dict):
                                            # ⚠️ 三类的"标题字段"不同：artifacts 用 title，
                                            #   evidence 用 source、risks 用 issue
                                            #   （见 subtask_protocol.SUMMARY_SCHEMA 的 required）。
                                            #   只取 title ⇒ evidence/risks 物化出**空标题行**，
                                            #   库里有行但没法看 ⇒ 等于没物化。按序取第一个非空。
                                            # ⚠️ 变量名**不能叫 `_t`**：本模块顶层有
                                            #   `import time as _t`，一旦在函数里赋值 `_t`，
                                            #   Python 会把它当成**函数局部变量** ⇒ 同一函数内
                                            #   所有 `_t.time()` 变成"未绑定" ⇒
                                            #   UnboundLocalError（实测被 verify_orch_reliability 抓到）。
                                            #   这里统一用 `_t_title`。
                                            _t_title = ""
                                            for _tk in _title_keys:
                                                if str(_item.get(_tk) or "").strip():
                                                    _t_title = str(_item.get(_tk))[:80]
                                                    break
                                            _arts.append({"kind": _kind,
                                                          "title": _t_title,
                                                          "content_json": _item})
                                        elif isinstance(_item, str) and _item.strip():
                                            _arts.append({"kind": _kind, "title": _item[:80],
                                                          "content_json": {"text": _item}})
                                # ★ 2026-10-14（批次三 #17）：给 report/requirement/doc
                                #   三类交付物做**结构校验**并**随产物落库**。
                                #   现状（取证）：`KIND_VALUES` 声明了 4 类，但**只有 sysml
                                #   走 checker.jar** ⇒ 报告/需求/文档格式对不对全凭模型自觉。
                                #   ⚠️ **只挂诊断不阻断**：物化是可观测层，不是门禁；
                                #     校验器自身异常一律降级（degraded=True, checked=0）。
                                #   ⚠️ `kind='artifact'`（本仓自造的一类）**不参与** ——
                                #     它是 artifacts[] 的容器名，不是协议里的 kind。
                                #
                                # ★ 2026-10-14 米爸定位纠正后的修正（**通用性**）：
                                #   `content_json` 里只有协议字段（{kind,title,ref}），
                                #   **没有正文** ⇒ 校验器会拿到空内容并判「内容为空」红。
                                #   那个红是**假红**：模型没按协议给结构化字段是常态，
                                #   但正文一直都在（`sub_res`）。
                                #   ⇒ 把 `sub_res`（子任务正文）作为**回落正文**传进去。
                                #   效果：模型配合协议时校验协议字段；**不配合时校验正文**
                                #   —— 后者与模型无关，是真正的工程能力。
                                try:
                                    from services.artifact_validator import (
                                        validate_artifact as _av)
                                    _body_fallback = str(sub_res or "")
                                    for _a in _arts:
                                        if _a.get("kind") != "artifact":
                                            continue
                                        _cj = _a.get("content_json") or {}
                                        _ak = str(_cj.get("kind") or "")
                                        # 优先用协议里的正文字段；没有就回落到子任务正文
                                        _av_src = _cj
                                        if not any(str(_cj.get(k) or "").strip()
                                                   for k in ("content", "text", "body",
                                                             "markdown", "value")):
                                            _av_src = dict(_cj)
                                            if _body_fallback.strip():
                                                _av_src["content"] = _body_fallback
                                        _av_res = _av(_ak, _av_src)
                                        if int(_av_res.get("checked") or 0) > 0:
                                            _a["content_json"] = dict(
                                                _cj, structure_check=_av_res)
                                except Exception:
                                    pass
                                if _arts:
                                    from services.artifact_materializer import store as _art_store
                                    _c10 = get_db()
                                    try:
                                        # ⚠️ 用闭包变量 `run_id`（不是 `_run_id`——
                                        #   后者在本函数里不存在，会被 except 静默吞掉，
                                        #   表现为"物化永远不生效"且无任何日志）。
                                        _art_store(_c10, int(run_id or 0), tkey, _arts)
                                    finally:
                                        _c10.close()
                            except Exception:
                                pass
                        # ★ 2026-10-20（共享产物工作区·方案1）：完整交付物落 offload 共享区，
                        #   供下游子任务按 id 取全文（替代"只传 400 字摘要"的口径）。
                        #   阈值 800：太短的交付物直接内联进摘要即可，不值得一条引用。
                        _off_id = 0
                        if ok and sub_res and len(sub_res) > 800:
                            try:
                                from agent.pipeline_parts import tool_offload as _toff
                                _off_id = _toff.save_offload(
                                    "task_result:%s" % tkey, sub_res, int(conversation_id or 0))
                            except Exception:
                                _off_id = 0      # 落库失败不阻断编排（退化为纯摘要口径）
                        return tkey, ttitle, ok, sub_res, evs, _sub_err, int((_t.time() - _t0) * 1000), tok_used, _summary_proto, _off_id
                    except Exception as e:
                        return tkey, ttitle, False, "", [], str(e)[:150], int((_t.time() - _t0) * 1000), 0, None, 0
                    finally:
                        sub._orch_subtask = False
                except Exception as e:
                    return tkey, ttitle, False, "", [], str(e)[:150], int((_t.time() - _t0) * 1000), 0, None, 0

            def _worker(tk, task_pool):
                """Task 7 执行包装：per-agent 信号量限流 + 子任务超时 + 自动重试。

                信号量语义：acquire 在 worker 线程进入时执行；release 只在本 worker 线程
                自然结束（成功 / 超时 / 重试耗尽返回）时执行——超时任务的后台子任务线程
                不中断、继续在后台运行直至自然结束（期间占用 task_pool 线程）；额度随
                worker 返回即释放，保证后续批次不被超时任务阻塞。
                """
                # ★ 2026-10-13（B1-6）：失败分类器（局部 import，与本文件既有惯例一致）。
                #   包在 try 里：分类器不可用时**必须退回旧行为**（照重试），不能因此中断编排。
                #   ⚠️ 2026-10-21（P1）改写法：原 `_fc = None` 兜底踩了 e2e G0 的
                #   「别名遮蔽」判据（import 绑定后被同作用域赋值覆盖 + 仍当模块用）——
                #   改为**导入成功标志位** `_FC_OK`：`_fc` 全程只有 import 一个绑定，
                #   兜底走标志位，G0 判据（顺序敏感的最近绑定）自然通过。
                try:
                    from services import failure_class as _fc
                    _FC_OK = True
                except Exception:
                    _FC_OK = False
                tkey = tk.get("task_key") or "t"
                ttitle = tk.get("title") or tkey
                _t0 = _t.time()
                # ★ Task #43：task span —— 覆盖「claim + 信号量等待 + 全部重试」。
                #   挂在 run span 下（闭包读 _run_sid，主循环派发时早已开好）。
                #   worker 跑在 _exec_pool 线程里 ⇒ 收集器必须线程安全（内部有锁）。
                _tsid = (_spans.open("task", tkey, parent=_run_sid,
                                     meta={"agent": tk.get("agent_id"),
                                           "title": str(ttitle)[:80]})
                         if _spans else 0)
                # ★ 2026-10-13（B1-3）：写入 `running` 态。
                #   为什么在**worker 内**而不是主循环批量写：主循环拿到的是 `ready` 全量
                #   （可能 6 个而只有 3 个并发槽），批量标 running 会把**尚未开始**的任务
                #   也标成"执行中"—— 崩溃后 resume 分不清"从未开始"与"跑到一半"，
                #   反而制造了比现在更糟的失真。worker 真正被调度即开始执行，此刻标才对。
                #   `claim` 自带 `WHERE status IN ('planned','ready')` 前置条件：
                #   并发下同一任务不会被标两次，且幂等（重复调用不报错）。
                #   ⚠️ resume 侧**已经能正确处理 running**（`orch_checkpoint.policy_classify`：
                #   有活进程 ⇒ `owned` 拒接管；无主 ⇒ `requeue`），此前只是从没被写入过。
                try:
                    TaskQueue.claim(conn, tk["id"])
                except Exception:
                    # 标 running 失败**不得阻断执行**（它只是可观测性，不是门禁）
                    pass
                sem = agent_sems.get(tk.get("agent_id"))
                if sem is not None:
                    sem.acquire()   # 进入该 Agent 并发额度（同 Agent 并发 ≤ max_concurrency）
                try:
                    retry_left = _max_retries
                    last_res = None
                    while True:
                        fut = _submit_with_ctx(task_pool, _run_subtask, tk)
                        # P0-7（2026-09-30）：判据由「固定 wall-clock」改为「停滞为主 + 硬上限兜底」。
                        # 实测（会话 514）：t1 到 182s 仍在正常吐 token，却在 241s 被判 failed、产出
                        # 丢弃 → 最终答复退化成「（计划已执行，但无成功交付物）」。按"是否还在产出"
                        # 判才对得上语义：真卡死（无事件）快速失败，活跃生成不误杀。
                        _stall = ""
                        while True:
                            _done, _ = _wait([fut], timeout=2.0)
                            if _done:
                                break
                            _now = _t.time()
                            _last = _hb.get(tkey) or 0
                            if _last and (_now - _last) > _idle_timeout:
                                _stall = "timeout（%ds 无产出）" % _idle_timeout
                                break
                            if (_now - _t0) > _hard_timeout:
                                _stall = ("timeout（线程池排队超 %ds）" % _hard_timeout if not _last
                                          else "timeout（超过 %ds 硬上限）" % _hard_timeout)
                                break
                        if not _stall:
                            last_res = fut.result()
                            if last_res[2]:
                                return last_res
                        else:
                            # ★ 2026-11-27（超时治理）：超时不再"放任后台线程自然结束" ——
                            #   落一个协作式取消意图（TaskQueue.cancel），跑在后台线程里的
                            #   _run_subtask 在下一次产出时会经 _cancel_probe 看到并 break。
                            #   ⚠️ 必须用**独立连接**：主 conn 此时可能持未提交写事务（同
                            #   _cancel_probe 的纪律）；也不能强杀线程（LLM 流/DB 事务泄漏）。
                            #   飞行中的那一次 LLM 调用仍会跑完，但后续步骤全部跳过。
                            from agent.orch_timeout import request_timeout_cancel as _req_cancel
                            if _req_cancel(tk["id"], _stall):
                                logger.warning("[orch] 子任务 %s 超时(%s)：已请求协作式取消",
                                               tkey, _stall)
                            else:
                                logger.warning("[orch] 子任务 %s 超时(%s)：取消意图未落库（任务已终态或异常）",
                                               tkey, _stall)
                            # 超时：不等待线程（后台在最近的安全点收敛），标记 error 含 "timeout"
                            # ★★ 2026-10-30（长任务治理）：**把已产出的正文带回来**。
                            #   改前 payload 硬写 `""` ⇒ 子任务跑了 240s、吐出几千字，
                            #   却对下游表现为"什么都没做" ⇒ 整批降级（真库 63/76 失败即此类）。
                            #   现在取 `_hb_text` 的最新快照，并加 `partial` 标记与中断说明后缀：
                            #   下游汇总（`build_subtask_context` / 报告合成）据此能把
                            #   "有内容但不确定完整"与"完全失败"区分开。
                            #   ⚠️ 不改 `ok=False`：它确实是失败（未完成），只是**有半成品**。
                            #   语义严格对齐行业做法（OpenAI Agents SDK：命中上限不许静默，
                            #   要返回标明 partial 的结构化结果）。
                            try:
                                with _hb_lock:
                                    _partial_txt = _hb_text.get(tkey, "") or ""
                            except Exception:
                                _partial_txt = ""
                            if _partial_txt.strip():
                                _partial_txt = (
                                    _partial_txt
                                    + "\n\n> ⏱ 本子任务因执行时间到点被中断（%s）。"
                                      "以上为**已生成的部分内容**，未经完整性校验。\n" % _stall)
                            last_res = (tkey, ttitle, False, _partial_txt, [], _stall,
                                        int((_t.time() - _t0) * 1000),
                                        # 第 8 位是 `tok_used`（token 数）——**不能**塞字符数：
                                        # 那会污染 run 级 token 预算统计（`run_tokens`）与
                                        # 用量报表。真实 token 已由 llm 层独立记账，
                                        # 这里保持 0（与改动前一致），不引入第二份来源。
                                        0,
                                        # 第 9 位 `_summary`（结构化协议摘要）：超时时没有
                                        # 完整 JSON ⇒ None（**不能**拿假结构糊上去，
                                        # 否则下游 partial_policy 会把"没协议"当成"协议残缺"）。
                                        None,
                                        # ★★ 2026-10-30 修：**缺这一位会让整批编排崩掉**。
                                        #   本元组与成功路径（第 1158 行）必须**同为 10 位**，
                                        #   调用点按 10 位解包。此前这里只有 9 位
                                        #   （`... 0, None)`）⇒ 任何子任务超时都会抛
                                        #   `ValueError: not enough values to unpack
                                        #   (expected 10, got 9)`，把**整个流**打断 ——
                                        #   实测 `verify_orch_reliability` G2 必现。
                                        #   ⇒ 上一轮"超时保留产出"的改动因此从未真正生效
                                        #   （它在崩溃点之前就死了）。
                                        0)
                        # ★ 2026-10-13（B1-6）：**先分类、再决定要不要重试**。
                        #   改前判据只有 `if retry_left <= 0`，不看失败原因 ⇒ 权限拒绝、参数非法、
                        #   输出不合格这类"重试也不会变"的永久失败也白白重试一次，
                        #   而单子任务实测 344~1155 s，还要再烧一次完整的子 Agent LLM 调用。
                        #   分类器 `services/failure_class.py` 复用 `tool_resilience` 的瞬态词表
                        #   （不另造第二份 —— 两份词表必然漂移）。
                        #   ⚠️ `_fc` 为 None（分类器不可用）时**按旧行为照重试**：
                        #   拿不到分类能力时保守多试一次，优于直接放弃任务。
                        if _FC_OK:
                            _ecls = _fc.classify(last_res[5], ok=bool(last_res[2]))
                            _retry_ok = _fc.is_retryable_class(_ecls)
                        else:
                            _ecls, _retry_ok = "", True
                        if retry_left <= 0 or not _retry_ok:
                            if last_res[5] and _ecls:
                                last_res = last_res[:5] + (
                                    "%s［%s］" % (str(last_res[5])[:130], _ecls),) + last_res[6:]
                            return last_res
                        # 自动重试：retry_count+1 写回 agent_tasks（容错：独立连接，失败不阻断）
                        retry_left -= 1
                        tk["retry_count"] = int(tk.get("retry_count") or 0) + 1
                        try:
                            _c2 = get_db()
                            try:
                                _c2.execute("UPDATE agent_tasks SET retry_count=? WHERE id=?",
                                            (tk["retry_count"], tk["id"]))
                                _c2.commit()
                            finally:
                                _c2.close()
                        except Exception:
                            pass
                        # 指数退避（2026-10-13：原为线性 `_backoff * (max_retries - retry_left)`）。
                        # ⚠️ 用指数而非线性不是为了"更优雅"——重试场景下等待时间成倍增长能显著降低
                        #   对瞬态故障源的二次冲击；而 `_max_retries` 实测只有 1，退避总时长几乎不变，
                        #   真正生效的是「等更久一点再打第二次」这个行为差异。
                        _t.sleep(_backoff * (2 ** (_max_retries - retry_left)))
                finally:
                    if sem is not None:
                        sem.release()   # 仅本 worker 线程自然结束时释放
                    # ★ Task #43：task span 收口。放在 semaphore 的 finally 里 ——
                    #   worker 的**全部出口**（成功 / 重试耗尽 / 不可重试失败 /
                    #   异常上抛）都经过这里，不会漏；异常时 last_res 为 None ⇒
                    #   记 error（与 flush 的未闭合兜底同口径，但这里能带上 attempts）。
                    if _spans and _tsid:
                        _w_meta = {}
                        try:
                            _w_meta = {"tokens": int(last_res[7] or 0) if last_res else 0,
                                       "latency_ms": int(last_res[6] or 0) if last_res else 0,
                                       "retry_count": int(tk.get("retry_count") or 0),
                                       "attempts": max(1, _max_retries - retry_left + 1)}
                            if last_res and last_res[5]:
                                _w_meta["error"] = str(last_res[5])[:120]
                        except Exception:
                            pass
                        _spans.close(_tsid, "ok" if (last_res and last_res[2]) else "error",
                                     _w_meta)

            # ★ 2026-10-30：编排路径的整轮墙钟（由 `execute_stream` 入口写入实例属性）。
            #   `_deadline_hit` 供收尾标记"这是到点收尾"而非"正常完成"，
            #   避免被误读成"计划已全部执行"。
            _orch_deadline = float(getattr(self, "_deadline_ts", 0) or 0)
            # ── 编排批次总预算（`delegation.total_time_budget_s`）——
            #   2026-10-30 复活：此前是**死配置**（全仓零消费点 ⇒ "改了不起作用"的配置谎言）。
            #   现在它是整轮墙钟之外的**额外一道闸**：>0 时取更严格者先生效；
            #   默认 0 = 不启用 ⇒ 零行为变更（实测编排可达 849s，默认值不得误杀正常长任务）。
            #   与整轮墙钟并存但**不抢优先级**：两个 deadline 各自独立判，任一到点即收尾。
            _orch_batch_budget = 0
            try:
                from core import config as _ocfg_b
                _orch_batch_budget = int(_ocfg_b.get("delegation", "total_time_budget_s", 0) or 0)
            except Exception:
                _orch_batch_budget = 0
            _orch_batch_deadline = (_t.time() + _orch_batch_budget) if _orch_batch_budget > 0 else 0.0
            _deadline_hit = False
            # ★ 2026-11-10（可中断）：探针状态 + 一次性事件标志。
            #   `_int_probe` 缓存上次查询结果（节流 2 s，见循环内注释）；
            #   `_interrupt_hit` 供收尾段区分"被用户停下"与"正常完成"——
            #   否则用户中断后仍会收到一条"（任务已全部完成）"的假结论。
            _int_probe = None
            _int_probe_at = 0.0
            _interrupt_hit = False
            while TaskQueue.pending_count(conn, run_id) > 0 and guard < 200:
                guard += 1
                # ★★ 2026-11-10（可中断策略）：**派发边界**检查"用户是否已要求停下"。
                #   为什么在派发之前而不是在任务里：停止必须发生在"还没派出去的活"上，
                #   已派出的那些由 worker 的协作式探针（`is_cancel_requested`）在
                #   产出热路径上自行收敛；两者合起来才是"最多多等一轮"。
                #   判据来自 DB（checkpoint.phase ∈ interrupted/cancelled），不是进程内
                #   Event —— 中断可能来自另一个请求线程/另一个 worker，进程内标志会漏。
                #   节流：主循环每 50 ms 转一圈，每圈都查会把单写者 DB 打满。
                try:
                    if _int_probe is None or (_t.time() - _int_probe_at) >= 2.0:
                        # ★ 传 None ⇒ 探针自己开**独立连接**（主连接可能持有未提交写事务）
                        _int_probe = _int_stop(None, run_id)
                        _int_probe_at = _t.time()
                except Exception:
                    _int_probe = False
                if _int_probe:
                    _interrupt_hit = True
                    _n_cancel = 0
                    try:
                        for _tki in TaskQueue.tasks(conn, run_id):
                            if _tki["status"] in ("planned", "ready", "blocked", "running"):
                                if TaskQueue.cancel(conn, _tki["id"], "用户中断"):
                                    _n_cancel += 1
                    except Exception:
                        pass
                    _ins_txt = ""
                    try:
                        _ins_txt = _int_ins(conn, run_id) or ""
                    except Exception:
                        _ins_txt = ""
                    yield {"type": "interrupt", "kind": "interrupt",
                           "run_id": int(run_id or 0), "cancelled": _n_cancel,
                           "instruction": _ins_txt,
                           "resume_hint": "已完成 %d 个子任务，可按新指令继续编排"
                                          % len(done_items)}
                    yield {"type": "progress", "kind": "progress",
                           "delta": "（已中断）已停止派发剩余子任务%s，正在收尾…"
                                    % (("，补充指令已记录" if _ins_txt else ""))}
                    break
                # ★★ 2026-10-30（P0 缺口②·编排路径）：**整轮墙钟到点 ⇒ 停止派发新任务**。
                #   为什么必须在这里单独判一次（ReAct 循环里的检查覆盖不到编排）：
                #   编排走的是 `run_planner_plan` + 本 while，**不进** ReAct 主循环
                #   （实测编排批次 avg 918s、max 1155s，正是超时的主要来源）。
                #   到点行为：把未派发的 planned/ready 标记 blocked（与下面"预算超限"
                #   分支同口径），然后 break 进汇总 —— **汇总会带上已完成的子任务产出**，
                #   所以用户拿到的不是空答复，而是"已完成部分 + 明确的未完成项"。
                #   ⚠️ 不 kill 正在跑的子任务线程：它们只在本进程内且已有自己的
                #   idle/hard 超时，硬杀会丢断点固化。
                if (_orch_deadline and _t.time() >= _orch_deadline) or \
                   (_orch_batch_deadline and _t.time() >= _orch_batch_deadline):
                    _deadline_hit = True
                    try:
                        for _tkd in TaskQueue.tasks(conn, run_id):
                            if _tkd["status"] in ("planned", "ready"):
                                TaskQueue.block(conn, _tkd["id"], "整轮墙钟到点")
                    except Exception:
                        pass
                    yield {"type": "progress", "kind": "progress",
                           "delta": "（整轮墙钟到点）已停止派发剩余任务，正在汇总已完成部分…"}
                    break
                # P0-2 持久执行：主循环心跳（节流 5 s —— 主循环每 50 ms 转一圈，不节流会把
                # SQLite 单写者打满；节流后即使任务执行 20 分钟也只有几百次 UPDATE）
                try:
                    from agent.orch_checkpoint import touch as _ck_hb
                    _ck_hb(conn, run_id, None, every_s=5.0)
                except Exception:
                    pass
                # Task 7：run 级预算护栏——已执行任务数 ≥ _ORCH_MAX_TASKS 或累计 token ≥ 预算
                # → 停止派新任务；未执行任务标记 blocked 后 break（汇总时记为 partial）
                if executed_count >= _max_tasks or run_tokens >= run_token_budget:
                    budget_hit = True
                    try:
                        for _tk in TaskQueue.tasks(conn, run_id):
                            if _tk["status"] in ("planned", "ready"):
                                TaskQueue.block(conn, _tk["id"], "预算超限")
                    except Exception:
                        pass
                    yield {"type": "progress", "kind": "progress",
                           "delta": "（自动编排）达到运行预算限制（任务数或 token），未派发子任务已标记，提前进入汇总…"}
                    break
                # ── P3 replanning（2026-10-21，v2 §4.7）：DAG 级用户指令消费 ──
                #   **挂在主循环迭代边界**（预算护栏之后、`ready_tasks` 之前）——
                #   与 followup.py 同款纪律：只在轮次边界消费，不打断正在执行的
                #   tool_call/子任务（DecodingAI 的教训：即时注入会 corrupt 配对）。
                #   ⚠️ 为什么用 `peek` 语义而非 `pop`：**不能抢**单 Agent 的
                #   follow-up 队列（那是"重启一轮 tool 循环"的语义）；DAG 级指令
                #   只**读取**（`_fup_dag_peek`），让两条通道各司其职（v2 §4.7 C1）。
                #   纪律：① `user_directive` 默认关 ⇒ 整段 no-op（零行为变更）；
                #        ② 观测旁路铁律：整段 try/except，异常只丢记录不阻断编排；
                #        ③ 评估不重画：T0 忽略、T2-light/heavy 走原地重派（UPDATE），
                #           T3 才交 LLM 整图重画（`llm_redraw` 默认关）。
                if _RDIR_OK and _rp_uidir and _rp_enabled and conversation_id:
                    try:
                        from agent import followup as _fup_dag
                        # ★ 只取**未被单 Agent 消费过**的条目：`pop` 会清空队列，
                        #   这里不能调；用 stats 判存在性 + pop 会在无指令时误清。
                        #   口径：只在"队列非空"时读，读完**不消费**（C1 分工）。
                        if _fup_dag.pending_count(conversation_id):
                            _d_tasks = TaskQueue.tasks(conn, run_id)
                            _d_pend = _rdir.pending_tasks(_d_tasks)
                            # ★ 只取**未被单 Agent 消费过**的条目：`pop` 会清空队列，
                            #   这里不能调；`peek_text` 是只读快照（见 followup.py）。
                            #   口径：只在"队列非空"时读，读完**不消费**（C1 分工）。
                            _d_text = _fup_dag.peek_text(conversation_id) or ""
                            # 影响评估（C1/C2/C3 判据内建于 should_evaluate）
                            _d_gate = _rdir.should_evaluate(
                                _d_text, enabled=True,
                                is_resume=bool(resume_run_id),
                                has_pending_tasks=bool(_d_pend))
                            if _d_gate.get("evaluate"):
                                _d_fp = "%s|%d" % (_d_text[:120], len(_d_tasks))
                                if _d_fp in _directive_seen:
                                    pass                      # 同指令已评估过 ⇒ 不重复评估
                                else:
                                    _directive_seen.add(_d_fp)
                                    _t_dd0 = _t.time()
                                    _d_as = _rdir.assess_impact(
                                        _d_text, _d_tasks,
                                        goal="",
                                        max_touch=_rp_touch)
                                    _d_ms = int((_t.time() - _t_dd0) * 1000)
                                    # 决策留痕：每次评估（含 T0）都落 span
                                    if _spans:
                                        _dd_sid = _spans.open(
                                            "replan", "directive-decide",
                                            parent=_run_sid,
                                            meta={"pending": len(_d_pend)})
                                        if _dd_sid:
                                            _spans.close(_dd_sid, "ok",
                                                         _rdir.directive_meta(
                                                             _d_as, latency_ms=_d_ms))
                                    # ★ P4：决策记录落 replan_decisions（与 span 同点）
                                    _write_decision("directive", _d_as,
                                                    latency_ms=_d_ms)
                                    _d_lvl = str(_d_as.get("level") or "")
                                    if _d_lvl in (_rdir.LEVEL_LIGHT,
                                                  _rdir.LEVEL_HEAVY):
                                        # T2-light/heavy：原地重派（UPDATE，**不追行** ——
                                        #   同 key 追行会让 ready_tasks 派发两次，
                                        #   理由同 P2 的 X-a 断言）。
                                        _d_applied = 0
                                        for _tk2 in _d_pend:
                                            _kk2 = str(_tk2.get("task_key") or "")
                                            if _kk2 not in (_d_as.get("target_keys") or []):
                                                continue
                                            try:
                                                _nd_ctx = _rdir.retask_context(
                                                    _tk2.get("context") or "",
                                                    _d_text, level=_d_lvl)
                                                TaskQueue.retry(conn,
                                                                int(_tk2["id"]))
                                                conn.execute(
                                                    "UPDATE agent_tasks SET context=?, "
                                                    "retry_count=COALESCE(retry_count,0)+1, "
                                                    "error='' WHERE id=?",
                                                    (_nd_ctx, int(_tk2["id"])))
                                                _t1_retried.add(_kk2)
                                                _d_applied += 1
                                            except Exception:
                                                pass
                                        if _d_applied:
                                            conn.commit()
                                            yield {"type": "progress",
                                                   "kind": "progress",
                                                   "delta": "（自动编排）按用户中途指令"
                                                            "重派 %d 个任务：%s"
                                                            % (_d_applied, _d_text[:60])}
                                            for _k6 in (_d_as.get("target_keys") or []):
                                                yield {"type": "subtask", "key": _k6,
                                                       "status": "run",
                                                       "title": "按用户指令重派",
                                                       "agent": "", "deps": [],
                                                       "retry_count": 1}
                                            if _RS_OK:
                                                _pd = _rs.plan_revised_payload(
                                                    {"action": "replan",
                                                     "level": _d_lvl,
                                                     "reason": _d_as.get("reason") or ""},
                                                    run_id=run_id)
                                                if _pd:
                                                    _pd["updates"] = list(
                                                        _d_as.get("target_keys") or [])
                                                    yield _pd
                                    elif (_d_lvl == _rdir.LEVEL_REDRAW and _rp_llm
                                          and _RR_OK):
                                        # T3：交 LLM 整图重画（**默认关**）。
                                        #   走 LLM 通道真实生成替代子图，再交给
                                        #   `plan_llm_redraw` 过**同一套 Q1~Q5 质量门** ——
                                        #   门禁不通过 ⇒ T4 停手，绝不"尽力而为落库"。
                                        #   ⚠️ 动作范围由 `llm_actions` 配置说了算
                                        #   （P4）：默认 "replace"（P3 行为逐字不变）；
                                        #   放开 skip/insert 后由解析层 + 计划层 +
                                        #   Q3 三道兜底（见 plan_llm_redraw docstring）。
                                        # ★ T3 的 replace 范围基准 = **全部非终态任务**
                                        #   （不只是 `target_keys`，也不只是
                                        #   `pending_tasks`）。
                                        #   理由：T3 的语义是"推翻任务划分重做
                                        #   整图"（v2 §4.10），**被替代的对象由
                                        #   LLM 自行决定**（它产出哪些替代任务，
                                        #   就替代哪些）。若这里传一个"编排侧猜
                                        #   出来的"窄集合（如只传 target_keys），
                                        #   范围锁定（`lineage.from ∈ failed`）
                                        #   就会把 LLM 的合法替代判成"越界" ——
                                        #   表现为"llm_redraw 开了但永远 T4，
                                        #   且日志里看不出是范围基准给窄了"。
                                        #   ⚠️ done 任务**不在**范围内：不变量 1
                                        #   （done 永不重跑）。
                                        _d_fail = []
                                        for _t3f in (_d_tasks or []):
                                            _k3f = str(_t3f.get("task_key") or "")
                                            _s3f = str(_t3f.get("status") or "")
                                            if _k3f and _s3f not in ("done", "failed",
                                                                   "cancelled",
                                                                   "canceled"):
                                                _d_fail.append(_k3f)
                                        if not _d_fail:
                                            _d_fail = list(_d_as.get("target_keys") or [])
                                        _d_raw = ""
                                        _d_perr = ""
                                        try:
                                            _d_tpl, _d_hint = _rdir.llm_redraw_prompt(
                                                goal or "", _d_tasks,
                                                directive=_d_text,
                                                allow_actions=_rp_llm_acts)
                                            _d_resp = llm_client.chat(
                                                [{"role": "user", "content": _d_tpl}],
                                                provider_id=provider_id,
                                                _intent="planner")
                                            _d_raw = ((_d_resp.get("choices") or [{}])[0]
                                      .get("message", {}) or {}).get("content", "")
                                            _d_data = (_AP._parse_json_block(_d_raw)
                                                       if _d_raw else None)
                                            _d_raw = (json.dumps(_d_data, ensure_ascii=False)
                                                      if isinstance(_d_data, dict)
                                                      else (_d_raw or ""))
                                        except Exception as e:
                                            _d_perr = ("LLM 调用失败：%s" % e)[:120]
                                        _d_dec = _rr.plan_llm_redraw(
                                            _d_tasks, _d_fail, llm_raw=_d_raw,
                                            parse=_rdir.parse_llm_plan,
                                            enabled=True, round_no=1,
                                            directive=_d_text, goal=goal or "",
                                            parse_error=_d_perr,
                                            allow_actions=_rp_llm_acts,
                                            validate=TaskQueue.validate_plan)
                                        # ★ P4：T3 决策记录（span + replan_decisions）。
                                        #   P3 期 T3 只有应用没有决策 span（评估的
                                        #   directive-decide 覆盖不到"画了什么"）——
                                        #   G6 纪律下 action≠none 的决策必须留痕。
                                        _d3_ms = 0
                                        if _spans:
                                            try:
                                                _d3_sid = _spans.open(
                                                    "replan", "t3-decide",
                                                    parent=_run_sid,
                                                    meta={"failed": len(_d_fail)})
                                                if _d3_sid:
                                                    _d3_meta = _rs.decision_meta(
                                                        _d_dec, round_no=1) \
                                                        if _RS_OK else {
                                                            "action": _d_dec.get("action"),
                                                            "level": _d_dec.get("level"),
                                                            "reason": _d_dec.get("reason"),
                                                            "signals": [],
                                                            "round": 1, "tokens": 0,
                                                            "latency_ms": 0}
                                                    try:
                                                        _d3_meta["gates"] = {
                                                            g: ("pass" if v else "fail")
                                                            for g, v in
                                                            (_d_dec.get("gates") or {}).items()
                                                            if g in ("Q1", "Q2", "Q3",
                                                                     "Q4", "Q5")}
                                                    except Exception:
                                                        pass
                                                    _spans.close(_d3_sid, "ok", _d3_meta)
                                                    _write_decision(
                                                        "t3_redraw", _d_dec,
                                                        gates=_d3_meta.get("gates") or {})
                                            except Exception:
                                                pass
                                        if _d_dec.get("action") == "replan":
                                            # ★ 落库顺序**先改下游 deps 再 create_plan**
                                            #   （同 P2 重量级）：deps 指向的新 key 此刻
                                            #   还不存在，但 `UPDATE` 不校验外键，而
                                            #   `create_plan` 会过滤"计划外 key" ——
                                            #   反序会把刚写的 t2_r1 依赖当场丢掉。
                                            _d_ins = 0
                                            try:
                                                # ★ P4：先 cancel 被 skip 的任务
                                                #   （LLM 判"其产出对下游非关键"）——
                                                #   顺序在 deps 更新**之前**：cancel
                                                #   不校验外键，而 kept 的 deps 已由
                                                #   计划层移除被跳 key，无悬空边。
                                                for _sk3 in (_d_dec.get("skip") or []):
                                                    for _t3s in (_d_tasks or []):
                                                        if (str(_t3s.get("task_key") or "")
                                                                == str(_sk3)):
                                                            TaskQueue.cancel(
                                                                conn, int(_t3s["id"]),
                                                                "计划修订：%s"
                                                                % str((_d_dec.get(
                                                                    "skip_reason") or {}
                                                                ).get(_sk3)
                                                                    or "输入非关键")[:200])
                                                            break
                                                for _kt3 in (_d_dec.get("kept") or []):
                                                    _kk3 = str(_kt3.get("key")
                                                              or _kt3.get("task_key")
                                                              or "")
                                                    if not _kk3:
                                                        continue
                                                    conn.execute(
                                                        "UPDATE agent_tasks SET deps=? "
                                                        "WHERE run_id=? AND task_key=? "
                                                        "AND status IN ('planned','ready')",
                                                        (json.dumps([str(d) for d in
                                                                     (_kt3.get("deps") or [])],
                                                                    ensure_ascii=False),
                                                         run_id, _kk3))
                                                conn.commit()
                                                TaskQueue.create_plan(
                                                    conn, run_id,
                                                    _d_dec.get("new_tasks") or [],
                                                    assigned_by="replanner",
                                                    conversation_id=conversation_id)
                                                _d_ins = len(_d_dec.get("new_tasks") or [])
                                            except Exception as _d_ex:
                                                # ⚠️ 不静默吞：观测旁路铁律允许"不阻断编排"，
                                                #   但**必须留痕** —— 否则"T3 开了却没落库"
                                                #   这类故障在日志里完全不可见（排障时
                                                #   只能靠猜）。
                                                _d_ins = 0
                                                try:
                                                    print("[replan] T3 落库失败：%s"
                                                          % str(_d_ex)[:160], flush=True)
                                                except Exception:
                                                    pass
                                            if _RS_OK:
                                                # ★ P4：插入（insert）任务单列 ——
                                                #   修订卡要能回答"多了什么"。
                                                #   ⚠️ config 可能是 dict（解析层
                                                #   产出）或 JSON 串（库行形状），
                                                #   两种都要认。
                                                _d_ins_keys = []
                                                for _x3 in (_d_dec.get("new_tasks")
                                                            or []):
                                                    _c3 = _x3.get("config")
                                                    if isinstance(_c3, str):
                                                        try:
                                                            _c3 = json.loads(_c3 or "{}")
                                                        except Exception:
                                                            _c3 = {}
                                                    _lin3 = (_c3 or {}).get("lineage") \
                                                        if isinstance(_c3, dict) else None
                                                    if (isinstance(_lin3, dict)
                                                            and str(_lin3.get("action")
                                                                    or "") == "insert"):
                                                        _d_ins_keys.append(
                                                            str(_x3.get("key") or ""))
                                                _pd3 = _rs.plan_revised_payload(
                                                    {"action": "replan",
                                                     "level": _rdir.LEVEL_REDRAW,
                                                     "reason": _d_dec.get("reason") or ""},
                                                    run_id=run_id)
                                                if _pd3:
                                                    _pd3["updates"] = list(_d_fail)
                                                    _pd3["added"] = [
                                                        str(x.get("key") or "")
                                                        for x in (_d_dec.get("new_tasks")
                                                                  or [])]
                                                    _pd3["inserted"] = _d_ins_keys
                                                    _pd3["skipped"] = [
                                                        str(k) for k in
                                                        (_d_dec.get("skip") or [])]
                                                    yield _pd3
                                            yield {"type": "progress", "kind": "progress",
                                                   "delta": "（自动编排）T3 整图重画："
                                                            "新增 %d 个替代任务（%s）"
                                                            % (_d_ins, _d_dec.get("reason")
                                                               or "")[:50]}
                                        else:
                                            # 质量门不过 ⇒ T4 停手（保持原计划，不落库）
                                            yield {"type": "progress", "kind": "progress",
                                                   "delta": "（自动编排）T3 重画被拦：%s"
                                                            % (_d_dec.get("reason") or "")[:80]}
                    except Exception:
                        pass
                # ── P4 replanning（2026-10-21，v2 §4.4）：健康巡检 + 提前收敛 ──
                #   挂点与 P3 指令消费同款：**主循环迭代边界**（ready_tasks 之前）——
                #   本批任务的产出刚全部落库，是"计划还健康吗/目标达成了吗"的
                #   天然检查点；不打断任何执行中的东西（本段运行时无 in-flight）。
                #   ⚠️ 三条纪律：
                #   ① 总闸 `replanning.enabled` + `health_probe`/`early_stop`
                #      分闸，默认全关 ⇒ 本段整体 no-op（**零行为变更**，P3 行为逐字保持）；
                #   ② 巡检只产信号不直接动作（S10 ⇒ T2-light 精修，仍走原地 UPDATE）；
                #   ③ 观测旁路铁律：整段 try/except，异常只丢记录不阻断编排。
                if _RH_OK and _rp_enabled and (_rp_hp or _rp_early):
                    try:
                        _hp_now = _t.time()
                        _hp_tasks = TaskQueue.tasks(conn, run_id)
                        # ── A. 提前收敛（先于巡检：它可能直接终结循环）──
                        if _rp_early:
                            _es_dec = _rh.early_stop_plan(_hp_tasks, enabled=True)
                            if _es_dec.get("action") == "early_stop":
                                # 决策留痕（span + replan_decisions，与 P1~P3 同点）
                                _es_rec = {"action": "early_stop", "level": "T0",
                                           "reason": _es_dec.get("reason") or "",
                                           "signals": []}
                                if _spans:
                                    try:
                                        _es_sid = _spans.open(
                                            "replan", "early-stop",
                                            parent=_run_sid,
                                            meta={"cancel": len(
                                                _es_dec.get("cancel_keys") or [])})
                                        if _es_sid:
                                            _spans.close(
                                                _es_sid, "ok",
                                                _rh.health_meta(_es_rec))
                                    except Exception:
                                        pass
                                _write_decision("early_stop", _es_rec)
                                # 取消剩余非 required 任务 + 轨迹记账（前端可见）
                                _es_cancel = [str(k) for k in
                                              (_es_dec.get("cancel_keys") or [])]
                                # ★ 进 card_data（"为什么少跑了几个任务"要能事后查）
                                _replan_events.append({
                                    "action": "early_stop",
                                    "reason": (_es_dec.get("reason") or "")[:300],
                                    "skipped": list(_es_cancel)[:8]})
                                if len(_replan_events) > 8:
                                    del _replan_events[:-8]
                                _early_stopped = True
                                _es_cancel_keys = list(_es_cancel)
                                for _tk4 in _hp_tasks:
                                    if (str(_tk4.get("task_key") or "") in _es_cancel
                                            and str(_tk4.get("status") or "")
                                            in ("planned", "ready")):
                                        TaskQueue.cancel(
                                            conn, int(_tk4["id"]),
                                            "目标已达成提前收敛（主动放弃非必需任务）")
                                        orch_tasks.append({
                                            "key": _tk4.get("task_key"),
                                            "title": _tk4.get("title"),
                                            "agent": _tk4.get("agent_id"),
                                            "status": "skipped", "latency_ms": 0,
                                            "retry_count": int(
                                                _tk4.get("retry_count") or 0),
                                            "summary_status": ""})
                                        subtasks.append({
                                            "key": _tk4.get("task_key"),
                                            "title": _tk4.get("title"),
                                            "agent": _tk4.get("agent_id") or "",
                                            "deps": [], "status": "skipped",
                                            "latency_ms": 0,
                                            "error": "目标已达成提前收敛（主动放弃）",
                                            "output": None,
                                            "retry_count": int(
                                                _tk4.get("retry_count") or 0),
                                            "summary_status": ""})
                                yield {"type": "progress", "kind": "progress",
                                       "delta": "（自动编排）目标已达成提前收敛："
                                                "必需产出全部完成，主动放弃 %d 个"
                                                "非必需任务（%s）"
                                                % (len(_es_cancel),
                                                   ",".join(_es_cancel[:5]))}
                                for _k7 in _es_cancel:
                                    yield {"type": "subtask", "key": _k7,
                                           "status": "skipped",
                                           "title": "主动放弃（目标已达成）",
                                           "agent": "", "deps": [],
                                           "retry_count": 0}
                                if _RS_OK:
                                    _pe4 = _rs.plan_revised_payload(
                                        {"action": "early_stop", "level": "T0",
                                         "reason": _es_dec.get("reason") or ""},
                                        run_id=run_id)
                                    if _pe4:
                                        _pe4["skipped"] = _es_cancel
                                        yield _pe4
                                break
                        # ── B. 健康巡检（S10；M4 停手优先于精修）──
                        if _rp_hp and _rh.probe_due(
                                len(done_items) - _hp_done_mark,
                                _hp_now - _hp_last_ts,
                                every_tasks=_rp_pe_tasks, every_sec=_rp_pe_sec):
                            _hp_done_mark = len(done_items)
                            _hp_last_ts = _hp_now
                            _hp_remain = sum(
                                1 for _t5 in _hp_tasks
                                if str(_t5.get("status") or "") in ("planned", "ready"))
                            _hp_left = (_rp_pe_budget - (_hp_now - _hp_t0)) \
                                if _rp_pe_budget > 0 else 0
                            # LLM 版巡检（health_probe_llm，默认关；+1 次轻量调用）
                            _hp_verdict = None
                            if _rp_hpllm:
                                try:
                                    _hp_tpl, _ = _rh.llm_health_prompt(
                                        goal or "", _hp_tasks,
                                        done_summaries=[
                                            str((it.get("summary") or {}).get(
                                                "summary") or "")[:120]
                                            for it in done_items[-5:]])
                                    _hp_resp = llm_client.chat(
                                        [{"role": "user", "content": _hp_tpl}],
                                        provider_id=provider_id, _intent="planner")
                                    _hp_raw = ((_hp_resp.get("choices") or [{}])[0]
                                               .get("message", {}) or {}).get(
                                                   "content", "")
                                    _hp_verdict, _hp_perr = _rh.parse_llm_health(
                                        _hp_raw)
                                    if _hp_perr:
                                        _hp_verdict = None   # 不可解释 ⇒ 不用
                                except Exception:
                                    _hp_verdict = None
                            _hp_dec = _rh.health_probe(
                                done_items, _hp_tasks, enabled=True,
                                # ⚠️ 窗口 ≠ 节奏：M1 要求样本 ≥3，若把 window 绑成
                                #   probe_every_tasks，设成 1 时 M1 永不触发（refine 静默失效）。
                                window=max(int(_rp_pe_tasks or 0), _rh.M1_MIN_WINDOW),
                                latencies_ms=list(_done_lats[-max(3, _rp_pe_tasks):]),
                                remaining_tasks=_hp_remain,
                                budget_left_sec=_hp_left,
                                llm_verdict=_hp_verdict)
                            # 决策留痕（含 none —— "为什么不动图"同等重要）
                            #   ⚠️ replan_decisions 的写入**不依赖** span 开关 ——
                            #   span 可关（观测降级），决策记录是 SQL 聚合的数据源，
                            #   两者生命周期不同（G6 完整性 vs 观测成本）。
                            if _spans:
                                try:
                                    _hp_sid = _spans.open(
                                        "replan", "health-decide",
                                        parent=_run_sid,
                                        meta={"remaining": _hp_remain})
                                    if _hp_sid:
                                        _spans.close(_hp_sid, "ok",
                                                     _rh.health_meta(_hp_dec))
                                except Exception:
                                    pass
                            _write_decision("health", _hp_dec)
                            _hp_act = str(_hp_dec.get("action") or "none")
                            # ★ 进 card_data：`none` 也要留（"为什么没动"与"为什么动"同等重要）
                            _replan_events.append({
                                "action": _hp_act,
                                "reason": (_hp_dec.get("reason") or "")[:300]})
                            if len(_replan_events) > 8:
                                del _replan_events[:-8]
                            if _hp_act == "stop":
                                # M4 ⇒ S9 语义：该停，不重画。block 剩余任务后
                                # break（与预算护栏同口径，汇总如实记 partial）。
                                _m4_stopped = True
                                for _tk5 in _hp_tasks:
                                    if str(_tk5.get("status") or "") in ("planned",
                                                                         "ready"):
                                        TaskQueue.block(
                                            conn, int(_tk5["id"]),
                                            "预计耗时超时间预算（M4 巡检）")
                                yield {"type": "progress", "kind": "progress",
                                       "delta": "（自动编排）健康巡检 M4：%s"
                                                % (_hp_dec.get("reason") or "")[:100]}
                                break
                            elif _hp_act == "refine":
                                # S10 ⇒ T2-light 原地精修：把健康发现注入**剩余**
                                # 任务的 context（UPDATE，不追行、不改拓扑）。
                                _hp_applied = 0
                                for _tk6 in _hp_tasks:
                                    if str(_tk6.get("status") or "") not in ("planned",
                                                                             "ready"):
                                        continue
                                    try:
                                        _hp_ctx = str(_tk6.get("context") or "")
                                        _hp_note = (
                                            "\n【重规划 r1·巡检精修】%s。请按此调整"
                                            "后续执行重点。" %
                                            (_hp_dec.get("reason") or "")[:300])
                                        conn.execute(
                                            "UPDATE agent_tasks SET context=? "
                                            "WHERE id=?",
                                            ((_hp_ctx + _hp_note)[:1000],
                                             int(_tk6["id"])))
                                        _hp_applied += 1
                                    except Exception:
                                        pass
                                if _hp_applied:
                                    conn.commit()
                                    yield {"type": "progress", "kind": "progress",
                                           "delta": "（自动编排）健康巡检 S10：%s"
                                                    % (_hp_dec.get("reason") or "")[:100]}
                                    if _RS_OK:
                                        _pe5 = _rs.plan_revised_payload(
                                            {"action": "replan",
                                             "level": _rh.LEVEL_LIGHT,
                                             "reason": _hp_dec.get("reason") or ""},
                                            run_id=run_id)
                                        if _pe5:
                                            _pe5["updates"] = [
                                                str(t.get("task_key") or "")
                                                for t in _hp_tasks
                                                if str(t.get("status") or "")
                                                in ("planned", "ready")]
                                            yield _pe5
                                    continue
                    except Exception:
                        pass
                # ★ 早停开时：同批里若既有必需又有非必需任务，本轮**只派必需任务**
                #   （否则可选任务与最后一个必需任务同批跑完 ⇒ 早停永远无事可做）。
                #   关早停时 `defer_optional=False` ⇒ 行为逐字节不变。
                ready = TaskQueue.ready_tasks(conn, run_id, defer_optional=bool(_rp_early))
                # ★ 2026-10-29（P0-1）：**派发前剔除 Agent 不可解析的任务**（第三道防线）。
                #
                #   为什么必须在派发处拦：`create_plan` 已在校验（第二道），但历史计划、
                #   `strict=False` 路径、以及"计划生成后被停用/改名"的时序竞争仍会漏进来。
                #   漏进来之后 `sub.execute_stream(forced_intent=tk['agent_id'])` 会让
                #   `registry.get()` 回落「通用问答Agent」（tools=0）—— 任务照跑照标 done，
                #   但一个工具都没调。实测 287 任务里 69 个（24%）如此，指标层面看不出来。
                #
                #   处置：**不执行，直接标 failed 并写明原因**。宁可明确失败也不静默降质
                #   （对齐 Claude Code：subagent 的 tools 全无法解析时明确报错，不空跑）。
                #   空 agent 名不拦 —— 执行期 `forced_intent=None` 走意图识别，是合法用法。
                _blocked_agents = []
                if ready:
                    _kept = []
                    for _tk in ready:
                        _aid = str(_tk.get("agent_id") or "").strip()
                        if not _aid:
                            _kept.append(_tk)
                            continue
                        try:
                            _adef, _aok, _ahint = self.registry.resolve(_aid)
                        except Exception:
                            _adef, _aok, _ahint = None, True, ""   # 解析器异常时不拦（保持旧行为）
                        if _aok:
                            _kept.append(_tk)
                            continue
                        _why = "Agent 无法解析，任务未执行：" + (_ahint or _aid)
                        try:
                            TaskQueue.fail(conn, _tk["id"], _why[:500])
                        except Exception:
                            pass
                        _blocked_agents.append({"key": _tk.get("task_key") or "",
                                                "agent": _aid, "reason": _ahint or ""})
                    if _blocked_agents:
                        # 让用户在编排卡片里**看得见**，而不是只写在库里
                        try:
                            yield {"type": "progress", "kind": "progress", "delta": (
                                "（编排）%d 个子任务因 Agent 无法解析而未能执行：%s"
                                % (len(_blocked_agents),
                                   "、".join(sorted({b["agent"] for b in _blocked_agents}))))}
                        except Exception:
                            pass
                        ready = _kept
                if not ready:
                    # ★ P1 replanning（2026-10-21，v2 §4.6）：收敛点决策记录。
                    #   有 pending 但无 ready ⇒ 剩余任务被 failed 的失效传播堵死。
                    #   P1 无重画能力（T2 差量重画属 P2，v2 §7），此处**恒 action=none**，
                    #   但 S5/S6/S7 信号与"为什么不重画"必须留痕（G6）。
                    if _RS_OK:
                        try:
                            _t_dec0 = _t.time()
                            _stall_tasks = TaskQueue.tasks(conn, run_id)
                            _stall_dec = _rs.decide_on_stall(done_items, _stall_tasks)
                            _dec_ms = int((_t.time() - _t_dec0) * 1000)
                            if _spans:
                                _pend = sum(1 for _t2 in _stall_tasks
                                            if _t2["status"] in ("planned", "ready"))
                                _rsid = _spans.open("replan", "stall-decide",
                                                    parent=_run_sid,
                                                    meta={"pending": _pend})
                                if _rsid:
                                    _spans.close(_rsid, "ok",
                                                 _rs.decision_meta(_stall_dec,
                                                                   latency_ms=_dec_ms))
                            # ★ P4：决策记录落 replan_decisions（与 span 同点）
                            _write_decision("stall", _stall_dec,
                                            latency_ms=_dec_ms)
                        except Exception:
                            pass
                    # ── P2 replanning（2026-10-21，v2 §4.10）：差量重画 ──
                    #   放在 P1 留痕之后、P0-3 全量 block 之前：**先试着局部修图，
                    #   修不了才走原来的"全部 block + break"**（原逻辑一行未改，
                    #   是本段 return/continue 之后的 fallback）。
                    #   ⚠️ 三条纪律：
                    #   ① 总闸 `replanning.enabled` 默认 False ⇒ `_redraw_dec` 恒 none，
                    #      本段整体是 no-op ⇒ **零行为变更**（P1 的默认行为逐字保持）；
                    #   ② 观测/救援旁路铁律：整段 try/except，异常只丢记录不阻断编排；
                    #   ③ 重画成功 ⇒ `continue`（下一轮 ready_tasks 自然出现新任务），
                    #      **不改循环结构**（v1 §4.3 纪律）。
                    _redraw_dec = None
                    if _RR_OK and _rp_enabled and _rp_on_stall:
                        try:
                            _rd_tasks = TaskQueue.tasks(conn, run_id)
                            _failed_rows = [t for t in _rd_tasks
                                            if str(t.get("status") or "") == "failed"]
                            if _failed_rows:
                                _t_rd0 = _t.time()
                                # 失败指纹历史（无进展检测用）。
                                #   ⚠️ **必须排除正在被判定的那一行**：历史表来自
                                #   当前 agent_tasks 快照，而失败任务本身就在快照里 ——
                                #   若把它算进历史，首次失败就会"自己匹配自己"
                                #   ⇒ 每次都误判无进展 ⇒ T2 永不生效（2026-10-21
                                #   行为探针 B/C 场景实测抓到的真 bug）。
                                #   正确口径：历史 = **别的**失败行（含同 key 的上一次
                                #   失败痕迹，由 T1 补跑写回的 retry_count 区分）。
                                _fp_hist = {}
                                for _t3 in _rd_tasks:
                                    _k3 = str(_t3.get("task_key") or "")
                                    if str(_t3.get("status") or "") == "failed" and _k3:
                                        try:
                                            _fp = "%s|%s" % (
                                                str(_t3.get("error_class") or ""),
                                                _rs.norm_error_text(
                                                    _t3.get("error") or ""))
                                            _fp_hist.setdefault(_k3, []).append(_fp)
                                        except Exception:
                                            pass
                                _cur_fail = None
                                if _rp_noprog and _failed_rows:
                                    _f0 = _failed_rows[0]
                                    _ck = str(_f0.get("task_key") or "")
                                    _cfp = "%s|%s" % (
                                        str(_f0.get("error_class") or ""),
                                        _rs.norm_error_text(_f0.get("error") or "")
                                        if _RS_OK else str(_f0.get("error") or ""))
                                    # 剔除自身这一次（末位同值项），再并入
                                    # **进程内重画台账**（同 key 原地重派 ⇒ 库快照
                                    # 只有一个 key 一行，历史必须来自台账）。
                                    _hist = list(_fp_hist.get(_ck) or [])
                                    if _hist and _hist[-1] == _cfp:
                                        _hist.pop()
                                    _hist.extend(list(_redraw_hist.get(_ck) or []))
                                    _fp_hist[_ck] = _hist
                                    _cur_fail = (_ck, str(_f0.get("error_class") or ""),
                                                 str(_f0.get("error") or ""))
                                _redraw_dec = _rr.plan_redraw(
                                    _rd_tasks,
                                    [str(t.get("task_key") or "") for t in _failed_rows],
                                    reason_by_key={str(t.get("task_key") or ""):
                                                   str(t.get("error") or "")[:200]
                                                   for t in _failed_rows},
                                    round_no=_redraw_rounds + 1,
                                    enabled=True,
                                    light=_rp_light and not _rp_heavy,
                                    skip_leaf=_rp_skip,
                                    max_rounds=_rp_rounds,
                                    expand_ratio=_rp_ratio,
                                    failed_history=_fp_hist,
                                    current_fail=_cur_fail,
                                    validate=TaskQueue.validate_plan)
                                _rd_ms = int((_t.time() - _t_rd0) * 1000)
                                # 决策记录（含 action=none 的"为什么不重画"）
                                _rd_gates = {}
                                if _spans:
                                    _rd_sid = _spans.open("replan", "redraw-decide",
                                                          parent=_run_sid,
                                                          meta={"failed": len(_failed_rows),
                                                                "round": _redraw_rounds + 1})
                                    if _rd_sid:
                                        _rd_meta = _rs.decision_meta(_redraw_dec,
                                                                    round_no=_redraw_rounds + 1,
                                                                    latency_ms=_rd_ms) \
                                            if _RS_OK else {"action": _redraw_dec.get("action"),
                                                            "level": _redraw_dec.get("level"),
                                                            "reason": _redraw_dec.get("reason"),
                                                            "signals": [], "round": _redraw_rounds + 1,
                                                            "tokens": 0, "latency_ms": _rd_ms}
                                        try:
                                            _rd_meta["gates"] = {g: ("pass" if v else "fail")
                                                                 for g, v in
                                                                 (_redraw_dec.get("gates") or {}).items()
                                                                 if g in ("Q1", "Q2", "Q3", "Q4", "Q5")}
                                        except Exception:
                                            pass
                                        _spans.close(_rd_sid, "ok", _rd_meta)
                                        _rd_gates = _rd_meta.get("gates") or {}
                                # ★ P4：决策记录落 replan_decisions（与 span 同点）
                                _write_decision("redraw", _redraw_dec,
                                                round_no=_redraw_rounds + 1,
                                                gates=_rd_gates, latency_ms=_rd_ms)

                                _rd_act = str(_redraw_dec.get("action") or "none")
                                if _rd_act == "replan":
                                    # ── P3 确认卡（v2 §4.8，默认关）──
                                    #   开启 `user_confirm_redraw` 时，重画**执行前**
                                    #   暂停并等用户应答；超时/非法 ⇒ 维持原计划继续。
                                    #   ⚠️ 默认关 ⇒ 本段整体 no-op（P2 行为逐字不变）。
                                    if _RCFM_OK and _rp_confirm and conversation_id:
                                        try:
                                            _cp = _rcfm.build_payload(
                                                _redraw_dec, run_id=run_id,
                                                round_no=_redraw_rounds + 1,
                                                ttl_sec=_rp_cttl)
                                            _cid6 = _rcfm.open_(conversation_id, _cp,
                                                                  ttl_sec=_rp_cttl)
                                            if _cid6:
                                                yield dict(_cp, confirm_id=_cid6)
                                                _rs6 = _rcfm.wait_for(
                                                    conversation_id, poll_s=1.0)
                                                if str(_rs6.get("action") or "") \
                                                        != _rcfm.ACTION_APPROVE:
                                                    # 维持原计划：不改图、不推进轮次，
                                                    #   只把"曾有一次重画被否决/超时"落留痕。
                                                    yield {"type": "progress",
                                                           "kind": "progress",
                                                           "delta": "（自动编排）重画未执行：%s"
                                                                    % (_rs6.get("reason") or "")}
                                                    _rd_act = "none"
                                                    _redraw_dec = None
                                                else:
                                                    yield {"type": "progress",
                                                           "kind": "progress",
                                                           "delta": "（自动编排）用户已批准重画"}
                                        except Exception:
                                            pass
                                if _rd_act == "replan":
                                    _applied = 0
                                    if _rp_light and not _rp_heavy:
                                        # T2-轻：**原地重派**（UPDATE，不追行 ——
                                        #   agent_tasks 对 (run_id, task_key) 无唯一约束，
                                        #   同 key 追行会让 ready_tasks 派发两次）。
                                        for _u in (_redraw_dec.get("updates") or []):
                                            try:
                                                TaskQueue.retry(conn, int(_u.get("id")))
                                                conn.execute(
                                                    "UPDATE agent_tasks SET context=?, "
                                                    "retry_count=COALESCE(retry_count,0)+1, "
                                                    "error='' WHERE id=?",
                                                    (str(_u.get("context") or "")[:1000],
                                                     int(_u.get("id"))))
                                                _t1_retried.add(str(_u.get("key") or ""))
                                                # 台账记账：把这次失败指纹存下来，
                                                # 使"同因第 2 次 ⇒ T4"在同 key 重派下真正可判
                                                _uk = str(_u.get("key") or "")
                                                try:
                                                    _redraw_hist.setdefault(_uk, []).append(
                                                        "%s|%s" % (
                                                            str(_failed_rows[0].get("error_class") or "")
                                                            if _failed_rows else "",
                                                            _rs.norm_error_text(
                                                                str(_failed_rows[0].get("error") or ""))
                                                            if _RS_OK else ""))
                                                except Exception:
                                                    pass
                                                _applied += 1
                                            except Exception:
                                                pass
                                        conn.commit()
                                    else:
                                        # T2-重：新 key 追行 + 下游 deps 重映射。
                                        #   顺序**先改 deps 再 create_plan**：deps 指向的
                                        #   新 key 此刻还不存在，但 `UPDATE` 不校验外键，
                                        #   而 `create_plan` 会过滤"计划外 key" —— 反序
                                        #   会把刚写的 t2_r1 依赖当场丢掉。
                                        try:
                                            for _kt in (_redraw_dec.get("kept") or []):
                                                _kk = str(_kt.get("key")
                                                          or _kt.get("task_key") or "")
                                                _nd = [str(d) for d in (_kt.get("deps") or [])]
                                                if not _kk:
                                                    continue
                                                conn.execute(
                                                    "UPDATE agent_tasks SET deps=? "
                                                    "WHERE run_id=? AND task_key=? "
                                                    "AND status IN ('planned','ready')",
                                                    (json.dumps(_nd, ensure_ascii=False),
                                                     run_id, _kk))
                                            conn.commit()
                                            TaskQueue.create_plan(
                                                conn, run_id,
                                                _redraw_dec.get("new_tasks") or [],
                                                assigned_by="replanner",
                                                conversation_id=conversation_id)
                                            _applied = len(_redraw_dec.get("new_tasks") or [])
                                        except Exception:
                                            _applied = 0
                                    if _applied:
                                        _redraw_rounds += 1
                                        # 用户可见：reasoning 进度 + subtask 重派轨迹
                                        yield {"type": "progress", "kind": "progress",
                                               "delta": "（自动编排）执行中重规划 %s：%s"
                                                        % (_redraw_dec.get("level"),
                                                           _redraw_dec.get("reason"))}
                                        for _k5 in (_redraw_dec.get("retry_keys") or []):
                                            yield {"type": "subtask", "key": _k5,
                                                   "status": "run",
                                                   "title": "重规划后重派", "agent": "",
                                                   "deps": [], "retry_count": 1}
                                        if _RS_OK:
                                            _pe = _rs.plan_revised_payload(_redraw_dec,
                                                                          run_id=run_id)
                                            if _pe:
                                                _pe["updates"] = [str(u.get("key") or "")
                                                          for u in (_redraw_dec.get("updates") or [])]
                                                _pe["new_tasks"] = [str(t.get("key") or "")
                                                                   for t in (_redraw_dec.get("new_tasks") or [])]
                                                _pe["dropped"] = [str(k) for k in
                                                                  (_redraw_dec.get("dropped") or [])]
                                                yield _pe
                                        continue        # 下一轮 ready_tasks 自然派发
                                elif _rd_act == "skip":
                                    # T1.5：叶子失效任务主动跳过（决策留痕，不改终态 ——
                                    #   failed 是终态，skip 只是"明确标记"而非状态变更）
                                    yield {"type": "progress", "kind": "progress",
                                           "delta": "（自动编排）%s" % (_redraw_dec.get("reason") or "")}
                        except Exception:
                            pass
                    # P0-3 补（2026-09-19，端到端取证）：被阻塞的子任务**必须进入轨迹**。
                    # 此前只 `block()` 不记账 → 「t2 失败 ⇒ t3/t4 阻塞」在卡片上完全不可见
                    # （plan 只剩已执行的 2 条，状态仍报 full）。此处与 budget_hit 分支同口径
                    # 补记 status="partial"（前端 `.rc` 子任务行按 partial 渲染为「部分完成」）。
                    for tk in TaskQueue.tasks(conn, run_id):
                        if tk["status"] in ("planned", "ready"):
                            TaskQueue.block(conn, tk["id"], "依赖任务失败，无法推进")
                            _rt = int(tk.get("retry_count") or 0)
                            orch_tasks.append({"key": tk.get("task_key"), "title": tk.get("title"),
                                               "agent": tk.get("agent_id"), "status": "partial",
                                               "latency_ms": 0, "retry_count": _rt,
                                               "summary_status": "partial"})
                            subtasks.append({"key": tk.get("task_key"), "title": tk.get("title"),
                                             "agent": tk.get("agent_id") or "", "deps": [],
                                             "status": "partial", "latency_ms": 0,
                                             "error": "依赖任务失败，无法推进",
                                             # ★ F-3：输入不展示；本步未执行故 output=None。
                                             "output": None,
                                             "retry_count": _rt, "summary_status": "partial"})
                    break
                # T8：并行执行全部就绪任务（≤_ORCH_MAX_WORKERS）；worker 只执行子管道收集事件，
                # 主线程统一落库 + SSE 转发。Task 7：worker 内再经 task_pool 独立线程跑子任务以支持超时。
                _deps_map = {}
                for tk in ready:
                    tkey = tk.get("task_key") or "t"
                    ttitle = tk.get("title") or tkey
                    _deps = tk.get("deps") or []
                    if isinstance(_deps, str):
                        try:
                            _deps = json.loads(_deps) or []
                        except Exception:
                            _deps = []
                    _deps_map[tkey] = [str(d) for d in _deps]
                    yield {"type": "subtask", "key": tkey, "status": "run", "title": ttitle,
                           "agent": tk.get("agent_id") or "", "deps": _deps_map[tkey],
                           # P1：补跑重派时该值 >0 ⇒ 前端 run 态即可见重试徽章
                           # （v1 §3.2「T1 用户可见性 = subtask 事件 retry_count+1」）
                           "retry_count": int(tk.get("retry_count") or 0)}
                    yield {"type": "agent", "status": "run", "name": tkey, "display_name": ttitle,
                           "intent": intent, "hil_level": hil_level}
                _exec_pool = _TPE(max_workers=min(len(ready), _max_workers))
                _task_pool = _TPE(max_workers=min(len(ready), _max_workers))
                # 2026-09-26（用户要求）：子任务内容**就地实时输出**，不再"最后统一输出"。
                #  旧实现：worker 把 token/reasoning/tool 攒进 `evs`，主循环在 future **完成后**才
                #  `for ev in evs: yield ev` —— 子任务执行期间界面一片空白，完成瞬间一次性涌出，
                #  用户看到的就是"所有子任务的总结堆在最后"。现在 worker 边产边入队，主循环边收边吐，
                #  事件自身的 `key`/`name` 前缀（`tkey:`）保证前端把它们归到**对应子任务的卡片**下。
                _evq = _queue.Queue()
                _hb = {}   # P0-7：子任务活性心跳表 {task_key: 最近产出时刻}（_worker 停滞超时用）
                # ★★ 2026-10-30（长任务治理，最关键的一处）：**子任务最新产出快照**。
                #   为什么必须有它（真库归因：agent_tasks 76 条 failed 里 **63 条**是
                #   `timeout（240s 无产出）`，占 83%，且集中在 design 这类长推理 Agent）：
                #     超时分支原本写 `last_res = (tkey, ttitle, False, "", [], _stall, ...)`
                #     —— payload 是**空字符串**，把子任务已经产出的几千字整块丢掉。
                #   后果不是"少留点字"，而是**下游汇总误判这个子任务什么都没做** ⇒
                #   整批降级为"（计划已执行，但无成功交付物）"（conv 514 实证）。
                #   行业依据（OpenAI Agents SDK）：命中上限不许静默，要返回**标明 partial
                #   的结构化结果**；丢弃产出等于把"超时"伪装成"没干活"。
                #   `_hb` 与 `_hb_text` 必须**同一时刻**更新：一个判"是否还活着"，
                #   一个留"活到哪儿了"；只留前者就只能在超时后一无所知。
                _hb_text = {}   # {task_key: 已累积的正文}
                # 快照上限：超过就不再刷新（保留已存的那份，而不是清空）。
                # 取值 200KB ≈ 6 万汉字，远超单个子任务的实际正文（`report_in_chars` 默认 24000）；
                # 上限只为防"异常子任务无限吐字"把内存打满，不作为质量约束。
                _hb_text_cap = 200_000
                # 就地导入而非复用外层 `_th`：`_th` 是 `:579` 那个函数的**局部**导入，
                # 本函数作用域看不到它（同一文件不同函数，名称不共享）。
                _import_threading = __import__("threading")
                _hb_lock = _import_threading.Lock()
                _orch_offloads = {}   # 共享产物工作区：{task_key: (offload_id, 字符数)}（下游按 id 取全文）
                # ★ 2026-11-02（改进点②后半）：下游是否**真的读了**上游完整交付物。
                #   `{task_key: {"fetched": bool, "up_off": 可取回份数}}`
                #   为什么需要：给下游的摘要必然是有损的（900 字符 + 协议结论）。
                #   原设计给了 offload 引用 + "摘要不够就取全文"的指引，但**取不取全凭模型自觉**，
                #   而"没取"在汇总里完全不可见 ⇒ 汇总读起来像"信息完整"。
                #   行业判据：Google ADK「compiled view + 按名引用」成立的前提是
                #   **取用有据可查**；Anthropic 则要求交接内容"足以判断"。
                #   本表不改变任何产出，只把"仅凭摘要下结论"这件事**显式带到汇总与评审面前**。
                _sub_meta = {}
                # ★ 2026-11-20（conv 999999952 实证）：子任务里 ask_user 发出的 clarify_ask
                #   事件此前在 `_run_subtask` 的事件 switch 中**没有分支 ⇒ 被静默丢弃**；
                #   而 done 的 clarify_asked 只把任务标成 pending，worker 又按普通失败重试
                #   （t5 重试 2 次），最终模型改写成"请你确认"的散文，卡片永远出不来。
                #   这里显式收集"等用户"信号，等整批收敛后由**编排层发唯一一张卡**。
                #   key = task_key，value = {questions, title, kind}；只写一次（首次中断优先）。
                _orch_pending = {}
                _orch_pending_lock = _import_threading.Lock()
                # 工具调用计数（★ 2026-11-20）：此前 card.exec.tools 硬写 []，
                # 前端「🛠 0 工具调用」与 1661 帧里的 198 次真实调用严重不符。
                _orch_tool_counts = {}
                _orch_probe_caps = 0   # 命中"定位类工具次数上限"的次数
                _orch_val_stalls = 0   # 命中"校验停滞"的次数

                def _drain():
                    """取出队列里**已到达**的子任务事件；把**连续的 token 合并成一条**再吐。

                    2026-09-26（用户同意"按建议优化"）：实时转发让事件量随 token 数线性上涨
                    （实测一段两阶段编排有 89 条 token 事件）。前端已有 rAF 合帧，但**传输量**还在。
                    这里在服务端先合一次帧：同一 `(key, round)` 的连续 token 合并 `delta`，
                    协议与前端**都不用改**（前端本来就是"累加 delta 到正文"），延迟上限 = 主循环的
                    50ms 空转窗口（见下方 sleep），肉眼不可辨。
                    ⚠️ 只合并**签名相同**的连续 token：带 key/round 的事件混在一起时若跨签名合并，
                    会把某个子任务的内容算到另一个头上。
                    """
                    nonlocal _orch_probe_caps, _orch_val_stalls
                    _now = []
                    try:
                        while True:
                            _now.append(_evq.get_nowait())
                    except _queue.Empty:
                        pass
                    _buf = None
                    for _e in _now:
                        if _e.get("type") == "tool":
                            _tk = str(_e.get("key") or "main")
                            _orch_tool_counts[_tk] = _orch_tool_counts.get(_tk, 0) + 1
                            _rs = str(_e.get("result") or "")
                            if "【检索次数上限】" in _rs:
                                _orch_probe_caps += 1
                            if "【校验停滞，已短路】" in _rs:
                                _orch_val_stalls += 1
                        if _e.get("type") == "token":
                            _sig = (_e.get("key"), _e.get("round"))
                            if _buf is None:
                                _buf = dict(_e); _buf["_sig"] = _sig
                            elif _buf["_sig"] == _sig:
                                _buf["delta"] = (_buf.get("delta") or "") + (_e.get("delta") or "")
                            else:
                                _buf.pop("_sig", None); yield _buf
                                _buf = dict(_e); _buf["_sig"] = _sig
                        else:
                            if _buf is not None:
                                _buf.pop("_sig", None); yield _buf; _buf = None
                            yield _e
                    if _buf is not None:
                        _buf.pop("_sig", None); yield _buf

                try:
                    _futs = {_submit_with_ctx(_exec_pool, _worker, tk, _task_pool): tk for tk in ready}
                    _pending = set(_futs)
                    while _pending:
                        # ① 先把已入队的子任务事件实时吐出去（合帧后吐；这是"就地输出"的关键）
                        for _e in _drain():
                            yield _e
                        # ② 再收已完成的 future；本轮没有完成项就短睡让出 CPU
                        _done_now = [f for f in _pending if f.done()]
                        if not _done_now:
                            _t.sleep(0.05)
                            continue
                        for _fut in _done_now:
                            _pending.discard(_fut)
                            tk = _futs[_fut]
                            tkey, ttitle, tk_ok, sub_res, evs, _t_err, _t_lat, _tok, _summary, _off_id = _fut.result()
                            if _off_id:
                                # 共享产物工作区：run 级 {task_key: (offload_id, 字符数)}，
                                # 后续派发的下游子任务在上下文快照里拿到引用（见 build_subtask_context）
                                _orch_offloads[tkey] = (_off_id, len(str(sub_res or "")))
                            # ⚠️ 这里**不再** `for ev in evs: yield ev`（那些事件已由 ① 实时吐出；
                            #    再吐一遍会重复渲染）。`evs` 仍随返回值带出，仅供调试/兼容。
                            if tk_ok:
                                # ★ 2026-11-10（可中断）：中断期间**不把半截产出记成 done**。
                                #   机制：worker 的协作式探针在收到 cancelled 后会 break，
                                #   于是带着"前段已生成内容"正常返回（tk_ok=True）。
                                #   若照旧调 complete ⇒ DB 里变 done ⇒ 下次 resume 判 reuse
                                #   ⇒ **半截内容被当成完整交付物**，用户永远拿不到补齐的那版。
                                #   故：内容仍进 done_items（供汇总/正文展示），但任务行保持
                                #   cancelled（resume 会重排队），条目状态标 partial。
                                _tk_cancelled = False
                                try:
                                    _tk_cancelled = bool(_interrupt_hit)
                                except Exception:
                                    _tk_cancelled = False
                                if not _tk_cancelled:
                                    TaskQueue.complete(conn, tk["id"], sub_res or "（子任务已产出流式内容）",
                                                       {"summary": sub_res[:300], "score": len(sub_res)},
                                                       latency_ms=_t_lat)
                                # Task 9：上游快照携带协议摘要（partial 以 summary.status 标记；Task 10 汇总消费）
                                done_items.append({"task_key": tkey, "title": ttitle,
                                                   "agent_id": tk.get("agent_id"), "result": sub_res,
                                                   "status": ("partial" if _tk_cancelled else "done"),
                                                   "summary": _summary,
                                                   "result_offload_id": _off_id or 0,
                                                   "proto_status": (_summary or {}).get("status")})
                                # ★ P4：M4 滑动窗口的耗时样本（只收 done 的 ——
                                #   失败任务的耗时长尾含超时，会把"平均耗时"抬成
                                #   噪声；口径同基线报告的 latency 统计）。
                                try:
                                    _done_lats.append(int(_t_lat or 0))
                                except Exception:
                                    pass
                            else:
                                # ★ 2026-11-27：超时已请求协作式取消 ⇒ 任务行保持 cancelled，
                                #   不能再被 fail() 覆写成 failed（resume 据此重排队）。
                                from agent.orch_timeout import was_timeout_cancelled as _was_cancel
                                if not _was_cancel(conn, tk["id"]):
                                    TaskQueue.fail(conn, tk["id"], _t_err or "子任务未产生输出")
                                # ★ P1 replanning（2026-10-21，v2 §4.6）：任务失败点
                                #   判定 + 决策记录。每次失败落一条 kind=replan span
                                #   （**含 action=none** —— "为什么不补跑"与"为什么补跑"
                                #   同等重要，对标 OpenAI DR 停止原因显式 log）；T1 命中
                                #   则同 key 补跑一次（S3'：timeout/transient/internal，
                                #   排除 interrupted —— 真库 50/58 失败是 reap_stuck_runs
                                #   孤儿标记、run 已终止归 resume，补跑无意义）。
                                #   观测旁路铁律：整段 try/except，失败只丢记录不阻断。
                                if _RS_OK:
                                    try:
                                        _t_dec0 = _t.time()
                                        _ecls_m = (_fc_main.classify(_t_err, ok=False)
                                                   if _FC_MAIN_OK else "internal")
                                        _dec = _rs.decide_on_failure(
                                            tkey, _t_err, _ecls_m,
                                            retry_once=_retry_once,
                                            already_t1=(tkey in _t1_retried))
                                        if (_dec.get("action") == "retry"
                                                and _dec.get("retry_keys")):
                                            # 同 key 补跑一次：failed→ready + retry_count+1。
                                            # release_deps **不调**（任务未完成）；下轮迭代
                                            # ready_tasks 自然重新派发（done/failed 事件带
                                            # 新 retry_count ⇒ 前端徽章可见，v1 §3.2 口径）。
                                            TaskQueue.retry(conn, tk["id"])
                                            try:
                                                # ★ 原子自增而非读-改-写：worker 与主循环
                                                #   共享同一 tk dict（ready_tasks 返 dict、
                                                #   按引用进 future），读到的值通常已同步，
                                                #   但该共享是**隐式**契约 —— 原子 SQL 让
                                                #   计数不依赖它（实测：3 连败场景
                                                #   worker 重试×2 + T1×1 = retry_count 3）。
                                                conn.execute(
                                                    "UPDATE agent_tasks SET retry_count="
                                                    "COALESCE(retry_count,0)+1 WHERE id=?",
                                                    (tk["id"],))
                                                conn.commit()
                                            except Exception:
                                                pass
                                            _t1_retried.add(tkey)
                                            yield {"type": "progress", "kind": "progress",
                                                   "delta": "（自动编排）%s 失败为可重试类（%s），自动补跑一次"
                                                   % (ttitle, _ecls_m)}
                                        _dec_ms = int((_t.time() - _t_dec0) * 1000)
                                        if _spans:
                                            _rsid = _spans.open(
                                                "replan", "t1-decide:%s" % tkey,
                                                parent=_run_sid, meta={"task": tkey})
                                            if _rsid:
                                                _spans.close(
                                                    _rsid, "ok",
                                                    _rs.decision_meta(_dec, latency_ms=_dec_ms))
                                        # ★ P4：决策记录落 replan_decisions（与 span 同点）
                                        # ★ 2026-11-04（conv 990403 实证）：source 不能硬编码
                                        #   "t1_fail" —— t2 的失败决策也被记成 t1_fail，
                                        #   审计里看不出"哪个任务在反复失败"。按任务键拼接。
                                        _write_decision("%s_fail" % tkey, _dec,
                                                        latency_ms=_dec_ms)
                                    except Exception:
                                        pass
                            # Task 7：子任务 token 记账写回 agent_tasks.token_count + run 累计
                            if _tok:
                                try:
                                    conn.execute("UPDATE agent_tasks SET token_count=? WHERE id=?",
                                                 (_tok, tk["id"]))
                                    conn.commit()
                                except Exception:
                                    pass
                                run_tokens += _tok
                            executed_count += 1
                            TaskQueue.release_deps(conn, run_id, tkey)
                            # Task 14：子任务元数据（重试次数 + 协议摘要 status）供前端徽章展示
                            _rc = int(tk.get("retry_count") or 0)
                            _sm_status = (_summary or {}).get("status") if isinstance(_summary, dict) else None
                            # 2026-09-26：**给用户看的一句话摘要**（与上面喂给下游的 `summary` 分开）。
                            #  原先前端直接把 `summary.summary`（= 子 Agent 输出原文前 N 字）显示在卡片上，
                            #  而那段开头是"一、对上游意图识别结果的承接"这类**内部交接语**，还被硬截 60 字。
                            #  这里只换"展示那份"，`done_items` 里的协议摘要原样不动（下游承接靠它）。
                            try:
                                from services.subtask_protocol import ui_summary as _ui_sum
                                _ui_summary = _ui_sum(sub_res)
                            except Exception:
                                _ui_summary = ""
                            # ★ 2026-11-05（conv 990461 实测）：T1 补跑会用同一 key
                            #   再执行一遍，旧逻辑直接 append ⇒ t1 在 card_data.plan
                            #   里出现两次（5 个任务显示成 6 条），失败计数随之虚高。
                            #   按 key 覆盖：计划轨迹每个任务只保留最后一次终态。
                            orch_tasks[:] = [x for x in orch_tasks if x.get("key") != tkey]
                            orch_tasks.append({"key": tkey, "title": ttitle,
                                               "agent": tk.get("agent_id"),
                                               "status": "done" if tk_ok else "failed",
                                               "latency_ms": _t_lat,
                                               "token_count": _tok,
                                               "retry_count": _rc,
                                               "summary": _summary if isinstance(_summary, dict) else None,
                                               "ui_summary": _ui_summary,
                                               "summary_status": _sm_status})
                            # P0-2：子任务轨迹实时事件（done/failed）+ 轨迹持久化
                            # ★ E-1（2026-10-14 米爸问「步骤节点有显示具体执行内容、
                            #   输入输出吗」）：补 `input` / `output` 两个字段。
                            #   实测（会话 9360 / run535，5 个子任务）：
                            #     · 完整产出 `agent_tasks.result` 合计 **36,696 字**
                            #       （t1=9021 / t2=9900 / t3=6176 / t4=7015 / t5=4584）
                            #     · 而 subtasks 只带了 `ui_summary` ⇒ 界面**仅展示 214 字（0.6%）**
                            #     · 输入 `agent_tasks.context` 合计 357 字，**完全没进 card_data**
                            #   ⇒ 中间层「每个子任务自己产出了什么」既没进 card_data、也没进正文，
                            #     用户看不到执行过程，也无法把正文内容回溯到具体环节。
                            #   修法：把 input/output 一并带上（tk 来自 `SELECT *`，两列都在）。
                            #   ⚠️ `output` **不截断** —— 用户明确要求"点开能看完整产出"；
                            #      截断会让"查看完整产出"变成看不全，反而不如不给。
                            #      代价是 card_data 变大（实测单条约 +7~10KB），SQLite 无压力。
                            subtasks[:] = [x for x in subtasks if x.get("key") != tkey]
                            subtasks.append({"key": tkey, "title": ttitle, "agent": tk.get("agent_id") or "",
                                             "deps": _deps_map.get(tkey, []),
                                             "status": "done" if tk_ok else "failed",
                                             # 落库这份也带用户向摘要：否则**刷新历史会话**时前端只能回退到
                                             # 内部交接语（老数据显示"承接上游…"会让人以为没改）
                                             "ui_summary": _ui_summary,
                                             # ★ F-3：只传输出。米爸明确「只显示输出结果，输入暂不
                                             #   展示（工具执行除外）」⇒ 不再往 card_data 塞 input。
                                             #   （E-1 那版传了 input，已被本条覆盖。）
                                             "output": (sub_res or "").strip() or None,
                                             "latency_ms": _t_lat, "error": _t_err or None,
                                             "token_count": _tok,
                                             "retry_count": _rc,
                                             "summary": _summary if isinstance(_summary, dict) else None,
                                             "summary_status": _sm_status,
                                             # ★ 2026-11-20：子任务用过的技能（钉在环节上，
                                             #   历史回放时前端据此标技能徽章）。
                                             "skills": (_sub_meta.get(tkey) or {}).get("skills") or []})
                            yield {"type": "subtask", "key": tkey, "status": "done" if tk_ok else "failed",
                                   "title": ttitle, "agent": tk.get("agent_id") or "",
                                   "skills": (_sub_meta.get(tkey) or {}).get("skills") or [],
                                   "latency_ms": _t_lat, "error": _t_err or None,
                                   "token_count": _tok,
                                   "retry_count": _rc,
                                   "summary": _summary if isinstance(_summary, dict) else None,
                                   # ⚠️ 时间线卡片读的是**这个事件**（不是 orch_tasks）——2026-09-26 首版把
                                   #    ui_summary 只加在 orch_tasks 上，真机验收时事件里根本没这个键（实测踩到）。
                                   #    展示用"面向用户的一句"，协议 summary 同时保留给下游承接。
                                   "ui_summary": _ui_summary,
                                   # ★ F-3：实时事件同样只带 output（输入不展示）——
                                   #   否则实时播放与刷新后历史路径的数据集不一致。
                                   "output": (sub_res or "").strip() or None,
                                   "summary_status": _sm_status}
                            yield {"type": "agent", "status": "done", "name": tkey, "display_name": ttitle,
                                   "intent": intent, "hil_level": hil_level}
                    # 收尾 drain：最后一个子任务可能在"检测到完成"之后仍有事件入队（极小竞态），
                    # 不吐干净会丢尾部输出 —— 用户抱怨的"放在最后统一输出"不能变成"干脆不输出"。
                    # （同样走 _drain() 合帧，避免收尾又冒出一串单 token 事件）
                    for _e in _drain():
                        yield _e
                finally:
                    # Task 7：task_pool 不等待超时后台线程（wait=False）；exec_pool 线程均已返回
                    try:
                        _task_pool.shutdown(wait=False)
                    except Exception:
                        pass
                    try:
                        _exec_pool.shutdown(wait=True)
                    except Exception:
                        pass
            # Task 7：预算护栏——未执行任务在汇总轨迹中记为 partial（含 blocked 原因）
            if budget_hit:
                try:
                    for _tk in TaskQueue.tasks(conn, run_id):
                        if _tk["status"] == "blocked" and (_tk.get("error") or "") == "预算超限":
                            orch_tasks.append({"key": _tk.get("task_key"), "title": _tk.get("title"),
                                               "agent": _tk.get("agent_id"),
                                               "status": "partial", "latency_ms": 0,
                                               "retry_count": int(_tk.get("retry_count") or 0),
                                               "summary_status": "partial"})
                            subtasks.append({"key": _tk.get("task_key"), "title": _tk.get("title"),
                                             "agent": _tk.get("agent_id") or "", "deps": [],
                                             "status": "partial", "latency_ms": 0, "error": "预算超限",
                                             # ★ F-3：输入不展示；预算超限未执行故 output=None。
                                             "output": None,
                                             "retry_count": int(_tk.get("retry_count") or 0),
                                             "summary_status": "partial"})
                except Exception:
                    pass
            # 4) 汇总（P1-1 总结节点）
            # P0-2：phase=summarizing —— 区分"任务执行中崩"与"汇总中崩"：
            #   后者所有子任务都已 done，**不该重跑任务**，只需重做汇总。
            try:
                from agent.orch_checkpoint import touch as _ck_sm
                _ck_sm(conn, run_id, "summarizing")
            except Exception:
                pass
            # T8：编排汇总前批量挂写操作确认队列——子任务暂存的写请求统一转人工确认（失败不阻断汇总）
            _queued_write = 0
            try:
                from services.artifact_materializer import batch_queue_confirmations
                _qconn = get_db()
                try:
                    _queued_write = batch_queue_confirmations(
                        _qconn, run_id, conversation_id=int(conversation_id or 0))
                finally:
                    _qconn.close()
            except Exception:
                _queued_write = 0
            if _queued_write:
                yield {"type": "progress", "kind": "progress",
                       "delta": f"（自动编排）{_queued_write} 个写操作进入人工确认队列，确认后统一生效"}
            # ★★ 2026-11-18（R2 续跑汇总回填）：**必须在构造汇总输入之前**。
            #   续跑「只重做汇总」时主循环一次都不进 ⇒ done_items 恒空 ⇒
            #   汇总退化成「（计划已执行，但无成功交付物）」（msg#6986 实证）。
            #   仅 resume 路径回填：正常轮次里「上轮已 done 的任务」不该被当成本轮交付物
            #   （那会把旧结论冒充新产出）。
            if resume_run_id:
                try:
                    _n_bf = _backfill_done_items(conn, int(resume_run_id), done_items)
                    if _n_bf:
                        yield {"type": "progress", "kind": "progress",
                               "delta": "（续跑）已从库中回填 %d 个已完成子任务（交付物 %.1f 千字），"
                                        "参与本轮汇总" % (
                                            _n_bf,
                                            sum(len(str(x.get("result") or ""))
                                                for x in done_items) / 1000.0)}
                except Exception:
                    pass
            # Task 10：汇总消费结构化摘要——agg_status 三态聚合（全 full → full；有 partial/failed → partial）
            # + 构造汇总输入：优先用协议 summary（summary 文本 + artifacts 标题 + evidence）组织每节；
            #   无 summary 的子任务（旧数据）回退原 result 文本（兼容）。失败不阻断汇总。
            _agg_status, _missing_keys, _sum_items = "full", [], list(done_items)
            # ★ 2026-11-10（可中断）：中断会让 `pending_count` 立刻归零（任务全 cancelled），
            #   主循环于是**在顶部检查之前就退出** ⇒ `_interrupt_hit` 会一直是 False，
            #   用户随即收到一条"已完成"的假结论。故这里补一次终态判定：
            #   只要 checkpoint 停在 interrupted/cancelled，本轮就必须按"被停下"收尾。
            if not _interrupt_hit:
                try:
                    if _int_stop(None, run_id):
                        _interrupt_hit = True
                except Exception:
                    pass
            try:
                from services import subtask_protocol as _sp
                _summaries = []
                for _it in done_items:
                    _sm = _it.get("summary")
                    if isinstance(_sm, dict) and _sm.get("status") in _sp.STATUS_VALUES:
                        _summaries.append(_sm)
                    else:  # 旧数据（无协议 summary）→ normalize_text 兼容解析
                        try:
                            # ★ 2026-10-13（B1-2）：传入该任务的**执行状态**，
                            #   让 normalize_text 能把"已知失败但正文非空"也判 failed。
                            #   _it.get("status") 是 agent_tasks.status 的同名字段（done_items 元素）。
                            _summaries.append(_sp.normalize_text(
                                _it.get("result"), task_status=_it.get("status")))
                        except Exception:
                            _summaries.append(dict(_sp.DEFAULT_SUMMARY))  # 保守：视作 partial
                if _summaries:
                    _agg_status = _sp.summarize_status(_summaries)
                _missing_keys = [_it["task_key"] for _it in done_items
                                 if (isinstance(_it.get("summary"), dict)
                                     and _it["summary"].get("status") in ("partial", "failed"))]
                _sum_items = []
                for _it in done_items:
                    _sm = _it.get("summary")
                    if isinstance(_sm, dict) and str(_sm.get("summary") or "").strip():
                        _sec = _sm.get("summary")
                        # ★ 2026-11-02（改进点②）：**仅凭摘要下结论**必须显式可见。
                        #   该子任务有上游 offload 全文可取却一次没取 ⇒ 它看到的只有
                        #   有损摘要。此提示进汇总输入（评审也会读到），
                        #   避免"看起来信息完整、实则有损"的假象。
                        try:
                            _mt = _sub_meta.get(str(_it.get("task_key") or "")) or {}
                            if _mt.get("up_off") and not _mt.get("fetched"):
                                _sec += ("\n⚠️ 本子任务未取回上游完整交付物（%d 份可取），"
                                         "其结论仅基于摘要，可能不完整"
                                         % int(_mt.get("up_off") or 0))
                        except Exception:
                            pass
                        _arts = _sm.get("artifacts") or []
                        if _arts:
                            _sec += "\n交付物：" + "；".join(
                                f"{a.get('kind')}《{a.get('title')}》({a.get('ref')})" for a in _arts[:10])
                            # ★ 2026-10-14（#17）：把**结构体检未通过**的交付物显式带出来。
                            #   目的与 basis/claims 一致：**呈现而非过滤** —— 用户要知道
                            #   哪份报告"没有结论段"、哪条需求"不可测"，而不是收到一份
                            #   看起来完整、实则没法验收的东西。
                            #   ⚠️ 校验器不可用（degraded / checked=0）时**一个字都不加**。
                            try:
                                from services.artifact_validator import (
                                    validate_artifact as _av2)
                                _weak = []
                                # ★ 2026-10-14 通用性修正：协议里的 artifact 条目
                                #   **没有正文字段**（只有 kind/title/ref）⇒
                                #   直接送进校验器会**每条都报「内容为空」**（假红）。
                                #   ⇒ 回落到该子任务的**完整交付物正文**。
                                for _a in _arts[:10]:
                                    _ak2 = str(_a.get("kind") or "")
                                    _src2 = _a
                                    if not any(str(_a.get(k) or "").strip()
                                               for k in ("content", "text", "body",
                                                         "markdown", "value")):
                                        _src2 = dict(_a)
                                        _bd = str(_it.get("result") or "").strip()
                                        if _bd:
                                            _src2["content"] = _bd
                                    _r2 = _av2(_ak2, _src2)
                                    if int(_r2.get("checked") or 0) > 0 and not _r2.get("ok"):
                                        # ⚠️ 「无正文可校验」是**不可判定**，不是缺陷 ——
                                        #   不得报成"结构体检未通过"（那会让用户误以为格式错）
                                        _iss = _r2.get("issues") or []
                                        if _iss and "**内容为空**" not in _iss[0]:
                                            _weak.append("%s《%s》：%s"
                                                         % (_ak2, _a.get("title"), _iss[0]))
                                if _weak:
                                    _sec += ("\n⚠️ 交付物结构体检未通过（格式问题，不影响内容）："
                                             + "；".join(_weak[:3]))
                            except Exception:
                                pass
                        _evs = _sm.get("evidence") or []
                        if _evs:
                            # ★ 2026-10-13 §08：按 basis 分档呈现，**不给引用的排在前面**。
                            #   目的不是"过滤掉低可信的"（那是拿未经验证的标签决定内容去留），
                            #   而是让读者**一眼看出哪些结论可回查、哪些是模型断言**。
                            #   顺序：verified → derived → asserted；组内保持原序。
                            _ORD = {"verified": 0, "derived": 1, "asserted": 2}
                            _ev_sorted = sorted(
                                _evs, key=lambda e: _ORD.get(str(e.get("basis") or "asserted"), 2))
                            _sec += "\n证据：" + "；".join(
                                "%s:%s" % (e.get("source"), e.get("ref"))
                                + ("[%s]" % e.get("basis") if e.get("basis") else "[无basis]")
                                for e in _ev_sorted[:10])
                            # 分档小结：让"有 N 条无引用断言"这类风险**在汇总里显形**，
                            # 而不是埋进 JSON 里等人自己去翻。
                            _nb = sum(1 for e in _evs
                                      if str(e.get("basis") or "asserted") == "asserted")
                            if _nb and _nb >= len(_evs):
                                _sec += ("\n⚠️ 上述依据均为**模型断言（无可复核引用）**，"
                                         "请勿直接作为验收依据")
                            elif _nb:
                                _sec += "\n（其中 %d 条为无引用断言）" % _nb
                        _rks = _sm.get("risks") or []
                        if _rks:
                            _sec += "\n风险/待确认：" + "；".join(
                                f"[{r.get('level')}]{r.get('title')}" for r in _rks[:5])
                        # ★ 2026-10-14（批次三 #16）：关键结论分档呈现。
                        #   目的与 evidence 的 basis 一致：**呈现而非过滤** ——
                        #   `to_verify` 是模型主动声明"这条我没底"，把它显式带出来，
                        #   用户才知道哪几条不能直接拿去验收。
                        #   ⚠️ 无 claims 时**一字不加**（提示词/正文逐字节不变）。
                        _cls_ = _sm.get("claims") or []
                        if _cls_:
                            _KLAB = {"fact": "已核实", "inference": "推断",
                                     "to_verify": "待验证"}
                            _ORDC = {"fact": 0, "inference": 1, "to_verify": 2}
                            _cs = sorted(_cls_, key=lambda c: _ORDC.get(
                                str(c.get("kind") or "to_verify"), 2))
                            _sec += "\n关键结论：" + "；".join(
                                "%s%s" % (
                                    "【%s】" % _KLAB.get(str(c.get("kind") or "to_verify"),
                                                        "待验证"),
                                    (("[%s] " % c["subject"]) if c.get("subject") else "")
                                    + str(c.get("text") or "")[:80])
                                for c in _cs[:6])
                            _ntv = sum(1 for c in _cls_
                                       if str(c.get("kind") or "to_verify") == "to_verify")
                            if _ntv:
                                _sec += "\n（其中 %d 条为**待验证**结论，引用前请自行核实）" % _ntv
                        # 2026-09-19 conv 370 实测：原实现**用摘要替换**完整交付物 → 汇总只看到
                        # ~250 字符/子任务（`plan_summary` 实测输入仅 1,072 tokens，而 t1/t2/t3
                        # 交付物原文合计 12,998 字符）→ 报告只能如实写「交付物在约束条件处截断」。
                        # 摘要是**结构化索引**（状态/风险/证据/交付物清单），不该取代交付物正文 ——
                        # 改为「摘要 + 完整交付物」，超长由 `_head_tail_clip` 按预算统一头尾采样。
                        _body = str(_it.get("result") or "").strip()
                        _mit = dict(_it)
                        _mit["result"] = (_sec + ("\n\n【完整交付物】\n" + _body if _body else ""))
                        _sum_items.append(_mit)
                    else:
                        _sum_items.append(_it)  # 兼容旧数据：回退原 result 文本
            except Exception:
                _agg_status, _missing_keys, _sum_items = "full", [], list(done_items)
            # ★★ 2026-11-20（conv 999999952 实证）：编排层**统一收口"等用户"**。
            #   子任务里的 ask_user / 写前确认会在 `_run_subtask` 登记到 `_orch_pending`，
            #   但不直接发卡（5 个子任务同问会弹 5 张）。整批收敛后在这里只发一张卡、
            #   落一次 pending_clarify，并结束本轮 —— 不再做汇总/评审/最终生成。
            #   为什么必须早于摘要：摘要会把"请确认"写成散文正文（实测 t5 重试 2 次后
            #   就是这么收场的），用户既看不到卡也无法作答。
            if _orch_pending:
                _pk = sorted(_orch_pending)[0]
                _pi = _orch_pending[_pk]
                _pqs = [dict(q) for q in (_pi.get("questions") or []) if isinstance(q, dict)]
                if not _pqs:
                    _pqs = [{"id": "q_wait_user", "question": "请确认后继续本次建模",
                             "options": ["继续", "取消"], "allow_custom": True}]
                _pkind = str(_pi.get("kind") or "clarify")
                _pdone = [str(t.get("title") or t.get("task_key") or "")
                          for t in (orch_tasks or []) if str(t.get("status")) == "done"]
                _pcontent = ("⏸ **暂停等你确认**（来自子任务 %s）：%s\n\n"
                             "本批已完成：%s。回答后我会继续未完成的部分。"
                             % (_pk, str((_pqs[0] or {}).get("question") or "")[:300],
                                "、".join(_pdone[:5]) or "无"))
                _pmid = 0
                try:
                    _pmid = self._persist_clarify(
                        conversation_id, user_input, intent, branch, attachments,
                        forced_intent, skill_name, team, _pqs, content=_pcontent) or 0
                except Exception as _pe:
                    print("[orch_clarify] 落库失败：%r" % (_pe,), flush=True)
                yield {"type": "clarify_ask", "questions": _pqs, "intent": intent,
                       "title": ("❓ 执行中需要你确认" if _pkind == "clarify"
                                 else "❓ 写入前需要你确认"),
                       "message": str(user_input)[:200],
                       "source": str(_pi.get("source") or "ask_user"),
                       "task_key": _pk}
                yield {"type": "done", "data": {
                    "ok": True, "clarify_asked": True, "intent": intent,
                    "content": _pcontent, "msg_type": "clarify", "usage": {},
                    "questions": _pqs, "message_id": _pmid,
                    "clarify_source": str(_pi.get("source") or "ask_user")}}
                return
            # ── P0-3 补（2026-09-19，端到端取证）：**未完成子任务必须反映到聚合状态** ──
            # 上一段只统计 `done_items`（成功交付物）→ 失败/阻塞的子任务被整体忽略。
            # 实测（会话 360，4 子任务）：t2 超时两次 → failed，t3/t4 依赖失败 → blocked，
            # 卡片却报 `orchestrated_status="full"`、`quality_gate_gaps=[]` ——
            # 与「失败被记成成功」完全同类，只是发生在「子任务失败」这一支而非「反思未通过」那一支。
            # 此处以本轮 `orch_tasks`（done/failed/partial 全量）为准做「只降不升」修正，
            # 并把未完成子任务并入缺失清单 → 汇总文本与卡片徽章同步可见。
            _st_all = [str(t.get("status") or "") for t in orch_tasks]
            if _st_all:
                if any(s == "failed" for s in _st_all):
                    _hard = "partial" if any(s == "done" for s in _st_all) else "failed"
                elif any(s == "partial" for s in _st_all):
                    _hard = "partial"
                else:
                    _hard = "full"
                _rank = {"full": 2, "partial": 1, "failed": 0}
                if _rank.get(_hard, 2) < _rank.get(_agg_status, 2):
                    _agg_status = _hard
                # ⚠️ 循环变量**必须**避开 `_t`：本函数顶部有 `import time as _t`（L26），
                # 下方还用 `_t.time()` 算 latency。曾用 `for _t in orch_tasks` 把 `_t` 重绑成
                # 任务字典 → 函数尾部 `_t.time()` 抛 AttributeError: 'dict' object has no attribute 'time'
                # → 被外层 except 兜住静默回落单 Agent（编排跑了 543s 却落单 Agent 卡片）。
                # 实测 2026-09-19（会话 362）；静态守卫 = tools/verify/verify_orchestration_e2e.py 的 G0
                # （`--static-only`，live/check-only 每次自动先跑）。
                # ★ P4：`skipped`（提前收敛主动放弃）**不算缺失** —— 它是
                # "没必要做"，不是"没做成"（early_stop 的设计核心，见上）。
                for _tk in orch_tasks:
                    if (_tk.get("status") not in ("done", "skipped")
                            and _tk.get("key") not in _missing_keys):
                        _missing_keys.append(_tk.get("key"))
            # ★ 2026-11-10（可中断）：被用户中断的批次**一律降为 partial**（只降不升）。
            #   为什么必须在这里动：中断把任务置 cancelled ⇒ 上面的 `_st_all` 里
            #   出现 cancelled 但既不是 failed 也不是 partial，`_hard` 仍算 full ⇒
            #   卡片会显示"✅ 完整"，而实际有一半子任务没跑 —— 与"失败被记成成功"同族。
            if _interrupt_hit:
                if len(done_items) > 0:
                    _agg_status = "partial" if _agg_status == "full" else _agg_status
                else:
                    _agg_status = "failed"
                if "用户中断" not in _missing_keys:
                    _missing_keys.append("用户中断")
            # ★ Task #43：summary span —— 覆盖「三态聚合构造 + LLM 汇总 + 预算标注」。
            #   这是单次 LLM 调用里输入最大的一段（_summarize_plan 吃全部交付物），
            #   慢/贵主要都在这里，没有 span 就只能从事件流秒表反推。
            #   parent=_run_sid：后段（summary/reflection/views）在时间上被 run span
            #   覆盖（run 收口于最末 done yield 前）⇒ 挂 run 下，total_ms=plan+run
            #   才等于端到端墙钟；与 run 并列成根会把后段双算一遍（e2e 实测 777.8s
            #   vs 实际 648.3s）。
            _sum_sid = _spans.open("summary", "汇总", parent=_run_sid) if _spans else 0
            try:
                from workflows import FlowExecutor as _FE
                if len(done_items) >= 2:
                    orch_content = _FE()._summarize_plan(_sum_items, plan, provider_id)
                else:
                    orch_content = "\n\n".join(
                        f"## {it.get('title')}\n{(it.get('result') or '').strip()}" for it in done_items) \
                        or "（计划已执行，但无成功交付物）"
            except Exception:
                # 汇总不可用（异常）→ 拼接降级。2026-09-20：原硬编码 `[:400]` 会把每个交付物
                # 砍到 **400 字符**（比正常路径的 500 还狠），与"交付物必须带结论"直接冲突。
                # 改为复用正常路径同一套预算（`_summarize_item_budget` + 头尾采样），
                # 保证「LLM 汇总失败」这条降级路的交付质量不塌方。
                try:
                    from workflows.planner import FlowPlannerMixin as _FPM
                    _fb_cap = _FPM._summarize_item_budget(len(done_items))
                    _fb_clip = _FPM._head_tail_clip
                except Exception:
                    _fb_cap, _fb_clip = 1600, None
                if _fb_clip:
                    orch_content = "\n\n".join(
                        f"## {it.get('title')}\n{_fb_clip(it.get('result') or '', _fb_cap)}"
                        for it in done_items)
                else:
                    # 仅当 `workflows.planner` 整体不可导入（近乎不可达）时走到这里。
                    # 仍复用同一预算值，**不留任何独立的硬编码小上限**（原先此处是 `[:400]`，
                    # 比正常路径 500 还狠 —— 留着就会成为下一轮"交付物缺结论"的隐患源）。
                    _fbc = _fb_cap if _fb_cap > 0 else 10 ** 9
                    orch_content = "\n\n".join(
                        f"## {it.get('title')}\n{(it.get('result') or '')[:_fbc]}" for it in done_items)
            # Task 7：预算受限 → 汇总内容标注 partial（前端可识别「部分子任务未执行」）
            if budget_hit:
                orch_content += "\n\n（因预算限制部分子任务未执行）"
            # ★ 2026-11-10（可中断）：中断必须写进**交付正文**，不能只靠 SSE 事件。
            #   用户回头在会话历史里看到的只有消息正文；若正文写"编排执行失败"或
            #   干脆没有说明，事后没人知道"这是我自己停的、还能接着跑"。
            if _interrupt_hit:
                _ins_line = ""
                try:
                    _ins_line = (_int_ins(conn, run_id) or "").strip()
                except Exception:
                    _ins_line = ""
                orch_content = (orch_content or "").strip()
                orch_content += ("\n\n---\n**本次编排已被中断**（用户主动停止）。"
                                 "已完成的 %d 个子任务结果已保留；未完成的 %d 个子任务已停止，"
                                 "不会继续消耗额度。%s"
                                 "可调用「继续编排」接着跑（未完成任务会被重新排队）%s。"
                                 % (len(done_items),
                                    len([t for t in (orch_tasks or [])
                                         if str(t.get("status") or "") not in ("done", "skipped")]),
                                    ("中断时记录的补充指令：%s。" % _ins_line) if _ins_line else "",
                                    "，补充指令会注入到被重排任务的上下文" if _ins_line else ""))
            # ★ P4：提前收敛 ⇒ 汇总内容显式标注（"主动战略放弃"≠"没做完"——
            #   与 partial 的区分是 early_stop 的设计核心：用户要知道剩下的
            #   任务是**没必要做**，不是**没做成**）。
            if _early_stopped:
                orch_content += ("\n\n（目标已达成提前收敛：必需产出全部完成，"
                                 "剩余 %d 个非必需任务主动放弃）"
                                 % len(_es_cancel_keys))
            # ★ P4：M4 巡检停手 ⇒ 与预算护栏同口径标注（S9 语义）。
            if _m4_stopped:
                orch_content += ("\n\n（健康巡检：预计剩余耗时超时间预算，"
                                 "未派发子任务已标记，提前进入汇总）")
            if _spans and _sum_sid:
                _spans.close(_sum_sid, "ok", {"items": len(done_items),
                                              "agg_status": _agg_status})
            # Task 10：agg_status != full → 显式标注「编排部分完成」+ reasoning 事件（状态同时写入 card_data）
            # ★ 2026-10-20（用户报"编排大量失败"，实查会话 9565）：**partial ≠ 缺失/失败**。
            #   旧文案把 `_missing_keys`（= 自报 partial + failed 的并集）一律写成
            #   「N 个交付物缺失/失败」——真库实测 t1—t5 全部自报 partial
            #   （交付物**已产出**：artifacts 齐全、正文完整存库，只是存在未验证环节：
            #   乱码未挂接 / 未调校验器 / 知识库未命中），质量评审 LLM 照抄头部文案，
            #   写出"编排显示 t1—t5 五个交付物缺失/失败"的缺口报告——交付物明明都在，
            #   用户看到的就是"编排大量失败"。措辞必须区分三态：failed 才叫失败，
            #   partial 是"部分完成（存在未验证环节）"，文案与 card_data 同口径。
            # ═══════════════════════════════════════════════════════════════════
            # ★ 2026-10-22（米爸「是否重跑需要一个健全的机制」）：
            #   partial **病因分类 + 自动补齐**（默认开）。
            #
            # 为什么不能"partial 就重跑"（真数据取证，会话 9587 的 6 个子任务）：
            #   · t1/t2 自报 partial，但 risks.advice 是「请用户明确方法论 / 补充规格书」
            #     ⇒ 缺的是**用户输入**，重跑必然得到同一份结果（blocked，不补）；
            #   · t3/t5 自报 partial，真实原因是「工具轮次耗尽，sysml_v2_validate 一次未调用」
            #     ⇒ 执行中断 + **有靶子**（补跑只需跑一次校验），能改变结果（transient，补）。
            #   ⇒ 判准不是"partial 多严重"，而是**"有没有靶子"**。6 个里只需补 2 个，
            #     省掉 4 个无效重跑的 token。
            #
            # 标杆：Claude Code「stop_reason 七值 → 五种处置」（先分类再动作）+ Stop hook 否决权；
            #       LangGraph pending writes（已完成一律复用）；AutoGPT boundedness（每维有天花板）。
            # 四道闸：子任务 ≤2 次（D3）/ run ≤5 次 / token 预算 / 墙钟 + 空转。
            # 整段 try 兜住：补齐失败只丢补齐，**绝不阻断汇总**。
            # ═══════════════════════════════════════════════════════════════════
            _fill_verdicts, _fill_filled, _fill_patch = [], [], {}
            try:
                from core.config import get as _cfg_fl
                from agent import partial_policy as _pp
                _fl_on = True
                try:
                    _fl_on = bool(_cfg_fl("agent", "fill_enabled", True))
                except Exception:
                    _fl_on = True
                if _agg_status != "full" and _fl_on:
                    # ① 收集未完成子任务：done_items 里自报非 full 的 ＋ orch_tasks 里没跑完的
                    _inc, _seen_k = [], set()
                    for _it in done_items:
                        _sm_f = _it.get("summary")
                        _st_f = (_sm_f.get("status") if isinstance(_sm_f, dict) else None) \
                                or _it.get("proto_status")
                        if _st_f in ("partial", "failed"):
                            _inc.append(_it)
                            _seen_k.add(str(_it.get("task_key") or ""))
                    for _t_f in orch_tasks:
                        _k_f = str(_t_f.get("key") or "")
                        if str(_t_f.get("status") or "") not in ("done", "skipped") and _k_f not in _seen_k:
                            _inc.append({"key": _k_f, "title": _t_f.get("title"),
                                         "status": _t_f.get("status")})
                    # ② 分类（判据优先级：外部锚 > 自报）
                    _fill_verdicts = [_pp.classify_partial(x) for x in _inc
                                      if (x.get("key") or x.get("task_key"))]
                    if _fill_verdicts:
                        _fc = _pp.summarize_causes(_fill_verdicts)
                        # ★ evidence_thin：无 missing 也无 risks 的项，其分类是**保守兜底**
                        #   而非确有证据。必须显式说出来 —— 否则用户会以为"系统查过了，
                        #   确实只是质量不足"，实际是"判据不够，只能按最安全的口径判"。
                        _thin = sum(1 for _v_t in _fill_verdicts
                                    if _v_t.get("evidence_thin"))
                        yield {"type": "progress", "kind": "progress",
                               "delta": ("（自动编排）未完成子任务病因分类：执行中断 %d / 客观缺口 %d / "
                                         "待用户输入 %d / 质量不足 %d%s"
                                         % (_fc["transient"], _fc["gap"],
                                            _fc["blocked"], _fc["quality"],
                                            ("（其中 %d 项无 missing/risks，按最保守口径判定）"
                                             % _thin) if _thin else ""))}
                    # ③ 决策（四道闸 + 下游覆盖闸）
                    try:
                        _mp_t = int(_cfg_fl("agent", "fill_max_per_task", 2))
                    except Exception:
                        _mp_t = 2
                    try:
                        _mx_t = int(_cfg_fl("agent", "fill_max_tasks", 2))
                    except Exception:
                        _mx_t = 2
                    # 先取任务行：既供决策算"下游覆盖"，也供后面补跑复用（只查一次）
                    _rows_f = {}
                    try:
                        for _t_r in TaskQueue.tasks(conn, run_id):
                            _rows_f[str(_t_r.get("task_key") or "")] = _t_r
                    except Exception:
                        _rows_f = {}
                    # ★ 下游覆盖闸（真机实测 2026-10-22）：t2「生成 BDD 骨架」自报 partial
                    #   「本轮未调用校验器」，而 t3 的任务定义就是「运行 sysml_v2_validate 并修复」——
                    #   t2 的"未校验"是**编排设计上交给下游的一步**，补跑 t2 = 重复劳动
                    #   （实测单次 250s + 全量 token，产出还与 t3 重复）。
                    #   只对 gap 生效：transient（中断）即使有下游也要补，否则下游仍拿不到产出。
                    _covered_f = set()
                    try:
                        for _k_c, _t_c in _rows_f.items():
                            if str(_t_c.get("status") or "") != "done":
                                continue
                            try:
                                _deps_c = json.loads(_t_c.get("deps") or "[]")
                            except Exception:
                                _deps_c = []
                            for _d_c in (_deps_c or []):
                                _covered_f.add(str(_d_c))
                    except Exception:
                        _covered_f = set()
                    # ★ 子任务级 attempt 记账（2026-10-22，D5 落地，**零表结构改动**）：
                    #   直接复用既有 `agent_tasks.retry_count` —— 该字段已存在且 replanning(T1)
                    #   就在用它。语义统一为「这个子任务总共被重试过几次」：
                    #     · 好处：补齐与 replanning 共享同一个天花板，不会出现
                    #       「replanning 补 1 次 + 补齐再补 2 次」的合计超限；
                    #     · 代价：若 replanning 已补过，本轮的补齐次数会相应减少 —— 这正是收敛的本意。
                    _used_per_task = {}
                    for _k_u, _t_u in _rows_f.items():
                        try:
                            _used_per_task[_k_u] = int(_t_u.get("retry_count") or 0)
                        except Exception:
                            _used_per_task[_k_u] = 0
                    _dec_f = _pp.decide_fill(_fill_verdicts, used_run=0,
                                             max_per_task=_mp_t, max_tasks=_mx_t,
                                             used_per_task=_used_per_task,
                                             covered=_covered_f)
                    _fill_stop = _dec_f.get("stop") or ""
                    _plan_f = _dec_f.get("fill") or []
                    # 被下游覆盖/闸门挡下的，也要在进度里说清（P5：不许静默）
                    for _s_f in (_dec_f.get("skip") or []):
                        if "下游" in str(_s_f.get("reason") or ""):
                            yield {"type": "progress", "kind": "progress",
                                   "delta": "（自动编排）%s 不补：%s"
                                            % (_s_f.get("key"), _s_f.get("reason"))}
                    if _fill_stop:
                        yield {"type": "progress", "kind": "progress",
                               "delta": "（自动编排）不执行自动补齐：%s" % _fill_stop}
                    if _plan_f:
                        yield {"type": "progress", "kind": "progress",
                               "delta": "（自动编排）自动补齐 %d 项：%s"
                                        % (len(_plan_f), "、".join(str(v.get("key")) for v in _plan_f))}
                        # ④ 执行（复用 _run_subtask —— 唯一保证"补跑与首跑同构"的路径：
                        #    同样的上下文快照/协议注入/token 记账/DB 写回）
                        try:
                            _dl_f = _t.time() + float(_cfg_fl("agent", "fill_deadline_s", 300))
                        except Exception:
                            _dl_f = _t.time() + 300.0
                        _pool_f = None
                        try:
                            from concurrent.futures import ThreadPoolExecutor as _TPE2
                            _pool_f = _TPE2(max_workers=1)
                        except Exception:
                            _pool_f = None
                        for _v_f in _plan_f:
                            _k_f2 = str(_v_f.get("key") or "")
                            _tk_f = _rows_f.get(_k_f2)
                            if not _tk_f or _pool_f is None:
                                continue
                            _rem = _dl_f - _t.time()
                            if _rem <= 8:
                                yield {"type": "progress", "kind": "progress",
                                       "delta": "（自动编排）补齐墙钟已到，剩余 %s 转人工"
                                                % _k_f2}
                                break
                            # escalate 升级序列（对齐 Claude Code 的
                            #   escalate → inject continue → give up，上限 3 次）：
                            #   第 1 次原参补跑；第 2 次起在指令里**明确要求更换策略**。
                            #   为什么需要：同一参数重跑第 2 次，成功率不会更高 ——
                            #   真机实测 t2 连续两轮都因「工具轮次耗尽」中断，第二次若不换策略
                            #   （比如先把 validate 提前到第一步），结果还是一样。
                            _rc_f = 0
                            try:
                                _rc_f = int(_tk_f.get("retry_count") or 0)
                            except Exception:
                                _rc_f = 0
                            _rnd_f = _rc_f + 1
                            _esc_f = _rnd_f >= 2
                            try:
                                _c_f = _tk_f.get("config")
                                if isinstance(_c_f, str):
                                    _c_f = json.loads(_c_f or "{}")
                                _c_f = dict(_c_f or {})
                                _bq = str(_c_f.get("query") or "")
                                _c_f["query"] = ((_bq + "\n\n") if _bq else "") + \
                                    _pp.fill_prompt(_v_f, _rnd_f, escalate=_esc_f)
                                _tk_f["config"] = _c_f
                            except Exception:
                                pass
                            # ★ 补跑记账**前置**（fail-safe 向停）：先 +1 再跑。
                            #   若放在成功后，一旦补跑异常/超时就不计数 ⇒ 同一任务可被无限重试。
                            #   与 replanning(T1) 的 retry_count 同源，共享 2 次天花板。
                            try:
                                conn.execute(
                                    "UPDATE agent_tasks SET retry_count=COALESCE(retry_count,0)+1, "
                                    "updated_at=CURRENT_TIMESTAMP WHERE id=?", (_tk_f["id"],))
                                conn.commit()
                            except Exception:
                                pass
                            _r_f = None
                            try:
                                # ★ 2026-11-03（真库 75 条实证）：**必须**走 _submit_with_ctx。
                                #   此处原为裸 `_pool_f.submit` ⇒ 补跑线程拿不到父轮次上下文
                                #   ⇒ usage 落成 conv=0/run=0，且因 ctx 为空触发
                                #   `begin_trace(0)` **新开一条 trace**（一次编排碎成多条链）。
                                #   `_submit_with_ctx` 此前只被首跑路径用，本文件"定义了却没接线"
                                #   正是该缺陷的直接成因。
                                _fut_f = _submit_with_ctx(_pool_f, _run_subtask, _tk_f)
                                _r_f = _fut_f.result(timeout=_rem)
                            except Exception as _fe:
                                # 超时/异常 ⇒ 协作式取消（子任务在下个事件点 break，
                                # 正解见 _cancel_probe；硬杀线程不安全）
                                try:
                                    TaskQueue.cancel(conn, _tk_f["id"],
                                                     "自动补齐超时或异常")
                                except Exception:
                                    pass
                                yield {"type": "progress", "kind": "progress",
                                       "delta": "（自动编排）补齐 %s 未完成（%s），已取消"
                                                % (_k_f2, type(_fe).__name__)}
                                continue
                            # 解包：**实际 10 元组**（函数 docstring 写的 9 元已过时，
                            # 末尾 off_id 是后加的）——按实现解包，别信注释
                            try:
                                (_rk, _rt, _rok, _rres, _revs, _rerr,
                                 _rlat, _rtok, _rsum, _roff) = _r_f
                            except Exception:
                                continue
                            if not _rok:
                                yield {"type": "progress", "kind": "progress",
                                       "delta": "（自动编排）补齐 %s 仍未成功：%s"
                                                % (_k_f2, str(_rerr or "")[:90])}
                                continue
                            # ui_summary 与首跑同源（services.subtask_protocol.ui_summary），
                            # 否则卡片文案仍是旧的中断自述（实测踩到，见 _fill_patch 注释）
                            try:
                                from services.subtask_protocol import ui_summary as _ui_sum2
                                _ui_f = _ui_sum2(_rres)
                            except Exception:
                                _ui_f = ""
                            try:
                                TaskQueue.complete(conn, _tk_f["id"],
                                                   _rres or "（自动补齐产出）",
                                                   {"summary": str(_rres)[:300],
                                                    "score": len(str(_rres or ""))},
                                                   latency_ms=_rlat)
                            except Exception:
                                pass
                            _fill_patch[_k_f2] = {
                                "task_key": _k_f2, "title": _rt,
                                "agent_id": _tk_f.get("agent_id"),
                                "result": _rres, "status": "done",
                                "summary": _rsum,
                                "result_offload_id": _roff or 0,
                                "proto_status": ((_rsum or {}).get("status")
                                                 if isinstance(_rsum, dict) else None),
                                # ★ 2026-10-22 端到端实测发现的展示不一致：
                                #   前端徽章读 `summary_status`、文案读 `ui_summary`。
                                #   只更新前者 ⇒ 出现「徽章 full + 文案还写着『本轮只完成了一部分』」
                                #   （实测消息 4780 的 t2 正是如此）。三处必须同源更新。
                                "ui_summary": _ui_f,
                            }
                            _fill_filled.append(_k_f2)
                            # 实时更正那张子任务卡（否则补齐期间卡片仍显示旧的 partial 徽章/文案，
                            # 要等最终 done 重渲染才变 —— 用户会以为"补了个寂寞"）。
                            # ⚠️ yield 不放进 try（吞掉 GeneratorExit 会让流无法正常关闭）。
                            yield {"type": "subtask", "key": _k_f2, "status": "done",
                                   "title": _rt, "agent": _tk_f.get("agent_id"),
                                   "latency_ms": _rlat,
                                   "token_count": _rtok,
                                   "retry_count": int(_tk_f.get("retry_count") or 0) + 1,
                                   "summary_status": ((_rsum or {}).get("status")
                                                      if isinstance(_rsum, dict) else ""),
                                   "ui_summary": _ui_f}
                            yield {"type": "progress", "kind": "progress",
                                   "delta": "（自动编排）补齐 %s 完成（第 %d 次补跑%s，%d 字）"
                                            % (_k_f2, _rnd_f,
                                               "，已升级策略" if _esc_f else "",
                                               len(str(_rres or "")))}
                        if _pool_f is not None:
                            try:
                                _pool_f.shutdown(wait=False)
                            except Exception:
                                pass
                    # ⑤ 并回 + 重算三态（**只升不降**：补齐是改善，补坏了不背锅）
                    if _fill_patch:
                        for _i_p, _it_p in enumerate(done_items):
                            _hit_p = _fill_patch.get(str(_it_p.get("task_key") or ""))
                            if _hit_p:
                                done_items[_i_p] = _hit_p
                        for _t_p in orch_tasks:
                            _hit_p = _fill_patch.get(str(_t_p.get("key") or ""))
                            if _hit_p:
                                _t_p["status"] = "done"
                                _t_p["proto_status"] = _hit_p.get("proto_status")
                                # ★ 三处同源更新（端到端实测 2026-10-22）：
                                #   summary（协议原文）/ ui_summary（卡片文案）/ summary_status（徽章）
                                #   —— 少更任何一个都会出现「徽章说完成、文案说没走完」的自相矛盾。
                                if isinstance(_hit_p.get("summary"), dict):
                                    _t_p["summary"] = _hit_p["summary"]
                                    _t_p["summary_status"] = _hit_p.get("proto_status")
                                if _hit_p.get("ui_summary"):
                                    _t_p["ui_summary"] = _hit_p["ui_summary"]
                        # 硬约束（P5：命中上限/仍有缺口**不许静默**）：
                        #   只要 orch_tasks 里还有没跑完的、或 done_items 里还有非 full 的，
                        #   聚合就不能是 full —— 否则就是"失败被记录成成功"的翻版。
                        try:
                            from services import subtask_protocol as _sp_p
                            _sm_p = []
                            for _it_q in done_items:
                                _s_q = _it_q.get("summary")
                                if isinstance(_s_q, dict) and _s_q.get("status") in _sp_p.STATUS_VALUES:
                                    _sm_p.append(_s_q)
                                else:
                                    _sm_p.append(_sp_p.normalize_text(
                                        _it_q.get("result"), task_status=_it_q.get("status")))
                            _agg_new = _sp_p.summarize_status(_sm_p) if _sm_p else _agg_status
                            _st_p = [str(t.get("status") or "") for t in orch_tasks]
                            _has_unfin = any(s not in ("done", "skipped") for s in _st_p)
                            _has_sum_unfull = any(
                                (str(((t.get("summary_status") or "") if t.get("summary_status")
                                      else "")) in ("partial", "failed"))
                                for t in orch_tasks)
                            if _agg_new == "full" and (_has_unfin or _has_sum_unfull):
                                _agg_new = "partial"
                            _rk_p = {"full": 2, "partial": 1, "failed": 0}
                            if _rk_p.get(_agg_new, 2) > _rk_p.get(_agg_status, 2):
                                _agg_status = _agg_new
                            _missing_keys = [k for k in _missing_keys
                                             if k not in set(_fill_filled)]
                            if _agg_status == "full":
                                _missing_keys = []
                        except Exception:
                            pass
                # ⑥ 清空队列里补齐期间堆积的子任务事件（无消费者时会积压；不清理
                #    会让后续 _drain 把补齐过程当"首跑实时输出"重放一遍）
                try:
                    while True:
                        _evq.get_nowait()
                except Exception:
                    pass
            except Exception as _fe2:
                yield {"type": "progress", "kind": "progress",
                       "delta": "（自动编排）自动补齐未执行（%s），按原状态汇总"
                                % type(_fe2).__name__}

            if _agg_status != "full" and done_items:
                _failed_keys = [str(t.get("task_key") or "") for t in orch_tasks
                                if str(t.get("status") or "") == "failed"]
                _partial_keys = [k for k in _missing_keys if k not in _failed_keys]
                _parts = []
                if _failed_keys:
                    _parts.append("%d 个子任务失败（无交付物）：%s"
                                  % (len(_failed_keys), ",".join(_failed_keys)))
                if _partial_keys:
                    _parts.append("%d 个子任务自报部分完成（交付物已产出，存在未验证环节）：%s"
                                  % (len(_partial_keys), ",".join(_partial_keys)))
                _gap_txt = ("，".join(_parts)) if _parts \
                    else "聚合状态 %s，但无失败/部分完成子任务明细" % _agg_status
                # ★ 2026-10-22（P0-b/P5）：把**病因分类前置到汇总开头**。
                #   为什么必须前置：现状是缺口散落在卡片 bullet 里，正文却读起来像"全部完成"——
                #   这是「失败被记录成成功」的**文案版**。用户会按 full 的理解去用这份汇总。
                #   对齐 OpenAI「命中上限不许静默」+ Claude Code 的 Stop hook 否决权。
                _cause_txt = ""
                try:
                    from agent import partial_policy as _pp2
                    if _fill_verdicts:
                        _cause_txt = _pp2.gate_summary(_fill_verdicts,
                                                       filled=_fill_filled)
                except Exception:
                    _cause_txt = ""
                if _cause_txt:
                    orch_content = ("（编排状态：%s——%s）\n%s\n\n"
                                    % (_agg_status, _gap_txt, _cause_txt)) + orch_content
                else:
                    orch_content = ("（编排状态：%s——%s）\n\n"
                                    % (_agg_status, _gap_txt)) + orch_content
                # ★ D4（2026-10-22）：blocked 类**自动生成澄清清单**，但不打断汇总
                #   （打断会让用户看不到已完成的部分）。清单只列"需要用户提供什么"，
                #   重跑无法解决 —— 对齐 Claude Code 对 `refusal` 的处置：不重试，直接说明。
                _ask_txt = ""
                try:
                    _filled_set = set(_fill_filled)
                    _blk = [v for v in _fill_verdicts
                            if str(v.get("cause")) == "blocked"
                            and str(v.get("key")) not in _filled_set]
                    if _blk:
                        _ask_txt = "；".join(
                            "%s：%s" % (v.get("key"),
                                        str(v.get("evidence") or v.get("hint") or "")[:70])
                            for v in _blk[:4])
                except Exception:
                    _ask_txt = ""
                yield {"type": "progress", "kind": "progress",
                       "delta": (f"（自动编排）编排状态 {_agg_status}：{_gap_txt}"
                                 + (f"；待你补充：{_ask_txt}" if _ask_txt else ""))}
            # P0-1（T3）：反思闭环——汇总后质量评审 → 未达标修订（复用画布 reflection 公共评审）
            reflection_meta = None
            if done_items:
                yield {"type": "progress", "kind": "progress",
                       "delta": "（自动编排）对汇总结果进行质量评审…"}
                from workflows.refine import RefineGate
                # Task 10：agg_status 传入 RefineGate——partial 时不自动重派（避免循环），仅评审 + 追加人工复核建议
                # ★ Task #43：reflection span —— 质量评审是一次独立 LLM 调用（评分 +
                #   冲突检测 + 可能的修订轮），成本与耗时都要能单独归因。
                #   parent=_run_sid 同 summary：run 的时间窗覆盖后段，挂 run 下防双算。
                _ref_sid = _spans.open("reflection", "质量评审", parent=_run_sid) if _spans else 0
                _ref = RefineGate.run(orch_content, goal, done_items, plan, provider_id, agg_status=_agg_status)
                reflection_meta = {
                    "enabled": True,
                    "rounds": _ref.get("rounds", 0),
                    "score": _ref.get("score"),
                    # ⚠️ 不要 `bool(...)`：`None` 表示"评审未完成（无法评定）"，
                    #   bool(None)=False 会把它降格成"评了没过" ⇒ 前端显示红色未通过、
                    #   质量门禁还会因此把编排降级（见 apply_quality_gate 的 degraded 分支）。
                    "passed": _ref.get("passed", True),
                    "issues": _ref.get("issues", []),
                    "advice": _ref.get("advice", ""),
                    "provider": (_ref.get("llm") or {}).get("provider", "-"),
                    "degraded": bool(_ref.get("degraded", False)),
                    # ★ 2026-10-14（批次三 #15）：结论冲突口径随 card_data 落库，
                    #   排障不必翻日志。⚠️ 含 stats.verdict —— 它区分
                    #   「检出 0 冲突」与「压根没数据可判」，两者**不可混为一谈**。
                    "conflicts": _ref.get("conflicts") or {"count": 0, "items": []},
                    # ★★ 2026-10-30（用户「0/100 未通过 · 评审解析失败，这个评审的依据是
                    #   什么，看不出来」）：把**评审依据**随 card_data 落库。
                    #   此前 reflection 只有 score/passed/rounds/issues —— 用户看到
                    #   「0/100 未通过」却没有任何可判断的依据：
                    #     · 按什么标准评的？（criteria 从未出过服务器）
                    #     · 多少分算过？（pass_score=70，界面没写 ⇒ "72 也判未通过"看着像 bug）
                    #     · "解析失败"是模型没吐 JSON，还是调用直接报错？（异常被吞）
                    #   ⇒ 这三个都必须能被用户看到，否则等于"给了结论不给理由"。
                    "criteria": _ref.get("criteria") or "",
                    "pass_score": _ref.get("pass_score"),
                    "eval": _ref.get("eval") or {},
                }
                # ★ 2026-10-30：三态文案。`passed is None` = 评审没评成，
                #   不能报"未通过"（那是把基础设施故障说成质量问题）。
                if reflection_meta.get("passed") is None and reflection_meta.get("degraded"):
                    _dg2 = ((reflection_meta.get("eval") or {}).get("diag") or {})
                    yield {"type": "progress", "kind": "progress", "delta": (
                        "（自动编排）质量评审未完成（%s）——这不是对报告质量结论，"
                        "可展开「依据」看失败证据"
                        % (_dg2.get("error_type") or "回包无法解析"))}
                elif reflection_meta.get("score") is not None:
                    yield {"type": "progress", "kind": "progress", "delta": (
                        f"（自动编排）质量评审：{reflection_meta['score']}/100 · "
                        f"（通过线 {reflection_meta.get('pass_score') or 70}）· "
                        f"{'通过' if reflection_meta['passed'] else '未通过，已自动修订 ' + str(reflection_meta['rounds']) + ' 轮'}")}
                # ★ 冲突：**先于**评分事件告知用户（这是需要人来裁决的事，
                #   埋在分数后面会被忽略）。⚠️ stats.verdict 非 checkable 时
                #   只报口径、不说"已检查无冲突"——那是本仓反复栽过的假绿。
                _cftxt = ""
                try:
                    _cfm = reflection_meta.get("conflicts") or {}
                    _n = int(_cfm.get("count") or 0)
                    if _n > 0:
                        _cftxt = "检出 %d 处子任务结论冲突（同一对象给出互斥取值），已在评审中要求裁决" % _n
                    else:
                        _vd = ((_cfm.get("stats") or {}).get("verdict"))
                        if _vd == "no-data":
                            _cftxt = "结论冲突检测：本次子任务未产出可判定的结构化结论（跳过，非「已检查无冲突」）"
                        elif _vd == "insufficient":
                            _cftxt = "结论冲突检测：仅 1 个子任务提供结论，无法比对（跳过）"
                except Exception:
                    _cftxt = ""
                if _cftxt:
                    yield {"type": "progress", "kind": "progress",
                           "delta": "（自动编排）" + _cftxt}
                orch_content = _ref.get("content") or orch_content
                # ★ P4（2026-10-21 探针 C7 实测修复）：反思修订会**整体重写**
                #   orch_content ⇒ 上面在汇总后追加的**执行事实类标注**
                #   （提前收敛 / M4 停手 / 预算受限）会被揉掉。这些标注描述的是
                #   "执行发生了什么"，不是"报告怎么写" —— 被修订轮抹掉等于把
                #   early_stop 的用户可见性弄丢（用户看不到"剩余任务是主动放弃
                #   而非没做成"，正是本设计要防的误读）。
                #   ⇒ 在 reflection 之后**幂等重追加**（先判重，防反思未修订时
                #   出现两份同样的标注）。
                if budget_hit and "因预算限制部分子任务未执行" not in orch_content:
                    orch_content += "\n\n（因预算限制部分子任务未执行）"
                if _early_stopped and "目标已达成提前收敛" not in orch_content:
                    orch_content += ("\n\n（目标已达成提前收敛：必需产出全部完成，"
                                     "剩余 %d 个非必需任务主动放弃）"
                                     % len(_es_cancel_keys))
                if _m4_stopped and "健康巡检" not in orch_content:
                    orch_content += ("\n\n（健康巡检：预计剩余耗时超时间预算，"
                                     "未派发子任务已标记，提前进入汇总）")
                # reflection span 收口：status = 评审步骤是否正常完成（ok）；
                #   通过与否是**业务结论**，进 meta（score/passed/rounds/conflicts）。
                if _spans and _ref_sid:
                    _spans.close(_ref_sid, "ok",
                                 {"score": reflection_meta.get("score"),
                                  "passed": reflection_meta.get("passed"),
                                  "rounds": reflection_meta.get("rounds"),
                                  "degraded": reflection_meta.get("degraded"),
                                  "conflicts": int(((reflection_meta.get("conflicts") or {})
                                                    .get("count") or 0))})
            # P0-3（2026-09-19）：质量门禁回接状态聚合——reflection 未通过必须**降级可见**。
            # 取证：会话 351 的 reflection 已判 passed=false / score=62，子任务交付物里也明确写着
            # 「未产出代码、请先确认缺口」，但 orchestrated_status 仍是 full、前端徽章显示
            # 「正常完成」→ 失败被记录成成功，用户无法观测。并入既有三态后，前端徽章（按
            # full/partial/failed 分支渲染）**零改动**即可见，卡片警示也自动生效。
            _gate_gaps = []   # P0-3：质量门禁缺口——先无条件初始化，保证卡片字段「两条路径同键」
            if reflection_meta:
                try:
                    from services import subtask_protocol as _sp2
                    _agg_status, _gate_gaps = _sp2.apply_quality_gate(_agg_status, reflection_meta)
                except Exception:
                    _gate_gaps = []
                if _gate_gaps:
                    _missing_keys = list(_missing_keys) + _gate_gaps
                    orch_content = "（编排质量门禁：" + "；".join(_gate_gaps) + "）\n\n" + orch_content
                    yield {"type": "progress", "kind": "progress",
                           "delta": "（自动编排）编排质量门禁：" + "；".join(_gate_gaps)}
        # ★ 2026-11-05：画布工作流已移除 ⇒ 编排结果不再"沉淀为可复用工作流"
        #   （`_save_planner_flow` 写的是 agent_flows，属画布流程定义）。
        #   字段 `saved_flow_id` / `saved_flow_name` 仍保留在输出里且恒为 None：
        #   保持卡片数据结构形状不变，避免既有消费者因缺键报错。
        saved_flow_id = None
        # ★ 2026-11-02（米爸「最终正文只承载最后确定的代码」）：流式推送前做一次
        #   中间版本代码收敛。为什么必须在这里（而不是只在 _summarize_plan 出口）：
        #   ① reflection 修订会**整体重写** orch_content（L3305），可能把各子任务的
        #      版本代码重新带回来；② 质量门禁 prepend（L3347）之后内容才定型。
        #   放在流式推送之前 ⇒ 前端流式看到的正文就是收敛后的；`_ensure_sysml_blocks`
        #   在其后仍有效（正文确无代码时才补回，补回的是最后确定版所在交付物）。
        #   失败绝不阻断（呈现层纪律），返回原文。
        try:
            from agent.final_content import (dedupe_interim_code_blocks as _dedupe_fc,
                                             collapse_restated_sections as _collapse_fc,
                                             normalize_ordinal_headings as _ordfix_fc)
            orch_content, _fc_removed = _dedupe_fc(orch_content)
            if _fc_removed:
                yield {"type": "progress", "kind": "progress",
                       "delta": ("（自动编排）最终正文收敛：%d 份中间版本代码不再重复展示"
                                 "（各版本在子任务执行卡中可见，正文保留最后确定版）" % _fc_removed)}
            # ★ 2026-11-19（msg#7039）：**段级**收敛重复的「结论」小节。
            #   续跑/重规划会把「同一件事」用不同措辞讲几遍，块级去重管不到正文
            #   （实测三次 attempt 两两相似度仅 0.39/0.45，任何相似度判据都抓不到）。
            orch_content, _fc_sec = _collapse_fc(orch_content)
            if _fc_sec:
                yield {"type": "progress", "kind": "progress",
                       "delta": ("（自动编排）最终正文收敛：%d 处重复结论小节已合并"
                                 "（原文在同轮执行过程卡中可见）" % _fc_sec)}
            # ★ 2026-11-04：中文序号标题去回退（拼接痕迹）。
            #   必须放在**本处**（reflection 整体重写正文之后、流式推送之前）：
            #   `_summarize_plan` 里已重排过一次，但 reflection 修订会**整体重写**
            #   `orch_content`（L3305），把各子任务自带的「一、二、三」重新带回来 ——
            #   那正是真库 msg 5761 的形态（`## 一、结论先行` 出现 2 次）。
            #   ⇒ 出口再收一次，且**只改序号、不删标题**。
            orch_content, _ord_n = _ordfix_fc(orch_content)
            if _ord_n:
                yield {"type": "progress", "kind": "progress",
                       "delta": ("（自动编排）章节序号已归一：%d 处重复/回退的中文序号"
                                 "重排为连续序号（标题内容与顺序不变）" % _ord_n)}
        except Exception:
            pass

        # 4.9) P1（2026-11-17）编排收口「待办验收如实告知」（纯 parse、零执行、不拦）
        #   为什么是"告知"而不是闸：见 `autopilot.build_orch_todo_notice` 顶部注释 ——
        #   子任务按会话/run 自闸都会因兄弟子任务的待办互撞（同批共享 run_id），
        #   父收口拦住重跑又与编排自身的 resume/attempt 语义重复。
        #   与 P0-7「不许无条件说 N 个完成」同一条纪律：不许把没做完的说成做完了。
        #   ⚠️ 必须在 step 5 流式推送**之前**并入 orch_content：
        #      流式之后追加要走 6.1 的"增量补吐"形态，且会被
        #      `_ensure_sysml_blocks` / 视图投影 / 卡片 / 落库各读一次，
        #      "告知放哪一段"的口径一旦分裂就是"同一语义两处各写一份"。
        if not degraded and int(conversation_id or 0):
            try:
                _tn_text, _tn_stats = self.build_orch_todo_notice(int(run_id or 0))
            except Exception:
                _tn_text, _tn_stats = "", None
            # ★ 2026-11-18：光统计不够 —— enforce 模式下真跑只读验收。
            # 编排三处分支都绕过 ReAct 尾部的 harness 闸，这里才是它唯一的收口点。
            try:
                _enf_text = self.orch_enforce_run(int(run_id or 0), int(conversation_id))
            except Exception:
                _enf_text = ""      # 验收设施故障不得把整轮带崩
            if _enf_text:
                _tn_text = ((_tn_text + "\n" + _enf_text) if _tn_text else _enf_text)
            if _tn_text:
                orch_content = orch_content + _tn_text
        # ★ 2026-11-20：流式推送**之前**先折叠中间产物，否则用户先看到两个版本的
        #   SysML 代码，done 重渲染时才变成一个 —— 与"最终正文只给最终版本"的要求相反。
        orch_content, _folded_artifacts = _collapse_intermediate_artifacts(orch_content)
        # 5) 汇总内容流式推送
        #    P0-3（2026-09-17）：原 `range(0, len, 24)` 无节流切片 → 几十毫秒内把整段灌给前端，
        #    前端表现为「突然一大段」。改用 iter_stream_chunks 按 45 字符/秒 的类人节奏产出。
        # P0-7：原话术**无条件**说"N 个执行完成" —— 有 failed/blocked/partial 也照说"完成"，
        # 用户/审计会误以为全部成功（实测会话 514：t1 failed、t2~t6 blocked，仍显示"6 个完成"）。
        _n_bad = sum(1 for _ot in orch_tasks if str(_ot.get("status") or "done") != "done")
        _done_wording = f"{len(orch_tasks)} 个子任务执行完成" + (
            f"（其中 {_n_bad} 个未成功）" if _n_bad else "")
        yield {"type": "progress", "kind": "progress",
               "delta": f"（自动编排）{_done_wording if not degraded else '单 Agent 直行完成'}，汇总最终结论…"}
        for _chunk in iter_stream_chunks(orch_content):
            yield {"type": "token", "delta": _chunk}
        # ★ 2026-11-18：编排路径同样补产出概览（子任务数 / 汇总字数 / 未成功数）。
        yield {"type": "stage", "name": _gen_stage_name(intent, agent_def), "status": "done",
               "detail": "%s · 汇总 %d 字%s" % (
                   _done_wording, len(orch_content or ""),
                   ("（其中 %d 个未成功）" % _n_bad) if _n_bad else "")}
        # 6) SysML 视图（自动编排 LLM 摘要可能丢弃子任务交付的 SysML v2 代码 → 先补回再投影）
        # ★ Task #43：views span —— SysML 代码补回 + 视图投影（后者含解析与布局，实测是
        #   编排尾段不可忽略的一段；没有 span 时"视图生成等了多久"无可归因）。
        #   parent=_run_sid 同 summary/reflection：尾段在 run 时间窗内，挂 run 下。
        _views_sid = _spans.open("views", "SysML 视图", parent=_run_sid) if _spans else 0
        _pre_sysml_len = len(orch_content)
        orch_content = self._ensure_sysml_blocks(orch_content, done_items)
        # ★ 2026-11-20：`_ensure_sysml_blocks` 可能再补一块代码 ⇒ 再折一次（幂等：
        #   已折叠的围栏不再存在，只有新补的会被处理），并把原文并入过程区。
        orch_content, _folded_more = _collapse_intermediate_artifacts(orch_content)
        _folded_artifacts = list(_folded_artifacts or []) + list(_folded_more or [])
        # 6.1) P0-3：补回的内容是「事后拼接」的，必须增量补吐，否则前端只看到摘要，
        #      SysML 代码块要等 done 重渲染才出现（体验上等于「又突然冒出一大段」）。
        if len(orch_content) > _pre_sysml_len:
            for _chunk in iter_stream_chunks(orch_content[_pre_sysml_len:]):
                yield {"type": "token", "delta": _chunk}
        sysml_views = self._gen_sysml_views(orch_content, intent, user_input)
        if _spans and _views_sid:
            try:
                _v_n = len((sysml_views or {}).get("views") or {}) if isinstance(sysml_views, dict) else 0
            except Exception:
                _v_n = 0
            _spans.close(_views_sid, "ok", {"views": _v_n})
        # 7) 落库 + done
        llm_info = {"provider": "自动编排", "model": "-", "used_mock": False,
                    "latency_ms": int((_t.time() - t0) * 1000)}
        yield {"type": "stage", "name": "写入会话", "status": "run"}
        # P0-2 持久执行：编排收尾 → phase=done / failed。此后该 run 不再进入"可恢复"清单。
        # ★ 2026-10-13（B1-5）：终态 phase 由 `_agg_status` **推导**，不再无条件写 done。
        #   背景（真库实证，口径 2026-10-12 只读）：run 531 `phase='done'`、`summary_written=1`，
        #   而它的 4 条 `agent_tasks` **全是 failed** —— phase 与任务状态**口径分裂**。
        #   危害：phase 是 resume 与「可恢复批次清单」的第一道判据，
        #   一个"子任务全败"的批次被标成 done ⇒ 运维在清单里看不到它，也**不会去 resume**，
        #   失败被静默吞掉。
        #   映射：full→done；partial/failed→failed。
        #   ⚠️ 为什么 partial 也算 failed 终态：`failed` 在 `TERMINAL_PHASES` 里（终态、不再可 resume），
        #   而 partial 批次的问题在**子任务**层，resume 本来也只重排未完成任务；
        #   若把 partial 标成 done 则彻底不可见，标成 failed 至少能在清单/监控里被看到。
        #   `degraded`（降级直行、无子任务）保持 done —— 那条路径没有子任务失败可言。
        try:
            from agent.orch_checkpoint import finish as _ck_fin
            _final_phase = "failed" if (not degraded and _agg_status in ("partial", "failed")) else "done"
            # ★ 2026-11-10（可中断）：被用户中断的批次**不能**落成 done/failed。
            #   两者都是 TERMINAL_PHASES ⇒ `prepare_resume` 直接以 `phase_terminal` 拒绝恢复
            #   ⇒ "中断后可以接着跑"这句话就是假的（实测：phase 被写成 failed 后
            #   `resumable=False / reason=phase_terminal:failed`，任务全 cancelled 但没人能救）。
            #   正确终态是 `interrupted`：它不是终态，resume 会把 cancelled 任务重排队。
            if _interrupt_hit and not degraded:
                _final_phase = "interrupted"
            _ck_fin(conn, run_id, _final_phase)
        except Exception:
            pass
        # ★ 2026-11-04 修（**既有缺陷**，非本轮引入）：`_gate_gaps` 只在"有成功子任务"的
        #   分支里赋值 —— 本轮**零成功子任务**（计划为空走降级 / 全部子任务失败 /
        #   提前收敛后无交付）时该名字根本不存在 ⇒ 卡片组装抛 UnboundLocalError，
        #   整轮以 error 收尾。实测会话 10028：计划为空走降级，用户看到"编排执行失败"，
        #   其实只是没有交付物可汇总（而汇总/徽章本该照常渲染）。
        try:
            _gate_gaps
        except NameError:
            _gate_gaps = []
        # ★ 2026-11-27 修（**与上面 _gate_gaps 同族的既有缺陷**，非本轮引入）：
        #   `_fill_verdicts/_fill_filled/_fill_patch` 只在「非降级」分支（`else:` 内，见 3795 行）
        #   赋值 —— 降级直行（计划为空 / 计划校验失败 / 编排异常兜底）时这三个名字根本不存在，
        #   下面组装 card_obj 读它们必然 UnboundLocalError ⇒ 整轮以 error 帧收尾。
        #   实测：mock 下 `智源对接agent` 走降级直行，前三阶段全 done，最后一步
        #   「写入会话」抛 "cannot access local variable '_fill_verdicts'"，用户看不到任何回答。
        #   口径同 _gate_gaps：降级时就是"没有病因可分类、没有补齐"，取空值而非中断。
        try:
            _fill_verdicts
        except NameError:
            _fill_verdicts = []
        try:
            _fill_filled
        except NameError:
            _fill_filled = []
        try:
            _fill_patch
        except NameError:
            _fill_patch = {}
        # ★ 2026-11-27（同族，一并收口）：编排实时统计三个计数器只在非降级分支初始化
        #   （见 3134-3136），降级直行时 4498-4499 读它们同样炸 UnboundLocalError。
        #   降级路径本来就没有编排级工具调用/停滞计数 ⇒ 取 0 / 空 dict 是准确口径。
        try:
            _orch_tool_counts
        except NameError:
            _orch_tool_counts = {}
        try:
            _orch_probe_caps
        except NameError:
            _orch_probe_caps = 0
        try:
            _orch_val_stalls
        except NameError:
            _orch_val_stalls = 0
        card_obj = {
            "intent": intent, "agent": agent_def.name, "hil_level": hil_level,
            "kb_tags": kb_tags, "skill_hits": self._last_skill_hits, "slots": slots,
            "orchestrated": True, "degraded": degraded,
            "team": (agent_def.intent_name or agent_def.name) if team_forced else None,  # 团队模式：主 Agent 团队负责人
            "orchestrated_status": _agg_status,   # Task 10：编排汇总三态（full/partial/failed）
            "run_id": run_id,   # ★ 2026-10-20：单点重跑入口依赖（前端编排卡「↻ 重跑子任务」）
            "quality_gate_gaps": _gate_gaps,      # P0-3：质量门禁缺口说明（与 orchestration.py 同键）
            # ★ 2026-10-22：病因分类 + 补齐结果。与 orchestration.py 同名同义。
            #   `fill_causes`：四类病因与证据（failed 徽章只说明"没成"，这里说明"为什么没成、
            #   能不能补"）；`fill_filled`：本轮真实补齐成功的 task_key（前端可打「已自动补齐」标）。
            "fill_causes": [{"key": v.get("key"), "cause": v.get("cause"),
                             "evidence": v.get("evidence"),
                             "fillable": bool(v.get("fillable")),
                             # 证据是否充分：False 表示"无 missing 无 risks，按保守口径判的"，
                             # 前端可据此显示"待复核"而不是当成确定结论。
                             "evidence_thin": bool(v.get("evidence_thin")),
                             "missing": v.get("missing") or []}
                            for v in (_fill_verdicts or [])],
            "fill_filled": list(_fill_filled or []),
            "run_budget": {"used_tokens": run_tokens, "budget": run_token_budget,
                           "hit": budget_hit, "executed": executed_count, "max_tasks": _max_tasks},
            "plan": orch_tasks, "sysml_views": sysml_views,
            # ★ 2026-11-04：计划校验 + 重规划摘要（此前只进事件/日志，刷新即丢）
            "plan_guard": _plan_guard_info,
            "replan": _replan_events,
            "source": "none", "confidence": 0, "graph_count": 0, "vector_count": 0,
            "used_mock": llm_info["used_mock"], "provider": llm_info["provider"],
            "saved_flow_id": saved_flow_id,   # P0-1：编排沉淀的工作流 id（前端「另存为流程」）
            "saved_flow_name": f"自动编排·{(goal or '')[:18]}" if saved_flow_id else None,
            "reflection": reflection_meta,    # P0-1（T3）：反思闭环评审轨迹（评分/修订轮次/问题）
            # ★ 2026-10-14：**主路径的能力口径**（与复用路径的 `template_reuse` 对称）。
            #   前端据此区分「本次真执行了子任务，结构化能力已应用」与「模板复用，未应用」。
            #   `conflict_verdict` 直接透出 RefineGate 的三态口径
            #   （no-data / insufficient / checkable）—— **绝不把"未检出"说成"已检查无冲突"**。
            "capability_scope": {
                "mode": "subtasks_executed",
                "subtasks_executed": True,
                "structure_checks_applied": True,
                "conflict_verdict": ((reflection_meta or {}).get("conflicts") or {}
                                    .get("stats", {})).get("verdict") if reflection_meta else None,
            },
            # ★ 2026-11-19 P1-3：显式标记编排路径 —— 用户不该靠"attempts 为空"去猜
            #   「这次是不是漏标了」。多子任务 ≠ 同一正文重写，编排本就没有 attempts；
            #   flow_kind 让前端过程区给出明确说明，两种路径一眼可分。
            "exec": {"reasoning": f"自动编排：{len(orch_tasks)} 个子任务由多 Agent 协作执行",
                     "agent": agent_def.name, "tools": [],
                     "flow_kind": "orchestrated",
                     "subtasks": subtasks,   # P0-2：子任务轨迹持久化（历史消息还原）
                     # ★ 2026-11-20：被折叠的中间版本/包树/确认单**一字不丢**放过程区，
                     # 正文只留最终 SysML；用户要的"过程性展示"由此实现。
                     "process_artifacts": _folded_artifacts},
        }
        # ★ 2026-11-20：统计随消息落库（刷新后仍在），不再只在 SSE done 里闪一下。
        #   `run_tokens` 是真库 llm 计费口径；墙钟用本方法入口的 t0；工具调用数取
        #   编排实时事件流里累计的条数（此前 card.exec.tools 硬写 [] ⇒ 界面显示 0）。
        _usage = {"tokens": int(run_tokens or 0),
                  "elapsed_ms": int((_t.time() - t0) * 1000),
                  "tool_calls": int(sum(_orch_tool_counts.values())),
                  "probe_caps": _orch_probe_caps, "validation_stalls": _orch_val_stalls,
                  "subtasks": "%d/%d" % (sum(1 for s in subtasks if s.get("status") == "done"),
                                         len(subtasks))}
        _attach_usage_summary(card_obj, orch_content, _usage)
        card_data = json.dumps(card_obj, ensure_ascii=False)
        # P0-3：编排产出记忆沉淀（LLM 提炼 or 规则降级，每会话限 2 次）
        # ★ 2026-11-27：同样要把"存了什么"告诉用户。**但子任务不发** ——
        #   编排子任务是以 `conversation_id=0` 嵌套调用本方法（见下方落库处的同一条注释），
        #   若在子任务里也 yield，提示会串进父会话的执行过程里，用户看到"记了 5 条"实际是一批子任务。
        _mem_info = self._deposit_session_memory(user_input, orch_content, intent)
        if _mem_info and _mem_info.get("notice") and int(conversation_id or 0):
            yield {"type": "progress", "kind": "progress",
                   "delta": _mem_info["notice"], "source": "memory_deposit",
                   "memory": {k: _mem_info.get(k) for k in
                              ("action", "id", "mem_type", "mem_topic")}}
        # P0-5：技能使用反馈采集（流式编排路径）
        self._record_skill_feedback(conversation_id=int(conversation_id or 0), intent=intent, output_content=orch_content)
        with db_conn() as conn2:
            # 2026-09-29：user 消息已在 execute_stream 入口落库，此处只插 assistant（防重复）
            # ⚠️ 2026-10-21：编排**子任务**是以 `conversation_id=0` 嵌套调用本方法的
            #   （见 `execute_stream(query, 0, ...)` 两处调用）。若子任务内部也走了
            #   编排路径，这里会用 0 去插 `messages` —— 而 `messages.conversation_id`
            #   有指向 `conversations(id)` 的外键 ⇒ **必然 FOREIGN KEY 失败**，
            #   表现为"编排流式失败，回落单 Agent 直行"，且**子任务的编排产出
            #   整段丢失**（不落 messages、不写 summary_written）。
            #   口径：会话号无效 ⇒ 不写主会话消息（子任务本就不该污染主会话历史）。
            #   这与"子任务不重开 trace、沿用外层"（同处注释）是同一条纪律。
            if not conversation_id:
                # 无效会话号：跳过消息落库，但**仍要**标记 summary_written ——
                #   否则 resume 会误判"可只重做汇总"⇒ 同一份汇总出现两次。
                #   ⚠️ **不能 return**：本方法后续还要 yield stage/agent/done 事件，
                #   提前 return 会让子任务的编排事件整段消失（前端停在"执行中"）。
                if run_id:
                    try:
                        from agent.orch_checkpoint import mark_summary_written as _ck_msw
                        _ck_msw(conn2, run_id)
                    except Exception:
                        pass
                msg_id = 0
            else:
                cur = conn2.execute(
                    "INSERT INTO messages (conversation_id, role, content, msg_type, card_data) VALUES (?,?,?,?,?)",
                    (conversation_id, "assistant", orch_content, "text", card_data)
                )
                msg_id = cur.lastrowid
                _archive_artifacts(conn2, conversation_id, msg_id, card_data, orch_content, intent)
                # ★ 2026-10-29：入库前规范化（conversations.intent 只存意图标签，
                #   执行主体由 main_agent 承载）。原实现直接写 `intent`，
                #   而团队模式下它可能是主 Agent 名 ⇒ 字段污染（实测 25/60 会话）。
                conn2.execute("UPDATE conversations SET updated_at=CURRENT_TIMESTAMP, intent=? WHERE id=?",
                              (self._intent_for_storage(intent, locals().get("_detected", "")),
                               conversation_id))
                # C-1（2026-10-04）：「汇总产物已落库」标记**必须与消息 INSERT 同事务**。
                #   分两次提交的话，中途崩溃会留下「消息在、标记 0」→ resume 误判"可只重做汇总"
                #   → 同一份汇总在会话里出现两次。故写在同一个 with 块内，由 db_conn 统一提交。
                if run_id:
                    try:
                        from agent.orch_checkpoint import mark_summary_written as _ck_msw
                        _ck_msw(conn2, run_id)
                    except Exception:
                        pass
                # Audit log
# P0-b（2026-10-03 审计差距评估）：审计写入统一走 core.audit.audit() ——
#   此前此处直插 audit_logs 只有 5 列，绕过溯源上下文（IP/UA/request_id）与哈希链，
#   且归属写死「王工」（不可信）。改由统一入口写入，与其余 200+ 条审计同一口径。
                audit(audit_user(user), "llm_chat",
                      f"会话#{conversation_id} · 自动编排（{len(orch_tasks)}子任务）· 意图:{intent}", conn=conn2)
        try:
            conn.close()
        except Exception:
            pass
        # ★ 2026-11-18：补落库位置概览。
        yield {"type": "stage", "name": "写入会话", "status": "done",
               "detail": ("已写入消息 #%d · %d 个子任务成果" % (msg_id, len(orch_tasks)))
                         if msg_id else "本轮汇总未落库（无正文可写）"}
        # V2.5：主 Agent（团队负责人）收尾事件——修前缺失致前端「子智能体：团队」停留"执行中"
        yield {"type": "agent", "status": "done", "name": agent_def.name,
               "display_name": agent_def.name, "intent": intent, "hil_level": hil_level}
        # ★ Task #43：run span（根）收口。status=ok 表示**流程正常走完**（步骤口径）；
        #   业务三态（full/partial/failed）与降级进 meta —— 与 card_data.
        #   orchestrated_status 同源，排障时一眼对上是"编排本身失败"还是"部分子任务没成"。
        if _spans and _run_sid:
            _spans.close(_run_sid, "ok",
                         {"agg_status": _agg_status, "degraded": bool(degraded),
                          "tasks": len(orch_tasks), "tokens": run_tokens,
                          "budget_hit": bool(budget_hit), "executed": executed_count})
        yield {"type": "done", "data": {
            "message_id": msg_id, "intent": intent, "agent": agent_def.name, "hil_level": hil_level,
            "kb_tags": kb_tags, "skill_hits": self._last_skill_hits, "slots": slots,
            # B2-11（2026-10-13）：把编排批次号带给路由层 —— 事件落库靠它与
            # agent_tasks / tool_call_logs 关联（此前 done 不带 run_id，
            # 落下来的事件无法归到某次编排，等于又一批孤岛数据）。
            "orch_run_id": int(run_id or 0),
            "content": orch_content, "report": None, "card": json.loads(card_data),
            "sysml_views": sysml_views, "llm": llm_info, "orchestrated": True,
            # ★ 2026-11-20：done 也带同一份 usage（前端实时收口条与刷新后的
            # card_data.summary 用同一个数，避免"跑的时候有、刷新就没"）。
            "usage": _usage,
            "plan": orch_tasks, "degraded": degraded,
            "run_budget": {"used_tokens": run_tokens, "budget": run_token_budget,
                           "hit": budget_hit, "executed": executed_count, "max_tasks": _max_tasks},
            "retrieval": {"source": "none", "route": "none", "confidence": 0,
                          "graph_count": 0, "vector_count": 0, "attachment_used": False},
        }}

    # ★ 2026-11-05：`_stream_orchestrated` 已移除。
    #   它只服务「画布流程复用」路径（用预先算好的 orch 结果直接流式输出），
    #   该路径随画布工作流一并删除 ⇒ 本方法**无任何调用点**（全仓已复核）。
    #   主链路编排走 `_stream_orchestrated_flow`（真实执行），未受影响。

    def _persist_partial_stream(self, conversation_id, content, reason="error",
                                dry_run=False, force=False, detail="", exec_card=None):
        """2026-09-29（用户五轮反馈4）：流式异常/客户端断开时，把已生成内容固化落库。

        此前 except 分支只 yield error 事件：浏览器里看得到的内容在库中 0 条，
        刷新即蒸发（"打开页面之前输出的内容不见了"）。现按 reason 补中断说明后缀，
        并与前端停止路径（/messages/partial）去重 —— 最后一条消息已是固化消息则跳过。

        ★★ 2026-10-29（用户反馈「无辜终止 + 重新打开只看到自己输入」）：
          原实现 `len(text) < 4` **静默跳过**，导致两类真实事故在库里**什么都不留**：
            · conv 9754：8 轮工具 probe 后内部异常，无正文 ⇒ 跳过（日志只一行"内容过短"）
            · conv 9755：客户端断开（CancelledError），424 条 token 已流出但固化未执行
          两种情况下用户看到的都是"我发了一条消息，AI 什么也没回，刷新后连过程都没有"。
          ⇒ 新增 `force`：**即使没有正文也要落一条说明**（`reason` 决定文案），
            让用户至少能回答"这轮跑到哪一步、为什么没有输出"。
          ⚠️ 只在 `force=True`（异常/断连等**非用户主动停止**）时启用；
             `reason="stop"` 且用户是主动点停止时保持原行为（用户本来就不想看了）。
        ⚠️ `detail`：异常摘要（可选），写进说明正文，便于用户/排查直接看到原因。
        ★★ 2026-10-30（用户反馈「刷新后这么多环节的内容都不见了」）：**执行过程必须一起落库**。
          原实现 `card_data` 写死 `"{}"`，于是失败/中断的消息**只剩一句说明**：
          前端历史还原只认 `card_data.exec`（`05-markdown.js` 的 `_procHtmlNow`），
          空卡 ⇒ 那一轮跑过的意图识别 / 工具调用 / 阶段卡片**刷新即全部蒸发**
          （真机 conv 9779 msg 5262：card_data=`{}`，而同轮 SSE 里已有 22 次工具事件）。
          更糟的是说明文案写着「本轮的执行过程已记录」——**它在撒谎**。
          ⇒ 新增 `exec_card`：调用方把当前累计的执行快照传进来，与成功路径同构落库；
             文案按"到底存没存"分岔，不再无条件声称已记录。
        """
        if dry_run or not conversation_id:
            return
        text = (content or "").strip()
        # ★ 2026-10-27（用户反馈「中途失败后之前输出的内容没有任何展示」）：
        #   断点固化是**低频且关键**的事件（一轮最多一次），必须留痕。
        #   原实现只有"写库失败"才 print —— 于是"**跳过**固化"（内容为空/去重命中）
        #   完全不可见，排查时只能靠猜（本轮为此多花了数轮才定位到 GeneratorExit 未注入）。
        #   一行日志换"为什么没存下来"这句话能被直接回答，值得。
        #   ⚠️ 必须 `flush=True`：服务以 `main.py > logs/xxx.log` 运行时 stdout 是**块缓冲**，
        #   不加 flush 这些行会一直躺在缓冲区里（本轮排查为此白跑两轮：以为"没走到固化"，
        #   其实只是没刷出来）。真正需要被看见的告警一律 flush。
        print(f"[_persist_partial_stream] reason={reason} conv={conversation_id} "
              f"候选字符={len(text)} force={force}", flush=True)
        # ★ 2026-10-30：执行快照 → card_data。**必须 fail-safe**：
        #   固化是"保住用户已看到内容"的最后一道防线，绝不能因为序列化/取字段失败
        #   而整条消息写不进去（那正是本次要修的形态：宁可只存正文，也不能丢消息）。
        _card_json = "{}"
        if exec_card:
            try:
                # ⚠️ 必须**嵌在 `exec` 键下**（`{"exec": {...}}`），不能把 exec 的字段摊在顶层。
                #   前端历史还原读的是 `card_data.exec`（`05-markdown.js` 的 `_procHtmlNow`：
                #   `(cd && cd.exec) ? ... : ''`）。第一版直接 `json.dumps(exec_card)` 写在顶层
                #   ⇒ 库里"有数据"、页面"什么都没有"，是那种最费时间的错法
                #   （本轮由 verify_partial_exec_persist 的 P2 断言抓出）。
                _card = {"exec": exec_card}
                _ag = (exec_card or {}).get("agent")
                if _ag:
                    _card["agent"] = _ag
                _card_json = json.dumps(_card, ensure_ascii=False, default=str)
            except Exception as _ce:      # noqa: BLE001
                print("[_persist_partial_stream] exec 快照序列化失败（退化为空卡）：%r"
                      % (_ce,), flush=True)
                _card_json = "{}"
        if len(text) < 4:
            if not force:
                print("[_persist_partial_stream] 跳过：内容过短（<4 字），且非强制 ⇒ 不生成空消息",
                      flush=True)
                return
            # 强制模式：没有正文也要落一条**如实说明**，否则库里只剩 user 消息。
            print("[_persist_partial_stream] 无正文但 force=True ⇒ 落一条失败说明", flush=True)
            # 2026-10-30：文案必须与**事实**一致 —— 执行过程真的落库了才说"已记录"。
            #   原句无条件写"已记录"，而 card_data 恒为 `{}` ⇒ 用户刷新后找不到任何环节，
            #   只能怀疑是系统在敷衍（本轮反馈正是如此）。
            _has_exec = bool(exec_card) and bool(
                (exec_card or {}).get("tools") or (exec_card or {}).get("notices")
                or (exec_card or {}).get("reasoning")
                or (exec_card or {}).get("agent"))
            _exec_line = (
                "本轮的执行过程（工具调用 / 阶段）已随本条消息保存，"
                "可在下方「执行过程」中展开回看；"
                if _has_exec else
                "本轮的执行过程未能留存（无可用快照）；"
            )
            text = (
                "> ⚠️ 本轮未产出正文内容\n\n"
                + ("**原因**：" + str(detail).strip()[:300] + "\n\n" if detail else "")
                + _exec_line
                + "若是网络或服务波动导致，直接重新发送这条消息即可。"
            )
        else:
            suffix = {
                "stop": "\n\n> ⏹ 已停止生成（以上为已生成内容）",
                "error": "\n\n> ⚠️ 输出因网络错误中断（以上为已生成内容，可直接输入\"重试\"继续）",
            }.get(reason, "\n\n> ⚠️ 输出中断（以上为已生成内容）")
            text = text + suffix
        try:
            with db_conn() as conn:
                last = conn.execute(
                    "SELECT role, content FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 1",
                    (conversation_id,)).fetchone()
                if last and last["role"] == "assistant":
                    _lc = last["content"] or ""
                    # ── 去重（2026-10-10 修）────────────────────────────────
                    # ★ **实测根因（会话 9335/9336）**：库里出现**两条几乎一样的 assistant 消息**
                    #   （9336: id=3887 len=2185 / id=3888 len=2206，后者多一个「⏹ 已停止生成」后缀，
                    #     剥离后缀后**逐字相同**）。
                    #   原因：**正常完成时已落过一条**，随后用户点"停止"触发 GeneratorExit
                    #   ⇒ 又走固化再写一条 ⇒ 两条内容相同。
                    #   ⚠️ 原去重只认「以上为已生成内容」这个后缀，
                    #   而**正常落库的那条没有后缀** ⇒ 判不出来 ⇒ 双写。
                    #⇒ 改为**按内容比对**（更本质的判据）：
                    #   后一条 = 前一条去掉中断后缀 ⇒ 同一段内容被写了两遍。
                    if "以上为已生成内容" in _lc:
                        return   # 前端停止路径已固化 → 不双写
                    if _lc.strip() and _lc.strip() == text.strip():
                        return   # ★ 正常落库已写过同样内容 → 不重复写
                    if text.strip() and text.strip().startswith(_lc.strip()[:200]) \
                            and len(_lc.strip()) >= 200:
                        # 前一条是本内容的**前缀**（截断后补写）⇒ 同样不重复写
                        return
                # ★★ 2026-11-28（真机 run 205 复盘：消息落库了，界面却提示"未落库"）：
                #   本条 INSERT 原来**不写 finalize_key**，而 /recovery 正是按
                #   `finalize_key` 反查本轮是否已固化（见 routers/conversations.py::get_turn_recovery）。
                #   于是形成最难查的那种不一致：**正文在库里（实测 14781 字）、
                #   recovery 却返回 found=False** ⇒ 前端每次打开该会话都弹
                #   「上一轮有 N 帧输出未落库 / 回放上一轮输出」，用户再点回放还会与
                #   库里已有内容重复。用户视角就是"内容不见了，还提示没存下来"。
                #   口径必须与 routers/conversations.py::_finalize_key_for_turn 完全一致
                #   （会话末条 user 消息 id），两处只要有一处漂移，本条缺陷就会复活。
                #   配合唯一索引 ux_messages_finalize（finalize_key<>''）
                #   实现 DB 级幂等：同一轮无论谁先落，都只会有一条固化消息。
                _fkey = ""
                try:
                    _r_uid = conn.execute(
                        "SELECT COALESCE(MAX(id),0) FROM messages "
                        "WHERE conversation_id=? AND role='user'", (conversation_id,)).fetchone()
                    _uid = int((_r_uid[0] if _r_uid else 0) or 0)
                    if _uid > 0:
                        _fkey = "%s:%d" % (conversation_id, _uid)
                except Exception as _fk_err:      # noqa: BLE001
                    print("[_persist_partial_stream] finalize_key 计算失败（退化为不复用幂等键）：%r"
                          % (_fk_err,), flush=True)
                # ★ 2026-11-28 缺列兼容（纪律：加列/加依赖必须带缺列兼容 + warning）：
                #   `finalize_key` 是后续迁移加的列，旧库 / 门禁夹具库（如 tmp/uisafe_r5.db）
                #   上可能不存在。裸写该列会抛 `no such column` ⇒ 整条固化失败
                #   （实测把 verify_partial_persist 的 4 条判据打红：内容本来能保住，却被我改坏）。
                #   降级策略：缺列 ⇒ 退回旧的 5 列写法（"内容一定保住"是最高优先级），
                #   但**必须打 warning 说清代价**（该轮 /recovery 会判为未落库）。
                #   绝不静默退回 —— 静默退回等于"留痕悄悄失效"。
                _has_fk = False
                try:
                    for _c in conn.execute("PRAGMA table_info(messages)").fetchall():
                        _nm = _c["name"] if hasattr(_c, "keys") else _c[1]
                        if _nm == "finalize_key":
                            _has_fk = True
                            break
                except Exception as _pc_err:      # noqa: BLE001
                    print("[_persist_partial_stream] 读表结构失败（按缺列处理）：%r"
                          % (_pc_err,), flush=True)
                if _has_fk:
                    _cur = conn.execute(
                        "INSERT OR IGNORE INTO messages "
                        "(conversation_id, role, content, msg_type, card_data, finalize_key) "
                        "VALUES (?,?,?,?,?,?)",
                        (conversation_id, "assistant", text, "text", _card_json, _fkey))
                    if not _cur.rowcount:
                        # 唯一索引挡下 = 本轮已有固化消息（正常完成路径先落了）。
                        # 不能继续往下归档，否则会把同一轮产物归档两次。
                        print("[_persist_partial_stream] 未写入：本轮已有固化消息（finalize_key 唯一）"
                              " conv=%s key=%s" % (conversation_id, _fkey), flush=True)
                        return
                else:
                    print("[_persist_partial_stream] ⚠ messages 表缺 finalize_key 列（旧库/夹具库）："
                          "本次固化仍会落库，但**不写幂等键** ⇒ /recovery 会把该轮判为「未落库」，"
                          "且同轮可能双写。请执行数据库迁移补齐该列。conv=%s" % (conversation_id,),
                          flush=True)
                    _cur = conn.execute(
                        "INSERT INTO messages "
                        "(conversation_id, role, content, msg_type, card_data) "
                        "VALUES (?,?,?,?,?)",
                        (conversation_id, "assistant", text, "text", _card_json))
                try:
                    from core.write_log import wrote as _wlog
                    _wlog("msg_partial_freeze", msg_id=_cur.lastrowid,
                          conv_id=conversation_id, reason=reason, chars=len(text))
                except Exception:
                    pass
                # ★ 2026-11-21（conv 999999977 msg 7203 实证）：**停止/断连固化的代码必须一并归档**。
                #   用户已完整看到的 SysML 代码若只进 messages、不进 artifacts/sysml_versions
                #   ⇒ 产物入口/版本链里没有这轮产出（实测该轮 14k 字用例视图代码，
                #   产物 0 条），下一轮"基于上一版修订"也没有基线可用。
                #   与澄清路径"澄清会 return 走不到 _archive_artifacts"（见 _clarify_finish_events）
                #   同族：**凡是正文落库的路径都必须归档**。
                #   ⚠️ 单独 try 包住：归档失败绝不能连累消息固化回滚（消息保住 > 产物齐全），
                #      且失败必须留痕（flush）。
                try:
                    _archive_artifacts(conn, conversation_id, _cur.lastrowid,
                                       _card_json, text, "chat")
                except Exception as _ar_err:      # noqa: BLE001
                    print(f"[_persist_partial_stream] 固化消息归档失败（消息已保住）：%r"
                          % (_ar_err,), flush=True)
                conn.execute("UPDATE conversations SET updated_at=CURRENT_TIMESTAMP WHERE id=?",
                             (conversation_id,))
        except Exception as _persist_err:
            # 固化失败不掩盖原始异常，但**必须留痕**（原来 `pass` 静默：
            # 去重/写入这类缺陷会完全不可见，2026-10-10 的重复落库就是这样漏掉的）。
            print(f"[_persist_partial_stream] 固化失败（reason={reason}）：{_persist_err!r}",
                  flush=True)

    def _clarify_finish_events(self, conversation_id, user_input, intent, branch, attachments,
                               forced_intent, skill_name, team, clarify_req,
                               source="ask_user", title="❓ AI 执行中需要你确认后才能继续",
                               content="", exec_card=None):
        """澄清收口（生成器）：落挂起 + 归档已取回文档 + 发 clarify_ask 卡 + 发 done。

        ★ 2026-10-27：抽出来的唯一理由是**第二处调用点**——评估器判定
        `needs_user` 时也要走同一条收口（否则"需要你拍板"只能留在正文里，
        用户得自己另起一轮，正是米爸反馈的现象）。
        抽方法而不是复制粘贴：这段含"先归档再等回答"这条**踩过坑的**纪律
        （澄清会 `return`，走不到 persist 的 `_archive_artifacts` ⇒ 已取回文件丢失），
        复制一份必然在下一次修改时漂移。

        调用方约定：`yield from` 之后必须 `return`（本方法已发 done，主流程收尾）。
        """
        from agent.clarify_dedup import as_question_list
        _iqs = as_question_list(clarify_req)
        if not _iqs:
            return                      # 全部已答：不落空澄清卡
        _mid = self._persist_clarify(conversation_id, user_input, intent, branch, attachments,
                                     forced_intent, skill_name, team, _iqs,
                                     content=content, card_data=exec_card)
        # 澄清不是失败：已经拿到的文件必须先落库，再等用户回答。
        try:
            if getattr(self, "_tool_sysml_docs", None):
                with db_conn() as _c_ar:
                    _archive_artifacts(_c_ar, conversation_id, _mid or 0,
                                       "{}", "", intent,
                                       tool_docs=self._tool_sysml_docs)
                    try:
                        from agent import async_jobs as _aj3
                        _aj3.link_archived(_c_ar, conversation_id, self._tool_sysml_docs)
                    except Exception:
                        pass
                self._tool_sysml_docs = []
        except Exception:
            pass
        yield {"type": "clarify_ask", "questions": _iqs, "intent": intent,
               "title": title,
               "message": str(user_input)[:200], "source": source}
        yield {"type": "done", "data": {
            "ok": True, "clarify_asked": True, "intent": intent,
            "content": "AI 执行中需要你确认（详见澄清卡片，回答后将继续）",
            "msg_type": "clarify", "usage": {}, "questions": _iqs,
            "message_id": _mid or 0, "clarify_source": source}}

    def _hil_confirm_finish_events(self, conversation_id, intent, confirm_req,
                                   content="", exec_card=None):
        """★ 2026-10-28（写前确认 HITL）收口：发确认卡事件 + done，结束本次流。

        ## 与 `clarify_required` 的关系：**同构但不同源**
        - 同构：都中断本轮 → 发一个"等你"的事件 → 落痕迹 → done → 用户处理完**另起一轮**；
        - 不同源：澄清的状态在 `conversations.pending_clarify`（单张），
          写前确认的状态在 `hil_confirmations`（**多张单**，每张一个确认单）。

        ## 为什么发**独立事件类型**而不是塞进工具结果文本
        现状前端是从工具结果文本里**正则抠**确认单号（`/确认单\\s*#(\\d+)/`，
        `static/js/mods/11-pipeline.js:465`）⇒ 后端改一个字就失效。
        ⇒ 新事件 `hil_confirm` 自带 `confirmation_id` / `tool` / `arguments` / `preview`，
        前端直接消费（老前端无此分支 ⇒ 静默忽略，**不破坏现有消费方**）。

        ⚠️ 此刻**尚未发生任何副作用**（统一闸在执行之前拦截）⇒ 事件文案必须让人敢批。
        """
        _mid = self._persist_hil_confirm(conversation_id, intent, confirm_req,
                                         content=content, card_data=exec_card)
        yield {"type": "hil_confirm",
               "confirmation_id": int((confirm_req or {}).get("id") or 0),
               "tool": (confirm_req or {}).get("tool") or "",
               "tool_type": (confirm_req or {}).get("tool_type") or "",
               "level": (confirm_req or {}).get("level") or "confirm",
               "match_key": (confirm_req or {}).get("match_key") or "",
               "kind": (confirm_req or {}).get("kind") or "",
               "preview": (confirm_req or {}).get("preview") or "",
               "arguments": (confirm_req or {}).get("arguments") or {},
               "batch_count": int((confirm_req or {}).get("batch_count") or 1),
               "batch_merged": bool((confirm_req or {}).get("batch_merged")),
               "conversation_id": int(conversation_id or 0),
               "timeout_at": (confirm_req or {}).get("timeout_at") or "",
               "title": "⏸ 写操作待人工确认",
               "message": "批准后才会真正执行；在此之前不会产生任何副作用。"}
        yield {"type": "done", "data": {
            "ok": True, "hil_confirm": True, "intent": intent,
            "content": "写操作已进入人工确认队列（批准后才会执行）",
            "msg_type": "hil_confirm", "usage": {},
            "confirmation_id": int((confirm_req or {}).get("id") or 0),
            "message_id": _mid or 0}}

    def execute_stream(self, user_input, conversation_id, branch="dev", provider_id=None,
                       attachments=None, forced_intent=None, skill_name=None, user=None, dry_run=False,
                       team=None, scope_id=None, scope_ids=None, scope=None, resume_run_id: int = 0,
                       resume_of_user_msg_id: int = 0, resume_append: str = "", _tracer=None,
                       deadline_ts: float = 0.0, session_conv_id: int = 0, overrides=None,
                       ui_intent_override: str = ""):
        """流式执行（V2.3.2 优化：AI 输出流式 + 执行过程可观测）。生成器逐段产出 SSE 事件：

        {"type":"stage","name":..., "status":"run|done"}   右侧智能体执行状态
        {"type":"agent","status":"run|done",...}           子智能体执行（路由到的 Agent）
        {"type":"reasoning","delta":...}                    思考过程（LLM reasoning 增量）
        {"type":"progress","delta":...}                     系统进度提示（#10 拆型：原混在 reasoning 里仅靠 kind 区分）
        {"type":"tool","status":"run|done",...}             工具调用结果
        {"type":"token","delta":...}                        LLM 增量文本
        {"type":"done","data":{...}}                        最终结果（与 execute 返回结构一致）
        {"type":"error","message":...}
        dry_run: 编排子任务流式执行时置 True（不落库，仅产出事件）。
        team: 团队模式（AI 会话页「工作流」下拉）——主 Agent 团队负责人统一调度：
        意图识别/任务拆分/计划制定/任务分派（委派候选收敛到团队成员）/内容整合输出。
        session_conv_id: **会话级工具的归属会话**（★ 2026-10-30 新增）。
        编排子任务以 `conversation_id=0` 嵌套调用本方法（约定：0 = 不落 messages），
        但 `_tool_conv_ctx` 也取自该参数 ⇒ 子任务里所有"会话级工具"与工具留痕都成了
        conv=0：
          · `todo_write` 直接报「无会话上下文，无法建待办」（真机 1478 条 conv=0 留痕）；
          · `tool_call_logs.conversation_id=0` ⇒ 用户在「执行过程」里看不到子任务的工具；
          · HIL 确认单 / 写入闸也挂错会话。
        而这些失败又计入失败轮 ⇒ 加速撞 `max_failed_rounds` ⇒「无辜终止」。
        故把两者拆开：`conversation_id` 管**消息落库**（子任务仍传 0，语义不变），
        `session_conv_id` 管**会话级能力归属**（子任务传父会话 id）。
        缺省 0 ⇒ 回落到 conversation_id，非编排路径行为逐字节不变。

        _tracer: P0-b 会话级 ConversationTracer（/chat/stream 入口创建）。**显式传参**
        而非全局查找：execute_stream 的同步生成器整体跑在 SSE 心跳 daemon 线程
        （core/sse.iter_with_heartbeat_async），ContextVar 不跨线程继承，深层挂载点
        （tool/rag/llm）经 set_current_tracer 在本线程落地后才能被 current_tracer() 拿到。
        编排子任务流不传（_tracer=None）⇒ 全部打点退化为 no-op。
        """
        attachments = attachments or []
        # ★ 2026-11-20：本轮墙钟起点（统计随消息落库，刷新后仍可见）。
        import time as _t_stats
        _stats_t0 = _t_stats.time()
        _tokens_used = 0   # done 事件在早退路径也要能取到（不能依赖 card 装配执行过）
        # ★★ 2026-10-30（P0 缺口②）：**单请求墙钟预算**。
        #   传 `deadline_ts`（绝对时间戳，`time.time()` 口径）而非"剩余秒数"：
        #   剩余秒数每过一层都要重算，任一层忘了减就放大预算；绝对时间戳幂等。
        #   为什么必须有它（《运行时评估》实测）：改前只有 `auto_continue_deadline_s`
        #   （"自动续跑"的闸）与 `subtask_idle_timeout_s`（子任务级），**整轮无上限** ——
        #   实测存在 run 跑到 918s（15 分钟）仍算正常返回，异常批次可无限占资源。
        #   语义：到点**不是 kill**，是收尾并保留已产出（走既有 done/断点固化路径）。
        _deadline_ts = float(deadline_ts or 0.0)
        # ★ 同一份截止时间也挂到实例上，供**编排路径**读取。
        #   为什么这里用实例属性而不是逐层加签名参数（与 `_tracer` 的做法不同）：
        #     · `_tracer` 必须显式传，是因为它要**跨线程**（ContextVar 不继承）；
        #       `_deadline_ts` 全程在同一 pipeline 实例内，不跨线程边界；
        #     · 编排链路有 3 个调用点 + 2 层包装（`_stream_orchestrated_traced`
        #       → `_stream_orchestrated_flow`），逐个加参数要改 5 处且每个都能漏；
        #     · **每请求新建 pipeline**（`agent/__init__.py:get_pipeline`，已有门禁
        #       `verify_pipeline_concurrency` 守 9/9），所以实例属性天然是请求私有的，
        #       不存在并发串味。这是"实例字段"能安全用于请求级状态的**前提条件**。
        #   ⚠️ 2026-10-30（门禁实测）：**赋值必须放在 `reset_request_state` 之后**。
        #     清零函数的纪律是"早于本方法内任何 `self.X =`"，而这里先赋值再清零
        #     ⇒ 刚设好的 deadline 会被自己抹掉（`verify_request_state_reset` A1 判红）。
        #     现在顺序改为：算局部 → 清零 → 再落实例属性。
        # ★ 2026-10-30：登记到**线程局部**，供 llm 层把每次调用的 timeout 压到剩余预算内。
        #   为什么需要这一层（实测 conv 9771）：墙钟只在主循环边界判是不够的 ——
        #   planner 的**单次** LLM 调用阻塞了 56.9s（span: unclosed_at_flush），
        #   而 planner 在编排主循环之前 ⇒ 循环检查一次都没跑到，用户等了 61s。
        #   线程局部而非 ContextVar：pipeline 生成器与 LLM 调用在**同一 daemon 线程**内，
        #   不需要跨线程继承（`_tracer` 之所以显式传参，是因为它跨线程）。
        try:
            from core import runtime_state as _rs_dl
            _rs_dl.set_thread_deadline(_deadline_ts)
        except Exception:
            pass
        # ★ 2026-10-31：本轮临时推理参数覆盖 —— 与 deadline 同一登记点（同一 daemon 线程）。
        #   必须在**这里**登记（生成器顶部），因为整个生成器体跑在 SSE daemon 线程内；
        #   在路由层（async 主协程）登记会落在另一个线程 ⇒ LLM 层读不到。
        try:
            from core import runtime_state as _rs_ovr
            _rs_ovr.set_llm_overrides(overrides)
        except Exception:
            pass
        # ★ 2026-11-13（#56）：**会话级附件继承** —— 附件是会话资源，不必每轮重传。
        #   实测根因（会话 9571）：用户 02:49 上传 doc 848，04:26/04:41 两轮追问
        #   「再次分析上传附件的内容」时请求里 **attachments=[]**
        #   ⇒ `_att_sections` 为空 ⇒ `read_attachment_section` 工具压根没进 tools_def
        #   ⇒ 模型既没正文也没取正文的工具 ⇒ 只能重复「读不到第 5/6/7 章」。
        #   继承必须在**入口**做（不能等到附件解析点）：编排分支在附件解析**之前**
        #   就 return 了，只在解析点继承 ⇒ 编排路径永远继承不到。
        #   ⚠️ 落库仍用**显式附件**（`_att_explicit`）——继承的附件不写进本轮 user 消息，
        #   否则每次追问都堆一份相同附件（历史膨胀 + 前端附件栏重复显示）。
        _att_explicit = list(attachments)
        attachments = self._inherit_session_attachments(conversation_id, attachments)
        # P1-30（2026-10-09）：**请求级瞬态状态统一清零**（与 execute.py 同源同处）。
        # ★ 位置纪律：**必须早于本方法内任何 `self.X =` 赋值**（`self._mem_ctx = ...`），
        #   否则清零会抹掉本次请求刚设好的上下文。
        #   根因与实测证据见 `common.reset_request_state` 的 docstring。
        reset_request_state(self)
        # ★ 2026-10-30：清零**之后**再落实例属性（顺序是硬约束，见上方「赋值必须放在
        #   reset_request_state 之后」）。`_deadline_ts` 已登记进清零清单 ⇒
        #   上一轮残留不会漏进本轮；本行再把本轮的值写回。
        self._deadline_ts = _deadline_ts
        # P0-b（M2）：把会话 tracer 落入**本线程** ContextVar —— 执行流跑在 SSE 心跳
        # daemon 线程，入口线程 set 的值不继承；深层挂载点（M3 tool / M4 rag / M5 llm）
        # 全部经 current_tracer() 取，取不到即 no-op（降级安全）。
        if _tracer is not None:
            try:
                from services.orch_span import set_current_tracer as _set_ct
                _set_ct(_tracer)
            except Exception:
                pass   # 观测装配失败绝不阻断主流程（不静默：span 缺失在 monitor 页可见）
        # 2026-09-29：user 消息在流开始即落库（原在流收尾与 assistant 一并 INSERT）。
        # 修「流式进行中库中 0 条消息 → 切页再切回，selectConv 渲染空态覆盖 #stream-ai 现场」；
        # 也顺带修复澄清路径（clarify_ask 提前 return）user 消息从未落库的缺口。
        # 收尾块只插 assistant（三处已同步去除 user INSERT）；dry_run=True（编排子任务流式）不落库。
        # ⚠️ resume_run_id 非 0 时**必须跳过**：恢复不是新一轮对话，`user_input` 传的是空串
        # （真实输入存在检查点里，只用于重建 goal）——照插会在会话里留下一条空 user 消息。
        # 这是批次 2 自查时才发现的缺陷：入口落库是无条件的，而恢复路径本不该产生新轮次。
        # ★ 2026-10-17（米爸 Q1 DB 层收口）：`resume_of_user_msg_id` 非 0 = 澄清续答 ——
        #   同样不新起 user 轮次，改为把澄清补充**追加到触发本轮澄清的那条 user 消息**上
        #   （一轮 = 一条 user 消息；AI 的澄清卡与续答输出同属该轮，刷新后与直播一致）。
        if not dry_run and not resume_run_id and not resume_of_user_msg_id:
            try:
                with db_conn() as _conn0:
                    _conn0.execute(
                        "INSERT INTO messages (conversation_id, role, content, msg_type, card_data, attachments) VALUES (?,?,?,?,NULL,?)",
                        (conversation_id, "user", user_input, "text", json.dumps(_att_explicit, ensure_ascii=False))
                    )
                    _conn0.execute("UPDATE conversations SET updated_at=CURRENT_TIMESTAMP WHERE id=?",
                                   (conversation_id,))
            except Exception:
                pass   # 入口落库失败不阻断流：收尾 done 事件仍会到达，避免整轮白跑
        elif not dry_run and not resume_run_id and resume_of_user_msg_id and conversation_id:
            # 追认追加：目标 user 消息必须同会话同角色，防跨会话/错角色写入
            try:
                with db_conn() as _connR:
                    _cur = _connR.execute(
                        "UPDATE messages SET content = COALESCE(content,'') || ? "
                        "WHERE id=? AND conversation_id=? AND role='user'",
                        (resume_append or "", int(resume_of_user_msg_id), int(conversation_id)))
                    _hit = _cur.rowcount or 0
                    if _hit:
                        _connR.execute("UPDATE conversations SET updated_at=CURRENT_TIMESTAMP WHERE id=?",
                                       (conversation_id,))
                if not _hit:
                    raise RuntimeError(f"追认目标 user 消息不存在（id={resume_of_user_msg_id}）")
            except Exception as _re:
                # 兜底：追不上（消息被删/跨会话）就按老行为落一条新 user 消息 ——
                # 内容不丢，只是轮次退回"新起一条"（可视化为两条 user 气泡）。
                print(f"[resume-append] 追加失败，回退新 user 消息：{_re!r}")
                try:
                    with db_conn() as _conn0:
                        _conn0.execute(
                            "INSERT INTO messages (conversation_id, role, content, msg_type, card_data, attachments) VALUES (?,?,?,?,NULL,?)",
                            (conversation_id, "user", user_input, "text", json.dumps(_att_explicit, ensure_ascii=False))
                        )
                except Exception:
                    pass
        # 记忆作用域上下文（对齐 mem0）：本会话的 conversation_id + 当前用户，供记忆读写取作用域
        self._mem_ctx = {"conversation_id": conversation_id, "user": user}
        # P0-c（2026-10-03 评估）：开启链路上下文 —— 本次请求内所有 LLM 调用自动带上
        # conversation_id / trace_id（llm/_record_usage 消费），使用量可从会话下钻到单次调用。
        # 编排子任务会以 conversation_id=0 嵌套调用本方法 —— 此时**不重开** trace，沿用外层
        # （否则每颗子任务都会生成新 trace_id，整轮成本无法聚合）。
        try:
            from core.audit import begin_trace, bind_trace, trace_context as _tctx_ex
            _exist = _tctx_ex()
            _trace = begin_trace(conversation_id=int(conversation_id or 0)) \
                if (conversation_id or not _exist.get("trace_id")) else _exist
        except Exception:
            _trace = {}
        # ★ P0-3（2026-10-27）：把本轮 trace_id 落到实例上，供 `_log_tool_call` 写进
        #   `tool_call_logs.trace_id`。**这是任务级追溯的 JOIN 键** ——
        #   `llm_usage_stats` 早就按 trace_id 聚合，而工具调用日志此前只有
        #   `run_id`（主对话路径恒 0，因为单 Agent 直行没有编排批次）⇒ 两套 id 不可 JOIN，
        #   回答不了「这一轮对话调了哪些能力、花了多少钱」。
        #   取值与 LLM 侧**同源**（同一个 `begin_trace` 产物，不是另造一个 id）。
        self._tool_trace_id = str((_trace or {}).get("trace_id") or "")
        # ★ 请求 3（2026-10-27）：单 Agent 直行路径的 run_id 归正。
        #   此前 run_id 只由 `_stream_orchestrated_flow`（line 482）赋值 —— 那是编排批次号；
        #   主对话（单 Agent 直行）从不赋值 `self._tool_run_ctx` ⇒ `_log_tool_call` 读到的恒 0
        #   （走查 P0-3 记为"设计如此"）。但"设计如此"埋两雷：
        #     ① 直行路径的工具调用无法按 run 归批（只能靠 trace_id，而 run_id / trace_id 是两套体系）；
        #     ② 任何按 run_id 做统计/分组的看板都会把绝大部分流量（单 Agent 直行）漏掉 ⇒ 误导性空图。
        #   彻底修法：把"一轮对话"明确定义为一个 run。编排路径已有 run（批次号），直行路径在此
        #   就地分配一个 run_id（与编排同源的 TaskQueue.new_run_id），供 `_log_tool_call` 收口写入。
        #   ⚠️ 仅顶层轮次分配：嵌套子 Agent（conversation_id=0，复用外层 trace）**不重分配**，
        #   以免覆盖父编排已设的 run_id（见 _stream_orchestrated_flow:831 给 sub._tool_run_ctx 赋值）。
        if conversation_id:
            try:
                from services.task_queue import TaskQueue
                from database import db_conn as _dbc
                with _dbc() as _c:
                    self._tool_run_ctx = int(TaskQueue.new_run_id(_c) or 0)
            except Exception:
                self._tool_run_ctx = 0
        else:
            self._tool_run_ctx = 0

        self._mem_project_id_cache = None   # 每次执行清缓存：缓存只在本请求内有效，防跨会话串味
        # ★ P0-4（2026-10-26）：RAG 侧记忆召回结果（单一真源用）。**每轮必须重置** ——
        #   否则本轮未走检索时，会消费到**上一轮**的 memory_hits（跨轮串味）。
        self._rag_memory_hits = []
        try:
            # V2.4 会话内执行过程持久化：累计思考/工具调用 → 写入 card_data.exec（前端历史消息还原）
            exec_reasoning = []
            # ★ 2026-10-28（用户反馈「不用给出统一的思考过程的输出」）：
            #   **系统进度提示与模型 CoT 分两条通道**。
            #   此前 7 处系统提示（收到补充指令/判断需要调工具/工具结果弱相关/
            #   重复调用收敛/写操作已记入/harness 持续工作）都 append 进 exec_reasoning
            #   ⇒ 落库后前端统一渲染成一个大块「💭 思考过程」（06-cards.js:20），
            #   用户看到的就是"一堆统一思考过程"，而不是归到对应执行环节。
            #   现在：真 CoT 进 exec_reasoning（心智链），系统提示进 exec_notices（带 kind），
            #   前端按 kind 收编到对应环节。
            exec_notices = []
            exec_tools = []
            card_data = "{}"  # dry_run=True（编排子任务流式）不落库，done 事件仍引用 → 兜底空卡

            # 2026-09-29（用户五轮反馈4）：流式部分内容固化 —— llm_content 提前初始化（异常路径引用），
            # _orch_acc 收集编排路径的 token（直行路径已由 llm_content 承担）。
            llm_content = ""
            # ★★ 2026-10-27（用户反馈「中途执行失败后之前输出的内容没有任何展示」）：
            #   `_streamed_acc` = **本轮真的发给过用户的正文**，只增不减、跨自主续跑轮不复位。
            #   为什么不复用 llm_content：`llm_content` 在半途会被两处**清空**
            #     · 每轮续跑起点（`llm_content = ""`，续跑要干净起步）；
            #     · 最终生成前收到补充指令时（`llm_content = ""`，强制按新指令重答）。
            #   而这两处清空**之前**用户已经在屏幕上看到过内容；若失败只按 llm_content 固化，
            #   那些内容照样蒸发（"第 2 轮失败"就是这种形态）。
            #   ⚠️ 用单槽 list 是为了可变：except / GeneratorExit 分支在**闭包外**也要读到它。
            _streamed_acc = [""]
            # ★ 2026-10-17（米爸「harness 持续工作」）：跨自主续跑轮的完整产出。早初始化是为了异常/断开路径（下方 except）引用不炸。
            _full_content = ""
            _orch_acc = []

            def _yield_collect(src, acc):
                """包装编排子生成器：顺手收集 token 增量，供异常/断开时固化已生成内容。"""
                for _ev in src:
                    if isinstance(_ev, dict) and _ev.get("type") == "token":
                        acc.append(_ev.get("delta") or "")
                    yield _ev
            self._load_db_agents(user)  # P0 平台化：DB 驱动 Agent 注册表（P1-8：按用户隔离）
            self._last_skill_hits = []
            # 团队模式：校验主 Agent（团队负责人）。C1/C3：此处**不再**直接置 team_forced=True
            # —— 是否编排改由团队定义路由决策（`_team_route_decision`）在意图识别之后判定，
            # 否则问「你好」也会跑一次完整 Planner-Executor。
            team_forced = False
            team_intent = None
            team_def = None
            team_decision = None
            team_direct = False
            # ★ 2026-10-17：澄清探测的 quick_pick 判据取**用户入口原值**（intent_override），
            #   不是被 team/R1 覆写后的 forced_intent。覆写后的值恒非空 ⇒ `_clarify_skip_reason`
            #   对每个带 team 的请求都返回 quick_pick ⇒ 内容级澄清（阶段 1.5）在 UI 路径
            #   **恒被跳过**（2026-10-16 R1 引入的回归：选主 Agent ≠ 用户说明了建模内容）。
            #   注意与 `_persist_clarify` 的分工：那里存覆写后的值（续答定向用），这里只看入口。
            _clarify_gate_intent = forced_intent
            if team:
                team_def = self._team_definition(team)
                team_intent = self._resolve_team(team)
                if not team_intent:
                    yield {"type": "error", "message": (
                        f"智能体团队不存在或未启用：{team}，请到「Agent 管理」创建主 Agent 并启用后重试")}
                    return
                # ★ 2026-10-16（米爸决策 R1+R2）：**主 Agent 优先于 forced_intent**。
                #   原写法 `forced_intent = forced_intent or team_intent` 让 forced_intent 压过主 Agent，
                #   而 forced_intent 会话由前端隐藏 select（quick-agent）从 localStorage 恢复 ⇒
                #   选「智源对接agent」却被 residual requirement_analysis 劫持（会话 9367 / 消息 4029 实测）。
                #   现在：用户显式选了主 Agent，就以主 Agent 为准，forced_intent 一律丢弃。
                #   ⚠️ forced_intent **参数本身必须保留** —— 编排内部
                #   （workflows/nodes.py:88、planner.py:278、stream.py:267/536 分派子 Agent）
                #   仍靠它直连指定 Agent；此处只改"用户入口"这条路径的优先级。
                if forced_intent and forced_intent != team_intent:
                    # ★ 2026-10-28：补 kind=progress —— 这是**系统告知**不是模型思考。
                    #   不带 kind 时前端走 procAddThinking（"AI 思考"框），
                    #   用户根本看不到"为什么是这个执行主体"（用户反馈③的成因之一）。
                    _subj_note = (f"（执行主体）已按你选择的主 Agent「{team_intent}」执行；"
                                  f"忽略外部传入的定向值 {forced_intent}")
                    exec_notices.append({"kind": "progress", "text": _subj_note})
                    yield {"type": "progress", "delta": _subj_note, "kind": "progress"}
                    forced_intent = None
                else:
                    forced_intent = team_intent
                # ★ 2026-10-16 R1：把所选主 Agent **落到会话**，供后续任何未显式带 team 的
                #   请求回读（澄清续答/换标签页/新接口忘传都不再静默掉回通用 Agent）。
                self._save_main_agent(conversation_id, team_intent)
                # ★ 2026-10-29：记下本轮主 Agent，供工具构建继承其平台能力（MCP/技能）。
                #   事故依据（conv 9754）：主 Agent「智源对接agent」绑了 zhiyuan-dev-mcp（71 个工具），
                #   但团队路由把请求定向给成员「工程建模方案设计Agent」（MCP 绑定数=0）
                #   ⇒ `_build_tools_def("design")` 只取成员自己的绑定 ⇒ **71 个智源工具全部消失**
                #   ⇒ 模型如实回答"当前工具清单无智源 MCP 查询工具，无法拉取工程数据"
                #   ⇒ 全程空转，最终异常中断。用户选择了具备该能力的主 Agent，
                #   能力却因"定向到成员"而丢失，这与选择意图直接冲突。
                self._team_main_agent = team_intent or ""
            elif conversation_id and int(conversation_id) > 0:
                # ★ 2026-10-16 R1：请求未带 team ⇒ 回读会话绑定。命中则按它执行并**明示**，
                #   让"为什么是这个 Agent"始终可解释（不静默继承）。
                _bound = self._load_main_agent(conversation_id)
                if _bound:
                    team_intent = _bound
                    forced_intent = forced_intent or _bound
                    # ★ 2026-11-06（方案②）：**回读绑定这条分支也必须记下主 Agent**。
                    #   旧实现只在「请求显式带 team」的分支设置 `_team_main_agent`（上面 4352 行），
                    #   而续答 / 刷新页面 / 前端没传 team 时走的是本分支 ⇒ 成员定向后
                    #   `_build_tools_def` 只取成员自己的绑定，主 Agent 的 MCP 能力全部丢失
                    #   （实测 knowledge_qa 只有 4 个本地工具、0 个 MCP）。
                    #   继承机制本身已在 tools.py:240 实现，这里只是把"用户选过的主 Agent"
                    #   在**所有**入口都如实登记，不再因入口不同而产生能力差异。
                    self._team_main_agent = _bound
                    # ★ 2026-10-28（用户反馈③「我只是输入一段V2代码让AI校验，
                    #   他自动读取了智源的工程数据」）：用户看到的"自动用智源"，
                    #   真因是**本会话绑定的主 Agent 覆盖了意图**，而这条说明
                    #   原来以纯 reasoning 形式发出去 ⇒ 落进"AI 思考"框，用户看不到。
                    #   现在：① 走 progress 通道（界面可见）；② 进 exec_notices 落库；
                    #   ③ 结构化写进意图识别 stage 的 exec_subject 字段（下一段代码）。
                    _subj_note = (f"（执行主体）本次未指定主 Agent，已按本会话绑定的"
                                  f"「{_bound}」继续执行；如需更换，请在输入框上方重新选择主 Agent")
                    exec_notices.append({"kind": "progress", "text": _subj_note})
                    self._exec_subject_note = _subj_note
                    yield {"type": "progress", "delta": _subj_note, "kind": "progress"}
            # ── 阶段 1：意图识别（V2.7：无论是否指定智能体，一律执行识别——
            # 指定智能体只作"执行 Agent 定向"，不再跳过识别；目标/槽位/澄清/多意图都依赖识别结果）──
            yield {"type": "stage", "name": "意图识别", "status": "run"}
            # P0-1：Glossary 归一化（带 conn 的 detect 优先术语归一化）
            # P0-2：轻量 DST——读取会话级当前意图，无信号时继承
            dst = self._load_conversation_dst(conversation_id)
            # P0-5（2026-09-30）：历史联合召回 —— 取最近几条**用户原话**，只供识别的低置信段
            #   使用（**不喂规则层**：实测历史里的强特异词会以 0.95 劫持路由，详见
            #   IntentRouter._sanitize_history）。开关 intent.history_recall。
            _hist = self._load_history_for_intent(conversation_id)
            try:
                with db_conn() as _conn:
                    _detected = self.router.detect(user_input, conn=_conn,
                                                   prev_intent=dst["intent"] or None,
                                                   history=_hist)
            except Exception:
                _detected = self.router.detect(user_input, prev_intent=dst["intent"] or None,
                                               history=_hist)
            intent = forced_intent or _detected
            # ★ 2026-11-07（米爸第 15 轮 P0-2）：**用户改选 → 样本池回流**。
            #   位置必须在 `_detected` 算出之后 —— 只有这里拿得到"系统原判"，
            #   且 `ui_intent_override` 是 HTTP 入口透传的**显式标记**，
            #   不会把编排内部 `forced_intent` 误当成用户纠错。
            #   写 suggested 不写 confirmed（人工审核才生效），异常静默不拖慢请求。
            if ui_intent_override:
                try:
                    from services.intent_override_feedback import record_override as _rec_ov
                    _im = self.router.get_last_meta() or {}
                    _rec_ov(user_input, ui_intent_override, detected=_detected or "",
                            route=str(_im.get("route") or ""),
                            conf=float(_im.get("confidence") or 0))
                except Exception:
                    pass
            # ★★ 2026-11-06：**短续句不得落到「通用问答Agent」**（无工具、无上下文）。
            #   事故（conv 990485，14:54）：用户发「继续」，被判 intent=chat / route=inherit，
            #   执行主体变成「通用问答Agent」⇒ 生成阶段 0 字正文 ⇒ 收口只能写一句
            #   "连接中断或服务端异常"（用户据此误判成服务重启）。
            #   语义：用户已选定主 Agent，「继续」是**接着上一轮干**，不是闲聊 ——
            #   按主 Agent 执行既保住工具能力，也保住上下文。
            #   回退开关：intent.continue_uses_main_agent=False。
            if intent == "chat" and team_intent and conversation_id:
                try:
                    from core.config import get as _cfg_cont
                    _cont_ok = bool(_cfg_cont("intent", "continue_uses_main_agent", True))
                except Exception:
                    _cont_ok = True
                try:
                    _is_cont = self.router._is_short_continuation(user_input)
                except Exception:
                    _is_cont = False
                if _cont_ok and _is_cont:
                    intent = forced_intent = team_intent
                    self._team_routed_to = ""
                    _cont_note = (f"（执行主体）「{user_input.strip()[:12]}」是对上一轮的续写，"
                                  f"已按主 Agent「{team_intent}」接着执行（不反问、不降级为闲聊）")
                    exec_notices.append({"kind": "progress", "text": _cont_note})
                    self._exec_subject_note = _cont_note
                    yield {"type": "progress", "delta": _cont_note, "kind": "progress"}
            # P0-4（2026-09-19）：显式定向（团队/指定 Agent）覆盖语义识别结果时**不静默**。
            # 取舍：显式选择优先（用户选了团队就该按团队走），但差异必须可见——否则
            # 「识别到 A、实际跑 B」用户永远发现不了（会话 351 卡片的 confidence=0 即此形态：
            # 既无置信度、也无任何"为何是该意图"的说明）。
            # P0 和解（2026-10-23 米爸反馈"意图识别与推荐不一致，感觉很不好"）：
            # 不再把系统内部的两裁判分歧用技术措辞推给用户（"两者不一致，
            # 如非所愿请去掉团队/Agent 指定后重发"——读起来像在怪用户）。
            # 显式选择本就优先（行为不变），识别意见降级为一句中性备注，
            # 分歧细节照常进 meta/日志（可观测不减）。
            if forced_intent and _detected and forced_intent != _detected:
                yield {"type": "reasoning", "delta": (
                    f"已按你选择的「{forced_intent}」执行"
                    + (f"（识别意见：{_detected}，仅供编排参考）" if _detected != "chat" else ""))}
            # Task 11 多意图增强（可选项）：多阶段指令 → 附加 multi_intent 序列事件（供前端展示/编排衔接）
            _multi_intent = self.router.detect_multi(user_input)
            # 2026-09-25：阶段序约束**带上每个阶段在说什么**（`{意图}（原句）`）。
            # 修前只传意图名序列（如 "requirement_analysis → design"），planner 只能知道"要哪些阶段"，
            # 不知道各阶段具体干什么（用户原句里的对象/范围全丢了）→ 生成的子任务描述容易泛化。
            # ★ 2026-10-29：拼法抽到 `OrchestrMixin._build_stage_hint`，本处**不再自拼** ——
            #   此前流式与非流式各写一套（非流式干脆没有），正是"两套 prompt 漂移"的老形态。
            #   现在两条路径共用同一个纯函数，结构上不可能再漂。空 ⇒ None（不加段落）。
            _stage_hint = self._build_stage_hint(_multi_intent) or None
            if _multi_intent:
                yield {"type": "multi_intent", "sequence": _multi_intent["sequence"],
                       "raw_subtasks": _multi_intent["raw_subtasks"]}
            # ── C3/C4/C5：团队定义驱动路由（在意图识别之后、取agent_def 之前） ──
            # 为什么必须在这里：路由需要 `_detected`（C4：识别结果要参与决策，
            # 此前 team 模式下被forced_intent 直接覆盖丢弃），而下游全部按 `intent` 取
            # agent_def ⇒ 必须在取 agent_def 之前改写 intent，否则改了不生效。
            if team_def:
                team_decision = self._team_route_decision(
                    user_input, team_def, provider_id=provider_id, detected_intent=_detected or "")
                _act = (team_decision or {}).get("action")
                if _act == "reject":
                    # 明确提示不支持 —— 必须带能力清单与出路，不返回死胡同
                    _msg = self._team_unsupported_message(team_def,
                                                          (team_decision or {}).get("reason"))
                    # ★ 2026-11-04（门禁盘点）：本处是**漏拆**——文案以「（团队路由）」开头
                    #   是系统提示，却仍发 reasoning 且不带 kind ⇒ S2（零残留）漏掉它、
                    #   S3a（带指纹必须是 progress）抓到它。这是"两条判据互补"的实例：
                    #   只守 S2 会漏掉"没写 kind 的系统提示"。
                    yield {"type": "progress", "kind": "progress",
                           "delta": f"（团队路由）{_msg}"}
                    yield {"type": "stage", "name": "团队路由", "status": "skip",
                           "reason": (team_decision or {}).get("reason")}
                    yield {"type": "done", "data": {
                        "ok": False, "intent": intent, "team": team_def.get("intent"),
                        "team_decision": team_decision,
                        "content": _msg, "message_id": 0}}
                    return
                # ★ 2026-10-29：多阶段段数（团队 direct 分支要用；提到分支外只为让 H4 断言
                #   「`elif _act ==` 出现在 team_forced 之前」的字面判据继续成立——断言按字面
                #   锚 `elif _act ==`，写成 `elif (_act == ...` 会让它认不出这一支而误判）。
                _multi_stages = len(((_multi_intent or {}).get("sequence") or []))
                # ★★ 2026-11-06：「会话已有进行中的工作」的统一判据（两处降级点共用）。
                #   为什么需要：团队名册里有一个兜底的 `chat` 成员（通用问答Agent，tools=0），
                #   团队路由对「继续/追问/机制问题」很容易把本轮**定向给这个成员**
                #   （实测 conv 990480/990500：`direct → target='chat'`），
                #   于是执行主体从「智源对接agent」掉成一个**没有工具、也不带平台上下文**的 Agent，
                #   用户看到的却是"我明明说了要取智源数据，怎么总匹配到 chat"。
                #   判据：① 本轮之前发生过对话（_hist 非空）；或 ② 会话上一轮意图不是 chat
                #   （全新会话只打了声招呼的情况仍走通用问答，不为寒暄拉起整套工具）。
                _has_ctx = bool(_hist) or bool((dst or {}).get("intent") not in (None, "", "chat"))
                if _act == "chat":
                    # ★★ 2026-11-06（conv 990480 实测）：**会话已有上下文时不许降级**。
                    #   事故链：用户选定主 Agent「智源对接agent」（绑 zhiyuan-dev-mcp，71 个工具），
                    #   连续三轮「继续之前的工作 / 找到了正确的mcp了嘛 / 任务是怎么分发的…」
                    #   被团队路由判 `_act='chat'` ⇒ `intent='chat'` ⇒ `registry.get('chat')`
                    #   ⇒ 执行主体「通用问答Agent」（tools=0、无平台能力）
                    #   ⇒ 它只能反复答"我从未成功调用过任何智源工具"，用户看到的是
                    #   「我明明说了要获取智源的数据，怎么总匹配到 chat」。
                    #   关键结构缺陷：**这段在 4405 的"续写不降级"之后执行**，
                    #   于是那处升级被这里**静默覆盖**（续写修复对团队型主 Agent 等于没生效）。
                    #   ⇒ 规则：chat 只描述**说话行为**，不是"换个没工具的 Agent 来答"。
                    #     有会话上下文（发生过对话）时，执行主体仍用主 Agent，
                    #     但 `team_direct=True`（直行、不编排）—— 避免为一句追问拉起四阶段。
                    _has_ctx = bool(_hist) or bool((dst or {}).get("intent") not in (None, "", "chat"))
                    _no_demote = bool(team_intent) and _has_ctx
                    if _no_demote:
                        intent = team_intent
                        forced_intent = None
                        team_direct = True
                        self._team_routed_to = ""
                        _keep_note = (f"（执行主体）本轮识别为闲聊类，但会话已有进行中的工作，"
                                      f"仍按主 Agent「{team_intent}」执行（保住了它绑定的平台能力；"
                                      f"不降级为无工具的通用问答）")
                        exec_notices.append({"kind": "progress", "text": _keep_note})
                        self._exec_subject_note = _keep_note
                        yield {"type": "progress", "delta": _keep_note, "kind": "progress"}
                    else:
                        # 短噪声/问候：走通用直答，不编排、不定向团队成员
                        intent = "chat"
                        forced_intent = None
                        team_direct = True
                        # ★ 2026-10-29：记下「本轮执行主体是团队路由改写的」——
                        #   否则 exec_subject.source 只能靠"team 非空"判成 manual，
                        #   变成"用户手动选了 chat/成员"的错误归因（实测 conv 9754）。
                        #   ⚠️ 必须留在 **else 内**：上面「不降级」分支执行主体是主 Agent，
                        #   标成 chat 会把归因写反（本轮改缩进时差点踩）。
                        self._team_routed_to = "chat"
                elif _act == "direct" and (team_decision or {}).get("target") and _multi_stages >= 2:
                    # ★★ 2026-10-29（用户问「是否支持多意图」实测发现的断链）：
                    #   多阶段输入在**团队模式下会被 direct 截断**——只执行一个成员，其余阶段全丢。
                    #   证据（同一句真实请求「分析工程数据 → 生成 IBD 视图 → 完成内容校验」）：
                    #     · detect_multi → 2 段 [design, review]
                    #     · 非团队模式 `_needs_orchestration(multi=...)` → **True**（会编排）
                    #     · 团队 direct 后 `_needs_orchestration(forced_intent='design')` → **False**
                    #       （`forced_intent` 短路 + `team_direct` 短路，两道门同时关）
                    #   ⇒ 用户写了三个阶段，实际只有一个成员在跑 —— 多意图能力等于不存在。
                    #   现在：direct 且识别出 ≥2 阶段 ⇒ 交给**主 Agent 编排**（不是放弃团队模式，
                    #   而是从"定向单个成员"升级为"主 Agent 分派多成员"，这才是团队该有的形态）。
                    #   ⚠️ 不设 team_direct / 不设 forced_intent：两者都会把编排路径关掉。
                    team_forced = True
                    _seq = (_multi_intent or {}).get("sequence") or []
                    _subj_note = (
                        f"（团队路由）本轮识别到 {_multi_stages} 个阶段"
                        f"（{' → '.join(str(x) for x in _seq)}），"
                        f"已由主 Agent「{team_intent}」编排分派"
                        f"（否则只会执行成员「{team_decision['target']}」，其余阶段丢失）")
                    exec_notices.append({"kind": "progress", "text": _subj_note})
                    yield {"type": "progress", "delta": _subj_note, "kind": "progress"}
                    self._exec_subject_note = _subj_note
                elif (_act == "direct" and (team_decision or {}).get("target") == "chat"
                      and _has_ctx and team_intent):
                    # ★★ 2026-11-06：**定向到兜底 `chat` 成员时不许换执行主体**。
                    #   实测（conv 990500，主 Agent=智源对接agent）：
                    #     「继续之前的工作」→ `direct · target='chat'`
                    #     ⇒ intent='chat' ⇒ registry.get('chat') ⇒「通用问答Agent」(tools=0)
                    #     ⇒ 既读不到工程、也不带上下文，只能回"我没找到 MCP"。
                    #   这与「用户已选定主 Agent」直接冲突：chat 是**闲聊兜底成员**，
                    #   不是"换个人来答"的理由。有会话上下文时由主 Agent 直行（不编排）。
                    intent = team_intent
                    forced_intent = None
                    team_direct = True
                    self._team_routed_to = ""
                    _keep_note2 = (f"（执行主体）团队路由本想定向给兜底成员「chat」，"
                                   f"但会话已有进行中的工作，仍按主 Agent「{team_intent}」执行"
                                   f"（保住它绑定的平台能力，不降级为无工具的通用问答）")
                    exec_notices.append({"kind": "progress", "text": _keep_note2})
                    self._exec_subject_note = _keep_note2
                    yield {"type": "progress", "delta": _keep_note2, "kind": "progress"}
                elif _act == "direct" and (team_decision or {}).get("target"):
                    # 定向到团队内最相近/命中的成员直行（仍不编排）
                    intent = team_decision["target"]
                    forced_intent = intent
                    team_direct = True
                    # ★★ 2026-10-29（实测 conv 9751：绑定与执行不一致却无任何说明）：
                    #   该会话 `conversations.main_agent='智源对接agent'`，实际执行的是
                    #   「知识问答Agent」（intent=knowledge_qa），而落库的
                    #   `exec.notices` 是 **null** ⇒ 刷新后完全看不出"为什么换了 Agent"。
                    #   根因：下面两处只 `yield reasoning`，**没有 append 到 exec_notices**，
                    #   而 reasoning 在历史还原里是一条"AI 思考"文本，不是结构化说明。
                    #   本仓已为此付出过一次学费（2026-10-28 同类问题：执行主体说明
                    #   原来以纯 reasoning 发出 ⇒ 落进"AI 思考"框，用户看不到）。
                    #   修法：同一条文案**同时**进 exec_notices（落库可见）。
                    if _detected and _detected != intent:
                        _subj_note = (f"（团队路由）主 Agent「{team_intent}」将本次请求定向给成员"
                                      f"「{team_decision['target']}」"
                                      f"（{team_decision.get('reason') or ''}）；"
                                      f"意图识别结果为 {_detected}")
                    else:
                        _subj_note = (f"（团队路由）主 Agent「{team_intent}」将本次请求定向给成员"
                                      f"「{team_decision['target']}」"
                                      f"（{team_decision.get('reason') or ''}）")
                    exec_notices.append({"kind": "progress", "text": _subj_note})
                    yield {"type": "progress", "delta": _subj_note, "kind": "progress"}
                    # ★★ 2026-10-29（用户问「工程建模方案设计agent 不是主 agent，为啥会匹配到他」）：
                    #   真因就是**这里**——主 Agent「智源对接agent」(main, 12 名成员) 作为团队负责人，
                    #   因意图识别结果 `design` 命中其成员（team_router C4 分支：命中成员直接采纳），
                    #   把本轮**定向给成员 design 直行** ⇒ 下游 `agent_def = registry.get("design")`
                    #   ⇒ 执行主体显示为「工程建模方案设计Agent」。
                    #   旧代码的两个缺陷让这条链路**完全不可见**：
                    #     ① `exec_subject.source` 只用 `"manual" if team` 判定 ⇒ 明明是你选了主 Agent、
                    #        系统内部定向，却被标成「你手动选择」（连排查者都会被误导，实测本轮即如此）；
                    #     ② 说明只进 `exec_notices`（历史还原才看得到），`exec_subject.note` 恒为空。
                    #   现在：source 用独立取值 `team_route`，note 带上主 Agent → 成员的完整说明。
                    self._team_routed_to = intent
                    self._exec_subject_note = _subj_note
                elif _act == "orchestrate":
                    team_forced = True
                else:
                    # ★ 2026-10-16 R2：主 Agent 无成员 → **由本体自主执行**（不是错误，也不静默）。
                    #   改前这里是纯 `team_forced = False`，无任何提示 ⇒ 用户选了主 Agent 却像没选。
                    #   现在把 decide 备好的 notice 显式说出来，并保持 team_direct=True ——
                    #   它必须**拦住**下游 `_needs_orchestration`（否则会另起 Planner-Executor，
                    #   换一个执行主体，与"由所选主 Agent 执行"矛盾）。
                    team_forced = False
                    team_direct = True
                    _notice = (team_decision or {}).get("notice") or ""
                    if _notice:
                        yield {"type": "reasoning", "delta": f"（主 Agent 自主执行）{_notice}"}
                agent_def = self.registry.get(intent)
            else:
                agent_def = self.registry.get(intent)
            hil_level = agent_def.hil_level
            # ★ 2026-10-28（写前确认 HITL）修断链①：**stream 路径从不把 hil_level 赋给 self**
            #   ⇒ `common.py:644` 每请求清成 None 后无人再写 ⇒
            #   `getattr(self,"_hil_level","L0") == "L2"` **恒 False** ⇒ L2 闸永不触发。
            #   （真库实证：agents 表里唯一 L2 的 model_release 从未被强制过。）
            #   现在赋上：统一闸用它作**下限**（只收紧不放宽，见 hil_policy.escalate），
            #   动作级档位仍由策略表决定（行业依据 Suntec：不要给 agent 整体分等级，
            #   要给每个动作分等级 —— agent 级只能当"地板"，不能当唯一判据）。
            self._hil_level = hil_level
            effective_provider = provider_id or self.registry.get_provider_id(intent)  # 优化2
            # ★★ 2026-11-01（米爸）：会话设置是「**会话 + 模型**」维度 ——
            #   必须在确定 effective_provider 之后才读，否则读错模型桶。
            #   合并：会话设置 → 单轮临时（后者更高）。与 execute 同口径。
            try:
                _sess_ov = {}
                if conversation_id:
                    from database import db_conn as _db_conn_ov
                    with _db_conn_ov() as _c_ov:
                        from repositories.conversation_repo import ConversationRepo as _CR
                        _sess_ov = _CR(_c_ov).get_llm_overrides(int(conversation_id),
                                                                effective_provider) or {}
                _merged_ov = dict(_sess_ov)
                _merged_ov.update(overrides or {})
                if _merged_ov:
                    from core import runtime_state as _rs_ovr2
                    _rs_ovr2.set_llm_overrides(_merged_ov)
                self._llm_overrides_effective = _merged_ov
            except Exception:
                _merged_ov = dict(overrides or {})
            # ★ P1-b（2026-10-10）Agent 级模型参数（含 thinking_mode）——
            #   `agents.model_params` 此前是**死配置**（有列、有前端表单，无消费点）。
            #   取一次供本方法所有 chat 调用复用；取不到一律 {} ⇒ 零行为漂移。
            try:
                _agent_mp = self.registry.get_model_params(intent)
            except Exception:
                _agent_mp = {}
            # ★ 会话⊕单轮 的思考强度并入（同名键覆盖 Agent 级）——与 execute 同口径
            try:
                _ovr_lv = str((_merged_ov or {}).get("thinking_level") or "").strip()
                if _ovr_lv:
                    _agent_mp = dict(_agent_mp or {})
                    _agent_mp["thinking_level"] = _ovr_lv
            except Exception:
                pass
            # ── P0-2 断点续跑（2026-10-03）：resume 绕过"意图识别之后的一切前置判定" ──────
            # 为什么必须在这里插队：内容级澄清（`_clarify_detect`）、复杂度判定（`_needs_orchestration`）、
            # 沉淀流程复用（`_try_reuse_planner_flow`）都是**启发式**的。续跑时用户可能一句话都不输入，
            # 这些判定会走向完全不同的分支（甚至直接回落单 Agent 重跑）——那就不是"续跑"而是"重跑"。
            # 结论：resume 是一条**直达通道**，唯一依据是 run_id + 检查点。
            if resume_run_id and not dry_run:
                _ckr = None
                try:
                    from database import get_db as _gdb
                    from agent.orch_checkpoint import load as _ck_load2
                    _c0 = _gdb()
                    try:
                        _ckr = _ck_load2(_c0, int(resume_run_id))
                    finally:
                        try:
                            _c0.close()
                        except Exception:
                            pass
                except Exception:
                    _ckr = None
                if not _ckr:
                    yield {"type": "error", "message": "编排检查点不存在或已被清理，无法恢复该批次"}
                    yield {"type": "done", "data": {"ok": False, "intent": intent,
                                                    "content": "该编排批次不可恢复（无检查点记录）"}}
                    return
                _r_intent = (_ckr.get("intent") or intent or "")
                try:
                    _r_agent = self.registry.get(_r_intent)
                except Exception:
                    _r_agent = agent_def
                _r_text = (_ckr.get("user_input") or user_input or "")
                yield from _yield_collect(self._stream_orchestrated_traced(
                    _r_text, conversation_id, (_ckr.get("branch") or branch), _r_intent,
                    _r_agent, getattr(_r_agent, "hil_level", hil_level),
                    IntentRouter.extract_kb_tags(_r_text), attachments, None, user,
                    int(_ckr.get("provider_id") or effective_provider or 0) or None,
                    resume_run_id=int(resume_run_id)), _orch_acc)
                return
            # P1 意图结构化拆解 + P2 用户上下文
            # P0-2：槽位跨轮合并——上轮槽位为底，本轮新值覆盖（entities/constraints 并集）
            # P1-4（2026-10-01）：带上 conversation_id/user_input —— 换话题时丢弃历史槽位
            slots = self._merge_slots(dst["slots"], self.task_decompose(user_input, intent),
                                      conversation_id=conversation_id, user_input=user_input)
            user_ctx = self._build_user_context(user)
            kb_tags = IntentRouter.extract_kb_tags(user_input)
            # 控制标签（#工程数据/#知识库）只作触发信号，不并入检索词
            _kb_query_tags = [t for t in kb_tags if t not in ("工程数据", "知识库")]
            kb_hint = f" + {' + '.join('#' + t for t in _kb_query_tags)}" if _kb_query_tags else ""
            req_scope, scope_att, effective_kb_scope = self._resolve_req_scope(scope_ids, scope_id, scope, agent_def)
            # ★ 2026-11-14（胶水 ④⑤，与 execute.py 同口径）：需求校验意图加载标准档案，
            #   并把本轮 kb_scope 挂到实例供 graph_retrieve 工具路径透传（胶水 ①）。
            #   两条路径必须一致，否则「试跑正常、对话里标准白名单失效」。
            _s_req_profile = {}
            try:
                from services import requirement_checks as _src
                with db_conn() as _spc:
                    _s_req_profile = _src.load_profile(_spc)
                if _s_req_profile and _src.is_check_intent(intent):
                    effective_kb_scope = _src.merge_scope(effective_kb_scope, _s_req_profile)
                self._effective_kb_scope = effective_kb_scope
            except Exception:
                self._effective_kb_scope = effective_kb_scope or {}
            # SP-R：报告类型预识别（模型分析/变更影响/预评审/自定义大纲）
            report_type = None
            if intent == "report_generation":
                try:
                    from services.report_generator import report_generator as _rg
                    report_type = _rg.detect_report_type(user_input)
                except Exception:
                    report_type = None
            _intent_meta = self.router.get_last_meta()
            # 2026-09-26 意图样本池**采集入口**：把这条真实用户输入记进候选池（弱标注=系统当时的判定）。
            # 为什么落在这一行：意图/路由已定、且**尚未开始慢操作**（编排/生成），采集只占一次 INSERT；
            #   也不必等整轮跑完 —— 中途失败或被用户中断的输入，同样是有价值的真实样本。
            # 只记 suggested、绝不自动 confirmed：评测只吃人工确认（见 intent_sample_repo 注释）。
            # ⚠️ 2026-09-26 补：**编排子任务不采集** —— worker 跑子任务时也走本入口（query 是内部构造的
            #   `[任务上下文快照]…`），实测被采进池 8 条内部文本，污染了"真实用户说法"样本。
            #   `_orch_subtask` 正是 worker 打的标记（见本文件 _worker 内 `sub._orch_subtask = True`）。
            try:
                if not getattr(self, "_orch_subtask", False):
                    from repositories.intent_sample_repo import collect as _collect_sample
                    _collect_sample(user_input, intent=_detected or intent,
                                    route=_intent_meta.get("route", ""),
                                    conf=float(_intent_meta.get("confidence") or 0))
            except Exception:
                pass
            if _multi_intent:
                _intent_meta["multi_intent"] = _multi_intent["sequence"]
            # ★ 2026-10-27（用户："意图识别环节总是匹配到具体的 agent，不能提供更好理解的内容吗"）：
            #   stage 事件里原本只带 `agent`（内部实现名），用户看到的是 `→ 智源对接agent（HIL 2）`——
            #   那是"我们把它路由给了谁"，不是"我们理解成什么"。这里补一份**人能读懂的意图理解**
            #   （goal/need/basis/missing），前端折叠态显示「理解：…」，展开可看判据与待确认点。
            #   ⚠️ 位置纪律：必须在 `slots` 算完之后（goal 直接复用 task_decompose 的结果，零额外调用）。
            _brief = None
            try:
                from core import config as _cfg_brief
                if bool(_cfg_brief.get("intent", "brief_enabled", True)):
                    from agent import intent_brief as _ib
                    _brief = _ib.build(
                        user_input, intent=intent, agent_name=agent_def.name,
                        slots=slots, meta=_intent_meta,
                        label=getattr(self, "_INTENT_LABEL", {}).get(intent, ""))
            except Exception:
                _brief = None      # 摘要只是可读性增强，任何异常都不得影响主流程
            # 挂到实例上：落库（阶段 4 的 card_data.exec）与后续卡片组装都要用，
            #   而那段代码离这里 1500 行 —— 用实例属性比依赖局部变量跨段存活更可靠。
            self._last_intent_brief = _brief
            # ★ 2026-10-28（用户反馈③）：把「执行主体从哪来」**结构化**下发。
            #   背景：会话若绑定过主 Agent，它会覆盖意图路由（R1 决策），
            #   但此前只在 reasoning 里说一句（还掉进"AI 思考"框看不见）⇒
            #   用户看到"我只是让校验代码，怎么用上智源了"。
            #   现在前端可在「意图识别」这一行直接显示：本轮主体 + 来源（路由/会话绑定/手动选择）。
            _exec_subject = {
                "name": agent_def.name,
                # ★ 2026-10-29：新增 `team_route` —— 本轮执行主体是**主 Agent 在团队内定向**的结果。
                #   旧实现只有 manual/bound/route 三档，且 manual 的判据是"请求带了 team"
                #   ⇒ 用户选了主 Agent、系统定向到成员时被误标成"你手动选择"（conv 9754 实测）。
                "source": ("team_route" if getattr(self, "_team_routed_to", "") else
                           ("manual" if team else
                            ("bound" if getattr(self, "_exec_subject_note", "") else "route"))),
                "note": getattr(self, "_exec_subject_note", "") or "",
                # 主 Agent（团队负责人）：team_route 时前端可显示"经由 X 定向"
                "main_agent": (team_intent or "") if getattr(self, "_team_routed_to", "") else "",
            }
            yield {"type": "stage", "name": "意图识别", "status": "done", "intent": intent,
                   "agent": agent_def.name, "hil_level": hil_level,
                   "route": _intent_meta["route"], "confidence": _intent_meta["confidence"],
                   # ★ 2026-11-07（第 16 轮 shadow 转正）：**展示用的校准置信度**。
                   #   前端"把握 X%"改读此字段。理由：`rule_scored` 写死 0.95 而
                   #   真库回放真实准确率只有 70% ⇒ 界面等于在对用户撒谎。
                   #   只**新增**字段、不动原 `confidence`（判定链仍用原值）⇒ 零回归。
                   "calibrated_confidence": _intent_meta.get(
                       "calibrated_confidence", _intent_meta["confidence"]),
                   "brief": _brief,
                   "exec_subject": _exec_subject}
            # P0-1 置信度三级决策：中置信（弱语义/继承/LLM<0.85）→ 澄清提示（不阻塞执行，供前端改选重发）
            # V2.7：指定智能体时同样给出提示（识别结果与执行 Agent 不一致时如实说明）
            # ★ 2026-11-24（run 67 实证，用户报"点了发送瞬间弹一大坨/无意义的把握不大"）：
            #   **澄清条降噪** —— 用户**手动选了主 Agent**（manual）或经团队路由定向
            #   （team_route）时，"识别意见与执行主体不一致"是**设计使然**（主 Agent 覆盖路由，
            #   R1 决策），且 reasoning 帧已如实写明「已按你选择的 X 执行（识别意见：Y，仅供编排参考）」。
            #   此时再弹"把握不大，可改选"是零信息量噪音：置信 0.95（校准 0.9675）还写"把握不大"自相矛盾。
            #   抑制条件：执行主体来自手动/团队路由 **且** 校准置信 ≥ 0.85 ——
            #   真正低置信的弱语义/泛词澄清不受影响（那类 source=route 且置信 <0.85）。
            if _intent_meta["needs_clarification"]:
                _exec_src = _exec_subject.get("source", "route")
                _cal_clar = float(_intent_meta.get("calibrated_confidence")
                                  or _intent_meta.get("confidence") or 0)
                _skip_clarify = (_exec_src in ("manual", "team_route") and _cal_clar >= 0.85)
                if _skip_clarify:
                    try:
                        self._clarify_suppressed = True   # 观测留痕（stats/排障）
                    except Exception:
                        pass
                else:
                    yield {"type": "clarify", "intent": intent, "confidence": _intent_meta["confidence"],
                           # 同理：澄清条上"把握不大（X%）"也应用校准值，否则「rule_scored
                           # 0.95 却说把握不大」自相矛盾。
                           "calibrated_confidence": _intent_meta.get(
                               "calibrated_confidence", _intent_meta["confidence"]),
                           "route": _intent_meta["route"], "message": str(user_input),
                           "detected": _detected if forced_intent and _detected != intent else None,
                           "brief": _brief,
                           "candidates": self._clarify_candidates(intent)}
            # ── 承接轮判定（2026-10-17 米爸反馈，实证会话 9446）──
            #  上一轮走过 澄清→作答（answered 卡存在）且本轮是短输入 ⇒ 用户在回应
            #  AI 上一轮的邀请补充（「您可以直接告我分支名」→「取主分支最新版本数据」），
            #  不是开新话题。此时两道澄清门全跳过、直接执行：Agent 持有完整上下文，
            #  自行理解「用户在回答我上一轮的问题」。否则又被 1.4 固定意图清单
            #  「我不确定你想做哪件事」拦住，上下文生生断裂（米爸截图现象）。
            try:
                _clarify_followup = self._is_clarify_followup(conversation_id, user_input)
            except Exception:
                _clarify_followup = False
            if _clarify_followup:
                yield {"type": "reasoning", "delta": (
                    "（承接上轮）检测到你在补充上一轮的关键信息，已跳过澄清确认，"
                    "结合上下文继续执行")}
            # ── 阶段 1.4（2026-09-26）：**意图确定不了 → 停下来问**，不要自己硬选一个（用户要求）──
            #  与上面那条 `clarify`（细条，"先按猜的跑、你可改选重发"）的本质区别：这里**不执行**。
            #  复用内容级澄清的选择题卡（选项 + 其他/自定义 + 答完续跑），因为"不硬选"的完整机制
            #  （落挂起 → /clarify-answer → 带【澄清补充】续跑）后端已有，不另造一套状态。
            #  放在 `_clarify_detect` **之前**：意图都没定，谈"建模信息够不够"没有意义。
            # ★ 2026-10-17（米爸反馈「确认卡还是系统默认内容」）：承接轮不弹卡（上行）；
            #   确需确认时卡片内容改由 LLM 基于上下文动态生成（`_llm_intent_confirm_questions`：
            #   LLM 认为意图已明确 ⇒ 连卡都不弹；生成失败 ⇒ 兜底固定列表版）。
            try:
                _need_iq = (not _clarify_followup) and self._should_confirm_intent(user_input, _intent_meta)
            except Exception:
                _need_iq = False
            if _need_iq:
                # P0-5：把本次语义意见带进候选排序（只影响顺序，不构成路由决定）
                _iqs = None
                _llm_skip_to = ""
                try:
                    # ★ 2026-11-28：llm_weak 是上层明确判出的“系统没把握”，
                    # 动态澄清模块不得用 need:false 把它覆盖掉（否则确认卡静默消失）。
                    # ★ 2026-11-29（审查 #4）：判据改为与 `_should_confirm_intent` 同一份
                    # `_is_hard_unsure` —— 原来只堵 llm_weak，fused_conflict / semantic_weak /
                    # llm_conflict / llm(conf<0.85) 仍会被 need:false 静默跳过。
                    _allow_skip = not self._is_hard_unsure(_intent_meta)
                    _llm_r = self._llm_intent_confirm_questions(
                        user_input, intent, conversation_id,
                        allow_skip=_allow_skip)
                except Exception:
                    _llm_r = None
                if _llm_r and _llm_r[0] == "skip":
                    # LLM 结合上下文判定：意图其实明确（多为承接轮误触发）⇒ 不弹卡，直接执行
                    _llm_skip_to = _llm_r[1]
                    yield {"type": "reasoning", "delta": (
                        f"（意图确认）结合上下文判断你的事情已明确（{_llm_skip_to}），不再打断确认，继续执行")}
                elif _llm_r and _llm_r[0] == "ask":
                    _iqs = _llm_r[1]
                if not _iqs and not _llm_skip_to:
                    _iqs = self._intent_confirm_questions(user_input, intent,
                                                          _intent_meta.get("sem_alt"))
                if _iqs:
                    _mid = self._persist_clarify(conversation_id, user_input, intent, branch, attachments,
                                                 forced_intent, skill_name, team, _iqs)
                    yield {"type": "clarify_ask", "questions": _iqs, "intent": intent,
                           "title": "❓ 需要你确认几个关键信息",
                           "message": str(user_input)[:200]}
                    yield {"type": "done", "data": {
                        "ok": True, "clarify_asked": True, "intent": intent,
                        "content": "需要你确认后才能继续（详见澄清卡片）", "msg_type": "clarify",
                        "usage": {}, "questions": _iqs, "message_id": _mid or 0}}
                    return
            # ── 阶段 1.5：内容级澄清（信息不清晰 → 选择题确认，回答后续答；打断本次执行）──
            try:
                _clarify_qs = (None if _clarify_followup else self._clarify_detect(
                    user_input, intent, effective_provider,
                    forced_intent=_clarify_gate_intent, skill_name=skill_name))
            except Exception:
                _clarify_qs = None
            if _clarify_qs:
                _mid = self._persist_clarify(conversation_id, user_input, intent, branch, attachments,
                                             forced_intent, skill_name, team, _clarify_qs)
                yield {"type": "clarify_ask", "questions": _clarify_qs, "intent": intent,
                       "message": str(user_input)[:200]}
                yield {"type": "done", "data": {
                    "ok": True, "clarify_asked": True, "intent": intent,
                    "content": "需要您确认建模信息（详见澄清卡片，回答后将继续）", "msg_type": "clarify",
                    "usage": {}, "questions": _clarify_qs, "message_id": _mid or 0}}
                return
            # 子智能体执行：路由到的 Agent 开始执行
            yield {"type": "agent", "status": "run", "name": agent_def.name,
                   "display_name": agent_def.name, "intent": intent, "hil_level": hil_level}

            # ── P0-1：自动编排（真流式：子任务逐个执行并实时推送；简单任务回落单 Agent 直行）──
            # 复杂度判定 + 附件透传（带附件时仅规则信号可触发；附件为核心依据，优先单 Agent 直行）
            _orch = None
            if team_forced and not dry_run:
                # 团队模式：主 Agent（团队负责人）编排——意图识别/拆解/计划/分派/汇总
                # （走到这里说明 `_team_route_decision` 判为 orchestrate，不再是无条件编排）
                self._save_conversation_dst(conversation_id, intent, slots)
                yield from _yield_collect(self._stream_orchestrated_traced(
                    user_input, conversation_id, branch, intent, agent_def, hil_level,
                    kb_tags, attachments, slots, user, effective_provider, team_forced=True,
                    stage_hint=_stage_hint, team_def=team_def), _orch_acc)
                return
            if not forced_intent and not team_direct and self._needs_orchestration(user_input, intent,
                                                              has_attachments=bool(attachments),
                                                              multi=_multi_intent):
                # ★ 2026-11-05：画布流程复用分支已移除（`_try_reuse_planner_flow` 随画布删除），
                #   此处直接走原 LLM 规划路径 —— 与"复用未命中"时的行为完全一致。
                try:
                    # P0-2 DST：编排流式前落会话意图状态（子管道不写主会话状态）
                    if not dry_run:
                        self._save_conversation_dst(conversation_id, intent, slots)
                    yield from _yield_collect(self._stream_orchestrated_traced(
                        user_input, conversation_id, branch, intent, agent_def, hil_level,
                        kb_tags, attachments, slots, user, effective_provider,
                        stage_hint=_stage_hint), _orch_acc)
                    return
                except Exception as _orch_exc:
                    # P0-3 补（2026-09-19，端到端取证）：**编排中途失败不得静默回退**。
                    # 此前是裸 `except Exception: _orch = None` —— 子任务已全部执行（用户已看到 subtask
                    # 事件）却在此处被吞掉，随后**回落到单 Agent 重跑一遍**并落库单 Agent 卡片：
                    # 用户看到的执行过程与落库轨迹互相矛盾，且日志/事件里没有任何痕迹。
                    # 实测（会话 361）：3 个子任务全 done、日志 5 次 sysml-check，而落库卡片的键集是
                    # 单 Agent 的（含 citations/submitted_by）→ 判据：**卡片键集就是落库路径的指纹**。
                    # 现改为：打完整 traceback（便于定位真因）+ 向前端发可见提示，再走原有单 Agent 兜底。
                    try:
                        import traceback as _tb
                        print(f"[orch] 编排流式失败，回落单 Agent 直行："
                              f"{type(_orch_exc).__name__}: {_orch_exc}\n{_tb.format_exc()}", flush=True)
                    except Exception:
                        pass
                    yield {"type": "progress", "kind": "progress", "delta": (
                        "（自动编排）编排执行中断（" + type(_orch_exc).__name__ +
                        "），已回落为单 Agent 直行重新作答；上方子任务轨迹仅供排查，最终结论以本次答复为准")}
                    _orch = None

            # 闭环：上传资料解析 + 工作流匹配
            att_blocks, att_parsed, att_skipped = self._load_attachment_text(attachments)
            # P2 视觉通道（2026-09-21）：与 execute.py 同构 —— 开关 + provider 能力双判据，
            # 不具备则留痕降级（原因进 att_vision → attachments_info.vision），不静默丢弃。
            att_images, att_vision = self._prepare_attachment_vision(attachments, effective_provider)
            if att_vision.get("skipped"):
                att_skipped = list(att_skipped) + list(att_vision["skipped"])
            if att_images:
                att_blocks = [f"【图片附件】{'、'.join(att_vision.get('loaded') or [])}"
                              "（图像内容已随本条消息一并提供，请直接查看）"] + att_blocks
            # 2026-09-17 S3：注入上限收到 _ATT_INJECT_CAP（att_text 排在检索段之前，不受 _apply_context_budget 裁剪）
            att_text = ("\n\n".join(att_blocks[:4]))[:_ATT_INJECT_CAP] if att_blocks else ""   # 注入 prompt（限量）
            retrieval_att = "\n\n".join(att_blocks) if att_blocks else "" # 完整全文（供附件召回）
            # ★ 2026-11-13（米爸反馈「上传附件做需求分析，仍未完整读取」，截图实证只读到
            #   第 4.1、第 5/6/7 章条款整段不在上下文）：上方 att_text 注入侧只取前 4 块再
            #   砍到 4000 字符，而 retrieval_att（完整全文）**只喂 RAG 召回**、且附件默认
            #   不触发检索（should_retrieve 门控）⇒ 后半段章节**从来没进过 prompt**。
            #   这不是解析问题（#51 已把全文解析出来），是**注入问题**。
            #   分层注入（用户选定方案）：正文首部（保 token） + **章节提纲**（补完整性认知）
            #   + 全文留在召回/工具通道。提纲的价值不是"多给字"，而是让模型**知道全文有哪些
            #   章**，从而不会把"我只看到前 4 章"当成文档全貌（这正是截图里模型自述的误判）。
            _att_outline = self._attachment_outline(att_blocks) if att_blocks else ""
            # ★ 2026-11-13（#56）：**待取回章节清单** —— 把"哪几章正文没读到"变成**确定性事实**
            #   交给模型，而不是让它自己猜。只给提纲时，模型分不清"哪些章已在上下文里"、
            #   哪些还没读 ⇒ 它会保守地说"第 5/6/7 章正文缺失"却**不确定该不该调工具**
            #   ⇒ 回头找用户要原文（实测截图原话）。
            #   判据见 `_attachment_pending_sections`（章节区间 vs 注入边界，确定性）。
            _att_pending = self._attachment_pending_sections(att_blocks) if att_blocks else []
            if _att_outline:
                att_text = (
                    att_text +
                    "\n\n【上传资料·章节提纲（全文共 %d 字，以下为已识别的章节标题——"
                    "**你只看到了上面那份正文的前段**，后续章节的条款正文尚未注入，"
                    "**请用 read_attachment_section 工具按章节号自行取回**，"
                    "不要因为正文里没有就认为文档不含该章、更不要向用户索要原文）】\n%s"
                    % (len(retrieval_att), _att_outline)
                )
                if _att_pending:
                    att_text = (
                        att_text +
                        "\n【**你尚未读到正文的章节（必须自行取回）**：第 %s 章】\n"
                        "以上章节的**条款正文不在你的上下文里**（只有标题/目录条目）。\n"
                        "取法：对每一章调用**一次** read_attachment_section，"
                        "section 传**该章的章号**（如 section=\"5\"）——"
                        "**一次就会返回该章的全部子节正文**（如 5.1~5.5 全部），"
                        "**不要逐个小节重复调用**（那会撑爆上下文且拿不到整章）。\n"
                        "你**必须**把上面列出的章都取回后再完成任务；"
                        "**不要**因为上下文里没有就回答「该章正文缺失」，"
                        "也**不要**要求用户重新上传或粘贴原文。"
                        % "、".join(_att_pending)
                    )
            # ★ 2026-11-13（#55）：建章节索引 + 缓存全文，供 read_attachment_section 取章。
            #   上一版提纲只解决「模型知道有第5/6/7 章」，没解决「它拿不到」⇒ 实测模型
            #   只能反问用户「请把第5、6、7 章正文贴进来」。此处把「按需取回」的能力接上。
            self._index_attachment_sections(att_blocks)
            att_parsed_info = {"parsed": att_parsed, "skipped": att_skipped[:5]}
            if att_vision.get("images"):
                att_parsed_info["vision"] = att_vision   # 留痕：图片到底进没进模型、为什么

            # ── 阶段 2：知识检索（#标签 + 附件前 600 字符并入）──
            # 按需检索：#标签主动引用 / Agent kb_required 配置 二选一才检索
            # V3：上传附件不再默认触发知识库检索（附件仍作「优先依据」注入 prompt）
            should_retrieve = (bool(req_scope and req_scope.get('ok')) or bool(kb_tags) or bool(agent_def.kb_required)
                               or (intent == "report_generation" and report_type in ("impact", "review")))
            # ★ 2026-11-11：stage 事件**移到 should_retrieve 判定之后**。
            #   此前 `yield {"type":"stage","name":"知识库检索","status":"run"}` 是**无条件**的
            #   （在 if 之前）⇒ 即使本轮根本没检索（`route_reason="kb_optional"`），
            #   用户仍会看到一个「知识库检索·未引用」的幽灵环节——
            #   这正是米爸反馈"为啥每次都有查询知识库的过程"的直接来源。
            #   口径：**没真检索就不要出现这个环节**（不是隐藏结果，而是根本不宣称做了）。
            # ★ 2026-11-15：**引用登记簿**（【来源n】与前端 citations 的唯一真源）。
            #   在**检索之前**建（每请求一本）：初始检索注入的片段与工具检索（ReAct 轮里）
            #   命中的片段登记到同一本账 ⇒ 编号全局唯一 ⇒ 模型写的 [n] 必然点得动。
            #   ⚠️ 必须在请求入口建、**不能每轮重建** —— 否则编号会在轮间漂移，
            #      而上一轮的工具结果文本仍在 messages 里（历史编号会与新编号打架）。
            #   ⚠️ 放在 `if should_retrieve:` **之前**：不检索的轮次工具检索仍可能命中，
            #      登记簿必须已经存在（否则工具路径会自建一本，编号与注入对不上）。
            self._citation_registry = []
            if should_retrieve:
                yield {"type": "stage", "name": "知识库检索", "status": "run"}
                # ★ 2026-11-27：先压用户原话再拼槽位/附件（与 execute.py 成对，口径必须一致）。
                #   实测：2665 字整段当 query ⇒ 42.7s、命中全是同两个文档的相邻 chunk、
                #   领域词 0 命中。槽位实体与附件摘要在串尾，先拼后压会被截掉。
                _qcap = 0
                try:
                    from core import config as _cfg_q
                    _qcap = int(_cfg_q.get("rag", "query_max_chars", 300) or 0)
                except Exception:
                    _qcap = 300
                _q_user = user_input
                if _qcap > 0 and len(_q_user or "") > _qcap:
                    from agent.rag import compact_query as _compact
                    _q_user = _compact(_q_user, _qcap)
                retrieve_query = _q_user + kb_hint
                # ★ 2026-11-19：短输入时压低实体上限（见 _slot_entity_cap 的说明）
                slot_ents = [str(e) for e in (slots.get("entities") or []) if str(e)][
                    :_slot_entity_cap(user_input)]
                if slot_ents:
                    retrieve_query += " " + " ".join(slot_ents)
                if retrieval_att:
                    retrieve_query += " " + retrieval_att[:600]
                # P0（2026-09-29）记忆召回：把「已沉淀的经验/决策」作为一路召回源并入检索结果。
                # 项目/意图由 pipeline 侧算好传入（检索侧不重复解析，避免两处取值链漂移）。
                effective_kb_scope = dict(effective_kb_scope or {})
                effective_kb_scope.update(self._memory_recall_scope(intent, user))
                retrieval = self.rag.retrieve(retrieve_query, branch, attachment_text=(retrieval_att + ('\n\n' + scope_att if scope_att else '')) or None,
                                              kb_scope=effective_kb_scope,
                                              # ★ 2026-11-08：原话单独送检索侧（仅用于落 trace）。
                                              #   与 execute.py 同一口径，两处必须同时改 ——
                                              #   只改一处会让"一半样本有原话、一半没有"，
                                              #   而这种缺失在表里长得像"历史行"。
                                              query_raw=user_input)
            else:
                retrieval = {"source": "none", "route": "none", "route_reason": "kb_optional",
                             "confidence": 0, "entities": [], "relations": [], "vector_docs": [],
                             "chunk_hits": [], "attachment_hits": [], "attachment_used": False,
                             "graph_count": 0, "vector_count": 0,
                             "memory_hits": [], "memory_count": 0}
            # ★ P0-4（2026-10-26）：把 RAG 侧已召回的 memory_hits 挂到 pipeline 实例，
            #   供 `_build_memory_hint` 消费（**单一真源**：记忆 recall 层不再二次查库）。
            #   必须在 `_build_context` 之前赋值 —— 两者消费同一份召回结果。
            self._rag_memory_hits = retrieval.get("memory_hits") or []
            if should_retrieve:
                context_text = self._build_context(retrieval, retrieve_query)
                if req_scope and req_scope.get('ok'):
                    context_text = ('（本次建模范围已锁定 {n} 篇文档，片段证据优先，仅基于范围内数据检索）\n'.format(n=len(effective_kb_scope.get('docs') or [])) + context_text)
            elif att_text:
                context_text = "（本次仅基于上传资料与模型知识回答，未检索知识库——可在输入加 #工程数据 / #知识库 标签主动引用，或由 Agent 配置启用知识库依赖）"
            else:
                context_text = "（未引用知识库——可在输入加 #工程数据 / #知识库 标签主动引用，或由 Agent 配置启用知识库依赖）"
            # P0 需求质量分析（流式路径同注入）
            quality_report = None
            if intent == "requirement_quality":
                try:
                    from services.requirement_quality import build_quality_report
                    quality_report = build_quality_report(user_input)
                    if quality_report and quality_report.get("issues"):
                        _q_lines = [f"[{it['severity'].upper()}] {it['problem']}｜证据：{it['evidence'][:60]}｜建议：{it['suggestion'][:80]}"
                                    for it in quality_report["issues"][:10]]
                        context_text = context_text + "\n\n【需求质量分析结果（供引用，按此输出报告）】\n" + "\n".join(_q_lines)
                except Exception:
                    quality_report = None
            # ★ 2026-10-16（米爸反馈「为啥每次都有知识库检索这个环节」· 补齐漏改的一处）：
            #   `done` 事件原先**无条件发射**，于是 should_retrieve=False 时前端
            #   `onStageEvent` 仍会 `procAddStage('知识库检索','done','未引用')`
            #   ⇒ 用户每轮都看到一个"完成了但其实没做"的幽灵环节。
            #   注意这与 2108-2113 修的是**同一处语义的两半**：那一轮只把 `run` 移进了
            #   if，`done` 忘了一起移 ⇒ 幽灵环节依旧（"同一个量在多个环节各写一份必对不上"）。
            #   另两处路径（本文件 69-72 编排规划、1507-1510 编排复用）早已整段移除，
            #   只剩主直行路径漏改 —— 三处各写一份，改两处漏一处是必然。
            #   口径：没真检索就**一个事件都不发**（不是隐藏结果，而是根本不宣称做了）。
            if should_retrieve:
                yield {"type": "stage", "name": "知识库检索", "status": "done",
                       "retrieved": should_retrieve, "route": retrieval.get("route", "none"),
                       "route_reason": retrieval.get("route_reason", ""),
                       "kb_scope_warn": retrieval.get("kb_scope_warn")}   # KB-S：白名单失效告警（供前端/抓包）
            # KB-S（2026-09-19）：Agent 文档白名单失效 → 显式提示。否则表现为「Agent 配了知识库依赖
            # 却检索恒为空」，调用方无法区分「库里没有」与「白名单写错了」（实测 4887 块规范恒不可见）。
            _kbw = retrieval.get("kb_scope_warn")
            if _kbw:
                yield {"type": "progress", "kind": "progress", "delta": (
                    "（知识库范围）Agent 配置的文档白名单有 "
                    f"{len(_kbw.get('missing') or [])} 篇不存在，已自动剔除"
                    + ("；因全部失效，本次已暂放宽为不限文档" if _kbw.get("unfiltered") else "")
                    + "。建议到「能力中心 → Agent 管理」核对该 Agent 的知识库范围配置")}
            # ★ 2026-10-27（真机 E2E 暴露）：**技能预匹配**必须发生在此处（reasoning/skill 事件之前）。
            #   旧顺序：skill 事件 yield（旧 4165~4172）→ `build_prompt_blocks`（旧 4254）才调
            #   `_build_skill_prompt` ⇒ `_last_skill_hits` 恒为空 ⇒ 前端「🧩 技能执行」卡永远空白。
            #   修法：**提前算一次 + 缓存复用**（`_build_skill_prompt` 内置本轮缓存）——
            #   随后 `build_prompt_blocks` 命中同一缓存 ⇒ 不重复匹配、不重复 offload
            #   （offload 会写 `skill_body_offloads` 表，重复做会留垃圾行）。
            #   ⚠️ 只算一次是硬要求：匹配里含 LLM 兜底（`_llm_pick_skills`），算两次 = 多烧一次 LLM。
            #
            # ★ 状态起点（`reset_skill_state`）**同步前移到此处**：
            #   它必须早于预匹配，否则 `_skill_forced` 还是上一轮的值 ⇒
            #   ① 缓存键错（`_skill_forced` 参与键）⇒ 复用失效 ⇒ 匹配算两次；
            #   ② `_skill_allowed_tools` 被 reset 清零 ⇒ 预匹配并出的白名单丢失。
            #   前移安全性：它只重置两个实例属性（`_skill_forced` / `_skill_allowed_tools`），
            #   且本函数内 3619~4165 之间无任何依赖这两个属性的逻辑（已核）。
            reset_skill_state(self, skill_name)
            try:
                self._build_skill_prompt(intent, user_input, user)
            except Exception:
                pass
            # 思考过程：检索决策 + 自动触发技能（真实执行信息，普通模型不流 reasoning 时也可见）
            if should_retrieve:
                route = retrieval.get("route", "none")
                # ★★ 2026-10-29（实测 conv 9751：检索 0 条却声称"基于检索到的互联数据"）：
                #   原实现**无条件**写"将基于检索到的互联数据组织回答"，
                #   而实测那一轮 graph_count=0 / vector_count=0 / citations=0 ——
                #   模型其实**没有任何检索依据**，纯靠参数知识作答。
                #   这与本仓反复强调的「不得虚构」「没检出 ≠ 检查过且无问题」直接冲突：
                #   用户看到这句话会以为回答有知识库支撑，实际是模型自由发挥
                #   （citations 为空时前端也无从纠正）。
                #   修法：按**实际命中数**分支措辞，零命中时明确说"无检索依据"。
                _g = int(retrieval.get("graph_count") or 0)
                _v = int(retrieval.get("vector_count") or 0)
                if _g + _v > 0:
                    _r_delta = (f"（{agent_def.name}）完成知识检索：图谱 {_g} 条 / "
                                f"向量 {_v} 条（路由 {route}），将基于检索到的互联数据组织回答。")
                else:
                    _r_delta = (f"（{agent_def.name}）已执行知识检索，但**未命中任何条目**"
                                f"（图谱 0 条 / 向量 0 条，路由 {route}）"
                                f"——本轮回答**无检索依据**，由模型基于自身知识生成，"
                                f"请以规范原文为准。")
            else:
                # ★ 2026-11-19 问题1：原文案「本次未触发知识检索」是生成前的静态快照，
                #   而 ReAct 工具循环里 LLM 可能再调 graph_retrieve（实测 conv 999999929
                #   调 2 次、citations 8 条）⇒ 文案已发出无法回填，只能措辞留余地。
                _r_delta = (f"（{agent_def.name}）初始未走知识库检索（无 # 标签 / 未满足检索条件），"
                            f"直接基于专业知识与上传资料作答；若正文引用了知识库片段，"
                            f"来自生成过程中的按需检索。")
            if self._last_skill_hits:
                _r_delta += f" 自动触发技能：{'、'.join(self._last_skill_hits)}。"
                # V2.5：技能执行环节独立事件（前端「🧩 技能执行」卡，命中技能与触发说明可见）
                # ★ 2026-11-11 补层级字段（depth/agent/mcp），供前端三级展示归组。
                # ⚠️ 2026-10-27 真机 E2E 暴露：此处**不能**引用 `_ctx_agent` ——
                #   它在后面的工具循环段才定义（同一文件另一处 skill 事件已注明此坑）。
                #   本分支此前**从未被执行过**（`_last_skill_hits` 恒空 ⇒ 整块跳过），
                #   所以这个前向引用一直潜伏着；预匹配修好后才暴露 ⇒
                #   直接报 `cannot access local variable '_ctx_agent'`。
                #   与同文件另一处保持一致：直接取 `agent_def.name`（值等价，无耦合）。
                yield {"type": "skill", "status": "done", "names": list(self._last_skill_hits),
                       "agent": (agent_def.name or "-"), "depth": 1,
                       "mcp": None,
                       "note": "技能指令已注入生成阶段（触发词命中，指导本回答的组织方式与工具白名单）"}
            exec_reasoning.append(_r_delta)
            yield {"type": "reasoning", "delta": _r_delta}

            # ── 阶段 3：LLM 流式生成 ──
            yield {"type": "stage", "name": _gen_stage_name(intent, agent_def), "status": "run"}
            # 快捷指定 Skill：强制注入该技能完整指令
            skill_block = ""
            # 通用报告服务：report_generation 意图 → 分节模板结构化生成
            # SP-R：类型化报告素材增强（变更影响 → BFS 影响图；预评审 → 校验清单）+ 类型模板
            report_prompt = ""
            if intent == "report_generation":
                try:
                    from services.report_generator import report_generator as _rg
                    if report_type in ("impact", "review"):
                        _mat = self._build_report_material(report_type, retrieval)
                        if _mat:
                            context_text = context_text + "\n\n" + _mat
                    _sections = _rg.sections_for(report_type, user_input)
                    report_prompt = _rg.build_prompt(user_input[:80], context_text,
                                                     sections=_sections, report_type=report_type)
                except Exception:
                    report_prompt = ""
            # ★ 2026-10-08 修**顺序 bug**（与 execute.py 同源）：
            #   `_tool_conv_ctx` 原在下方 1710 行才赋值，而技能装配
            #   （`build_prompt_blocks` → `_build_skill_prompt` → `offload_body`）
            #   在 1656 行就要读它取会话 id ⇒ 永远读到**上一轮**的值。
            #   后果：长 skill 正文的 offload 挂错会话，`skill_body_fetch` 取回时 id 对不上
            #   ⇒ 多轮/多会话连续调用时产出互相串扰（实测两个视图产出 md5 完全相同）。
            # ★ 2026-10-30：会话级能力归属用 session_conv_id（子任务传父会话），
            #   消息落库仍用 conversation_id（子任务=0，语义不变）。
            #   ⚠️ 这个值必须**在装配前定一次**，后续（工具留痕、技能反馈、HIL、写入闸）
            #   一律引用 `_sess_conv`，不要再各处写 `int(conversation_id or 0)` ——
            #   本轮就是这么漏掉技能反馈的：`tool_call_logs` 已归属父会话，
            #   而 `_record_skill_feedback` 仍用 0 ⇒ 技能行落在 conv=0（实测 2 行）。
            _sess_conv = int(session_conv_id or conversation_id or 0)
            self._tool_conv_ctx = _sess_conv
            # ★ 2026-10-27（会话 9629）：**异步任务跨轮续跑必须发生在 prompt 组装之前**。
            #   ⚠️ 踩过的坑（本轮实测）：最初把它写在 ReAct 循环起点（messages 组装之后），
            #   结果 `_async_notes` 要么还没算出来、要么被下一轮的初始化清空，
            #   注入到 system prompt 的永远是空列表 ⇒ 模型完全不知道"上次的导出已经跑完"，
            #   于是照样从零 PREVIEW/EXPORT（探针实测：仍重新提交了一次导出）。
            #   顺序铁律：先跑续跑 → 再拼 prompt → 再进循环。
            self._tool_sysml_docs = []
            self._tool_sysml_docs_seen = set()
            self._tool_doc_pages = {}
            self._async_notes = []
            try:
                from agent import async_jobs as _aj0
                _ajr0 = _aj0.resume_jobs(self, conversation_id)
                self._async_notes = list(_ajr0.get("notes") or [])
                for _d0 in (_ajr0.get("docs") or []):
                    _dk0 = _d0["text"][:200]
                    if _dk0 not in self._tool_sysml_docs_seen:
                        self._tool_sysml_docs_seen.add(_dk0)
                        self._tool_sysml_docs.append(_d0)
            except Exception:
                self._async_notes = []
            # P1-29（2026-10-02）：状态起点统一 —— 此前本路径**不设** `_skill_forced`，
            # 导致「显式指定技能」的白名单授权在对话主路径上不生效（`skills.py:153/163`
            # 会按"未强制"重置并只并集*自动命中*技能的白名单）；且 `_skill_allowed_tools`
            # 无每轮清零，全局单例下会跨轮残留。
            # ★ 2026-10-27：`reset_skill_state(self, skill_name)` 已**前移**到本文件
            #   「技能预匹配」处（reasoning 之前）—— 若在此再调一次，会把预匹配并出的
            #   `_skill_allowed_tools` 清零 ⇒ 白名单丢失 ⇒ 命中技能的独占式白名单失效。
            #   （`reset_skill_state` 的语义是"每轮状态起点"，前移后位置更正确。）
            if skill_name:
                # P1-29：读取入口统一为 `load_forced_skill`（StudioRepo `SELECT *` 含
                # references/examples/scripts/allowed_tools）。此前本处用只查 3 列的裸 SQL
                # ⇒ 渐进披露**无数据可用**。`content_cap` 仍是流式侧的有意差异（控 token）；
                # `require_content=True` 保留"正文为空不注入"的原行为。
                skill_block, _at = load_forced_skill(skill_name,
                                                     content_cap=_SKILL_CONTENT_CAP,
                                                     include_resources=True,
                                                     require_content=True)
                if _at:
                    self._skill_allowed_tools = _at
                if skill_block:
                    # V2.5：手动指定技能也发独立事件（前端「🧩 技能执行」卡可见）
                    # ★ 2026-11-11 补层级字段。注意此处**早于** `_ctx_agent` 的定义
                    #   （在技能加载段，而 _ctx_agent 在工具循环段），故此处直接取
                    #   `agent_def.name` 而不引用 `_ctx_agent` —— 值等价，但避免了
                    #   "前向引用" 的隐性耦合（门禁 I2 正是抓到这处漏了字段）。
                    yield {"type": "skill", "status": "done", "names": [skill_name],
                           "agent": (agent_def.name or "-"), "depth": 1, "mcp": None,
                           "note": "指定技能指令已注入生成阶段（完整指令强制遵循）"}
                    pass
            # P1-28（2026-10-02）：**块内容**收敛到 `common.build_prompt_blocks`（唯一真源）。
            # 本路径（流式对话 = 前端唯一入口）与 execute 路径的差异一律**显式参数化**：
            #   · role_cap=_AGENT_ROLE_CAP  按 S4 截断 Agent 角色块（控 token；execute 不截断）
            #   · include_tool_rules=True   本路径注入工具使用约束（execute 原本没有该块）
            # ⚠️ 不要"顺手"把这两项改成与 execute 一致 —— 会改变主路径产出（§29.9）。
            system_prompt = assemble_system_prompt(build_prompt_blocks(self, PromptBlocksCtx(
                agent_def=agent_def, intent=intent, hil_level=hil_level,
                user_input=user_input, user=user, branch=branch,
                conversation_id=conversation_id, slots=slots, user_ctx=user_ctx,
                att_text=att_text, context_text=context_text, report_prompt=report_prompt,
                skill_block=skill_block, role_cap=_AGENT_ROLE_CAP, include_tool_rules=True,
            )))
            # P2 视觉通道：图片以多模态 content 块随 user 消息下发（provider 层原样透传）
            _user_content = user_input
            if att_images:
                _user_content = [{"type": "text", "text": user_input}] + att_images
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": _user_content},
            ]
            # 闭环：会话历史注入（v2 话题感知：当前话题原文 + 语义拉回 + 分话题摘要）
            if conversation_id:
                hist = self._load_history(conversation_id, cur_input=user_input)
                if hist:
                    messages = [messages[0]] + hist + messages[1:]
            # ★ 2026-10-27（会话 9629）：把「系统托管的异步任务」事实注入 system prompt。
            #   为什么必须注入而不是靠历史对话：实测模型**每轮都从零重来**
            #   （重查工程→分支→版本→PREVIEW→EXPORT），把整轮预算耗在重复劳动上，
            #   而它真正该做的是"接着上次那个 taskId 往下走"。历史里虽有 taskId，
            #   但模型不会主动把它当现场；系统陈述一句话，就等于给了它确定的现场。
            #   注意：这些是**系统实测事实**（DB + 真 STATUS 调用），不是模型推断。
            if getattr(self, "_async_notes", None):
                messages[0]["content"] += (
                    "\n\n【系统·异步任务现场（实测，非推断）】\n"
                    + "\n".join("- " + str(n) for n in self._async_notes)
                    + "\n以上结论来自系统对任务状态的真实查询，请以此为准；"
                      "不要凭记忆或推断宣称「已归档/已存入产物库」。")
            # ★ 2026-10-27（用户质疑"前面已确定工程，是不是上下文遗漏了"——实测确认会丢）：
            #   把**会话级坐标**（工程/分支/版本/目标元素）作为独立块注入，与历史消息解耦。
            #   为什么不能靠历史：`_load_history` 只取当前话题最近 8 条 + 3000 字符预算，
            #   用户"基于这个工程 XXX"这类**锚点句**一旦滑出窗口就永久丢失（只能靠语义回捞，
            #   而当前 embedding 404 降级 bigram，召回不可靠）。conv 9629 就是实例：
            #   msg 4869 定工程 → msg 4899 提问，相隔 17 条，锚点已在窗口外。
            try:
                from agent import conv_anchors as _ca2
                from database import db_conn as _cadb2
                with _cadb2() as _cac2:
                    _anc = _ca2.load_anchors(_cac2, conversation_id)
                _ab = _ca2.render_block(_anc)
                if _ab:
                    messages[0]["content"] += _ab
            except Exception:
                pass
            # 2026-09-29（用户五轮反馈1）：续作短语（重试/继续）→ 显式续作指令。
            #  此前 AI 表现为"不知道之前的内容"：carry 词表没有"重试"→ 话题切新段，
            #  当前话题原文只剩两字；且被终止那轮的产出未落库（尾部 except 现已固化）。
            #  双保险：话题承接（history.py carry）+ 这里把"衔接上文"写成硬指令。
            if self._is_continuation_input(user_input):
                messages[0]["content"] += (
                    "\n\n【续作指令】用户本条输入是续作短语（如\"重试/继续\"），不是新任务。"
                    "请把上方会话历史当作进行中的任务现场：先根据历史判断此前进行到哪一步、已有产出是什么，"
                    "然后接着往下推进（或按语义重做失败的部分）；禁止当作全新请求从零开始，"
                    "也不要大段复述已完成内容，直接给出衔接后的增量产出。")
            # 2026-09-17 S3：SSE 路径此前完全无上下文预算（_apply_context_budget 仅 execute 路径调用）
            try:
                messages[0]["content"] = self._apply_context_budget(messages[0]["content"], context_text, len(messages))
            except Exception:
                pass
            # P1-2（2026-09-24）：总闸——分段预算之和可超窗，发送前算总账（预算内零开销）
            try:
                # 传 provider_id ⇒ 上限按**该 provider 的真实窗口**自适应
                # （2026-11-11：原为硬编码 10000，而生产 provider 均为 128K，
                #  10K 上限会把 13.7k 的正常请求误判为超窗并强行压缩）
                messages = self._apply_total_budget(messages, context_text,
                                                     provider_id=effective_provider)
            except Exception:
                pass
            # UX规范 D1（2026-10-03）压缩三件套：总闸触发过 → 透传 compact 事件，
            # 前端时间线渲染「上下文已压缩」系统标记（可展开详情 + 用量指示器 + 追问恢复入口）。
            # 压缩只发生在 prompt 组装层，历史原文全在库——故"回退"语义 = 引导追问恢复，不伪造撤销。
            _cmp_info = getattr(self, "_last_compaction", None)
            if _cmp_info:
                try:
                    yield {"type": "compact", **_cmp_info}
                except Exception:
                    pass
                self._last_compaction = None
            # 缺口B：工具判定——非流式探测 LLM 是否需要工具（Mock 无 tool_calls 时跳过，保持原流式）
            # 优化1：注入观测上下文
            self._tool_intent_ctx = {"intent": intent}
            self._tool_agent_ctx = {"agent": agent_def.name}
            # `_tool_conv_ctx` 已在 prompt 装配**之前**设好（见上方注释：原在此处赋值太晚，
            # 导致技能 offload 读到上一轮会话 id）—— 此处保留一次幂等赋值以防
            # 未来有人在中间插入分支时依赖它。
            self._tool_conv_ctx = int(session_conv_id or conversation_id or 0)
            # P0-6（2026-10-06）：透传当前用户给工具链权限闸（与 execute.py 同口径）。
            # stream 是**生产主路径**（execute 是冷路径），权限闸必须在这里也生效，
            # 否则「生产走 stream、自检走 execute」会给出虚假的安全结论。
            self._tool_user = user
            tools_def = self._build_tools_def(intent, user_input, user)
            # ★★ 2026-11-06：**绑定了但离线的 MCP 必须显式告知**（conv 990480 事故）。
            #   现象：智源 Bearer 失效（401）⇒ status=offline ⇒ 71 个工具不注入
            #   ⇒ 模型连续三轮自述"我从未成功调用过任何智源工具 / 没找到 MCP"
            #   ⇒ 用户以为是路由问题，实际是**凭据过期**，而界面上没人说这件事。
            #   这里把"为什么没有工具"变成系统事实（progress 通道 + exec_notices 落库）。
            try:
                _off_body = self._bound_mcp_offline_note(intent, team_intent)
                _off_note = ("（能力不可用）" + _off_body) if _off_body else ""
                if _off_note:
                    exec_notices.append({"kind": "progress", "text": _off_note})
                    yield {"type": "progress", "delta": _off_note, "kind": "progress"}
            except Exception:
                pass
            # ★ 2026-10-17（米爸「harness 持续工作」）：自主续跑（auto-continue）就绪。
            #   为什么需要外层循环：模型「想停」和「该停」是两件事——没有完成度评估器时，
            #   多步任务模型常在第一步后就收尾等用户吩咐（米爸原话：「每执行一轮都会结束，
            #   让我继续下达指令才会进行下一步」）。方案对齐 Claude Code /goal：每轮工作结束后
            #   由**完成度评估器**判定放行还是打回；四道闸（次数/墙钟/token/空转）全部
            #   fail-safe 向「停」（AutoGPT「无完成任务生成/无上限成本」教训的沉淀）。
            #   判定纯函数在 agent/auto_continue.py（decide/is_spinning/parse_verdict，可单测），
            #   IO（config 读取 + LLM 评估调用）在 AutoPilotMixin（pipeline_parts/autopilot.py）。
            from agent import auto_continue as _ac
            _auto_continues = 0
            _ac_cfg = self._auto_continue_cfg()
            _ac_seen_steps = []
            # ★ 2026-11-19（结构对齐标杆）：与 execute.py 同口径 ——
            #   每次生成在产生时打标，content 只留收敛后的最终版，历次原文进 exec.attempts。
            _ac_attempts = []
            # ★ 2026-11-15：**上一轮正文**（正文级空转闸用）。
            #   为什么要它：模型每轮换句话说同一个 next_step ⇒ `is_spinning`（逐字判据）
            #   抓不到 ⇒ 连跑 3 轮、每轮重写整份答案（真机 msg 6585：29,774 字 = 3 份）。
            #   判据本身在 auto_continue.is_content_repeating（**只写一份**），
            #   这里只负责把两轮正文喂进去。
            _ac_prev_content = ""
            # ★ 2026-10-28：澄清延后计数（见评估点"待办未做完时先别问人"）。
            #   `_clarify_defer_n` 上限 2 次、`_clarify_defer_rem` 记上次剩余项数
            #   （要求确实在减少才允许继续延后，否则照常转卡）。
            _clarify_defer_n = 0
            _clarify_defer_rem = None
            # ★ 2026-10-17（米爸反馈4）：工具结果里取回的完整 SysML 文档暂存。
            #   ⚠️ 2026-10-27 起**初始化已前移到 prompt 组装之前**（与异步续跑一起），
            #   这里不再重复置空 —— 否则会把刚续跑取回的文档清掉（本轮实测踩过）。
            _ac_deadline = ((time.time() + _ac_cfg["deadline_s"])
                            if (_ac_cfg["enabled"] and _ac_cfg["deadline_s"] > 0) else None)
            _tools_def_full = tools_def   # 每轮续跑恢复完整工具集（offload 注入/预算闸会改它）
            tool_injected = False
            llm_content = ""
            # ★ 2026-10-27：**连续重复调用**计数（跨 ReAct 轮累计、真执行即归零）。
            #   用于"重复调用收敛闸"，见 round 末尾 `_dup_streak >= 2` 处注释。
            #   初值必须在**外层循环之外**：跨轮累计才有意义（每轮归零就永远打不到 2）。
            _dup_streak = 0
            # ★ 2026-11-24（run 74/77 实证）：校验闸门的**独立计数**（不被真执行归零）。
            #   为什么不并进 `_dup_streak`：它会在"真执行"分支被归零（见 6616 行），
            #   而拦下校验之后紧接着往往有一次真执行（模型去写产物）⇒ 归一零
            #   就让收敛闸永远不响 ⇒ 又变回"无限续跑"。独立计数才能可靠收敛。
            _val_block_streak = 0
            #: 是否已确认"校验停滞"（同批错误改不动）⇒ 确认后 validate 一律不再执行
            _val_stall_confirmed = False
            # ★ 2026-11-20：本轮是否命中"校验停滞"（用于收敛闸强指令改口径）。
            _validate_stalled = False
            # P0-2：多轮 ReAct——探测→执行工具→观察回填→再探测，直到无 tool_calls 或达上限（防死循环）
            # ★ 2026-10-09：3 → 6 且可配置，**与 execute.py 同源同值**。
            #   实测依据见 execute.py 同位置注释：3 轮预算在
            #   「查标准库 → 取回技能正文 → 生成」这条典型序列下会在生成前耗尽。
            # ★★ 2026-10-09（米爸纠正语义，与 execute.py **同源**）：
            #   6 → 12 且拆出**失败轮预算**——成功推进不扣，只有失败轮才扣。
            #   旧实现把成功轮也计入总轮数，成功推进被失败轮"连坐"截断。
            #   ⚠️ 必须与 execute.py 的默认值**一致**（tools/verify/verify_tool_round_budget.py 会判）。
            #   ★ 2026-10-17（米爸反馈1）：12 → 100。截图实证：模型因「工具调用次数已用尽」
            #     中断正常工作（FINALIZE_HINT 收尾）。语义分工：成功推进本就不扣失败预算，
            #     100 只是防死循环的**绝对天花板**（+ 空转检测/token 预算/自主续跑四道闸兜底），
            #     正常长任务（先查标准库→取技能→生成→校验→修复）不再被 12 轮掐断。
            try:
                from core import config as _cfg
                max_tool_rounds = int(_cfg.get("agent", "max_tool_rounds", 100))
                max_failed_rounds = int(_cfg.get("agent", "max_failed_rounds", 3))
                # ★ 2026-10-17（米爸反馈1）：token 预算 60000 → 30 万（可配）。
                #   100 轮的合法长任务 6 万必提前触闸 —— 中断点从轮次挪到 token 等于没修。
                _lg_budget = int(_cfg.get("agent", "loop_token_budget", 300000) or 300000)
                _lg_retries = max(0, int(_cfg.get("agent", "tool_call_retries", 3) or 0))
                _lg_retry_wait = float(_cfg.get("agent", "tool_retry_timeout_s", 30) or 0)
            except Exception:
                max_tool_rounds, max_failed_rounds = 100, 3
                _lg_budget, _lg_retries, _lg_retry_wait = 300000, 3, 30.0
            # ★ 2026-11-02（全链路实测发现的无进展循环）：**结果侧**进度护闸。
            #   与上面的 `_lg`（参数侧去重 + 预算）互补：`_lg` 按 `工具|参数` 精确计数，
            #   模型同义改写 query 即失效（实测 86 次调用参数几乎全不同）；
            #   本护闸看"结果还有没有新增内容"，与问法无关。
            #   tracker 生命周期 = 本函数一次调用 = 一个子任务/一轮主 Agent ⇒ 不会跨任务串味。
            _pg, _pg_stop, _pg_reason = None, False, ""
            try:
                from core import config as _cfg_pg
                if bool(_cfg_pg.get("agent", "progress_guard_enabled", True)):
                    from agent.loop_progress import ProgressTracker as _PT
                    _pg = _PT(
                        novelty_min=float(_cfg_pg.get("agent", "progress_novelty_min", 0.05) or 0.05),
                        streak_stop=int(_cfg_pg.get("agent", "progress_streak_stop", 4) or 4),
                        hard_cap=int(_cfg_pg.get("agent", "progress_hard_cap_per_tool", 30) or 30))
            except Exception:
                _pg = None
            # 2026-10-04：接入统一护栏（与 execute.py 的非流式 loop **同源**）。
            # 为什么必须同源：这两段是同一套 ReAct 语义的两种实现，此前只有编排路径
            # 有 token 预算，重复检测与工具超时两边都没有 ⇒ 补一边就会留下新的不对称。
            from agent.loop_guard import (LoopGuard as _LoopGuard,
                                          is_correctable_failure as _is_correctable_failure,
                                          # ★ 2026-11-21：**必须**以模块级函数导入。
                                          #   `is_validation_block_result` 是模块级纯函数、不是
                                          #   LoopGuard 的实例方法；写成 `_lg.is_validation_block_result(...)`
                                          #   会抛 AttributeError 掀翻整轮（与 execute.py 847 行
                                          #   记录的 `_guard.is_correctable_failure` 事故同型）。
                                          is_validation_block_result as _is_validation_block)
            # P0-①/P0-②（2026-10-07）协议护栏：并行 tool_calls 配对 + 截断参数拒绝。
            # 与 execute.py **同源**（同一模块）—— 两条路径是同一套 ReAct 语义的两种实现，
            # 协议层缺陷漏一条路径就是线上 HTTP 400（同 loop_guard 立规时的判断）。
            from agent import loop_protocol as _lproto
            _lg = _LoopGuard(token_budget=_lg_budget, tool_timeout_s=120.0,
                             max_failed_rounds=max_failed_rounds, tool_retries=_lg_retries,
                             retry_timeout_s=_lg_retry_wait)
            # ★ 2026-10-27（真机 E2E，conv 9698）：本轮**已成功执行的写操作**清单。
            #   放在 while **外**（跨自主续跑轮累积）—— 写操作一旦执行成功就**一直成立**，
            #   不该因为进入下一续跑轮而被"忘掉"（那正是模型误判「尚未写入」的成因之一）。
            _write_ops = []
            # ★ 2026-10-28（写前确认 HITL）：本轮是否命中"写前确认闸"。
            #   形状刻意对齐 `clarify_required`（`_clarify_req`）⇒ ReAct 循环与外层收口
            #   用**同一套**中断协议（检出即 break → 发事件 → 落挂起 → 等人 → 新一轮）。
            _hil_confirm_req = None
            # ★ P0-2（2026-10-28）harness 强制闸的**连续阻断计数**。
            #   放在 while **外**（跨轮累积）—— 闸的语义是"连续 N 次没通过验收
            #   就强制放行"，计数必须跨轮连续，否则每轮都从 0 数 ⇒ 永不触顶
            #   ⇒ 会变成 FM-1.5「该停不停」12.4% 的温床。
            _harness_blocks = 0
            # ★ 无进展检测（真机实测驱动）：记录上轮 remaining 与连续无变化次数。
            #   只靠次数上限 8 会连续拦截 8 次且待办毫无变化，耗时 ≈2.3 分钟而结果相同 —— 必须提前放行。
            _harness_prev_rem = []
            _harness_stall = 0
            # ★ 2026-10-17（米爸「harness 持续工作」）：自主续跑外层循环。
            #   round 1 = 原始请求；round 2+ = 评估器判定「未完成」放行的续跑。
            #   _lg（LoopGuard）**故意在循环外创建**：token 预算跨轮共享（config 既定语义），
            #   失败轮预算与去重缓存同样跨轮保持——宁可早停，不放开火烧（boundedness 铁律）。
            while True:
                # ── 每轮状态复位（续跑轮必须干净起步，否则带上轮半成品）──
                tool_injected = False
                llm_content = ""
                _ctx_skill = None           # None = 未命中技能（工具直接挂 agent 下）
                _clarify_req = None
                _rnd = -1
                _elide_queue = []           # [(轮次, 消息下标)] —— 跨轮省略的**待办队列**
                _fu_budget = 3              # 续跑轮同样限 3 次补充（与首轮同口径）
                _fu_used = 0
                tools_def = _tools_def_full  # 恢复完整工具集（offload 注入/预算闸会改它）
                # ★ P1-1（2026-10-26）：**语义缓存（流式路径）**。
                #
                # 问题（实测）：`semantic_cache` 只在 execute.py:477/795 使用，stream.py **0 处引用**；
                #   而生产 SSE 入口（routers/conversations.py:391）走 execute_stream
                #   ⇒ **主对话完全不享受语义缓存**（chat_probe 占真实 token 的 51%）。
                #   而且原闸门 `not tools_def` **恒为 False**（chat 恒注入 core_keep + ask_user）
                #   ⇒ 该特性在两条路径上**从未命中过一次**，是彻底的死代码。
                #
                # 位置纪律（踩过两次坑）：必须在 **ReAct 之前**、且**不能**依赖 `not tool_injected`——
                #   实测 `tool_injected` 在 ReAct 探测轮无 tool_calls 时也会被置 True
                #   （stream.py 探测轮分支 `tool_injected = True`）⇒ 放在生成段前的判定恒为假。
                #   故：命中直接**短路整轮 ReAct**（tools_def=None + tool_injected=True），
                #   让后续落库/done/审计/citations 全部沿用原路径（零分叉，不做早期 return）。
                #
                # 闸门：intent ∈ {chat, knowledge_qa} · 无附件 · 无澄清 · 非 dry_run/resume。
                #   ⚠️ 不再要求 `not tools_def`：安全性由**写入侧**保证（只有「本轮没调任何工具、
                #   无附件、无澄清」的纯问答答案才入库）⇒ 命中天然是"无需工具"的结论。
                _cache_answer = None
                try:
                    from core import config as _cfg_sc
                    _sc_on = _cfg_sc.as_bool("semantic_cache", "enabled", False)
                except Exception:
                    _sc_on = False
                if (bool(_sc_on) and intent in ("chat", "knowledge_qa")
                        and not att_blocks and not _clarify_req
                        and not dry_run and not resume_run_id and not resume_of_user_msg_id):
                    try:
                        from adapters.semantic_cache import SemanticCache, cache_scope
                        from database import get_db
                        _cc = get_db()
                        try:
                            # 2026-11-29 OCR 审查（medium/安全）：按用户作用域读
                            _cache_answer = SemanticCache.get(_cc, user_input,
                                                              scope=cache_scope(user))
                        finally:
                            _cc.close()
                    except Exception:
                        _cache_answer = None      # 缓存不可用 ⇒ 如实走真实生成
                if _cache_answer:
                    # 按类人节奏"假装流式"（前端体验与真实流一致，不是啪一下一大段）
                    # ★ 2026-10-27（断点保护）：**先赋值、后吐字**。
                    #   原写法是「先 for 吐完 → 再 llm_content = ...」，中途被 close
                    #   （客户端断开）时 llm_content 还是空 ⇒ 固化拿到 0 字符 ⇒ 用户看到的
                    #   内容一条都不落库（真库 conv 9663 实证：reason=stop 候选字符=0）。
                    llm_content = _cache_answer
                    _streamed_acc[0] += _cache_answer
                    for _ck in iter_stream_chunks(_cache_answer):
                        yield {"type": "token", "delta": _ck}
                    tool_injected = True       # 让下方生成段跳过（答案已就绪）
                    tools_def = None           # 让 ReAct 立即 break（不再调工具）
                    try:
                        yield {"type": "reasoning", "delta": "（语义缓存命中）",
                               "round": _rnd + 1, "phase": "llm"}
                    except Exception:
                        pass
                    try:
                        from agent.context_audit import record_blocks
                        record_blocks({}, phase="semantic_cache",
                                      extra={"cache_hit": 1,
                                             "cache_answer_chars": len(_cache_answer)})
                    except Exception:
                        pass
                if _auto_continues:
                    # 续跑轮清掉上轮 SysML 校验缓存：否则本轮 prose 答复会把**同一份代码**
                    #   再次拼进全量产出（_ensure_sysml_from_tools 的兜底追加是非幂等跨轮的）。
                    self._sysml_last_pass_code = None
                    self._sysml_last_checked_code = None
                # ★ 2026-11-11：三级展示的**层级上下文**（Agent → Skill → 工具/MCP）。
                #   为什么必须由后端回填：前端拿到的 tool 事件只有 {name, arguments, call_id}，
                #   **没有任何"这是谁调的"的字段** ⇒ 前端只能把所有 agent/skill/tool 平铺到
                #   同一层（实测 `11-pipeline.js` 的 procAddAgent/procAddSkill/procAddTool
                #   各自 procUpsert 顶层）。这不是前端的问题，是协议没传。
                #   契约（前端按此渲染三级）：
                #     agent 事件 → depth=0，作为容器
                #     skill 事件 → depth=1，挂在 agent 下
                #     tool  事件 → depth=2，挂���命中的 skill 下；无 skill 命中时挂 agent 下
                #   `mcp` 字段留给将来：`tools.mcp_server_id` 目前**全库为空**（0 条），
                #   故 L3 实际是「本地工具」；协议先留位，MCP 接入后无需改结构。
                _ctx_agent = agent_def.name or "-"
                # ★★ 2026-11-20（用户要求「执行过程中调用的 agent/skill/tool 要在对应环节标识出来」）：
                #   此前本字段**全文件只被赋 None、从未接线**（grep 只有两处 `= None`），
                #   于是 tool 事件的 `depth` 恒为 1、`skill` 恒为 None ⇒ 声明好的三级
                #   （Agent → 技能 → 工具）第 2 层永远不成立，用户只看到平铺缩进，
                #   无法判断"这个工具是哪个技能的指令让它调的"。
                #   现在按**真实归属**接线，分两种粒度：
                #     · `_ctx_skill`      —— 该工具确实被某技能的白名单覆盖（真归属，depth=2）
                #     · `_ctx_skill_guide`—— 本轮命中技能的**指导徽章**（不改变层级，只做标识）
                #   为什么区分：技能常只是"指导产出格式"（不声明 allowed_tools），
                #   把所有工具都缩进到它下面会把层级画歪；但完全不标又等于没标识。
                _ctx_skill = None            # None = 未命中技能（工具直接挂 agent 下）
                _ctx_skill_guide = None      # 仅标识用：本轮命中技能名（不参与 depth）
                _hit_skills = [str(x) for x in (getattr(self, "_last_skill_hits", None) or [])]
                if _hit_skills:
                    _ctx_skill_guide = _hit_skills[0]
                    # 只有"技能声明了工具白名单"时才算工具归属（否则只是格式指导）
                    _wl_skill = getattr(self, "_skill_allowed_tools", None)
                    if _wl_skill:
                        _ctx_skill = _ctx_skill_guide
                # ★ 2026-10-17（米爸反馈3）：ask_user 人在回路澄清信号（None=未触发）。
                #   LLM 调 ask_user ⇒ _exec_tool_call 返回 clarify_required ⇒ 中断循环，
                #   由下方（follow-up 消费前）发射 clarify_ask + 落挂起 + return。
                _clarify_req = None

                def _mcp_of(tool_name):
                    """工具→MCP 服务器名（用于三级展示第3 层的标签）。

                    ★ 数据现状（2026-11-11 实测）：`tools.mcp_server_id` **全库 41 个工具全为空**
                    ⇒ 当前所有工具都是本地工具，`mcp` 恒为 None。
                    协议**先留位**：将来接入 MCP 时，这里会自动返回服务器名，
                    前端渲染「工具名（MCP:xxx）」**无需再改协议**。
                    查不到一律返回 None，**不得抛异常**（层级信息不该拖垮主链路）。
                    """
                    if not tool_name:
                        return None
                    try:
                        conn = get_db()
                        try:
                            row = conn.execute(
                                "SELECT m.name FROM tools t LEFT JOIN mcp_servers m "
                                "ON m.id = t.mcp_server_id "
                                "WHERE t.name = ? AND t.status = 'active'", (tool_name,)
                            ).fetchone()
                            return (row["m"] if row else None) or None
                        finally:
                            conn.close()
                    except Exception:
                        return None

                _rnd = 0  # 工具轮次计数（供 reasoning 事件 round/phase 标识；无工具直出时保持 0）
                # 2026-09-17 S3：已回填的 tool 消息**按下标省略 content**（不删消息——协议要求成对）
                _elide_queue = []           # [(轮次, 消息下标)]
                # ── P1-②（2026-10-07）follow-up 队列（第3 批阶段 1）──
                #★ 循环头消费 follow-up，而不是循环尾：消费点在**轮次边界**，
                #   此时上一轮 messages 已完整（含 tool_result），不会破坏 tool_call 配对。
                #   （DecodingAI 的教训：即时注入会 corrupt 正在执行的 tool_call。）
                # ★ 为什么用 `while True` + `_rnd` 计数而**不是** `for _rnd in range(...)`：
                #   follow-up 要求"重启一轮"，而 for 无法重置计数。循环体内部**零改动**
                #   （`_rnd` 仍是 0-based，事件里的 round= `_rnd+1` 语义不变）。
                # ★ 为什么有 `_fu_budget`：用户可能狂点补充。每消费一次就重置轮次，
                #   无上限 ⇒ 无限循环 + 无限 LLM 调用。限 3 次（够用且可控）。
                # ★ 为什么队列按conversation_id 隔离而非挂self：agent 是**模块级单例**
                #   （agent/__init__.py:25），挂实例 = 跨会话互相看到对方的补充（数据泄漏）。
                from agent import followup as _fup
                _FOLLOWUP_PREFIX = ("\n\n【用户在生成过程中补充了新指令】"
                                    "以下内容由用户在上一轮回答生成期间追加，"
                                    "请与上文结合处理；若与上文结论冲突，以上条补充为准：\n")
                _fu_budget = 3
                _fu_used = 0
                _rnd = -1
                while True:
                    _fu = ""
                    if (conversation_id and _fu_budget > 0
                            and _fup.pending_count(conversation_id)):
                        _fu = _fup.pop(conversation_id) or ""
                    if _fu:
                        _fu_budget -= 1
                        _fu_used += 1
                        messages.append({"role": "user",
                                         "content": _FOLLOWUP_PREFIX + _fu})
                        _fu_delta = f"（{agent_def.name}）收到生成期间的补充指令，重新规划：{_fu[:60]}"
                        exec_notices.append(({"kind": "progress", "text": _fu_delta}))
                        yield {"type": "progress", "delta": _fu_delta, "kind": "progress",
                               "round": _rnd + 2, "phase": "followup"}
                        # ★ 重置轮次：新指令值得完整的工具轮次预算（否则它只能拿到剩 1~2 轮）
                        _rnd = -1
                    _rnd += 1
                    if _rnd >= max_tool_rounds:
                        break
                    # ★★ 2026-10-30（P0 缺口②）：**整轮墙钟到点 ⇒ 收尾**（不 kill）。
                    #   ⚠️ 必须放在 `if not tools_def: break` **之前**：
                    #   首版放在其后，而无工具场景会先 `break` 出去、根本到不了这里
                    #   ⇒ 那条路径的墙钟形同不存在（实测 conv 9772/9773 都是这样漏掉的）。
                    #   位置在轮次闸之后、工具闸之前，语义是"该收尾了"而不是"没工具可用"。
                    #   行为：`break` 落到主路径收尾（固化正文 + 发 done + 断点落库），
                    #   不是掐断连接，所以已生成内容全部保留。
                    #   ⚠️ 必须显式告知两端（与 token 预算那次教训同源）：模型若不知道
                    #   停机原因，会在最终回答里**自己编一个**（conv 9726 编成"次数上限"）。
                    if _deadline_ts and time.time() >= _deadline_ts:
                        _dl_note = ("（本轮墙钟预算已到）已达到单轮最长执行时间上限，"
                                    "请基于**已有信息**直接给出结论；不要再调用工具，"
                                    "也不要归因为『工具次数上限』或『token 上限』——"
                                    "真实原因是整轮执行时长到点。")
                        try:
                            exec_notices.append({"kind": "progress",
                                                 "text": "（本轮墙钟预算已到）已收尾并保留已生成内容"})
                        except Exception:
                            pass
                        try:
                            messages.append({"role": "user", "content": _dl_note})
                        except Exception:
                            pass
                        yield {"type": "progress", "kind": "progress",
                               "delta": "（本轮墙钟预算已到）正在收尾，已生成内容会保留…"}
                        _lg.stop_reason = "deadline"
                        break
                    if not tools_def:
                        break
                    # 预算耗尽 ⇒ 停止继续调工具，让模型基于已有信息直出（护栏三闸之一）
                    if not _lg.budget_left():
                        # ★★ 2026-10-28（用户反馈「提示工具调用已达上限，为啥调用这么多次」）：
                        #   实测 conv 9726：真实停机原因是 **token 预算耗尽**
                        #   （stop_reason='token_budget'，316,885 / 300,000），
                        #   但模型在最终回答里写成「本轮工具调用已达上限」——**归因错误**。
                        #   根因链（真机数据）：
                        #     · 本分支只 yield 一条 stage（发给前端），**不进 messages**
                        #       ⇒ 模型不知道停机原因，只看到"工具没了" ⇒ 自己猜
                        #     · 本文件又没有调用 `loop_protocol.finalize_messages`，
                        #       所以已经有精确文案的 `finalize_hint_ex(reason='budget')`
                        #       在主路径上**一次都没生效**
                        #   后果：用户拿着"调用次数上限"去调配置也调不动
                        #   （真正该看的是 loop_token_budget / 上下文膨胀）。
                        #   修法：把**真实原因**同时给两端 ——
                        #     ① `exec_notices`（界面可见，带具体数字）
                        #     ② `messages`（模型可见，明确禁止它再归因为"次数上限"）
                        _budget_note = (
                            f"（工具预算耗尽）本轮 token 预算已用尽"
                            f"（已用 {_lg.tokens_used} / 上限 {_lg.token_budget or '不限'}），"
                            f"不是工具调用次数上限。请基于已有信息给出最终结论，"
                            f"并在结论中如实说明「因 token 预算耗尽而停止」，"
                            f"不要写成「工具调用次数已达上限」。")
                        exec_notices.append(({"kind": "progress", "text": _budget_note}))
                        try:
                            messages.append({"role": "user", "content": _budget_note})
                        except Exception:
                            pass
                        yield {"type": "stage", "name": "工具预算耗尽，停止继续调用",
                               "status": "done", "detail": _lg.stats()}
                        tools_def = None
                        break
                    # ★ 失败轮预算：**只有失败轮才扣**（成功的正常推进不限制）
                    if not _lg.failed_rounds_left():
                        # 同上：失败轮上限 ≠ 调用总数上限，必须把真实原因说清
                        _fail_note = (
                            f"（工具失败轮耗尽）连续工具失败轮已达上限"
                            f"（{_lg.failed_rounds} / {_lg.max_failed_rounds} 次；成功轮不计数），"
                            f"不是工具调用次数上限。请基于已有信息给出最终结论，"
                            f"并如实说明是「失败次数达上限」而不是「调用次数达上限」。")
                        exec_notices.append(({"kind": "progress", "text": _fail_note}))
                        try:
                            messages.append({"role": "user", "content": _fail_note})
                        except Exception:
                            pass
                        yield {"type": "stage", "name": "失败轮预算耗尽，停止继续调用",
                               "status": "done", "detail": _lg.stats()}
                        tools_def = None
                        break
                    with _turn_cm(_tracer, _rnd + 1):   # P0-b：ReAct 轮 span（M2 挂载）
                        probe = llm_client.chat(messages, provider_id=effective_provider, stream=False,
                                               tools=tools_def, _intent=CHAT_TASK_PROBE, _model_params=_agent_mp)
                        _lg.add_llm(probe)
                        pmsg = probe["choices"][0]["message"]
                        ptool_calls = pmsg.get("tool_calls") or []
                        # V2.5：探测轮思考透传（模型决定是否调用工具的推理过程，非流式 message.reasoning_content）
                        _p_think = str(pmsg.get("reasoning_content") or "").strip()
                        if _p_think:
                            exec_reasoning.append(_p_think)
                            yield {"type": "reasoning", "delta": _p_think, "round": _rnd + 1, "phase": "probe"}
                        if not ptool_calls:
                            p_content = pmsg.get("content") or ""
                            if p_content:
                                tool_injected = True
                                # P0-3（2026-09-17）：探测轮是非流式拿到的完整回复，此处按类人节奏补吐
                                # ★ 2026-10-27（断点保护）：**先赋值、后吐字**（同 4391 处）。
                                #   这是本轮最常命中的路径：模型"直接作答"（不调工具）时，
                                #   内容已完整在手，却先按 45 字/秒慢慢吐 ⇒ 用户随时可能在这
                                #   几秒里断开/关页 ⇒ 原写法此时 llm_content 仍为空
                                #   ⇒ 断点固化判 `len<4` 跳过 ⇒ 屏幕上明明有字，刷新全没。
                                llm_content = p_content
                                _streamed_acc[0] += p_content
                                for _chunk in iter_stream_chunks(p_content):
                                    yield {"type": "token", "delta": _chunk}
                            break
                        tool_injected = True
                        results = []
                        # 思考过程：Agent 决策需要调用哪些工具（规划）
                        plan = "、".join((tc.get("function") or {}).get("name", "") for tc in ptool_calls[:3])
                        _p_delta = f"（{agent_def.name}）判断需要调用工具补充上下文，计划调用：{plan}。开始执行工具…（第 {_rnd + 1} 轮）"
                        exec_notices.append(({"kind": "progress", "text": _p_delta}))
                        yield {"type": "progress", "delta": _p_delta, "kind": "progress", "round": _rnd + 1, "phase": "plan"}
                        weak_count = 0  # P0-按需工具：本轮弱相关结果数（全弱 → 收敛，禁止连环调用）
                        _round_had_ok = False   # 本轮是否有可用工具结果（失败轮预算判据）
                        #── P0-①（2026-10-07）并行调用配对：切成「执行队列 / 未执行队列」────
                        # ⚠️ 不能删掉上限（那是失控护栏），必须为未执行的尾部补结果，
                        #    否则 pmsg 带全部 tool_calls 而 results 只有 3 笔 ⇒ 第 4 笔起悬空
                        #    ⇒ 下一轮 HTTP 400（tool_use ids without tool_result blocks）。
                        #    详见 agent/loop_protocol.py 模块 docstring 缺陷①。
                        _exec_calls, _skip_calls = _lproto.split_calls(ptool_calls)
                        # ── 2026-11-27（方案 2）：只读工具并发预取 ────────────────
                        # 只对「纯读 + 未被去重/探测闸短路 + 非校验/HIL」的调用并发执行，
                        # 结果按 _exec_calls 的下标回填；下方 for 循环仍按原顺序消费，
                        # 所有 yield 事件顺序、去重/停滞/写操作记账语义逐字不变。
                        _ro_prefetch = {}
                        try:
                            _pf_entries = []
                            for _pi, _ptc in enumerate(_exec_calls):
                                _pfn = _ptc.get("function") or {}
                                _pname = _pfn.get("name", "")
                                if _lproto.is_truncated_args(_pfn):
                                    continue
                                try:
                                    _pargs = json.loads(_pfn.get("arguments") or "{}")
                                except Exception:
                                    continue
                                if not _lproto.is_parallel_safe_readonly(self, _pname, _pargs, _lg):
                                    continue
                                _pf_entries.append((_pi, _pname, _pargs))
                            if len(_pf_entries) > 1:
                                _ro_prefetch = _lproto.prefetch_readonly(
                                    _lproto.prefetch_exec(self, _lg), _pf_entries)
                        except Exception:
                            _ro_prefetch = {}   # 预取失败 ⇒ 全部回落原串行路径
                        for _ti, tc in enumerate(_exec_calls):
                            fn = tc.get("function") or {}
                            tname = fn.get("name", "")
                            # UX规范·硬规则1（2026-10-02）：一动作一节点 —— 每笔调用携带稳定 call_id
                            # （协议 tool_call id；缺失时用 名称#轮次-序号 兜底），前端以它为键复用节点，
                            # 同名并发两笔调用各自成卡、不再互相覆盖。
                            _call_id = str(tc.get("id") or f"{tname}#{_rnd + 1}-{_ti}")
                            # ── P0-②（2026-10-07）截断参数：拒绝执行 + 明确告知重发 ──
                            # ⚠️ 必须先判别再解析：`except: targs={}` 会让**空参数照常执行**，
                            #    既可能误用工具默认行为，又掩盖了"模型输出被截断"这个真因。
                            #    `is_truncated_args` 区分「非法 JSON=截断」与「合法空=正常请求」，避免误杀。
                            if _lproto.is_truncated_args(fn):
                                _tr = _lproto.truncated_result(tname)
                                yield {"type": "tool", "status": "done", "name": tname,
                                       "ok": False, "result": _tr["result"],
                                       "error": "args_truncated", "call_id": _call_id,
                                       "truncated": True,
                                       "agent": _ctx_agent, "skill": _ctx_skill, "skill_guide": _ctx_skill_guide,
                                       "depth": 2 if _ctx_skill else 1, "mcp": _mcp_of(tname)}
                                results.append({"tool_call_id": tc.get("id", ""), "role": "tool",
                                                "name": tname,
                                                "content": json.dumps(_tr, ensure_ascii=False)})
                                continue
                            try:
                                targs = json.loads(fn.get("arguments") or "{}")
                            except Exception:
                                # 走到这里说明 `is_truncated_args` 判错了（非截断但仍解析失败）
                                # ⇒ 保守当截断处理，**不**以空参数执行。
                                _tr = _lproto.truncated_result(tname)
                                results.append({"tool_call_id": tc.get("id", ""), "role": "tool",
                                                "name": tname,
                                                "content": json.dumps(_tr, ensure_ascii=False)})
                                continue
                            # 工具调用结果：执行前 → 执行后（流式透传；结果全量返回，前端可展开/复制）
                            yield {"type": "tool", "status": "run", "name": tname, "arguments": targs,
                                   "call_id": _call_id,
                                   # ★ 2026-11-11 三级展示层级（详见 _ctx_agent 处注释）
                                   "agent": _ctx_agent, "skill": _ctx_skill, "skill_guide": _ctx_skill_guide,
                                   "depth": 2 if _ctx_skill else 1, "mcp": _mcp_of(tname)}
                            _t0 = time.time()   # P0-1 工具耗时：run→done 计时
                            # 2026-10-04：重复调用短路（同工具同参数已成功跑过 ⇒ 回喂既有结果）。
                            # ⚠️ 必须发生在 yield "run" **之前**：否则前端会先亮起一个节点，
                            #    然后既没有真实执行也没有 done 事件 ⇒ 节点永久停在"执行中"。
                            # ★ 2026-11-20：先看"同工具试探次数"上限（不同关键词也算），
                            #   再看语义等价重复。真机 t4 的 17 次 query_projects 全部
                            #   参数不同，旧守卫一次都没挡住，单独耗掉 4 分钟。
                            _probe_n = _lg.probe_cap(tname)
                            _dup = 0 if _probe_n else _lg.probe_dup(tname, targs)
                            # ★★ 2026-11-24（run 74/77 实证，用户报"明明提示已通过还在校验"）：
                            #   **执行前统一闸门** —— 本轮 run 内一旦满足下面任一条件，
                            #   validate **不再执行**（省 4.5~7.7s 工具时间 + 一整轮 LLM 往返）：
                            #     ① 已真正 pass 过（`pass_confirmed_n()>=1`）⇒ 重复校验无意义；
                            #     ② 已判定"校验停滞"（`_val_stall_confirmed`）⇒ 同批错误改不动，
                            #        模型却还在反复重跑（run 77 实测连跑 5 次全 stagnate）。
                            #   为什么必须"执行前"拦：只把回执换成提示，工具照样真跑，
                            #   run 77 因此白烧 5×5s；而且 `_dup_streak` 会被随后的真执行清零，
                            #   收敛闸永远不响。
                            #   `_val_block_kind` 记住拦截理由，用于选正确文案（pass ≠ 停滞）。
                            _pass_blk = (_lg.validation_pass_blocked_payload_for(targs)
                                         if str(tname) == "sysml_v2_validate" else None)
                            if (_pass_blk is not None
                                    or (str(tname) == "sysml_v2_validate" and _val_stall_confirmed)):
                                _val_block_streak += 1
                                _dup_streak += 1
                                # ★ 2026-11-30：不再用 `pass_confirmed_n()>=1` 一刀切 ——
                                #   换了产物（不同视图/包）时 payload 返回 None ⇒ 放行真校验
                                if _pass_blk is not None:
                                    result = _pass_blk
                                else:
                                    result = _lg.validation_stall_blocked_payload()
                                _validate_stalled = True
                            elif _probe_n:
                                _lg.probe_cap_hits += 1
                                _dup_streak += 1
                                result = _lg.probe_cap_payload(tname, _probe_n)
                            elif _dup:
                                _lg.dup_short_circuits += 1
                                _dup_streak += 1      # ★ 2026-10-27：连续重复计数（见 round 末收敛闸）
                                # ★ 2026-11-20（米爸报"会话因校验工具短路卡死"）：
                                #   校验停滞闸（6587 行 validation_stalled）位于**真执行**分支之后，
                                #   而完全同参数的重复校验会先在这里被 dedup 短路 ⇒ 永远走不到
                                #   停滞检测 ⇒ 回喂的仍是"判据 block / 40 错"原文，模型既修不动
                                #   （autofix 无确定性修复）又跳不出 ⇒ 死循环、会话永不完成。
                                #   修法：短路**当下**先登记 signature 并检测停滞；命中则回喂
                                #   validation_stall_payload（明确"换动作/如实标注未验证"），
                                #   不再把 block 错误原文当"可继续修"的结果回喂。
                                _dup_prev = _lg.last_result_for(tname, targs)
                                _stalled_now = (
                                    _is_validation_block(tname, _dup_prev)      # 模块级纯函数
                                    and _lg.validation_stalled(tname, {"result": _dup_prev},
                                                               args=targs)  # 实例方法（有状态）
                                )
                                if _stalled_now:
                                    _lg.validation_stalls += 1
                                    _validate_stalled = True   # 收敛闸据此改强指令（不再叫它重跑校验）
                                    _val_stall_confirmed = True   # ★ 执行前闸门据此不再执行后续校验
                                    result = _lg.validation_stall_payload()
                                else:
                                    # ★ 2026-10-28：回喂体统一由 LoopGuard 生成
                                    #   （含"这是重放、不要据此判不存在"的说明；与 execute.py 同源）
                                    result = _lg.replay_payload(tname, targs, _dup)
                            else:
                                _dup_streak = 0       # ★ 真执行 ⇒ 有新进展，连续计数归零
                                if _ti in _ro_prefetch:
                                    # 并发预取命中：结果已就绪，只补 Guard 记账，不重复执行
                                    result = _ro_prefetch[_ti]
                                    try:
                                        _lg.calls.append((tname, targs, bool(result.get("ok")), 0))
                                    except Exception:
                                        pass
                                else:
                                    result = _lg.call(self._exec_tool_call, tname, targs)
                                # ★ 2026-10-17：ask_user 人在回路澄清 —— 记录信号并中断 ReAct 循环
                                #   （不再喂 tool_result、不再继续探测：等用户回答后续跑）
                                if isinstance(result, dict) and result.get("clarify_required"):
                                    # ★ 2026-11-27：多题归一化 + 已答去重（防「确认后又问同一题」）
                                    from agent.clarify_dedup import as_question_list, filter_questions
                                    _cq = as_question_list(result)
                                    try:
                                        from database import db_conn as _dedup_db_s
                                        with _dedup_db_s() as _c_dedup_s:
                                            _cq = filter_questions(_cq, _c_dedup_s, conversation_id,
                                                                   user_input=user_input)
                                    except Exception:
                                        pass
                                    if _cq:
                                        _clarify_req = {"clarify_questions": _cq, "clarify": _cq[0]}
                                    else:
                                        # 全部已答 ⇒ 不弹卡，让 ReAct 继续
                                        result = {"ok": True, "result": "所有待确认问题此前已回答，无需重复确认"}
                                    # ★ 2026-11-12（米爸反馈3 复发，conv 9571 实证 7 连问 /
                                    #   conv 9553 实证 24 连问）：**必须补 done 事件**。
                                    #   此前 break 发生在 yield "tool done" **之前** ⇒ 前端
                                    #   ask_user 节点永远停在"执行中"（用户截图 8 个节点各卡
                                    #   ~750s「调用中...」）。澄清不是失败，节点必须正常收口——
                                    #   否则"看起来有 8 个没跑完的工具"比"1 个已完成的确认"
                                    #   更让人怀疑系统状态。
                                    yield {"type": "tool", "status": "done", "name": tname,
                                           "ok": True, "result": str(result.get("result") or ""),
                                           "error": "", "truncated": False,
                                           "latency_ms": int((time.time() - _t0) * 1000),
                                           "call_id": _call_id, "skipped": False,
                                           "skip_reason": "", "agent": _ctx_agent,
                                           "skill": _ctx_skill, "skill_guide": _ctx_skill_guide, "depth": 2 if _ctx_skill else 1,
                                           "mcp": _mcp_of(tname)}
                                    if _cq:      # 全部已答时不 break，让 ReAct 继续（不弹空卡）
                                        break
                                # ★ 2026-10-28（写前确认 HITL）：写操作被确认闸拦下 ⇒ 中断本轮。
                                #   与 `clarify_required` **同构**：不喂 tool_result、不继续探测
                                #   （否则模型会继续发写请求 ⇒ 弹出一堆确认单）。
                                #   ⚠️ 必须先补 done 事件：否则前端该工具节点永远停在"执行中"
                                #   （与 2026-11-12 澄清 7 连问那次同源的问题）。
                                if isinstance(result, dict) and result.get("confirm_required"):
                                    _hil_confirm_req = result.get("confirm") or {}
                                    yield {"type": "tool", "status": "done", "name": tname,
                                           "ok": True, "result": str(result.get("result") or ""),
                                           "error": "", "truncated": False,
                                           "latency_ms": int((time.time() - _t0) * 1000),
                                           "call_id": _call_id, "skipped": False,
                                           "skip_reason": "", "agent": _ctx_agent,
                                           "skill": _ctx_skill, "skill_guide": _ctx_skill_guide, "depth": 2 if _ctx_skill else 1,
                                           "mcp": _mcp_of(tname)}
                                    break
                                _r0 = str(result.get("result") or "")
                                if result.get("ok") and (result.get("weak")
                                                         or ("未检索到" in _r0)
                                                         or ("无新冲突" in _r0)):
                                    _lg.undo_dup_count(tname, targs)
                            # ★ 2026-11-20：校验停滞闸 —— 相同错误签名连续 3 次即短路。
                            #   真机 t3 连跑 8 次 validate，语义错恒 120 条（标准库未加载的
                            #   假错），重试只烧时间不产生新信息。
                            # ★★ 2026-11-24（run 67 实证，用户报"多次校验没变化、跑了很久"）：
                            #   **停滞回执必须推动收敛，而不是只换一句提示**。run 67 的 t1
                            #   在停滞闸生效后，模型**无视**回执里"不要用同样参数重跑"的指令，
                            #   又连续调了 5 次 validate（每次参数因重生成代码而微变 ⇒ probe_dup
                            #   不命中 ⇒ 走的是本分支）——本分支此前**只换回执、不动收敛状态**
                            #   （_validate_stalled 不置位、_dup_streak 不累计）⇒ round 末的
                            #   收敛闸（`_dup_streak >= 2`）永远不响，5 轮全价烧掉（prompt
                            #   38k→78k，每轮 14~30s）。修法：本分支停滞即置位 +
                            #   计入连续重复 —— 第 2 次停滞的 round 末就触发"校验停滞收敛"
                            #   break，把浪费从 5 轮压到 1~2 轮。
                            # ★★ 2026-11-24（run 75 实证）：**已硬拦的回执不得被本段覆盖**。
                            #   硬拦文案里本身就含"判据：pass"字样，本段 pass 分支会把它
                            #   改写成"无需重复校验"（实测用户看到的仍是那句旧提示），
                            #   于是"本次校验未执行"这个**关键事实**被抹掉，
                            #   模型也无从知道系统真的拒绝了执行。
                            if (isinstance(result, dict) and result.get("_validation_blocked")):
                                pass      # 硬拦回执原样保留（下方统一读 _t_ok/_r_full）
                            elif _lg.validation_stalled(tname, result, args=targs):
                                _lg.validation_stalls += 1
                                # ★ 2026-11-24：按停滞**类别**选文案 ——
                                #   pass 重复（已达标）绝不能用"停滞/有错"那份，
                                #   否则会让模型去改本来正确的代码。
                                result = (_lg.validation_pass_repeat_payload()
                                          if getattr(_lg, "_last_stall_kind", "") == "pass"
                                          else _lg.validation_stall_payload())
                                _validate_stalled = True
                                _dup_streak += 1
                                # ★★ 2026-11-24（run 77 实证）：**停滞一旦确认就开门闩**。
                                #   上一版只在当前这一次替换回执，模型下一轮又照常执行
                                #   （run 77：停滞回执连发 5 次、每次都是真跑 5s）。
                                #   置位后，上方"执行前闸门"会让后续 validate 一律不再执行。
                                if getattr(_lg, "_last_stall_kind", "") != "pass":
                                    _val_stall_confirmed = True
                                # ★ pass 重复 ≠ 校验失败：不能当作"未验证"去阻断收尾
                                #   （_validate_stalled 只用于收敛闸措辞，见 round 末分支）。
                            _t_ok = bool(result.get("ok"))
                            _r_full = str(result.get("result") or "")
                            # ★ 2026-10-27（真机 E2E 实测，conv 9698）：**记录已成功执行的写操作**。
                            #   现象：模型在第 11 轮触发「连续重复调用收敛闸」被强制退出循环，
                            #   进入最终生成时**看漏**了 messages 里 `create_model_elements`
                            #   的成功回执（status=SUCCEEDED），于是在最终回复里断言
                            #   「尚未写入平台」——**与事实相反**（平台直连回读证实已建成）。
                            #   ⇒ 收尾时把成功写操作**显式列出**（见 `loop_protocol.write_ops_digest`）。
                            #   判据：① `ok=True`（只列成功的，失败由各自错误回执承载）；
                            #        ② 该工具确实是写类（本地 `side_effect` + MCP 动词族）。
                            if _t_ok and _is_write_tool(self, tname):
                                _write_ops.append({
                                    "name": tname,
                                    "detail": _write_op_detail(_r_full),
                                })
                            # ★ 2026-10-27（用户质疑"前面已确定工程，是不是上下文遗漏了"——
                            #   实测确认**会丢**）：把本轮工具回执里出现的
                            #   工程/分支/版本/元素**落成会话锚点**，下一轮不依赖历史窗口。
                            #   机制缺口：历史只取当前话题最近 8 条 + 3000 字符预算，
                            #   更早的靠语义回捞（现 bigram 降级）⇒ conv 9629 里用户
                            #   msg 4869「基于这个工程广汽方法论建模1022」落在窗口外，
                            #   当时没丢只是因助手回复里反复复述了工程名（运气）。
                            try:
                                from agent import conv_anchors as _ca
                                from database import db_conn as _cadb
                                with _cadb() as _cac:
                                    _ca.record_from_tool(_cac, conversation_id, _r_full, targs)
                            except Exception:
                                pass
                            # ★ 2026-10-27（会话 9629）：**提交即托管**。
                            #   工具一旦返回"异步任务已受理/运行中"（结果里带 taskId + status），
                            #   立刻把任务登记进 async_external_jobs —— 责任从 LLM 转到系统：
                            #   下一轮开头自动查状态、完成则自动分页读取并归档。
                            #   为什么必须由系统记：实测模型从不跨轮复用 taskId，
                            #   每轮重查工程/分支/版本并重新提交导出（白烧整轮预算）。
                            try:
                                from agent import async_jobs as _aj
                                _ajob = _aj.detect_job(_r_full)
                                if _ajob:
                                    from database import db_conn as _adb
                                    # ★ 2026-10-27：变量名**必须**不能叫 `_ac` ——
                                    #   本函数里 `_ac` 是 `agent.auto_continue` 的模块别名
                                    #   （4295 行 `from agent import auto_continue as _ac`），
                                    #   而 `with ... as _ac` 会把它在**整个函数作用域**里覆盖成
                                    #   数据库连接 ⇒ 之后 8 处 `_ac.decide/AUTO_EVAL_STAGE/
                                    #   continuation_prompt/...` 全部 AttributeError。
                                    #   潜伏条件：同一轮里既检测到异步任务、又走到自主续跑评估
                                    #   （智源导出任务 + 长任务，正是本项目的常见组合）。
                                    with _adb() as _ac_conn:
                                        _aj.record(_ac_conn, conversation_id,
                                                   _mcp_of(tname) or "", tname, _ajob)
                            except Exception:
                                pass
                            # ★ 2026-10-17（米爸反馈4）：识别工具结果里的完整 SysML 文档
                            #   （智源导出 READ 的 JSON 信封 / 裸文本源码），persist 时归档。
                            _doc_hit = None
                            try:
                                from agent.utils import collect_tool_sysml_doc as _ctd
                                _doc = _ctd(getattr(self, "_tool_doc_pages", {}), tname, _r_full)
                                if _doc:
                                    _dk = _doc["text"][:200]
                                    if _dk not in self._tool_sysml_docs_seen:
                                        self._tool_sysml_docs_seen.add(_dk)
                                        self._tool_sysml_docs.append(_doc)
                                        _doc_hit = _doc
                            except Exception:
                                pass
                            # ★ 会话流环节块（米爸方案A1）：取回即告知——「已自动存入产物」，
                            #   点击产物面板可看全文。yield 必须在 try/except 之外。
                            if _doc_hit:
                                _dsz = len(_doc_hit.get("text") or "")
                                yield {"type": "stage", "name": "取回模型文件",
                                       "status": "done",
                                       "detail": "{}（{}）已自动存入产物".format(
                                           _doc_hit.get("title") or "模型文件",
                                           "{:.1f}KB".format(_dsz / 1024) if _dsz >= 1024
                                           else "{}B".format(_dsz))}
                            # ★ 失败轮预算判据（与 execute.py 同源）：本轮是否有可用结果
                            # ★ 2026-10-28（conv 9736 实证）：**参数类错误不算失败轮**。
                            #   那一轮 3 次把 elementTypes 传成不存在的类型名，平台回
                            #   INVALID_ARGUMENTS + recovery.action=CORRECT_ARGUMENTS
                            #   ⇒ 这是"按清单改就能对"的信息性结果，却被当工具坏了扣满
                            #   失败轮 ⇒ 整轮判死，建包/写入一次都没尝试。
                            #   ⇒ 判据抽成纯函数 `is_correctable_failure`（两路共用）。
                            if _t_ok and not (result.get("weak")
                                              or ("未检索到" in _r_full)
                                              or ("无新冲突" in _r_full)):
                                _round_had_ok = True
                            # ⚠️ 模块级纯函数，**不是** `_lg` 的方法（2026-10-30 真机修复）。
                            #   原写法 `_lg.is_correctable_failure(...)` ⇒ AttributeError
                            #   掀翻整轮（conv 9779/18:11，恰好发生在它要救的参数错误分支上）。
                            elif _is_correctable_failure(result):
                                # 可修正的参数错误：本轮不算失败（给模型改参数的机会）
                                _round_had_ok = True
                                _fix_hint = (
                                    "⚠️ 上一次调用是**参数不合法**（不是工具坏了）："
                                    "请按回执里给出的字段/取值清单改正后重试，"
                                    "**不要**因为这一次失败就放弃该步骤。")
                                exec_notices.append(({"kind": "progress", "text": _fix_hint}))
                                try:
                                    messages.append({"role": "user", "content": _fix_hint})
                                except Exception:
                                    pass
                            _t_trunc = len(_r_full) > _TOOL_RESULT_CAP
                            _t_result = _r_full[:_TOOL_RESULT_CAP]
                            _e_full = str(result.get("error") or "")
                            _t_error = _e_full[:_TOOL_RESULT_CAP]
                            _t_ms = int((time.time() - _t0) * 1000)   # P0-1：毫秒耗时
                            # 2026-10-04：把护栏判定回显到事件里 —— 用户看到的必须是
                            # "这一步因重复调用被跳过"，而不是一个看起来正常执行成功的节点
                            # （否则重复调用在界面上完全不可见，用户以为模型白跑了几次）。
                            _skipped = bool(result.get("_dup")) or bool(result.get("_t_timeout"))
                            _skip_why = ("dup_short_circuit" if result.get("_dup")
                                         else "tool_timeout" if result.get("_t_timeout") else "")
                            exec_tools.append({"name": tname, "ok": _t_ok,
                                               "arguments": targs, "result": _t_result,
                                               "error": _t_error, "truncated": _t_trunc,
                                               "elapsed_ms": _t_ms,
                                               # ★ 2026-11-20：归属随卡片落库，历史回放
                                               # 才能标出"这一步是谁/哪个技能让它调的"。
                                               "agent": _ctx_agent, "skill": _ctx_skill,
                                               "skill_guide": _ctx_skill_guide,
                                               "skipped": _skipped, "skip_reason": _skip_why})
                            yield {"type": "tool", "status": "done", "name": tname,
                                   "ok": _t_ok, "result": _t_result, "error": _t_error,
                                   "truncated": _t_trunc, "latency_ms": _t_ms,
                                   "call_id": _call_id,
                                   "skipped": _skipped, "skip_reason": _skip_why,
                                   # ★ 2026-11-11 三级展示层级（与上方 run 事件同源）
                                   "agent": _ctx_agent, "skill": _ctx_skill, "skill_guide": _ctx_skill_guide,
                                   "depth": 2 if _ctx_skill else 1, "mcp": _mcp_of(tname)}
                            _weak = bool(result.get("weak")) or ("未检索到" in _t_result) or ("无新冲突" in _t_result)
                            if _weak:
                                weak_count += 1
                            # ★★ 2026-11-02（全链路实测发现的无进展循环）：
                            #   判据 = **边际新颖度**（本次结果相对"本次子任务已看过的全部内容"
                            #   的新增比例），不是"参数是否重复"。
                            #   现场证据（conv 10004 实测）：graph_retrieve 被调 86 次，
                            #   参数几乎每次不同（同义改写 query）⇒ 既有 `dedup_hit`
                            #   的精确键一次都没命中；而边际新颖度在第 17 次后
                            #   大面积 ≤0.01（45 次零新增）。详见 agent/loop_progress.py。
                            #   软判定（无新增）⇒ 在结果里追加提示；
                            #   硬判定（连续无新增 / 单工具超上限）⇒ 置位 `_pg_stop`，
                            #   本轮结束后收尾作答（**不掐断**，已产出内容全部保留）。
                            if _pg is not None and not _skipped:
                                try:
                                    _pv = _pg.observe(tname, _r_full)
                                    if _pv.get("hint"):
                                        # 提示追加在**模型侧**内容里（不改工具原文）
                                        _t_content["progress_hint"] = _pv["hint"]
                                    if _pv.get("novel"):
                                        pass
                                    else:
                                        try:
                                            exec_notices.append(({
                                                "kind": "progress",
                                                "text": "（无进展护闸）%s 本次检索无新增（新增 %.0f%%），已提示模型停止重复检索"
                                                        % (tname, float(_pv.get("ratio") or 0) * 100)}))
                                        except Exception:
                                            pass
                                    if _pv.get("stop"):
                                        _pg_stop = True
                                        _pg_reason = str(_pv.get("stop_reason") or "")
                                        try:
                                            exec_notices.append(({
                                                "kind": "progress",
                                                "text": "（无进展护闸）%s 已连续无新增/超调用上限（%s），本轮提前收尾"
                                                        % (tname, _pg_reason or "no_progress")}))
                                        except Exception:
                                            pass
                                except Exception:
                                    pass    # 护闸故障绝不阻断工具链
                            # 2026-09-17 S3：回填给模型的结果单独封顶（此前用未截断的原始结果，长结果被后续每轮重发）
                            # P1-4（2026-10-02）：封顶升级为 offload——全文落库，模型侧换引用块（可寻址召回）
                            _t_model = str(result.get("result") or "")
                            # ★ 2026-11-13（#56 端到端实证）：`read_attachment_section` 用**专用上限**。
                            #   通用上限 `_TOOL_MODEL_CAP=3000` 对它**天然不适用**：
                            #   整章正文动辄 5000~7000 字符（第 5 章实测 6024）⇒ 每次取章都被
                            #   offload 成引用块 ⇒ 模型只拿到一个 id ⇒ 它再去调 tool_result_fetch
                            #   要全文（而那又被 RBAC 拦）⇒ 最终**看到的是空**
                            #   ⇒ 得出"第 5/6/7 章正文读不到"的错误结论（实测原话：
                            #   「全部返回空内容」——其实工具已返回全文，是回填环节丢的）。
                            #   本工具的语义就是"把这一章的正文给模型" ⇒ 断章取义地截断
                            #   会直接毁掉它的用途 ⇒ 给足整章上限，且**不 offload**。
                            _t_cap = _ATT_SECTION_MODEL_CAP if tname == "read_attachment_section" else _TOOL_MODEL_CAP
                            _t_content, _offloaded = _tool_offload.model_side_content(
                                tname, result, getattr(self, "_tool_conv_ctx", 0), cap=_t_cap)
                            if _offloaded:
                                _tool_offload.ensure_fetch_tool(tools_def, getattr(self, "_tool_whitelist", None))
                            if _weak:
                                # 弱相关引导：明确告知 LLM 结果不可用，禁止继续调用工具连环试探
                                _t_content["hint"] = "该工具结果与当前任务弱相关（或未命中实质内容），请直接基于已有信息回答，不要再调用其他工具。"
                            results.append({
                                "tool_call_id": tc.get("id", ""),
                                "role": "tool",
                                "name": tname,
                                "content": json.dumps(_t_content, ensure_ascii=False),
                            })
                        # ── P0-①（2026-10-07）为**未执行**的尾部调用补结果 ──
                        # pmsg 带的是**全部** ptool_calls，若不给尾部补 tool_result，
                        # 第 4 笔起永久悬空 ⇒ 下一轮 HTTP 400（protocol 硬约束）。
                        # ⚠️ 必须**在 `if results:` 之前**追加：全被截断时 results 也要非空，
                        #    否则整轮 tool_calls 一个结果都没有，配对同样缺失。
                        # ★ 2026-11-12（米爸反馈3，conv 9571 实证 7 连问 / conv 9553 实证 24 连问）：
                        #   clarify 已记录 ⇒ **立即退出轮次循环，不再补 skip、不再回填 pmsg**。
                        #   两个原因缺一不可：
                        #   ① 协议：ask_user 的 tool_call 没有配对 tool_result，回填 pmsg 即悬空
                        #      ⇒ 下一轮探测 HTTP 400；
                        #   ② 防重问：results 为空时 `if results:` 整块跳过 ⇒ messages 不更新
                        #      ⇒ 下一轮 LLM 看到**同一份上下文** ⇒ 换措辞再问一遍（真库实测
                        #      3s/次、最多烧到 max_tool_rounds=100 轮，每轮还多一条工具留痕）。
                        if _clarify_req:
                            break
                        # ★ 2026-11-04（conv 990403 完整一轮真机实证）：confirm_required
                        #   **同样必须轮级 break** —— 此前只有内层 for 的 break，
                        #   轮级回填 `if results: messages.append(pmsg)` 仍会执行：
                        #   pmsg 带确认工具的 tool_call 但没有配对 tool_result ⇒
                        #   下一轮探测 **HTTP 400**（tool_calls 必须跟齐 tool 消息），
                        #   且 messages 已永久带毒 ⇒ 后续**每一次**调用都 400 ⇒
                        #   子任务零产出失败（真机：todo_write+save_artifact 同轮，
                        #   save_artifact 命中写前确认闸，t2 两次尝试都死在下一轮探测）。
                        #   为什么以前没暴露：确认工具独占一轮时 results 为空 ⇒
                        #   `if results:` 整块跳过 ⇒ 无悬空 ⇒ 侥幸走到 6216 的确认卡。
                        #   修法与 clarify 同构：轮级 break，直接落到下方确认卡收口。
                        if _hil_confirm_req:
                            break
                        # ★ 2026-11-02（无进展护闸）：连续零新增 ⇒ **收尾**（不做无意义的下轮）。
                        #   ⚠️ 与 `_clarify_req` 的 break 不同：那个 break 是为了**不补 skip**
                        #   （avoid 悬空 tool_call）；这里必须**先把 results 回填**，
                        #   否则下一轮 LLM 看不到本轮结果、会把"没结果"当结论。
                        # ★ 2026-11-02（无进展护闸）：连续零新增 ⇒ 本轮结束后**收尾作答**。
                        #   ⚠️ 这里**只记录标志、不发消息**：此刻 results 尚未回填，
                        #   提前 append 一条 user 消息会破坏
                        #   `assistant(tool_calls) → tool...` 的严格配对顺序（HTTP 400）。
                        #   真正下发在下面 results 回填之后（见 `messages.extend(results)` 之后）。
                        _pg_stop_now = bool(_pg_stop)
                        if _skip_calls:
                            _skip_res = _lproto.skipped_results(_skip_calls)
                            for _sr in _skip_res:
                                _sfn = _sr.get("name") or "-"
                                yield {"type": "tool", "status": "done", "name": _sfn,
                                       "ok": False, "result": "本轮并发已达上限，未执行",
                                       "error": "round_tool_limit", "call_id": _sr.get("tool_call_id"),
                                       "skipped": True, "skip_reason": "round_tool_limit",
                                       "agent": _ctx_agent, "skill": _ctx_skill, "skill_guide": _ctx_skill_guide,
                                       "depth": 2 if _ctx_skill else 1, "mcp": _mcp_of(_sfn)}
                            results.extend(_skip_res)
                        # 工具结果回填后进入下一轮（观察 → 再思考）
                        if results:
                            # 2026-09-17 S3：上一轮 tool 内容换为省略标记
                            # 不可删除该消息——OpenAI 兼容协议要求 tool 与 assistant.tool_calls 成对出现
                            # ★ 2026-11-13（#57）：**取回的章节正文不可省略**。
                            #   原实现把上一轮所有 tool 结果清空 ⇒ 模型下一轮看到"上下文里没有
                            #   第 5/6/7 章正文" ⇒ 又去调 read_attachment_section 取一遍
                            #   ⇒ 实测同一轮内取章 40+ 次（5→6→7→5.3→6.1→7.1→… 循环），
                            #   每次都把整章正文再灌一遍上下文 ⇒ 上下文爆炸 + 60s+ 耗时。
                            #   判据：章节正文是模型**唯一**的正文来源、且**不可再生**
                            #   （清掉就只能重取）⇒ 保留；其他工具结果照旧省略（它们可再生）。
                            # ★★ 2026-10-30（用户「每次人工确认后都无辜终止」的**直接根因**）：
                            #   原实现把上一轮所有 tool 结果替换成
                            #     {"ok":true,"result":"","note":"前序工具结果已省略——其结论已体现在后续推理中"}
                            #   ——**连 offload 编号和头部摘要一起抹掉**。于是从第 3 轮起：
                            #     · 模型看不到任何明细（真机原话：「本轮所有读接口回执均为
                            #       『前序工具结果已省略』——没有拿到任何一个可核验的元素明细」）；
                            #     · 想按 offload 编号重读，但编号已被抹掉 ⇒ 只能**猜编号**
                            #       （实测 tool_call_logs id=6238：「offload #2608 不存在」，
                            #        而 #2608 是**下一笔**调用的编号，猜错一位）；
                            #     · 猜错/重查都算失败轮 ⇒ 撞上 max_failed_rounds=3 ⇒ 强制收尾
                            #       ⇒ 用户看到「无辜终止」。
                            #   这是"为省 token 把可寻址性一起省掉"的典型错误：
                            #   offload 模块的**全部价值**就是"引用块 + 按 id 重读"，抹掉编号
                            #   等于把该模块降级成"纯丢弃"。
                            #   修法两条，缺一不可：
                            #     ① **保留最近 K 轮原文**（默认 1）——多步核对天然要回看上一轮；
                            #       实测上一轮结果就是模型最需要的那份。
                            #     ② 更早的轮次省略，但**保留可寻址摘要**：工具名 + 头部 400 字
                            #       + offload 编号；有编号就能精确重读，不必重查、不必猜。
                            #   为什么用"轮次"而不是"条数"：一轮里可能 1 条也可能 5 条，
                            #   按条数切会把同一轮的证据切一半，反而更难推理。
                            _keep_r = _KEEP_TOOL_ROUNDS
                            _still = []
                            for _rno, _pi in _elide_queue:
                                if _rno > _rnd - 1 - _keep_r:
                                    _still.append((_rno, _pi))      # 还在保留窗口内
                                    continue
                                if not (0 <= _pi < len(messages)) or messages[_pi].get("role") != "tool":
                                    continue
                                if messages[_pi].get("name") == "read_attachment_section":
                                    _still.append((_rno, _pi))     # 章节正文：不可再生，永不省略
                                    continue
                                _old = messages[_pi].get("content")
                                try:
                                    _old_s = _old if isinstance(_old, str) else json.dumps(
                                        _old, ensure_ascii=False)
                                except Exception:
                                    _old_s = str(_old)[:4000]
                                # ★ offload 编号：从引用块里抠出来。**这是重读的唯一钥匙**，
                                #   拿不到就降级为"请重新调用该工具"，而不是让模型猜。
                                _m_oid = re.search(r"offload\s*#(\d+)", _old_s or "")
                                _oid_v = int(_m_oid.group(1)) if _m_oid else 0
                                _tnm = messages[_pi].get("name") or "-"
                                _head = (_old_s or "")[:400]
                                _note = ("前序工具结果已省略（工具 %s，第 %d 轮）"
                                         % (_tnm, _rno + 1))
                                if _oid_v:
                                    _note += "；**全文可直接重读**：tool_result_fetch(id=%d)" % _oid_v
                                else:
                                    _note += "；该结果未 offload，如需请重新调用 %s" % _tnm
                                messages[_pi]["content"] = json.dumps(
                                    {"ok": True, "result": "", "note": _note,
                                     "head": _head,
                                     **({"offload_id": _oid_v} if _oid_v else {})},
                                    ensure_ascii=False)
                            _elide_queue = _still
                            messages.append(pmsg)
                            messages.extend(results)
                            # ★ 2026-11-02（无进展护闸）：**必须**在 results 回填之后再发提示，
                            #   否则 `assistant(tool_calls) → tool...` 的配对顺序被打断（HTTP 400）。
                            #   语义：告知"为什么不能再检索"，并要求基于已有结果作答
                            #   （不给原因时模型会自己编一个 —— 与墙钟停机那次教训同源）。
                            if _pg_stop_now:
                                try:
                                    messages.append({"role": "user", "content": (
                                        "\n\n【系统】本子任务已触发**无进展护闸**（%s）："
                                        "检索连续没有带来新内容，或单个工具调用次数已达上限。"
                                        "请**立即**停止调用工具，基于上面已有的结果给出结论；"
                                        "未覆盖的部分如实写进 missing[]。"
                                        % (_pg_reason or "no_progress"))})
                                except Exception:
                                    pass
                            for _k in range(len(messages) - len(results), len(messages)):
                                _elide_queue.append((_rnd, _k))
        # P0-按需工具：本轮工具结果全弱相关 → 收敛（跳出循环走兜底流式生成，避免连环调用）
                            # ⚠️ 分母用**执行数**（`_exec_calls`）而非 `len(results)`：
                            #    P0-① 为未执行尾部补了 skipped 结果，计入分母会让本该收敛的场景
                            #    变成"不收敛"，也可能让本该继续的场景误收敛。
                            # ★ 只有**失败轮**才扣失败预算（成功推进不限制，米爸 2026-10-09）
                            _lg.charge_failed_round(_round_had_ok)
                            # ★★ 2026-10-27（用户「为啥不能自己持续运行完成任务」的第二根因）：
                            #   **连续重复调用的收敛闸**。
                            #
                            #   实测（conv 9629 16:50 那轮）：5 次真调用后，模型又**连续 5 次**
                            #   发出**完全相同**的 `query_data_tree`；`probe_dup` 每次短路回喂
                            #   同一结果（`ok=True`），于是：
                            #     · `charge_failed_round(_round_had_ok=True)` ⇒ **不计失败轮**
                            #       ⇒ `max_failed_rounds` 这道闸完全不响；
                            #     · 轮次预算 100 也远未到；
                            #     · 每轮 prompt 约 28k ⇒ **5 轮烧掉约 14 万 token**（近半个预算）
                            #   ⇒ 最终以「工具预算耗尽（307,505 / 300,000）」收场，
                            #     而它其实只做了 5 件不同的事。
                            #
                            #   判据：**同一调用被连续短路 2 次**（= 第 3 次仍是它）就注入硬提示，
                            #   连续 3 次直接收敛（交给下方兜底流式生成，基于已有信息作答）。
                            #   为什么用"连续"而不是"累计"：多步任务里合法地回头重查同一个工具
                            #   是常见的；只有**中间没有任何新进展**的连续重复才是空转。
                            # ★★ 2026-11-24（run 74/77 实证，用户报"提示已通过还在校验"）：
                            #   **校验闸门的收敛要走独立分支，且必须排在 `_dup_streak` 之前**。
                            #   理由：拦下校验时 `_dup_streak` 也 +1，但紧接着模型常去
                            #   写产物（一次真执行 ⇒ `_dup_streak` 归零），于是靠 `_dup_streak`
                            #   永远收敛不了。用 `_val_block_streak`：拦满 2 次即收敛，
                            #   不再给它"再改一版再校验"的机会（那正是烧掉 87s/轮的地方）。
                            #   run 77 现场：report(87 语义错) 停滞确认后仍连跑 5 次校验，共烧 25s+。
                            if _val_block_streak >= 2:
                                _pb_pass = _lg.pass_confirmed_n() >= 1
                                _pb_delta = (
                                    f"（{agent_def.name}）"
                                    + ("本轮校验**已通过**" if _pb_pass
                                       else "校验**已判定停滞**（同批错误改不动）")
                                    + f"，系统已拦截 {_val_block_streak} 次重复校验 "
                                    + ("⇒ 收敛：直接交付已通过的代码，不再校验。"
                                       if _pb_pass else
                                       "⇒ 收敛：以现有代码收尾，并如实标注未消除的语义错项。"))
                                exec_notices.append(({"kind": "progress", "text": _pb_delta}))
                                yield {"type": "progress", "delta": _pb_delta,
                                       "kind": "progress", "round": _rnd + 1, "phase": "plan"}
                                yield {"type": "stage",
                                       "name": ("校验已通过收敛" if _pb_pass else "校验停滞收敛"),
                                       "status": "done",
                                       "detail": f"重复校验已被拦截 {_val_block_streak} 次："
                                                 + ("以已通过的代码收尾交付" if _pb_pass
                                                    else "以现有代码收尾并标注未消除项")}
                                break
                            if _dup_streak >= 2:
                                # ★ 2026-10-28（conv 9738 实证）：**不再直接终止循环**。
                                #   真机现场：模型已经定位到目标包（2115385083629469696）、
                                #   也用对了导入通道的措辞，但把**同一个 parentId 查了 3 次**
                                #   （纯勘查、无新信息）⇒ 旧逻辑 break ⇒ 直接进最终生成
                                #   ⇒ 交付里写着"下一步我会执行校验+导入"，本轮一次没做。
                                #   判"空转"是对的，**处置错了**：空转时应把模型
                                #   **强行切换执行模式**（禁止再查、立即做剩余关键动作），
                                #   只有连续两次强指令仍不动才收敛终止。
                                _dup_redirect = getattr(self, "_dup_redirect_n", 0)
                                # ★ 2026-11-20（会话因校验短路永不完成）：校验已停滞时
                                #   绝不能再注入"立即 sysml_v2_validate 清零硬错"——那正是
                                #   把模型推回同一个死循环。改为直接收敛：如实标注未验证项收尾。
                                if _validate_stalled:
                                    _d_delta = (
                                        f"（{agent_def.name}）校验工具已停滞（相同错误反复出现，"
                                        f"根因不在本次代码）⇒ 本轮收敛，基于已有结论作答。")
                                    exec_notices.append(({"kind": "progress", "text": _d_delta}))
                                    yield {"type": "progress", "delta": _d_delta,
                                           "kind": "progress", "round": _rnd + 1, "phase": "plan"}
                                    yield {"type": "stage", "name": "校验停滞收敛",
                                           "status": "done",
                                           "detail": "相同校验错误反复出现：停止重跑，如实标注未验证项"}
                                    break   # 退出 ReAct，交下方兜底流式生成（基于已有信息）
                                if _dup_redirect < 2:
                                    self._dup_redirect_n = _dup_redirect + 1
                                    _dup_streak = 0        # 归零：给它机会按新指令推进
                                    _d_delta = (
                                        f"（{agent_def.name}）已连续发出**完全相同**的工具调用"
                                        f"（同一节点查了多次，结果不会变化）⇒ **停止勘查，"
                                        f"立即切换到执行模式**。")
                                    _dup_cmd = (
                                        "【禁止重复勘查】你刚刚把同一个查询重复了多次，信息已经足够。\n"
                                        "现在**不要再查任何已查过的节点**，直接按剩余待办执行：\n"
                                        "· 有代码未校验 ⇒ 立即 `sysml_v2_validate`（硬错必须清零）；\n"
                                        "· 需要把整段 SysML v2 写进某个包 ⇒ 立即 `zhiyuan_sysmlv2_import`"
                                        "（`vc=\"<branchId>,0\"`、`text=<源码>`、"
                                        "`targetPackageDataId=<包 id>`），**一次调用**完成；\n"
                                        "· 写完立刻 `query_data_tree(parentId=目标包)` **回读确认**，"
                                        "再向用户报结果。\n"
                                        "若确实缺一项信息才能继续，只允许**换工具/换参数问一次**，"
                                        "并在答复里写明缺什么。")
                                    messages.append({"role": "user", "content": _dup_cmd})
                                    exec_notices.append(({"kind": "progress", "text": _d_delta}))
                                    yield {"type": "progress", "delta": _d_delta,
                                           "kind": "progress", "round": _rnd + 1, "phase": "plan"}
                                    yield {"type": "stage", "name": "重复调用收敛",
                                           "status": "done",
                                           "detail": f"连续 {_dup_streak or 2} 次相同调用："
                                                     f"已注入「停止勘查、立即执行」强指令"
                                                     f"（第 {_dup_redirect + 1}/2 次）"}
                                    continue      # ← 回循环顶，让它按强指令继续做
                                _d_delta = (
                                    f"（{agent_def.name}）已多次被要求停止重复勘查仍未推进，"
                                    f"本轮收敛：改为基于已有信息组织回答。")
                                exec_notices.append(({"kind": "progress", "text": _d_delta}))
                                yield {"type": "progress", "delta": _d_delta, "kind": "progress",
                                       "round": _rnd + 1, "phase": "plan"}
                                yield {"type": "stage", "name": "重复调用收敛",
                                       "status": "done",
                                       "detail": f"连续 {_dup_streak} 次相同调用已被短路，"
                                                 f"强指令后仍无推进，停止空转（避免烧穿 token 预算）"}
                                break
                            if weak_count == len(_exec_calls) and weak_count > 0:
                                _w_delta = f"（{agent_def.name}）本轮工具结果均与任务弱相关，不再继续调用工具，直接基于已有信息组织回答。"
                                exec_notices.append(({"kind": "progress", "text": _w_delta}))
                                yield {"type": "progress", "delta": _w_delta, "kind": "progress", "round": _rnd + 1, "phase": "plan"}
                                break
                # ★ 2026-10-28（写前确认 HITL）写前确认收口 —— 落痕迹 + 发确认卡 + 结束本次流。
                #   位置同样选在「最终生成之前」：ReAct 循环已因 confirm_required 中断，
                #   继续生成只会空转（而且会让模型在"没拿到批准"的情况下编造"已执行"）。

                def _interim_exec_card():
                    """**生成前**收口用的执行卡片（确认/澄清共用，唯一一份）。

                    ★ 2026-10-28（conv 9739 实证）：第一版在两处各写了一份同构字典，
                      而且都直接索引了 llm_info 的 used_mock —— 但 llm_info 是在
                      **最终生成之后**（5525 行附近）才有值的。本收口发生在它之前
                      ⇒ 抛 `cannot access local variable 'llm_info'` ⇒
                      **整轮流中断**，用户连澄清卡都拿不到（比不修更糟）。
                      ⇒ 抽成一个函数、所有可选字段用 `.get`/局部兜底；
                        两处调用（hil / clarify）共用同一份，杜绝再次错位。
                    """
                    # ⚠️ 闭包读外层 `llm_info` 必须 try/except NameError：
                    #   它在本收口点**可能尚未赋值**（那是本函数存在的全部理由）。
                    #   `locals().get(...)` 在这里是错的 —— 函数内 locals() 只含**本函数**
                    #   的局部变量，永远拿不到外层未赋值的名字（第一版就写错了）。
                    try:
                        _li = llm_info if isinstance(llm_info, dict) else {}
                    except NameError:
                        _li = {}
                    _ret = retrieval if isinstance(retrieval, dict) else {}
                    try:
                        _cit = citations_for_card(self, _ret)
                    except Exception:
                        _cit = []
                    return {
                        "intent": intent, "agent": agent_def.name,
                        "hil_level": hil_level, "kb_tags": kb_tags,
                        "skill_hits": self._last_skill_hits, "slots": slots,
                        "source": _ret.get("source"), "confidence": _ret.get("confidence"),
                        "graph_count": _ret.get("graph_count"),
                        "vector_count": _ret.get("vector_count"),
                        "used_mock": _li.get("used_mock"),
                        "provider": _li.get("provider"),
                        "citations": _cit,
                        "exec": {
                            "reasoning": "".join(exec_reasoning)[:8000] or None,
                            "notices": (exec_notices[:60] or None),
                            "agent": agent_def.name,
                            "tools": exec_tools,
                            "brief": getattr(self, "_last_intent_brief", None) or None,
                            "gates": _gates_safe(),
                        },
                    }

                if _hil_confirm_req:
                    # ★ 2026-10-28：把**本轮已产出/已做过什么**一并落库，别只留一句占位语。
                    #   真机 9733：校验跑完、时序图代码已生成，但历史里只剩
                    #   「⏸ 写操作需要人工确认」⇒ 用户无从判断该不该批准（见 session.py 注释）。
                    _hil_content = (
                        "⏸ **写操作待你确认**：%s\n\n"
                        "本轮已完成：见下方执行过程（工具回执/思考）；"
                        "批准后我会立即执行该写入并**回读确认**，再向你汇报结果。\n\n"
                        "> 待确认动作：`%s`（确认单 #%s）"
                        % (str((_hil_confirm_req or {}).get("title") or "需人工批准后执行"),
                           str((_hil_confirm_req or {}).get("tool") or "?"),
                           str((_hil_confirm_req or {}).get("id") or "?")))
                    _hil_card = _interim_exec_card()
                    yield from self._hil_confirm_finish_events(
                        conversation_id, intent, _hil_confirm_req,
                        content=_hil_content, exec_card=_hil_card)
                    return
                # ★ 2026-10-17（米爸反馈3）：ask_user 澄清收口 —— 落挂起 + 发射卡片 + 结束本次流。
                #   位置选在「最终生成之前」：此时 ReAct 循环已中断，继续生成只会空转。
                #   与 1.4/1.5 共用 _persist_clarify + clarify_ask 协议（前端同一套卡片/续跑机制）。
                if _clarify_req:
                    # ★ 2026-10-27：收口逻辑抽到 `_clarify_finish_events`（两处共用，见该方法注释）
                    # ★ 2026-10-28（conv 9735 实测）：**把本轮做过什么一起落库**。
                    #   那轮已经跑完定位、生成时序图代码、`sysml_v2_validate` 返回 0 错误，
                    #   却只留一句「需要您确认建模信息后继续」（12 字）⇒ 用户盲确认。
                    #   ⇒ content 列出工具脉络 + 校验回执；card 带完整 exec（含代码与参数）。
                    _clr_names = [str(t.get("name") or "") for t in (exec_tools or [])]
                    _clr_pass = [t for t in (exec_tools or [])
                                 if str(t.get("name") or "") in ("sysml_v2_validate", "sysml_v2_lint")
                                 and bool(t.get("ok"))]
                    _clr_lines = [
                        "⏸ **暂停等你确认**：%s" % (
                            str((_clarify_req or {}).get("question") or "需要你拍板后才能继续")),
                        "",
                        "本轮已完成：共 %d 次工具调用（%s）。"
                        % (len(_clr_names),
                           "、".join(dict.fromkeys(_clr_names))[:200] or "无"),
                    ]
                    if _clr_pass:
                        _clr_lines.append(
                            "校验回执：`%s` 已跑通（%s）"
                            % (_clr_pass[-1].get("name"),
                               str(_clr_pass[-1].get("result") or "")[:120].replace("\n", " ")))
                    _clr_lines.append("")
                    _clr_lines.append("> 生成的设计代码与全部工具回执见下方「执行过程」；"
                                      "回答后我会继续。")
                    _clr_card = _interim_exec_card()
                    yield from self._clarify_finish_events(
                        conversation_id, user_input, intent, branch, attachments,
                        forced_intent, skill_name, team, _clarify_req,
                        content="\n".join(_clr_lines), exec_card=_clr_card)
                    return
                # P1-② 补救点（2026-10-07）：循环已 break、**最终生成之前**再消费一次 follow-up。
                # ★ 为什么循环头不够（实测踩到）：循环头只覆盖「工具执行中 / 探测轮等待中」
                #   两种时机；而用户**最常见的补充时机是"正在看最终回答流式输出"** ——
                #   那时循环早已 break，队列永远等不到下一轮 ⇒ follow-up 静默失效。
                #   实测证据：桩生效（run=3/skipped=3）但 follow-up 未被消费。
                # ★ 为什么放在最终生成**之前**而不是之后：之后追加等于"再答一遍"，
                #   用户会看到两段互相矛盾的答案；之前追加 = 用补充指令重塑这一次的最终回答。
                if conversation_id and _fu_budget > 0 and _fup.pending_count(conversation_id):
                    _fu2 = _fup.pop(conversation_id) or ""
                    if _fu2:
                        _fu_budget -= 1
                        _fu_used += 1
                        messages.append({"role": "user",
                                         "content": _FOLLOWUP_PREFIX + _fu2})
                        _fu2_delta = (f"（{agent_def.name}）生成最终回答前收到补充指令，"
                                      f"已并入本轮：{_fu2[:60]}")
                        exec_notices.append(({"kind": "progress", "text": _fu2_delta}))
                        yield {"type": "progress", "delta": _fu2_delta, "kind": "progress",
                               "round": _rnd + 1, "phase": "followup"}
                        # ★ 有正文也照样重来一次最终生成：补充必须真正影响答案，
                        #   否则用户看到的是"完全没理会我的补充"。
                        #   重来一次仍不带 tools（下方 chat 调用本就不传 tools）。
                        # ★ 用  而不是新标志位：
                        #   下方两个分支（tool_injected / not tool_injected）都以
                        #   llm_content 为准，清空即重新生成一次，无需新增状态。
                        llm_content = ""
                # P1-①（2026-10-07）轮次用尽收尾。
                # ★ 此处**早就在做「无 tools 收尾」**（`chat(messages, stream=True)` 不传 tools）——
                #   方案 §3.1 说"stream 只兜底空正文"属实，但那个兜底本身**就是**收尾调用。
                #   真正的缺口是：**没告诉模型工具次数已用尽** ⇒ 模型可能以为对话被截断，
                #   给出残缺结论或重复已说过的内容。⇒ 这里补一条明确的收尾指令。
                # ★ 2026-10-08：与 execute.py 同源修复——收尾判据从「正文为空」升级为
                #   「**没有代码块**」（产码 Agent）。原判据 `not llm_content`
                #   会被模型的一句过程叙述骗过：
                #     「标准库确认 Parts::Port 均存在。现在生成结构视图…」（76 字）
                #   ⇒ 非空 ⇒ 收尾跳过 ⇒ 轮次耗尽时**一行代码都没产出**
                #   （实测 N3 视图展开 25% 无产出，根因即此）。
                #   `_is_v2_code_agent` 是既有单一事实来源，不新增 intent 白名单。
                _expect_code = bool(self._is_v2_code_agent(agent_def))
                if tool_injected and _lproto.lacks_deliverable(llm_content,
                                                                 expect_code=_expect_code):
                    # 追加提示走**副本**（finalize_messages 内部 list(messages) 复制）——
                    # 主流程的 messages 后续还要写卡片/落库，不能被收尾提示污染。
                    # ★ 2026-10-09：与 execute.py **同源**——把「已 offload 但没取回」
                    #   的正文附进收尾（通用补缺，非视图专属）。
                    _extra = ""
                    try:
                        from agent.pipeline_parts import skill_body_on_demand as _sbd
                        _extra = _sbd.unfetched_bodies(
                            getattr(self, "_skill_body_offloads", None))
                    except Exception:
                        _extra = ""
                    # ★ 2026-10-10：把**真实触发原因**传给收尾提示
                    #   （米爸问"是单个工具上限还是所有之和"——答案取决于撞的是哪道闸）。
                    #   `_lg.stop_reason` 是 LoopGuard 记录的真实原因（rounds/failed/token_budget），
                    #   拿不到就传空⇒ 沿用通用文案（逐字兼容）。
                    _fin_msgs = _lproto.finalize_messages(
                        messages, extra_context=_extra,
                        reason=_lg_stop_reason(_lg), used=_lg_failed_rounds(_lg),
                        limit=_lg_limit_of(_lg, max_tool_rounds),
                        write_ops=_write_ops)

                    # ★★ 2026-10-09（与 execute.py 同源，米爸纠正后补齐）：
                    #   收尾轮原来一律 `stream=True` 且**不传 tools**
                    #   ⇒ 实测 v6 报出78 个语法错后，收尾只写了 28 token
                    #   ⇒ **「报了错没人修」在前端真实路径同样成立**。
                    #   而**不能**直接给这个 stream 调用塞 tools：
                    #   `stream=True` 返回的是**生成器**，没有配套的工具执行循环
                    #   ⇒ provider 返回 tool_calls 而**无人消费** ⇒ 停摆。
                    #   ⇒ 正解：**先用一个非流式探针**把工具跑掉（SSE 事件照常 yield），
                    #      再用**更新后的 messages** 做流式收尾。
                    #   判据复用 `_lproto.repair_tools_needed`（只在 `判据：block` 时给工具）。
                    try:
                        _repair_msgs = None
                        if tools_def and _lproto.repair_tools_needed(messages):
                            _repair_msgs = _repair_tools = None
                            from agent.pipeline_parts.execute import _repair_tool_subset
                            _repair_tools = _repair_tool_subset(tools_def)
                            if _repair_tools:
                                _repair_msgs = messages
                                # 上限用 2：只给「改一遍 + 复校」的机会，不放开成新ReAct 循环
                                for _ri in range(2):
                                    if not _lg.failed_rounds_left():
                                        break
                                    _probe = llm_client.chat(
                                        _repair_msgs, provider_id=effective_provider,
                                        stream=False, tools=_repair_tools,
                                        _intent=CHAT_TASK_REPAIR, _model_params=_agent_mp)
                                    _pm = (_probe["choices"][0]["message"])
                                    _pcalls = _pm.get("tool_calls") or []
                                    if not _pcalls:
                                        break                      # 无工具调用 ⇒ 收尾
                                    _repair_msgs = list(_repair_msgs) + [_pm]
                                    _got_ok = False
                                    for _tc in _pcalls:
                                        _fn = _tc.get("function") or {}
                                        _tn = _fn.get("name", "")
                                        try:
                                            _ta = json.loads(_fn.get("arguments") or "{}")
                                        except Exception:
                                            _ta = {}
                                        yield {"type": "tool", "status": "run", "name": _tn,
                                               "arguments": _ta, "call_id": _tc.get("id", ""),
                                               "round": _rnd + 1, "phase": "repair",
                                               "agent": _ctx_agent, "skill": _ctx_skill, "skill_guide": _ctx_skill_guide,
                                               "depth": 2 if _ctx_skill else 1, "mcp": _mcp_of(_tn)}
                                        _res = _lg.call(self._exec_tool_call, _tn, _ta)
                                        if _res.get("ok"):
                                            _got_ok = True
                                        yield {"type": "tool", "status": "done", "name": _tn,
                                               "result": str(_res.get("result") or "")[:2000],
                                               "ok": bool(_res.get("ok")),
                                               "call_id": _tc.get("id", ""),
                                               "round": _rnd + 1, "phase": "repair",
                                               "agent": _ctx_agent, "skill": _ctx_skill, "skill_guide": _ctx_skill_guide,
                                               "depth": 2 if _ctx_skill else 1, "mcp": _mcp_of(_tn)}
                                        _repair_msgs.append({
                                            "tool_call_id": _tc.get("id", ""), "role": "tool",
                                            "name": _tn,
                                            "content": json.dumps(
                                                {"ok": _res.get("ok"),
                                                 "result": _res.get("result", "")},
                                                ensure_ascii=False)})
                                    _lg.charge_failed_round(_got_ok)
                    except Exception as _re:
                        # 修复循环任何异常都**不得**让整个流式请求失败
                        try:
                            yield {"type": "reasoning",
                                   "delta": f"（收尾修复轮跳过：{type(_re).__name__}）",
                                   "round": _rnd + 1, "phase": "repair"}
                        except Exception:
                            pass
                        _repair_msgs = None
                    if _repair_msgs:
                        _fin_msgs = _lproto.finalize_messages(_repair_msgs,
                                                               extra_context=_extra,
                                                               write_ops=_write_ops)
                    chunks = llm_client.chat(_fin_msgs, provider_id=effective_provider, stream=True,
                                            _intent=CHAT_TASK_ANSWER, _model_params=_agent_mp)
                    for chunk in chunks:
                        for delta in self._extract_stream_deltas(chunk):
                            # V2.5：工具轮后的最终生成同样透传思考（原分支只取 content，丢思考内容）
                            if delta.get("reasoning"):
                                exec_reasoning.append(delta["reasoning"])
                                yield {"type": "reasoning", "delta": delta["reasoning"],
                                       "round": _rnd + 1, "phase": "llm"}
                            if delta.get("content"):
                                llm_content += delta["content"]
                                _streamed_acc[0] += delta["content"]
                                yield {"type": "token", "delta": delta["content"]}
                # ★★★ 2026-10-27（真机 E2E 实测，conv 9698）：**已成功写操作的事实注入**。
                #   现象：`create_model_elements` 回执 `status=SUCCEEDED`（平台侧直连回读证实
                #   新包确实建成、total 1→2），但模型最终回复断言「**尚未写入平台**……
                #   因轮次用尽，写操作没有执行」——**与事实相反**。
                #   机制：ReAct 已累积 11 轮、messages 极长 ⇒ 模型在收尾时**看漏**了那条回执；
                #   而收尾提示（`finalize_messages`）只在 `lacks_deliverable` 为真时才走，
                #   本次模型**产出了长回复** ⇒ 收尾提示**根本没触发** ⇒ 无任何机制纠正它。
                #   ⇒ 修法：**在最终生成之前**把已成功写操作作为一条 user 消息追加进 messages
                #      （不依赖收尾分支 ⇒ 两条路径都覆盖）。
                #   ⚠️ 只在**确有成功写操作**时追加 ⇒ 无写操作的场景**逐字节不变**（零回归面）。
                #   ⚠️ 这只纠正「虚构未完成」；「虚构已完成」由工具自身回执 + 技能纪律承担。
                _wdigest = ""
                try:
                    _wdigest = _lproto.write_ops_digest(_write_ops)
                except Exception:
                    _wdigest = ""
                if _wdigest:
                    messages = list(messages) + [
                        {"role": "user", "content": _wdigest}]
                    try:
                        _w_delta = ("（已成功执行的写操作已记入上下文）"
                                    + "、".join(str(o.get("name") or "") for o in _write_ops))
                        exec_notices.append(({"kind": "progress", "text": _w_delta}))
                        yield {"type": "progress", "delta": _w_delta, "kind": "progress",
                               "round": _rnd + 1, "phase": "plan"}
                    except Exception:
                        pass
                # llm_client.chat(stream=True) 返回生成器；FORCE_MOCK 下 MockLLM 也走 _stream
                if not tool_injected:
                    chunks = llm_client.chat(messages, provider_id=effective_provider, stream=True,
                                            _intent=CHAT_TASK_ANSWER, _model_params=_agent_mp)
                    # ★★ 2026-10-27（用户反馈「中途执行失败后之前输出的内容没有任何展示」）
                    #   ——**断点保护的真实缺口就在这里**，必须逐字看完本注释再改。
                    #
                    #   旧实现：
                    #       full = []
                    #       for chunk in chunks:
                    #           ... full.append(delta["content"])
                    #               yield {"type":"token", "delta": ...}   ← 已经发给用户了
                    #       llm_content = "".join(full)                    ← **循环结束后**才赋值
                    #   ⇒ 流**中途**抛异常（Provider 断流 / 网关 reset / 解析异常）时：
                    #       · 用户屏幕上已有 N 个 token（真实可见）；
                    #       · 但 `llm_content` 仍是 ""；
                    #       · except 分支算出的 `_partial` 因此为空；
                    #       · `_persist_partial_stream` 的 `len(text) < 4` 直接跳过 ⇒ **库里 0 条**
                    #     ⇒ 刷新/切回会话= 一个字都不剩。真库实证（conv 9629 15:34:39「写入工程」）：
                    #       `llm_usage_stats` 有 4 次调用（末次 22,707 prompt / 929 completion，
                    #       内容确实生成过），而 `messages` **0 条 assistant**、
                    #       `orch_stream_events` **0 条** —— 用户看到的东西全部蒸发。
                    #
                    #   为什么另一条分支（工具轮后的生成）没这个毛病：它写的是
                    #       `llm_content += delta["content"]`（**增量赋值**，异常前已累积）。
                    #   ⇒ 两条分支累积方式不一致，本身就是缺陷。现统一为增量累积。
                    #
                    #   额外引入 `_streamed_acc`：**只增不减**地记录"本轮真的发给过用户的正文字符"。
                    #   为什么不直接用 llm_content：续跑（auto-continue）每轮开头会把
                    #   `llm_content = ""` 复位，而用户此前**已经看到过**上一轮的内容；
                    #   失败时若只看 llm_content，那些内容照样会丢（尤其是"第 2 轮失败"这种形态）。
                    #   `_streamed_acc` 不复位、只做失败兜底，与正常落库的 `_full_content` 互不干扰。
                    for chunk in chunks:
                        for delta in self._extract_stream_deltas(chunk):
                            # 思考过程（reasoning_content）与正文（content）分流推送
                            if delta.get("reasoning"):
                                exec_reasoning.append(delta["reasoning"])
                                yield {"type": "reasoning", "delta": delta["reasoning"],
                                       "round": _rnd + 1, "phase": "llm"}
                            if delta.get("content"):
                                llm_content += delta["content"]
                                _streamed_acc[0] += delta["content"]
                                yield {"type": "token", "delta": delta["content"]}
                st = getattr(llm_client, "stats", {})
                if _cache_answer:
                    # 缓存命中：**不谎报**成真实 provider 调用（含 0 延迟、0 token）
                    llm_info = {
                        "provider": "semantic-cache",
                        "model": "-",
                        "used_mock": False,
                        "latency_ms": 0,
                        "tokens": {"prompt": 0, "completion": 0},
                        "cache_hit": True,
                    }
                else:
                    llm_info = {
                        "provider": st.get("last_provider", "未配置"),
                        "model": "-",
                        "used_mock": bool(st.get("last_used_mock", True)),
                        "latency_ms": st.get("last_latency_ms", 0),
                        # V2.6：token 统计透传（前端执行收口条展示）
                        "tokens": {"prompt": st.get("last_prompt_tokens", 0),
                                   "completion": st.get("last_completion_tokens", 0)},
                    }
                # 2026-09-20：正文无代码时用工具层缓存补回，并**增量补吐**（补回内容是事后拼接的，
                # 不补吐则前端只看到结论、代码要等 done 重渲染才出现）。
                _pre_sysml_len = len(llm_content)
                llm_content = self._ensure_sysml_from_tools(llm_content)
                if len(llm_content) > _pre_sysml_len:
                    for _chunk in iter_stream_chunks(llm_content[_pre_sysml_len:]):
                        yield {"type": "token", "delta": _chunk}
                # ★ P1-1（2026-10-26）：**纯问答写入语义缓存**（与 execute.py:790 同口径）。
                #   此前 stream **从不写缓存** ⇒ 即便开了开关，主对话也永远建不起缓存。
                #   闸门与读取侧一致，另加两条：
                #     · `not exec_tools` —— 本轮真调过工具 ⇒ 答案含**实时数据**，
                #       不能当"可复用结论"缓存（否则下次返回过期事实，比慢更糟）。
                #     · `not _cache_answer` —— 本身来自缓存的不回写（否则 hit_count /
                #       时间戳被反复刷新，LRU 淘汰失真）。
                #   ⚠️ 位置在 `_ensure_sysml_from_tools` **之后**：缓存必须与用户最终看到的
                #     正文逐字节一致，否则命中时少一段代码。
                if (not _cache_answer and llm_content
                        and intent in ("chat", "knowledge_qa")
                        and not att_blocks and not _clarify_req
                        and not exec_tools
                        and not dry_run):
                    try:
                        from core import config as _cfg_scw
                        if _cfg_scw.as_bool("semantic_cache", "enabled", False):
                            from adapters.semantic_cache import SemanticCache, cache_scope
                            from database import get_db
                            _ccw = get_db()
                            try:
                                # 2026-11-29 OCR 审查（medium/安全）：写入带用户作用域
                                SemanticCache.put(_ccw, user_input, llm_content,
                                                  scope=cache_scope(user))
                            finally:
                                _ccw.close()
                    except Exception:
                        pass      # 缓存写入失败绝不能影响已生成的回答
                # ★ 2026-10-17（米爸「harness 持续工作」）：完成度评估 + 续跑决策。
                #   触发门三重（全满足才评估）：① 配置开且非 dry_run；② 本轮**实际调用过工具**
                #   （exec_tools 非空——纯问答轮没有「剩余步骤」可言，且省评估器成本）；
                #   ③ 续跑次数未满。评估器本身绝不抛异常（_evaluate_completion 内部吞），
                #   判据解析失败 ⇒ verdict=None ⇒ decide 返不续跑（fail-safe 向停）。
                # ★ 2026-10-22（米爸反馈3「不要遇到点问题就终止」）：
                #   闸② 补一个**续跑意图**例外 —— 用户明确说「继续/接着/go on」时，
                #   "要不要继续"恰恰是唯一值得评估的问题，却因这一轮没调工具而被整条跳过
                #   （实测会话 9587：4777「继续」→ 4778 只走了 chat_probe，
                #     llm_usage_stats 里**没有任何 CHAT_TASK_EVAL 调用** ⇒ 续跑机制等于没启动）。
                #   ⇒ 续跑意图轮强制评估一次（成本：+1 次小调用），其余纯问答轮维持原样不评估。
                _cont_input = False
                try:
                    _cont_input = bool(self._is_continuation_input(user_input))
                except Exception:
                    _cont_input = False
                # ★ 2026-11-19：产生时留痕（与 execute.py 同一函数、同一语义）。
                #   ⚠️ 在 harness 闸改写 llm_content 之前记录，保住模型这一轮的交付原文。
                try:
                    from core.attempt_trace import record as _at_rec, kind_of as _at_kind
                    _ac_attempts = _at_rec(
                        _ac_attempts, llm_content, index=len(_ac_attempts),
                        kind=_at_kind(len(_ac_attempts),
                                      continuation_signal=bool(_cont_input),
                                      harness_retry=bool(_auto_continues)))
                except Exception as _ate:
                    import logging as _atl
                    _atl.getLogger("mbse.attempt_trace").warning(
                        "流式 attempt 留痕失败（不影响交付）：%s", str(_ate)[:160])
                # ★ 2026-11-19 P1-1：emit 轻量 attempt 事件，供 checkpoint 累加器留存。
                #   只带 index/kind/chars（**不传正文**）—— 正文已在 `_ac_attempts` 里，
                #   checkpoint 恢复时由 `_partial_exec_card` 从 locals 取全文；这里传正文
                #   会让每个 SSE 帧膨胀 2 万字，是纯粹的带宽浪费。前端 handleSSE 无
                #   对应分支 ⇒ 静默忽略（既有兼容策略），不影响直播渲染。
                if _ac_attempts:
                    try:
                        yield {"type": "attempt", "index": len(_ac_attempts) - 1,
                               "kind": _ac_attempts[-1].get("kind"),
                               "chars": _ac_attempts[-1].get("chars", 0)}
                    except Exception:
                        pass
                # ★★ 2026-10-27（用户两问）：「为啥不自己跑完」+「要澄清为啥不弹卡片」
                #
                #   实测现场（conv 9629，用户「继续写入工程」）：该轮 `tool_call_logs`
                #   **零条 tool**（模型只写了一大段说明就收尾），而
                #   `_is_continuation_input("继续写入工程")` = **False**（它要求整句是裸续作短语）
                #   ⇒ 旧闸门 `(exec_tools or _cont_input)` **两个都不满足** ⇒ 评估器没跑
                #   ⇒ 模型那句"下一轮我先用名称检索「测试D」"没人执行，用户只能自己再发一句。
                #
                #   ⇒ 补两个**更宽**的触发信号（都只用于"要不要评估"，不改主路径行为）：
                #     · `_cont_cue`：用户这轮在说"接着干"（继续/接着/往下/按上面…开头即可）；
                #     · `_awaiting`：**答复以征求许可/等拍板结束** —— 这是最该评估的一类：
                #       任务明明没做完，只是模型停下来问了一句。旧闸门把它整类排除了。
                #   为什么要包含"没调工具"的轮次：本仓旧注释的前提是"纯问答轮没有剩余步骤"，
                #   但实测最常见的失败恰恰是「模型把剩余步骤写进了正文、却没执行」。
                try:
                    _cont_cue = bool(_ac.has_continue_cue(user_input))
                except Exception:
                    _cont_cue = False
                _awaiting = False
                try:
                    _awaiting = bool(llm_content) and bool(_ac.looks_awaiting_permission(llm_content))
                except Exception:
                    _awaiting = False
                if (_ac_cfg["enabled"] and not dry_run
                        and (exec_tools or _cont_input or _cont_cue or _awaiting)
                        and _auto_continues < _ac_cfg["max"]):
                    # 本轮产出并进全量（落库/done/前端历史用全量；评估器只看本轮+工具史）
                    if llm_content:
                        # ★ 2026-10-28（conv 9736 实证）：**去重式合并**，不再无脑累加。
                        #   真机：一条消息 37,620 字符、7 个代码块 md5 全同 —— 用户报
                        #   「生成代码中还是存在多份相同的内容」。同一任务的续跑轮
                        #   模型每轮都重写完整报告，逐轮追加就堆成 7 份。
                        _full_content = _ac.merge_round_content(
                            _full_content, llm_content,
                            kind=(_ac_attempts[-1].get('kind') if _ac_attempts else None))
                    _verdict = self._evaluate_completion(
                        user_input=user_input, exec_tools=exec_tools, answer=llm_content,
                        provider_id=effective_provider, agent_name=agent_def.name,
                        model_params=_agent_mp, guard=_lg)
                    # ★ 2026-10-27：评估器判「必须用户拍板」⇒ **直接变成澄清卡片**。
                    #   这就是「需要澄清为啥不弹卡片、非要终止后让我另起一轮」的机制答案：
                    #   以前只有"模型主动调用 ask_user 工具"才弹卡，而模型习惯把问题写在正文里
                    #   （提示词写了"不要用纯文本请确认"，实测遵循率不稳）。
                    #   现在由**评估器**兜住：它读到"先删掉再重来，还是留着？"这类问题，
                    #   给出 needs_user + question + options ⇒ 这里复用 ask_user 的收口
                    #   （落 pending_clarify + 发 clarify_ask 卡），用户在卡片上点一下就续跑。
                    # ★ P1-2（2026-10-28）`has_default` ⇒ **不转卡**，转"按默认推进"。
                    #   区分两种 needs_user：
                    #     · user_only  —— 信息只有用户有（问就一定做错）⇒ 转卡（现状）
                    #     · has_default—— 有合理默认值 ⇒ 按默认推进 + 答复里标注假设
                    #   实测背景：6/89 次评估落在 needs_user，全转卡 ⇒ 用户感知"停"；
                    #   其中一部分（如"两个口径"）任选一个都能推进。
                    #   ⚠️ 必须在 clarify_from_verdict **之前**转换 ——
                    #      clarify_from_verdict 对 has_default 返回 None，若不先转，
                    #      这条结论会被完全丢弃（既不打回卡也不续跑 = 静默结束）。
                    # ★ 2026-10-28（conv 9732 实测）：**待办未做完时，先别问人**。
                    #   真机现象：评估器给出 needs_user（"是否按当前方案校验后写入"），
                    #   系统立刻打回澄清卡片 ⇒ 用户被问一次，而**只读的校验一步都没做**。
                    #   违反用户原话「完成校验后写入，写入前确认」：确认是写入门，
                    #   不该把校验也挡在门外。
                    #   ⚠️ 判定一律走 `_ac.defer_clarify`（纯函数，**唯一实现**）——
                    #     本处只接收结果，不自己写"怎么覆盖 verdict"的分支
                    #     （否则又成了"同一语义两处各写一份"，本仓已被门禁判红过一次）。
                    #   ⚠️ 顺序（2026-10-28 修）：**先过待办闸，再判要不要问人**。
                    #     待办闸是评估器结论的上位约束，"done 与否"必须先定；
                    #     此前待办闸排在澄清块之后 ⇒ 本处引用未赋值的 `_tg` ⇒
                    #     真机 conv 9734 抛 `cannot access local variable '_tg'`、
                    #     整轮流中断（连评估环节都没跑到）。
                    _verdict, _tg = self._apply_todo_gate(_verdict, conversation_id)
                    if not _tg.get("fallback"):
                        try:
                            yield {"type": "stage", "name": "待办验收闸",
                                   "status": "done",
                                   "detail": _tg.get("reason") or ""}
                        except Exception:
                            pass
                    _verdict, _defer_note, _clarify_defer_n, _clarify_defer_rem = \
                        _ac.defer_clarify(_verdict, _tg,
                                          n=_clarify_defer_n,
                                          last_rem=_clarify_defer_rem)
                    if _defer_note:
                        try:
                            yield {"type": "stage", "name": _ac.AUTO_EVAL_STAGE,
                                   "status": "done", "detail": _defer_note}
                        except Exception:
                            pass
                    try:
                        _dp = _ac.default_progress_verdict(_verdict)
                    except Exception:
                        _dp = None
                    if _dp:
                        _verdict = _dp
                        try:
                            yield {"type": "stage", "name": _ac.AUTO_EVAL_STAGE,
                                   "status": "done",
                                   "detail": "该问题有合理默认值 —— 按默认推进，"
                                             "并在答复中标注假设（不打断你）"}
                        except Exception:
                            pass
                    try:
                        _cq = _ac.clarify_from_verdict(_verdict)
                    except Exception:
                        _cq = None
                    if _cq:
                        try:
                            yield {"type": "stage", "name": _ac.AUTO_EVAL_STAGE,
                                   "status": "done",
                                   "detail": "需要用户拍板后才能继续 —— 已转为澄清卡片"}
                        except Exception:
                            pass
                        # ⚠️ 不能用 `break` 交给下方 `if _clarify_req:`：那块在
                        #   **最终生成之前**（4822 行），而本处是生成之后 ⇒ break 会跳过它、
                        #   直接进 persist，卡片永远发不出去（本轮实测踩到的位置陷阱）。
                        #   故这里直接复用同一收口方法（生成器），发完 done 即 return。
                        yield from self._clarify_finish_events(
                            conversation_id, user_input, intent, branch, attachments,
                            forced_intent, skill_name, team, _cq,
                            source="auto_continue",
                            title="❓ AI 需要你在两个方案间拍板（评估器判定）",
                            content=(llm_content or ""),
                            exec_card=_interim_exec_card())
                        return
                    _deadline_left = (_ac_deadline - time.time()) if _ac_deadline else None
                    # ★ P1-1（2026-10-28）预算降级阈值（配置化，默认 0.7）+ 硬停线（0.95）。
                    #   ★ 2026-10-28 二次修正（conv 9730 实证）：到 degrade 阈值**不再停**，
                    #   而是「收紧续跑」—— 只做剩余关键步骤；只有到硬停线或真耗尽才停。
                    #   原语义在 86% 就停，而当时还剩 14% ≈ 2~3 轮，任务差一步没做完。
                    try:
                        from core import config as _cfg_dr
                        _degrade_ratio = float(_cfg_dr.get(
                            "agent", "budget_degrade_ratio", 0.7) or 0.0)
                        _hard_stop_ratio = float(_cfg_dr.get(
                            "agent", "budget_hard_stop_ratio", 0.95) or 0.0)
                    except Exception:
                        _degrade_ratio = 0.0
                        _hard_stop_ratio = 0.0
                    # ★ P0-1（2026-10-28）验收驱动：待办闸是评估器的**上位约束**。
                    #   语义（fallback / done / next_step 怎么算）**只在 autopilot
                    #   的 _apply_todo_gate 写一份** —— 两处同构接线共用它，
                    #   绝不各写一份（各写一份必然错位）。
                    #   fallback（无待办 / 开关关）⇒ 原样沿用评估器结论
                    #     （逐字节兼容 D-3，不影响 98.4% 只读问答）。
                    #   实测依据：msg 3985「建议下一步执行校验」被评估器判 done=true，
                    #   且只改提示词纠正不了（1/2）⇒ 必须有客观清单可查。
                    #   ⚠️ 2026-10-28：待办闸已**前移**到澄清转换之前（见上方同段注释）——
                    #     那里已应用过一次，此处**不得再应用一遍**（重复应用会把
                    #     澄清延后已经算好的 next_step 又覆盖回原值，语义互相打架）。
                    #     下方 `_cont/_why` 直接用前面那份 `_verdict` / `_tg`。
                    # ★ 2026-10-28（conv 9732）：**待办未做完时先别问人**已在前方处理。
                    _cont, _why = _ac.decide(
                        _verdict, used=_auto_continues, max_used=_ac_cfg["max"],
                        seen_steps=_ac_seen_steps, deadline_left_s=_deadline_left,
                        budget_left=_lg.budget_left(),
                        budget_ratio=_lg.budget_ratio(),
                        degrade_ratio=_degrade_ratio,
                        hard_stop_ratio=_hard_stop_ratio,
                        # ★ 2026-11-15 正文级空转闸（判据在 auto_continue 一份）
                        content_prev=_ac_prev_content, content_cur=llm_content)
                    # ★ P1-1（2026-10-28）降级收尾：把「待续清单」**写进答复**。
                    #   为什么必须写：budget 闸本来就会停，但停得"无声" ⇒
                    #   用户看到的是"突然断了"（实测 11/89 次）。
                    #   写清单后变成"分段推进"，用户知道还差什么、怎么继续。
                    #   ⚠️ 2026-10-28 二次修正（conv 9730 实证）：**必须同时写进
                    #      `_full_content`** —— 本轮末尾有 `if _full_content: llm_content =
                    #      _full_content`，只往 `llm_content` 追加会被静默覆盖掉。
                    #      那次真机：清单确实生成了，用户一个字也没看到（含"回复继续"指引）。
                    if (not _cont) and ("降级收尾" in str(_why)):
                        try:
                            _rem = (_verdict or {}).get("remaining") or []
                            _nt = _ac.build_degrade_notice(
                                _rem, _lg.budget_ratio(), _hard_stop_ratio or _degrade_ratio)
                            if _nt:
                                llm_content = ((llm_content + _nt) if llm_content else _nt)
                                # 告知类文本（待续清单）**必须追加**，不能走产物去重
                                # （它不是"同一份产物的重述"，合并会被判成重复而吞掉）
                                _full_content = ((_full_content + _nt)
                                                 if _full_content else _nt)
                        except Exception:
                            pass
                    # 评估发生过就透传（无论结论）——用户看得到「为什么停 / 为什么继续」
                    try:
                        yield {"type": "stage", "name": _ac.AUTO_EVAL_STAGE,
                               "status": "done", "detail": _why}
                    except Exception:
                        pass
                    if _cont:
                        _auto_continues += 1
                        _ac_seen_steps.append(str(_verdict.get("next_step") or ""))
                        # ★ 2026-11-15：记下本轮正文，供**下一轮**的空转闸比对
                        #   （判据在 auto_continue.is_content_repeating）。
                        _ac_prev_content = llm_content or ""
                        # 续跑 = 崭新的一轮 ReAct：本轮答复 + 续跑指令并进 messages。
                        # ⚠️ assistant 消息必须带 content（部分 provider 拒绝空 content）。
                        messages.append({"role": "assistant", "content": llm_content})
                        _next_instr = _ac.continuation_prompt(
                            user_input, _verdict, _auto_continues)
                        # ★ 2026-10-28：预算吃紧时**追加收紧指令**（"收紧续跑"）。
                        #   只说"继续"会让模型又去开新检索 ⇒ 一轮就把最后额度烧完；
                        #   必须明确"只做剩余关键步骤、禁止新开查询"。
                        if "收紧续跑" in str(_why):
                            _next_instr += (
                                "\n\n【预算吃紧】token 预算已用 %.0f%%，"
                                "只做上面这一步（以及它的直接后继），"
                                "**不要再新开工程检索/包树遍历/大范围查询**；"
                                "若该步需要用户确认，就把确认点讲清楚并停下。"
                                % (_lg.budget_ratio() * 100))
                        messages.append({"role": "user", "content": _next_instr})
                        _ac_delta = f"（harness 持续工作）{_why}"
                        exec_notices.append(({"kind": "progress", "text": _ac_delta}))
                        # ★ type=progress（#10 拆型：系统提示独立事件类型，不再混入 reasoning）
                        #   + kind=progress（B2-10 兼容层：老消费方按 kind 分流仍生效）。
                        #   这是**系统进度提示**不是模型 CoT，必须走 procAddSystemNotice
                        #   通道，不能混进"AI 思考"框。
                        yield {"type": "progress", "delta": _ac_delta, "kind": "progress",
                               "round": _auto_continues, "phase": "autopilot"}
                        try:
                            yield {"type": "stage", "name": _ac.AUTO_CONTINUE_STAGE,
                                   "status": "done",
                                   "detail": f"第 {_auto_continues}/{_ac_cfg['max']} 次："
                                             f"{str(_verdict.get('next_step') or '')[:80]}"}
                        except Exception:
                            pass
                        continue   # ← 外层循环顶：状态复位后开启下一轮 ReAct
                # ★ P0-2（2026-10-28）harness 级强制闸：**最终生成之后、persist 之前**。
                #   对齐官方 Stop hook："the turn doesn't end until the typecheck passes"
                #   —— 由 harness 执行，**不依赖模型配合**。
                #
                #   ⚠️ 位置很关键（第一版插错了，py_compile 直接报
                #      "'continue' not properly in loop"）：
                #      本闸必须在 `break` **之前**（即仍在 while@4533 体内）——
                #      break 之后就已经跳出循环，continue 会变成语法错误。
                #      而 break 之前 = 尚未收口 = 正是"拦住不让结束"的时机。
                #
                #   语义（唯一一份，IO 在 autopilot._harness_gate）：
                #     ① 有未通过验收的待办 ⇒ **不结束本轮**，把失败明细回灌、继续 ReAct
                #     ② 连续阻断达上限（默认 8）⇒ 强制放行，且**如实告知「未完成」**
                #     ③ 无待办 / 开关关 ⇒ 完全不介入（逐字节兼容 D-3）
                try:
                    _hgate = self._harness_gate(conversation_id, _harness_blocks,
                                             prev_remaining=_harness_prev_rem,
                                             stall_streak=_harness_stall)
                except Exception:
                    _hgate = {"block": False, "feedback": "", "force_release": False,
                              "notice": "", "remaining": [], "blocks_used": _harness_blocks,
                              "reason": "harness 闸异常 ⇒ 不介入", "failures": []}
                if _hgate.get("block"):
                    _harness_blocks = int(_hgate.get("blocks_used") or 0)
                    _harness_prev_rem = list(_hgate.get("remaining") or [])
                    _harness_stall = int(_hgate.get("stall_streak") or 0)
                    # 本轮产出并进全量（被拦下的这轮内容也要保留）
                    if llm_content:
                        _full_content = _ac.merge_round_content(
                            _full_content, llm_content,
                            kind=(_ac_attempts[-1].get('kind') if _ac_attempts else None))
                    try:
                        yield {"type": "stage", "name": "验收未通过 · 继续工作",
                               "status": "done",
                               "detail": _hgate.get("reason") or ""}
                    except Exception:
                        pass
                    # 回灌失败明细 ⇒ 驱动下一轮 ReAct（相当于官方 Stop hook 的 exit code 2）
                    messages.append({"role": "assistant", "content": llm_content})
                    messages.append({"role": "user", "content": _hgate.get("feedback") or ""})
                    try:
                        yield {"type": "progress",
                               "delta": "（harness 验收闸）%s" % (_hgate.get("reason") or ""),
                               "kind": "progress", "round": _harness_blocks,
                               "phase": "harness"}
                    except Exception:
                        pass
                    continue   # ← 回外层循环顶：状态复位后开启下一轮 ReAct
                if _hgate.get("force_release"):
                    # ★ 强制放行：**必须如实告知「未完成」**，不得伪装成完成
                    _harness_blocks = int(_hgate.get("blocks_used") or 0)
                    _notice = _hgate.get("notice") or ""
                    if _notice:
                        # ⚠️ 2026-10-28：与降级清单同源的坑 —— 只写 `llm_content`
                        #   会被下面的 `llm_content = _full_content` 覆盖掉。
                        #   凡"收尾告知"必须两处都写（用户可见的那一份才是有效的那一份）。
                        llm_content = ((llm_content + "\n\n" + _notice)
                                       if llm_content else _notice)
                        _full_content = ((_full_content + "\n\n" + _notice)
                                         if _full_content else _notice)
                    try:
                        yield {"type": "stage", "name": "验收闸强制放行",
                               "status": "done",
                               "detail": _hgate.get("reason") or ""}
                    except Exception:
                        pass
                break               # ← 外层循环出口：收口（落库/done 只走一次）
            # 落库/done 用跨轮全量产出（续跑轮内容已在评估点并进 _full_content）
            if _full_content:
                llm_content = _full_content
            # ★ 2026-10-27（会话 9629 msg 4892 实测）：**工具调用标记泄漏清洗**。
            #   那一轮正文末尾出现 `<｜｜DSML｜｜ invoke name="export_sysml_v2">` +
            #   一串参数残骸（`STATUS` / `2114956963811217410` / `1` / `100`）。
            #   成因：模型把工具调用写成了正文，协议层没解析到 tool_calls ⇒
            #   ① 那些调用**根本没执行**（随后模型自述"工具额度已用尽"）；
            #   ② 机器标记原样呈现给用户。
            #   这里从不漏给用户看；同时留痕，便于统计"模型不走标准 tool_calls"的比例。
            try:
                from agent.utils import strip_leaked_tool_markup as _slm
                llm_content, _leak_n = _slm(llm_content)
                if _leak_n:
                    self._leaked_tool_markup = _leak_n
                    try:
                        yield {"type": "stage", "name": "协议自愈",
                               "status": "done",
                               "detail": "清理了 %d 处泄漏的工具调用标记（未被执行）" % _leak_n}
                    except Exception:
                        pass
            except Exception:
                pass
            # SysML v2 视图联动：LLM 输出含 SysML 代码 → 解析并投影各视图 ViewModel（会话内即时预览，不落库）
            sysml_views = self._gen_sysml_views(llm_content, intent, user_input)
            # ★ 2026-11-18（米爸「知道每个环节做什么、输出什么」）：done 事件补产出概览。
            #   此前此处**不带 detail** ⇒ 前端折叠态头部只剩「✓ 完成」，用户看不到产出。
            #   口径：正文长度 / SysML 代码块数 / 投影视图数 / 校验判据（三路计数来自 checker）。
            yield {"type": "stage", "name": _gen_stage_name(intent, agent_def), "status": "done",
                   "detail": _gen_stage_detail(llm_content, sysml_views)}
            # 子智能体执行完成（携带 intent/hil_level，供前端状态面板一致展示）
            yield {"type": "agent", "status": "done", "name": agent_def.name,
                   "display_name": agent_def.name, "intent": intent, "hil_level": hil_level}

            # ★★ 2026-11-20（用户：AI 输出有询问确认的描述却没出澄清卡，屡次出现）：
            #   模型只在**正文**里写"请你确认"，不调 `ask_user` ⇒ 界面无卡、用户无处作答。
            #   这里在正文定稿后补一次探测：命中即发卡 + 落 pending，但**正文照常保留**
            #   （与"先澄清后执行"不同：这一轮已经产出，用户要的是"看到东西并决定下一步"）。
            #   `_prose_confirm_q` 同时让 done 带上 msg_type='clarify'，前端 finishStream
            #   会用 r.content 重建消息再插卡 —— 正文与卡片并存。
            _prose_confirm_q = None
            try:
                if not dry_run:
                    _prose_confirm_q = detect_prose_confirm(llm_content, has_card=False)
            except Exception:
                _prose_confirm_q = None
            if _prose_confirm_q:
                try:
                    # ⚠️ content **不能传正文**：正文随后会由阶段 4 正常落库，
                    #   这里再写一份会出现两条消息、正文重复。这里只落"待确认"这一事实。
                    _pmid2 = self._persist_clarify(
                        conversation_id, user_input, intent, branch, attachments,
                        forced_intent, skill_name, team, [_prose_confirm_q],
                        content="⏸ 正文里提出了确认请求，已生成确认卡：%s"
                                % str(_prose_confirm_q.get("question") or "")[:160]) or 0
                except Exception:
                    _pmid2 = 0
                yield {"type": "clarify_ask", "questions": [_prose_confirm_q],
                       "intent": intent, "title": "❓ 需要你确认后继续",
                       "message": str(user_input)[:200], "source": "prose_confirm"}
                yield {"type": "progress", "kind": "progress",
                       "delta": "（澄清自动成卡）正文里有「请你确认」式的询问，"
                                "已为你生成确认卡——回答后我会按你的选择继续。"}

            # ── 阶段 4：落库（dry_run=True 时跳过，供编排子任务流式执行不落库）──
            yield {"type": "stage", "name": "写入会话", "status": "run"}
            msg_id = 0
            if not dry_run:
                # P0-3：主会话产出记忆沉淀（LLM 提炼 or 规则降级，每会话限 2 次）
                # ★ 2026-11-27（用户要求）：**存了什么必须让用户看见**。
                #   此前这一路完全静默 —— 用户既不知道平台记住了什么，也不知道"这次为什么没记"。
                #   走 `progress` 事件走的是 `procAddSystemNotice`：与 AI 思考流**分开**显示，
                #   不会被误读成模型在自言自语（B2-10 已经把这两类拆开了，这里复用那条通道）。
                _mem_info = self._deposit_session_memory(user_input, llm_content, intent)
                if _mem_info and _mem_info.get("notice"):
                    yield {"type": "progress", "kind": "progress",
                           "delta": _mem_info["notice"],
                           "source": "memory_deposit",
                           "memory": {k: _mem_info.get(k) for k in
                                      ("action", "id", "mem_type", "mem_topic")}}
                # P0-5：技能使用反馈采集（主会话直行路径）
                self._record_skill_feedback(conversation_id=_sess_conv, intent=intent, output_content=llm_content)
                # RETRIEVE_COUNT_RECONCILE_V1 计数回填：初始检索未触发(should_retrieve=False)时，
                #   retrieval 顶层计数恒 0，但 ReAct 工具检索命中的片段会进引用登记簿，
                #   citations 因此非空 —— 造成「citations 有值、graph_count=0」的自相矛盾
                #   （实测 conv 999999929：citations=8 / graph=0 / vector=0 / source=none）。
                #   这里以登记簿为准回填，使 card 计数与 citations 单一真源对齐。
                try:
                    _reg_now = getattr(self, "_citation_registry", None) or []
                    if _reg_now and not (int(retrieval.get("graph_count") or 0)
                                         + int(retrieval.get("vector_count") or 0)):
                        _n_cit = len([e for e in _reg_now if isinstance(e, dict) and e.get("chunk")])
                        if _n_cit > 0:
                            retrieval["graph_count"] = _n_cit
                            retrieval["source"] = "tool_retrieve"
                except Exception:
                    pass  # 计数回填失败不影响正文落库（观测字段，非交付内容）
                card_obj = {
                    "intent": intent,
                    "agent": agent_def.name,
                    "hil_level": hil_level,
                    "kb_tags": kb_tags,
                    "skill_hits": self._last_skill_hits,
                    "slots": slots,
                    "source": retrieval["source"],
                    "confidence": retrieval["confidence"],
                    # ★ 2026-10-29：**意图置信度与检索置信度分列**。
                    #   实测 conv 9751：confidence(检索)=0.00，而意图识别实际是 0.80
                    #   （intent_samples.hit_conf 实证）。前端原先把 confidence 渲染在
                    #   「意图：xxx」旁边，界面显示「意图：knowledge_qa … 置信度 0.00」，
                    #   与事实相反；排查时我自己也误读过一次。
                    #   单独立字段 ⇒ 前端可分别标注用途，两个数不再混淆。
                    #   ⚠️ 用 getattr 兜底而非直接引用 `_intent_meta`：该变量在 3955 行
                    #     定义于外层分支，若未来某条早退路径先到此处，直接引用会 NameError
                    #     把整轮作答打挂（本仓"前向引用潜伏"有前例）。
                    "intent_confidence": (getattr(self.router, "_last_meta", None) or {}).get("confidence"),
                    "intent_route": (getattr(self.router, "_last_meta", None) or {}).get("route"),
                    "graph_count": retrieval["graph_count"],
                    "vector_count": retrieval["vector_count"],
                    "used_mock": llm_info["used_mock"],
                    "provider": llm_info["provider"],
                    "citations": citations_for_card(self, retrieval),  # 问答可解释性：[n] 引用来源
                    # V2.4 会话内执行过程持久化（前端历史消息按序还原思考/子智能体/工具调用）
                    "exec": {
                        # 2026-10-27（截断清单 P2-D1）：4000 → 8000。exec.reasoning 是历史消息
                        #   还原"当时怎么想的"的唯一载体，4000 处腰斩后回看只剩开头。
                        "reasoning": "".join(exec_reasoning)[:8000] or None,
                        # ★ 2026-10-28：系统进度提示单独落库（带 kind），
                        #   前端据此**收编到对应执行环节**，而不是堆成一个
                        #   统一的「💭 思考过程」大块（用户明确反馈过这点）。
                        #   与 reasoning 分开存 = 心智链与系统告知不混。
                        "notices": (exec_notices[:60] or None),
                        "agent": agent_def.name,
                        "tools": exec_tools,
                        # ★ 2026-10-27：意图理解摘要随消息持久化 —— 刷新后历史还原路径
                        #   （06-cards.procBlocksHtml）据此重建「我理解你要的…」那一行。
                        #   不存的话：刷新前看得到、刷新后消失，同一份数据两套呈现
                        #   （本仓已因此被反馈过多次）。
                        "brief": getattr(self, "_last_intent_brief", None) or None,
                        # ★ 2026-10-28（用户报「我明明把两个开关都开了」但跑起来当关的用）：
                        #   把**本轮真正读到的闸门值**随消息落库。
                        #   此前"开没开"只存在于配置文件里，用户无法在会话中核对 ⇒
                        #   界面下拉框看起来是"开启"（改完没点保存 / 被别的保存覆盖）
                        #   而服务端读到的是 False，双方各信一半，排障必然跑偏。
                        #   现在只要看这条卡片就知道"这一轮是按开还是按关跑的"。
                        #   ⚠️ 必须 fail-safe：这是诊断信息，取不到就给 None，
                        #   **绝不能**因为它抛异常而把整条消息的落库带崩
                        #   （本行第一版写成未定义的 `_gates_snapshot()`，
                        #     实测 conv 9728 直接 `name is not defined` ⇒
                        #     落库中断、只能走 _persist_partial_stream 兜底存正文，
                        #     卡片退化成 `[]`）。
                        "gates": _gates_safe(),
                    },
                    "sysml_views": sysml_views,
                    "submitted_by": audit_user(user) if isinstance(user, dict) else "会话发起人",
                    # ★ 2026-11-27（报告链路根因闭合）：报告结构必须在**落库前**算好并写进
                    #   card_data，否则 _archive_artifacts 的「复用 cd.sections」是死代码，
                    #   只能把无标题的一段正文重解析成单节「正文」。
                    **self._report_card_fields(intent, llm_content, user_input),
                    **self._build_rich_card(intent, retrieval, branch, user_input, provider_id),
                }
                # ★ 2026-11-20：usage + 速览随消息落库（此前只有手点「生成结论」才写，
                # 用户看到的就是"统计不见了"）。tokens 取 llm 计费口径，tool_calls 取
                # 本轮真实执行过的工具数（不再让 exec.tools 为空时显示 0）。
                # ★ 2026-11-27（统计不见根因之一）：llm_info["tokens"] 只有
                #   prompt/completion，**没有 total** —— 旧代码读 total 失败后
                #   回退 completion，只落「最后一次输出 token」，prompt 永不落卡。
                #   真机 conv=1000000255：卡片 tokens=559 而该轮 13 次调用合计 total=160765。
                _tk = llm_info.get("tokens") or {}
                try:
                    _pt = int(_tk.get("prompt") or 0)
                    _ct = int(_tk.get("completion") or 0)
                except Exception:
                    _pt, _ct = 0, 0
                _tokens_used = int(_tk.get("total") or (_pt + _ct) or 0)
                _attach_usage_summary(card_obj, llm_content, {
                    "tokens": _tokens_used,
                    "prompt_tokens": _pt,
                    "completion_tokens": _ct,
                    "elapsed_ms": int((_t_stats.time() - _stats_t0) * 1000),
                    "tool_calls": len(exec_tools or []),
                })
                card_data = json.dumps(card_obj, ensure_ascii=False)
                # ★ 2026-11-19：与 execute.py 同口径注入 attempt 留痕。
                #   单次生成时 attach 原样返回（旧数据逐字节兼容）。
                try:
                    from core.attempt_trace import attach as _at_attach
                    card_data = _at_attach(card_data, _ac_attempts)
                except Exception as _ate:
                    import logging as _atl
                    _atl.getLogger("mbse.attempt_trace").warning(
                        "流式 attempt 注入失败（卡片原样交付）：%s", str(_ate)[:160])
                with db_conn() as conn:
                    # 2026-09-29：user 消息已在 execute_stream 入口落库，此处只插 assistant（防重复）
                    cursor = conn.execute(
                        "INSERT INTO messages (conversation_id, role, content, msg_type, card_data) VALUES (?,?,?,?,?)",
                        (conversation_id, "assistant", llm_content, self._get_card_type(intent), card_data)
                    )
                    msg_id = cursor.lastrowid
                    try:
                        from core.write_log import wrote as _wlog
                        _wlog("msg_assistant_commit", msg_id=msg_id, conv_id=conversation_id,
                              chars=len(llm_content or ""), attempts=len(_ac_attempts))
                    except Exception:
                        pass
                    # ★ 2026-10-17（米爸反馈4）：工具结果取回的 SysML 文档一并归档
                    _archive_artifacts(conn, conversation_id, msg_id, card_data, llm_content, intent,
                                       tool_docs=getattr(self, "_tool_sysml_docs", None))
                    # ★ 2026-10-27：归档完成后**回填任务行的 artifact_id**，否则
                    #   `open_jobs`（判据 artifact_id=0）下一轮会把同一任务再读一遍并
                    #   生成重复产物（每轮 message_id 不同，幂等键挡不住）。
                    try:
                        from agent import async_jobs as _aj2
                        _aj2.link_archived(conn, conversation_id,
                                           getattr(self, "_tool_sysml_docs", None))
                    except Exception:
                        pass
                    self._tool_sysml_docs = []      # 已登记，防重复归档
                    self._tool_doc_pages = {}       # 分页累积状态同步清零
                    # CIA：变更影响分析记录（FR-CIA-3 每次分析结果快照落库，可追溯）
                    _archive_impact_analysis(conn, conversation_id, msg_id, card_data, user_input)
                    conn.execute(
                        "UPDATE conversations SET updated_at=CURRENT_TIMESTAMP, intent=? WHERE id=?",
                        (intent, conversation_id)
                    )
                    # Audit log
# P0-b（2026-10-03 审计差距评估）：审计写入统一走 core.audit.audit() ——
#   此前此处直插 audit_logs 只有 5 列，绕过溯源上下文（IP/UA/request_id）与哈希链，
#   且归属写死「王工」（不可信）。改由统一入口写入，与其余 200+ 条审计同一口径。
                    audit(audit_user(user), "llm_chat",
                          f"会话#{conversation_id} · 意图:{intent} · Agent:{agent_def.name} · 来源:{retrieval['source']}",
                          conn=conn)
                    # 话题打标：落库后立即打标（含刚插入的当前轮消息）
                    try:
                        self._tag_topics(conn, conversation_id)
                    except Exception:
                        pass
            # ★ 2026-11-18：补落库位置概览（干跑/子任务流式时如实说明未落库）。
            yield {"type": "stage", "name": "写入会话", "status": "done",
                   "detail": ("已写入消息 #%d" % msg_id) if msg_id else
                             ("本轮未落库（干跑 / 子任务流式）" if dry_run else "本轮未产生可落库正文")}

            # 通用报告服务：结构化 Report（SP-R 透传报告类型）
            report = None
            if intent == "report_generation":
                try:
                    from services.report_generator import report_generator as _rg
                    report = _rg.structure(user_input[:80], llm_content, report_type=report_type)
                except Exception:
                    report = None
            # P0-2 DST：回写会话级意图状态（非 dry_run 验证运行）
            if not dry_run:
                self._save_conversation_dst(conversation_id, intent, slots)
            # ★★ P0-3/P0-4（2026-11-10，需求优化）：**需求分析产出的后置处理**。
            #   为什么放在这里：正文已定稿、消息已落库、done 尚未发出 ——
            #   是"对最终产出做结构化沉淀"的唯一准确时点。
            #   为什么以前没做：真库实测 `requirement_items` 0 行，而覆盖度工具算的是
            #   2026-09-21 手工补齐的 26 条实体 ⇒ 需求分析的产出与追溯链**完全脱钩**，
            #   跑完不留资产、跨会话不可复用，质量闸也不在主链路上。
            #   纪律：这是**增值**不是前提 ⇒ 异常一律不外抛（模块内部已全包），
            #   但结果必须可见（SSE 一条 progress + done 的 data 字段 + run 观测），不静默。
            _req_pp = None
            if not dry_run and conversation_id and (llm_content or "").strip():
                try:
                    from services.requirement_postprocess import process_for_run as _req_proc
                    _req_pp = _req_proc(
                        conn, llm_content,
                        run_id=int(getattr(self, "_tool_run_ctx", 0) or 0),
                        intent=intent, conversation_id=int(conversation_id or 0),
                        project=str(getattr(self, "_req_project", "") or ""))
                except Exception as _e_pp:      # noqa: BLE001
                    _req_pp = {"ok": False, "skipped": False,
                               "reason": "%s: %s" % (type(_e_pp).__name__, str(_e_pp)[:120])}
                if isinstance(_req_pp, dict) and not _req_pp.get("skipped"):
                    if _req_pp.get("ok"):
                        yield {"type": "progress", "kind": "progress",
                               "delta": ("（需求沉淀）已条目化并入库：%d 条需求 / %d 条待澄清，"
                                         "验收标准覆盖 %d/%d（%.0f%%）"
                                         % (_req_pp.get("items", 0), _req_pp.get("gaps", 0),
                                            _req_pp.get("ac_filled", 0), _req_pp.get("items", 0),
                                            100.0 * float(_req_pp.get("ac_rate") or 0)))}
                    else:
                        # 失败必须说出来 —— 否则"没落库"与"落库了"在用户侧看起来一模一样
                        yield {"type": "progress", "kind": "progress",
                               "delta": "（需求沉淀）未能入库：%s"
                                        % str(_req_pp.get("reason") or "")[:160]}
            # P1-②（2026-10-07）本轮收口：丢弃未消费的 follow-up。
            # ★ 为什么必须清：队列跨请求存在。若本轮正常结束但还剩着（例如用户在
            #   done 之后、连接关闭之前又投了一条），**下一轮会莫名多出一段补充**，
            #   表现为"AI 突然提起我上一轮之后才说的话"。⇒ 每轮结束即清。
            if conversation_id:
                try:
                    _fup.drop(conversation_id)
                except Exception:
                    pass
            _intent_meta = self.router.get_last_meta()
            yield {"type": "done", "data": {
                "message_id": msg_id,
                "intent": intent,
                # ★ 2026-11-20：正文里有祈使式确认 ⇒ 这一轮以「正文 + 澄清卡」双呈现收口。
                #   前端 finishStream 见到 msg_type='clarify' 会用 content 重建消息，
                #   再插 renderClarifyAsk ⇒ 正文不丢、卡片可作答。
                **({"clarify_asked": True, "msg_type": "clarify",
                    "questions": [_prose_confirm_q],
                    "clarify_source": "prose_confirm"} if _prose_confirm_q else {}),
                "intent_route": _intent_meta["route"],
                "intent_confidence": _intent_meta["confidence"],
                "needs_clarification": _intent_meta["needs_clarification"],
                "agent": agent_def.name,
                "hil_level": hil_level,
                "kb_tags": kb_tags,
                "skill_hits": self._last_skill_hits,
                "slots": slots,
                "content": llm_content,
                "report": report,
                "card": json.loads(card_data),
                "sysml_views": sysml_views,
                "llm": llm_info,
                "retrieval": {
                    "source": retrieval["source"],
                    "route": retrieval.get("route", retrieval["source"]),
                    "confidence": retrieval["confidence"],
                    "graph_count": retrieval["graph_count"],
                    "vector_count": retrieval["vector_count"],
                    # ★ B5-11：口径修正 —— 附件全文注入（att_parsed）也算"已使用"。
                    #   原口径只算 attachment_hits（语义命中片段），而上传附件的主路径是
                    #   **全文注入**（_load_attachment_text → att_text，不走 hit 通道）
                    #   ⇒ 实测附件内容被模型逐字引用（📎标注）时该字段仍 False，误导排查。
                    "attachment_used": bool(retrieval.get("attachment_hits")) or (att_parsed_info.get("parsed", 0) > 0),
                    "citations": citations_for_card(self, retrieval),  # 问答可解释性：[n] 引用来源
                },
                "attachments_info": {**att_parsed_info, "consumed": len(retrieval.get("attachment_hits") or [])},
                "matched_flows": [],   # 画布流程已移除，字段保留为空（前端不消费）
                "quality_report": quality_report,
                # P0-3/P0-4（2026-11-10）：需求分析产出的后置处理结果。
                #   None = 本轮不适用（非需求意图 / 开关关闭 / 正文过短）。
                "requirement_postprocess": (
                    {"ok": bool(_req_pp.get("ok")),
                     "items": int(_req_pp.get("items") or 0),
                     "gaps": int(_req_pp.get("gaps") or 0),
                     "ac_rate": float(_req_pp.get("ac_rate") or 0.0),
                     "inserted": int(_req_pp.get("inserted") or 0),
                     "project_id": _req_pp.get("project_id") or "",
                     "reason": str(_req_pp.get("reason") or "")[:160]}
                    if isinstance(_req_pp, dict) and not _req_pp.get("skipped") else None),
                # ★ 2026-10-17（米爸「harness 持续工作」）：本轮请求内自主续跑次数
                #   （0 = 一轮收口；>0 = 评估器放行了 N 次续跑，前端/排查可追溯）。
                "auto_continues": _auto_continues,
                # ★ 2026-11-20：与落库 card_data.usage 同源，前端收口条不再只靠
                # run_budget 猜 token、也不再因为没有 elapsed_ms 而完全不显示耗时。
                "usage": {
                    "tokens": _tokens_used,
                    "elapsed_ms": int((_t_stats.time() - _stats_t0) * 1000),
                    "tool_calls": len(exec_tools or []),
                },
            }}
        except asyncio.CancelledError:
            # ★★ 2026-10-29（用户反馈「无辜终止 + 重新打开只看到自己输入」，真库 conv 9755 实证）：
            #   客户端断开时，ASGI 层取消的是**任务**，抛 `asyncio.CancelledError`
            #   —— 它继承 `BaseException`（不是 `Exception`），也**不是** `GeneratorExit`
            #   （实测：MRO = CancelledError → BaseException → object）⇒
            #   下面两个 except 分支**都抓不到** ⇒ 固化完全不执行 ⇒
            #   库中只有 user 消息、AI 产出全丢，且 `_persist_partial_stream` 连一行日志都没有
            #   （conv 9755：span `reason=no_terminal_frame / last_event=ping / terminal_sent=0`，
            #    已流出 424 条 token 事件，最终 messages 仅 1 条 user）。
            #   ⇒ 与 GeneratorExit **同性质**（用户不再看这一轮）⇒ 同样固化，然后照原样抛出
            #   （取消语义必须继续向上传播，不能吞掉，否则任务永不结束）。
            try:
                print("[stream_cancelled] conv=%s 客户端断开/任务取消 → 固化已流出内容"
                      % conversation_id, flush=True)
            except Exception:
                pass
            self._persist_partial_stream(conversation_id,
                                         _best_partial(_full_content, llm_content,
                                                       _orch_acc, _streamed_acc),
                                         "stop", dry_run=dry_run, force=True,
                                         exec_card=_partial_exec_card(locals()))
            if conversation_id:
                try:
                    _fup.drop(conversation_id)
                except Exception:
                    pass
            raise
        except GeneratorExit:
            # 2026-09-29（用户五轮反馈4）：客户端断开（停止按钮/关页/网络断）→ 已流出内容固化落库。
            #  此前直接 raise，浏览器里看得到的已生成内容一刷新就没了（库中 0 条）。
            #  去重：用户点停止时前端会先走 /messages/partial 固化 → 这里查最后一条消息，
            #  已是"部分固化"消息则跳过，避免双写。
            # ★ 2026-10-17（harness 持续工作）：部分固化带**跨续跑轮全量**——
            #   自主续跑轮的内容已并进 _full_content，只固化 llm_content（末轮）
            #   会把前几轮的产出丢掉（用户在停止前明明看得到）。
            # ★ 2026-10-27：再与 `_streamed_acc` 取**更长者** —— 它是"用户真的看到过"的下界。
            #   只看 llm_content/_full_content 会漏掉「被续跑复位/被补充指令重置掉的上一段」
            #   （用户已经看到了，却被当成"没生成过"）。
            self._persist_partial_stream(conversation_id,
                                         _best_partial(_full_content, llm_content,
                                                       _orch_acc, _streamed_acc),
                                         "stop", dry_run=dry_run,
                                         exec_card=_partial_exec_card(locals()))
            # P1-②：断连同样要清 follow-up 队列（否则下次接着这个会话时
            #  会消费到"上一轮被中断时没处理完的补充指令"）。
            if conversation_id:
                try:
                    _fup.drop(conversation_id)
                except Exception:
                    pass
            raise
        except Exception as e:
            # 2026-09-29（用户五轮反馈4）：网络错误等异常 → 已生成内容同样固化（带中断说明后缀），
            #  刷新后"之前输出的内容"仍在，不再整体蒸发。
            # ★ 2026-10-17：同 GeneratorExit 分支——带跨续跑轮全量（见上方注释）。
            # ★★ 2026-10-27（用户反馈「中途失败后之前输出的内容没有任何展示」）：
            #   **这里就是那个 bug 的落点**。旧实现只取 llm_content/_full_content/_orch_acc，
            #   而 llm_content 在旧代码里是「流循环结束后才赋值」⇒ 中途抛异常时它是空串
            #   ⇒ 固化判据 `len(text) < 4` 直接跳过 ⇒ 库里 0 条 ⇒ 刷新全丢。
            #   （真库 conv 9629「写入工程」轮：llm_usage 4 次调用、messages 0 条 assistant。）
            #   现在三件事一起兜：① 流循环内**增量**累积 llm_content（根治）；
            #   ② `_streamed_acc` 记录"真的流出去过什么"；③ 取两者更长者固化。
            #
            # ★★ 2026-10-29（用户反馈「无辜终止 + 重新打开只看到自己输入」）：
            #   **本分支此前只 yield、不记日志** ⇒ 真库 conv 9754 那轮（8 轮 probe / 47s）
            #   事后**无法回答"抛的是什么异常"**：conversations.py 侧 `_fail_reason` 为空
            #   （没有 Python 异常逃出生成器，是本函数内部捕掉的），span 只留下
            #   `reason=no_terminal_frame / last_event=error`。故障归因不能靠猜。
            #   ⇒ 必须把异常类型 + 完整 traceback 落日志。
            #   ⚠️ 记日志本身失败绝不能阻断"已生成内容固化"，故单独 try 包住。
            try:
                import traceback as _tb
                print("[stream_error] conv=%s type=%s msg=%.300s"
                      % (conversation_id, type(e).__name__, e), flush=True)
                print(_tb.format_exc(), flush=True)
            except Exception:
                pass
            self._persist_partial_stream(conversation_id,
                                         _best_partial(_full_content, llm_content,
                                                       _orch_acc, _streamed_acc),
                                         "error", dry_run=dry_run,
                                         force=True,
                                         detail="%s：%s" % (type(e).__name__, e),
                                         exec_card=_partial_exec_card(locals()))
            yield {"type": "error", "message": str(e)}
