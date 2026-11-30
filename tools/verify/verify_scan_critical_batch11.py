# -*- coding: utf-8 -*-
"""verify_scan_critical_batch11.py —— 全仓 OCR 第 11 批 critical/high 修复门禁。

来源：`docs/ocr_scan_rest_2026-11-30.json`（1648 文件 / 891 条）。
逐条读实现后确认的真缺陷（不是照抄 OCR 意见）：

  A `verify_team_default.js`  extraction anchor 漂移（'let lastTeam = null;' 已不存在）
     ⇒ 脚本每次 exit(1)，从未验证过任何东西；且产品移除"主动选自动"，旧预期也过期。
  B `verify_ux_four_fixes.js` 期望值用 getHours()（宿主机时区）⇒ 非北京机器假红/假绿；
     另缺 sysmlViewsUsable 桩 ⇒ ①组 ReferenceError 早退，②根本跑不到。
  C `19-governance.js` pending 分支引用未定义 `dup_id` ⇒ 整个待确认列表显示"加载失败"。
  D `09-impact.js` inline handler 写 `window.__simState`，而状态是模块顶层 let，未挂 window。
  E `view_engine_template.html` `JSON.stringify(n)` 的裸双引号提前闭合 onclick 属性。
  F `58-alternatives.js` 全仓没有 escapeHtml；恒等 fallback 让工具/模型输出原样进 innerHTML。
  G `services/artifact_materializer.py` 写侧允许 str 原样、读侧一律 json.loads 失败⇒{}（静默丢内容）；
     MAX(artifact_idx) 每件查一次；二次物化无幂等；run_id/task_key 形参从未使用。

判据：源码形态 + 内存库真跑 + 每组变异自证（把修复换回旧写法，对应断言必须翻红）。
只写内存库，不碰生产库。运行：`python tools/verify/verify_scan_critical_batch11.py`
"""
import inspect
import json
import os
import sqlite3
import sys

_SVROOT = os.path.dirname(os.path.abspath(__file__))
while _SVROOT and not os.path.isdir(os.path.join(_SVROOT, "tools")):
    _SVROOT = os.path.dirname(_SVROOT)
if _SVROOT and _SVROOT not in sys.path:
    sys.path.insert(0, _SVROOT)

_ok = 0
_fail = 0


def check(name, cond, detail=""):
    global _ok, _fail
    if cond:
        _ok += 1
        print("  [PASS] %s%s" % (name, ("  " + str(detail)) if detail else ""))
    else:
        _fail += 1
        print("  [FAIL] %s  %s" % (name, detail))


def read(rel):
    with open(os.path.join(_SVROOT, rel.replace("/", os.sep)), encoding="utf-8") as f:
        return f.read()


def mutated(src, old, new, label):
    """变异必须真的改到被测文本，否则「判据抓到」是假象。"""
    if src.count(old) < 1:
        raise AssertionError("变异锚点未命中: %s | %s" % (label, old[:70]))
    out = src.replace(old, new, 1)
    check("%s 变异体真的改到了被测本体" % label, out != src)
    return out


print("=" * 78)
print("全仓 OCR 第 11 批 critical/high 修复门禁")
print("=" * 78)

# ── A 团队默认门禁 ────────────────────────────────────────────────────────
team = read("tools/verify/verify_team_default.js")
check("A1 提取锚点跟随当前实现", 'src.indexOf("let lastTeam = \'\';")' in team)
check("A2 window 桩已补（本会话绑定优先）", "'window', codeArg" in team and "_convMainAgent: bound" in team)
check("A3 空串记录的新契约（回落第一团队）", "空串记录（历史残留）→ 忽略并回落第一个团队" in team)
check("A4 变异自证：去掉会话绑定优先", "mutCode !== code && decideWith(mutCode" in team)
a_mut = mutated(team, 'src.indexOf("let lastTeam = \'\';")',
                "src.indexOf('let lastTeam = null;')", "A")
