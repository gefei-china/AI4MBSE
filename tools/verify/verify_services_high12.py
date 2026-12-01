# -*- coding: utf-8 -*-
"""verify_services_high12 —— services 定向扫描 high C 组 1 条（原子重灌）。

## 缺陷（`services/temporal_sparql.py: sync_to_fuseki_with_time`）
整库重灌是 `CLEAR DEFAULT` + 逐块 `INSERT DATA` 直写默认图：

  * 第 k 块失败（网络抖动 / 超时 / HTTP 400）⇒ 默认图只剩前 k-1 块，
    连本体和实体都缺，整库图查询从此是**残缺结果**，且没有回滚；
  * 只捕 `FusekiUnavailable`，而 `FusekiClient.update()` 对 400 抛的是
    `FusekiQueryError` ⇒ 异常直接冒泡，图已清空、调用方连"失败"都拿不到；
  * 手工三元组最后才重插，失败即"用户手写数据被重灌吃掉"。

失败方向最坏：**重灌失败 = 线上图数据被删**。而重灌是幂等可重试的操作，
一次网络抖动不该造成数据丢失。

## 修法
写唯一命名的暂存图（写入期线上默认图一字未动）→ 手工三元组写进同一暂存图
→ 最后一条 `MOVE GRAPH <stage> TO DEFAULT`（SPARQL Update 单请求 = 单事务）。
任一步失败 ⇒ DROP 暂存图 + `ok:False`，默认图仍是重灌前的完整内容。

## 判据（13 条）
  A1  成功路径：默认图被整体换成新数据（旧数据消失 = 交换真的发生）
  A2  成功路径：全程没有 CLEAR DEFAULT（默认图在写入期不受影响）
  A3  成功路径：MOVE 是**最后一次**写操作（换图之前数据全在暂存图）
  A4  所有分块 INSERT 都包在同一个 `GRAPH <stage>` 里，没有直写默认图
  A5  返回值带 atomic_swap / stage_graph（可追溯、可运维定位残留）
  A6  成功后暂存图不残留
  A7  ★ 第 2 块失败：默认图与重灌前**逐元素相等**（数据零丢失）
  A8  ★ 失败后不执行 MOVE（交换未发生）
  A9  ★ 失败后清理暂存图（清的就是自己被写入的那个图名）
  A10 ★ HTTP 400（FusekiQueryError）同样被拦，不冒泡
  A11 失败返回值 ok:False 且说明"默认图未改动"
  A12 手工三元组写进暂存图、随 MOVE 进入默认图（不再"最后一步裸插默认图"）
  A13 配置开关关闭时零手工写入（旧行为不回退）

## 变异自证（4 组）
  M1  退回 CLEAR DEFAULT + 直写默认图 → A2/A7 判红
  M2  去掉 MOVE（写完不交换）        → A1/A3 判红
  M3  失败路径不清理暂存图            → A9 判红
  M4  只捕 FusekiUnavailable（旧）    → A10 判红

用法：./.venv/Scripts/python.exe -X utf8 tools/verify/verify_services_high12.py
"""
from __future__ import annotations

import os as _svos
import sys as _svsys

_svroot = _svos.path.dirname(_svos.path.abspath(__file__))
while _svroot and not _svos.path.isdir(_svos.path.join(_svroot, "tools")):
    _svroot = _svos.path.dirname(_svroot)
if _svroot and _svroot not in _svsys.path:
    _svsys.path.insert(0, _svroot)

import os
import re
import sys
import tempfile
import types

_TMP = tempfile.mkdtemp(prefix="high12_")
os.environ["MBSE_DB_PATH"] = os.path.join(_TMP, "db.sqlite")
os.environ["MBSE_LLM_FORCE_MOCK"] = "1"

PASS, FAIL = 0, 0


def check(name: str, cond, detail="") -> bool:
    global PASS, FAIL
    ok = bool(cond)
    if ok:
        PASS += 1
    else:
        FAIL += 1
    print("  [%s] %s%s" % ("OK  " if ok else "FAIL", name,
                           ("　— " + str(detail)[:400]) if (detail and not ok) else ""))
    return ok


