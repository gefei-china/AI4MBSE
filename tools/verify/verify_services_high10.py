# -*- coding: utf-8 -*-
"""verify_services_high10 —— services 定向扫描 high 第十批（A 组 15 条）。

## 共性
都是「**代码写的和它自己声明的契约不一致**」：说明里说 X，实现做 Y；
或者单位/口径在两条路径上各算一遍。共同后果是**静默**：
不报错、不告警，只是结果错、成本高、或数据被改坏。

## 判据（15 条）
  A1  分派统计按候选池取一次，不再每任务重连 4 次
  B1  retask_context 截断只裁 context，用户指令（尾部）完整保留
  C1  能力执行标记只认行首，业务输出里的 `__ERR__`/`__RES__` 不改变协议
  D1  config_history 非标量存 JSON，回滚能无损还原（含 list 类型分支）
  E1  override 候选只列待人工审（new/suggested），rejected/confirmed 不占位
  F1  seed_all 提交失败写进 results，不再 `except: pass` 后仍报 ok
  G1  向量降级冷却期内不再为 query 打一次注定失败的 embed
  H1  模型自报 pass 不得压过 conflicts / check fail（证据优先）
  I1  帧截断后只记账，不再每 token 开连接 + UPDATE + commit
  J1  导入器端点回退查名限定 dev 分支（边不会挂到别分支的 id）
  K1  Agent 名解析的 display_name 兜底兼容裸连接（tuple 行）
  L1  报告 sections 非 dict 元素被过滤，不抛 AttributeError
  M1  sysml_lint 只剩一份 NAMING_RULES，且覆盖 _DEF_PATTERNS 全部键
  N1  seed_glossary 导入零副作用（不再 import 即写库）
  O1  unattributed_gap 循环外只发一次，指纹稳定且不挂无关模式

## 变异自证（14 组）
  M1 去掉 stats 复用 → A1       M2 旧头部截断 → B1
  M3 旧子串标记 → C1/C2         M4 旧 str() 落库 → D1
  M5 候选去掉状态过滤 → E1      M6 提交失败仍 pass → F1
  M7 降级仍 embed query → G1    M8 自报优先 → H1
  M9 旧截断分支 → I1            M10 回退不带 branch → J1
  M11 去掉 tuple 兜底 → K1      M12 去掉 dict 过滤 → L1
  M14 缺口规则不发射 → O1

用法：./.venv/Scripts/python.exe -X utf8 tools/verify/verify_services_high10.py
"""
from __future__ import annotations

import os as _svos
import sys as _svsys

_svroot = _svos.path.dirname(_svos.path.abspath(__file__))
while _svroot and not _svos.path.isdir(_svos.path.join(_svroot, "tools")):
    _svroot = _svos.path.dirname(_svroot)
if _svroot and _svroot not in _svsys.path:
    _svsys.path.insert(0, _svroot)

import json
import re
import sqlite3
import sys
import tempfile

PASS, FAIL = 0, 0


def check(name: str, cond, detail="") -> bool:
    global PASS, FAIL
    ok = bool(cond)
    if ok:
        PASS += 1
    else:
        FAIL += 1
    print("  [%s] %s%s" % ("OK  " if ok else "FAIL", name,
                           ("　— " + str(detail)) if (detail and not ok) else ""))
    return ok


def load_mod(rel: str, name: str, mutate=None):
    path = _svos.path.join(_svroot, rel)
    with open(path, encoding="utf-8") as f:
        src = f.read()
    if mutate:
        src = mutate(src)
    import types
    mod = types.ModuleType(name)
    mod.__file__ = path
    _svsys.modules[name] = mod        # dataclass 需要按 __module__ 回查
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod.__dict__, src


# ══════════════════════════════════════════════════════════════════
# A. 分派统计只取一次（assignment_integration）
# ══════════════════════════════════════════════════════════════════
def _set(mod, name, fn):
    if isinstance(mod, dict):
        mod[name] = fn
    else:
        setattr(mod, name, fn)


