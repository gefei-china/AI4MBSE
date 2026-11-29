# -*- coding: utf-8 -*-
"""ocr scan（services 批）critical 的修复门禁。

  A. entity_resolver.review_candidate：签名被写坏（`operator: ""` 是注解、
     默认值错挂到名为 `str` 的参数）⇒ 3 参调用直接 TypeError（去重确认全挂）
  B. graph_provenance._version_chain：查 sysml_versions 不存在的列 ⇒ 恒 []
  C. job_queue.pick_next：领取缺 CAS ⇒ 两个 worker 同领一单（重复执行）
  D. orch_supervisor：分桶键缺失 ⇒ KeyError 被吞 ⇒ **整轮扫描中断**
  E. ontology_cq：注释剥离不认字面量/IRI ⇒ 校验文本 ≠ 执行文本（白名单可绕过）
  F. sparql_sync：只捕 FusekiUnavailable ⇒ CLEAR 之后写失败冒泡成 500
  G. staging_fuse：sqlite3.Row 没有 .get() ⇒ 属性维度静默不参与打分
  H. swrl_engine：陈旧清理无闸 ⇒ 物化失败/规则子集时误删待审事实
  I. meta_tools：顶层 target 未透传 ⇒ 除新建外的能力动作全部不可用
  J. vector2graph：确认期写库未按 (id, branch) 隔离 ⇒ 改写别的分支副本

运行：
    .venv/Scripts/python.exe -X utf8 tools/verify/verify_scan_services_fixes.py
"""
import inspect
import json
import os
import sqlite3
import sys
import types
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
# A. review_candidate 签名
# ══════════════════════════════════════════════════════════════════════
from services import entity_resolver as ER  # noqa: E402


def _sig_ok(fn) -> bool:
    """判据：不接受名为 `str` 的参数；operator 必须有默认值（可 3 参调用）。"""
    ps = inspect.signature(fn).parameters
    if "str" in ps:
        return False
    op = ps.get("operator")
    return op is not None and op.default is not inspect.Parameter.empty


check("A1 review_candidate 参数表合法（无 `str` 形参、operator 有默认值）",
      _sig_ok(ER.review_candidate),
      str(inspect.signature(ER.review_candidate)))


# 变异自证：旧签名确实会被判红，且确实无法 3 参调用
def _legacy_sig(conn, cid: int, action: str, operator: "", branch: str = "personal",
                str="知识工程师") -> dict:      # noqa: A002
    return {}


check("A2 变异自证：旧签名被判据判红", _sig_ok(_legacy_sig) is False)
try:
    _legacy_sig(None, 1, "reject")
    _legacy_raises = False
except TypeError:
    _legacy_raises = True
check("A3 变异自证：旧签名 3 参调用确实 TypeError（这就是线上故障形态）", _legacy_raises)

_c = mem("""CREATE TABLE entity_dup_candidates(
    id INTEGER PRIMARY KEY, keep_id TEXT, dup_id TEXT, score REAL, method TEXT,
    status TEXT, reviewed_by TEXT, reviewed_at TEXT)""",
         "INSERT INTO entity_dup_candidates VALUES(1,'k','d',0.9,'m','pending',NULL,NULL)")
_r = None
try:
    _r = ER.review_candidate(_c, 1, "reject")     # 只给 3 个位置参数（路由层就是这样调的）
    _a_ok = bool(_r and _r.get("ok"))
except Exception as e:                            # noqa: BLE001
    _a_ok = False
    _r = e
check("A4 3 参调用可执行并驳回成功（路由层真实调用形态）", _a_ok, str(_r))


# ══════════════════════════════════════════════════════════════════════
# B. graph_provenance._version_chain
# ══════════════════════════════════════════════════════════════════════
from services.graph_provenance import GraphProvenanceService  # noqa: E402

_vc = mem("""CREATE TABLE sysml_versions(
    id INTEGER PRIMARY KEY, artifact_id INTEGER, conversation_id INTEGER, message_id INTEGER,
    project_id INTEGER, version_label TEXT, content TEXT, diff TEXT, element_summary TEXT,
    parent_id INTEGER, status TEXT, adopted INTEGER, imported_batch TEXT,
    created_by TEXT, created_at TEXT, code_text TEXT)""",
          "INSERT INTO sysml_versions(id,version_label,status,parent_id,created_by,created_at)"
          " VALUES(2,'v0.2','current',1,'w','2026-11-01'),(1,'v0.1','historical',NULL,'w','2026-10-01')")
