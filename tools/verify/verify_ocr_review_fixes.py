# -*- coding: utf-8 -*-
"""ocr 审查修复的回归门禁（2026-11-29）。

覆盖本次修复中**可在无浏览器环境下确定性验证**的后端契约：
  B1  #11  GET /api/memory/notes 不再被 /api/memory/{mid} 抢走（200，非 422）
  B2  #14  /api/memory/list 的每行都带 verify_state（原来缺列 ⇒ 前端恒显示「无法验证」）
  B3  #12/#17 scope_type=__global__ 只返回空作用域，不再退化成「全部」
  B4  #10  批量改成 scope_type=user 但无 scope_id ⇒ 400，且该行不被写坏
  B5  #7   forgotton 传非数字 ⇒ 400（不是 500）
  B6  #16  批量删除端点一次删完；只删选中项，未选中的不动
  B7  #4   _is_hard_unsure 与 _should_confirm_intent 同口径（两个入口都断言）
  B8  #5   /api/upload/capabilities 在视觉通道可用时不再探测 OCR（ocr_available=None）

用法：.venv/Scripts/python.exe tools/verify/verify_ocr_review_fixes.py
"""
import os
import sys

from _tmpdir import mkdtemp

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_TMP = mkdtemp(prefix="verify_ocr_fixes_")
os.environ["MBSE_DB_PATH"] = os.path.join(_TMP, "t.db")
# 配置也要隔离：`core.config._CONFIG` 会合并系统级 config.json，
# 否则本机把 vision.enabled 打开后，B8b 的打桩会被真实配置干扰。
os.environ["MBSE_CONFIG_PATH"] = os.path.join(_TMP, "config.json")
os.environ["MBSE_LLM_FORCE_MOCK"] = "1"
sys.path.insert(0, ROOT)
os.chdir(ROOT)

import sqlite3  # noqa: E402

PASS, FAIL = [], []


def chk(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  PASS %s" % name) if cond else ("  FAIL %s  <- %s" % (name, detail)),
          flush=True)


def db():
    c = sqlite3.connect(os.environ["MBSE_DB_PATH"], timeout=30)
    c.row_factory = sqlite3.Row
    return c


from database import init_db  # noqa: E402

print("== 0 临时库 + 造数 ==", flush=True)
init_db()
c = db()
rows = [
    ("probe", "global-记忆", "", ""),
    ("probe", "project-记忆", "project", ""),
    ("probe", "user-记忆", "user", "probe"),
]
ids = {}
for agent, content, st, sid in rows:
    cur = c.execute(
        "INSERT INTO agent_memory (agent_id,mem_type,content,source,tier,activation,"
        "forgotten,scope_type,scope_id,verify_state,embedding) "
        "VALUES (?,?,?,?,?,?,0,?,?,?,?)",
        (agent, "fact", content, "agent", "recall", 1.0, st, sid, "verified", "[]"))
    ids[content] = cur.lastrowid
c.commit()
c.close()

from fastapi.testclient import TestClient  # noqa: E402
import main as app_main  # noqa: E402

client = TestClient(app_main.app)

print("\n[1] 路由与列表字段", flush=True)
r = client.get("/api/memory/notes?limit=5")
chk("B1 notes 接口可达（非 422）", r.status_code == 200,
    "status=%s body=%s" % (r.status_code, r.text[:200]))
chk("B1b notes 返回 items 键", r.status_code == 200 and "items" in (r.json() or {}),
    str(r.text[:200]))

r = client.get("/api/memory/list?limit=50")
j = r.json() if r.status_code == 200 else {}
items = j.get("items") or []
chk("B2 列表返回 200", r.status_code == 200, str(r.text[:200]))
chk("B2a 每行都带 verify_state", bool(items) and all("verify_state" in x for x in items),
    "缺列行数=%d" % sum(1 for x in items if "verify_state" not in x))
_vs = {x["content"]: x.get("verify_state") for x in items if x["content"].endswith("记忆")}
chk("B2b verify_state 值真实透出", _vs.get("global-记忆") == "verified", str(_vs))

print("\n[2] 作用域筛选与批量编辑守卫", flush=True)
r = client.get("/api/memory/list?scope_type=__global__&limit=50")
g = (r.json().get("items") or []) if r.status_code == 200 else []
chk("B3 全局筛选只返回空作用域",
    bool(g) and all((x.get("scope_type") or "") == "" for x in g),
    "scope_types=%s" % sorted({x.get("scope_type") for x in g}))
