# -*- coding: utf-8 -*-
"""verify_chunk_link_backfill.py —— 回填 linked_entity_ids 的零假阳性防线门禁。

## 背景（2026-12-03 方案一实施，三轮真库试跑证伪）
机械词表回填在当前词表（62 建模实体名）上真重叠 = 0，三轮各暴露一类假阳性：
  ① 英文关键字撞名："Flow" 是 KerML 语法关键字，规范 PDF 通篇出现（200+ 块）；
  ② 图元名撞名："开始/结束" 是活动图结构节点名，规范文本讲"开始动作/开始状态"；
  ③ 中文跨词子串："接收机" 命中 "接收机制"——正则 ASCII 边界挡不住中文复合词。
三类防线分别落地为 DF 背景词剔除 / 泛词黑名单 / jieba 复合词判定，
真库回滚到 0（0 是当前词表资产下的真实值，填假阳性 = 污染溯源）。

## 判据（确定性；真库只读 + 内存合成库实写）
  A1 词表卫生：build_vocab 产物无单字符名、无本体类型名、无泛词黑名单词
  A2 DF 背景词剔除：合成库高频词（>阈值）不产生任何链接，低频真词产生
  A3 中文复合词拒绝："接收机制"不命中"接收机"，"地面接收机开机"命中
  A4 幂等：同一库跑两遍，第二遍零变化
  M1 变异自证：去掉 DF 防线（阈值→0）⇒ A2 必须翻红
"""
import json
import os
import sqlite3
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_FAIL = []


def check(name, ok, detail=""):
    print("[PASS] %s %s" % (name, detail) if ok else "[FAIL] %s %s" % (name, detail))
    if not ok:
        _FAIL.append(name)


def _synth_db():
    """合成库：1 实体 'GEO 卫星' + 105 块（100 块含高频背景词 Flow，2 块含真词）。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        "CREATE TABLE entities (id TEXT, name TEXT, entity_type TEXT, status TEXT, "
        "branch TEXT, properties TEXT DEFAULT '{}', PRIMARY KEY (id, branch));"
        "CREATE TABLE ontology_types (id INTEGER PRIMARY KEY, name TEXT, type_kind TEXT);"
        "CREATE TABLE document_chunks (id INTEGER PRIMARY KEY, document_id INTEGER, "
        "content TEXT, linked_entity_ids TEXT DEFAULT '[]');")
    conn.execute("INSERT INTO entities VALUES ('S-geo1','GEO 卫星','部件','reviewed','release','{}')")
    # S-flow1：实体名恰为高频背景词的形态（KerML 关键字 Flow 撞建模实体名，真库实证）
    conn.execute("INSERT INTO entities VALUES ('S-flow1','Flow','部件','reviewed','release','{}')")
    conn.execute("INSERT INTO ontology_types (name, type_kind) VALUES ('部件','entity')")
    for i in range(100):
        conn.execute("INSERT INTO document_chunks (id, content) VALUES (?,?)",
                     (i, "Flow 第 %d 段规范解释文本" % i))          # 背景词块
    for i, t in enumerate(["地面站通过 GEO 卫星 转发数据", "GEO 卫星 覆盖范围说明"]):
        conn.execute("INSERT INTO document_chunks (id, content) VALUES (?,?)",
                     (1000 + i, t))                                  # 真词块
    conn.commit()
    return conn


def main() -> int:
    from services.chunk_link_backfill import (
        build_vocab, backfill_chunks, _match_in_text, _GENERIC_NAMES)

    # A1 词表卫生（真库只读）
    real = sqlite3.connect("file:%s?mode=ro" % os.path.join(_ROOT, "mbse.db"), uri=True)
    real.row_factory = sqlite3.Row
    vocab = build_vocab(real)
    type_names = {r[0] for r in real.execute(
        "SELECT name FROM ontology_types WHERE type_kind='entity'")}
    check("A1a 无单字符名", all(len(n) >= 2 for n in vocab))
    check("A1b 无本体类型名", not (set(vocab) & type_names), str(set(vocab) & type_names))
    check("A1c 无泛词黑名单词", not (set(vocab) & _GENERIC_NAMES))
    real.close()

    # A2 DF 背景词防线（合成库实写）
    conn = _synth_db()
    r = backfill_chunks(conn, backup=False)
    check("A2a 高频背景词被剔除", "Flow" in r.get("background_words_filtered", []),
          str(r.get("background_words_filtered")))
    linked_ids = [json.loads(x[0]) for x in conn.execute(
        "SELECT linked_entity_ids FROM document_chunks WHERE id>=1000")]
    check("A2b 低频真词产生链接", all(x == ["S-geo1"] for x in linked_ids), str(linked_ids))
    bg_linked = conn.execute(
        "SELECT COUNT(*) FROM document_chunks WHERE id<1000 "
        "AND linked_entity_ids NOT IN ('','[]')").fetchone()[0]
    check("A2c 背景词块零链接", bg_linked == 0, str(bg_linked))

    # A3 中文复合词拒绝（依赖 jieba：缺它时这道防线**整体失效**，不是"更严格"）
    try:
        import jieba  # noqa: F401
        _has_jieba = True
    except Exception:
        _has_jieba = False
    _why = "" if _has_jieba else \
        "（jieba 未安装 ⇒ 无法验证；请用 .venv/Scripts/python.exe 跑：当前=%s）" % sys.executable
    check("A3a 复合词不命中", _match_in_text("接收机", "触发的接收机制。") is False, _why)
    check("A3b 独立词命中", _match_in_text("接收机", "地面接收机开机。") is True, _why)
    check("A3c 句尾命中", _match_in_text("接收机", "接收机。") is True, _why)
    # A3d：防线降级本身必须**可见**（结果里带原因），不允许静默失效。
    #   判据成对：有 jieba ⇒ defense_degraded 必须为空；无 jieba ⇒ 必须非空。
    check("A3d 防线降级可见", bool(r.get("defense_degraded")) == (not _has_jieba),
          "defense_degraded=%r" % (r.get("defense_degraded"),))

    # A4 幂等（合成库连跑两遍）
    r2 = backfill_chunks(conn, backup=False)
    check("A4 第二遍零新增", r2["filled"] == 0, "filled=%s" % r2["filled"])
    conn.close()

    # M1 变异自证：剔除逻辑置空（background 恒空集）⇒ 背景词产生链接 ⇒ 判据翻红。
    # ⚠️ 锚点必须是剔除推导式本身：变异"阈值→0"无效（k>0 仍剔除一切命中词，
    #    变异体与源行为一致 = 变异打空，报不出任何差异）。
    import services.chunk_link_backfill as mod
    src_path = mod.__file__
    src = open(src_path, encoding="utf-8").read()
    anchor = "background = {n for n, k in hit_count.items() if k > _bg_threshold}"
    check("M-锚点唯一", src.count(anchor) == 1)
    mutated = src.replace(anchor, "background = set()  # MUTATED", 1)
    assert mutated != src
    tmp = src_path[:-3] + "_mut.py"   # .py 后缀（spec_from_file_location 不识别其他后缀）
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(mutated)
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("clb_mut", tmp)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        conn2 = _synth_db()
        rm = m.backfill_chunks(conn2, backup=False)
        check("M1 防线移除后背景词产生链接（判据对该变异敏感）",
              "Flow" not in rm.get("background_words_filtered", [])
              and rm["filled"] > 0, "filled=%s" % rm["filled"])
        conn2.close()
    finally:
        os.remove(tmp)

    print("== %d FAIL ==" % len(_FAIL))
    return 1 if _FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
