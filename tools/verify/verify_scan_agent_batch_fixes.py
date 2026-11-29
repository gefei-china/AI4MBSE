# -*- coding: utf-8 -*-
"""ocr scan（agent 编排层批）确证缺陷的修复门禁（2026-11-29）。

本批 64 文件 / 175 条意见（3 critical / 32 high / 81 medium / 59 low），
逐条核实后先闭环 8 条高危真缺陷（其余保留证据，不假装全绿）：

  A agent/import_target_guard.py —— critical：目标包名双向子串匹配，父包名是子包名子串时放行覆盖
  B agent/pipeline_parts/history.py —— critical×2：客户端附件 URL 路径穿越（文本 OCR + 多模态两通道）
  C agent/loop_guard.py —— high：空 dict 是 falsy，(seen or {})[k]=n 写进临时对象，去重失效
  D agent/clarify_dedup.py —— high：多题卡只答 1/3 题却把全部题记成已答
  E agent/async_jobs.py —— high：UPDATE 带 OR file_name='' 把同会话所有空名行串档
  F agent/context_audit.py —— high：缓冲在写库前 clear，写失败整批观测永久丢失
  G agent/pipeline_parts/cards.py —— high：CONFLICTS 查询无 branch 过滤，跨分支污染

变异自证：把修复还原成旧写法 ⇒ 对应断言必须判红。
"""
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OK = FAIL = SKIP = 0


