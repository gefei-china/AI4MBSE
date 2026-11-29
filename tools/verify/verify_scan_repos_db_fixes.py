# -*- coding: utf-8 -*-
"""ocr scan（repositories + database 两批）critical 的修复门禁。

  A. memory_admin_repo：匿名（viewer=None）**不得**放行全量；硬删在仓储层再判 admin
  B. repositories.__init__：`__all__` 里的 CommitRepo 必须真的能 import
  C. doc_folder_repo：物化路径作 LIKE 前缀必须转义 `%`/`_`
  D. requirement_repo：retire/merge 缺 project_id 不得跨项目批量改，且只动 active
  E. bootstrap_assets：`enabled` 是运行期开关，不得参与行身份（否则撞 UNIQUE 整批回滚）
  F. permissions 迁移：必须在 seed 之后能补授（新库首次安装不再全员 403）
  G. rebuild 重建：必须按原 DDL 保留**全部**列（手抄清单会静默丢 14 列）

运行：
    .venv/Scripts/python.exe -X utf8 tools/verify/verify_scan_repos_db_fixes.py
"""
import ast
import io
import json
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
        print(f"[PASS] {tag}", flush=True)
    else:
        FAIL += 1
        RESULTS.append(("FAIL", tag, detail))
        print(f"[FAIL] {tag} —— {detail}", flush=True)


def mem(*schema):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    for s in schema:
        c.execute(s)
    return c


# ══════════════════════════════════════════════════════════════════════
# A. memory_admin_repo 的匿名放行
# ══════════════════════════════════════════════════════════════════════
from repositories.memory_admin_repo import MemoryAdminRepo  # noqa: E402

_MEM_DDL = """CREATE TABLE agent_memory(
    id INTEGER PRIMARY KEY AUTOINCREMENT, agent_id TEXT, mem_type TEXT, content TEXT,
    created_at TEXT, source TEXT, relevance REAL, activation REAL, access_count INTEGER,
    last_accessed_at TEXT, forgotten INTEGER DEFAULT 0, mem_topic TEXT,
    scope_type TEXT DEFAULT '', scope_id TEXT DEFAULT '', tier TEXT, verify_state TEXT,
    embed_version INTEGER)"""
_c = mem(_MEM_DDL,
         "INSERT INTO agent_memory(agent_id,mem_type,content,scope_type,scope_id,forgotten)"
         " VALUES('a','fact','公共经验','project','p1',0),"
         "        ('a','fact','张三的私有偏好','user','zhangsan',0)")
_clause, _ = MemoryAdminRepo._viewer_clause(None, {"scope_type", "scope_id"})
check("A1 匿名 viewer=None 不再返回空子句（原来=不过滤=全量）", _clause != "", _clause or "(空)")
_rows = MemoryAdminRepo(_c).export_all(viewer=None)
names = [r["content"] for r in _rows]
check("A2 匿名导出拿不到他人 user 记忆", "张三的私有偏好" not in names, str(names))
check("A3 匿名仍能拿到公共记忆（不是一刀切封死）", "公共经验" in names, str(names))
_rows_admin = MemoryAdminRepo(_c).export_all(viewer={"username": "root",
                                                     "permissions": {"admin": ["ops_manage"]}})
check("A4 admin 仍看到全量（收紧没误伤管理员）", len(_rows_admin) == 2, str(len(_rows_admin)))

try:
    MemoryAdminRepo(_c).hard_delete_forgotten(viewer={"username": "u", "permissions": {"memory": ["manage"]}})
    _guard = False
except PermissionError:
    _guard = True
check("A5 仓储层硬删对非 admin 抛 PermissionError（不只靠路由层一道）", _guard)
_n = MemoryAdminRepo(_c).hard_delete_forgotten(
    viewer={"username": "root", "permissions": {"admin": ["ops_manage"]}})
check("A6 admin 硬删可用（守卫没把功能关死）", _n == 0, str(_n))


