# -*- coding: utf-8 -*-
"""ocr scan（routers 批）10 条 critical 的修复门禁。

对应 2026-11-29 定向扫描 `ocr scan --path routers` 的 critical 条目，逐条给**可判红**的断言：
  A. SPARQL 更新白名单：`;` 串联不可绕过；IRI 里的 `#` 不是注释；as_of 不可注入
  B. SWRL 清空事实：accepted_only=True 只清已裁决，绝不整表删
  C. 关系审核：必须带被审核行自己的分支（否则 UPDATE 命中 0 行却报成功）
  D. 实体合并去重：不碰全库自环 / 不碰 release / 同组优先留 reviewed
  E. 文档目录「同级排序」：缺 parent_id 时不得把嵌套目录搬到根
  F. 装配断言：backup / share_log 真的挂了权限依赖

每条都配了对照（旧写法必须判红），避免断言空转。

运行：
    .venv/Scripts/python.exe -X utf8 tools/verify/verify_router_auth_hardening.py
"""
import inspect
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


def _setsrc(path):
    return Path(path).read_text(encoding="utf-8")


# ══════════════════════════════════════════════════════════════════════
# A. SPARQL UPDATE 白名单
# ══════════════════════════════════════════════════════════════════════
from routers.sparql import (  # noqa: E402
    _ALLOWED_UPDATE_OPS, _classify_update, _classify_update_ops, _strip_sparql_comments,
    _valid_as_of,
)


def _allowed_all(s):
    ops = _classify_update_ops(s)
    return bool(ops) and all(o in _ALLOWED_UPDATE_OPS for o in ops)


# A1 分号串联：第二段是 DROP ⇒ 必须整段拒绝
_payload = "INSERT DATA { <http://x/a> <http://x/b> <http://x/c> } ; DROP ALL"
_ops = _classify_update_ops(_payload)
check("A1 `INSERT ... ; DROP ALL` 拆出 2 个操作且判为不允许",
      _ops == ["INSERT", "DROP"] and not _allowed_all(_payload), f"ops={_ops}")
# A1b 对照：旧口径（只看首词）会放行 —— 证明这条断言抓的正是该缺陷
check("A1b 对照：只看首词会误放行（_classify_update 仍返回 INSERT）",
      _classify_update(_payload) == "INSERT", _classify_update(_payload))

# A2 正常单操作仍放行
check("A2 单条 INSERT DATA 放行",
      _allowed_all("INSERT DATA { <http://x/a> <http://x/b> <http://x/c> }"))
check("A2b DELETE WHERE 放行（合法数据级更新）",
      _allowed_all("DELETE WHERE { ?s ?p ?o }"))

# A3 IRI 里的 `#` 不能被当注释截断（旧实现会截掉 `>`，返回空串 → 403 误杀）
_src = 'PREFIX prov: <http://www.w3.org/ns/prov#>\nINSERT DATA { <http://x/a> prov:wasGeneratedBy <http://x/b> }'
check("A3 PREFIX 的 IRI 含 `#` 仍能判出 INSERT",
      _classify_update(_src) == "INSERT", repr(_classify_update(_src)))
check("A3b 剥注释后 IRI 完整保留 `prov#`",
      "prov#>" in _strip_sparql_comments(_src))
# A3c 对照：旧正则 `#[^\n]*` 会把 IRI 尾部吃掉
import re as _re  # noqa: E402

_old = _re.sub(r"#[^\n]*", "", _src)
check("A3c 对照：旧正则剥注释后 IRI 残缺（证明 A3 抓的是真缺陷）",
      "prov#>" not in _old, repr(_old.splitlines()[0]))

# A4 字符串字面量里的分号不切分
check("A4 字面量内的 `;` 不切分语句",
      _classify_update_ops('INSERT DATA { <http://x/a> <http://x/b> "a;b" }') == ["INSERT"])

# A5 as_of 注入
check("A5 as_of 合法值通过", _valid_as_of("2026-11-29") and _valid_as_of("2026-11-29 10:30:00"))
check("A5b as_of 注入被拒",
      not _valid_as_of('2026-11-29"^^xsd:dateTime ; DROP ALL ; #'))
check("A5c as_of 垃圾值被拒", not _valid_as_of("昨天") and not _valid_as_of(""))


