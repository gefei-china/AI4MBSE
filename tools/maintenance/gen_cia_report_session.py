# -*- coding: utf-8 -*-
"""把变更影响分析报告落成**会话产物**，让用户在会话列表里能直接打开。

为什么需要它
------------
影响分析的八层报告（报告信息/摘要/变更上下文/决策建议/直接影响/风险矩阵/
关键度画像/重测与工作量/混合溯源证据/风险与建议/结论）此前只有两种出口：
  · 前端点「保存为会话产物」→ `ArtifactRepo.create_artifact`；
  · 会话里 AI 回复正文（不落库，刷新即失）。
命令行验证时若只在终端 print（本脚本之前的做法），**会话里是空的** ——
用户点开会话列表什么也看不到。本脚本补上这条落库路径。

写入内容
--------
1. `artifacts`（kind=report，preview_type=markdown）：正文 + sections + graph 元数据
   （与前端 saveImpactReportToCenter 同构，前端可渲染影响拓扑）
2. `impact_analyses`：一条分析记录（FR-CIA-3 可追溯），并回写 `report_id` 双向关联

幂等：同 (conversation_id, 0, 'report', title) 已存在则跳过并报 id。

用法
----
    .venv/Scripts/python.exe tools/maintenance/gen_cia_report_session.py            # 预览
    .venv/Scripts/python.exe tools/maintenance/gen_cia_report_session.py --apply
"""
import argparse
import datetime
import json
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from services.impact_engine import (analyze_graph_v2, attach_evidence,  # noqa: E402
                                    build_baseline, build_retest_plan,
                                    decide_recommendation)

DB = os.path.join(ROOT, "mbse.db")
OWNER_ID = 111           # local-米爸
OWNER_NAME = "米爸"
CONV_TITLE = "变更影响分析报告验证 · 12-04"

# 待生成的三份报告：变更源 / 变更类型 / 变更描述
CASES = [
    ("星地链路可用度不低于 99.9%", "value",
     "星地链路可用度指标由 99.9% 调整为 99.95%（演示变更，用于验证报告链路）"),
    ("导航增强载荷", "interface",
     "导航增强载荷对外服务接口调整（12-04 新发布实体验证）"),
    ("窄带通信载荷", "interface",
     "窄带通信载荷发射接口调整（12-04 新发布实体验证）"),
]


def esc(s):
    return str(s or "").replace("|", "/").replace("\n", " ")


def build_card(conn, name, ctype, desc):
    b = build_baseline(conn, change_source_name=name, depth=3, direction="both")
    if not b.get("ok"):
        return None, b
    card = analyze_graph_v2(b["graph"]["nodes"], b["graph"]["edges"], b["source"],
                            depth=3, direction="both",
                            change_type=ctype, change_desc=desc)
    attach_evidence(conn, card)
    card = build_retest_plan(b["graph"]["nodes"], b["graph"]["edges"], card)
    card["decisions"] = decide_recommendation(card)
    return card, b


