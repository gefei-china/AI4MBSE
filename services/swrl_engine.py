"""P1-①（2026-09-11）SWRL 规则引擎：owlready2 + Pellet 推理。"""
from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable

logger = logging.getLogger(__name__)

try:
    import owlready2  # noqa: F401
    _HAS_OWLREADY2 = True
except ImportError:
    _HAS_OWLREADY2 = False
    owlready2 = None  # type: ignore[assignment]

try:
    import jpype  # noqa: F401
    _HAS_JPYPE = True
except ImportError:
    _HAS_JPYPE = False
    jpype = None  # type: ignore[assignment]

# P1-①（2026-09-11）便携 JRE 自动发现：Pellet 是 Java 推理器，需 JVM。
# 若机器未装系统 Java，可用项目内自带的便携 JRE（java-runtime/）。
# sync_reasoner_pellet 先 startJVM，这里确保其能找到捆绑的 java。
import os as _os

_BUNDLED_JRE_DIR = _os.path.join(_os.path.dirname(__file__), "..", "java-runtime")


def ensure_jvm_home() -> str | None:
    """确保 Pellet 推理能找到 java（sync_reasoner_pellet 内部用 subprocess 调 java，走 PATH）。

    优先用捆绑便携 JRE（java-runtime/），其次 JAVA_HOME，最后系统 PATH。
    返回 JVM 主目录（其下应有 bin/java.exe）或 None。
    """
    jh = None
    # 1) 捆绑便携 JRE 优先
    if _os.path.isdir(_os.path.join(_BUNDLED_JRE_DIR, "bin")) and _os.path.exists(
        _os.path.join(_BUNDLED_JRE_DIR, "bin", "java.exe")
    ):
        jh = _os.path.abspath(_BUNDLED_JRE_DIR)
    # 2) 已有 JAVA_HOME
    elif _os.environ.get("JAVA_HOME") and _os.path.exists(
        _os.path.join(_os.environ["JAVA_HOME"], "bin", "java.exe")
    ):
        jh = _os.path.abspath(_os.environ["JAVA_HOME"])
    # 3) 系统 PATH
    elif shutil.which("java"):
        return None

    if jh:
        _os.environ["JAVA_HOME"] = jh
        # 关键：sync_reasoner_pellet 用 subprocess 调 `java`，必须把其 bin 加进 PATH
        _jre_bin = _os.path.join(jh, "bin")
        cur_path = _os.environ.get("PATH", "")
        if _jre_bin not in cur_path:
            _os.environ["PATH"] = _jre_bin + _os.pathsep + cur_path
    return jh



def dependency_status() -> dict:
    return {
        "owlready2": _HAS_OWLREADY2,
        "jpype": _HAS_JPYPE,
        "pellet_ready": _HAS_OWLREADY2 and _HAS_JPYPE,
        "install_hint": (
            "pip install owlready2 jpype1"
            if not (_HAS_OWLREADY2 and _HAS_JPYPE)
            else None
        ),
    }


_SIMPLE_PATTERN = re.compile(
    r"^(?P<body>.+?)\s*(?:->|→|=>)\s*(?P<head>.+)$",
    re.DOTALL,
)


def parse_rule_text(text: str) -> tuple[str, str] | None:
    if not text or ("->" not in text and "→" not in text and "=>" not in text):
        return None
    m = _SIMPLE_PATTERN.match(text.strip())
    if not m:
        return None
    return m.group("body").strip(), m.group("head").strip()


@dataclass
class RunSummary:
    rules_run: int = 0
    rules_skipped: int = 0
    facts_inferred: int = 0
    facts_deduped: int = 0   # D4：同内容已存在而跳过的条数（幂等重跑=上次产出数）
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    started_at: str = ""
    finished_at: str = ""
    mode: str = "warn"

    def to_dict(self) -> dict:
        return {
            "rules_run": self.rules_run,
            "rules_skipped": self.rules_skipped,
            "facts_inferred": self.facts_inferred,
            "facts_deduped": self.facts_deduped,
            "errors": self.errors,
            "warnings": self.warnings,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "mode": self.mode,
            "ok": not self.errors,
        }


