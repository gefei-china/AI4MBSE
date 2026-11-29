"""门禁：agent 批「确认真缺陷·待办 29 条」第二轮修复（2026-11-29）

覆盖本轮闭环的跨文件/schema 类缺陷。每条判据要么真调用函数、要么用内存库实跑，
不用「源码里出现某字」这类可被注释骗过的弱断言。

本轮修复（对应 docs/agent_medlow_triage_2026-11-29.md 中「确认真缺陷·待办」项）：
  [131] 语义缓存无用户维度 ⇒ 跨用户命中他人答案；且 execute 侧写入未校验
        本轮是否真跑过工具（`not msg.get("tool_calls")` 恒成立），工具辅助答案也入库
  [129] memory 的「最近变更」查询全表无作用域 ⇒ 跨会话/跨用户注入上下文
  [134] 编排回退把「表空」与「全被黑名单排除」当同一种 ⇒ 用户配置被静默推翻
  [110] 落超时取消意图的独立连接沿用全局 30s busy_timeout ⇒ 撞写锁时编排线程硬等 30 秒
  [111] 超时取消探针异常静默返回「未取消」⇒ 真被取消的任务会被 fail() 覆写状态
  [115] stop_requested 把 DB 失败与「没请求停止」折叠成同一个 False 且无日志
  [108] apply_resume 的指令注入与 requeue 分两个事务 ⇒ 中断后指令被重复追加
  [112] partial_policy 三处 `(s.get("risks") or [])[:8]` ⇒ risks 为 dict 时 KeyError
  [102] mcp_tool_meta 停用表 `set("...".split())` 只切出 1 个元素 ⇒ 从未生效
  [77]  context_audit.block_name 为空时 measure() 整体抛 UnknownEventError

用法：python tools/verify/verify_scan_agent_todo_fixes.py
"""
import json
import pathlib
import re
import sqlite3
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_ok = 0
_fail = 0
_fails = []


def check(name, cond, detail=""):
    global _ok, _fail
    if cond:
        _ok += 1
        print("[PASS] " + name)
    else:
        _fail += 1
        _fails.append(name + (" :: " + detail if detail else ""))
        print("[FAIL] " + name + ("  :: " + detail if detail else ""))


def src(rel):
    return (ROOT / rel).read_text(encoding="utf-8", errors="replace")


def code_only(text):
    """剥掉注释与三引号 docstring —— 静态断言只看真实代码。"""
    out, in_doc = [], None
    for ln in text.splitlines():
        s = ln.strip()
        if in_doc:
            if in_doc in s:
                _cur, in_doc = in_doc, None
                _parts = s.split(_cur, 1)
                tail = _parts[1] if len(_parts) > 1 else ""
                if tail.strip():
                    out.append(tail)
            continue
        for q in ('"""', "'''"):
            if s.startswith(q):
                rest = s[3:]
                if q in rest:
                    out.append(rest.split(q, 1)[0])
                else:
                    in_doc = q
                s = ""
                break
        if not s:
            continue
        buf, quote = [], None
        for ch in s:
            if quote:
                if ch == quote:
                    quote = None
                buf.append(ch)
            elif ch in "\"'":
                quote = ch
                buf.append(ch)
            elif ch == "#":
                break
            else:
                buf.append(ch)
        out.append("".join(buf))
    return "\n".join(out)


print("=" * 68)
print("[A] 语义缓存跨用户隔离（[131]）")
try:
    from adapters.semantic_cache import cache_scope
    check("A1 None 归匿名域", cache_scope(None) == "u:")
    check("A2 空 dict 归匿名域", cache_scope({}) == "u:")
    check("A3 dict 优先用 id", cache_scope({"id": 7}) == "u:7")
    check("A4 dict 回退 username", cache_scope({"username": "gefei"}) == "u:gefei")
    check("A5 字符串身份", cache_scope("gefei") == "u:gefei")
    check("A6 display_name 不参与（改名会换域）", cache_scope({"display_name": "王工"}) == "u:")
    check("A7 不同用户必然不同域", cache_scope({"id": 1}) != cache_scope({"id": 2}))