def _get(mod, name):
    return mod[name] if isinstance(mod, dict) else getattr(mod, name)


def _count_agent_calls(ai_mod, plan):
    calls = {"cap": 0, "load": 0, "maxc": 0, "sr": 0}

    def cap(n):
        calls["cap"] += 1
        return []

    def load(n):
        calls["load"] += 1
        return 0

    def maxc(n):
        calls["maxc"] += 1
        return 2

    def sr(n):
        calls["sr"] += 1
        return None

    _set(ai_mod, "_capabilities", cap)
    _set(ai_mod, "_load_snapshot", load)
    _set(ai_mod, "_max_concurrency", maxc)
    _set(ai_mod, "_success_rate", sr)
    out = _get(ai_mod, "_assign_load_aware")(plan)
    return calls, out


def sec_a():
    from services import assignment_integration as ai
    plan = [{"title": "t1", "agent": "a"}, {"title": "t2", "agent": "b"},
            {"title": "t3", "agent": "a"}]
    calls, out = _count_agent_calls(ai, plan)
    check("A1 统计按候选池各取一次（2 个 Agent × 4 项，而非 3 任务重算）",
          calls == {"cap": 2, "load": 2, "maxc": 2, "sr": 2}, calls)
    check("A1b 每个任务仍拿到独立打分与负载留痕",
          len(out) == 3 and all("assign_score" in t["config"]
                                and "load_snapshot" in t["config"] for t in out), out)
    def _mut_a(s):
        # 与旧实现等价：不预取统计，且每个任务重算
        s = s.replace("    try:\n        _stats = _agent_stats(names)\n"
                      "    except Exception:\n        _stats = None\n", "    _stats = None\n")
        return s.replace("_score_all(names, task_text, _stats)", "_score_all(names, task_text)")
    ns, _ = load_mod("services/assignment_integration.py", "_ai_m1", _mut_a)
    calls_m, _ = _count_agent_calls(ns, plan)
    check("M1 ★ 去掉 stats 复用（旧实现）⇒ 每任务重算，统计调用 2→6（变异被抓住）",
          calls_m["cap"] == 6, calls_m)


# ══════════════════════════════════════════════════════════════════
# B. retask_context 截断保指令（replan_directive）
# ══════════════════════════════════════════════════════════════════
def sec_b():
    from services.replan_directive import retask_context, LEVEL_LIGHT
    head = "【用户补充指令 r1·%s】把接口改成双冗余" % LEVEL_LIGHT
    direct = "把接口改成双冗余"
    out = retask_context("背" * 1200, direct)
    check("B1 长 context 截断后总长 ≤1000 且用户指令完整保留",
          len(out) <= 1000 and out.endswith(head), (len(out), out[-40:]))
    short = retask_context("短上下文", direct)
    check("B1b 短 context 原样拼接（不引入额外裁切）",
          short == "短上下文\n" + head, repr(short))
    ns, _ = load_mod("services/replan_directive.py", "_rd_m2",
                     lambda s: s.replace(
                         "if len(ctx) + 1 + len(head) <= limit:\n        return ctx + \"\\n\" + head",
                         "if True:\n        return (ctx + \"\\n\" + head)[:limit]"))
    out_m = ns["retask_context"]("背" * 1200, direct)
    check("M2 ★ 旧头部截断 ⇒ 用户指令被整段丢弃（变异被抓住）",
          not out_m.endswith(head), out_m[-40:])