class SWRLEngine:
    """SWRL 规则引擎（Pellet via owlready2/JPype）。"""

    def __init__(self, conn: sqlite3.Connection, ontology_iri: str = "http://mbse/onto"):
        self.conn = conn
        self.ontology_iri = ontology_iri
        self._onto = None
        self._rules_cache: list = []
        self._class_index: dict = {}
        self._prop_index: dict = {}
        self._individual_index: dict = {}
        self._loaded = False

    def load(self) -> dict:
        if not _HAS_OWLREADY2:
            raise RuntimeError(
                "owlready2 未安装。推理需要：" + str(dependency_status()["install_hint"])
            )

        from owlready2 import get_ontology, Thing, ObjectProperty, DataProperty, FunctionalProperty

        # 关键：用默认 world（get_ontology），保证 Imp / 类 / sync_reasoner_pellet
        # 处于同一世界。此前用自定义 World() 导致 SWRL 规则注册到别的 world、推理不触发。
        onto = get_ontology(f"{self.ontology_iri}#")
        self._onto = onto
        self._class_index = {}
        self._prop_index = {}
        self._individual_index = {}

        with onto:
            entity_types = self._rows(
                "SELECT id, name, parent_id, properties FROM ontology_types "
                "WHERE type_kind='entity' ORDER BY id"
            )
            id2name = {}
            for r in entity_types:
                id2name[r["id"]] = r["name"]

            # ⚠️ 父类必须先建：原实现按 id 序遍历，子行 id 小于父行时
            #   `self._class_index.get(parent_name) or Thing` 取不到父类 ⇒ 静默挂到 Thing，
            #   层级被压平、DL 推理结论随之改变，且没有任何告警。
            # 改为「多趟解析」：每趟只建父类已就绪的，直到没有进展。
            pending = list(entity_types)
            for _ in range(len(entity_types) + 1):
                if not pending:
                    break
                rest, progressed = [], False
                for r in pending:
                    pid = r["parent_id"]
                    parent = Thing
                    if pid and pid in id2name:
                        pname = id2name[pid]
                        if pname not in self._class_index:
                            rest.append(r)          # 父类还没建，下一趟再试
                            continue
                        parent = self._class_index[pname]
                    self._class_index[r["name"]] = type(r["name"], (parent,), {})
                    progressed = True
                pending = rest
                if not progressed:
                    break
            for r in pending:
                # 只剩两种情况：父类成环（含自引用），或 parent_id 指向非实体行。
                # 两者都建不出合法层级 ⇒ 回落 Thing，但必须留痕（否则只能靠推理结果异常才发现）。
                logger.warning("本体类型 %s(id=%s) 的父类型 %s 无法解析（成环或缺失），已挂到 Thing",
                               r["name"], r["id"], r["parent_id"])
                self._class_index[r["name"]] = type(r["name"], (Thing,), {})

            prop_types = self._rows(
                "SELECT name, type_kind, properties FROM ontology_types "
                "WHERE type_kind IN ('relation','attribute')"
            )
            for r in prop_types:
                name = r["name"]
                try:
                    if r["type_kind"] == "relation":
                        prop_cls = type(name, (ObjectProperty,), {})
                        self._prop_index[name] = prop_cls
                    else:
                        # attribute = functional 数据属性，方可用标量赋值（ind.attr = v）
                        prop_cls = type(name, (DataProperty, FunctionalProperty), {})
                        self._prop_index[name] = prop_cls
                except Exception:
                    pass

            ents = self._rows(
                "SELECT id, name, entity_type, properties, branch "
                "FROM entities WHERE is_current=1 AND status<>'deprecated'"
            )
            for e in ents:
                cls = self._class_index.get(e["entity_type"])
                if not cls:
                    continue
                ind = cls(e["id"])
                try:
                    props = json.loads(e.get("properties") or "{}")
                except Exception:
                    props = {}
                for k, v in props.items():
                    if k in self._prop_index:  # attribute 数据属性
                        try:
                            setattr(ind, k, v)
                        except Exception:
                            pass
                self._individual_index[e["id"]] = ind

            rels = self._rows(
                "SELECT source_id, target_id, relation_type, properties "
                "FROM relations WHERE status<>'deprecated'"
            )
            for rel in rels:
                p = self._prop_index.get(rel["relation_type"])
                src = self._individual_index.get(rel["source_id"])
                tgt = self._individual_index.get(rel["target_id"])
                # ⚠️ 动态属性是**类**不是实例：`type(name, (ObjectProperty,), {})` 的产物
                #   `issubclass(p, ObjectProperty)` 为真、`isinstance(p, ObjectProperty)` 为假
                #   （owlready2 0.51 实测）。原判据恒 False ⇒ relations 一条都没进本体，
                #   SWRL 的对象属性条件/结论匹配不到任何实例，推理恒空却报"无新事实"。
                if p and src and tgt and isinstance(p, type) and issubclass(p, ObjectProperty):
                    try:
                        p[src].append(tgt)
                    except Exception as e:      # noqa: BLE001
                        logger.debug("关系断言失败 %s --%s--> %s: %s",
                                     rel["source_id"], rel["relation_type"], rel["target_id"], e)

        self._reload_rules_cache()

        self._loaded = True
        return {
            "types": len(self._class_index),
            "props": len(self._prop_index),
            "individuals": len(self._individual_index),
            "rules": len(self._rules_cache),
        }

    def _reload_rules_cache(self) -> None:
        """从库重读规则缓存（供三个写方法在提交后调用）。

        ⚠️ `_rules_cache` 只在 `load()` 里填充，而 `run()` 只在 `self._loaded` 为假时
        才调 load()。服务进程里引擎实例是长驻的 ⇒ 调过 register_rule /
        set_rule_active / delete_rule 之后缓存**永不更新**：新规则不执行，
        已停用/已删除的规则继续执行，直到有人重新构造引擎（看起来像"改了没生效"）。
        """
        self._rules_cache = self._rows(
            "SELECT id, name, comment, body, head, priority, is_active "
            "FROM swrl_rules ORDER BY priority DESC, id"
        )

    def register_rule(
        self,
        name: str,
        body: str,
        head: str,
        comment: str = "",
        priority: int = 0,
        is_active: bool = True,
    ) -> int:
        cur = self.conn.execute(
            "INSERT OR REPLACE INTO swrl_rules "
            "(name, comment, body, head, priority, is_active) "
            "VALUES (?,?,?,?,?,?)",
            (name, comment, body, head, priority, 1 if is_active else 0),
        )
        self.conn.commit()
        self._reload_rules_cache()
        return cur.lastrowid or 0

    def set_rule_active(self, rule_id: int, is_active: bool) -> int:
        cur = self.conn.execute(
            "UPDATE swrl_rules SET is_active=? WHERE id=?",
            (1 if is_active else 0, rule_id),
        )
        self.conn.commit()
        self._reload_rules_cache()
        return cur.rowcount

    def delete_rule(self, rule_id: int) -> int:
        cur = self.conn.execute("DELETE FROM swrl_rules WHERE id=?", (rule_id,))
        self.conn.commit()
        self._reload_rules_cache()
        return cur.rowcount

    def run(
        self,
        mode: str = "warn",
        rule_ids=None,
        clear_accepted: bool = False,
    ) -> RunSummary:
        summary = RunSummary(mode=mode)
        summary.started_at = datetime.utcnow().isoformat() + "Z"

        if not self._loaded:
            try:
                self.load()
            except Exception as e:
                summary.errors.append("load failed: " + str(e))
                summary.finished_at = datetime.utcnow().isoformat() + "Z"
                return summary

        if mode == "off":
            summary.warnings.append("mode=off, 跳过推理")
            summary.finished_at = datetime.utcnow().isoformat() + "Z"
            return summary

        # ⚠️ JPype 缺失只能证明 **Pellet 不可用**，不能证明"规则不可执行"。
        #   本引擎有两条独立通道：Pellet（OWL DL / 内置语义）+ 确定性 SQL 物化器。
        #   原实现在这里提前 return，把后面的 SQL 回退整个禁掉 ⇒ 没装 JPype 的机器
        #   上规则一条都跑不了，即便那些规则完全落在物化器支持的子集里。
        #   改为：只跳过 Pellet 相关步骤，继续走物化器。
        _pellet_ready = _HAS_JPYPE and _HAS_OWLREADY2
        if not _pellet_ready:
            msg = ("JPype/owlready2 未就绪，Pellet 推理不可用；改用确定性 SQL 物化器。"
                   "修复：" + str(dependency_status()["install_hint"]))
            if mode == "enforce":
                summary.errors.append(msg)
            else:
                summary.warnings.append(msg)

        # D4（2026-10-15）：不再「先清空未裁决再重插」——那是 id churn 的根源
        # （实测每次推理 fact id 27→39 全换，历史轨迹被冲掉）。
        # 改为物化后按内容幂等落库（同内容跳过保留原 id），再清「本轮不再产出」的陈旧项。
        # 仅 clear_accepted=True（用户显式要求）才全清。
        if clear_accepted:
            self.conn.execute("DELETE FROM inferred_facts")
            self.conn.commit()

        target_ids = set(rule_ids) if rule_ids else None
        rules = [
            r for r in self._rules_cache
            if r["is_active"] and (target_ids is None or r["id"] in target_ids)
        ]

        if _pellet_ready:
            # P1-①：推理前确保能定位 JVM（捆绑便携 JRE / JAVA_HOME / PATH）
            ensure_jvm_home()
            try:
                from owlready2 import Imp
                with self._onto:
                    for r in rules:
                        try:
                            body_str, head_str = self._split_body_head(r)
                            self._register_imp(r, body_str, head_str)
                            summary.rules_run += 1
                        except Exception as e:
                            msg = "规则 " + str(r["name"]) + "(id=" + str(r["id"]) + ") 注册失败: " + str(e)
                            if mode == "enforce":
                                summary.errors.append(msg)
                            else:
                                summary.warnings.append(msg)
                            summary.rules_skipped += 1
            except Exception as e:
                summary.errors.append("Imp 注册阶段失败: " + str(e))

            try:
                import owlready2 as _owl
                with self._onto:
                    _owl.sync_reasoner_pellet(
                        infer_property_values=True,
                        infer_data_property_values=True,
                        debug=False,
                    )
            except Exception as e:
                summary.errors.append("Pellet 推理失败: " + str(e))
        # SQL 物化通道与 Pellet 无关，无论上面成功与否都继续。

        # P1-①/②：确定性物化器（Python/SQL 评估 SWRL 规则）——本环境 bundled Pellet
        # 无法把 SWRL 头 materialize 回实体，用它保障"规则可执行"可落地可验证。
        # Pellet 仍作为 OWL DL 推理器尽力运行（一致性/等价/内置断言语义）。
        materialized = []
        materialize_ok = True
        try:
            from services.swrl_materializer import execute_rules_sql
            materialized = execute_rules_sql(self.conn, rules)
        except Exception as _me:
            materialize_ok = False
            summary.warnings.append("SQL 物化器异常（已跳过）: " + str(_me))

        # ⚠️ 去重 key 必须含 rule_id：两条不同规则推出同一三元组是**两条独立的
        #   推理结论**（来源不同、可分别裁决/停用）。旧 key 只含 s|p|o ⇒ 后一条
        #   规则的事实被吞，`last_inferred_count` 与 keep_keys 都按第一条规则记账，
        #   停用第一条规则后清理口径随之失真。
        seen = set()
        new_facts = []
        for f in materialized or []:
            key = (f["rule_id"], f["subject"], f["predicate"], f["object"])
            if key not in seen:
                seen.add(key)
                new_facts.append(f)

        # D4（2026-10-15）幂等落库：同 (rule,fact_type,s,p,o) 已存在则跳过（保留原 id），
        # 只插真新增；随后清「本轮不再产出」的陈旧未裁决事实（规则停用/数据变化后不再成立）。
        # 已裁决（is_accepted=1）事实永不在此清理——人工裁决结论不被重跑冲掉。
        summary.facts_deduped = 0
        stale_pending_ids = []
        keep_keys = set()
        for fact in new_facts:
            ck = (fact["rule_id"], fact["fact_type"], fact["subject"],
                  fact["predicate"], fact["object"])
            keep_keys.add(ck)
            exists = self.conn.execute(
                "SELECT 1 FROM inferred_facts WHERE rule_id=? AND fact_type=? "
                "AND subject=? AND predicate=? AND object=? LIMIT 1", ck).fetchone()
            if exists:
                summary.facts_deduped += 1
                continue
            self.conn.execute(
                "INSERT INTO inferred_facts "
                "(rule_id, fact_type, subject, predicate, object, confidence) "
                "VALUES (?,?,?,?,?,?)",
                (fact["rule_id"], fact["fact_type"],
                 fact["subject"], fact["predicate"], fact["object"],
                 fact.get("confidence", 1.0)),
            )
        # ⚠️ 陈旧清理必须**加两道闸**，否则会误删待审事实（数据丢失）：
        #   ① 物化器失败 ⇒ keep_keys 为空 ⇒ 原写法会把**全部**未裁决事实删光，
        #      而本轮其实一条也没重新推出来；
        #   ② `rule_ids` 只跑规则子集 ⇒ keep_keys 只含子集产物 ⇒ 原写法会把
        #      其他规则的有效待审事实一并清掉。
        #   ⇒ 物化失败直接跳过清理；子集运行时把清理范围限定在本次执行的规则内。
        if not materialize_ok:
            summary.warnings.append("物化器失败，跳过陈旧事实清理（避免误删未裁决事实）")
        else:
            # ⚠️ 清理范围只能用**实际执行**的规则 id。原写法用请求参数 target_ids：
            #   若请求 [1,2] 而 id=2 已停用（被 rules 过滤掉、根本没跑），
            #   keep_keys 只含规则 1 的产出，清理却扫 rule_id IN (1,2) ⇒
            #   规则 2 既有的待审事实被当成"本轮不再产出"误删。
            executed_ids = {r["id"] for r in rules} if target_ids is not None else None
            if executed_ids:
                _ph = ",".join("?" * len(executed_ids))
                _rows = self.conn.execute(
                    "SELECT id, rule_id, fact_type, subject, predicate, object "
                    "FROM inferred_facts WHERE is_accepted=0 AND rule_id IN (" + _ph + ")",
                    tuple(executed_ids)).fetchall()
            else:
                _rows = self.conn.execute(
                    "SELECT id, rule_id, fact_type, subject, predicate, object "
                    "FROM inferred_facts WHERE is_accepted=0").fetchall()
            for (fid, rid, ftype, s, p, o) in _rows:
                if (rid, ftype, s, p, o) not in keep_keys:
                    stale_pending_ids.append(fid)
        if stale_pending_ids:
            self.conn.executemany(
                "DELETE FROM inferred_facts WHERE id=?",
                [(i,) for i in stale_pending_ids])
        self.conn.commit()
        summary.facts_inferred = len(new_facts) - summary.facts_deduped
        if stale_pending_ids:
            summary.warnings.append(
                f"清除 {len(stale_pending_ids)} 条本轮不再产出的陈旧未裁决事实")

        finished = summary.finished_at or (datetime.utcnow().isoformat() + "Z")
        for r in rules:
            try:
                self.conn.execute(
                    "UPDATE swrl_rules SET last_executed_at=?, last_inferred_count=? WHERE id=?",
                    (finished,
                     sum(1 for f in new_facts if f["rule_id"] == r["id"]),
                     r["id"]),
                )
            except Exception:
                pass
        self.conn.commit()

        summary.finished_at = datetime.utcnow().isoformat() + "Z"
        if mode == "warn" and not summary.facts_inferred \
                and not summary.facts_deduped and summary.rules_run:
            summary.warnings.append(
                "推理完成但无新事实：" + str(summary.rules_run) + " 条规则可能过严或本体缺数据"
            )
        return summary

    def accept_fact(self, fact_id: int) -> int:
        cur = self.conn.execute(
            "UPDATE inferred_facts SET is_accepted=1 WHERE id=?", (fact_id,)
        )
        self.conn.commit()
        return cur.rowcount

    def reject_fact(self, fact_id: int) -> int:
        cur = self.conn.execute(
            "DELETE FROM inferred_facts WHERE id=?", (fact_id,)
        )
        self.conn.commit()
        return cur.rowcount

    def list_facts(
        self,
        rule_id=None,
        accepted=None,
        limit: int = 200,
    ) -> list:
        q = ("SELECT f.*, r.name AS rule_name FROM inferred_facts f "
             "LEFT JOIN swrl_rules r ON r.id=f.rule_id WHERE 1=1")
        params = []
        if rule_id is not None:
            q += " AND f.rule_id=?"
            params.append(rule_id)
        if accepted is not None:
            q += " AND f.is_accepted=?"
            params.append(accepted)
        q += " ORDER BY f.inferred_at DESC LIMIT ?"
        params.append(limit)
        return self._rows(q, params)

    def _split_body_head(self, rule: dict) -> tuple:
        body = rule.get("body") or ""
        head = rule.get("head") or ""
        if not head:
            parsed = parse_rule_text(body)
            if parsed:
                body, head = parsed
        return body, head

    def _register_imp(self, rule: dict, body: str, head: str) -> None:
        """注册 Imp。**失败必须抛出**。

        原实现把异常吞掉、再建一个 antecedent/consequent 都没设的空 Imp 兜底；调用方
        看到"没抛异常"就 `rules_run += 1` ⇒ 汇总报"已执行 N 条规则"，而 Pellet 一条都
        没收到。推理引擎里这是最危险的一类谎报：结论为空会被当成"模型里确实没推出东西"。
        调用方已有 except 分支把该规则计入 `rules_skipped`，这里只需让异常透传。
        """
        from owlready2 import Imp
        imp = Imp(rule["name"])
        setattr(imp, "antecedent", body)
        setattr(imp, "consequent", head)

    def _extract_inferred_facts(self, rules: list) -> list:
        facts: list = []
        for ind in self._individual_index.values():
            for prop_name in list(self._prop_index.keys()):
                try:
                    values = list(getattr(ind, prop_name, []) or [])
                except Exception:
                    continue
                for v in values:
                    if not hasattr(v, "name"):
                        continue
                    facts.append({
                        "rule_id": 0,
                        "fact_type": "ObjectPropertyAssertion",
                        "subject": ind.name,
                        "predicate": prop_name,
                        "object": v.name,
                        "confidence": 1.0,
                    })
            for prop_name in list(self._prop_index.keys()):
                try:
                    val = getattr(ind, prop_name, None)
                except Exception:
                    continue
                if val is None:
                    continue
                if isinstance(val, (str, int, float, bool)):
                    facts.append({
                        "rule_id": 0,
                        "fact_type": "DataPropertyAssertion",
                        "subject": ind.name,
                        "predicate": prop_name,
                        "object": str(val),
                        "confidence": 1.0,
                    })
        return facts

    def _rows(self, sql: str, params: Iterable = ()) -> list:
        cur = self.conn.execute(sql, tuple(params))
        cols = [d[0] for d in cur.description] if cur.description else []
        out = []
        for r in cur.fetchall():
            if isinstance(r, dict):
                out.append(r)
                continue
            if hasattr(r, "keys"):
                try:
                    out.append(dict(r))
                    continue
                except Exception:
                    pass
            if cols and len(cols) == len(r):
                out.append(dict(zip(cols, r)))
            else:
                out.append({"_" + str(i): v for i, v in enumerate(r)})
        return out