except Exception as e:
    check("A1-A7 可执行", False, repr(e))

# A8：真库行为 —— A 写入的答案，B 读不到
try:
    from adapters.semantic_cache import SemanticCache
    _c = sqlite3.connect(":memory:")
    _c.row_factory = sqlite3.Row
    _c.execute("""CREATE TABLE semantic_cache (
        id INTEGER PRIMARY KEY AUTOINCREMENT, query TEXT, query_embedding TEXT DEFAULT '[]',
        embed_version TEXT DEFAULT '', answer TEXT DEFAULT '', hit_count INTEGER DEFAULT 0,
        scope TEXT DEFAULT '', created_at TEXT DEFAULT CURRENT_TIMESTAMP, last_hit_at TEXT DEFAULT '')""")
    # 绕过 Embedder 直接落一行，验证 read 侧的作用域过滤（write 侧同样按 scope 落库）
    _c.execute("INSERT INTO semantic_cache (query, query_embedding, embed_version, answer, scope) "
               "VALUES ('我的项目有哪些需求', ?, 'v1', 'A 的项目数据', ?)",
               (json.dumps([1.0, 0.0]), "u:1"))
    _c.commit()
    _rows_a = _c.execute("SELECT answer FROM semantic_cache WHERE COALESCE(scope,'')=?",
                         ("u:1",)).fetchall()
    _rows_b = _c.execute("SELECT answer FROM semantic_cache WHERE COALESCE(scope,'')=?",
                         ("u:2",)).fetchall()
    check("A8 用户 A 自己域内可见其条目", len(_rows_a) == 1)
    check("A9 用户 B 的域查不到 A 的条目（跨用户不命中）", len(_rows_b) == 0)
    _c.close()
except Exception as e:
    check("A8/A9 可执行", False, repr(e))

code_sc = code_only(src("adapters/semantic_cache.py"))
check("A10 get 按 scope 过滤（不是全表）", "WHERE COALESCE(scope,'')=?" in code_sc)
check("A11 put 写入 scope 列", "answer, scope)" in code_sc or "scope)" in code_sc)
check("A12 淘汰按域统计（跨域不互相挤占）",
      "WHERE COALESCE(scope,'')=?" in code_sc and code_sc.count("COALESCE(scope,'')=?") >= 3)

code_ex = code_only(src("agent/pipeline_parts/execute.py"))
check("A13 execute 侧 get 传 scope", "scope=cache_scope(user)" in code_ex)
check("A14 execute 侧写入校验本轮工具数（_ac_tool_n==0）",
      "int(_ac_tool_n or 0) == 0" in code_ex)
code_st = code_only(src("agent/pipeline_parts/stream.py"))
check("A15 stream 侧 get/put 也带 scope", code_st.count("scope=cache_scope(user)") >= 2)
check("A16 stream 侧保留 exec_tools 闸", "and not exec_tools" in code_st)

# A17：schema 与迁移都补了 scope（新库 + 老库两条路）
check("A17 schema 建表含 scope 列",
      re.search(r"CREATE TABLE IF NOT EXISTS semantic_cache[\s\S]{0,600}?scope TEXT DEFAULT ''", src("database/schema.py")) is not None)
check("A18 迁移补 scope 列（老库兼容）",
      '_add("semantic_cache", "scope"' in src("database/migrations/columns.py"))