chk("B3b 全局筛选不再等同于「全部」",
    len(g) < len(items) and not any(x["content"] in ("project-记忆", "user-记忆") for x in g),
    "global=%d all=%d" % (len(g), len(items)))

gid = ids["global-记忆"]
r = client.put("/api/memory/batch",
               json={"ids": [gid], "updates": {"scope_type": "user"}})
chk("B4 用户级缺 scope_id ⇒ 400", r.status_code == 400, "status=%s %s" % (r.status_code, r.text[:160]))
c = db()
row = c.execute("SELECT scope_type, scope_id FROM agent_memory WHERE id=?", (gid,)).fetchone()
c.close()
chk("B4b 该行未被写坏（作用域保持原值）",
    (row["scope_type"] or "") != "user", "scope=%r/%r" % (row["scope_type"], row["scope_id"]))

r = client.put("/api/memory/batch",
               json={"ids": [gid], "updates": {"forgotten": "abc"}})
chk("B5 forgotten 非数字 ⇒ 400（非 500）", r.status_code == 400,
    "status=%s %s" % (r.status_code, r.text[:160]))

print("\n[3] 批量删除", flush=True)
c = db()
del_ids = []
for i in range(3):
    cur = c.execute(
        "INSERT INTO agent_memory (agent_id,mem_type,content,source,tier,activation,forgotten) "
        "VALUES ('probe','fact','待删-%d','agent','recall',1.0,0)" % i)
    del_ids.append(cur.lastrowid)
keep = c.execute(
    "INSERT INTO agent_memory (agent_id,mem_type,content,source,tier,activation,forgotten) "
    "VALUES ('probe','fact','保留项','agent','recall',1.0,0)").lastrowid
c.commit()
c.close()
r = client.post("/api/memory/batch/delete", json={"ids": del_ids})
res = r.json() if r.status_code == 200 else {}
chk("B6 批量删除返回成功", r.status_code == 200 and res.get("deleted") == 3,
    "status=%s %s" % (r.status_code, r.text[:160]))
c = db()
left = c.execute("SELECT COUNT(*) FROM agent_memory WHERE id IN (%s)" %
                 ",".join("?" * len(del_ids)), del_ids).fetchone()[0]
kept = c.execute("SELECT COUNT(*) FROM agent_memory WHERE id=?", (keep,)).fetchone()[0]
c.close()
chk("B6a 选中项已删、未选中项保留", left == 0 and kept == 1, "left=%d kept=%d" % (left, kept))

print("\n[4] 意图确认判据同口径", flush=True)
from agent.pipeline_parts.session import SessionMixin  # noqa: E402

hard = [{"route": x} for x in ("llm_weak", "fused_conflict", "semantic_weak", "llm_conflict")]
hard.append({"route": "llm", "confidence": 0.5})
soft = [{"route": "llm", "confidence": 0.95}, {"route": "fused", "confidence": 0.9},
        {"route": "chat", "confidence": 0}]
chk("B7 四类硬信号 + 低置信 llm 判为必须确认",
    all(SessionMixin._is_hard_unsure(None, m) for m in hard),
    str([SessionMixin._is_hard_unsure(None, m) for m in hard]))
chk("B7b 高置信/互证/无信号不算硬信号",
    not any(SessionMixin._is_hard_unsure(None, m) for m in soft),
    str([SessionMixin._is_hard_unsure(None, m) for m in soft]))


class _Dummy(SessionMixin):
    """只为调用 `_should_confirm_intent` 提供两个类属性（它只用这两个 + 配置开关）。"""
    CLARIFY_RESUME_MARK = "【澄清补充】"
    _REQUEST_HINTS = ("怎么", "如何", "帮我")


_d = object.__new__(_Dummy)   # 绕开 __init__（本测试只调纯判定方法）
chk("B7c _should_confirm_intent 对硬信号返回 True",
    _d._should_confirm_intent("随便说点什么", {"route": "llm_weak"}) is True
    and _d._should_confirm_intent("随便说点什么", {"route": "fused_conflict"}) is True,
    "llm_weak/fused_conflict 未返回 True")
chk("B7d _should_confirm_intent 对高置信互证返回 False",
    _d._should_confirm_intent("把登录接口加上限流", {"route": "fused", "confidence": 0.95}) is False,
    "高置信互证被误判为需确认")