check("A5 变异：旧锚点回退后提取必失败", "let lastTeam = null;" in a_mut and "let lastTeam = '';" not in a_mut.split("const i =")[1][:80])

# ── B 北京时间门禁 ────────────────────────────────────────────────────────
ux = read("tools/verify/verify_ux_four_fixes.js")
want_block = ux[ux.find("const bj = new Date"):ux.find("const probe", ux.find("const bj = new Date"))]
check("B1 期望值显式 UTC+8", "new Date(expect.getTime() + 8 * 3600 * 1000)" in want_block
      and "getUTCHours()" in want_block and "getHours()" not in want_block)
check("B2 非当天日期前缀不误判（比时间尾）", "got.endsWith(want)" in ux)
check("B3 时区变异自证（强制 America/New_York）", "America/New_York" in ux and "tzProof" in ux)
check("B4 sysmlViewsUsable 桩补上（①组不再早退）", "function sysmlViewsUsable(){return false;}" in ux)
check("B5 exec_subject 四来源判据已同步", '"team_route" if' in ux and '"manual" if team' in ux)
b_mut = mutated(ux, "getUTCHours()", "getHours()", "B")
b_block = b_mut[b_mut.find("const bj = new Date"):b_mut.find("const probe", b_mut.find("const bj = new Date"))]
check("B6 变异：退回宿主本地时区后 B1 必翻红",
      "getUTCHours()" not in b_block and "getHours()" in b_block)

# ── C 待确认列表未定义变量 ────────────────────────────────────────────────
gov = read("static/js/mods/19-governance.js")
check("C1 坏引用已消失", "esc(dup_id.slice(0,10))" not in gov)
check("C2 使用行内 d.dup_id", "esc(d.dup_id.slice(0,10))" in gov)
c_mut = mutated(gov, "esc(d.dup_id.slice(0,10))", "esc(dup_id.slice(0,10))", "C")
check("C3 变异：恢复未定义引用后 C1 必翻红", "esc(dup_id.slice(0,10))" in c_mut)

# ── D inline handler 的 window 引用 ───────────────────────────────────────
imp = read("static/js/mods/09-impact.js")
check("D1 显式挂 window（对象身份不变）", "window.__simState = _simState;" in imp)
check("D2 三处 inline handler 仍走 window", imp.count("window.__simState.changes[") >= 3)
d_mut = mutated(imp, "window.__simState = _simState;", "/* removed */", "D")
check("D3 变异：删掉挂载后 D1 必翻红", "window.__simState = _simState;" not in d_mut)

# ── E 图模板 onclick 属性安全 ────────────────────────────────────────────
tpl = read("tools/view_engine_template.html")
check("E1 属性安全 helper 定义", "function attrJson(v){" in tpl)
for frag in ("\\\\u0026", "\\\\u003c", "\\\\u003e", "&quot;", "&#39;"):
    check("E2 helper 覆盖 %s" % frag, frag in tpl)
check("E3 四处 onclick 全改走 attrJson", tpl.count("showDetail(${attrJson(n)})") == 4,
      "hits=%d" % tpl.count("showDetail(${attrJson(n)})"))
check("E4 裸 JSON.stringify 已清零", "JSON.stringify(n).replace" not in tpl)
e_mut = mutated(tpl, "showDetail(${attrJson(n)})",
                "showDetail(${JSON.stringify(n).replace(/</g,'\\\\u003c')})", "E")
check("E5 变异：恢复裸序列化后 E4 必翻红", "JSON.stringify(n).replace" in e_mut)