def render_sections(card):
    """八层结构 sections（与前端 saveImpactReportToCenter 同构）。"""
    src = card["change_source"]
    src_name = src.get("name", "变更对象")
    lv, ra, chg = card["impact_levels"], card["risk_analysis"], card["change"]
    rp, dec, ep = card["retest_plan"], card["decisions"], card.get("element_profile") or {}
    affected = [n for n in card["impact_nodes"] if n.get("impact") != "source"]
    direct = [n for n in affected if n.get("impact") == "direct"]

    lvl = lambda x: "🔴 高" if x == "high" else ("🟠 中" if x == "mid" else "🔵 低")  # noqa: E731
    direct_rows = "\n".join(
        f"| {esc(n['name'])} | {esc(n['type'])} | {n.get('score', '')} | {lvl(n['level'])} |"
        for n in direct[:15]) or "无"
    matrix_rows = "\n".join(
        f"| {esc(n['name'])} | {esc(n['type'])} | {n.get('score', '')} | {n.get('depth', '')} | "
        f"{'直接' if n.get('impact') == 'direct' else '间接'} |" for n in affected[:25]) or "无"
    prof = {"absorber": 0, "carrier": 0, "multiplier": 0}
    for p in ep.values():
        if p.get("profile") in prof:
            prof[p["profile"]] += 1
    mults = "、".join(p["name"] for p in sorted(ep.values(), key=lambda x: -x["out_w"])
                     if p.get("profile") == "multiplier") or "无"
    rt_rows = "\n".join(
        f"| {esc(it['name'])} | {esc(it['type'])} | {esc(it['reason'])}"
        f"{'（经由 ' + esc(it['via']) + '）' if it.get('via') else ''} | "
        f"{it.get('score') if it.get('score') is not None else '-'} |" for it in rp["items"]) or "无"
    ef_rows = "\n".join(f"| {r['label']} | {r['count']} |  |  |" for r in card["effort_estimate"])
    ev_lines = "\n".join(
        f"- **{esc(e['element'])}**（影响度 {e.get('score', '')}）："
        + "、".join(f"{h['source_doc']}（{h['score']}）" for h in (e.get("hits") or []))
        for e in (card.get("evidence") or [])) or "暂无向量库补充证据（图谱依赖网络为主证据源）"
    risk_lines = "\n\n".join(
        f"> [!警告] **{r['title']}**：{r.get('desc', '')} → {r.get('advice', '')}"
        for r in ra.get("risks") or []) or "> [!注意] 未发现显著风险"
    unmapped = card.get("unmapped_rel_types") or {}
    if unmapped:
        risk_lines += ("\n\n> [!警告] **关系词表覆盖不足（影响可能被低估）**：以下关系类型未登录分类表，"
                       "本次分析中被判为「不传导」："
                       + "、".join(f"{k}×{v}" for k, v in unmapped.items())
                       + "。若这些关系实质承载影响，真实影响范围大于本报告读数，须人工确认或补登词表后重跑。")
    today = datetime.date.today().isoformat()

    sec = [
        {"heading": "报告信息", "body":
            f"| 文档编号 | 版本 | 日期 | 密级 | 编制 |\n| --- | --- | --- | --- | --- |\n"
            f"| CIA-{today.replace('-', '')}-{abs(hash(src_name)) % 900 + 100} | V2.0 | {today} | 内部 | AI 建模助手 |"},
        {"heading": "摘要", "body":
            f"变更类型：{chg['type_label']}。本报告基于 release 已发布分支模型知识图谱"
            f"（CPM-lite：变更类型传播矩阵 + 全路径枚举 + 组合风险），对「{src_name}」的变更进行影响分析。"
            f"直接影响 {card['direct_count']} 个、间接 {card['indirect_count']} 个元素，"
            f"高影响 {lv['high']} 个，覆盖率 {ra['coverage']}%，共枚举 {card['path_count']} 条传播路径。"
            f"决策建议：{dec['recommendation']}。"},
        {"heading": "变更上下文", "body":
            f"> [!注意] 变更对象：{esc(src_name)}（{esc(src.get('entity_type', ''))}）\n>\n"
            f"> 变更类型：{chg['type_label']}\n> 变更内容：{esc(chg.get('desc', ''))}\n>\n"
            f"> 正式变更须经人工确认（BR-2 人在回路）。"},
        {"heading": "决策建议", "body":
            f"**⚖ {dec['recommendation']}**\n\n"
            + "\n".join(f"- 依据：{r}" for r in dec.get("reasons", []))
            + ("\n" + "\n".join(f"- 条件：{c}" for c in dec.get("conditions", []))
               if dec.get("conditions") else "")},
        {"heading": "直接影响分析", "body":
            f"| 元素 | 类型 | 组合风险 | 级别 |\n| --- | --- | --- | --- |\n{direct_rows}"},
        {"heading": "影响拓扑图谱", "graph": {
            "impact_nodes": card["impact_nodes"], "impact_edges": card["impact_edges"],
            "change_source": src, "impact_levels": lv, "depth": card["depth"],
            "direction": card["direction"], "risk_analysis": ra}},
        {"heading": "风险矩阵（CPM 组合风险）", "body":
            f"| 元素 | 类型 | 组合风险 | 深度 | 类型 |\n| --- | --- | --- | --- | --- |\n{matrix_rows}"},
        {"heading": "关键度画像（Eckert）", "body":
            f"| 画像 | 数量 |\n| --- | --- |\n| 吸收型 | {prof['absorber']} |\n"
            f"| 传递型 | {prof['carrier']} |\n| 放大型 | {prof['multiplier']} |\n\n"
            f"变更放大器（Multiplier）：{mults}"},
        {"heading": "重测与工作量", "body":
            f"**需重测验证活动（{rp['total']} 项）**\n\n"
            f"| 验证活动 | 类型 | 受影响原因 | 组合风险 |\n| --- | --- | --- | --- |\n{rt_rows}\n\n"
            f"**工作量估算（人日人工填写）**\n\n| 任务项 | 涉及数量 | 工作量(人日) | 备注 |\n"
            f"| --- | --- | --- | --- |\n{ef_rows}"},
        {"heading": "混合溯源证据", "body": ev_lines},
        {"heading": "风险与建议", "body": risk_lines},
        {"heading": "结论", "body":
            f"变更影响范围共 {len(affected)} 个元素，需重测验证活动 {rp['total']} 项；"
            f"建议按「{dec['recommendation']}」推进"
            + ("，先完成条件项再提交 CCB。" if dec.get("conditions") else "。")},
    ]
    return sec