print("\n[5] 上传能力探测顺序", flush=True)
r = client.get("/api/upload/capabilities")
caps = r.json() if r.status_code == 200 else {}
chk("B8 能力接口可用", r.status_code == 200 and "image_mode" in caps,
    "status=%s %s" % (r.status_code, r.text[:160]))
if caps.get("image_mode") == "vision":
    chk("B8a 视觉通道可用时未探测 OCR（ocr_available=None）",
        caps.get("ocr_available") is None, "ocr_available=%r" % caps.get("ocr_available"))
else:
    chk("B8a 非视觉通道下 ocr_available 为布尔（探测已执行）",
        isinstance(caps.get("ocr_available"), bool), "ocr_available=%r" % caps.get("ocr_available"))

# B8b 直接打纯函数：视觉通道可用时必须**完全不去碰** OCR 引擎（打桩：一碰就抛）。
from unittest.mock import patch  # noqa: E402
import routers.conversations as _conv  # noqa: E402

try:
    with patch("core.config.as_bool", side_effect=lambda sec, key, d=None: True), \
         patch("llm.resolve_provider_cfg", return_value={"name": "vision-probe"}), \
         patch("llm.provider_supports_vision", return_value=True), \
         patch("knowledge_pipeline.ocr.available",
               side_effect=AssertionError("视觉通道可用时不应探测 OCR 引擎")):
        _c = _conv.upload_capabilities()
    chk("B8b 视觉可用 ⇒ 不探测 OCR 且 ocr_available=None",
        _c.get("image_mode") == "vision" and _c.get("ocr_available") is None,
        "mode=%r ocr=%r" % (_c.get("image_mode"), _c.get("ocr_available")))
except AssertionError as _e:
    chk("B8b 视觉可用 ⇒ 不探测 OCR 且 ocr_available=None", False, str(_e))

print("\n[6] 全仓抽样 scan 命中的 4 条 high（2026-11-29 第二轮）", flush=True)
# 这一节的价值在**判据方向**：四条都是"坏路径被正常路径的外形盖住"——
#   缺列 → 探测失败 → 静默不拦写；写失败 → 返回 None → 与 skipped 同形；
#   重复取代 → UPDATE 成功 → 双时态被悄悄拉长；配置笔误 → 抛异常 → 整篇解析失败。
# 所以每条都要断言"**修复前那个具体症状**不再出现"，而不是只断言"函数能跑通"。
import json as _json  # noqa: E402
from services.memory_service import MemoryService  # noqa: E402

# C1 老库（无 tier 列）下近重复闸仍然生效
_m1 = sqlite3.connect(":memory:")
_m1.row_factory = sqlite3.Row
_m1.execute("CREATE TABLE agent_memory (id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " agent_id TEXT, mem_type TEXT, content TEXT, embedding TEXT,"
            " embed_version TEXT, source TEXT, activation REAL, forgotten INTEGER DEFAULT 0,"
            " mem_topic TEXT, scope_type TEXT, scope_id TEXT)")
_vec = [1.0, 0.0, 0.0]
_old_id = _m1.execute(
    "INSERT INTO agent_memory (agent_id,mem_type,content,embedding,embed_version,mem_topic,forgotten)"
    " VALUES ('a1','fact','电池用液冷',?,'v1','topicA',0)",
    (_json.dumps(_vec),)).lastrowid
_m1.commit()
_dup = MemoryService.near_duplicate(_m1, "a1", "topicA", _vec, "v1", 0.95)
chk("C1 无 tier 列的老库仍能命中去重（原来被 no such column 吞成不拦写）",
    bool(_dup) and int(_dup.get("id") or 0) == int(_old_id),
    "near_duplicate 返回 %r（应为命中 id=%s）" % (_dup, _old_id))
chk("C1b 缺 tier 列时 tier 占位为空串（调用方据此判'不分层'，不误判为 archival）",
    str(_dup.get("tier") or "") == "", "tier=%r" % _dup.get("tier"))
_m1.close()

# C1c 受控 A/B：同一行「已取代 / 未取代」只改一个字段，去重命中必须随之翻转。
# 这一条防的是"把新写入合并到已作废的旧条上"（方向性错误，且从结果上看不出异常）。
_m2 = sqlite3.connect(":memory:")
_m2.row_factory = sqlite3.Row
_m2.execute("CREATE TABLE agent_memory (id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " agent_id TEXT, mem_type TEXT, content TEXT, embedding TEXT,"
            " embed_version TEXT, source TEXT, activation REAL, forgotten INTEGER DEFAULT 0,"
            " mem_topic TEXT, tier TEXT, superseded_by INTEGER DEFAULT 0)")
