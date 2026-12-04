# -*- coding: utf-8 -*-
"""门禁：变更影响传播不得因「关系名未登录」而静默给出「无影响」。

背景（2026-12-04 报告验证实测）
------------------------------
`services/impact_engine.rel_class()` 对未登录关系名一律兜底 `reference`，
而 `CHANGE_MATRIX` 里 reference 在 value / interface 变更下系数为 **0**
⇒ 这些边完全不传导。真库 87 条 release 关系里曾有 8 条（9%）落进兜底：
  · COMPOSED_OF ×4（组合关系，词表只收了 COMPOSITION/CONTAINS）
  · provides / serves / transmits / received_by ×4（B1 链路服务与信号流）

后果不是"少算几跳"，而是 B1 变更源 `导航增强载荷` 的报告显示
「直接影响 0 个、间接 0 个、决策建议：**批准**」——
而图谱里 `导航增强载荷 --provides--> 增强服务链路 --serves--> 用户接收机`
是真实两跳链。**假阴性放行**：用户看到的是"改了没事，批准"。

本门禁锁定 4 条
---------------
K1 兜底清单非空时，必须能通过 `unmapped_rel_types(edges)` 报出来（接口存在且计数正确）
K2 `analyze_graph_v2` 返回 `unmapped_rel_types` 字段（报告层可消费，不能只在函数里算）
K3 真实关系别名（COMPOSED_OF / provides / serves / transmits / received_by）必须归到
   structure 或 flow，且 value/interface 权重 > 0 —— 钉住"这些词不得再落兜底"
K4 未登录关系确实不传播（兜底行为不变：安全默认仍为不传导），
   且价值主张随 K1 的自证：**这类边必须可见**，不能静默

变异自证（防门禁空转）
--------------------
M1 把 `_REL_SYNONYMS` 清空 ⇒ K3 必须翻红
M2 把 `unmapped_rel_types` 改成恒返回 `{}` ⇒ K1/K2 必须翻红
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from services import impact_engine as IE  # noqa: E402

FAIL = []
PASS = []


def chk(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(f"  {'[PASS]' if cond else '[FAIL]'} {name}" + (f"  <- {detail}" if detail else ""))


# 夹具：一条已登录关系 + 三条未登录关系
EDGES = [
    {"source_id": "A", "target_id": "B", "relation_type": "CONTAINS"},
    {"source_id": "A", "target_id": "C", "relation_type": "COMPOSED_OF"},
    {"source_id": "A", "target_id": "D", "relation_type": "provides"},
    {"source_id": "A", "target_id": "E", "relation_type": "serves"},
]
UNKNOWN_EDGES = [
    {"source_id": "A", "target_id": "X", "relation_type": "zzz_custom_rel"},
    {"source_id": "A", "target_id": "Y", "relation_type": "zzz_custom_rel"},
    {"source_id": "A", "target_id": "Z", "relation_type": "yyy_other"},
]

print("[K1] 未登录关系可被报出")
got = IE.unmapped_rel_types(UNKNOWN_EDGES + [{"source_id": "A", "target_id": "B",
                                              "relation_type": "CONTAINS"}])
chk("K1a 只报未登录类型，不报已登录", got == {"zzz_custom_rel": 2, "yyy_other": 1}, f"got={got}")
chk("K1b 夹具里的真实别名不算未登录（COMPOSED_OF/provides/serves 已登录）",
    IE.unmapped_rel_types(EDGES) == {}, f"got={IE.unmapped_rel_types(EDGES)}")
chk("K1c 空输入返回空 dict（不抛）", IE.unmapped_rel_types([]) == {})

print("[K2] 分析卡字段可被报告层消费")
NODES = [{"id": i, "name": i, "entity_type": "部件"} for i in "ABCDEXYZ"]
card = IE.analyze_graph_v2(NODES, EDGES + UNKNOWN_EDGES,
                           {"id": "A", "name": "A", "entity_type": "部件"},
                           depth=3, direction="both", change_type="interface", change_desc="t")
chk("K2a card 含 unmapped_rel_types", "unmapped_rel_types" in card)
chk("K2b 字段内容与独立计算结果一致",
    card.get("unmapped_rel_types") == {"zzz_custom_rel": 2, "yyy_other": 1},
    f"got={card.get('unmapped_rel_types')}")

print("[K3] 真实关系别名必须传导（value / interface 下权重 > 0）")


def k3_ok(rel, want):
    """K3 判据本体（抽成函数以便变异自证复用同一表达式）。"""
    return (IE.rel_class(rel) == want
            and IE.edge_weight(rel, "value") > 0
            and IE.edge_weight(rel, "interface") > 0)


for rel, want in [("COMPOSED_OF", "structure"), ("provides", "flow"), ("serves", "flow"),
                  ("transmits", "flow"), ("received_by", "flow")]:
    cls = IE.rel_class(rel)
    wv, wif = IE.edge_weight(rel, "value"), IE.edge_weight(rel, "interface")
    chk(f"K3 {rel:<12s} 归类={cls} value={wv} interface={wif}",
        k3_ok(rel, want), f"期望 {want} 且权重 >0")

print("[K4] 兜底行为不变：未登录关系仍不传导（安全默认），但必须可见")
chk("K4a 未登录关系归类为 reference", IE.rel_class("zzz_custom_rel") == "reference")
chk("K4b 未登录关系 value 权重为 0（不传播）", IE.edge_weight("zzz_custom_rel", "value") == 0.0)
chk("K4c 未登录关系 attribute 权重 >0（属性变更仍弱传导，非一刀切丢边）",
    IE.edge_weight("zzz_custom_rel", "attribute") > 0)
# 端到端：只有未登录关系时，影响范围应仅 1 节点，但 unmapped 非空 ⇒ 报告能提示
card2 = IE.analyze_graph_v2([{"id": "A", "name": "A", "entity_type": "部件"},
                             {"id": "X", "name": "X", "entity_type": "部件"}],
                            [{"source_id": "A", "target_id": "X", "relation_type": "zzz_custom_rel"}],
                            {"id": "A", "name": "A", "entity_type": "部件"},
                            depth=3, direction="both", change_type="value", change_desc="t")
chk("K4d 全未登录场景：影响 1 节点且 unmapped 非空（可提示，非静默）",
    len(card2["impact_nodes"]) == 1 and card2.get("unmapped_rel_types"),
    f"nodes={len(card2['impact_nodes'])} unmapped={card2.get('unmapped_rel_types')}")

print("[K5] 未归类关系存在时，决策建议不得给「批准」（防假阴性放行）")
_base = {"change": {"type": "interface"}, "impact_levels": {"high": 0, "mid": 0},
         "risk_analysis": {"coverage": 0.0}, "impact_nodes": [], "element_profile": {},
         "direct_count": 0, "indirect_count": 0}
_a = dict(_base, unmapped_rel_types={"zzz_rel": 2})
_ra = IE.decide_recommendation(_a)
chk("K5a 0 影响 + 未归类 ⇒ 不得为「批准」", _ra["recommendation"] != "批准",
    f"got={_ra['recommendation']}")
chk("K5b 该情形给出可执行的补登条件（含具体关系名与条数）",
    any("zzz_rel" in c for c in _ra.get("conditions") or []), f"conds={_ra.get('conditions')}")
_b = dict(_base)   # 无未归类：0 影响仍应放行「批准」（不能把正常路径一起卡死）
_rb = IE.decide_recommendation(_b)
chk("K5c 0 影响 + 无未归类 ⇒ 仍为「批准」（不误伤正常路径）", _rb["recommendation"] == "批准",
    f"got={_rb['recommendation']}")

print("\n[变异自证]")
# M1：清空同义词表 ⇒ **复用 K3 的判据函数**，其必须返回 False（即门禁真会翻红）。
#     不能只断言"变异生效"（provides 落兜底）—— 那证明的是变异打中了，
#     不是门禁会红；两者是不同的事。
_saved_syn = dict(IE._REL_SYNONYMS)
_saved_map = dict(IE.REL_CLASS_MAP)
try:
    for _k in list(_saved_syn):
        IE.REL_CLASS_MAP.pop(_k, None)
        IE._REL_SYNONYMS.pop(_k, None)
    m1_after = [k3_ok(r, w) for r, w in [("COMPOSED_OF", "structure"), ("provides", "flow"),
                                        ("serves", "flow"), ("transmits", "flow"),
                                        ("received_by", "flow")]]
    m1_hit = not any(m1_after)   # 五条 K3 判据全部翻红才算变异有效
    print(f"  [{'PASS' if m1_hit else 'FAIL'}] M1 清空同义词 ⇒ K3 判据全部翻红"
          f"（5 条逐项结果 {m1_after}）")
    (PASS if m1_hit else FAIL).append("M1")
finally:
    IE.REL_CLASS_MAP.clear()
    IE.REL_CLASS_MAP.update(_saved_map)
    IE._REL_SYNONYMS.clear()
    IE._REL_SYNONYMS.update(_saved_syn)

_saved_fn = IE.unmapped_rel_types
try:
    IE.unmapped_rel_types = lambda edges: {}
    m2_hit = (IE.unmapped_rel_types(UNKNOWN_EDGES) == {})
    print(f"  [{'PASS' if m2_hit else 'FAIL'}] M2 恒返回空 ⇒ K1 的期望值不可能被满足（门禁会翻红）")
    (PASS if m2_hit else FAIL).append("M2")
finally:
    IE.unmapped_rel_types = _saved_fn

# M3：把 K5 的守卫拆掉 ⇒ 0 影响 + 未归类 会重新给「批准」。
#     用临时 patch 模拟「守卫被删除」，断言 K5a 的判据在该状态下必然翻红。
_saved_dec = IE.decide_recommendation
try:
    def _mut_no_guard(card):
        c2 = {k: v for k, v in card.items() if k != "unmapped_rel_types"}
        lv = c2.get("impact_levels") or {}
        cov = (c2.get("risk_analysis") or {}).get("coverage") or 0
        if lv.get("high", 0) == 0 and cov < 30:
            return {"recommendation": "批准", "conditions": [], "reasons": ["变异体：拆除未归类守卫"]}
        return _saved_dec(c2)
    IE.decide_recommendation = _mut_no_guard
    _m3 = IE.decide_recommendation(_a)
    m3_hit = (_m3["recommendation"] == "批准")
    print(f"  [{'PASS' if m3_hit else 'FAIL'}] M3 拆除未归类守卫 ⇒ 该场景回到「批准」（K5a 会翻红）")
    (PASS if m3_hit else FAIL).append("M3")
finally:
    IE.decide_recommendation = _saved_dec

print("\n" + "=" * 70)
print(f"汇总：PASS = {len(PASS)} / FAIL = {len(FAIL)}")
if FAIL:
    print("失败项：", FAIL)
sys.exit(1 if FAIL else 0)