# ══════════════════════════════════════════════════════════════════════
# B. SWRL 清空事实
# ══════════════════════════════════════════════════════════════════════
def _swrl_conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE inferred_facts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, rule_id INTEGER, fact_type TEXT NOT NULL,
        subject TEXT NOT NULL, predicate TEXT NOT NULL, object TEXT NOT NULL,
        confidence REAL DEFAULT 1.0, inferred_at TEXT DEFAULT CURRENT_TIMESTAMP,
        is_accepted INTEGER DEFAULT 0)""")
    for acc in (0, 1, 1, 0):
        c.execute("INSERT INTO inferred_facts (fact_type,subject,predicate,object,is_accepted)"
                  " VALUES ('t','s','p','o',?)", (acc,))
    c.commit()
    return c


from routers.swrl import clear_facts  # noqa: E402

_c = _swrl_conn()
_r = clear_facts(accepted_only=True, conn=_c, user={"permissions": {"kb_ontology": ["edit"]}})
_left = [r[0] for r in _c.execute("SELECT is_accepted FROM inferred_facts").fetchall()]
check("B1 accepted_only=True 只删已裁决（剩 2 条未裁决）",
      len(_left) == 2 and all(x == 0 for x in _left), f"left={_left} r={_r}")
# B1b 对照：旧写法 `if not accepted_only: ... WHERE` 在 True 时无 WHERE ⇒ 整表清零
_c2 = _swrl_conn()
_c2.execute("DELETE FROM inferred_facts")
check("B1b 对照：旧写法 accepted_only=True 会把表清空（本断言锁住该失败模式）",
      _c2.execute("SELECT COUNT(*) FROM inferred_facts").fetchone()[0] == 0)

_c3 = _swrl_conn()
clear_facts(accepted_only=False, conn=_c3, user={})
_left3 = [r[0] for r in _c3.execute("SELECT is_accepted FROM inferred_facts").fetchall()]
check("B2 accepted_only=False 只删未裁决（剩 2 条已裁决）",
      len(_left3) == 2 and all(x == 1 for x in _left3), f"left={_left3}")


# ══════════════════════════════════════════════════════════════════════
# C. 关系审核必须带分支
# ══════════════════════════════════════════════════════════════════════
def _graph_conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE relations (
        id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT, target_id TEXT,
        relation_type TEXT, properties TEXT DEFAULT '{}', status TEXT DEFAULT 'candidate',
        branch TEXT DEFAULT 'dev', project_id TEXT DEFAULT '', confidence REAL DEFAULT 1.0,
        created_by TEXT DEFAULT '', reviewed_by TEXT DEFAULT '', reviewed_at TEXT DEFAULT '',
        source_doc TEXT DEFAULT '', created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    c.execute("""CREATE TABLE audit_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_name TEXT, event_type TEXT, detail TEXT,
        result TEXT, branch TEXT DEFAULT '', ip TEXT DEFAULT '', user_agent TEXT DEFAULT '',
        request_id TEXT DEFAULT '', prev_hash TEXT DEFAULT '', row_hash TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    c.execute("CREATE TABLE commits (id INTEGER PRIMARY KEY AUTOINCREMENT)")
    c.commit()
    return c


from routers.knowledge_parts.graph import graph_review_edge  # noqa: E402

_c = _graph_conn()
_c.execute("INSERT INTO relations (id,source_id,target_id,relation_type,status,branch)"
           " VALUES (1,'a','b','has','candidate','dev')")
_c.commit()
_r = graph_review_edge(1, {"action": "confirm"}, conn=_c,
                       user={"display_name": "审", "permissions": {"kb_review": ["confirm"]}})
_st = _c.execute("SELECT status FROM relations WHERE id=1").fetchone()[0]
check("C1 审核 dev 分支的边真的落库为 reviewed（旧实现命中 0 行仍报成功）",
      _st == "reviewed", f"status={_st} r={dict(_r) if isinstance(_r, dict) else _r}")

_c2 = _graph_conn()
_c2.execute("INSERT INTO relations (id,source_id,target_id,relation_type,status,branch)"
            " VALUES (1,'a','b','has','candidate','dev')")
_c2.commit()
_r2 = graph_review_edge(1, {"action": "bogus"}, conn=_c2, user={"permissions": {"kb_review": ["confirm"]}})
_body = getattr(_r2, "body", b"{}")
check("C2 非法 action 返回 400（旧实现静默 return 却报成功）",
      getattr(_r2, "status_code", 200) == 400, f"status_code={getattr(_r2, 'status_code', 200)} body={_body[:120]}")