_rid = _m2.execute(
    "INSERT INTO agent_memory (agent_id,mem_type,content,embedding,embed_version,mem_topic,"
    " tier,superseded_by,forgotten) VALUES ('a1','fact','旧口径',?,'v1','topicA','recall',0,0)",
    (_json.dumps(_vec),)).lastrowid
_m2.commit()
_hit_live = MemoryService.near_duplicate(_m2, "a1", "topicA", _vec, "v1", 0.95)
_m2.execute("UPDATE agent_memory SET superseded_by=999 WHERE id=?", (_rid,))
_m2.commit()
_hit_dead = MemoryService.near_duplicate(_m2, "a1", "topicA", _vec, "v1", 0.95)
_m2.close()
chk("C1c 未取代行照常命中（正对照，证明翻转不是判据空转）",
    bool(_hit_live) and int(_hit_live.get("id") or 0) == int(_rid), "hit=%r" % (_hit_live,))
chk("C1d 同一行标为已取代后不再命中（不把新写入合并到作废的旧条上）",
    not _hit_dead, "hit=%r（应为空）" % (_hit_dead,))


# C2 deposit 写失败必须留痕，不能伪装成 skipped
class _BoomConn:
    """只让 **INSERT agent_memory** 失败（模拟锁库/缺列），其余查询照常委派。"""
    def __init__(self, real):
        self._real = real

    def execute(self, sql, params=()):
        if "INSERT INTO agent_memory" in sql:
            raise sqlite3.OperationalError("database is locked")
        return self._real.execute(sql, params)

    def __getattr__(self, k):
        return getattr(self._real, k)


_c2 = db()
_info2 = {}
_r2 = MemoryService.deposit(_BoomConn(_c2), "probe-agent", "这条会因为锁库写不进去", "fact",
                            source="gate", info=_info2)
_c2.close()
chk("C2 写失败返回 None 但 action=failed（不再与 skipped/空内容同形）",
    _r2 is None and _info2.get("action") == "failed",
    "ret=%r info=%r" % (_r2, _info2))


# C3 重复取代必须幂等（valid_to 不被反复前移、追溯链不被覆盖）
_c3 = sqlite3.connect(":memory:")
_c3.row_factory = sqlite3.Row
_c3.execute("CREATE TABLE agent_memory (id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT,"
            " forgotten INTEGER DEFAULT 0, superseded_by INTEGER, superseded_at TEXT,"
            " valid_from TEXT, valid_to TEXT)")
_c3.execute("INSERT INTO agent_memory (content) VALUES ('旧口径')")
_c3.commit()
_oid = 1
_ok1 = MemoryService.mark_superseded(_c3, _oid, 101)
_row1 = _c3.execute("SELECT superseded_by, valid_to FROM agent_memory WHERE id=?", (_oid,)).fetchone()
_ok2 = MemoryService.mark_superseded(_c3, _oid, 202)
_row2 = _c3.execute("SELECT superseded_by, valid_to FROM agent_memory WHERE id=?", (_oid,)).fetchone()
chk("C3 首次取代成功且写下 valid_to（双时态闭区间生效）",
    _ok1 is True and _row1["superseded_by"] == 101 and _row1["valid_to"],
    "ok=%r row=%r" % (_ok1, dict(_row1) if _row1 else None))
chk("C3b 二次取代被拒（rowcount=0 ⇒ False），取代链不被后来者覆盖",
    _ok2 is False and _row2["superseded_by"] == 101,
    "ok2=%r superseded_by=%r" % (_ok2, _row2["superseded_by"] if _row2 else None))
chk("C3c 二次取代没把 valid_to 前移（原样未动）",
    _row2["valid_to"] == _row1["valid_to"],
    "before=%r after=%r" % (_row1["valid_to"], _row2["valid_to"]))
_c3.close()


# C4 OCR 渲染参数非法不得抛给调用方（契约：任何失败 → 空结果 + 留痕）
import knowledge_pipeline.ocr as _ocr  # noqa: E402


def _ocr_call(page_indices, scale):
    try:
        got, el = _ocr.recognize_pdf_pages_scored(b"%PDF-1.4\n%stub\n", page_indices, scale)
        return got, el, None
    except Exception as e:  # noqa: BLE001
        return None, None, e