# ══════════════════════════════════════════════════════════════════
# C. 能力标记只认行首（capability_runtime）
# ══════════════════════════════════════════════════════════════════
def sec_c():
    from services import capability_runtime as cr
    raw_err_in_body = 'cap said __ERR__ hi\n__RES__{"stdout": "__ERR__ inside", "return": "ok"}'
    check("C1 正文中的 `__ERR__` 不被当成错误标记",
          cr._marker_payload(raw_err_in_body, "__ERR__") is None,
          cr._marker_payload(raw_err_in_body, "__ERR__"))
    check("C1b 结果载荷取最后一个行首标记",
          cr._marker_payload('__RES__{"n":1}\n__RES__{"n":2}', "__RES__") == '{"n":2}')
    src = open(_svos.path.join(_svroot, "services/capability_runtime.py"), encoding="utf-8").read()
    check("C1c 执行入口改用行首标记解析（无旧的子串 split）",
          '_marker_payload(raw, "__ERR__")' in src and 'raw.split("__ERR__"' not in src)
    ns, _ = load_mod("services/capability_runtime.py", "_cr_m3", lambda s: s.replace(
        "    payload = None\n    for line in (raw or \"\").splitlines():",
        "    if marker in (raw or \"\"):\n        return (raw or \"\").split(marker, 1)[1]\n"
        "    payload = None\n    for line in []:"))
    check("M3 ★ 旧子串判定 ⇒ 正文 `__ERR__` 被误判（变异被抓住）",
          ns["_marker_payload"](raw_err_in_body, "__ERR__") is not None)


# ══════════════════════════════════════════════════════════════════
# D. 配置历史结构化落库（config_promotion + core.config）
# ══════════════════════════════════════════════════════════════════
def sec_d():
    from services import config_promotion as cp
    from core import config as cfg
    old = {"a": 1, "b": [1, 2]}
    hist = cp._hist_value(old)
    check("D1 dict 落库是合法 JSON（不是 Python repr）",
          hist.startswith("{") and json.loads(hist) == old, hist)
    lst = cp._hist_value(["p1", "p2"])
    check("D1b list 落库是 JSON 数组且可还原", json.loads(lst) == ["p1", "p2"], lst)
    check("D1c 标量仍按原文本存（不改变既有行格式）",
          cp._hist_value(5) == "5" and cp._hist_value("x") == "x")
    # 回滚链路：历史值 → _coerce(dict/list) → 与改前一致
    check("D2 回滚把历史 JSON 还原成 dict",
          cfg._coerce({"type": "dict", "desc": ""}, hist) == old)
    check("D2b CONFIG_SCHEMA 声明的 list 类型真的被转换（不再落成字符串）",
          cfg._coerce({"type": "list", "desc": ""}, lst) == ["p1", "p2"])
    try:
        cfg._coerce({"type": "list", "desc": ""}, '"not-a-list"')
        bad = False
    except ValueError:
        bad = True
    check("D2c list 类型拒绝非数组（fail-closed）", bad)
    ns, _ = load_mod("services/config_promotion.py", "_cp_m4", lambda s: s.replace(
        "    if isinstance(v, (dict, list)):\n        return json.dumps(v, ensure_ascii=False, sort_keys=True)\n"
        "    return str(v)",
        "    return str(v)"))
    ns["json"] = json
    _bad_hist = ns["_hist_value"](old)
    try:
        json.loads(_bad_hist)
        _unparseable = False
    except ValueError:
        _unparseable = True
    check("M4 ★ 旧 str() 落库 ⇒ dict 变单引号 repr，回滚 json.loads 必炸（变异被抓住）",
          _unparseable, _bad_hist)


# ══════════════════════════════════════════════════════════════════
# E. override 候选只列待审（intent_override_feedback）
# ══════════════════════════════════════════════════════════════════
def _intent_fixture():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE intent_samples (id INTEGER PRIMARY KEY, text TEXT, status TEXT, "
              "source TEXT, note TEXT, seen_count INTEGER, updated_at TEXT)")
    c.executemany("INSERT INTO intent_samples (text,status,source,note,seen_count,updated_at) "
                  "VALUES (?,?,?,?,?,?)",
                  [("待审", "suggested", "override", "{}", 3, ""),
                   ("已确认", "confirmed", "override", "{}", 9, ""),
                   ("已否决", "rejected", "override", "{}", 8, "")])
    c.commit()
    return c