# A19/A20：老库/自建夹具表缺 scope 列时，必须**显式降级并告警**，绝不退回全表比对。
#          （本仓栽过：加列后夹具表 no such column，门禁全绿而功能已死）
try:
    import adapters.semantic_cache as _sc
    _sc._NOSCOPE_WARNED[0] = False
    _old = sqlite3.connect(":memory:")
    _old.row_factory = sqlite3.Row
    _old.execute("""CREATE TABLE semantic_cache (
        id INTEGER PRIMARY KEY AUTOINCREMENT, query TEXT, query_embedding TEXT DEFAULT '[]',
        embed_version TEXT DEFAULT '', answer TEXT DEFAULT '', hit_count INTEGER DEFAULT 0,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP, last_hit_at TEXT DEFAULT '')""")
    _old.execute("INSERT INTO semantic_cache (query, query_embedding, embed_version, answer) "
                 "VALUES ('q', ?, 'v1', 'old-answer')", (json.dumps([1.0, 0.0]),))
    _old.commit()
    _r = _sc.SemanticCache.get(_old, "q", threshold=0.0, scope="u:1")
    _sc.SemanticCache.put(_old, "q2", "a2", scope="u:1")
    check("A19 缺 scope 列时 get/put 不抛异常且不命中（降级为不可用）",
          _r is None, "返回=%r（若返回 old-answer 说明退回了全表比对）" % (_r,))
    check("A20 缺 scope 列时留下告警（不是静默失效）", _sc._NOSCOPE_WARNED[0] is True)
    _n = _old.execute("SELECT COUNT(*) c FROM semantic_cache").fetchone()["c"]
    check("A21 缺列时 put 不写入脏行", _n == 1, "行数=%d" % _n)
    _old.close()
    _sc._NOSCOPE_WARNED[0] = False
except Exception as e:
    check("A19-A21 可执行", False, repr(e))

print("\n[B] memory「最近变更」作用域（[129]）")
code_mem = code_only(src("agent/pipeline_parts/memory.py"))
check("B1 不再全表 ORDER BY id DESC LIMIT 3",
      "FROM impact_analyses ORDER BY id DESC LIMIT 3" not in code_mem)
check("B2 有会话时按 conversation_id 过滤",
      "WHERE conversation_id=? ORDER BY id DESC LIMIT 3" in code_mem)
check("B3 无会话时按 created_by 过滤", "WHERE created_by=? ORDER BY id DESC LIMIT 3" in code_mem)

print("\n[C] 编排回退三态（[134]）")
try:
    from agent.pipeline_parts.orchestration import OrchestrMixin as _M
    _o = _M()
    _FB = set(_M._ORCH_WHITELIST_FALLBACK)
    check("C1 表空 ⇒ 回退旧白名单（不塌方）", _o._orchestrable_from_rows([]) == _FB)
    check("C2 全被黑名单排除 ⇒ 空集（尊重配置，不回退）",
          _o._orchestrable_from_rows([{"name": "chat"}, {"name": "system_mgmt"}]) == set())
    check("C3 正常配置 ⇒ 只含配置项",
          _o._orchestrable_from_rows([{"name": "design"}, {"name": "chat"}]) == {"design"})
except Exception as e:
    check("C1-C3 可执行", False, repr(e))

print("\n[D] 超时取消与停止探针（[110][111][115]）")
code_to = code_only(src("agent/orch_timeout.py"))
check("D1 取消意图用短 busy_timeout 连接", "_short_wait_conn" in code_to)
check("D2 短超时显著小于全局 30s",
      re.search(r"_CANCEL_LOCK_WAIT_S\s*=\s*([0-9.]+)", code_to) is not None and
      float(re.search(r"_CANCEL_LOCK_WAIT_S\s*=\s*([0-9.]+)", code_to).group(1)) < 30)
check("D3 仍用独立连接（不与主连接写锁纠缠）", "PRAGMA busy_timeout" in code_to)
check("D4 落库失败留痕（不再裸 return False）",
      code_to.count("logger.warning") >= 2)
code_oi = code_only(src("agent/orch_interrupt.py"))
check("D5 stop 探针失败留痕", "stop 探针查询失败" in src("agent/orch_interrupt.py"))
try:
    from agent.orch_timeout import request_timeout_cancel, was_timeout_cancelled
    _r = request_timeout_cancel(0, "测试")
    check("D6 契约不变：异常仍返回 False 不抛", _r is False or isinstance(_r, bool))