_chain = GraphProvenanceService(_vc)._version_chain(2)
check("B1 version_chain 不再因列不存在而恒空", len(_chain) == 2, json.dumps(_chain, ensure_ascii=False))
check("B2 沿 parent_id 串出真实修订链（新→旧）",
      bool(_chain) and _chain[0].get("version_label") == "v0.2"
      and _chain[1].get("version_label") == "v0.1", json.dumps(_chain, ensure_ascii=False))

# 变异自证：旧 SQL 在同样的库上必抛（被 _safe_rows 吞成 []）
try:
    _vc.execute("""SELECT id, version, sysml_version, created_by, created_at, message
                   FROM sysml_versions WHERE id=? OR sysml_version_id=?""", (2, 2)).fetchall()
    _legacy_b_raises = False
except sqlite3.OperationalError:
    _legacy_b_raises = True
check("B3 变异自证：旧 SQL 确实 OperationalError（恒 [] 的成因）", _legacy_b_raises)


# ══════════════════════════════════════════════════════════════════════
# C. job_queue.pick_next 的 CAS
# ══════════════════════════════════════════════════════════════════════
from services.job_queue import pick_next  # noqa: E402

_JOB_DDL = """CREATE TABLE job_jobs(
    id INTEGER PRIMARY KEY AUTOINCREMENT, job_key TEXT, kind TEXT, payload TEXT,
    status TEXT, progress INTEGER, stage TEXT, result TEXT, error TEXT, attempt INTEGER,
    max_attempts INTEGER, lease_until TEXT, heartbeat_at TEXT, worker_id TEXT,
    created_at TEXT, updated_at TEXT)"""


class _RaceConn:
    """在第一条 claim UPDATE 之前，让"另一个 worker"先把该行抢走。"""

    def __init__(self, real):
        self._real = real
        self._fired = False

    def execute(self, sql, params=()):
        if not self._fired and isinstance(sql, str) and sql.lstrip().upper().startswith("UPDATE") \
                and "status='running'" in sql:
            self._fired = True
            self._real.execute(
                "UPDATE job_jobs SET status='running', worker_id='other', "
                "attempt=attempt+1, lease_until='2099-01-01 00:00:00' WHERE id=1")
            self._real.commit()
        return self._real.execute(sql, params)

    def commit(self):
        return self._real.commit()

    def __getattr__(self, k):
        return getattr(self._real, k)


_c = mem(_JOB_DDL, "INSERT INTO job_jobs(job_key,kind,payload,status,attempt) "
                  "VALUES('k1','t','{}','queued',0)")
_got = pick_next(_c, "w1")
_row = _c.execute("SELECT status, worker_id, attempt FROM job_jobs WHERE id=1").fetchone()
check("C1 正常路径能领到（非空转）",
      bool(_got) and _row["worker_id"] == "w1" and _row["attempt"] == 1,
      f"got={bool(_got)} row={dict(_row) if _row else None}")

_c2 = mem(_JOB_DDL, "INSERT INTO job_jobs(job_key,kind,payload,status,attempt) "
                    "VALUES('k1','t','{}','queued',0)")
_r2 = pick_next(_RaceConn(_c2), "w2")
_a2 = _c2.execute("SELECT worker_id, attempt FROM job_jobs WHERE id=1").fetchone()
check("C2 被别的 worker 抢先 ⇒ 本次放弃（不返回该作业）", _r2 is None, str(_r2))
check("C3 抢先情形下 attempt 只被真正持有者 +1（不是两家各烧一次）",
      _a2["attempt"] == 1 and _a2["worker_id"] == "other", dict(_a2))

# 变异自证：无 CAS 的旧 WHERE 在同样竞态下仍会"领到"
_c3 = mem(_JOB_DDL, "INSERT INTO job_jobs(job_key,kind,payload,status,attempt) "
                    "VALUES('k1','t','{}','queued',0)")
_c3.execute("UPDATE job_jobs SET status='running', worker_id='other', "
            "lease_until='2099-01-01 00:00:00' WHERE id=1")