def sec_e():
    from services.intent_override_feedback import override_candidates
    c = _intent_fixture()
    rows = override_candidates(c)
    check("E1 只列 new/suggested（confirmed/rejected 不占 LIMIT 槽位）",
          [r["text"] for r in rows] == ["待审"], [r["text"] for r in rows])
    src = open(_svos.path.join(_svroot, "services/intent_override_feedback.py"), encoding="utf-8").read()
    check("E1b 回写 source 也只对 new/suggested（不复活 rejected）",
          "WHERE text=? AND status IN ('new','suggested')" in src)
    ns, _ = load_mod("services/intent_override_feedback.py", "_iof_m5", lambda s: s.replace(
        "WHERE source='override' AND status IN ('new','suggested')",
        "WHERE source='override'"))
    rows_m = ns["override_candidates"](c)
    check("M5 ★ 候选去掉状态过滤（旧实现）⇒ 已定档/已否决样本占满首页（变异被抓住）",
          len(rows_m) == 3, [r["text"] for r in rows_m])


# ══════════════════════════════════════════════════════════════════
# F. 种子提交失败可见（seed_registry）
# ══════════════════════════════════════════════════════════════════
class _BadCommit:
    def commit(self):
        raise sqlite3.OperationalError("disk I/O error")

    def execute(self, *a, **k):
        return self

    def executemany(self, *a, **k):
        return self

    def fetchone(self):
        return None

    def fetchall(self):
        return []


def _seed_all(ns, conn):
    for fn in ("seed_builtin", "seed_sysadmin", "seed_http_tools", "seed_skills",
               "seed_zhiyuan_legacy", "seed_graph_db_tools", "seed_sysml_check_tools",
               "seed_alert_rules"):
        if fn in ns:
            ns[fn] = lambda c: {}
    ns.pop("_cr", None)
    try:
        import core.capability_registry as _cr
        ns["_cr"] = _cr
    except Exception:
        pass
    return ns["seed_all"](conn)


def sec_f():
    from services import seed_registry as sr
    res = _seed_all(dict(sr.__dict__), _BadCommit())
    check("F1 commit 失败写进结果（调用方能看出本轮没落盘）",
          "_commit_error" in res and "disk I/O error" in str(res["_commit_error"]), res)
    ok_res = _seed_all(dict(sr.__dict__), type("C", (), {"commit": lambda self: None,
                                                         "execute": lambda *a, **k: None,
                                                         "executemany": lambda *a, **k: None})())
    check("F1b 提交成功不产生伪错误键", "_commit_error" not in ok_res, ok_res)
    ns, _ = load_mod("services/seed_registry.py", "_sr_m6", lambda s: s.replace(
        'results["_commit_error"] = "%s: %s" % (type(e).__name__, str(e)[:160])', "pass"))
    res_m = _seed_all(ns, _BadCommit())
    check("M6 ★ 旧 `except: pass` ⇒ 提交失败仍报 ok（变异被抓住）",
          "_commit_error" not in res_m, res_m)


# ══════════════════════════════════════════════════════════════════
# G. 降级冷却不碰 embedder（semantic）
# ══════════════════════════════════════════════════════════════════
class _FakeEmbedder:
    def __init__(self, version="v1"):
        self.version = version
        self.calls = 0

    def embed_with_version(self, texts, batch_size=0):
        self.calls += 1
        return [[1.0, 0.0] for _ in texts], self.version


def _dense(mod, version):
    ed = _FakeEmbedder(version)
    holder = {"embeds": 0}

    class Fake:
        def _ensure_embedder(self):
            return ed

        def _embed_candidates(self, _ed, texts):
            holder["embeds"] += 1
            return [[1.0, 0.0] for _ in texts], version

    out = _get(mod, "SemanticSearch")._rank_dense(
        Fake(), "q", [("id1", "文本一"), ("id2", "文本二")])
    return out, ed.calls