# ══════════════════════════════════════════════════════════════════════
# B. repositories.__all__ 与真实导出
# ══════════════════════════════════════════════════════════════════════
import repositories as _rpkg  # noqa: E402

_missing = [n for n in _rpkg.__all__ if not hasattr(_rpkg, n)]
check("B1 __all__ 里每个名字都真实存在（CommitRepo 漏 import 会 AttributeError）",
      _missing == [], str(_missing))


# ══════════════════════════════════════════════════════════════════════
# C. doc_folder 物化路径 LIKE 转义
# ══════════════════════════════════════════════════════════════════════
from repositories.doc_folder_repo import DocFolderRepo  # noqa: E402

_FOLD_DDL = """CREATE TABLE doc_folders(
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, parent_id INTEGER DEFAULT 0,
    path TEXT NOT NULL, sort INTEGER DEFAULT 0, domain TEXT DEFAULT '',
    created_by TEXT DEFAULT '', created_at TEXT)"""
_c = mem(_FOLD_DDL,
         # 目标子树：/a_b/ 与 /a_b/c/；无关兄弟：/aXb/ 与 /a1b/（形似但不是同一目录）
         "INSERT INTO doc_folders(id,name,parent_id,path) VALUES"
         "(1,'a_b',0,'/a_b/'),(2,'c',1,'/a_b/c/'),(3,'aXb',0,'/aXb/'),(4,'a1b',0,'/a1b/')")
_repo = DocFolderRepo(_c)
_ids = sorted(_repo._descendant_ids(1))
check("C1 `_` 不再当通配符：只命中自己子树", _ids == [1, 2], str(_ids))
_repo._rewrite_path_prefix("/a_b/", "/renamed/")
_paths = {r["id"]: r["path"] for r in _c.execute("SELECT id, path FROM doc_folders")}
check("C2 重写前缀不波及相关目录",
      _paths[3] == "/aXb/" and _paths[4] == "/a1b/" and _paths[2] == "/renamed/c/", str(_paths))

# 变异自证：不转义的 LIKE 会命中兄弟目录
_raw = [r[0] for r in _c.execute("SELECT id FROM doc_folders WHERE path LIKE ?", ("/renamed/%",))]
check("C3 非空转：正常路径条件下仍能查到自身+子树", sorted(_raw) == [1, 2], str(_raw))
_c2 = mem(_FOLD_DDL,
          "INSERT INTO doc_folders(id,name,parent_id,path) VALUES"
          "(1,'a_b',0,'/a_b/'),(3,'aXb',0,'/aXb/')")
_loose = [r[0] for r in _c2.execute("SELECT id FROM doc_folders WHERE path LIKE ?", ("/a_b/%",))]
check("C4 变异自证：不转义时 `/a_b/%` 会把 /aXb/ 也吃进来", sorted(_loose) == [1, 3], str(_loose))


# ══════════════════════════════════════════════════════════════════════
# D. requirement retire/merge 的项目隔离
# ══════════════════════════════════════════════════════════════════════
from repositories.requirement_repo import RequirementRepo  # noqa: E402

_REQ_DDL = """CREATE TABLE requirement_items(
    id INTEGER PRIMARY KEY AUTOINCREMENT, req_id TEXT NOT NULL, fingerprint TEXT DEFAULT '',
    kind TEXT DEFAULT 'item', text TEXT DEFAULT '', category TEXT DEFAULT '',
    project_id TEXT DEFAULT '', status TEXT DEFAULT 'active', reason TEXT DEFAULT '',
    merged_into TEXT DEFAULT '', updated_at TEXT)"""
_c = mem(_REQ_DDL,
         "INSERT INTO requirement_items(req_id,text,project_id,status) VALUES"
         "('REQ-F001','项目甲的需求','p1','active'),"
         "('REQ-F001','项目乙的需求','p2','active'),"
         "('REQ-F001','项目甲已合并','p1','merged')")