_cur = _c3.execute(
    "UPDATE job_jobs SET status='running', worker_id=?, lease_until=?, heartbeat_at=?, "
    "attempt=attempt+1, updated_at=? WHERE id=? AND status IN ('queued','running')",
    ("w2", "2030-01-01 00:00:00", "2026-11-29 00:00:00", "2026-11-29 00:00:00", 1))
check("C4 变异自证：旧 WHERE 在竞态下 rowcount=1（双跑成因）", _cur.rowcount == 1,
      f"rowcount={_cur.rowcount}")


# ══════════════════════════════════════════════════════════════════════
# D. orch_supervisor 分桶
# ══════════════════════════════════════════════════════════════════════
from services import orch_supervisor as OS  # noqa: E402
import agent.orch_checkpoint as CK  # noqa: E402

_old = (CK.resumable, CK.prepare_resume)
try:
    CK.resumable = lambda *a, **k: [{"run_id": 11}, {"run_id": 12}]
    CK.prepare_resume = lambda conn, rid, **k: (
        {"ok": False, "reason": "still_alive"} if rid == 11
        else {"ok": False, "reason": "attempt_exhausted:3"})
    _res = OS.scan_once(conn=mem(), max_runs=0)
finally:
    CK.resumable, CK.prepare_resume = _old

check("D1 返回结构含 still_alive / attempt_exhausted 两个桶",
      isinstance(_res, dict) and "still_alive" in _res and "attempt_exhausted" in _res,
      ",".join(sorted(k for k in _res if isinstance(k, str))))
check("D2 still_alive 候选被归类而不是抛 KeyError",
      len(_res.get("still_alive") or []) == 1,
      json.dumps(_res.get("still_alive"), ensure_ascii=False))
check("D3 KeyError 未中断扫描：第二个候选也被判定（attempt_exhausted 落桶）",
      len(_res.get("attempt_exhausted") or []) == 1,
      json.dumps(_res.get("attempt_exhausted"), ensure_ascii=False))

# 变异自证：旧 res（无该键）+ 直接下标 append 必抛 KeyError
_legacy_res = {"scanned": 0, "unrecoverable": []}
try:
    _legacy_res["still_alive"].append({"run_id": 11})
    _legacy_d_raises = False
except KeyError:
    _legacy_d_raises = True
check("D4 变异自证：缺键 + 下标 append 确实 KeyError", _legacy_d_raises)


# ══════════════════════════════════════════════════════════════════════
# E. ontology_cq 白名单口径
# ══════════════════════════════════════════════════════════════════════
from services.ontology_cq import validate_query, validate_sparql  # noqa: E402

_ok1, _e1 = validate_query("WITH x AS (SELECT '--') DELETE FROM entities")
check("E1 字符串里的 `--` 不再能掩护 DELETE（校验文本=执行文本）", _ok1 is False, _e1)
_ok2, _e2 = validate_query("SELECT 1 -- 行注释")
check("E2 SQL 注释直接拒并给出明确原因", _ok2 is False and "注释" in _e2, _e2)
_ok3, _ = validate_query("SELECT id FROM entities WHERE status<>'deprecated'")
check("E3 正常只读查询仍放行（非空转）", _ok3 is True)

_ok4, _e4 = validate_sparql("ASK { <http://mbse/ontology#A> <http://mbse/ontology#p> ?o }")
check("E4 IRI 里的 `#` 不再被当成注释（合法 CQ 不误拒）", _ok4 is True, _e4)
_BYPASS = "ASK { <http://x#y> ?p ?o } ; INSERT DATA { <a> <b> <c> }"
_ok5, _e5 = validate_sparql(_BYPASS)
check("E5 IRI 里的 `#` 之后藏的分号/写动词能被看见并拒（旧实现被截断后放行）",
      _ok5 is False, _e5)

# 变异自证：旧正则剥离对同一串给出 True
import re as _re  # noqa: E402


def _legacy_strip(t):
    return _re.sub(r"#[^\n]*", "", t)


_legacy_q = _legacy_strip(_BYPASS)
check("E6 变异自证：旧正则把 IRI 后的内容整段截掉（这就是绕过路径）",
      ";" not in _legacy_q and "INSERT" not in _legacy_q, _legacy_q)


# ══════════════════════════════════════════════════════════════════════
# F. sparql_sync 异常兜底
# ══════════════════════════════════════════════════════════════════════
from services import sparql_sync as SS  # noqa: E402