def section(title: str) -> None:
    print("\n── %s " % title + "─" * max(0, 56 - len(title)))


def load_mod(rel: str, name: str, mutate=None):
    path = _svos.path.join(_svroot, rel)
    with open(path, encoding="utf-8") as f:
        src = f.read()
    if mutate:
        src = mutate(src)
    mod = types.ModuleType(name)
    mod.__file__ = path
    _svsys.modules[name] = mod
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod.__dict__


def _get(mod, name):
    return mod.get(name) if isinstance(mod, dict) else getattr(mod, name)


from database import init_db, get_db          # noqa: E402
init_db()

from services import fuseki_manual as fm       # noqa: E402
from services import sparql_sync as ss         # noqa: E402
from services import temporal_sparql as ts     # noqa: E402

_MANUAL = '<http://example.org/manual/P9D> <http://example.org/p> "手工保留" .'
_OLD = '<urn:old:s> <urn:old:p> "1" .'


def _bindings(lines):
    out = []
    for ln in lines:
        m = re.match(r"^(\S+)\s+(\S+)\s+(.+?)\s*\.\s*$", ln.strip())
        if not m:
            continue
        cells = []
        for p in (m.group(1), m.group(2), m.group(3)):
            if p.startswith("<") and p.endswith(">"):
                cells.append({"type": "uri", "value": p[1:-1]})
            elif p.startswith("_:"):
                cells.append({"type": "bnode", "value": p[2:]})
            else:
                body = p[1:-1].replace('\\"', '"') if p.endswith('"') else p
                cells.append({"type": "literal", "value": body})
        out.append({"s": cells[0], "p": cells[1], "o": cells[2]})
    return out


class GraphCli:
    """带**图模型**的假 Fuseki：真的按语句改 `graphs`，因此能验证"失败后数据在不在"。"""

    def __init__(self, default=(), fail_on_insert=0, raise_cls=None):
        self.graphs = {"": set(default)}
        self.calls = []
        self.fail_on_insert = fail_on_insert
        self.raise_cls = raise_cls or ss.FusekiUnavailable
        self._inserts = 0

    # ── 连接面 ──
    def ping(self, timeout=None):
        return True

    def dataset_exists(self, timeout=None):
        return True

    def create_dataset(self, timeout=None):
        return True

    def query(self, q, timeout=None):
        return {"results": {"bindings": _bindings(sorted(self.graphs.get("", set())))}}

    # ── 更新面：按语句语义改图模型 ──
    def update(self, q, timeout=None):
        self.calls.append(q)
        if "CLEAR DEFAULT" in q.upper():
            self.graphs[""] = set()
            return 200
        m = re.search(r"MOVE\s+GRAPH\s*<([^>]+)>\s*TO\s+DEFAULT", q, re.I)
        if m:
            g = m.group(1)
            moved = self.graphs.pop(g, set())
            self.graphs[""] = set(moved)
            return 200
        m = re.search(r"DROP\s+SILENT\s+GRAPH\s*<([^>]+)>", q, re.I)
        if m:
            self.graphs.pop(m.group(1), None)
            return 200
        m = re.search(r"INSERT DATA\s*\{\s*(?:GRAPH\s*<([^>]+)>\s*\{)?(.*?)\}\s*\}?\s*$", q, re.S)
        if m:
            self._inserts += 1
            if self.fail_on_insert and self._inserts == self.fail_on_insert:
                raise self.raise_cls("注入失败：模拟第 %d 块写入失败" % self._inserts)
            g = m.group(1) or ""
            payload = {ln.strip() for ln in m.group(2).splitlines() if ln.strip()}
            self.graphs.setdefault(g, set()).update(payload)
            return 200
        return 200

    # ── 观测辅助 ──
    def inserts(self):
        return [c for c in self.calls if "INSERT DATA" in c]

    def staging_graphs(self):
        return {m.group(1) for c in self.inserts()
                for m in [re.search(r"INSERT DATA\s*\{\s*GRAPH\s*<([^>]+)>", c)] if m}

    def moves(self):
        return [c for c in self.calls if "MOVE GRAPH" in c]