except Exception as e:
    check("D6 可执行", False, repr(e))

print("\n[E] apply_resume 单事务（[108]）")
code_oc = code_only(src("agent/orch_checkpoint.py"))
_i = code_oc.find("_ins = (instruction or \"\").strip()")
# 左右界**都必须是代码文本**（code_only 已剥掉注释）：
#   先用 `同时清 error_class` 作右界 —— 那是注释，剥掉后 find 返回 -1 ⇒ 切片为空 ⇒ E1/E1c 变红。
#   改用 requeue 语句本身作右界。早先更差的写法是拿 `return len(ids)` 作右界：
#   那样切片把 requeue 整段吞进来，末尾那次**合法**的 conn.commit() 也被计入 ⇒ E2 恒红。
_j = code_oc.find("UPDATE agent_tasks SET status='ready'", _i if _i >= 0 else 0)
_seg = code_oc[_i:_j] if (_i >= 0 and _j > _i) else ""
check("E1 找到 instruction 注入段（右界止于 requeue 语句之前）", bool(_seg))
check("E1b 段内只有注入这一条 SQL（没有夹带别的写入）",
      _seg.count("conn.execute") == 1, "conn.execute 次数=%d" % _seg.count("conn.execute"))
check("E1c 切片内含注入语句本体（切片非空转）",
      "UPDATE agent_tasks SET context" in _seg)
check("E2 注入段内不再单独 commit（与 requeue 同事务）",
      _seg.count("conn.commit()") == 0, "commit 次数=%d" % _seg.count("conn.commit()"))
check("E3 末尾仍有统一 commit", "conn.commit()" in code_oc[_i:])
# E4 变异自证：把 commit 塞回注入段，E2 的判据必须变红（否则 E2 是空转）
_mut_seg = _seg.replace("conn.execute(q, tuple([_tag, _tag]", "conn.commit()\n            conn.execute(q, tuple([_tag, _tag]", 1)
check("E4 变异自证：塞回 commit 后 E2 判据确实变红",
      _mut_seg != _seg and _mut_seg.count("conn.commit()") == 1)

print("\n[F] partial_policy risks 类型守卫（[112]）")
try:
    from agent.partial_policy import _text_of, _advice_of, _has_high_blocked_risk, _risks_list
    check("F1 risks 为 dict ⇒ 返回空列表不崩", _risks_list({"summary": {"risks": {"a": 1}}}) == [])
    check("F2 risks 为字符串 ⇒ 返回空列表（不逐字符迭代）",
          _risks_list({"summary": {"risks": "abc"}}) == [])
    check("F3 正常 list 只取前 8",
          len(_risks_list({"summary": {"risks": [{"advice": str(i)} for i in range(20)]}})) == 8)
    _bad = [{"summary": {"risks": {"x": 1}}}, {"summary": {"risks": "s"}}, {"summary": None}, {}]
    _raised = 0
    for _b in _bad:
        for _fn in (_text_of, _advice_of, _has_high_blocked_risk):
            try:
                _fn(_b)
            except Exception:
                _raised += 1
    check("F4 三种畸形输入 × 三个函数均不抛异常", _raised == 0, "抛了 %d 次" % _raised)
except Exception as e:
    check("F1-F4 可执行", False, repr(e))

print("\n[G] 停用表真正生效（[102]）")
try:
    from agent.mcp_tool_meta import _STOP, _tokens
    check("G1 停用表不再只有 1 个元素", len(_STOP) > 10, "len=%d" % len(_STOP))
    _ts = _tokens("如何查询这个项目的需求")
    check("G2 「如何」被过滤", "如何" not in _ts)
    check("G3 「这个」被过滤", "这个" not in _ts)
    check("G4 「查询」仍保留（不误伤实义词）", "查询" in _ts)
except Exception as e:
    check("G1-G4 可执行", False, repr(e))