# ── F 恒等转义兜底 ────────────────────────────────────────────────────────
alt = read("static/js/mods/58-alternatives.js")
_alt_code = [l for l in alt.splitlines() if "escapeHtml" in l and not l.strip().startswith("//")]
check("F1 全仓不存在的 escapeHtml 代码引用已清零（注释里的说明不算）", not _alt_code, str(_alt_code))
check("F2 两处改用全局唯一真源", alt.count("globalThis.esc") == 2)
check("F3 缺脚本时显式报错（不用恒等兜底）", alt.count("throw new Error('01-core.js 必须先加载") == 2)
f_mut = mutated(alt, "const esc = globalThis.esc;",
                "const esc = (typeof escapeHtml === 'function') ? escapeHtml : (s => String(s==null?'':s));", "F")
check("F4 变异：恢复恒等 fallback 后 F1/F2 必翻红",
      "escapeHtml" in f_mut and f_mut.count("globalThis.esc") == 1)

# ── G 产物物化：真内存库跨边界 ────────────────────────────────────────────
from services import artifact_materializer as AM  # noqa: E402

conn = sqlite3.connect(":memory:")
conn.row_factory = sqlite3.Row
conn.executescript("""
CREATE TABLE subtask_artifacts(id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL,
 task_key TEXT NOT NULL, artifact_idx INTEGER DEFAULT 0, kind TEXT DEFAULT '', title TEXT DEFAULT '',
 content_json TEXT DEFAULT '{}', materialized INTEGER DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE artifacts(id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id INTEGER, message_id INTEGER,
 project_id TEXT, kind TEXT, title TEXT, preview_type TEXT, preview_content TEXT, meta TEXT,
 source TEXT, created_by TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE conversations(id INTEGER PRIMARY KEY, project_id TEXT DEFAULT '');
INSERT INTO conversations(id,project_id) VALUES(9,'');
""")
arts = [
    {"kind": "report", "title": "R", "content_json": {"markdown": "# 报告\n正文"}},
    {"kind": "doc", "title": "D", "content_json": "一段普通文本，不是 JSON"},
    {"kind": "req", "title": "Q", "content_json": ["a", "b"]},
]
refs = AM.store(conn, 77, "t1", arts)
check("G1 三种形态都能 round-trip", refs == ["subtask://77/t1/a1", "subtask://77/t1/a2", "subtask://77/t1/a3"])
for ref, art in zip(refs, arts):
    got = AM.resolve(conn, ref)["content_json"]
    check("G2 %s 内容原样读回" % art["kind"], got == art["content_json"], str(got)[:60])


class Counting(object):
    def __init__(self, c):
        self.c = c
        self.n = 0

    def execute(self, sql, *a, **kw):
        if "SELECT MAX(artifact_idx)" in sql:
            self.n += 1
        return self.c.execute(sql, *a, **kw)

    def commit(self):
        self.c.commit()


cnt = Counting(conn)
AM.store(cnt, 88, "t2", [{"kind": "doc", "title": str(i), "content_json": "x"} for i in range(5)])
check("G3 N+1 已消除（5 件只查 1 次 MAX）", cnt.n == 1, "实际 %d 次" % cnt.n)

n1 = AM.materialize_to_conversation(conn, 77, "t1", refs[0], 9, 9001)
n2 = AM.materialize_to_conversation(conn, 77, "t1", refs[0], 9, 9001)
wrong = AM.materialize_to_conversation(conn, 78, "t1", refs[0], 9, 9001)
narts = conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
check("G4 幂等 + 跨 run ref 被拒", (n1, n2, wrong, narts) == (1, 0, 0, 1),
      "got=%s" % ((n1, n2, wrong, narts),))

# G 变异：把读侧换回旧「失败即 {}」，同一条裸文本必须丢内容（判据承重）
old_src = inspect.getsource(AM.resolve)
g_mut_src = old_src.replace('d["content_json"] = _deserialize_content(d.get("content_json"))',
                            'd["content_json"] = _old_read(d.get("content_json"))')
check("G5 变异体真的改到了被测函数", g_mut_src != old_src)


def _old_read(raw):
    """旧读侧行为：json.loads 失败即 {}，用来证明 G2 判据承重。"""
    try:
        return json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}