def _fixture(n_entities=600):
    conn = get_db()
    conn.execute("DELETE FROM relations")
    conn.execute("DELETE FROM entities")
    rows = [("E%d" % i, "实体%d" % i, "dev", "reviewed", "需求", "{}", 1)
            for i in range(n_entities)]
    conn.executemany(
        "INSERT INTO entities (id,name,branch,status,entity_type,properties,is_current) "
        "VALUES (?,?,?,?,?,?,?)", rows)
    conn.commit()
    return conn


def _run(mod=None, cli=None, preserve=False, conn=None):
    """跑一次 with_time 重灌，返回 (result, cli)。"""
    m = mod or ts
    client = cli
    orig_cli = ss.FusekiClient
    orig_on = fm.preserve_enabled
    ss.FusekiClient = lambda **kw: client
    fm.preserve_enabled = lambda: preserve
    try:
        r = _get(m, "sync_to_fuseki_with_time")(conn, base_url="http://fake")
    finally:
        ss.FusekiClient = orig_cli
        fm.preserve_enabled = orig_on
    return r, client


# ══════════════════════════════════════════════════════════════════════
section("A 成功路径：暂存图写入 + 单条 MOVE 原子交换")
# ══════════════════════════════════════════════════════════════════════
_conn = _fixture()

_cli_ok = GraphCli(default=[_OLD])
_r_ok, _ = _run(cli=_cli_ok, conn=_conn)

check("A1 默认图被整体换成新数据（旧数据消失 ⇒ 交换真的发生）",
      _r_ok.get("ok") is True and _OLD not in _cli_ok.graphs[""]
      and len(_cli_ok.graphs[""]) > 100, len(_cli_ok.graphs[""]))
check("A2 全程没有 CLEAR DEFAULT（写入期默认图不受影响）",
      not any("CLEAR DEFAULT" in c.upper() for c in _cli_ok.calls),
      [c[:40] for c in _cli_ok.calls if "CLEAR" in c.upper()])
_moves = _cli_ok.moves()
_writes = [c for c in _cli_ok.calls if any(k in c.upper() for k in
                                           ("INSERT DATA", "MOVE GRAPH", "CLEAR", "DROP"))]
check("A3 MOVE 是最后一次写操作（换图之前数据全在暂存图）",
      len(_moves) == 1 and _writes[-1] == _moves[0],
      {"moves": len(_moves), "last": _writes[-1][:60] if _writes else None})
_stages = _cli_ok.staging_graphs()
check("A4 所有分块 INSERT 都包在同一个 GRAPH <stage> 里（无直写默认图）",
      len(_stages) == 1 and len(_cli_ok.inserts()) >= 2
      and all("GRAPH <" in c for c in _cli_ok.inserts()),
      {"stages": _stages, "inserts": len(_cli_ok.inserts())})
check("A5 返回值带 atomic_swap / stage_graph（可追溯）",
      _r_ok.get("atomic_swap") is True and _r_ok.get("stage_graph") in _stages,
      {k: _r_ok.get(k) for k in ("atomic_swap", "stage_graph")})
check("A6 成功后暂存图不残留", all(g == "" for g in _cli_ok.graphs), list(_cli_ok.graphs))


# ══════════════════════════════════════════════════════════════════════
section("B 失败路径：默认图必须逐元素不变")
# ══════════════════════════════════════════════════════════════════════
_cli_bad = GraphCli(default=[_OLD], fail_on_insert=2)     # 第 2 块才炸
_r_bad, _ = _run(cli=_cli_bad, conn=_conn)
check("A7 ★ 第 2 块失败：默认图与重灌前逐元素相等（数据零丢失）",
      _cli_bad.graphs.get("") == {_OLD}, sorted(_cli_bad.graphs.get("", set()))[:3])
