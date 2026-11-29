# -*- coding: utf-8 -*-
"""ocr scan（core 批）critical/high 的修复门禁。

  A. code_guard：别名 / from-import / 同前缀兄弟函数 / open 关键字参数 / mode 非字面量 /
     破坏性调用 + 绝对路径 —— 六类绕过必须全部阻断，且不得误杀合法用法
  B. ingest_gate.set_gate_mode：必须如实返回是否持久化成功（原来恒定 True）
  C. ingest_gate 父类解析：子行先于父行时 subClassOf 不得丢
  D. watchdog.mark_stuck：写 alert_events 必须真的落行（原来列名不存在，恒 0 且静默）

运行：
    .venv/Scripts/python.exe -X utf8 tools/verify/verify_scan_core_fixes.py
"""
import os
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


# ══════════════════════════════════════════════════════════════════════
# A. code_guard
# ══════════════════════════════════════════════════════════════════════
from core.code_guard import audit_code  # noqa: E402

_blocked = [
    ("import os as o\no.system('calc')", "A1 别名 `import os as o` 的 o.system 被阻断"),
    ("from os import system\nsystem('calc')", "A2 from-import 裸名 system 被阻断"),
    ("import os\nos.execvp('ls', ['ls'])", "A3 os.execvp（同前缀兄弟）被阻断"),
    ("import os\nos.spawnv(0, 'x', [])", "A4 os.spawnv（同前缀兄弟）被阻断"),
    ('open(file="/etc/passwd", mode="w")', "A5 open 关键字参数 + 绝对路径写被阻断"),
    ('m = "w"\nopen("/etc/passwd", m)', "A6 mode 非字面量 ⇒ 按可能写阻断"),
    ('import os\nos.remove("/etc/passwd")', "A7 破坏性调用 + 绝对路径被阻断"),
]
for code, tag in _blocked:
    r = audit_code(code)
    check(tag, r["ok"] is False, f"ok={r['ok']} blocks={[b['rule'] for b in r['blocks']]}")

_allowed = [
    ('open("data/x.txt", "w")', "A8 沙箱内相对路径写仍放行（不误杀正常能力）"),
    ('open("data/x.txt")', "A9 相对路径只读放行"),
    ('from os.path import join\njoin("a", "b")', "A10 os.path.join 不被误杀"),
    ('import os\nprint(os.getcwd())', "A11 os.getcwd 不被误杀"),
]
for code, tag in _allowed:
    r = audit_code(code)
    check(tag, r["ok"] is True, f"ok={r['ok']} blocks={[b['rule'] for b in r['blocks']]}")

_r = audit_code('open("/etc/passwd")')
check("A12 只读绝对路径仍为告警级（不是阻断，纵深防御口径不变）",
      _r["ok"] is True and any(w["rule"] == "abs_path_read" for w in _r["warns"]),
      str(_r))


# ══════════════════════════════════════════════════════════════════════
# B. set_gate_mode 必须如实返回
# ══════════════════════════════════════════════════════════════════════
from core.domain.ingest_gate import GATE_MODE_KEY, set_gate_mode  # noqa: E402


def _settings_conn():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    c.commit()
    return c


_c = _settings_conn()
_ok1 = set_gate_mode(_c, "enforce")
_val = _c.execute("SELECT value FROM settings WHERE key=?", (GATE_MODE_KEY,)).fetchone()
check("B1 正常写入返回 True 且真的落库", _ok1 is True and _val and _val[0] == "enforce",
      f"ok={_ok1} val={_val}")
_c2 = _settings_conn()
_c2.execute("INSERT INTO settings (key, value) VALUES (?, 'warn')", (GATE_MODE_KEY,))
_c2.commit()
_ok2 = set_gate_mode(_c2, "enforce")
_val2 = _c2.execute("SELECT value FROM settings WHERE key=?", (GATE_MODE_KEY,)).fetchone()
check("B2 已有行时走 upsert 覆盖成功", _ok2 is True and _val2 and _val2[0] == "enforce",
      f"ok={_ok2} val={_val2}")


class _BadConn:
    """所有写语句都失败（模拟只读库 / 缺表）。"""

    def execute(self, sql, params=()):
        raise sqlite3.OperationalError("attempt to write a readonly database")

    def commit(self):
        pass

    def rollback(self):
        pass


check("B3 持久化失败必须返回 False（旧实现吞异常后仍 return True）",
      set_gate_mode(_BadConn(), "enforce") is False)
check("B4 非法模式值返回 False", set_gate_mode(_settings_conn(), "bogus") is False)