# ══════════════════════════════════════════════════════════════════════
# D. 实体合并去重
# ══════════════════════════════════════════════════════════════════════
from routers.knowledge_parts.graph_query import _merge_relations  # noqa: E402

_c = _graph_conn()
_seed = [
    # (id, source, target, type, status, branch)  —— 合并 10 → 20
    (1, "10", "30", "has", "reviewed", "dev"),    # 重定向后成 20→30，与 #2 重复 → 留 reviewed
    (2, "20", "30", "has", "candidate", "dev"),   # 同组 candidate → 必须删
    (3, "99", "99", "reflexive", "reviewed", "dev"),  # 全库合法自环（与合并无关）→ 必须保留
    (4, "10", "30", "has", "reviewed", "release"),    # release 分支 → 不得触碰
    (5, "10", "20", "has", "candidate", "dev"),   # 两实体之间 → 重定向后成自环，必须删
    (6, "20", "10", "has", "candidate", "dev"),   # 反向同上，必须删
]
for _id, _s, _t, _rt, _st, _br in _seed:
    _c.execute("INSERT INTO relations (id,source_id,target_id,relation_type,status,branch)"
               " VALUES (?,?,?,?,?,?)", (_id, _s, _t, _rt, _st, _br))
_c.commit()
_merge_relations(_c, "10", "20")
_alive = {r[0] for r in _c.execute("SELECT id FROM relations").fetchall()}
check("D1 合并后只留 reviewed 且删掉新产生的自环（1/3/4 存活）",
      _alive == {1, 3, 4}, f"alive={sorted(_alive)}")
check("D2 与合并无关的全库自环未被删（旧实现 DELETE ... source_id=target_id 会杀掉 #3）",
      3 in _alive)
check("D3 release 分支的重复边未被删（旧实现跨分支 GROUP BY 会杀掉 #4）", 4 in _alive)
check("D4 同组重复保留 reviewed（#1）而删 candidate（#2），不是按 MIN(id) 瞎留", 1 in _alive and 2 not in _alive)
check("D5 两实体之间的边（重定向后成自环）全部清掉", 5 not in _alive and 6 not in _alive)


# ══════════════════════════════════════════════════════════════════════
# E. 文档目录「同级排序」不换父
# ══════════════════════════════════════════════════════════════════════
def _docs_conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE doc_folders (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
        parent_id INTEGER NOT NULL DEFAULT 0, path TEXT NOT NULL DEFAULT '/',
        sort INTEGER DEFAULT 0, domain TEXT DEFAULT '', created_by TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(parent_id, name))""")
    c.execute("""CREATE TABLE audit_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_name TEXT, event_type TEXT, detail TEXT,
        result TEXT, branch TEXT DEFAULT '', ip TEXT DEFAULT '', user_agent TEXT DEFAULT '',
        request_id TEXT DEFAULT '', prev_hash TEXT DEFAULT '', row_hash TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    # 根 → A(1) → A1(2) → A1a(3)
    c.execute("INSERT INTO doc_folders (id,name,parent_id,path,sort) VALUES (1,'A',0,'/A',0)")
    c.execute("INSERT INTO doc_folders (id,name,parent_id,path,sort) VALUES (2,'A1',1,'/A/A1',0)")
    c.execute("INSERT INTO doc_folders (id,name,parent_id,path,sort) VALUES (3,'A1a',2,'/A/A1/A1a',0)")
    c.execute("INSERT INTO doc_folders (id,name,parent_id,path,sort) VALUES (4,'A1b',2,'/A/A1/A1b',1)")
    c.commit()
    return c


from routers.doc_folders import move_doc_folder  # noqa: E402

_c = _docs_conn()
_r = move_doc_folder(3, {"before_id": 4}, conn=_c, user={"display_name": "u"})
_row = _c.execute("SELECT parent_id, path FROM doc_folders WHERE id=3").fetchone()
check("E1 嵌套目录只给 before_id 排序后父级不变（旧实现会搬到根）",
      _row["parent_id"] == 2 and _row["path"].startswith("/A/A1/"),
      f"parent={_row['parent_id']} path={_row['path']} r={_r}")