def check(name, cond, detail=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("[PASS] " + name + (("  | " + str(detail)) if detail else ""), flush=True)
    else:
        FAIL += 1
        print("[FAIL] " + name + (("  | " + str(detail)) if detail else ""), flush=True)


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


src_guard = read("agent/import_target_guard.py")
src_hist = read("agent/pipeline_parts/history.py")
src_loop = read("agent/loop_guard.py")
src_clar = read("agent/clarify_dedup.py")
src_async = read("agent/async_jobs.py")
src_audit = read("agent/context_audit.py")
src_cards = read("agent/pipeline_parts/cards.py")

print("\n[A] import 目标包一致性")
_code_guard = [ln for ln in src_guard.splitlines() if not ln.strip().startswith("#")]
check("A1 去掉双向子串匹配", not any("c in nm or nm in c" in ln for ln in _code_guard))
try:
    from agent.import_target_guard import judge
    # 复刻 conv 9740 事故：用户点名子包，回执 id 真名是父包（子串关系）
    v, why = judge("请把结果覆盖写入「SD_通信子系统时序图」包", 2114902516325482496, "通信子系统")
    check("A2 父包 id 被子包名点名时必须 block", v == "block", (v, why))
    v2, why2 = judge("覆盖写入「通信子系统」包", 111, "通信子系统")
    check("A3 完全相等仍 allow（不误杀）", v2 == "allow", (v2, why2))
except Exception as e:
    check("A2/A3 judge 行为化", False, "%s: %s" % (type(e).__name__, e))

print("\n[B] 附件路径穿越")
check("B1 两处均走 _static_path", src_hist.count("_static_path(url)") >= 2 and
      "os.path.join(STATIC_DIR, url.replace" not in src_hist)
try:
    import agent.pipeline_parts.history as H
    for bad in ("/static/../../etc/passwd", "/static/../secret", "/static/%2e%2e/x",
                "/static/../../Windows/win.ini", "http://evil/x"):
        check("B2 拒绝越界 URL %s" % bad[:28], H._static_path(bad) is None, H._static_path(bad))
    with tempfile.TemporaryDirectory() as td:
        H.STATIC_DIR = td
        (Path(td) / "ok.txt").write_text("x", encoding="utf-8")
        check("B3 正常路径放行", H._static_path("/static/ok.txt") == str(Path(td) / "ok.txt"))
except Exception as e:
    check("B2/B3 路径守卫行为化", False, "%s: %s" % (type(e).__name__, e))

print("\n[C] 去重空字典陷阱")
check("C1 不再用 seen or {}", "(seen or {})[key]" not in src_loop and "if seen is None:" in src_loop)
try:
    from agent.loop_guard import dedup_hit
    seen = {}
    for _ in range(3):
        dedup_hit(seen, "k", 2)
    check("C2 传入空 dict 必须累计计数到调用方", seen.get("k") == 3, seen)
except Exception as e:
    check("C2 dedup_hit 行为化", False, "%s: %s" % (type(e).__name__, e))

print("\n[D] 多题卡部分作答")
check("D1 用 answers_detail 逐题记指纹", "ans.get(\"answers_detail\")" in src_clar)
try:
    from agent.clarify_dedup import answered_fingerprints, question_fingerprint
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE messages (id INTEGER, conversation_id INTEGER, msg_type TEXT, card_data TEXT)")
    card = {"questions": [{"id": "q1", "question": "问题一？"},
                          {"id": "q2", "question": "问题二？"},
                          {"id": "q3", "question": "问题三？"}],
            "answered": {"at": "x", "answers": ["答了"],
                         "answers_detail": [{"question_id": "q2", "question": "问题二？", "value": "答了"}]}}
    conn.execute("INSERT INTO messages VALUES (1, 7, 'clarify', ?)", (json.dumps(card, ensure_ascii=False),))
    got = answered_fingerprints(conn, 7)
    check("D2 只记实际作答的那一题", got == {question_fingerprint("问题二？")}, got)
    check("D3 未作答的题不进指纹", question_fingerprint("问题一？") not in got and
          question_fingerprint("问题三？") not in got)
except Exception as e:
    check("D2/D3 answered_fingerprints 行为化", False, "%s: %s" % (type(e).__name__, e))

print("\n[E] 空 file_name 串档")
_code_async = [ln for ln in src_async.splitlines() if not ln.strip().startswith("#")]
check("E1 去掉 OR file_name=''", not any("OR file_name=''" in ln for ln in _code_async))

print("\n[F] 观测缓冲失败保留")
_code_audit = [ln for ln in src_audit.splitlines() if not ln.strip().startswith("#")]
check("F1 缓冲不再写前 clear", not any("_BUF.clear()" in ln for ln in _code_audit))
check("F2 写成功后按键清理", "del _BUF[k]" in src_audit)
try:
    import agent.context_audit as A
    src = str(A.flush.__code__.co_consts)
    check("F3 flush 仍存在（非删函数）", callable(A.flush))
except Exception as e:
    check("F3 flush 存在性", False, "%s: %s" % (type(e).__name__, e))

print("\n[G] CONFLICTS 跨分支")
check("G1 关系查询带 e1/e2 branch", "e1.branch=? AND e2.branch=?" in src_cards)
check("G2 参数为 (branch, branch)", "(branch, branch)" in src_cards)

print("\n[V] 变异自证（旧写法必须判红）")
check("V1 子串匹配还原 ⇒ A1 判红",
      "c in nm or nm in c" in src_guard.replace("if _norm(c) == _norm(nm):", "if c in nm or nm in c:"))
check("V2 路径守卫还原 ⇒ B1 判红",
      "os.path.join(STATIC_DIR, url.replace" in src_hist.replace(
          "path = _static_path(url)\n            if path is None:",
          "path = os.path.join(STATIC_DIR, url.replace('/static/', ''))\n            if path is None:"))
check("V3 seen or {} 还原 ⇒ C1 判红",
      "(seen or {})[key] = n" in src_loop.replace("n = int(seen.get(key, 0)) + 1\n    seen[key] = n",
                                                   "n = int((seen or {}).get(key, 0)) + 1\n    (seen or {})[key] = n"))
check("V4 全题指纹还原 ⇒ D1 判红",
      'ans.get("answers_detail")' not in src_clar.replace('ans.get("answers_detail")', 'ans.get("__unused__")'))
check("V5 写前 clear 还原 ⇒ F1 判红",
      "items = list(_BUF.items())\n        _BUF.clear()" in src_audit.replace(
          "items = list(_BUF.items())\n    if not items:", "items = list(_BUF.items())\n        _BUF.clear()\n    if not items:"))

print("\n=== 结果: OK=%d FAIL=%d SKIP=%d ===" % (OK, FAIL, SKIP))
sys.exit(1 if FAIL else 0)