def sec_g():
    from services import semantic as sm
    out, emb = _dense(sm, "bigram-tf")
    check("G1 候选已是 bigram 降级 ⇒ 不再为 query 调 embedder（0 次）",
          out is None and emb == 0, (out, emb))
    out2, emb2 = _dense(sm, "v1")
    check("G1b 正常版本仍照常向量化 query 并给出排序", emb2 == 1 and out2 and out2[0][0] > 0,
          (emb2, out2))
    ns, _ = load_mod("services/semantic.py", "_sm_m7", lambda s: s.replace(
        '            if version == "bigram-tf":\n                return None\n', ""))
    out_m, emb_m = _dense(ns, "bigram-tf")
    check("M7 ★ 降级仍调 embedder（旧实现）⇒ 冷却期每次请求都打一次失败往返（变异被抓住）",
          emb_m == 1, emb_m)


# ══════════════════════════════════════════════════════════════════
# H. 证据优先于自报（requirement_checks）
# ══════════════════════════════════════════════════════════════════
def _assemble(mod, verdict, conflicts=None, checks=None):
    payload = {"verdict": verdict, "items": [], "conflicts": conflicts or [],
               "checks": checks or []}
    return _get(mod, "assemble_result")(json.dumps(payload, ensure_ascii=False))["result"]["verdict"]


def sec_h():
    from services import requirement_checks as rc
    check("H1 模型自报 pass + 有冲突 ⇒ fail（不掩盖已发现的问题）",
          _assemble(rc, "pass", conflicts=[{"type": "missing_measure", "req_ids": ["R1"]}]) == "fail")
    check("H1b 模型自报 pass + check verdict=FAIL（大写）⇒ fail",
          _assemble(rc, "pass", checks=[{"verdict": "FAIL"}]) == "fail")
    check("H1c 模型自报 checked + to_verify ⇒ 不是 pass（保持「待人工」）",
          _assemble(rc, "checked", checks=[{"verdict": "To_Verify"}]) in ("checked", "insufficient"))
    ns, _ = load_mod("services/requirement_checks.py", "_rc_m8",
                     lambda s: s.replace("if conflicts or _fails or _self_fail:", "if _self_fail:"))
    check("M8 ★ 自报优先（旧实现）⇒ 自报 pass 压过冲突（变异被抓住）",
          _assemble(ns, "pass", conflicts=[{"type": "missing_measure", "req_ids": ["R1"]}]) != "fail")


# ══════════════════════════════════════════════════════════════════
# I. 截断后不再写放大（run_frame_store）
# ══════════════════════════════════════════════════════════════════
def _frame(t, d):
    return "event: %s\ndata: %s\n\n" % (t, json.dumps(d, ensure_ascii=False))


class _Ctx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *a, **k):
        return self

    def commit(self):
        pass


def _tee_run(mod):
    opens = {"n": 0}

    def factory():
        opens["n"] += 1
        return _Ctx()

    mod["append_frames"] = lambda c, rid, rows: len(rows)
    mod["mark_truncated"] = lambda c, rid: None
    tee = mod["FrameTee"](7, 7, conn_factory=factory, max_frames=2,
                          flush_frames=1, flush_interval_s=0.0)
    for i in range(2):
        tee.feed(_frame("stage", {"type": "stage", "name": "s%d" % i}))
    tee.feed(_frame("stage", {"type": "stage", "name": "trigger"}))   # 触发截断
    base = opens["n"]
    seqs = [tee.feed(_frame("stage", {"type": "stage", "name": "x%d" % i})) for i in range(30)]
    return tee, base, opens["n"], seqs