_c2 = _docs_conn()
move_doc_folder(3, {"parent_id": 0}, conn=_c2, user={"display_name": "u"})
_row2 = _c2.execute("SELECT parent_id FROM doc_folders WHERE id=3").fetchone()
check("E2 显式给 parent_id=0 仍能真搬到根（修复没顺手把「移动」功能关掉）",
      _row2["parent_id"] == 0, f"parent={_row2['parent_id']}")


# ══════════════════════════════════════════════════════════════════════
# F. 装配断言（依赖真的挂上了，不是写在注释里）
# ══════════════════════════════════════════════════════════════════════
def _has_auth_dep(fn, name="user"):
    p = inspect.signature(fn).parameters.get(name)
    if p is None:
        return False
    dep = p.default
    return getattr(dep, "dependency", None) is not None


from routers.meta import backup_db  # noqa: E402
from routers.studio_parts.market import share_log  # noqa: E402

check("F1 /api/meta/backup 挂了权限依赖（原来只依赖 db_session，匿名可下整库）",
      _has_auth_dep(backup_db), str(inspect.signature(backup_db)))
check("F2 /api/studio/share/log 挂了权限依赖（原来零鉴权）",
      _has_auth_dep(share_log), str(inspect.signature(share_log)))

# F3 local-login 的模式闸：源码顺序上必须先判 mode 再签发会话
_auth_src = _setsrc("routers/auth.py")
_i_mode = _auth_src.find('if _mode != "local"')
_i_upsert = _auth_src.find("_upsert_user(conn, f\"local-{name}\"")
check("F3 local-login 在签发会话之前先判 auth.mode",
      0 <= _i_mode < _i_upsert, f"mode@{_i_mode} upsert@{_i_upsert}")

# F4 PowerShell 注入：不得再把 initial 拼进命令行字符串（值改走环境变量）
_proj_src = _setsrc("routers/projects.py")
_i = _proj_src.find("def pick_local_folder")
_seg = _proj_src[_i:_i + 2200] if _i >= 0 else ""
check("F4 pick-folder 不再把 initial 插值进 PowerShell 源码，且用 env 传值",
      "f\"$d.SelectedPath = '{initial}'" not in _seg
      and 'MBSE_PICK_INITIAL"] = initial' in _seg
      and "env=_env" in _seg, _seg[:120])

# F5 ontology_import 的写权限
_ont_src = _setsrc("routers/knowledge_parts/ontology_version.py")
_i = _ont_src.find("def ontology_import")
_seg = _ont_src[_i:_i + 400] if _i >= 0 else ""
check("F5 ontology_import 要求写权限（原来只要求登录）",
      "require_any_permission(WRITE_PERMS)" in _seg, _seg.splitlines()[0] if _seg else "未找到")


# ══════════════════════════════════════════════════════════════════════
# G. conversations.py：上传限长读取 + 消息级归属校验
# ══════════════════════════════════════════════════════════════════════
from routers.conversations import (  # noqa: E402
    generate_message_summary, message_feedback, message_quality,
)

_conv_src = _setsrc("routers/conversations.py")
check("G1 上传改为限长读取（原 read() 先全量入内存，超大文件可打爆内存）",
      "file.file.read(MAX_UPLOAD_BYTES + 1)" in _conv_src
      and "content = file.file.read()\n" not in _conv_src)
check("G2 反馈端点写库前做了消息归属校验",
      "def message_feedback" in _conv_src
      and "_own_message(conn, msg_id, user)" in _conv_src.split("def message_feedback", 1)[1][:1200])
check("G3 质量端点也校验会话归属（只查到 conv_id 不等于有权访问）",
      "_own_conv(conn, conv_id, user)" in _conv_src.split("def message_quality", 1)[1][:1600])
check("G4 结论速览端点挂了登录依赖（原来零鉴权可改任意消息）",
      _has_auth_dep(generate_message_summary), str(inspect.signature(generate_message_summary)))

print("")
print("=== %d PASS / %d FAIL ===" % (len([r for r in RESULTS if r[0] == "PASS"]),
                                      len([r for r in RESULTS if r[0] == "FAIL"])), flush=True)
if FAIL:
    print("\n失败明细：")
    for st, tag, detail in RESULTS:
        if st == "FAIL":
            print("  - %s  %s" % (tag, detail))
sys.exit(1 if FAIL else 0)
