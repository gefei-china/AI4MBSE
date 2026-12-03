# -*- coding: utf-8 -*-
"""规则路回填 document_chunks.linked_entity_ids（2026-12-03，米爸拍板方案一）。

## 为什么存在（真库实测）
linked_entity_ids 唯一写入点是 confirm_candidates 的 align 分支
（vector2graph.py），且要求候选带 chunk_id —— 而候选通道产出全无 chunk，
该列 7079 块全空 ⇒ chunk↔实体桥 0%，看板 chunk_trace 恒 0，
向量与图谱互为孤岛。本模块用**确定性词表匹配**对存量 chunk 一次性回填，
不动 confirm 路径（它继续负责增量）。

## 规则（全部确定性，零 AI 推断）
- 词表：entities(status!='deprecated')，按 branch_pref（release→dev→personal）
  取每个 id 的代表名；排除类型名与泛词黑名单、单字符名（真库曾有候选 "P"）。
- 匹配：全词边界正则（英文/数字按边界，中文按包含），
  `(?<![A-Za-z0-9])name(?![A-Za-z0-9])`，长名优先。
- 嵌套去噪：某命中实体名若为另一更长命中名的子串，则该条命中被
  更长实体吸收（如"卫星平台"命中后，同 chunk 的"卫星"不再单独记）。
- 幂等：只追加不覆盖（读旧值合并去重写回），跑两遍第二遍零新增。
- 可逆：执行前全量备份被改行（tmp/chunk_link_backfill_backup_<ts>.json）。

## 用法
  from services.chunk_link_backfill import backfill_chunks
  backfill_chunks(conn)                    # 全量
  backfill_chunks(conn, doc_id=817)        # 单篇试跑
"""
import json
import logging
import os
import re
import time

logger = logging.getLogger(__name__)

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: 泛词黑名单：作为实体名出现时回填必是噪声（类型名另由 ontology_types 排除）。
#: 前两类来自真库两轮试跑的抽检证据：① 概念泛词；② 活动图结构节点名
#: （每个活动图都有"开始/结束"节点，规范文本讲"开始动作/开始状态"全是语义
#: 解释而非提及该实体 —— 图元名不是知识概念，不该成为回填目标）。
_GENERIC_NAMES = {"系统", "功能", "需求", "部件", "接口", "模块", "模型", "数据",
                  "测试", "验证", "分系统", "子系统", "项目", "方案", "设计",
                  "开始", "结束", "动作", "状态", "端口", "属性", "视图"}

#: 单文档试跑的默认样本量（交人工抽检的清单条数）
SAMPLE_SIZE = 20


def build_vocab(conn, branch_pref=("release", "dev", "personal")) -> dict:
    """词表 {entity_name: entity_id}。branch_pref 决定同 id 跨分支时取哪个名。

    排除三类噪声源：
      ① status='deprecated'；
      ② 名称出现在 ontology_types(type_kind='entity')（类型名不是实例名）；
      ③ 泛词黑名单 / 去空白后长度 <2。
    """
    type_names = {r[0] for r in conn.execute(
        "SELECT name FROM ontology_types WHERE type_kind='entity'")}
    vocab = {}
    for br in branch_pref:
        for r in conn.execute(
                "SELECT id, name FROM entities WHERE status!='deprecated' AND branch=? "
                "AND name != '' ORDER BY LENGTH(name) DESC", (br,)):
            name = str(r["name"]).strip()
            eid = str(r["id"])
            if eid in vocab:
                continue
            if name in type_names or name in _GENERIC_NAMES or len(name) < 2:
                continue
            vocab[name] = eid
    return vocab


def _jieba_ready() -> bool:
    """中文复合词防线是否可用。缺 jieba 时该防线**整体失效**（不是"更严格"）。"""
    try:
        import jieba  # noqa: F401
        return True
    except Exception:
        return False