for _name, _pi, _sc in (("C4a", [0], "2x"), ("C4b", [0], 0), ("C4c", ["not-a-page"], None)):
    _g, _e, _err = _ocr_call(_pi, _sc)
    chk("%s 非法参数(%r) 不抛异常，返回空结果" % (_name, _sc if _sc is not None else _pi),
        _err is None and _g == {} and _e == 0.0,
        "err=%s got=%r" % (_err, _g))
# C4d 正对照：合法参数 + 垃圾字节 ⇒ 仍是"打开失败 → 空结果"，证明上面的拦截没顺手吃掉正常路径
# ⚠️ 这里**不断言 elapsed==0.0**：正常路径会真的打开文档（失败也要几毫秒），
#   写死 0.0 是把"夹具的时间精度"当成契约（本仓记过的"判据耦合非契约细节"）。
_g, _e, _err = _ocr_call([0], 2.0)
chk("C4d 合法参数下坏字节仍走既有降级（空结果，非异常）",
    _err is None and _g == {} and isinstance(_e, float) and _e >= 0.0,
    "err=%s got=%r elapsed=%r" % (_err, _g, _e))

print("\n[7] 定向 scan 第二批命中的 6 条 high（2026-11-29）", flush=True)
# 这一节的共同特征：**判据藏在长流程里，除了读代码没法验证**。
# 所以每条都要么抽成纯函数后直接喂数据（D1/D2），要么用"同一输入只改一个变量"的受控对照（D4/D5/D6）。

# D1/D2 文档解析的页数预算：cap 是"页数"不是"页号"
from knowledge_pipeline.extract import ocr_page_budget  # noqa: E402

_todo, _drop = ocr_page_budget([5, 50, 100], {}, 2)
chk("D1 稀疏页号都 ≥ cap 时仍要 OCR（原实现按页号过滤 ⇒ 一页不跑却报'解析成功'）",
    _todo == [5, 50] and _drop == [100], "todo=%r dropped=%r" % (_todo, _drop))
_todo, _drop = ocr_page_budget([0, 1, 2, 3], {2: "已识别"}, 2)
chk("D2 续跑页占预算，且未被计入'丢弃'（按待办队列算，不按位置猜）",
    _todo == [0] and _drop == [1, 3], "todo=%r dropped=%r" % (_todo, _drop))
_todo, _drop = ocr_page_budget([0, 5, 9], {}, 0)
chk("D2b cap=0 表示不限（不得把页全判成丢弃）",
    _todo == [0, 5, 9] and _drop == [], "todo=%r dropped=%r" % (_todo, _drop))


# D3 degrade.note 的第一纪律是"绝不抛"：连 level 的 __str__/__bool__ 抛了也不能冒出去
import core.degrade as _dg  # noqa: E402


class _BadLevel:
    def __str__(self):
        raise RuntimeError("boom-str")

    def __bool__(self):
        raise RuntimeError("boom-bool")


try:
    _lv = _dg.normalize_level(_BadLevel())
    _err3 = None
except Exception as _e:  # noqa: BLE001
    _lv, _err3 = None, _e
chk("D3 非法 level 对象（__str__/__bool__ 都抛）不冒泡，落 degraded",
    _err3 is None and _lv == _dg.DEGRADED, "lv=%r err=%r" % (_lv, _err3))


# D4 采集器只补发"已交付但被合并更新"的那一条，不连带重发邻居
def _ev(where, cnt=1):
    return _dg.DegradeEvent(where=where, level=_dg.DEGRADED, error="x", impact="y", count=cnt)


_col = _dg.Collector()
for _w in ("A", "B", "C"):
    _col.add(_ev(_w))
_first = _col.drain()
_col.add(_ev("A"))          # A 被合并更新（已交付过）
_second = _col.drain()
chk("D4 首次 drain 交付 3 条", len(_first) == 3, "got=%d" % len(_first))
chk("D4b 更新后只补发 A（原来游标回退会把 B、C 重复投递）",
    [e["where"] for e in _second] == ["A"] and _second[0]["count"] == 2,
    "second=%r" % ([e["where"] for e in _second],))
chk("D4c 补发后不再 pending（pending 必须把待补发的计入）",
    _col.pending() == 0, "pending=%r" % _col.pending())


# D5 内存向量缓存必须带 epoch：别人 bump 之后不能继续用旧矩阵
import adapters.vector_index as _vi  # noqa: E402

