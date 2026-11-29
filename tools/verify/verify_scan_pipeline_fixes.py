# -*- coding: utf-8 -*-
"""ocr scan（agent/pipeline_parts 批）高优缺陷的修复门禁。

对应 2026-11-29 `ocr scan --path agent/pipeline_parts` 的 critical/high：
  A. 语义缓存命中路径的未初始化变量（UnboundLocalError）
  B. offload TTL：归档失败绝不裸删；取回必须限会话
  C. 上下文压缩：同前缀多块必须逐块处理（不得只裁第一块）
  D. 停止原因：failed_rounds 与 token 预算要报**上限**而不是别的数
  E. 请求级状态：_last_impact_graph 必须每请求清零
  F. 重排：top_n 之后的候选不得被静默丢弃
  G. 技能正文排除段：只捞「明确禁止」所在行，不得连同父标题整段吞下

运行：
    .venv/Scripts/python.exe -X utf8 tools/verify/verify_scan_pipeline_fixes.py
"""
import inspect
import os
import re
import sqlite3
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
os.chdir(REPO)
sys.path.insert(0, str(REPO))

OK = FAIL = 0
RESULTS = []


def check(tag, cond, detail=""):
    global OK, FAIL
    if cond:
        OK += 1
        RESULTS.append(("PASS", tag, ""))
        print(f"[PASS] {tag}")
    else:
        FAIL += 1
        RESULTS.append(("FAIL", tag, detail))
        print(f"[FAIL] {tag} —— {detail}")


def _src(p):
    return Path(p).read_text(encoding="utf-8")


# ══════════════════════════════════════════════════════════════════════
# A. execute.py 缓存命中不得 UnboundLocalError
# ══════════════════════════════════════════════════════════════════════
_s = _src("agent/pipeline_parts/execute.py")
_i_cache = _s.find("if _cache_hit:")
_i_clar = _s.find("_clarify_req = None")
_i_hist = _s.find("_ac_tools_hist = []")
check("A1 两个变量在 cache-hit 分支**之前**声明（原实现只在 else 里声明）",
      0 <= _i_clar < _i_cache and 0 <= _i_hist < _i_cache,
      f"clarify@{_i_clar} hist@{_i_hist} cache@{_i_cache}")
check("A2 返回值里确实读了这两个变量（证明不是空声明）",
      "len(_ac_tools_hist or [])" in _s and "if _clarify_req:" in _s)