def sec_i():
    rfs, _ = load_mod("services/run_frame_store.py", "_rfs_real")
    tee, base, after, seqs = _tee_run(rfs)
    check("I1 截断后再喂 30 帧，连接工厂零新增（不再每帧 UPDATE+commit）",
          after == base, (base, after))
    check("I1b 后 30 帧仍全部记为 dropped 且不再分配 seq",
          tee.dropped == 31 and all(s == 0 for s in seqs), (tee.dropped, seqs[:5]))
    ns, _ = load_mod("services/run_frame_store.py", "_rfs_m9", lambda s: s.replace(
        "            if self._truncated:\n", "            if False:\n", 1))
    tee_m, base_m, after_m, _ = _tee_run(ns)
    check("M9 ★ 旧整段分支（已截断仍重跑）⇒ 每帧新开连接（变异被抓住）",
          after_m > base_m, (base_m, after_m))


# ══════════════════════════════════════════════════════════════════
# J. 导入器回退查名限定分支（sysml_importer）
# ══════════════════════════════════════════════════════════════════
def _fallback_sql(src: str):
    """从两个回退分支里取出**拼接后的 SQL 字面量**（相邻字符串由 Python 折叠）。"""
    import ast
    out = []
    for block in re.findall(
            r'if not (?:tgt|src):\s*\n(.*?)(?=\n\s*if not (?:tgt|src):|\n\s*if src and tgt:)',
            src, re.S):
        m = re.search(r'"SELECT(?:[^"\\]|\\.)*"(?:\s*"(?:[^"\\]|\\.)*")*', block)
        if not m:
            continue
        node = ast.parse("(" + m.group(0) + ")", mode="eval").body
        out.append(node.value)
    return out


def _run_fallback(sqls):
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE entities (id TEXT, name TEXT, status TEXT, branch TEXT)")
    c.executemany("INSERT INTO entities VALUES (?,?,?,?)",
                  [("E-OTHER", "需求甲", "reviewed", "release"),
                   ("E-DEV", "需求甲", "reviewed", "dev")])
    out = []
    for sql in sqls:
        sql = re.sub(r"\s+", " ", sql)
        out.append(c.execute(sql, ("需求甲",)).fetchone()[0])
    return out


def sec_j():
    src = open(_svos.path.join(_svroot, "services/sysml_importer.py"), encoding="utf-8").read()
    sqls = _fallback_sql(src)
    check("J1 端点半回退两条查询都命中 dev 分支（不被 release 同名实体截走）",
          len(sqls) == 2 and _run_fallback(sqls) == ["E-DEV", "E-DEV"], sqls)
    ns, msrc = load_mod("services/sysml_importer.py", "_si_m10",
                        lambda s: s.replace(" AND branch='dev'", ""))
    check("M10 ★ 旧查询不带 branch ⇒ 命中别的分支同名实体（变异被抓住）",
          _run_fallback(_fallback_sql(msrc)) == ["E-OTHER", "E-OTHER"],
          _run_fallback(_fallback_sql(msrc)))


# ══════════════════════════════════════════════════════════════════
# K. display_name 兜底兼容裸连接（task_queue）
# ══════════════════════════════════════════════════════════════════
def _agent_conn(row_factory=False):
    c = sqlite3.connect(":memory:")
    if row_factory:
        c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE agents (name TEXT, display_name TEXT, status TEXT)")
    c.execute("INSERT INTO agents VALUES ('design','工程建模方案设计Agent','active')")
    return c


def sec_k():
    from services.task_queue import resolve_agent_name
    check("K1 裸连接（tuple 行）也能按 display_name 解析",
          resolve_agent_name(_agent_conn(False), "工程建模方案设计Agent") == "design")
    check("K1b Row 连接结果一致",
          resolve_agent_name(_agent_conn(True), "工程建模方案设计Agent") == "design")
    ns, _ = load_mod("services/task_queue.py", "_tq_m11", lambda s: s.replace(
        "            except (TypeError, IndexError, KeyError):\n                _dn = row[0]",
        "            except (TypeError, IndexError, KeyError):\n                _dn = None"))
    check("M11 ★ 去掉 tuple 兜底 ⇒ 裸连接解析成空串（变异被抓住）",
          ns["resolve_agent_name"](_agent_conn(False), "工程建模方案设计Agent") == "")