if _vi._HAS_NUMPY:
    _ci = _vi.ChunkVectorIndex
    _ci._MATRICES.clear()
    _ci._STATS.pop("stale_mem", None)
    _ci._MATRICES[("v-test", 3)] = {"m": None, "ids": [1], "epoch": "EPOCH-OLD"}
    _orig_read = _vi._read_epoch
    _vi._read_epoch = lambda: "EPOCH-NEW"          # 模拟"另一个进程 bump 过"
    try:
        _keep = None
        try:
            _keep = _ci._ensure_group(db(), "v-test", 3)
        except Exception:                          # 重建需要 document_chunks，临时库有该表
            _keep = "raised"
    finally:
        _vi._read_epoch = _orig_read
        _ci._MATRICES.clear()
    chk("D5 epoch 变化时旧内存项被丢弃（原来 key 命中就直接 return True ⇒ 永远用旧向量）",
        _ci._STATS.get("stale_mem") == 1, "stale_mem=%r keep=%r" % (_ci._STATS.get("stale_mem"), _keep))
else:
    _src_vi = open(os.path.join(ROOT, "adapters", "vector_index.py"), encoding="utf-8").read()
    chk("D5 epoch 写入缓存项（无 numpy 环境退化为源码接线断言）",
        '"epoch": _ep2' in _src_vi and '"epoch": _ep' in _src_vi, "未找到 epoch 写入点")


# D6 规则降级的"经验类"候选不得进 agent_memory（2026-09-29 的修复曾被 2026-10-23 的文案打穿）
from services.knowledge_reflow import reflow_from_text  # noqa: E402

_c6 = db()
_before_am = _c6.execute("SELECT COUNT(*) FROM agent_memory WHERE source='reflow'").fetchone()[0]
_before_pm = _c6.execute("SELECT COUNT(*) FROM project_memories").fetchone()[0]
_r6 = reflow_from_text(_c6, "电池热失控是主要风险，必须在包内布置隔热层。"
                            "冷却板流道设计经验：并联支路流量偏差应控制在5%以内。",
                       source="gate", project_id="P-gate")
_after_am = _c6.execute("SELECT COUNT(*) FROM agent_memory WHERE source='reflow'").fetchone()[0]
_after_pm = _c6.execute("SELECT COUNT(*) FROM project_memories").fetchone()[0]
_c6.close()
chk("D6 有候选（前置成立：不是'什么都没提炼出来'导致的 0 写入）",
    int(_r6.get("candidates") or 0) > 0 and bool(_r6.get("degraded")),
    "result=%r" % (_r6,))
chk("D6b 规则降级候选没进 agent_memory（原来 note 文案加长后判据恒 False）",
    _after_am == _before_am, "before=%d after=%d" % (_before_am, _after_am))
chk("D6c 正对照：项目记忆照常写入（证明不是整条链路被关掉）",
    _after_pm > _before_pm, "before=%d after=%d" % (_before_pm, _after_pm))


# D7 技能统计：读一行就必须写同一行（同名技能不得互相覆盖）
_src_mem = open(os.path.join(ROOT, "agent", "pipeline_parts", "memory.py"), encoding="utf-8").read()
_i0 = _src_mem.find("SELECT id, use_stats, feedback_notes FROM skills")
_i1 = _src_mem.find("except Exception as _one", _i0) if _i0 >= 0 else -1
_seg = _src_mem[_i0:_i1] if (_i0 >= 0 and _i1 > _i0) else ""
# 只看 **UPDATE** 片段：读侧的 `WHERE name=?` 是正当的（按名字找技能），要防的是**写**按名字广播。
_upd = []
_pos = _seg.find("UPDATE skills")
while _pos >= 0:
    _upd.append(_seg[_pos:_pos + 220])
    _pos = _seg.find("UPDATE skills", _pos + 1)
chk("D7 技能统计的 UPDATE 按 id 落行（原来 `WHERE name=?` 命中所有同名行 ⇒ 统计互相覆盖）",
    len(_upd) == 2 and all("WHERE id=?" in u and "WHERE name=?" not in u for u in _upd),
    "UPDATE 片段数=%d，按名字写的=%d" % (len(_upd), sum(1 for u in _upd if "WHERE name=?" in u)))

print("\n=== %d PASS / %d FAIL ===" % (len(PASS), len(FAIL)), flush=True)
sys.exit(1 if FAIL else 0)
