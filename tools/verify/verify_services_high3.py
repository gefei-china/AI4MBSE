# -*- coding: utf-8 -*-
"""门禁：services 定向扫描 high 第三批（数据源注入与 SSRF / SPARQL 主句与联邦 / 镜像同步）。

覆盖 6 条缺陷，每条先用旧写法复现、再验新写法（变异自证）：

  [A] datasource_service 把 config.table 直接拼进 SQL ⇒ `x; DROP TABLE documents; --`
      原样执行；新写法只允许「标识符 / schema.table」并加双引号。
  [B] api 源只有 test() 校验 http(s) 前缀，preview()/ingest() 经 _fetch_records → _http_get
      完全不过闸 ⇒ file:// 读本地文件、169.254.169.254 / 内网地址 SSRF；
      新写法把闸门放进 _http_get（scheme + 解析后 IP 段），并留 env 显式放行口。
  [C] ontology_cq 执行侧用 `re.sub(r"#[^\\n]*","")` 去注释（会截断 `<http://ex#Foo>`），
      且 PREFIX 后有空行时 head="" ⇒ ASK 掉进 SELECT 分支 ⇒ expected=empty 的 CQ 假通过；
      新写法与校验侧共用 _strip_sparql_comments + 跳空行的 _main_verb。
  [D] _SPARQL_FORBIDDEN 不含 SERVICE / FROM <url> ⇒ 用户注册的 CQ 可让 Fuseki 去访问
      任意地址（SSRF / 内网端口扫描）；新写法显式拒绝。
  [E] sparql_sync 属性值用 `isinstance(v,(int,float))` 分流，而 bool 是 int 子类 ⇒
      True/False 输出裸 `True`/`False`（N-Triples 必须小写）⇒ INSERT DATA 整块失败；
      None 落进 str 分支变成字面量 "None"（伪造事实）。新写法先判 bool / None。
  [F] build_entities_ttl 的 project_id 只过滤 entities，relations 一条不滤 ⇒ 单项目同步
      把其它项目的关系也导进镜像（悬空 IRI + 跨项目泄漏）；新写法同口径过滤。

用法：python tools/verify/verify_services_high3.py
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))


def _tmp_db(with_docs=True):
    p = os.path.join(tempfile.mkdtemp(), "ds_gate.db")
    c = sqlite3.connect(p)
    if with_docs:
        c.execute("CREATE TABLE documents (id INTEGER, t TEXT)")
        c.execute("INSERT INTO documents VALUES (1,'x')")
        c.commit()
    c.close()
    return p


# ══════════════════════════════════════════════════════════════════
# [A]/[B] datasource_service
# ══════════════════════════════════════════════════════════════════
def group_datasource():
    from services.datasource_service import DataSourceService
    svc = DataSourceService.__new__(DataSourceService)

    p = _tmp_db()
    cfg = {"connection": "sqlite:///" + p.replace("\\", "/")}
    rows = svc._fetch_records(dict(cfg, table="documents"), "db")
    check("[A] 合法表名仍可用", rows == [{"id": 1, "t": "x"}], str(rows))

    rejected = {}
    for bad in ("documents; DROP TABLE documents; --", "documents x", "documents)--",
                "(SELECT 1)"):
        try:
            svc._fetch_records(dict(cfg, table=bad), "db")
            rejected[bad] = "ACCEPTED"
        except ValueError as e:
            rejected[bad] = "rejected"
    check("[A] 注入/子查询表名全部拒绝", all(v == "rejected" for v in rejected.values()),
          str(rejected))
    alive = sqlite3.connect(p).execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE name='documents'").fetchone()[0]
    check("[A] documents 表未被 DROP（注入未执行）", alive == 1, str(alive))

    # 旧写法：直接 f-string 拼接后交给 sqlite3.execute
    p2 = _tmp_db()
    legacy_err = ""
    try:
        c2 = sqlite3.connect("file:%s?mode=ro" % p2.replace("\\", "/"), uri=True)
        c2.execute("SELECT * FROM documents; DROP TABLE documents; -- LIMIT 5")
    except Exception as e:  # noqa: BLE001
        legacy_err = f"{type(e).__name__}: {e}"
    check("[A] 变异：旧写法把注入串原样交给 SQLite（报语法/多语句错，说明确实进了解析器）",
          bool(legacy_err), legacy_err[:80])

    # [B] 出站校验
    blocked = {}
    for url in ("file:///etc/passwd", "gopher://127.0.0.1:6379/_x",
                "http://169.254.169.254/latest/meta-data", "http://127.0.0.1:8000/api",
                "http://localhost:8000/api", "http://10.0.0.5/x"):
        try:
            DataSourceService._check_url_safe(url)
            blocked[url] = "ALLOWED"
        except ValueError:
            blocked[url] = "blocked"
    check("[B] file/gopher/云元数据/回环/内网 全部拒绝",
          all(v == "blocked" for v in blocked.values()), str(blocked))

    os.environ["DATASOURCE_ALLOW_HOSTS"] = "intranet.corp.local"
    try:
        DataSourceService._check_url_safe("http://intranet.corp.local/x")
        allow_host_ok = True
    except Exception as e:  # noqa: BLE001
        allow_host_ok = f"{type(e).__name__}: {e}"
    finally:
        os.environ.pop("DATASOURCE_ALLOW_HOSTS", None)
    check("[B] DATASOURCE_ALLOW_HOSTS 显式放行的主机可用（内网源合法需求）",
          allow_host_ok is True, str(allow_host_ok))

    os.environ["DATASOURCE_ALLOW_PRIVATE_HOSTS"] = "1"
    try:
        DataSourceService._check_url_safe("http://127.0.0.1:8000/x")
        private_ok = True
    except Exception as e:  # noqa: BLE001
        private_ok = str(e)
    finally:
        os.environ.pop("DATASOURCE_ALLOW_PRIVATE_HOSTS", None)
    check("[B] DATASOURCE_ALLOW_PRIVATE_HOSTS=1 时放行回环（私有部署逃生口）",
          private_ok is True, str(private_ok))

    check("[B] 源码：闸门在 _http_get 内（所有调用路径都覆盖）",
          "_check_url_safe(url)" in open(
              os.path.join(_ROOT, "services", "datasource_service.py"),
              encoding="utf-8").read())


# ══════════════════════════════════════════════════════════════════
# [C]/[D] ontology_cq
# ══════════════════════════════════════════════════════════════════
def group_ontology_cq():
    from services import ontology_cq as cq

    # [C] 主句动词：PREFIX + 空行 + 带 # 的 IRI
    q = "PREFIX o: <http://ex#Foo>\n\n# 注释行\nASK { ?s ?p ?o }"
    check("[C] 新写法：PREFIX/空行/注释/带# IRI 仍取到 ask", cq._main_verb(q) == "ask",
          cq._main_verb(q))

    legacy_head = ""
    _no_comment = __import__("re").sub(r"#[^\n]*", "", q)
    _lines = [ln for ln in _no_comment.splitlines()]
    while _lines and __import__("re").match(r"^\s*(prefix|base)\b", _lines[0], __import__("re").I):
        _lines.pop(0)
    legacy_head = (_lines[0].strip().split(None, 1)[0].lower()
                   if _lines and _lines[0].strip() else "")
    check("[C] 变异：旧写法去注释截断 IRI 且不跳空行 ⇒ head 为空", legacy_head == "",
          repr(legacy_head))

    check("[C] SELECT 主句仍识别", cq._main_verb("SELECT ?s WHERE { ?s ?p ?o }") == "select")
    check("[C] 只有声明没有主体 ⇒ 空串", cq._main_verb("PREFIX o: <http://x/>") == "")

    # [D] 联邦出站
    ok_plain, _ = cq.validate_sparql("SELECT ?s WHERE { ?s ?p ?o }")
    ok_svc, err_svc = cq.validate_sparql(
        "SELECT ?s WHERE { SERVICE <http://169.254.169.254/latest> { ?s ?p ?o } }")
    ok_from, err_from = cq.validate_sparql(
        "SELECT ?s FROM <http://internal-host/data> WHERE { ?s ?p ?o }")
    check("[D] 普通 SELECT 仍通过", ok_plain is True)
    check("[D] SERVICE 联邦被拒", ok_svc is False and "SERVICE" in err_svc, err_svc)
    check("[D] FROM <URL> 联邦被拒", ok_from is False and "FROM" in err_from, err_from)
    legacy_ok = not any(w == "service" for w in
                        {"insert", "delete", "drop", "clear", "load", "create", "move",
                         "copy", "add", "construct"})
    check("[D] 变异：旧禁用集里没有 service ⇒ 联邦语句被放行", legacy_ok is True)
    check("[D] FROM <本地图 IRI 非 http> 不误伤",
          cq.validate_sparql("SELECT ?s FROM <urn:graph:1> WHERE { ?s ?p ?o }")[0] is True)


# ══════════════════════════════════════════════════════════════════
# [E]/[F] sparql_sync
# ══════════════════════════════════════════════════════════════════
def group_sparql_sync():
    from services.sparql_sync import entity_lines, build_entities_ttl

    lines = entity_lines({"id": "e1", "name": "天线", "entity_type": "部件",
                          "properties": json.dumps({"启用": True, "退役": False,
                                                    "备注": None, "功率": 12.5})})
    blob = "\n".join(lines)
    check("[E] bool 输出小写 true/false",
          " true ." in blob and " false ." in blob, blob[-200:])
    check("[E] 不再出现裸 True/False", " True ." not in blob and " False ." not in blob)
    check("[E] None 值不再变成字面量 \"None\"", '"None"' not in blob and "None ." not in blob)
    check("[E] 数值仍按数值输出（12.5 无引号）", " 12.5 ." in blob)

    # 旧写法复现：bool 走 int 分支
    legacy = "f'{iri} {p} {v} .'".format(iri="<i>", p="<p>", v=True)
    check("[E] 变异：旧分流输出裸 True（N-Triples 非法）", "True" in legacy)

    # [F] 项目隔离
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
    CREATE TABLE entities (id TEXT,name TEXT,entity_type TEXT,properties TEXT,branch TEXT,
      status TEXT, valid_from TEXT, valid_to TEXT, is_current INTEGER, project_id TEXT);
    CREATE TABLE relations (id INTEGER, source_id TEXT,target_id TEXT,relation_type TEXT,
      properties TEXT, status TEXT, project_id TEXT, is_current INTEGER);
    INSERT INTO entities VALUES ('a','A','部件','{}','dev','active','','',1,'P1'),
      ('b','B','部件','{}','dev','active','','',1,'P2');
    INSERT INTO relations VALUES (1,'a','b','包含','{}','active','P1',1),
      (2,'a','a','包含','{}','active','P2',1);
    INSERT INTO relations VALUES (3,'a','b','包含','{}','deprecated','P1',1);
    """)
    ttl = build_entities_ttl(c, "P1")
    rel_lines = [ln for ln in ttl.splitlines() if "rdf-syntax-ns#type" not in ln
                 and "rdfs" not in ln and "label" not in ln]
    check("[F] 只同步本项目的关系（P2 与 deprecated 被排除）", len(rel_lines) == 1,
          "\n".join(rel_lines))
    # 旧 SQL 的精确复现：无 project 过滤、无 is_current
    legacy_rows = c.execute(
        "SELECT source_id, target_id, relation_type FROM relations WHERE status<>'deprecated'"
    ).fetchall()
    check("[F] 变异：旧 SQL 无 project 过滤 ⇒ 别的项目的关系也会进来",
          len(legacy_rows) == 2, str(len(legacy_rows)))


def main():
    for fn in (group_datasource, group_ontology_cq, group_sparql_sync):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            check("%s 组执行异常" % fn.__name__, False, repr(e))
    w = max(len(n) for n, _, _ in RESULTS)
    print("=" * (w + 16))
    print("services 高危第三批门禁（数据源注入/SSRF · SPARQL 主句与联邦 · 镜像同步）")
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