_repo = RequirementRepo(_c)
try:
    _repo.retire("REQ-F001")
    _d1 = False
except ValueError:
    _d1 = True
check("D1 缺 project_id 直接拒绝（不再翻译成『所有项目』）", _d1)
_st = {r["project_id"] + "/" + r["status"] for r in _c.execute("SELECT project_id, status FROM requirement_items")}
check("D2 拒绝时一行都没被改（跨项目破坏不发生）",
      _st == {"p1/active", "p2/active", "p1/merged"}, str(_st))

_n = _repo.retire("REQ-F001", project_id="p1", reason="作废")
_st2 = {(r["project_id"], r["status"]) for r in _c.execute("SELECT project_id, status FROM requirement_items")}
check("D3 带 project_id 精确作废 p1 的 active 行", _n == 1 and ("p1", "retired") in _st2, str(_st2))
check("D4 不动 merged 行（版本链状态不被覆盖）", ("p1", "merged") in _st2, str(_st2))
check("D5 不动别的项目", ("p2", "active") in _st2, str(_st2))


# ══════════════════════════════════════════════════════════════════════
# E. bootstrap_assets：enabled 不参与行身份
# ══════════════════════════════════════════════════════════════════════
from database.bootstrap_assets import _bootstrap_relations  # noqa: E402

_c = mem("CREATE TABLE agents(id INTEGER PRIMARY KEY, name TEXT UNIQUE)",
         "CREATE TABLE agent_tools(id INTEGER PRIMARY KEY AUTOINCREMENT, agent_id INTEGER,"
         " tool_type TEXT, tool_name TEXT, enabled INTEGER DEFAULT 1,"
         " UNIQUE(agent_id, tool_type, tool_name))",
         "INSERT INTO agents(id,name) VALUES(1,'设计师')",
         # 用户在界面上把这个工具**停用**了（快照里仍是 1）
         "INSERT INTO agent_tools(agent_id,tool_type,tool_name,enabled) VALUES(1,'builtin','file_read',0)")
_snap = {"relations": {"agent_tools": [
    {"agent": "设计师", "tool_type": "builtin", "tool_name": "file_read", "enabled": 1}]}}
_out = {"ok": False, "reason": "", "inserted": 0, "updated": 0, "unchanged": 0,
        "content_kept": 0, "fk_nulled": 0, "relations": 0, "skipped": 0,
        "ambiguous": 0, "ambiguous_keys": []}
_bootstrap_relations(_c, _snap, _out, dry_run=False)
_n_rows = _c.execute("SELECT COUNT(*) FROM agent_tools").fetchone()[0]
_en = _c.execute("SELECT enabled FROM agent_tools WHERE tool_name='file_read'").fetchone()[0]
check("E1 快照 enabled 与库不同时不重复插入（原本会撞 UNIQUE 让整批回滚）", _n_rows == 1, f"rows={_n_rows}")
check("E2 已存在行的运行期开关不被自举覆盖（用户停用保持停用）", _en == 0, f"enabled={_en}")

_c2 = mem("CREATE TABLE agents(id INTEGER PRIMARY KEY, name TEXT UNIQUE)",
          "CREATE TABLE agent_tools(id INTEGER PRIMARY KEY AUTOINCREMENT, agent_id INTEGER,"
          " tool_type TEXT, tool_name TEXT, enabled INTEGER DEFAULT 1,"
          " UNIQUE(agent_id, tool_type, tool_name))",
          "INSERT INTO agents(id,name) VALUES(1,'设计师')")
_out2 = dict(_out)
_bootstrap_relations(_c2, _snap, _out2, dry_run=False)
check("E3 真·新行仍会插入（不是把功能关掉）",
      _c2.execute("SELECT COUNT(*) FROM agent_tools").fetchone()[0] == 1, str(_out2.get("relations")))


