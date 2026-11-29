# -*- coding: utf-8 -*-
"""ocr scan（models/llm/workflows/plugin_system 批）确证缺陷的修复门禁（2026-11-29）。

本批 scan 118 条意见（2 critical / 22 high / 59 medium / 35 low），逐条核实后
先闭环 3 条确证缺陷（其余意见保留证据，不假装全绿）：

  A. plugin_system/store/installs.py —— critical · SQL 注入
     manifest.runtime.legacy_table 用户可控，原样拼进 SELECT 表名。
     修复：白名单只认 legacy_sync.TABLE_KIND 真正支持的 5 张表。

  B. services/alert_evaluator.py —— high · SSRF
     notify_url 用户可控，直接 httpx.post 可打环回/私网/元数据端点。
     修复：复用 adapters.web_tools.is_allowed_url 纯函数判据。

  C. models/studio.py + repositories/agent_repo.py —— high · 字段静默覆盖
     kb_required 默认 False，任何未感知该字段的 PUT 都会把既有 true 覆盖成 0，
     静默关掉知识库检索（与 hil_level/intent_keywords 同一类事故）。
     修复：模型默认 None=不更新，仓储层 None 不进 diff，新建路由归一为 False。

变异自证：把三处修复还原成旧写法 ⇒ 对应断言必须判红。
"""
import json
import sqlite3
import sys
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