check("A8 ★ 失败后不执行 MOVE（交换未发生）",
      not _cli_bad.moves(), [c[:40] for c in _cli_bad.moves()])
_drops = [c for c in _cli_bad.calls if "DROP SILENT GRAPH" in c]
check("A9 ★ 失败后清理暂存图（清的就是自己被写入的那个图名）",
      _drops and _cli_bad.staging_graphs()
      and all(any(g in d for d in _drops) for g in _cli_bad.staging_graphs())
      and all(g == "" for g in _cli_bad.graphs),
      {"drops": [d[:60] for d in _drops], "graphs": list(_cli_bad.graphs)})
check("A11 失败返回值 ok:False 且说明「默认图未改动」",
      _r_bad.get("ok") is False and "默认图未改动" in str(_r_bad.get("error")),
      _r_bad)

# HTTP 400 抛的是 FusekiQueryError（旧实现只捕 FusekiUnavailable ⇒ 冒泡）
_cli_400 = GraphCli(default=[_OLD], fail_on_insert=2, raise_cls=ss.FusekiQueryError)
try:
    _r_400, _ = _run(cli=_cli_400, conn=_conn)
    _raised = None
except Exception as e:  # noqa: BLE001
    _r_400, _raised = None, e
check("A10 ★ HTTP 400（FusekiQueryError）同样被拦，不冒泡",
      _raised is None and _r_400 is not None and _r_400.get("ok") is False,
      _raised or _r_400)
check("A10b 400 失败后默认图同样逐元素不变",
      _cli_400.graphs.get("") == {_OLD}, sorted(_cli_400.graphs.get("", set()))[:3])


# ══════════════════════════════════════════════════════════════════════
section("C 手工三元组：同一事务落地，不再「最后一步裸插默认图」")
# ══════════════════════════════════════════════════════════════════════
_cli_m = GraphCli(default=[_MANUAL])
_r_m, _ = _run(cli=_cli_m, preserve=True, conn=_conn)
_manual_calls = [c for c in _cli_m.inserts() if "手工保留" in c]
check("A12 手工三元组写进暂存图、随 MOVE 进入默认图",
      _r_m.get("ok") is True and _r_m.get("preserved_manual") == 1
      and _manual_calls and "GRAPH <" in _manual_calls[0]
      and any("手工保留" in ln for ln in _cli_m.graphs.get("", set())),
      {"calls": len(_manual_calls), "preserved": _r_m.get("preserved_manual")})
check("A12b 手工写入发生在 MOVE 之前（同一次交换带走）",
      _cli_m.calls.index(_manual_calls[0]) < _cli_m.calls.index(_cli_m.moves()[0]),
      {"manual": _cli_m.calls.index(_manual_calls[0]),
       "move": _cli_m.calls.index(_cli_m.moves()[0])})

_cli_off = GraphCli(default=[_MANUAL])
_r_off, _ = _run(cli=_cli_off, preserve=False, conn=_conn)
check("A13 开关关闭时零手工写入（旧行为不回退）",
      _r_off.get("preserved_manual") == 0
      and not any("手工保留" in c for c in _cli_off.inserts()),
      _r_off.get("preserved_manual"))


# ══════════════════════════════════════════════════════════════════════
section("M 变异自证（旧实现必须被判红）")
# ══════════════════════════════════════════════════════════════════════
# M1 退回 CLEAR DEFAULT + 直写默认图
def _mut_m1(s):
    s = s.replace("    stage = \"urn:mbse:staging:time:\" + uuid.uuid4().hex[:10]\n", "")
    s = s.replace("        cli.update(\"DROP SILENT GRAPH <%s>\" % stage, timeout=timeout)\n",
                  "        cli.update(\"CLEAR DEFAULT\", timeout=timeout)\n")
    s = s.replace("                cli.update(_build_insert_graph(chunk, stage), timeout=timeout)",
                  "                cli.update(_build_insert(chunk), timeout=timeout)")
    s = s.replace("            _manual.reinsert_manual(cli, preserved, timeout=timeout, graph=stage)",
                  "            _manual.reinsert_manual(cli, preserved, timeout=timeout)")
    s = s.replace("        cli.update(\"MOVE GRAPH <%s> TO DEFAULT\" % stage, timeout=timeout)", "        pass")
    s = s.replace("        _build_insert_graph,", "        _build_insert,")
    s = s.replace("        _drop_stage(cli, stage, timeout)", "        pass")
    s = s.replace('                "stage_graph": stage,', '                "stage_graph": None,')
    s = s.replace('        "stage_graph": stage,', '        "stage_graph": None,')
    return s