def _forms_longer_word(name: str, nxt2: str) -> bool:
    """中文复合词判定（jieba 可用时）：命中词尾 + 后续字符若被切分为
    跨边界的一个更长词，则该命中是复合词的一部分而非独立提及。

    实证（真库第三轮试跑）：实体"接收机"命中"接收机制"——正则
    `(?![A-Za-z0-9])` 挡不住中文跨词（"制"非 ASCII 边界），4 块"链接"
    全是假阳性。jieba 判定 probe="收机制" 切出"收机制"整体词 ⇒ 拒绝。
    jieba 不可用时返回 False（防线降级为仅 DF + 黑名单，如实记录）。
    """
    if not nxt2:
        return False
    try:
        import jieba
    except Exception:
        return False
    probe = name[-2:] + nxt2
    pos = 0
    try:
        for t in jieba.cut(probe):
            if pos < 2 < pos + len(t):   # token 跨过命中词尾部边界 ⇒ 更长词
                return True
            pos += len(t)
    except Exception:
        return False
    return False


def _match_in_text(name: str, text: str) -> bool:
    """全词边界匹配：英文/数字按边界；中文按包含 + 复合词拒绝。"""
    pat = r"(?<![A-Za-z0-9])" + re.escape(name) + r"(?![A-Za-z0-9])"
    for m in re.finditer(pat, text):
        if _forms_longer_word(name, text[m.end():m.end() + 2]):
            continue    # 复合词吸收（"接收机制"≠"接收机"）
        return True
    return False


def _link_ids_for_chunk(text: str, vocab: dict) -> list:
    """返回该 chunk 应链接的实体 id 列表（嵌套吸收后）。确定性与词序无关：
    按名称长度降序收集命中，短名是某长命中名的子串时被吸收。"""
    hits = []  # (name, id)
    for name, eid in vocab.items():
        if name in text and _match_in_text(name, text):
            hits.append((name, eid))
    hits.sort(key=lambda h: -len(h[0]))
    kept = []
    for name, eid in hits:
        if any(name in other_name for other_name, _ in kept):
            continue  # 嵌套吸收
        kept.append((name, eid))
    return [eid for _, eid in kept]