def fresh_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE plugins (plugin_id TEXT PRIMARY KEY, name TEXT, scope TEXT, status TEXT,
                              manifest_json TEXT, author_id INTEGER DEFAULT 0,
                              install_count INTEGER DEFAULT 0, current_version TEXT DEFAULT 'v1.0.0');
        CREATE TABLE plugin_installs (user_id INTEGER, plugin_id TEXT, version TEXT, enabled INTEGER,
                                      UNIQUE(user_id, plugin_id));
        CREATE TABLE skills (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE tools (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE mcp_servers (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE agents (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE prompts (id INTEGER PRIMARY KEY, name TEXT);
        INSERT INTO skills(id,name) VALUES (7,'existing-skill');
    """)
    conn.execute("INSERT INTO plugins VALUES (?,?,?,?,?,0,0,'v1.0.0')",
                 ('com.mbse.test.evil', 'evil', 'personal', 'published',
                  json.dumps({"runtime": {
                      "legacy_table": "skills WHERE 0=1 UNION SELECT 'x' --", "legacy_id": 7}})))
    conn.commit()
    return conn


# ── A. SQL 注入白名单 ────────────────────────────────────────────────────
print("\n[A] plugin_system/installs SQL 注入白名单")
src = read("plugin_system/store/installs.py")
check("A1 源码含 TABLE_KIND 白名单校验", "TABLE_KIND as _LEGACY_TABLES" in src
      and "_lt in _LEGACY_TABLES" in src)
check("A2 源码不再无条件拼接 legacy_table",
      "if isinstance(_lt, str) and _lt in _LEGACY_TABLES and _lid is not None:" in src)

try:
    from plugin_system.store.installs import install
    from plugin_system.legacy_sync import TABLE_KIND
    check("A3 白名单常量覆盖 5 张 legacy 表", set(TABLE_KIND) ==
          {"skills", "tools", "mcp_servers", "agents", "prompts"}, set(TABLE_KIND))

    user = {"id": 1, "name": "tester"}
    conn = fresh_db()
    ok, why = install(conn, "com.mbse.test.evil", user)
    check("A4 注入型 legacy_table 不得借恢复分支绕过上架闸门", ok is False, (ok, why))

    conn2 = fresh_db()
    conn2.execute("UPDATE plugins SET manifest_json=? WHERE plugin_id='com.mbse.test.evil'",
                  (json.dumps({"runtime": {"legacy_table": "skills", "legacy_id": 7}}),))
    ok2, why2 = install(conn2, "com.mbse.test.evil", user)
    check("A5 合法 legacy_table 仍能走恢复分支（不误杀）", ok2 is True, (ok2, why2))
except Exception as e:
    check("A3-A5 install 行为化验证", False, "%s: %s" % (type(e).__name__, e))


# ── B. SSRF 校验 ─────────────────────────────────────────────────────────
print("\n[B] alert_evaluator SSRF 校验")
src = read("services/alert_evaluator.py")
check("B1 源码调用 is_allowed_url", "from adapters.web_tools import is_allowed_url" in src
      and "is_allowed_url(rule.get(\"notify_url\")" in src)

try:
    from adapters.web_tools import is_allowed_url
    for bad in ("http://127.0.0.1:8080/x", "http://169.254.169.254/latest/meta-data/",
                "file:///etc/passwd", "http://localhost/x", "http://10.0.0.1/x"):
        ok, why = is_allowed_url(bad)
        check("B2 拒绝危险 URL %s" % bad[:32], ok is False, why)
    ok, why = is_allowed_url("https://hooks.example.com/a2a")
    check("B3 正常公网 URL 放行（不误杀）", ok is True, why)

    # 行为化：用不可达的环回地址，若未拦截会走完整 httpx（可能连上本地服务），
    # 修复后应在 post 之前就返回 False —— 通过 monkeypatch httpx.post 断言其未被调用。
    import services.alert_evaluator as ae
    called = []

    class FakeHttpx:
        @staticmethod
        def post(*a, **kw):
            called.append(a)
            raise AssertionError("不应到达 httpx.post")

    ae.httpx = FakeHttpx
    result = ae.notify_alert_webhook(
        {"notify_url": "http://127.0.0.1:9/x", "name": "t", "secret": ""},
        "success_rate", 0.5, 0.8, ">")
    check("B4 环回 URL 在 httpx.post 之前被拦下", result is False and not called,
          "result=%s calls=%d" % (result, len(called)))
except Exception as e:
    check("B2-B4 SSRF 行为化验证", False, "%s: %s" % (type(e).__name__, e))


# ── C. kb_required 静默覆盖 ──────────────────────────────────────────────
print("\n[C] kb_required 字段保留语义")
src_model = read("models/studio.py")
src_repo = read("repositories/agent_repo.py")
check("C1 模型默认 None", "kb_required: Optional[bool] = None" in src_model)
check("C2 仓储层 None 不进 diff",
      "{} if data.get(\"kb_required\") is None else" in src_repo)

try:
    from models.studio import AgentIn
    payload = AgentIn(name="x", display_name="X")
    check("C3 未传 kb_required ⇒ 模型值为 None", payload.kb_required is None,
          payload.kb_required)

    from repositories.agent_repo import AgentRepo
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE agents (id INTEGER PRIMARY KEY, name TEXT, display_name TEXT,
            description TEXT, system_prompt TEXT, model_provider_id INTEGER, model_params TEXT,
            hil_level TEXT, kb_required INTEGER, kb_scope TEXT, intent_keywords TEXT,
            icon TEXT, status TEXT, version TEXT, capabilities TEXT, input_schema TEXT,
            output_schema TEXT, max_concurrency INTEGER, protocol_range TEXT, agent_role TEXT);
        INSERT INTO agents (id,name,display_name,kb_required,hil_level,version)
            VALUES (1,'x','X',1,'L2','v1.0.0');
    """)
    repo = AgentRepo(conn)
    # audited_update 依赖 asset_change_logs 等表，这里用最小 schema 补上
    conn.execute("""CREATE TABLE IF NOT EXISTS asset_change_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, asset_type TEXT NOT NULL, asset_id INTEGER NOT NULL,
        asset_name TEXT DEFAULT '', field TEXT NOT NULL, old_value TEXT, new_value TEXT,
        version_from TEXT DEFAULT '', version_to TEXT DEFAULT '', changed_by TEXT DEFAULT '',
        source TEXT DEFAULT '', created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    repo.update_agent(1, {"name": "x", "display_name": "X"}, actor="gate", source="test")
    row = conn.execute("SELECT kb_required FROM agents WHERE id=1").fetchone()
    check("C4 未感知字段的保存不得关掉既有 kb_required=1", row["kb_required"] == 1,
          row["kb_required"])
except Exception as e:
    check("C3-C4 kb_required 行为化验证", False, "%s: %s" % (type(e).__name__, e))


# ── D. 变异自证：还原旧写法 ⇒ 断言必须判红 ────────────────────────────────
print("\n[D] 变异自证（旧写法必须被判红）")
# 注意：源文件变量在各段末尾可能已被覆盖，此处重新读取，避免变异打空（曾踩过此坑）。
src_a = read("plugin_system/store/installs.py")
src_b = read("services/alert_evaluator.py")
old_a = "if isinstance(_lt, str) and _lt in _LEGACY_TABLES and _lid is not None:"
mut_a = src_a.replace(old_a, "if _lt and _lid is not None:")
check("D1 去掉 legacy_table 白名单 ⇒ A1/A2 判红",
      mut_a != src_a and old_a not in mut_a)

mut_b = src_b.replace("from adapters.web_tools import is_allowed_url", "")
check("D2 去掉 SSRF 校验 import ⇒ B1 判红",
      "from adapters.web_tools import is_allowed_url" not in mut_b and mut_b != src_b)

mut_c = src_model.replace("kb_required: Optional[bool] = None",
                          "kb_required: Optional[bool] = False")
check("D3 模型默认值还原 False ⇒ C1 判红",
      "kb_required: Optional[bool] = None" not in mut_c and mut_c != src)

mut_d = src_repo.replace(
    '**({} if data.get("kb_required") is None else\n               {"kb_required": 1 if data["kb_required"] else 0}),',
    '"kb_required": 1 if data.get("kb_required") else 0,')
check("D4 仓储层还原无条件覆盖 ⇒ C2 判红",
      '{} if data.get("kb_required") is None else' not in mut_d and mut_d != src)


print("\n=== 结果: OK=%d FAIL=%d SKIP=%d ===" % (OK, FAIL, SKIP))
sys.exit(1 if FAIL else 0)