class _FakeCli:
    fail = None

    def __init__(self, *a, **k):
        pass

    def ping(self, timeout=5.0):
        return True

    def dataset_exists(self):
        return True

    def update(self, q, timeout=30.0):
        if _FakeCli.fail:
            raise _FakeCli.fail
        return 200


_old_cli, _old_ttl, _old_ent = SS.FusekiClient, SS.build_ontology_ttl, SS.build_entities_ttl
import services.fuseki_manual as _FM  # noqa: E402
import logging as _lg  # noqa: E402
_old_preserve = _FM.preserve_enabled
_lg.getLogger("services.sparql_sync").setLevel(_lg.CRITICAL)   # F3 的 traceback 是预期输出
try:
    SS.FusekiClient = _FakeCli
    SS.build_ontology_ttl = lambda conn: "@prefix h: <http://x/> .\nh:a h:b h:c ."
    SS.build_entities_ttl = lambda conn, pid=None: ""
    _FM.preserve_enabled = lambda: False      # 手工三元组抢救默认关，别让它反查 Fuseki

    _FakeCli.fail = SS.FusekiQueryError("更新失败 (HTTP 500): bad chunk")
    _f1 = SS.sync_to_fuseki(mem())
    check("F1 写失败（HTTP 500）被转成 ok=False 而不是冒泡 500",
          isinstance(_f1, dict) and _f1.get("ok") is False
          and "不完整" in str(_f1.get("error")), json.dumps(_f1, ensure_ascii=False)[:160])
    check("F2 失败结果显式标记 partial（已 CLEAR，镜像残缺）", _f1.get("partial") is True)

    _FakeCli.fail = RuntimeError("boom")
    _f2 = SS.sync_to_fuseki(mem())
    check("F3 其他异常同样兜住（不留裸 500）",
          isinstance(_f2, dict) and _f2.get("ok") is False, json.dumps(_f2, ensure_ascii=False)[:160])

    _FakeCli.fail = None
    _f3 = SS.sync_to_fuseki(mem())
    check("F4 正常路径仍返回 ok=True（兜底没吃掉成功分支）", _f3.get("ok") is True,
          json.dumps(_f3, ensure_ascii=False)[:120])
finally:
    SS.FusekiClient, SS.build_ontology_ttl, SS.build_entities_ttl = _old_cli, _old_ttl, _old_ent
    _FM.preserve_enabled = _old_preserve
    _lg.getLogger("services.sparql_sync").setLevel(_lg.NOTSET)
    _FakeCli.fail = None

# 变异自证：只捕 Unavailable 的旧写法在 QueryError 下必冒泡
try:
    try:
        raise SS.FusekiQueryError("x")
    except SS.FusekiUnavailable:
        pass
    _legacy_f_raises = False
except SS.FusekiQueryError:
    _legacy_f_raises = True
check("F5 变异自证：只捕 FusekiUnavailable 时 QueryError 会冒泡", _legacy_f_raises)


# ══════════════════════════════════════════════════════════════════════
# G. staging_fuse 的 Row 访问
# ══════════════════════════════════════════════════════════════════════
from services.staging_fuse import _props_of, _pick_keep  # noqa: E402

_c = mem("""CREATE TABLE t(id INTEGER, entity_name TEXT, confidence REAL, properties TEXT)""",
         """INSERT INTO t VALUES(1,'甲',0.9,'{}'),
                              (2,'乙',0.1,'{"a":1,"b":2,"c":3,"d":4,"e":5}')""")
_ra, _rb = _c.execute("SELECT * FROM t WHERE id=1").fetchone(), \
    _c.execute("SELECT * FROM t WHERE id=2").fetchone()
check("G1 _props_of 对 sqlite3.Row 正常工作（旧写法 AttributeError）",
      _props_of(_rb) == {"a": 1, "b": 2, "c": 3, "d": 4, "e": 5}, str(_props_of(_rb)))
_keep, _dup = _pick_keep(_ra, _rb)
check("G2 属性丰富度真的参与 keep 选择（乙 5 键 0.1 置信度胜过 甲 0 键 0.9）",
      _keep["id"] == 2 and _dup["id"] == 1, f"keep={_keep['id']} dup={_dup['id']}")

try:
    _ra.get("properties")
    _row_get_fails = False