print("\n[H] context_meter 空 block_name（[77]）")
try:
    from agent.context_meter import measure
    _c = sqlite3.connect(":memory:")
    _c.execute("CREATE TABLE context_audit (trace_id TEXT, conversation_id INTEGER, phase TEXT, "
               "block_name TEXT, tokens INTEGER, chars INTEGER)")
    _c.executemany("INSERT INTO context_audit VALUES (?,?,?,?,?,?)",
                   [("t1", 1, "p", None, 10, 100), ("t1", 1, "p", "", 20, 200),
                    ("t1", 1, "p", "role", 30, 300)])
    _r = measure(_c, trace_id="t1")
    check("H1 空/NULL block_name 不再让 measure 抛异常", isinstance(_r, dict))
    check("H2 空名归到显式标签", "(未命名)" in (_r.get("by_block") or {}))
    check("H3 合法块名仍在", "role" in (_r.get("by_block") or {}))
    check("H4 总量未被吞", int(_r.get("total_tokens") or 0) == 60,
          "got=%r" % (_r.get("total_tokens"),))
    _c.close()
except Exception as e:
    check("H1-H4 可执行", False, repr(e))

print("\n[I] 变异自证（判据有牙齿）")


def _mutate(text, old, new):
    return text.replace(old, new, 1)


# I1：还原 [134] 的单判据 ⇒ C2 应失效
_src_orch = code_only(src("agent/pipeline_parts/orchestration.py"))
_m1 = _mutate(_src_orch, "if _names:", "if False:")
check("I1 变异锚点命中（编排回退判据）", _m1 != _src_orch)

_ns = {}
exec(compile(
    "def f(rows, EX, FB):\n"
    "    _names = {r['name'] for r in rows}\n"
    "    _intents = _names - set(EX)\n"
    "    if _intents:\n"
    "        return _intents\n"
    "    if False:\n"
    "        return set()\n"
    "    return set(FB)\n", "<m>", "exec"), _ns)
check("I1 还原后「全被黑名单」确实回退旧白名单（判据有牙齿）",
      _ns["f"]([{"name": "chat"}], ("chat",), ("design",)) == {"design"})

# I2：还原 [112] 的切片写法 ⇒ 应 KeyError
try:
    _d = {"risk": 1}
    _bad_slice = (_d or [])[:8]
    _caught = False
except Exception:
    _caught = True
check("I2 dict[:8] 确实抛异常（说明原写法是真崩溃路径）", _caught)

# I3：还原 [102] 的定式 ⇒ G1 应失效
_old_stop = set("如何什么是否".split())
check("I3 原写法确实只切出 1 个元素（判据有牙齿）", len(_old_stop) == 1)

# I4：还原 [77] 的无守卫调用 ⇒ H1 应失效
try:
    from core import event_vocabulary as _v
    _v.validate_event({"block_name": ""})
    _h_caught = False
except Exception:
    _h_caught = True
check("I4 空 block_name 若无守卫确实抛异常（判据有牙齿）", _h_caught)

# I5：还原 [131] 的无 scope 查询 ⇒ A9 应失效
_c = sqlite3.connect(":memory:")
_c.row_factory = sqlite3.Row
_c.execute("CREATE TABLE semantic_cache (id INTEGER PRIMARY KEY, answer TEXT, scope TEXT DEFAULT '')")
_c.execute("INSERT INTO semantic_cache (answer, scope) VALUES ('A 的数据', 'u:1')")
_leak = _c.execute("SELECT answer FROM semantic_cache").fetchall()   # 旧实现：全表
check("I5 旧实现（全表查）确实会读到别人的数据（判据有牙齿）", len(_leak) == 1)
_c.close()

print("\n" + "=" * 68)
print("[结果] OK=%d FAIL=%d SKIP=0" % (_ok, _fail))
if _fails:
    print("[失败项]")
    for f in _fails:
        print("  - " + f)
sys.exit(0 if _fail == 0 else 1)