ns = dict(AM.__dict__)
ns["_old_read"] = _old_read
exec(compile(g_mut_src, "<mutant-resolve>", "exec"), ns)
g_mut_fn = ns["resolve"]
check("G6 变异：旧读侧把裸文本吞成 {}（判据承重）",
      g_mut_fn(conn, refs[1])["content_json"] == {}, str(g_mut_fn(conn, refs[1])["content_json"]))
check("G7 基线：现实现读得出同一条裸文本",
      AM.resolve(conn, refs[1])["content_json"] == arts[1]["content_json"])

# ── H 门禁自己把生产评测集当夹具删（本批全量 pr 跑出来的真缺陷）──────────
import hashlib  # noqa: E402
import subprocess  # noqa: E402

oe_src = read("tools/verify/verify_online_eval_loop.py")
check("H1 qrels 夹具指向 tmp 副本",
      'QRELS = os.path.join(ROOT, "tmp", "_gate_online_eval_qrels.jsonl")' in oe_src)
check("H2 五处 promote 全部显式传 qrels_path", oe_src.count("qrels_path=QRELS") == 5,
      "hits=%d" % oe_src.count("qrels_path=QRELS"))
check("H3 按 queue_id 区间一刀切清理生产文件的块已删", "1 <= qid <= 10000" not in oe_src)
h_mut = mutated(oe_src,
                'QRELS = os.path.join(ROOT, "tmp", "_gate_online_eval_qrels.jsonl")',
                'QRELS = os.path.join(ROOT, "tools", "eval", "qrels.jsonl")', "H")
check("H4 变异：恢复生产路径后 H1 必翻红", '"tools", "eval", "qrels.jsonl"' in h_mut)

_prod_qrels = os.path.join(_SVROOT, "tools", "eval", "qrels.jsonl")
_before = hashlib.sha256(open(_prod_qrels, "rb").read()).hexdigest()
_run = subprocess.run([sys.executable, os.path.join(_SVROOT, "tools", "verify",
                                                   "verify_online_eval_loop.py")],
                      capture_output=True, timeout=180)
_after = hashlib.sha256(open(_prod_qrels, "rb").read()).hexdigest()
check("H5 真跑一次该门禁：rc=0 且生产 qrels 逐字节不变",
      _run.returncode == 0 and _before == _after,
      "rc=%d qrels_changed=%s" % (_run.returncode, _before != _after))

# ── I services 定向扫描（121 文件 / 639 条）里三条明确 critical ───────────
from services import job_queue as JQ  # noqa: E402
from services import rag_rerank as RR  # noqa: E402
from services.tools import file_tools as FT  # noqa: E402

jq_src = read("services/job_queue.py")
check("I1 未注册 kind 的提示不再调用 str.sorted",
      '",".join(sorted(_HANDLERS))' in jq_src and '",".sorted(' not in jq_src)
_real_conn, _real_report = JQ._conn, JQ.report
_seen = {}


def _fake_conn():
    return object()


def _fake_report(conn, jid, ok, **kw):
    _seen.update({"ok": ok, "error": kw.get("error", "")})


JQ._conn, JQ.report = _fake_conn, _fake_report
try:
    JQ._run_one({"id": 1, "kind": "never_registered", "payload": "{}"})
finally:
    JQ._conn, JQ.report = _real_conn, _real_report
check("I2 真跑未注册 kind：报可读错误而非 AttributeError",
      _seen.get("ok") is False and "没有注册" in _seen.get("error", "")
      and "AttributeError" not in _seen.get("error", ""), str(_seen)[:120])
i1_mut = mutated(jq_src, '",".join(sorted(_HANDLERS))', '",".sorted(_HANDLERS)', "I1")
check("I3 变异：旧写法回退后 I1 必翻红", '",".sorted(_HANDLERS)' in i1_mut)

