# -*- coding: utf-8 -*-
"""门禁：services 定向扫描 high 第二批（能力治理脱敏 / 绑定判定 / 视图选择与隔离）。

覆盖 6 条缺陷，每条先用旧写法复现、再验新写法（变异自证）：

  [A] capability_admin._get_one(agent) 的脱敏判据 `len(str(...)) < 0` 恒假 ⇒ pop 永不执行，
      配合 SELECT * 把整段 system_prompt 交给模型；新写法无条件 pop，只留长度。
  [B] capability_admin._get_one(tool) 用 SELECT * 返回 config（HTTP 工具的 url/headers/body
      常含 API Key / Bearer Token）；新写法显式列清单 + config_redacted 标记。
  [C] capability_graph 的 MCP 提示用 `length(tool_meta)` 当闸门却解析**另一列** tools，
      且 json.loads 无保护、重查 `_one(...)["tools"]` 遇 None 直接 TypeError
      ⇒ 一条脏数据打断整条绑定审计链；新写法同列计数 + _count_tools 兜底。
  [D] capability_graph 的 is_builtin 把 `source=='builtin'` OR 进判据，与 _builtin_names 的
      docstring（注入只认 BUILTIN_DESC 键）矛盾 ⇒ 停用的"builtin 来源但非注入集"工具被报 bypass；
      新写法只认 BUILTIN_DESC 键。
  [E] view_generator 的 `if not types` 把 INTENT_VIEWS 里 knowledge_qa/chat 的**空列表**
      （语义=不生成视图）当成"未指定" ⇒ 反而生成全部 10 张图；新写法区分 None 与 []。
  [F] view_generator._load_graph 解析了 project_id 却从不使用 ⇒ 同分支下所有项目的实体/关系
      混进同一张视图；新写法限定「本项目 + 未归属项目」。

用法：python tools/verify/verify_services_high2.py
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))


def _conn(ddl, seed=""):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(ddl)
    if seed:
        c.executescript(seed)
    return c


# ══════════════════════════════════════════════════════════════════
# [A]/[B] capability_admin 脱敏
# ══════════════════════════════════════════════════════════════════
def group_cap_admin():
    from services.capability_admin import _get_one

    ddl = """
    CREATE TABLE agents (id INTEGER PRIMARY KEY, name TEXT, display_name TEXT, description TEXT,
      system_prompt TEXT, model_provider_id INTEGER, model_params TEXT, hil_level TEXT,
      kb_required INTEGER, intent_keywords TEXT, icon TEXT, status TEXT, version TEXT,
      builtin INTEGER, agent_role TEXT, created_at TEXT, updated_at TEXT);
    CREATE TABLE agent_tools (agent_id INTEGER, tool_type TEXT, tool_name TEXT, enabled INTEGER);
    CREATE TABLE tools (id INTEGER PRIMARY KEY, name TEXT, source TEXT, mcp_server_id INTEGER,
      description TEXT, status TEXT, builtin INTEGER, scope TEXT, source_ref TEXT, pinned INTEGER,
      install_count INTEGER, origin TEXT, eval_set TEXT, last_reviewed TEXT, created_at TEXT,
      input_schema TEXT, version TEXT, side_effect TEXT, risk_level TEXT, owner TEXT,
      allowed_roles TEXT, kind TEXT, config TEXT, retry_policy TEXT, fallback_to TEXT,
      side_effect_source TEXT, rule_version TEXT);
    """
    seed = """
    INSERT INTO agents (id,name,display_name,status,system_prompt)
      VALUES (1,'analyst','分析师','active','你是内部专家，口令=TOPSECRET-PROMPT');
    INSERT INTO tools (id,name,source,status,kind,config) VALUES
      (1,'http_pull','mcp','active','http',
       '{"url":"https://api.example.com","headers":{"Authorization":"Bearer sk-live-abc123"}}');
    """
    conn = _conn(ddl, seed)

    # [A] 旧判据恒假 ⇒ 不脱敏
    d_old = dict(conn.execute("SELECT * FROM agents WHERE id=1").fetchone())
    _old_len = len(str(d_old.get("system_prompt") or ""))
    d_old.pop("system_prompt", None) if _old_len < 0 else None
    check("[A] 变异：旧判据 len<0 恒假 ⇒ system_prompt 留在返回值里",
          "system_prompt" in d_old)

    a = _get_one(conn, "agent", "1")
    check("[A] 新写法：返回值不含 system_prompt",
          "system_prompt" not in a, str(list(a or {}))[:200])
    check("[A] 新写法：仍能看出提示词配置了（长度 > 0）",
          int(a.get("system_prompt_len") or 0) == _old_len and _old_len > 0,
          str(a.get("system_prompt_len")))
    check("[A] 序列化后不含提示词正文", "TOPSECRET-PROMPT" not in json.dumps(a, ensure_ascii=False))

    # [B] 旧写法 SELECT * ⇒ config 原样返回
    t_old = dict(conn.execute("SELECT * FROM tools WHERE id=1").fetchone())
    check("[B] 变异：旧写法 SELECT * 带出 config（含 Bearer Token）",
          "sk-live-abc123" in json.dumps(t_old, ensure_ascii=False))

    t = _get_one(conn, "tool", "http_pull")
    blob = json.dumps(t, ensure_ascii=False)
    check("[B] 新写法：不含 config 列", "config" not in t, str(list(t or {}))[:200])
    check("[B] 新写法：序列化后无凭据", "sk-live-abc123" not in blob and "api.example.com" not in blob)
    check("[B] 新写法：用 config_redacted 告知「有配置但已脱敏」",
          t.get("config_redacted") is True)
    # 无配置的工具标记为 False（信息不丢）
    conn.execute("INSERT INTO tools (id,name,source,status,kind,config) "
                 "VALUES (2,'plain','builtin','active','local','{}')")
    t2 = _get_one(conn, "tool", "plain")
    check("[B] 无 config 的工具 config_redacted=False", t2.get("config_redacted") is False)


# ══════════════════════════════════════════════════════════════════
# [C]/[D] capability_graph 绑定判定
# ══════════════════════════════════════════════════════════════════
def group_cap_graph():
    from services import capability_graph as cg

    ddl = """
    CREATE TABLE mcp_servers (id INTEGER PRIMARY KEY, name TEXT, status TEXT, enabled INTEGER,
      latency_ms INTEGER, last_error TEXT, last_check TEXT, tools TEXT, tool_meta TEXT);
    CREATE TABLE tools (id INTEGER PRIMARY KEY, name TEXT, source TEXT, status TEXT,
      kind TEXT, config TEXT);
    """
    conn = _conn(ddl)
    conn.execute("INSERT INTO mcp_servers (id,name,status,enabled,latency_ms,tools) "
                 "VALUES (1,'m1','online',1,12,'not-a-json')")

    # [C] 旧写法：闸门看 tool_meta 长度（为 0 时走 `0 and ...` 短路，看似"不崩"，
    #     但 tool_meta 有长度而 tools 是脏数据时 json.loads 直接抛，打断整条审计）
    legacy_raised = False
    try:
        row = dict(conn.execute("SELECT * FROM mcp_servers WHERE id=1").fetchone())
        _hint = (row["tools"] and len(json.loads(row["tools"])) or 0)   # ← 旧解析路径
    except Exception:
        legacy_raised = True
    check("[C] 变异：旧解析路径遇脏 tools 抛异常", legacy_raised)

    r = cg.judge_binding(conn, "mcp", "m1")
    check("[C] 新写法：脏 tools 不抛，hint 计 0 个工具",
          "0 个工具" in (r.get("hint") or ""), str(r.get("hint"))[:120])
    conn.execute("UPDATE mcp_servers SET tools=? WHERE id=1",
                 (json.dumps([{"name": "a"}, {"name": "b"}, {"name": "c"}]),))
    r2 = cg.judge_binding(conn, "mcp", "m1")
    check("[C] 新写法：合法 tools 按数组长度计数（3）", "3 个工具" in (r2.get("hint") or ""),
          str(r2.get("hint"))[:120])

    # [D] builtin 判定只认 BUILTIN_DESC 键
    conn.execute("INSERT INTO tools (id,name,source,status,kind,config) "
                 "VALUES (10,'entity_create','builtin','disabled','local','{}')")
    _orig = cg._builtin_names
    cg._builtin_names = lambda: {"validate"}      # 注入集里没有 entity_create
    try:
        _row10 = dict(conn.execute("SELECT * FROM tools WHERE id=10").fetchone())
        # 旧判据的精确复现：source=='builtin' OR name in BUILTIN_DESC
        legacy_is_builtin = ((_row10["source"] or "") == "builtin"
                             or _row10["name"] in cg._builtin_names())
        r3 = cg.judge_binding(conn, "tool", "entity_create")
    finally:
        cg._builtin_names = _orig
    check("[D] 变异：旧写法 OR source=='builtin' ⇒ 判成内置（报 bypass）",
          legacy_is_builtin is True and "entity_create" not in {"validate"})
    check("[D] 新写法：不在 BUILTIN_DESC 的停用工具 → off（不是 bypass）",
          r3.get("state") == "off", str(r3)[:220])

    conn.execute("INSERT INTO tools (id,name,source,status,kind,config) "
                 "VALUES (11,'validate','builtin','disabled','local','{}')")
    cg._builtin_names = lambda: {"validate"}
    try:
        r4 = cg.judge_binding(conn, "tool", "validate")
    finally:
        cg._builtin_names = _orig
    check("[D] 真内置（在 BUILTIN_DESC 且停用）仍报 bypass", r4.get("state") == "bypass",
          str(r4)[:220])


# ══════════════════════════════════════════════════════════════════
# [E]/[F] view_generator
# ══════════════════════════════════════════════════════════════════
def group_view_generator():
    import core.domain.sysml_ast as ast
    from services import view_generator as vg

    fake = {"nodes": [{"id": "n1", "name": "A", "entity_type": "部件", "properties": {}}],
            "edges": []}
    _orig_parse = ast.parse_strict
    ast.parse_strict = lambda code: fake
    try:
        # 旧写法：空列表被当成"未指定" ⇒ 全量 10 种
        legacy_types = []
        if not legacy_types:
            legacy_types = vg.INTENT_VIEWS.get("chat")
        if not legacy_types:
            legacy_types = list(vg.VIEW_TYPES)
        check("[E] 变异：旧写法 chat 意图落到全量视图", len(legacy_types) == len(vg.VIEW_TYPES),
              str(len(legacy_types)))

        r_chat = vg.generate_views_from_sysml("x", view_types=None, intent="chat")
        check("[E] 新写法：chat / knowledge_qa 不生成任何视图",
              (r_chat.get("views") or {}) == {} and vg.INTENT_VIEWS["knowledge_qa"] == [],
              str(list((r_chat.get("views") or {}).keys())))

        r_design = vg.generate_views_from_sysml("x", view_types=None, intent="design")
        check("[E] 新写法：有映射的意图仍按映射出图（design = BDD/IBD/PKG/PAR）",
              set((r_design.get("views") or {}).keys()) == set(vg.INTENT_VIEWS["design"]),
              str(list((r_design.get("views") or {}).keys())))

        r_none = vg.generate_views_from_sysml("x", view_types=None, intent=None)
        check("[E] 新写法：无意图仍全量（未指定语义不变）",
              len(r_none.get("views") or {}) == len(vg.VIEW_TYPES),
              str(len(r_none.get("views") or {})))

        r_explicit_empty = vg.generate_views_from_sysml("x", view_types=[], intent="design")
        check("[E] 显式 [] = 明确不生成（优先于意图映射）",
              (r_explicit_empty.get("views") or {}) == {})
    finally:
        ast.parse_strict = _orig_parse

    # [F] 项目隔离
    ddl = """
    CREATE TABLE entities (id TEXT, name TEXT, entity_type TEXT, properties TEXT DEFAULT '{}',
      branch TEXT, status TEXT DEFAULT 'active', project_id TEXT DEFAULT '');
    CREATE TABLE relations (id INTEGER PRIMARY KEY, source_id TEXT, target_id TEXT,
      relation_type TEXT, properties TEXT DEFAULT '{}', branch TEXT, status TEXT DEFAULT 'active',
      project_id TEXT DEFAULT '');
    """
    conn = _conn(ddl)
    conn.executescript("""
      INSERT INTO entities (id,name,entity_type,branch,project_id) VALUES
        ('a1','本项目件','部件','dev','proj-A'),
        ('b1','别的项目件','部件','dev','proj-B'),
        ('c1','未归属件','部件','dev','');
      INSERT INTO relations (source_id,target_id,relation_type,branch,project_id) VALUES
        ('a1','b1','连接','dev','proj-A'),
        ('a1','c1','连接','dev','proj-B');
    """)
    ents, rels = vg._load_graph(conn, "dev", "proj-A")
    names = {e["name"] for e in ents}
    check("[F] 新写法：只取本项目 + 未归属，排除其它项目",
          names == {"本项目件", "未归属件"}, str(names))
    check("[F] 关系同样按项目隔离（proj-B 的关系被排除）",
          len(rels) == 1 and rels[0]["source"] == "a1" and rels[0]["target"] == "b1", str(rels))

    ents_all, _ = vg._load_graph(conn, "dev", "")
    check("[F] 未配置项目（空串）时保持全量（旧行为不变）",
          {e["name"] for e in ents_all} == {"本项目件", "别的项目件", "未归属件"},
          str({e["name"] for e in ents_all}))


def main():
    for fn in (group_cap_admin, group_cap_graph, group_view_generator):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            check("%s 组执行异常" % fn.__name__, False, repr(e))
    w = max(len(n) for n, _, _ in RESULTS)
    print("=" * (w + 16))
    print("services 高危第二批门禁（治理脱敏 / 绑定判定 / 视图选择与隔离）")
    print("=" * (w + 16))
    for n, ok, detail in RESULTS:
        print("  [%s] %s%s" % ("OK" if ok else "FAIL", n,
                               ("  — " + detail) if (detail and not ok) else ""))
    bad = [x for x in RESULTS if not x[1]]
    print("-" * (w + 16))
    print("合计 %d 项，通过 %d，失败 %d" % (len(RESULTS), len(RESULTS) - len(bad), len(bad)))
    for n, _, d in bad:
        print("  - %s：%s" % (n, d[:200]))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