# ══════════════════════════════════════════════════════════════════════
# F. 权限迁移必须能在 seed 之后补授
# ══════════════════════════════════════════════════════════════════════
from database.migrations.permissions import _migrate_agent_tool_perm  # noqa: E402

# 种子写入的三条 preset 角色：permissions 里**没有** agent_tool/hil/memory
# （与 database/seeds.py 的 preset_perms 一致；见 F4 的形态断言）
_SEED_PERMS = {
    "设计师": {"ai_chat": ["view", "generate"], "kb_browse": ["view"],
               "admin": [], "system_config": ["read", "write"]},
    "知识工程师": {"ai_chat": ["view", "generate"], "kb_ontology": ["view", "edit"],
                   "admin": [], "system_config": ["read", "write"]},
    "系统管理员": {"ai_chat": [], "admin": ["user_manage", "role_manage"],
                   "system_config": ["read", "write"]},
}


def _fake_seed(conn):
    """等价于 `_seed` 里 preiset 角色那一段（只取与本判据相关的行为）。"""
    for name, perms in _SEED_PERMS.items():
        conn.execute("INSERT INTO roles (name, type, permissions) VALUES (?, 'preset', ?)",
                     (name, json.dumps(perms)))
    conn.commit()


_c = mem("""CREATE TABLE roles(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, type TEXT,
                              permissions TEXT DEFAULT '{}')""")
_migrate_agent_tool_perm(_c)          # 首次安装：roles 还是空表（原来的唯一一次调用点）
_fake_seed(_c)                        # 种子写入三条 preset 角色
_migrate_agent_tool_perm(_c)          # 修复后的第二次调用（幂等）
_got = {}
for r in _c.execute("SELECT name, type, permissions FROM roles WHERE type='preset'"):
    p = json.loads(r["permissions"] or "{}")
    _got[r["name"]] = (sorted(p.get("agent_tool") or []), sorted(p.get("hil") or []),
                       sorted(p.get("memory") or []))
check("F1 新装库的预设角色拿到 agent_tool/hil/memory 授权（不再全员 403）",
      all(v[0] == ["read", "write"] and v[1] == ["approve", "view"] and v[2] == ["manage", "view"]
          for v in _got.values()) and len(_got) == 3, json.dumps(_got, ensure_ascii=False))

# 形态判据：init_db 里必须在 _seed 之后还有一次调用（否则新库永远补不上）
_src = io.open("database/schema.py", encoding="utf-8").read()
_tree = ast.parse(_src)
_init = next(n for n in _tree.body if isinstance(n, ast.FunctionDef) and n.name == "init_db")
_seq = [n for n in ast.walk(_init)
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") in
        ("_migrate_agent_tool_perm", "_seed")]
_order = [c.func.id for c in sorted(_seq, key=lambda x: x.lineno)]
check("F2 init_db 在 _seed 之后还有一次权限补授", _order.count("_migrate_agent_tool_perm") >= 2
      and _order.index("_seed") < len(_order) - 1 - _order[::-1].index("_migrate_agent_tool_perm"),
      str(_order))

# 前提核实：seeds.py 的 preset_perms 里确实没有这三个 domain ——
# 否则"必须靠迁移补"不成立，F1 就变成了自证循环。
_seeds_src = io.open("database/seeds.py", encoding="utf-8").read()
_head = _seeds_src.split("def _seed(conn)")[1].split("# 预置用户")[0]
check("F3 种子里的 preset 权限确实不含 agent_tool/hil/memory（F1 的前提成立）",
      all(k not in _head for k in ('"agent_tool"', '"hil"', '"memory"')),
      "种子片段里出现了上述域")


# ══════════════════════════════════════════════════════════════════════
# G. rebuild 重建保留全部列
# ══════════════════════════════════════════════════════════════════════
from database.migrations.rebuild import _rebuild_table, _repair_documents_fk  # noqa: E402