def render_md(sections):
    return "\n\n".join(f"## {s['heading']}\n\n{s['body']}"
                       for s in sections if "graph" not in s)


def ensure_conversation(conn):
    row = conn.execute(
        "SELECT id FROM conversations WHERE title=? AND COALESCE(user_id,0)=? "
        "ORDER BY id DESC LIMIT 1", (CONV_TITLE, OWNER_ID)).fetchone()
    if row:
        return row[0], False
    cur = conn.execute(
        "INSERT INTO conversations (title, intent, status, user_id, project_id) "
        "VALUES (?,?,?,?,?)", (CONV_TITLE, "impact", "active", OWNER_ID, ""))
    return cur.lastrowid, True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--db", default=DB)
    a = ap.parse_args()
    dry = not a.apply
    print(f"{'DRY-RUN' if dry else 'APPLY'}  db={a.db}")

    conn = sqlite3.connect(a.db, timeout=30)
    conn.row_factory = sqlite3.Row
    from repositories.artifact_repo import ArtifactRepo
    from repositories.impact_repo import ImpactRepo
    art, imp = ArtifactRepo(conn), ImpactRepo(conn)

    if dry:
        conv_id = conn.execute(
            "SELECT id FROM conversations WHERE title=? AND COALESCE(user_id,0)=? LIMIT 1",
            (CONV_TITLE, OWNER_ID)).fetchone()
        conv_id = conv_id[0] if conv_id else 0
        print(f"会话：{'复用 #%d' % conv_id if conv_id else '将新建「%s」' % CONV_TITLE}")
    else:
        conv_id, created = ensure_conversation(conn)
        print(f"会话：{'新建' if created else '复用'} #{conv_id}「{CONV_TITLE}」")

    results = []
    for name, ctype, desc in CASES:
        card, b = build_card(conn, name, ctype, desc)
        if not card:
            print(f"  ✗ {name}: 基线解析失败 {b.get('code')} {b.get('reason', '')[:40]}")
            results.append((name, None))
            continue
        sections = render_sections(card)
        md = render_md(sections)
        title = f"变更影响分析报告 · {name}（{card['change']['type_label']}）"
        meta = {"report_type": "impact", "sections": sections,
                "summary": sections[1]["body"],
                "graph": next(s["graph"] for s in sections if "graph" in s),
                "change_source": name, "change_type": ctype,
                "baseline_branch": "release"}
        summary = (f"{len(card['impact_nodes'])} 节点 / {len(card['impact_edges'])} 边；"
                   f"直接 {card['direct_count']} / 间接 {card['indirect_count']}；"
                   f"决策 {card['decisions']['recommendation']}")
        print(f"  · {title}  [{summary}]  md={len(md)} 字")

        if dry:
            exists = conv_id and art.exists(conv_id, 0, "report", title)
            print(f"      → {'已存在（将跳过）' if exists else '将写入 artifacts + impact_analyses'}")
            results.append((name, {"dry": True}))
            continue

        if art.exists(conv_id, 0, "report", title):
            aid = conn.execute(
                "SELECT id FROM artifacts WHERE conversation_id=? AND message_id=0 AND kind='report' "
                "AND title=?", (conv_id, title)).fetchone()[0]
            print(f"      → 产物已存在 #{aid}（跳过）")
        else:
            aid = art.create_artifact(
                conv_id, 0, "report", title, "markdown", md, meta,
                source="conversation", created_by="AI 建模助手")
            print(f"      → 产物 #{aid} 已写入")
        # 分析记录（FR-CIA-3 可追溯）+ 回写 report_id
        an_id = imp.create_analysis(
            title=title, change_source=name,
            params={"depth": 3, "direction": "both", "change_type": ctype,
                    "change_desc": desc, "baseline_branch": "release"},
            result=card, status="ok", conversation_id=conv_id,
            created_by="AI 建模助手")
        imp.bind_report(an_id, aid)
        print(f"      → 分析记录 #{an_id}（report_id 已回链 {aid}）")
        results.append((name, {"artifact": aid, "analysis": an_id}))

    if not dry:
        conn.commit()
    print("\n汇总：", json.dumps(
        [{"变更源": n, "结果": r} for n, r in results], ensure_ascii=False, indent=1))
    print(f"会话 id = {conv_id}")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