_m1 = load_mod("services/temporal_sparql.py", "_ts_m1", _mut_m1)
_cli_m1 = GraphCli(default=[_OLD], fail_on_insert=2)
_r_m1, _ = _run(mod=_m1, cli=_cli_m1, conn=_conn)
check("M1 变异（CLEAR DEFAULT + 直写）⇒ A2/A7 判据判红",
      _cli_m1.graphs.get("") != {_OLD}, sorted(_cli_m1.graphs.get("", set()))[:3])

# M2 去掉 MOVE（数据只写进暂存图，永不交换）
_m2 = load_mod("services/temporal_sparql.py", "_ts_m2",
               lambda s: s.replace("        cli.update(\"MOVE GRAPH <%s> TO DEFAULT\" % stage, timeout=timeout)",
                                   "        pass"))
_cli_m2 = GraphCli(default=[_OLD])
_r_m2, _ = _run(mod=_m2, cli=_cli_m2, conn=_conn)
check("M2 变异（不交换）⇒ A1/A3 判据判红",
      _cli_m2.graphs.get("") == {_OLD} and not _cli_m2.moves(),
      {"default": len(_cli_m2.graphs.get("", set())), "moves": len(_cli_m2.moves())})

# M3 失败路径不清理暂存图
_m3 = load_mod("services/temporal_sparql.py", "_ts_m3",
               lambda s: s.replace("def _drop_stage(cli, stage: str, timeout: float = 30.0) -> None:",
                                   "def _drop_stage(cli, stage: str, timeout: float = 30.0) -> None:\n    return"))
_cli_m3 = GraphCli(default=[_OLD], fail_on_insert=2)
_r_m3, _ = _run(mod=_m3, cli=_cli_m3, conn=_conn)
check("M3 变异（失败不清理暂存图）⇒ A9 判据判红",
      any(g != "" for g in _cli_m3.graphs), list(_cli_m3.graphs))

# M4 只捕 FusekiUnavailable（旧口径）。注意必须**同时**去掉兜底的 except Exception，
#    否则 400 会被兜底接住、变异其实没回到旧行为（首跑就踩到：M4 判据不红）。
_m4 = load_mod("services/temporal_sparql.py", "_ts_m4",
               lambda s: s.replace("    except (FusekiUnavailable, FusekiQueryError) as e:",
                                   "    except FusekiUnavailable as e:")
                          .replace("    except Exception as e:  # noqa: BLE001",
                                   "    except ZeroDivisionError as e:", 1))
_cli_m4 = GraphCli(default=[_OLD], fail_on_insert=2, raise_cls=ss.FusekiQueryError)
try:
    _r_m4, _ = _run(mod=_m4, cli=_cli_m4, conn=_conn)
    _m4_raised = None
except Exception as e:  # noqa: BLE001
    _r_m4, _m4_raised = None, "%s: %s" % (type(e).__name__, e)
check("M4 变异（只捕 FusekiUnavailable）⇒ A10 判据判红",
      _m4_raised is not None, {"raised": _m4_raised, "res": _r_m4})


# ══════════════════════════════════════════════════════════════════════
print("\n" + "=" * 60)
print("C 组：整库重灌必须「写暂存图 → 单条 MOVE 原子交换」，失败不得动默认图")
print("PASS %d / FAIL %d" % (PASS, FAIL))
print("=" * 60)
sys.exit(0 if FAIL == 0 else 1)