def backfill_chunks(conn, doc_id=None, dry_run=False, backup=True) -> dict:
    """回填 linked_entity_ids。返回统计与人工抽检样本。

    doc_id：限定单篇文档（试跑）；None=全量。
    dry_run：只统计不写库（仍读真实数据）。
    backup：写库前把将被修改的行导出 JSON（tmp/chunk_link_backfill_backup_<ts>.json）。
    """
    vocab = build_vocab(conn)
    if not vocab:
        return {"error": "词表为空（无可用实体）", "filled": 0, "links": 0, "sample": []}
    where, params = "", []
    if doc_id is not None:
        where, params = " AND document_id=?", [int(doc_id)]
    chunks = conn.execute(
        "SELECT id, content, linked_entity_ids FROM document_chunks "
        "WHERE content != ''" + where + " ORDER BY id", params).fetchall()

    # ── 防线 2：背景词剔除（文档频率判别） ──────────────────────────────
    # 首轮实测缺陷：实体 "Flow" 是 KerML 语法关键字，规范 PDF 通篇出现，
    # 全词边界正则管不住这种撞名 ⇒ 首批样本前 3 条全是 Flow 假链接。
    # 判别规则（确定性）：某词命中的块数 > max(20, 总块数×1%) ⇒ 背景词，
    # 从本次词表剔除（记入返回值供门禁断言）。真提及（如 "GEO 宽带通信卫星系统"
    # 只在场景库出现几次）不受影响。
    _bg_threshold = max(20, int(len(chunks) * 0.01))
    hit_count = {}
    for c in chunks:
        text = str(c["content"])
        for name in vocab:
            if name in text:
                hit_count[name] = hit_count.get(name, 0) + 1
    background = {n for n, k in hit_count.items() if k > _bg_threshold}
    vocab = {n: e for n, e in vocab.items() if n not in background}

    changed = []   # (chunk_id, old_json, new_ids)
    for c in chunks:
        old_raw = c["linked_entity_ids"] or "[]"
        try:
            old_ids = json.loads(old_raw)
        except Exception:
            old_ids = []
        old_set = {str(x) for x in old_ids if str(x)}
        new_ids = _link_ids_for_chunk(str(c["content"]), vocab)
        merged = list(dict.fromkeys(list(old_ids) + [i for i in new_ids if i not in old_set]))
        if merged != old_ids:
            changed.append((c["id"], old_raw, json.dumps(merged, ensure_ascii=False)))

    result = {
        "vocab_size": len(vocab),
        "background_words_filtered": sorted(background),
        "bg_threshold": _bg_threshold,
        "scanned": len(chunks),
        "filled": len(changed),
        "links": sum(len(json.loads(n)) - len(json.loads(o)) for _, o, n in changed),
        "sample": [],
        # 防线完整性：缺 jieba ⇒ 中文复合词防线失效，**必须在结果里显式可见**。
        # 为什么不用"返回 0 就当没事"：那正是本仓反复踩的静默降级形态 ——
        # 防线悄悄不生效，回填照样写出"接收机制⇒接收机"这类假阳性。
        "defense_degraded": "" if _jieba_ready() else
                            "jieba 未安装：中文复合词防线失效（中文语料可能写入假阳性，勿据此入库）",
    }
    if dry_run:
        return result

    if backup and changed:
        ts = time.strftime("%Y%m%d_%H%M%S")
        bak = os.path.join(_PROJECT_ROOT, "tmp", f"chunk_link_backfill_backup_{ts}.json")
        os.makedirs(os.path.dirname(bak), exist_ok=True)
        with open(bak, "w", encoding="utf-8") as f:
            json.dump([{"chunk_id": cid, "linked_entity_ids_old": old}
                       for cid, old, _ in changed], f, ensure_ascii=False, indent=1)
        result["backup"] = bak

    for cid, _, new_json in changed:
        conn.execute("UPDATE document_chunks SET linked_entity_ids=? WHERE id=?",
                     (new_json, cid))
    conn.commit()

    # 抽检样本：确定性取前 SAMPLE_SIZE 条已链接 chunk（含实体名回显，供人工核对）
    by_id = {}
    for name, eid in vocab.items():
        by_id[eid] = name
    id2name = {}
    for r in conn.execute("SELECT id, name FROM entities WHERE status!='deprecated'"):
        id2name.setdefault(str(r["id"]), str(r["name"]))
    content_by_id = {c["id"]: str(c["content"]) for c in chunks}
    for cid, _, new_json in changed[:SAMPLE_SIZE]:
        ids = json.loads(new_json)
        result["sample"].append({
            "chunk_id": cid,
            "entities": [{"id": i, "name": id2name.get(i, "?")} for i in ids],
            "snippet": content_by_id.get(cid, "")[:80],
        })
    # 幂等自证：重算一遍应零变化
    re_changed = 0
    for c in conn.execute(
            "SELECT id, content, linked_entity_ids FROM document_chunks "
            "WHERE content != ''" + where + " ORDER BY id", params).fetchall():
        old_ids = json.loads(c["linked_entity_ids"] or "[]")
        new_ids = _link_ids_for_chunk(str(c["content"]), vocab)
        merged = list(dict.fromkeys(list(old_ids) + [i for i in new_ids if i not in
                                                     {str(x) for x in old_ids}]))
        if merged != old_ids:
            re_changed += 1
    result["idempotent_re_changes"] = re_changed  # 期望 0
    return result


def trace_stats(conn, doc_id=None) -> dict:
    """与 metrics_core.chunk_trace 同口径的覆盖率（本模块验收用）。"""
    where, params = "", []
    if doc_id is not None:
        where, params = " AND document_id=?", [int(doc_id)]
    total = conn.execute(
        "SELECT COUNT(*) FROM document_chunks WHERE 1=1" + where, params).fetchone()[0]
    linked = conn.execute(
        "SELECT COUNT(*) FROM document_chunks WHERE linked_entity_ids IS NOT NULL "
        "AND TRIM(linked_entity_ids) != '' AND linked_entity_ids != '[]'" + where,
        params).fetchone()[0]
    return {"total": total, "linked": linked,
            "coverage": round(linked * 100.0 / total, 1) if total else 0.0}