BUILTIN_RULE_TEMPLATES = [
    {
        "name": "AdultRequiresNoGuardian",
        "comment": "年龄 ≥ 18 的人不需要监护人（示例规则，工程师可改写）",
        "body": "Person(?p), hasAge(?p, ?age), greaterThanOrEqual(?age, 18)",
        "head": "requiresGuardian(?p, false)",
    },
    {
        "name": "MinorRequiresGuardian",
        "comment": "年龄 < 18 的人需要监护人",
        "body": "Person(?p), hasAge(?p, ?age), lessThan(?age, 18)",
        "head": "requiresGuardian(?p, true)",
    },
    {
        "name": "TransitivelyRelated",
        "comment": "通过 partOf 关系，所有部件都属于整个系统（传递闭包）",
        "body": "Component(?c), partOf(?c, ?p), System(?p)",
        "head": "belongsTo(?c, ?p)",
    },
]


def seed_builtin_templates(conn) -> int:
    added = 0
    for tpl in BUILTIN_RULE_TEMPLATES:
        cur = conn.execute("SELECT 1 FROM swrl_rules WHERE name=?", (tpl["name"],))
        if cur.fetchone():
            continue
        conn.execute(
            "INSERT INTO swrl_rules (name, comment, body, head, priority, is_active) "
            "VALUES (?,?,?,?,?,1)",
            (tpl["name"], tpl["comment"], tpl["body"], tpl["head"], 0),
        )
        added += 1
    conn.commit()
    return added


