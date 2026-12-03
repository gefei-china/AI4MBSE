# -*- coding: utf-8 -*-
"""快照评测的**守卫层样本量**契约（2026-12-03）。

事故：原 `eval_snapshot.main()` 里 `ok = True`，只有遍历到 `src=="hyde"` 的行才
`ok &= rate >= 0.10`。把 qrels 里 192 条 hyde 全部删掉后，`by_src` 里没有 hyde，
循环体不执行 ⇒ 仍打印 PASS / exit 0，且照样打印「守卫层=hyde」——
**删掉守卫样本就绿了**，与本仓反复出现的"假绿"同族。

判据（本测试锁定）：
- hyde 样本量低于下界 ⇒ 必须 exit 1（即便 section 层有数据）；
- 样本量达标且检索命中 ⇒ 必须 exit 0（防"一律判红"的另一极端）。

只断言"跑完了"或"打印了 PASS"是空转断言，旧实现也能通过。
"""
import importlib.util
import json
import os

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SCRIPT = os.path.join(_ROOT, "tools", "eval", "eval_snapshot.py")


def _load(tmp_path):
    spec = importlib.util.spec_from_file_location("eval_snapshot_under_test", _SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.SNAPSHOT = str(tmp_path / "corpus.jsonl")
    m.QRELS = str(tmp_path / "qrels.jsonl")
    m.HYDE_MIN_SAMPLES = 2          # 用小阈值让测试秒级完成（真实值 150）
    with open(m.SNAPSHOT, "w", encoding="utf-8") as f:
        for cid, idx in ((1, 0), (2, 1)):
            f.write(json.dumps({"id": cid, "document_id": 1, "chunk_index": idx,
                                "content": "卫星 遥测 数据", "source_doc": "d.md",
                                "section": ""}, ensure_ascii=False) + "\n")
    return m


def _write_qrels(m, n_hyde):
    rows = [{"query": "query-%d" % i, "relevant_keys": ["1:0"], "src": "hyde"}
            for i in range(n_hyde)]
    rows.append({"query": "section 观测样本", "relevant_keys": ["2:1"], "src": "section"})
    with open(m.QRELS, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def test_守卫样本被删薄必红(monkeypatch, tmp_path, capsys):
    """只有 1 条 hyde、下界 2 ⇒ 必须 FAIL，不能因为 section 有数据就判绿。"""
    m = _load(tmp_path)
    _write_qrels(m, 1)
    import knowledge_pipeline.search as search
    monkeypatch.setattr(search, "search_chunks",
                        lambda conn, q, top_k=20: [{"document_id": 1, "chunk_index": 0}])
    rc = m.main()
    out = capsys.readouterr().out
    assert rc == 1, out
    assert "守卫层样本量 1 ≥ 2 FAIL" in out, out


def test_样本达标且命中必绿(monkeypatch, tmp_path, capsys):
    """2 条 hyde 且检索命中 ⇒ 必须 PASS（防把守卫改成一律红）。"""
    m = _load(tmp_path)
    _write_qrels(m, 2)
    import knowledge_pipeline.search as search
    monkeypatch.setattr(search, "search_chunks",
                        lambda conn, q, top_k=20: [{"document_id": 1, "chunk_index": 0}])
    rc = m.main()
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "recall@5 = 1.000 (2/2)" in out, out


def test_无金标行不进分母(monkeypatch, tmp_path, capsys):
    """相关集为空的行是不可评分样本，不能被当成"答错"压低 recall。"""
    m = _load(tmp_path)
    _write_qrels(m, 2)
    with open(m.QRELS, "a", encoding="utf-8") as f:
        f.write(json.dumps({"query": "相关集待人工补", "relevant": [], "src": "section"},
                           ensure_ascii=False) + "\n")
    import knowledge_pipeline.search as search
    monkeypatch.setattr(search, "search_chunks",
                        lambda conn, q, top_k=20: [{"document_id": 1, "chunk_index": 0}])
    rc = m.main()
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "无 gold 不评分 1 条" in out, out