# ══════════════════════════════════════════════════════════════════
# L. 报告 sections 元素类型过滤（report_tools）
# ══════════════════════════════════════════════════════════════════
def sec_l():
    from services.tools.report_tools import exec_report_tool
    with tempfile.TemporaryDirectory() as d:
        p = _svos.path.join(d, "r.md")
        got = None
        try:
            got = exec_report_tool("report_export", {"path": p, "sections": ["a", "b"]})
            raised = False
        except Exception:
            raised = True
        check("L1 非法 sections 元素 ⇒ 返回错误串而非抛异常",
              not raised and got and got.get("ok") is False, got)
        ok = exec_report_tool("report_export", {"path": p,
                                                "sections": [{"heading": "H", "body": "正文"}]})
        check("L1b 合法分节仍能导出（过滤不误伤）", ok.get("ok") is True, ok)
    ns, _ = load_mod("services/tools/report_tools.py", "_rt_m12", lambda s: s.replace(
        "    sections = [s for s in sections if isinstance(s, dict)] if sections else []\n", ""))
    try:
        ns["exec_report_tool"]("report_export", {"path": "x.md", "sections": ["a"]})
        raised_m = False
    except AttributeError:
        raised_m = True
    check("M12 ★ 去掉元素过滤 ⇒ AttributeError 逃出「异常不抛出」契约（变异被抓住）", raised_m)


# ══════════════════════════════════════════════════════════════════
# M. 单份 NAMING_RULES（sysml_lint_tools）
# ══════════════════════════════════════════════════════════════════
def sec_m():
    from services.tools import sysml_lint_tools as lt
    keys = {k for k, *_ in lt._DEF_PATTERNS}
    check("M1 NAMING_RULES 只有一份定义（无被覆盖的死代码）",
          open(_svos.path.join(_svroot, "services/tools/sysml_lint_tools.py"),
               encoding="utf-8").read().count("NAMING_RULES = {") == 1)
    check("M1b 规则键覆盖 _DEF_PATTERNS 全部元类（无孤儿键）",
          keys <= set(lt.NAMING_RULES), sorted(keys - set(lt.NAMING_RULES)))
    check("M1c 每个抽取键都拿得到正则", all(lt.NAMING_RULES[k][0] for k in keys))


# ══════════════════════════════════════════════════════════════════
# N. 种子脚本导入零副作用（seed_glossary_capability）
# ══════════════════════════════════════════════════════════════════
def sec_n():
    src = open(_svos.path.join(_svroot, "services/seed_glossary_capability.py"),
               encoding="utf-8").read()
    with tempfile.TemporaryDirectory() as d:
        old = _svos.getcwd()
        try:
            _svos.chdir(d)
            ns = {"__name__": "not_main", "__file__": "seed_glossary_capability.py"}
            exec(compile(src, "seed_glossary_capability.py", "exec"), ns)
            created = _svos.path.exists(_svos.path.join(d, "mbse.db"))
        finally:
            _svos.chdir(old)
    check("N1 import 即执行（旧脚本形态）已消除：临时目录不产生 mbse.db", not created)
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE glossary (user_term, canonical_term, domain, intent, boost, "
              "description, kind, active, provenance)")
    n = ns["seed"](c)
    c.commit()
    check("N1b seed(conn) 仍写入 15 条词条（行为保留）",
          n == 15 and c.execute("SELECT COUNT(*) FROM glossary").fetchone()[0] == 15, n)
    bad = src.replace('if __name__ == "__main__":\n    main()', 'main("mbse.db")')
    with tempfile.TemporaryDirectory() as d:
        old = _svos.getcwd()
        try:
            _svos.chdir(d)
            ns_m = {"__name__": "not_main", "__file__": "x.py"}
            try:
                exec(compile(bad, "x.py", "exec"), ns_m)
            except Exception:
                pass
            created_m = _svos.path.exists(_svos.path.join(d, "mbse.db"))
        finally:
            _svos.chdir(old)
    check("M13 ★ 恢复模块级 main() ⇒ import 即建库写盘（变异被抓住）", created_m)


