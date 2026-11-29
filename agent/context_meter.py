# -*- coding: utf-8 -*-
"""可回放上下文计量（P1-4 剩余缺口）。

对标 DSH ``dsh-token-meter/README.zh.md:36``：从持久日志 fold 出 token 用量与
上下文压力，**确定且不进行任何模型调用**。自研工程已有
``agent/context_audit.py`` 的 ``record_blocks`` 与 ``context_audit_summary``
聚合视图（本轮复测 6071 条），缺的是「计量值与注入侧声明同源相等」的判据。

因此本模块只做两件事：
  1. 从 ``context_audit`` 回放 fold（纯查询，零模型调用，零写入）；
  2. 提供同源断言 ``assert_injection_equals`` —— 断言「两侧条数相等」，
     而不是「等于某个具体数」（换个环境就假红）。

明确不改动 ``skills.py`` 的按需披露链路：实测 ``tool_result_offloads`` 里
``skill_body_fetch#*`` 315 条，该链路已生效。
"""
from __future__ import annotations

import hashlib
import json

from core import event_vocabulary as vocab


def measure(conn, trace_id=None, conversation_id=None, phase=None) -> dict:
    """回放 fold：按 block_name 汇总 tokens / chars / 条数。"""
    sql = "SELECT block_name, SUM(tokens), SUM(chars), COUNT(*) FROM context_audit WHERE 1=1"
    args = []
    if trace_id is not None:
        sql += " AND trace_id=?"; args.append(trace_id)
    if conversation_id is not None:
        sql += " AND conversation_id=?"; args.append(conversation_id)
    if phase is not None:
        sql += " AND phase=?"; args.append(phase)
    sql += " GROUP BY block_name"
    by_block, total_tokens, total_chars, total_rows = {}, 0, 0, 0
    for name, tk, ch, n in conn.execute(sql, args):
        # 2026-11-29 OCR 审查（medium）：`context_audit.block_name` 是
        # `TEXT DEFAULT ''`（可空）。历史行/异常写入可能是 '' 或 NULL，而
        # `vocab.validate_event` 对空名**直接抛** UnknownEventError ——
        # 不是"多一个空分组"，而是整个 measure() 崩掉、上下文统计全挂。
        # 空名归到显式标签并跳过词表校验（它是脏数据，不是新事件类型）。
        _nm = name if (name is not None and str(name).strip()) else "(未命名)"
        if _nm != "(未命名)":
            vocab.validate_event({"block_name": _nm})     # 词表外类型在此即被拒
        by_block[_nm] = {"tokens": int(tk or 0), "chars": int(ch or 0), "rows": int(n or 0)}
        total_tokens += int(tk or 0); total_chars += int(ch or 0); total_rows += int(n or 0)
    payload = json.dumps(by_block, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"), default=str)
    return {"total_tokens": total_tokens, "total_chars": total_chars,
            "rows": total_rows, "by_block": by_block,
            "blocks": len(by_block),
            "context_pressure": round(total_tokens / 128000, 4) if total_tokens else 0.0,
            "digest": hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]}


def assert_injection_equals(conn, expected: dict, **filters) -> dict:
    """同源判据：注入侧声明的「每个块的条数」必须与回放结果相等。

    2026-11-29 OCR 审查（medium）：原实现**只走一个方向**（只比 expected 里列出的块），
    而模块说明承诺的是「两侧条数相等」⇒ 回放里多出来的块（注入侧声明漏了它）
    永远不会被发现。多出来的方向恰恰更危险：那是"已经注入了、但台账上没有"，
    表现为上下文里凭空多出一段没人认领的内容。
    ⇒ 现在同时报 `extra`（有回放、无声明），并计入 `ok`。
    ⚠️ 语义变化：只声明部分块**不再算通过**（此前可以只校验一个块）。
       本仓唯一调用方是门禁，且它每次都声明全集，不受影响。

    返回：`{ok, diffs, extra, rows, total_tokens, digest}`。
    """
    m = measure(conn, **filters)
    diffs = []
    for name, want in (expected or {}).items():
        got = (m["by_block"].get(name) or {}).get("rows", 0)
        if got != want:
            diffs.append({"block": name, "expected": want, "measured": got})
    extra = [{"block": name, "measured": v.get("rows", 0)}
             for name, v in sorted(m["by_block"].items()) if name not in (expected or {})]
    return {"ok": not diffs and not extra, "diffs": diffs, "extra": extra,
            "rows": m["rows"], "total_tokens": m["total_tokens"], "digest": m["digest"]}


__all__ = ["measure", "assert_injection_equals"]