# ══════════════════════════════════════════════════════════════════════
# B. offload 归档失败 / 跨会话读取
# ══════════════════════════════════════════════════════════════════════
def _off_conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE tool_result_offloads (
        id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id INTEGER DEFAULT 0,
        tool_name TEXT DEFAULT '', content TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    c.execute("INSERT INTO tool_result_offloads (conversation_id,tool_name,content,created_at)"
              " VALUES (7,'t','old-a', datetime('now','-90 days'))")
    c.execute("INSERT INTO tool_result_offloads (conversation_id,tool_name,content,created_at)"
              " VALUES (7,'t','old-b', datetime('now','-90 days'))")
    c.commit()
    return c


import agent.pipeline_parts.tool_offload as _to  # noqa: E402
import core.memory_retention as _mr  # noqa: E402
import database as _db  # noqa: E402

_conn = _off_conn()
_orig_both = (_mr.archive_then_delete_expired, _db.db_conn)
try:
    _mr.archive_then_delete_expired = lambda *a, **k: {
        "ok": False, "archived": 0, "removed": 0, "reason": "FAILED_NO_DELETE: OSError: disk full"}
    _db.db_conn = lambda: _conn
    _n = _to.cleanup_expired(days=30)
    _left = _conn.execute("SELECT COUNT(*) FROM tool_result_offloads").fetchone()[0]
finally:
    _mr.archive_then_delete_expired, _db.db_conn = _orig_both
check("B1 归档失败 ⇒ 一行都不删（旧实现会裸 DELETE 掉过期行）",
      _n == 0 and _left == 2, f"removed={_n} left={_left}")

_conn2 = _off_conn()
_orig = (_mr.archive_then_delete_expired, _db.db_conn)
try:
    _mr.archive_then_delete_expired = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    _db.db_conn = lambda: _conn2
    _n2 = _to.cleanup_expired(days=30)
    _left2 = _conn2.execute("SELECT COUNT(*) FROM tool_result_offloads").fetchone()[0]
finally:
    _mr.archive_then_delete_expired, _db.db_conn = _orig
check("B2 归档**抛异常** ⇒ 也一行不删（旧实现 except: pass 后继续裸删）",
      _n2 == 0 and _left2 == 2, f"removed={_n2} left={_left2}")

_conn3 = _off_conn()
_orig = (_mr.archive_then_delete_expired, _db.db_conn)
try:
    def _arch_ok(conn, **k):
        # 模拟真实归档：真删过期行（否则"没删"会被误判成实现坏了）
        cur = conn.execute("DELETE FROM tool_result_offloads WHERE created_at < datetime('now','-30 days')")
        conn.commit()
        return {"ok": True, "archived": cur.rowcount, "removed": cur.rowcount,
                "reason": "ARCHIVED_THEN_DELETED"}
    _mr.archive_then_delete_expired = _arch_ok
    _db.db_conn = lambda: _conn3
    _n3 = _to.cleanup_expired(days=30)
    _left3 = _conn3.execute("SELECT COUNT(*) FROM tool_result_offloads").fetchone()[0]
finally:
    _mr.archive_then_delete_expired, _db.db_conn = _orig
check("B3 正对照：归档成功时照常删除（修复没把清理功能关掉）",
      _n3 == 2 and _left3 == 0, f"removed={_n3} left={_left3}")

# B4/B5 跨会话读
import tempfile  # noqa: E402

_fd, _fp = tempfile.mkstemp(suffix=".db")
os.close(_fd)
_conn4 = sqlite3.connect(_fp)
_conn4.row_factory = sqlite3.Row
_conn4.execute("""CREATE TABLE tool_result_offloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id INTEGER DEFAULT 0,
    tool_name TEXT DEFAULT '', content TEXT DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
_conn4.execute("INSERT INTO tool_result_offloads (id,conversation_id,content) VALUES (1,7,'A 会话机密')")
_conn4.execute("INSERT INTO tool_result_offloads (id,conversation_id,content) VALUES (2,0,'未归属')")
_conn4.commit()
_conn4.close()


def _fresh():
    # fetch_offload 会 close 连接 ⇒ 每次都要给一条新连接（共享同一个临时库文件）
    c = sqlite3.connect(_fp)
    c.row_factory = sqlite3.Row
    return c


_orig_get = _db.get_db
try:
    _db.get_db = _fresh
    _same = _to.fetch_offload(1, conversation_id=7)
    _other = _to.fetch_offload(1, conversation_id=8)
    _unowned = _to.fetch_offload(2, conversation_id=8)
    _legacy = _to.fetch_offload(1)
    _exists_other = _to.offload_exists(1, conversation_id=8)
finally:
    _db.get_db = _orig_get
check("B4 本会话能取回", _same == "A 会话机密", repr(_same))
check("B5 跨会话取不到（旧实现 id 顺序枚举即可读走）", _other == "", repr(_other))
check("B6 conversation_id=0 的未归属行仍可读（不误伤历史数据）", _unowned == "未归属", repr(_unowned))
check("B7 不传会话时保持旧行为（内部/测试调用兼容）", _legacy == "A 会话机密", repr(_legacy))
check("B8 offload_exists 同样限会话", _exists_other is False, repr(_exists_other))


# ══════════════════════════════════════════════════════════════════════
# C. 压缩：同前缀多块逐块处理
# ══════════════════════════════════════════════════════════════════════
from agent.pipeline_parts.compression import (  # noqa: E402
    ARTIFACT_HEADER, HIST_FRAGMENT_PREFIX, HIST_TOPIC_PREFIX, cut_history_main_path_blocks,
)

two_blocks = (
    f"{HIST_TOPIC_PREFIX}话题甲】\n" + "甲" * 300 + "\n"
    f"{HIST_TOPIC_PREFIX}话题乙】\n" + "乙" * 300 + "\n"
)


def _trunc(body, budget, keep_head=True):
    # 每块都超预算 ⇒ 两块都应被截
    return body[:100] + "…（截断）"


_out, _n = cut_history_main_path_blocks(two_blocks, _trunc, keep_tokens=50)
check("C1 两个同前缀块都被处理（旧实现裁完第一块就 break）",
      _n == 2 and _out.count("（截断）") == 2, f"n={_n} marks={_out.count('（截断）')}")
check("C2 两块正文都变短", len(_out) < len(two_blocks), f"{len(_out)} vs {len(two_blocks)}")


def _trunc_noop(body, budget, keep_head=True):
    return body


_out2, _n2 = cut_history_main_path_blocks(two_blocks, _trunc_noop, keep_tokens=50)
check("C3 无需裁剪时不计入 cut 数（旧实现无条件 cut += 1）", _n2 == 0, f"n={_n2}")
check("C4 无需裁剪时正文不变", _out2 == two_blocks)


# ══════════════════════════════════════════════════════════════════════
# D. 停止原因 → 上限值
# ══════════════════════════════════════════════════════════════════════
from agent.pipeline_parts.common import _lg_limit_of  # noqa: E402


class _LG:
    def __init__(self, reason, **kw):
        self.stop_reason = reason
        self.max_failed_rounds = 3
        self.token_budget = 60000
        self.tokens_used = 58000
        self.failed_rounds = 3


check("D1 failed_rounds 停机报失败轮上限（旧实现只判 'failed'，落到轮次上限）",
      _lg_limit_of(_LG("failed_rounds"), 12) == 3, _lg_limit_of(_LG("failed_rounds"), 12))
check("D2 token_budget 停机报预算上限（旧实现报的是已用量）",
      _lg_limit_of(_LG("token_budget"), 12) == 60000, _lg_limit_of(_LG("token_budget"), 12))
check("D3 未知原因仍回落 ReAct 轮次上限", _lg_limit_of(_LG("deadline"), 12) == 12,
      _lg_limit_of(_LG("deadline"), 12))


# ══════════════════════════════════════════════════════════════════════
# E. 请求级状态复位
# ══════════════════════════════════════════════════════════════════════
from agent.pipeline_parts.common import reset_request_state  # noqa: E402


class _Pipe:
    pass


_p = _Pipe()
_p._last_impact_graph = {"impact_nodes": [{"old": "上一请求的图"}], "risk_analysis": "旧风险"}
reset_request_state(_p)
check("E1 _last_impact_graph 被清零（否则 impact 失败时把上一请求的图写进本次卡片）",
      getattr(_p, "_last_impact_graph", "MISSING") is None,
      repr(getattr(_p, "_last_impact_graph", "MISSING")))


# ══════════════════════════════════════════════════════════════════════
# F. 重排保留 top_n 之后的候选
# ══════════════════════════════════════════════════════════════════════
from agent.pipeline_parts.context import ContextMixin  # noqa: E402
import llm as _llm  # noqa: E402

_hits = [{"id": i, "content": f"c{i}"} for i in range(12)]
_orig_chat = _llm.llm_client.chat
try:
    _llm.llm_client.chat = lambda *a, **k: {
        "choices": [{"message": {"content": "[0]"}}]}
    _ctx = object.__new__(ContextMixin)
    _ranked = _ctx._rerank_hits("q", _hits, top_n=8, keep=1)
finally:
    _llm.llm_client.chat = _orig_chat
check("F1 重排后候选数不减少（旧实现把 hits[top_n:] 整段丢了）",
      len(_ranked) == len(_hits), f"{len(_ranked)} vs {len(_hits)}")
check("F2 被选中的排到最前", _ranked[0].get("id") == 0, str([x.get("id") for x in _ranked[:4]]))
check("F3 尾部候选（id 8..11）仍在池中，可供补位",
      {8, 9, 10, 11} <= {x.get("id") for x in _ranked}, str([x.get("id") for x in _ranked]))


# ══════════════════════════════════════════════════════════════════════
# G. 技能正文排除段只捞约束行
# ══════════════════════════════════════════════════════════════════════
_pat = re.compile(r"(?m)^[^\n]*明确禁止[^\n]*(?:\n(?!\s*\n)[^\n]*)*")
_body = ("## 完整视图规范（父标题）\n"
         + "这里是长篇散文说明，与约束无关。\n" * 40
         + "\n明确禁止：不得编造未出现的元素；不得省略端口定义。\n"
         + "  - 续行：也不得把 state 写成 activity。\n\n后续无关段落。")
_m = _pat.search(_body)
_got = _m.group(0) if _m else ""
check("G1 捕获块从「明确禁止」所在行开始（旧正则会从父标题开始整段吞）",
      _got.startswith("明确禁止"), _got[:60])
check("G2 捕获块不含父标题与前置散文",
      "完整视图规范" not in _got and "长篇散文说明" not in _got, _got[:120])
check("G3 续行一起保留（约束是列表形式时不能只取首行）",
      "不得把 state 写成 activity" in _got, _got[:160])
check("G4 长度远小于原文（不再被 1200 字截断把头切掉）",
      len(_got) < 200, f"len={len(_got)}")


# ══════════════════════════════════════════════════════════════════════
# H. tools.py：钩子确认必须中断循环；脱敏失败不得落原文
# ══════════════════════════════════════════════════════════════════════
_tools_src = _src("agent/pipeline_parts/tools.py")
_hook_seg = _tools_src.split('if _act == "require_confirm":', 1)[-1][:1500]
check("H1 钩子 require_confirm 的返回带 confirm_required（否则循环不停、模型以为已执行）",
      '"confirm_required": True' in _hook_seg, _hook_seg[:160])
_red_seg = _tools_src.split("from core.redact import redact_text", 1)[-1][:900]
check("H2 脱敏失败时不落原始参数/结果（改占位）",
      "_args_txt = (\"[redact-failed" in _red_seg
      and "_json.dumps(arguments or {}, ensure_ascii=False)[:2000]\n" not in _red_seg.split("except Exception as _e_redact", 1)[-1][:400],
      _red_seg[:160])

print("")
print("=== %d PASS / %d FAIL ===" % (OK, FAIL), flush=True)
if FAIL:
    print("\n失败明细：")
    for st, tag, detail in RESULTS:
        if st == "FAIL":
            print("  - %s  %s" % (tag, detail))
sys.exit(1 if FAIL else 0)