except AttributeError:
    _row_get_fails = True
check("G3 变异自证：sqlite3.Row 确实没有 .get()", _row_get_fails)


# ══════════════════════════════════════════════════════════════════════
# H. swrl_engine 陈旧清理闸
# ══════════════════════════════════════════════════════════════════════
_owl = types.ModuleType("owlready2")


class _Imp:
    def __init__(self, *a, **k):
        pass


_owl.Imp = _Imp
_owl.sync_reasoner_pellet = lambda **k: None
sys.modules.setdefault("owlready2", _owl)
import services.swrl_engine as SV  # noqa: E402

_SV_HAS = SV._HAS_JPYPE
_SV_JVM = SV.ensure_jvm_home


class _Onto:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _engine(conn, rules):
    e = SV.SWRLEngine(conn)
    e._loaded = True
    e._onto = _Onto()
    e._rules_cache = rules
    e._split_body_head = lambda r: ("", "")
    e._register_imp = lambda *a, **k: None
    return e


_FACT_DDL = """CREATE TABLE inferred_facts(
    id INTEGER PRIMARY KEY AUTOINCREMENT, rule_id INTEGER, fact_type TEXT, subject TEXT,
    predicate TEXT, object TEXT, confidence REAL, inferred_at TEXT, is_accepted INTEGER)"""
_RULE_DDL = """CREATE TABLE swrl_rules(
    id INTEGER PRIMARY KEY, name TEXT, is_active INTEGER, last_executed_at TEXT,
    last_inferred_count INTEGER)"""

import services.swrl_materializer as SM  # noqa: E402

_old_mat = SM.execute_rules_sql
try:
    SV._HAS_JPYPE = True
    SV.ensure_jvm_home = lambda: None

    # H1：物化器崩了 ⇒ 一条待审事实都不许删
    _c = mem(_FACT_DDL, _RULE_DDL,
             "INSERT INTO swrl_rules(id,name,is_active) VALUES(1,'r1',1)",
             "INSERT INTO inferred_facts(rule_id,fact_type,subject,predicate,object,is_accepted)"
             " VALUES(1,'t','s','p','o',0)")
    SM.execute_rules_sql = lambda conn, rules: (_ for _ in ()).throw(RuntimeError("物化器炸了"))
    _sum1 = _engine(_c, [{"id": 1, "name": "r1", "is_active": 1}]).run(mode="warn")
    _n1 = _c.execute("SELECT COUNT(*) FROM inferred_facts").fetchone()[0]
    check("H1 物化器失败 ⇒ 未裁决事实不被误删", _n1 == 1, f"remaining={_n1}")
    check("H2 且把『跳过清理』写进 warnings（不静默）",
          any("跳过陈旧事实清理" in w for w in _sum1.warnings),
          " | ".join(_sum1.warnings))

    # H3：只跑 rule_ids 子集 ⇒ 其他规则的待审事实必须保留
    _c = mem(_FACT_DDL, _RULE_DDL,
             "INSERT INTO swrl_rules(id,name,is_active) VALUES(1,'r1',1),(2,'r2',1)",
             "INSERT INTO inferred_facts(rule_id,fact_type,subject,predicate,object,is_accepted)"
             " VALUES(1,'t','s1','p','o',0),(2,'t','s2','p','o',0)")
    SM.execute_rules_sql = lambda conn, rules: []
    _engine(_c, [{"id": 1, "name": "r1", "is_active": 1},
                 {"id": 2, "name": "r2", "is_active": 1}]).run(mode="warn", rule_ids=[1])
    _left = sorted(r["rule_id"] for r in _c.execute("SELECT rule_id FROM inferred_facts"))
    check("H3 子集运行只清本次规则的陈旧项（r2 的待审事实保留）",
          _left == [2], str(_left))

    # H4：全量成功运行且本轮不再产出 ⇒ 陈旧项确实被清（闸没把功能关死）
    _c = mem(_FACT_DDL, _RULE_DDL,
             "INSERT INTO swrl_rules(id,name,is_active) VALUES(1,'r1',1)",
             "INSERT INTO inferred_facts(rule_id,fact_type,subject,predicate,object,is_accepted)"
             " VALUES(1,'t','old','p','o',0)")
    SM.execute_rules_sql = lambda conn, rules: []
    _engine(_c, [{"id": 1, "name": "r1", "is_active": 1}]).run(mode="warn")
    _n4 = _c.execute("SELECT COUNT(*) FROM inferred_facts").fetchone()[0]
    check("H4 全量成功运行仍会清理陈旧待审事实（非空转）", _n4 == 0, f"remaining={_n4}")