def run_dl_check(conn) -> dict:
    """P2-1（2026-10-15）：Pellet DL 深检 —— 手动低频（/validate?dl=1），默认关闭。

    依据：实测 52 类型/249 边推理 ~2.0s（vs 结构体检 44ms，45 倍差），不宜进发布门禁；
    但 DL 语义一致性（如 reflexive+asymmetric 互斥，结构规则曾盲区）只有它能抓。
    返回（**永不抛异常**，任何失败降级为 error 字段——静默失败=假绿的纪律反面）：
      ran / consistent / elapsed_ms / classes / properties / error
    ⚠️ 进程内 jpype 跑 JVM：理论上 JVM 崩溃会连带主进程，属已知可接受风险
    （手动模式频率低）；将来若需硬隔离改 subprocess 版本。
    """
    import io as _io
    import time as _time

    t0 = _time.perf_counter()
    try:
        from core.domain.ontology_owl import to_owl
        xml, _warns = to_owl(conn)
    except Exception as e:
        return {"ran": False, "elapsed_ms": int((_time.perf_counter() - t0) * 1000),
                "error": f"OWL 导出失败：{type(e).__name__}: {e}"}
    try:
        ensure_jvm_home()
        import owlready2
        world = owlready2.World()
        onto = world.get_ontology("http://mbse/onto/dlcheck").load(
            fileobj=_io.BytesIO(xml.encode("utf-8")))
        with onto:
            owlready2.sync_reasoner_pellet(world, infer_property_values=True)
        n_cls = len(list(onto.classes()))
        n_prop = len(list(onto.object_properties())) + len(list(onto.data_properties()))
        return {"ran": True, "consistent": True,
                "elapsed_ms": int((_time.perf_counter() - t0) * 1000),
                "classes": n_cls, "properties": n_prop}
    except Exception as e:
        elapsed = int((_time.perf_counter() - t0) * 1000)
        msg = str(e)
        if "Inconsistent" in type(e).__name__ or "inconsistent" in msg.lower():
            return {"ran": True, "consistent": False, "elapsed_ms": elapsed,
                    "error": "Pellet 判本体 INCONSISTENT（DL 语义矛盾；结构体检抓不到的那类）"}
        return {"ran": False, "elapsed_ms": elapsed,
                "error": f"{type(e).__name__}: {msg[:200]}"}