# ══════════════════════════════════════════════════════════════════
# O. unattributed_gap 循环外一次（config_proposal）
# ══════════════════════════════════════════════════════════════════
def _gap_settings(cp):
    s = dict(cp.get_settings())
    s.update({"enabled": True, "unattributed_min": 3, "min_occurrences": 1,
              "prompt_min_occurrences": 1, "max_proposals": 20})
    return s


def sec_o():
    from services import config_proposal as cp
    settings = _gap_settings(cp)
    no_pat = {"unattributed_sessions": {"count": 9}, "first_bad_patterns": []}
    d1 = cp.propose_from_patterns(no_pat, settings=settings)
    gaps = [d for d in d1 if d["rule"] == "unattributed_gap"]
    check("O1 零模式 + 有缺口 ⇒ 仍产出埋点提案（原实现永不触发）",
          len(gaps) == 1, [d["rule"] for d in d1])
    with_pat = {"unattributed_sessions": {"count": 9},
                "first_bad_patterns": [{"source": "x", "intent": "y", "kind": "z",
                                        "actor": "a", "count": 5}]}
    d2 = cp.propose_from_patterns(with_pat, settings=settings)
    gaps2 = [d for d in d2 if d["rule"] == "unattributed_gap"]
    check("O1b 有模式时也只一条，且指纹与零模式时相同（不随模式排序漂移）",
          len(gaps2) == 1 and gaps2[0]["fingerprint"] == gaps[0]["fingerprint"],
          [(g["fingerprint"][:8], g.get("_pattern")) for g in gaps2])
    check("O1c 缺口提案不带无关模式的伪证据（_pattern 为空）",
          gaps2[0].get("_pattern") is None, gaps2[0].get("_pattern"))
    ns, _ = load_mod("services/config_proposal.py", "_cp_m13",
                     lambda s: s.replace("_gap_rule = next(", "_gap_rule = None and next("))
    d_m = ns["propose_from_patterns"](no_pat, settings=settings)
    check("M14 ★ 缺口规则不发射（旧：只在循环内）⇒ 零模式场景彻底丢失（变异被抓住）",
          not [d for d in d_m if d["rule"] == "unattributed_gap"],
          [d["rule"] for d in d_m])


def main():
    print("=" * 78)
    print("门禁：services 定向扫描 high 第十批（A 组 15 条 + 14 组变异）")
    print("=" * 78)
    for title, fn in (("A 分派统计一次取", sec_a),
                      ("B 重派指令不被截断", sec_b),
                      ("C 能力标记行首语义", sec_c),
                      ("D 配置历史结构化", sec_d),
                      ("E override 候选待审", sec_e),
                      ("F 种子提交失败可见", sec_f),
                      ("G 降级不碰 embedder", sec_g),
                      ("H 证据优先于自报", sec_h),
                      ("I 帧截断不放大", sec_i),
                      ("J 导入回退分支隔离", sec_j),
                      ("K 裸连接名解析", sec_k),
                      ("L 报告分节类型过滤", sec_l),
                      ("M 单份命名规则", sec_m),
                      ("N 种子导入零副作用", sec_n),
                      ("O 缺口提案全局一次", sec_o)):
        print("\n[%s]" % title)
        fn()
    print("\n" + "=" * 78)
    print("结果：%d PASS / %d FAIL" % (PASS, FAIL))
    if FAIL:
        print("存在失败项 —— 修复未达契约或变异未被抓住。")
        sys.exit(1)
    print("全部通过 —— A 组 15 条（统计复用/截断保指令/标记协议/结构化回滚/候选待审/"
          "提交失败可见/降级短路/证据优先/截断记账/分支隔离/裸连接兜底/分节过滤/"
          "单份规则/导入无副作用/缺口全局一次）。")


if __name__ == "__main__":
    main()