finally:
    SM.execute_rules_sql = _old_mat
    SV._HAS_JPYPE = _SV_HAS
    SV.ensure_jvm_home = _SV_JVM


# ══════════════════════════════════════════════════════════════════════
# I. meta_tools 顶层 target 透传
# ══════════════════════════════════════════════════════════════════════
from services.tools import meta_tools as MT  # noqa: E402
import services.capability_admin as CA  # noqa: E402

_cap: dict = {}
_old_prop = CA.propose


def _spy_propose(**kw):
    _cap.clear()
    _cap.update(kw)
    return {"ok": True, "confirmation_id": 1}


try:
    CA.propose = _spy_propose
    _name = sorted(MT.META_APPLY_NAMES)[0]
    MT.exec_capability_tool(_name, {"kind": "capability", "action": "bind",
                                    "target": "报表能力", "spec": {"agents": ["a1"]}})
    check("I1 顶层 target 被并入 spec（否则 bind/update 等全部报『需要 target』）",
          (_cap.get("spec") or {}).get("target") == "报表能力",
          json.dumps(_cap.get("spec"), ensure_ascii=False))

    MT.exec_capability_tool(_name, {"kind": "capability", "action": "bind",
                                    "target": "外层", "spec": {"target": "内层"}})
    check("I2 spec 自带 target 时不被顶层覆盖",
          (_cap.get("spec") or {}).get("target") == "内层",
          json.dumps(_cap.get("spec"), ensure_ascii=False))
finally:
    CA.propose = _old_prop


# ══════════════════════════════════════════════════════════════════════
# J. vector2graph 分支隔离
# ══════════════════════════════════════════════════════════════════════
from services.vector2graph import _survivorship_apply  # noqa: E402

_ENT_DDL = """CREATE TABLE entities(
    id TEXT, branch TEXT, name TEXT, properties TEXT, status TEXT, source_doc TEXT,
    PRIMARY KEY(id, branch))"""
_LOG_DDL = """CREATE TABLE graph_edit_logs(
    id INTEGER PRIMARY KEY AUTOINCREMENT, op TEXT, node_id TEXT, payload TEXT,
    operator TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, trace_id TEXT)"""


def _ent_conn():
    return mem(_ENT_DDL, _LOG_DDL,
               "INSERT INTO entities(id,branch,name,properties,status,source_doc) VALUES"
               "('e1','personal','甲','{}','active',''),"
               "('e1','dev','甲','{}','active','')")


_c = _ent_conn()
_cand = {"id": "c1", "entity_name": "乙", "properties": json.dumps({"k": 1}), "source_doc": ""}
_sv = _survivorship_apply(_c, "e1", _cand, "op", branch="personal")
_p = {r["branch"]: (r["properties"] or "") for r in _c.execute("SELECT branch, properties FROM entities")}
check("J1 择优合并只写声明分支", '"k"' in _p.get("personal", ""), _p.get("personal", ""))
check("J2 别的分支副本未被改写（复合主键 (id, branch) 隔离）",
      _p.get("dev") == "{}", _p.get("dev", ""))
check("J3 返回里如实报告补齐的属性 key", _sv.get("props_merged") == ["k"], str(_sv))

# 变异自证：不带 branch 的 UPDATE 会一次改写所有分支
_c2 = _ent_conn()
_c2.execute("UPDATE entities SET properties=? WHERE id=?",
            (json.dumps({"k": 1}), "e1"))
_p2 = {r["branch"]: r["properties"] for r in _c2.execute("SELECT branch, properties FROM entities")}
check("J4 变异自证：旧 UPDATE 把 dev 分支一起改了", _p2.get("dev") == '{"k": 1}', str(_p2))


print("")
print("=== %d PASS / %d FAIL ===" % (OK, FAIL), flush=True)
if FAIL:
    print("\n失败明细：")
    for st, tag, detail in RESULTS:
        if st == "FAIL":
            print("  - %s  %s" % (tag, detail))
sys.exit(1 if FAIL else 0)