# ══════════════════════════════════════════════════════════════════════
# C. 父类解析与行顺序无关
# ══════════════════════════════════════════════════════════════════════
from core.domain.ingest_gate import _load_data_graph  # noqa: E402
from core import ns as _ns  # noqa: E402


def _ont_conn(child_first=True):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE ontology_types (id INTEGER PRIMARY KEY, name TEXT, "
              "parent_id INTEGER, updated_at TEXT DEFAULT '')")
    c.execute("CREATE TABLE entities (id TEXT, entity_type TEXT, properties TEXT, "
              "branch TEXT, status TEXT, project_id TEXT DEFAULT '')")
    c.execute("CREATE TABLE relations (id INTEGER PRIMARY KEY, source_id TEXT, target_id TEXT, "
              "relation_type TEXT, status TEXT, branch TEXT)")
    c.execute("CREATE TABLE triples (id INTEGER PRIMARY KEY, subject_id TEXT, subject_name TEXT, "
              "predicate TEXT, object_id TEXT, object_value TEXT, object_type TEXT, "
              "status TEXT, branch TEXT)")
    if child_first:
        c.execute("INSERT INTO ontology_types (id,name,parent_id) VALUES (2,'Child',1)")
        c.execute("INSERT INTO ontology_types (id,name,parent_id) VALUES (1,'Parent',NULL)")
    else:
        c.execute("INSERT INTO ontology_types (id,name,parent_id) VALUES (1,'Parent',NULL)")
        c.execute("INSERT INTO ontology_types (id,name,parent_id) VALUES (2,'Child',1)")
    c.commit()
    return c


for _order, _tag in ((True, "C1 子行先返回时 subClassOf 仍建立"),
                     (False, "C2 父行先返回时 subClassOf 建立（正对照）")):
    _g = _load_data_graph(_ont_conn(_order))
    _want = (str(_ns.class_uri("Child")), str(_ns.RDFS_NS + "subClassOf"),
             str(_ns.class_uri("Parent")))
    _got = {(str(s), str(p), str(o)) for s, p, o in _g}
    check(_tag, _want in _got, f"triples={len(_g)} got={sorted(_got)[:3]}")


# ══════════════════════════════════════════════════════════════════════
# D. watchdog.mark_stuck 真的落行
# ══════════════════════════════════════════════════════════════════════
from core.events.watchdog import mark_stuck  # noqa: E402


def _alert_conn(with_note=True):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    cols = ("id INTEGER PRIMARY KEY AUTOINCREMENT, rule_id INTEGER DEFAULT 0, "
            "rule_name TEXT DEFAULT '', run_id INTEGER DEFAULT 0, flow_name TEXT DEFAULT '', "
            "metric TEXT DEFAULT '', actual REAL DEFAULT 0, threshold REAL DEFAULT 0, "
            "operator TEXT DEFAULT '', level TEXT DEFAULT 'warning', "
            "status TEXT DEFAULT 'open', created_at TEXT DEFAULT CURRENT_TIMESTAMP")
    if with_note:
        cols += ", note TEXT DEFAULT ''"
    c.execute("CREATE TABLE alert_events (%s)" % cols)
    c.commit()
    return c


_c = _alert_conn(True)
_n = mark_stuck(_c, [{"id": 42, "source": "s", "state": "ready", "mode": "m",
                      "actor": "a", "title": "卡住的工单"}])
_rows = _c.execute("SELECT rule_name, metric, level, status, note FROM alert_events").fetchall()
check("D1 mark_stuck 真的写入 alert_events（旧实现列名不存在，恒 0 且静默）",
      _n == 1 and len(_rows) == 1, f"n={_n} rows={len(_rows)}")
check("D2 写入内容含工单 id（可追溯）",
      bool(_rows) and "42" in (_rows[0]["note"] or ""), str(dict(_rows[0]) if _rows else {}))

_c = _alert_conn(False)
_n = mark_stuck(_c, [{"id": 7, "title": "老库无 note 列"}])
_rows = _c.execute("SELECT COUNT(*) FROM alert_events").fetchone()[0]
check("D3 老库缺 note 列时降级不崩且仍留痕", _n == 1 and _rows == 1, f"n={_n} rows={_rows}")


print("")
print("=== %d PASS / %d FAIL ===" % (OK, FAIL), flush=True)
if FAIL:
    print("\n失败明细：")
    for st, tag, detail in RESULTS:
        if st == "FAIL":
            print("  - %s  %s" % (tag, detail))
sys.exit(1 if FAIL else 0)