rr_src = read("services/rag_rerank.py")
check("I4 max 带 default=0", "default=0)" in rr_src and "mx = max(docs.count" not in rr_src)
_empty_hits = [{"source_doc": ""} for _ in range(5)]
try:
    _rr = RR.needs_rerank(_empty_hits)
    _rr_ok = isinstance(_rr, tuple) and len(_rr) == 2
except Exception as e:
    _rr_ok = False
    _rr = "%s: %s" % (type(e).__name__, e)
check("I5 真跑：5 条空来源不再抛异常", _rr_ok, str(_rr)[:90])
check("I6 非回归：单文档垄断仍能识别", RR.needs_rerank(
    [{"source_doc": "A" if i < 4 else "B"} for i in range(5)])[0] is True)
i2_mut = mutated(rr_src, "max((docs.count(d) for d in set(docs) if d), default=0)",
                 "max(docs.count(d) for d in set(docs) if d)", "I2")
check("I7 变异：去掉 default 后 I4 必翻红", "default=0)" not in i2_mut)

ft_src = read("services/tools/file_tools.py")
check("I8 非条目（error/note）原样保留", 'if "name" not in sub:' in ft_src)
import tempfile  # noqa: E402

_tmpdir = tempfile.mkdtemp(prefix="gate_ft_")
os.mkdir(os.path.join(_tmpdir, "child"))
_real_listdir = FT.os.listdir
_calls = {"n": 0}


def _listdir(path):
    if str(path).endswith("child"):
        raise PermissionError("gate fixture")
    return _real_listdir(path)


FT.os.listdir = _listdir
try:
    _listing = FT._fmt_list(_tmpdir, True)
finally:
    FT.os.listdir = _real_listdir
check("I9 真跑：子目录不可读时错误条目可见且不 KeyError",
      any(isinstance(e, dict) and "error" in e for e in _listing), str(_listing)[:120])
i3_mut = mutated(ft_src, 'if "name" not in sub:', 'if False:', "I3")
check("I10 变异：去掉守卫后 I8 必翻红", 'if "name" not in sub:' not in i3_mut)

# ── J HIL 批次全拒绝后仍执行原 payload（services 定向扫描 critical）──────
import agent.pipeline as AP  # noqa: E402
from services import hil_service as HS  # noqa: E402

hil_src = read("services/hil_service.py")
check("J1 有批次与无批次已分开建模", "_had_batch = bool(_items)" in hil_src
      and "if _had_batch:" in hil_src)


class _FakeConn(object):
    def execute(self, *a, **kw):
        return self

    def fetchone(self):
        return None

    def commit(self):
        pass


class _FakePipe(object):
    calls = []

    def _exec_tool_call(self, tool, args):
        self.calls.append((tool, args))
        return {"ok": True, "result": "不该发生"}


_orig_pipe = AP.AgentPipeline
AP.AgentPipeline = _FakePipe
_conf = {
    "id": 42, "action": "save_artifact", "payload": {"name": "绝不执行"},
    "agent_id": "a", "conversation_id": 7,
    "batch_items": json.dumps([
        {"tool": "save_artifact", "args": {"name": "A"}, "decision": "reject"},
        {"tool": "save_artifact", "args": {"name": "B"}, "result": "OK 已执行"},
    ]),
}
try:
    _hil = HS.execute_confirmation(_FakeConn(), _conf)
finally:
    AP.AgentPipeline = _orig_pipe
check("J2 真跑：全拒绝/已回执的批次零工具调用",
      len(_FakePipe.calls) == 0, str(_FakePipe.calls)[:120])
check("J3 收口为 no-op 而非 exec_error",
      _hil.get("ok") is True and "未执行任何写操作" in str(_hil.get("result")), str(_hil)[:140])
j_mut = mutated(hil_src, "if _had_batch:", "if False:", "J")
check("J4 变异：去掉批次守卫后 J1 必翻红", "if _had_batch:" not in j_mut)

print("-" * 78)
print("合计 %d 项（PASS %d / FAIL %d）" % (_ok + _fail, _ok, _fail))
sys.exit(1 if _fail else 0)