_DOC_DDL = """CREATE TABLE documents(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    source_id INTEGER REFERENCES data_sources_old(id),
    branch TEXT DEFAULT 'dev',
    lifecycle_status TEXT DEFAULT 'uploaded',
    folder_id INTEGER NOT NULL DEFAULT 0,
    summary TEXT DEFAULT '',
    ocr_progress TEXT DEFAULT '',
    content_sha256 TEXT DEFAULT '')"""
_c = mem("CREATE TABLE data_sources_old(id INTEGER PRIMARY KEY)",
         _DOC_DDL,
         "CREATE TABLE document_chunks(id INTEGER PRIMARY KEY AUTOINCREMENT,"
         " document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,"
         " content TEXT DEFAULT '', lifecycle_status TEXT DEFAULT 'uploaded')",
         "CREATE TABLE doc_metadata(id INTEGER PRIMARY KEY AUTOINCREMENT,"
         " document_id INTEGER NOT NULL UNIQUE REFERENCES documents(id) ON DELETE CASCADE,"
         " title TEXT DEFAULT '', superseded_by INTEGER DEFAULT 0)",
         "INSERT INTO documents(filename,branch,lifecycle_status,folder_id,summary,ocr_progress,"
         " content_sha256) VALUES('a.md','dev','archived',7,'摘要','3/10','abc123')",
         "INSERT INTO document_chunks(document_id,content,lifecycle_status)"
         " VALUES(1,'切片','archived')",
         "INSERT INTO doc_metadata(document_id,title,superseded_by) VALUES(1,'标题',9)")
# 模拟坏外键：目标表被 DROP（真实事故就是这样发生的）
_c.execute("PRAGMA foreign_keys=OFF")
_c.execute("DROP TABLE data_sources_old")
_repair_documents_fk(_c)
_row = _c.execute("SELECT * FROM documents WHERE id=1").fetchone()
_cols = [r[1] for r in _c.execute("PRAGMA table_info(documents)")]
check("G1 迁移后列一个不少（旧实现只剩 17 列）",
      {"lifecycle_status", "folder_id", "summary", "ocr_progress", "content_sha256"} <= set(_cols),
      str(_cols))
check("G2 功能列的数据原样保留（不是补默认值）",
      _row["lifecycle_status"] == "archived" and _row["folder_id"] == 7
      and _row["summary"] == "摘要" and _row["ocr_progress"] == "3/10"
      and _row["content_sha256"] == "abc123",
      json.dumps(dict(_row), ensure_ascii=False))
_fks = [r["table"] for r in _c.execute("PRAGMA foreign_key_list(documents)")]
check("G3 坏外键已摘除", "data_sources_old" not in _fks, str(_fks))
_chk_fk = [r["table"] for r in _c.execute("PRAGMA foreign_key_list(document_chunks)")]
check("G4 document_chunks 的级联外键重新指向 documents（不是 documents_old）",
      _chk_fk == ["documents"], str(_chk_fk))
_chk = _c.execute("SELECT lifecycle_status FROM document_chunks WHERE id=1").fetchone()
check("G5 子表扩展列也不丢", _chk["lifecycle_status"] == "archived", str(dict(_chk)))
_md = _c.execute("SELECT superseded_by FROM doc_metadata WHERE id=1").fetchone()
check("G6 doc_metadata.superseded_by 保留", _md["superseded_by"] == 9, str(dict(_md)))

# 变异自证：手抄 17 列式的 INSERT 会丢掉扩展列
_c2 = mem(_DOC_DDL, "INSERT INTO documents(filename,lifecycle_status,summary)"
                    " VALUES('a.md','archived','摘要')")
_c2.execute("ALTER TABLE documents RENAME TO documents_old")
_c2.execute("""CREATE TABLE documents(
    id INTEGER PRIMARY KEY AUTOINCREMENT, filename TEXT NOT NULL, source_id INTEGER,
    branch TEXT DEFAULT 'dev')""")
