# -*- coding: utf-8 -*-
"""影响分析基线**重复边**门禁（2026-12-04）。

根因：`entities` 主键是 `(id, branch)`，同一 id 在 dev/personal/release 各有一行；
`build_baseline` 旧 JOIN 只按 `source_id=e1.id` / `target_id=e2.id` 连端点，
不对齐 branch ⇒ 一条关系被放大 3×3=9 倍。真库实测 747 条边、唯一 id 仅 83 条。

后果不只是"边多"：传播权重与 CPM 风险概率 `1−∏(1−p)` 会随重复边被反复累乘，
风险等级系统性虚高 ⇒ 客户看到的影响报告读数失真。

判据（本门禁锁定）：
- 1 条关系 + 3 分支实体 ⇒ baseline 必须只返回 **1 条边**；
- 变异去掉任一 branch 对齐 ⇒ 边数必须放大（3），两个都去掉 ⇒ 9；
  只断言"跑完了"或"有边"是空转断言，旧实现也能过。
"""
import os
import sqlite3
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from services.impact_engine import build_baseline  # noqa: E402

_FAIL = []


def check(name, ok, detail=""):
    print("[PASS] %s %s" % (name, detail) if ok else "[FAIL] %s %s" % (name, detail))
    if not ok:
        _FAIL.append(name)


def _fixture():
    """3 个实体 × 3 分支 + 1 条 release 关系（不写真库）。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        "CREATE TABLE branches (name TEXT, branch_type TEXT, status TEXT);"
        "CREATE TABLE entities (id TEXT, name TEXT, entity_type TEXT, status TEXT, branch TEXT);"
        "CREATE TABLE relations (id INTEGER, source_id TEXT, target_id TEXT, "
        "relation_type TEXT, status TEXT, branch TEXT, properties TEXT);")
    conn.execute("INSERT INTO branches VALUES ('release','release','active')")
    for eid, name in (("E1", "变更源"), ("E2", "下游A"), ("E3", "下游B")):
        for br in ("dev", "personal", "release"):
            conn.execute("INSERT INTO entities VALUES (?,?,?,?,?)",
                         (eid, name, "部件", "reviewed", br))
    conn.execute("INSERT INTO relations VALUES "
                 "(1,'E1','E2','DERIVES','reviewed','release','{}')")
    conn.commit()
    return conn


def _run(mod, conn):
    fn = getattr(mod, "build_baseline", None) or mod["build_baseline"]
    r = fn(conn, "变更源")
    return r["graph"]["edges"], r["graph"]["nodes"]


def main() -> int:
    conn = _fixture()
    edges, nodes = _run(sys.modules[__name__], conn)   # 本模块的 build_baseline re-export
    check("A1 一条关系只返回一条边（非 3/9 倍放大）", len(edges) == 1, "实际=%d" % len(edges))
    check("A2 端点名随关系正确回填", bool(edges) and
          edges[0]["src_name"] == "变更源" and edges[0]["tgt_name"] == "下游A",
          str(edges[0])[:150] if edges else "空")
    check("A3 节点只取 release 分支（3 个实体）", len(nodes) == 3, "实际=%d" % len(nodes))

    # ── 变异自证：支点在 JOIN 行，段内唯一；不写回源文件 ────────────────
    src_path = os.path.join(_ROOT, "services", "impact_engine.py")
    with open(src_path, encoding="utf-8") as f:
        src = f.read()
    a1, a2 = " AND e1.branch=r.branch ", " AND e2.branch=r.branch "
    check("M0 两个变异锚点各唯一", src.count(a1) == 1 and src.count(a2) == 1,
          "e1=%d e2=%d" % (src.count(a1), src.count(a2)))
    for tag, anchor in (("e1", a1), ("e2", a2)):
        mut = src.replace(anchor, " ", 1)
        ns = {"__name__": "impact_mut_%s" % tag}
        exec(compile(mut, "impact_mut_" + tag, "exec"), ns)
        m_edges, _ = _run(ns, conn)
        check("M1%s 去掉 %s 对齐 ⇒ 边数放大到 3" % (tag, tag), len(m_edges) == 3,
              "实际=%d" % len(m_edges))
    both = src.replace(a1, " ", 1).replace(a2, " ", 1)
    ns = {"__name__": "impact_mut_both"}
    exec(compile(both, "impact_mut_both", "exec"), ns)
    m_edges, _ = _run(ns, conn)
    check("M2 两处都去掉 ⇒ 回到 9 倍笛卡尔积", len(m_edges) == 9, "实际=%d" % len(m_edges))

    conn.close()
    print("\n== %d FAIL ==" % len(_FAIL))
    return 1 if _FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