_c2.execute("INSERT INTO documents (id, filename, source_id, branch)"
            " SELECT id, filename, source_id, branch FROM documents_old")
_c2.execute("DROP TABLE documents_old")
_cols2 = {r[1] for r in _c2.execute("PRAGMA table_info(documents)")}
check("G7 变异自证：手抄列清单会把 lifecycle_status/summary 整列弄丢",
      "lifecycle_status" not in _cols2 and "summary" not in _cols2, str(sorted(_cols2)))


# ══════════════════════════════════════════════════════════════════════
# G-补. rebuild 的 PRAGMA 还原 / relations 判据 / 分支改名撞键
# ══════════════════════════════════════════════════════════════════════
from database.migrations.rebuild import (  # noqa: E402
    _repair_relations_fk, _rename_release_branch, _rename_dev_branch)

_c = mem("CREATE TABLE data_sources_old(id INTEGER PRIMARY KEY)",
         "CREATE TABLE documents(id INTEGER PRIMARY KEY AUTOINCREMENT, filename TEXT,"
         " source_id INTEGER REFERENCES data_sources_old(id), extra TEXT DEFAULT '')",
         "INSERT INTO documents(filename,extra) VALUES('a.md','保留')")
_c.commit()                     # PRAGMA foreign_keys 在事务内是 no-op
_c.execute("PRAGMA foreign_keys=ON")
_before = _c.execute("PRAGMA foreign_keys").fetchone()[0]
_c.execute("DROP TABLE data_sources_old")
_repair_documents_fk(_c)
_after = _c.execute("PRAGMA foreign_keys").fetchone()[0]
check("G8 迁移后 foreign_keys 恢复到进入前的值（原来永久停在 OFF，级联全失效）",
      int(_before) == 1 and int(_after) == 1, f"before={_before} after={_after}")

# relations：DDL 里只有 `REFERENCES entities`（没有 entities_old，因为重建时 FK 已关）
_c = mem("""CREATE TABLE entities(id TEXT NOT NULL, branch TEXT DEFAULT 'dev',
                                  name TEXT, PRIMARY KEY(id, branch))""",
         """CREATE TABLE relations(id INTEGER PRIMARY KEY AUTOINCREMENT,
                                  source_id TEXT NOT NULL REFERENCES entities(id),
                                  target_id TEXT NOT NULL, relation_type TEXT)""")
_repair_relations_fk(_c)
_fks = [r["table"] for r in _c.execute("PRAGMA foreign_key_list(relations)")]
check("G9 只有 `REFERENCES entities`（无 entities_old）时也会摘掉单列 FK",
      _fks == [], str(_fks))

_BR_DDL = """CREATE TABLE branches(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE,
    branch_type TEXT DEFAULT 'dev', parent_branch TEXT DEFAULT '', description TEXT DEFAULT '')"""
# 改名函数会级联更新这些表 —— 迁移语境下它们一定存在，夹具按真库最小形态建出来
_CASCADE = ("CREATE TABLE entities(id TEXT, branch TEXT)",
            "CREATE TABLE relations(id INTEGER PRIMARY KEY, branch TEXT)",
            "CREATE TABLE documents(id INTEGER PRIMARY KEY, branch TEXT)",
            "CREATE TABLE document_chunks(id INTEGER PRIMARY KEY, branch TEXT)",
            "CREATE TABLE merge_requests(id INTEGER PRIMARY KEY, source_branch TEXT, target_branch TEXT)",
            "CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
for _fn, _old_name, _new_name in ((_rename_release_branch, "release/v1.2", "release"),
                                  (_rename_dev_branch, "dev/main", "dev")):
    _c = mem(_BR_DDL, *_CASCADE,
             "INSERT INTO branches(name) VALUES('%s'),('%s')" % (_old_name, _new_name))
    try:
        _fn(_c)
        _ok = True
    except sqlite3.IntegrityError:
        _ok = False
    _names = {r[0] for r in _c.execute("SELECT name FROM branches")}
    check("G10 分支改名目标已存在时不撞 UNIQUE（原来 init_db 直接中止）：%s" % _new_name,
          _ok and _new_name in _names, str(_names))

# ══════════════════════════════════════════════════════════════════════
# H. artifacts 归属校验（IDOR）
# ══════════════════════════════════════════════════════════════════════
from routers.artifacts import _artifact_scope_ok  # noqa: E402
from repositories.artifact_repo import ArtifactRepo  # noqa: E402

_ART_DDL = """CREATE TABLE artifacts(id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER, kind TEXT, title TEXT, meta TEXT DEFAULT '{}',
    preview_content TEXT DEFAULT '', preview_type TEXT DEFAULT 'none')
    ;CREATE TABLE conversations(id INTEGER PRIMARY KEY, user_id INTEGER)"""
_c = mem("CREATE TABLE conversations(id INTEGER PRIMARY KEY, user_id INTEGER)",
         """CREATE TABLE artifacts(id INTEGER PRIMARY KEY AUTOINCREMENT,
             conversation_id INTEGER, kind TEXT, title TEXT, meta TEXT DEFAULT '{}',
             preview_content TEXT DEFAULT '', preview_type TEXT DEFAULT 'none')""",
         "INSERT INTO conversations(id,user_id) VALUES(1,111),(2,222),(3,NULL)",
         "INSERT INTO artifacts(id,conversation_id,kind,title) VALUES"
         "(10,1,'report','甲的报告'),(20,2,'report','乙的报告'),(30,3,'report','匿名会话产物')")
_u111 = {"id": 111, "username": "a", "permissions": {}}
_u222 = {"id": 222, "username": "b", "permissions": {}}
_a1 = ArtifactRepo(_c).get_artifact(10)
check("H1 未启用登录（无身份）时放行（不锁死单机形态）", _artifact_scope_ok(_c, _a1, None) is True)
check("H2 本人可读自己会话的产物", _artifact_scope_ok(_c, _a1, _u111) is True)
check("H3 他人会话的产物被拒（IDOR 拦住）",
      _artifact_scope_ok(_c, ArtifactRepo(_c).get_artifact(20), _u111) is False)
check("H4 admin 全量可读",
      _artifact_scope_ok(_c, ArtifactRepo(_c).get_artifact(20),
                         {"id": 9, "permissions": {"admin": ["ops_manage"]}}) is True)
check("H5 历史匿名会话（user_id 为空）不误杀",
      _artifact_scope_ok(_c, ArtifactRepo(_c).get_artifact(30), _u111) is True)
check("H6 仓储层可按 conversation_id 限定查询", 
      ArtifactRepo(_c).get_artifact(20, conversation_id=1) is None
      and ArtifactRepo(_c).get_artifact(20, conversation_id=2) is not None)

_src_art = io.open("routers/artifacts.py", encoding="utf-8").read()
_tree_art = ast.parse(_src_art)
_eps = {}
for _n in _tree_art.body:
    if isinstance(_n, ast.FunctionDef):
        for _d in _n.decorator_list:
            if isinstance(_d, ast.Call) and getattr(_d.args[0], "value", "").startswith("/api/artifacts/{"):
                _eps[_n.name] = any(
                    isinstance(_x, ast.Call) and getattr(_x.func, "id", "") == "_load_owned_artifact"
                    for _x in ast.walk(_n))
check("H7 四个按 id 访问的端点都走归属守卫", _eps and all(_eps.values()), str(_eps))

print("")
print("=== %d PASS / %d FAIL ===" % (OK, FAIL), flush=True)
if FAIL:
    print("\n失败明细：")
    for st, tag, detail in RESULTS:
        if st == "FAIL":
            print("  - %s  %s" % (tag, detail))
sys.exit(1 if FAIL else 0)
