# -*- coding: utf-8 -*-
"""verify_services_high11 —— services 定向扫描 high 第十一批（B 组 7 条）。

## 共性
A 组是「说的和做的不一致」；B 组这批更阴：**失败方向反了**。
想收窄的放宽成了全库、想拦的连没问题的也一起丢、写进去的值
在语义上是另一个东西 —— 全部不报错，只在你事后对数据时才发现。

## 判据（7 条）
  A1  agent_archive：**agent 级**震荡读数不得当本变体 pass 证据
      （新变体只要该 agent 没震荡就白拿 pass）；震荡仍然算负向证据
  B1  detached_stream：注册表所有读写都在同一把可重入锁内（两线程真的互斥），
      且跨线程取消经 loop.call_soon_threadsafe 投递，不在别的线程直接 cancel
  C1  显式给了范围却解析出 0 片段 ⇒ resolve_scope 返回 ok:False + error
  C2  调用方 `_resolve_req_scope` 相应**抛错**，不退回 req_scope=None
      （退回 None = 下游当成"不限制" = 放宽到全库，方向反了）
  D1  skill_improve 草稿继承源技能的 skill_type / dependencies / allowed_tools
      （原实现硬编码 'prompt' + '[]' ⇒ 发布草稿删掉工具白名单与依赖）
  E1  register_skills / register_sysml_check_tools 的 frontmatter 只存 YAML 头，
      不把整份 SKILL.md（头+正文）塞进会注入给模型的列
  F1  vector2graph 混合批次只拦**未提交子集**，其余候选照常确认，
      且返回值可见 pending_review（不再整批丢弃）
  G1  skill_tools 空参时有 run() 调 run() 并打印；无 run() 才退回 runpy；
      有 run() 且带 __main__ 时不得二次执行模块级代码

## 变异自证（9 组）
  M1 去掉 oscillation 排除         → A1
  M2 换掉锁（无互斥）              → B1
  M3 直接 task.cancel()            → B1
  M4 去掉「0 片段即失败」          → C1
  M5 把 else 改成 elif False（退回 None）→ C2
  M6 草稿硬编码 prompt/[]          → D1
  M7 frontmatter 返回整份 SKILL.md → E1
  M8 混合批改回整体 return         → F1
  M9 空参一律 runpy                → G1

用法：./.venv/Scripts/python.exe -X utf8 tools/verify/verify_services_high11.py
"""
from __future__ import annotations

import os as _svos
import sys as _svsys

_svroot = _svos.path.dirname(_svos.path.abspath(__file__))
while _svroot and not _svos.path.isdir(_svos.path.join(_svroot, "tools")):
    _svroot = _svos.path.dirname(_svroot)
if _svroot and _svroot not in _svsys.path:
    _svsys.path.insert(0, _svroot)

import base64
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import types

PASS, FAIL = 0, 0


def check(name: str, cond, detail="") -> bool:
    global PASS, FAIL
    ok = bool(cond)
    if ok:
        PASS += 1
    else:
        FAIL += 1
    print("  [%s] %s%s" % ("OK  " if ok else "FAIL", name,
                           ("　— " + str(detail)) if (detail and not ok) else ""))
    return ok


def section(title: str) -> None:
    print("\n── %s " % title + "─" * max(0, 56 - len(title)))


def load_mod(rel: str, name: str, mutate=None, package: str = None):
    path = _svos.path.join(_svroot, rel)
    with open(path, encoding="utf-8") as f:
        src = f.read()
    if mutate:
        src = mutate(src)
    mod = types.ModuleType(name)
    mod.__file__ = path
    if package:
        # 包内模块有 `from .common import *`：必须给出 __package__ 才能相对导入
        mod.__package__ = package
    _svsys.modules[name] = mod        # dataclass/相对回查需要
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod.__dict__


def _get(mod, name):
    return mod.get(name) if isinstance(mod, dict) else getattr(mod, name)


def _src_of(rel: str) -> str:
    with open(_svos.path.join(_svroot, rel), encoding="utf-8") as f:
        return f.read()


# ══════════════════════════════════════════════════════════════════════
section("A agent_archive：agent 级震荡不得给新变体发 pass")
# ══════════════════════════════════════════════════════════════════════
import services.agent_archive as aa  # noqa: E402

_CFG = {"min_denominator": 2, "dead_end_threshold": 2, "min_dimensions": 2,
        "promote_min_outcomes": 3, "archive_ttl_days": 90}

# A1a：新变体 —— 该 agent 有字段对、零震荡，但本变体零历史零结局
_hist_new = {"agents": [{"id": 1, "name": "a", "version": "v3", "status": "active"}],
             "agent_logs": [],
             "field_pairs": {(1, "hil_level"): [("L0", "L1")]},
             "version_depth": {(1, "v3"): 0}}
_p_new = aa.build_profile(_hist_new, agent_id=1, version="v3", outcomes=[],
                          settings=_CFG)
check("A1a 新变体（只有 agent 级 oscillation=0）⇒ insufficient_data，positives=0",
      _p_new["summary"]["verdict"] == "insufficient_data"
      and _p_new["summary"]["positives"] == 0
      and _p_new["dimensions"]["oscillation"]["value"] == 0, _p_new["summary"])

# A1b：反面对照 —— 本变体真有结局且 0 回归 ⇒ 仍应判 pass（不能把 pass 打死）
_hist_ok = {"agents": [{"id": 1, "name": "a", "version": "v2", "status": "active"}],
            "agent_logs": [{"asset_id": 1, "field": "hil_level", "old_value": "L0",
                            "new_value": "L1", "version_from": "v1", "version_to": "v2"}],
            "field_pairs": {(1, "hil_level"): [("L0", "L1")]},
            "version_depth": {(1, "v2"): 1}}
_p_ok = aa.build_profile(_hist_ok, agent_id=1, version="v2",
                         outcomes=["pass", "pass"], settings=_CFG)
check("A1b 本变体有足量结局且 0 回归 ⇒ 仍判 pass（没把正路堵死）",
      _p_ok["summary"]["verdict"] == "pass" and _p_ok["summary"]["positives"] >= 1,
      _p_ok["summary"])

# A1c：震荡仍然必须算**负向**证据（修 pass 不能顺手把负向一起抹掉）
_hist_osc = {"agents": [{"id": 1, "name": "a", "version": "v3", "status": "active"}],
             "agent_logs": [],
             "field_pairs": {(1, "hil_level"): [("L0", "L1"), ("L1", "L0")]},
             "version_depth": {(1, "v3"): 0}}
_p_osc = aa.build_profile(_hist_osc, agent_id=1, version="v3", outcomes=[],
                          settings=_CFG)
check("A1c agent 级震荡>0 ⇒ 仍判 regression（负向证据未被一并抹掉）",
      _p_osc["summary"]["verdict"] == "regression"
      and _p_osc["summary"]["negatives"] >= 1, _p_osc["summary"])

# M1 变异：把 oscillation 重新算进 pass 证据
_m1 = load_mod("services/agent_archive.py", "_aa_m1",
               lambda s: s.replace('                    and d["name"] != "oscillation"\n', ""))
_p_m1 = _get(_m1, "build_profile")(_hist_new, agent_id=1, version="v3",
                                   outcomes=[], settings=_CFG)
check("M1 变异（oscillation 重新计入 pass 证据）⇒ A1a 判据判红",
      _p_m1["summary"]["verdict"] != "insufficient_data"
      or _p_m1["summary"]["positives"] != 0, _p_m1["summary"])


# ══════════════════════════════════════════════════════════════════════
section("B detached_stream：共享注册表必须真互斥 + 跨线程取消走 loop")
# ══════════════════════════════════════════════════════════════════════
import services.detached_stream as ds  # noqa: E402

_Reg = ds.DetachedRegistry


def _blocks_under_lock(reg, fn, timeout=0.35):
    """主线程持锁时 fn 必须阻塞；释放后必须能结束。返回 True=真的进了临界区。"""
    reg._lock.acquire()
    try:
        t = threading.Thread(target=fn, daemon=True)
        t.start()
        t.join(timeout)
        blocked = t.is_alive()
    finally:
        reg._lock.release()
    t.join(3.0)
    return bool(blocked and not t.is_alive())


_reg = _Reg()
_reg.register(1, 7, None, None)
_methods = [
    ("mark_stopped", lambda: _reg.mark_stopped(7)),
    ("clear_stopped", lambda: _reg.clear_stopped(7)),
    ("consume_stopped", lambda: _reg.consume_stopped(7)),
    ("register", lambda: _reg.register(2, 7, None, None)),
    ("unregister", lambda: _reg.unregister(99)),
    ("get", lambda: _reg.get(1)),
    ("find_by_conv", lambda: _reg.find_by_conv(7)),
    ("touch", lambda: _reg.touch(1)),
    ("claimed", lambda: _reg.claimed(1)),
    ("expired_ids", lambda: _reg.expired_ids(60)),
    ("size", lambda: _reg.size()),
    ("cancel", lambda: _reg.cancel(1)),
    ("cancel_by_conv", lambda: _reg.cancel_by_conv(7)),
]
_unlocked = [n for n, fn in _methods if not _blocks_under_lock(_reg, fn)]
check("B1a 注册表 13 个读写入口全部进同一临界区（缺锁即列名）",
      not _unlocked, "未加锁：%s" % ",".join(_unlocked))

# B1b 可重入：持锁线程内再调方法不得自锁死
_reg2 = _Reg()


def _reenter():
    with _reg2._lock:
        _reg2.register(3, 8, None, None)
        _reg2.mark_stopped(8)
        _reg2.size()
        _reg2.find_by_conv(8)


_t_re = threading.Thread(target=_reenter, daemon=True)
_t_re.start()
_t_re.join(3.0)
check("B1b 锁可重入（持锁内再调自身方法不死锁）", not _t_re.is_alive(),
      "重入调用 3s 未返回 = 死锁")

# B1c 并发压测：一边迭代一边插入不得抛 RuntimeError
_reg3 = _Reg()
_err = []
_stop = threading.Event()


def _churn():
    i = 0
    while not _stop.is_set():
        i += 1
        _reg3.register(1000 + i, 9, None, None)


_t_ch = threading.Thread(target=_churn, daemon=True)
_t_ch.start()
try:
    for _ in range(1500):
        _reg3.expired_ids(0)
        _reg3.find_by_conv(9)
finally:
    _stop.set()
    _t_ch.join(3.0)
check("B1c 迭代中被插入不抛「dictionary changed size during iteration」",
      not _err, _err[:1])

# B1d 跨线程取消：投递到 task 自己的 loop，绝不在调用线程直接 cancel
class _FakeLoop:
    def __init__(self):
        self.scheduled = []
        self.closed = False

    def is_closed(self):
        return self.closed

    def call_soon_threadsafe(self, fn, *a):
        self.scheduled.append(fn)


class _FakeTask:
    def __init__(self):
        self.loop = _FakeLoop()
        self.inline = 0

    def get_loop(self):
        return self.loop

    def cancel(self):
        self.inline += 1


_ft = _FakeTask()
ds._cancel_task_threadsafe(_ft)
check("B1d cancel 经 loop.call_soon_threadsafe 投递（不在本线程直接执行）",
      len(_ft.loop.scheduled) == 1 and _ft.inline == 0,
      {"scheduled": len(_ft.loop.scheduled), "inline": _ft.inline})
_ft.loop.scheduled[0]()
check("B1e 投递的回调真的会 cancel 掉 task", _ft.inline == 1, _ft.inline)

_ft_closed = _FakeTask()
_ft_closed.loop.closed = True
try:
    ds._cancel_task_threadsafe(_ft_closed)
    _closed_ok = (_ft_closed.inline == 0 and not _ft_closed.loop.scheduled)
except Exception as e:  # noqa: BLE001
    _closed_ok = e
check("B1f loop 已关闭 ⇒ 静默放弃（不抛、不乱 cancel）", _closed_ok is True, _closed_ok)


class _NoLoopTask:            # 兜底：拿不到 loop 的老式对象
    def __init__(self):
        self.inline = 0

    def cancel(self):
        self.inline += 1


_nl = _NoLoopTask()
ds._cancel_task_threadsafe(_nl)
check("B1g 无 get_loop 的对象 ⇒ 退回直接 cancel（不抛异常）", _nl.inline == 1, _nl.inline)

# B1h 真事件循环端到端：另一个线程里的 task 被主线程取消掉
_box = {}
_box["ready"] = threading.Event()


def _loop_thread():
    import asyncio as _aio

    async def _main():
        t = _aio.ensure_future(_aio.sleep(30))
        _box["task"] = t
        _box["ready"].set()
        try:
            await t
        except _aio.CancelledError:
            _box["cancelled"] = True
            raise

    try:
        _aio.run(_main())
    except _aio.CancelledError:
        pass


_th_loop = threading.Thread(target=_loop_thread, daemon=True)
_th_loop.start()
_box["ready"].wait(5)
_reg4 = _Reg()
_reg4.register(9, 1, _box.get("task"), None)
_ok_cancel = _reg4.cancel(9, "user_stop")
_th_loop.join(5.0)
check("B1h 真事件循环上的 task 被主线程取消成功（reason 已标记）",
      _ok_cancel is True and _box.get("cancelled") is True
      and _reg4.get(9) is not None and _reg4.get(9).reason == "user_stop",
      {"ok": _ok_cancel, "cancelled": _box.get("cancelled")})

# M2 变异：把锁换成无互斥的空壳
# 注意：替换串的第一行由原文自带的 8 空格缩进供给，其余行要写**绝对缩进**。
_M2_SRC = ("class _NoLock:\n"
           "            def __enter__(self): return None\n"
           "            def __exit__(self, *a): return False\n"
           "            def acquire(self, *a, **k): return True\n"
           "            def release(self): return None\n"
           "        self._lock = _NoLock()")
_m2 = load_mod("services/detached_stream.py", "_ds_m2",
               lambda s: s.replace("self._lock = threading.RLock()", _M2_SRC))
_reg_m2 = _get(_m2, "DetachedRegistry")()
_reg_m2.register(1, 7, None, None)
_leak = [n for n, fn in [
    ("mark_stopped", lambda: _reg_m2.mark_stopped(7)),
    ("get", lambda: _reg_m2.get(1)),
    ("find_by_conv", lambda: _reg_m2.find_by_conv(7)),
] if not _blocks_under_lock(_reg_m2, fn)]
check("M2 变异（锁换成空壳）⇒ B1a 判据判红", bool(_leak), "仍互斥：%s" % _leak)

# M3 变异：在本线程直接 task.cancel()
_m3 = load_mod("services/detached_stream.py", "_ds_m3",
               lambda s: s.replace("loop.call_soon_threadsafe(task.cancel)",
                                   "task.cancel()"))
_ft_m3 = _FakeTask()
_get(_m3, "_cancel_task_threadsafe")(_ft_m3)
check("M3 变异（本线程直接 cancel）⇒ B1d 判据判红",
      _ft_m3.inline == 1 and not _ft_m3.loop.scheduled,
      {"inline": _ft_m3.inline, "scheduled": len(_ft_m3.loop.scheduled)})


# ══════════════════════════════════════════════════════════════════════
section("C 范围解析失败必须 fail-closed（不得放宽到全库）")
# ══════════════════════════════════════════════════════════════════════
import services.scope_service as ss  # noqa: E402

_c = sqlite3.connect(":memory:")
_c.row_factory = sqlite3.Row
_c.execute("CREATE TABLE document_chunks (document_id INTEGER, chunk_index INTEGER, content TEXT)")
_c.execute("INSERT INTO document_chunks VALUES (1,0,'第一段正文')")
_c.commit()

_scope_dead = {"mode": "chunk",
               "chunk_ids": [{"document_id": 9, "chunk_index": 0},
                             {"document_id": 9, "chunk_index": 1}]}
_r_dead = ss.resolve_scope(_c, scope=_scope_dead)
check("C1a 切片全部已删除 ⇒ ok:False（不再 ok:True + 空片段）",
      _r_dead.get("ok") is False, _r_dead)
check("C1b 失败带可读原因（含切片数）",
      "切片" in str(_r_dead.get("error") or "")
      and str(len(_scope_dead["chunk_ids"])) in str(_r_dead.get("error") or ""),
      _r_dead.get("error"))

_scope_mixed = {"mode": "chunk",
                "chunk_ids": [{"document_id": 1, "chunk_index": 0},
                              {"document_id": 9, "chunk_index": 0}]}
_r_mixed = ss.resolve_scope(_c, scope=_scope_mixed)
check("C1c 部分切片有效 ⇒ 仍 ok:True（不能因为个别缺失就整段失败）",
      _r_mixed.get("ok") is True and _r_mixed.get("fragments") == "第一段正文",
      _r_mixed)

# C2 调用方：ok:False ⇒ 抛错，而不是 req_scope=None
import database as _dbmod  # noqa: E402
import agent.pipeline_parts.tools as _tmod  # noqa: E402

_orig_db_conn = getattr(_dbmod, "db_conn", None)
_orig_resolve = ss.resolve_scope


class _Ctx:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, *a):
        return False


def _with_scope_service(fake_resolve):
    _dbmod.db_conn = lambda *a, **k: _Ctx(sqlite3.connect(":memory:"))
    ss.resolve_scope = fake_resolve


class _AgentDef:
    kb_scope = {}


class _Obj:
    _resolve_req_scope = _tmod.ToolMixin._resolve_req_scope


def _call_resolve(scope_ids=None, scope=None, mod=None):
    obj = _Obj()
    if mod is not None:
        # 变异版是另一个类：取未绑定函数显式传 self（赋给实例不会被绑定）
        return _get(mod, "ToolMixin")._resolve_req_scope(
            obj, scope_ids, None, scope, _AgentDef())
    return obj._resolve_req_scope(scope_ids, None, scope, _AgentDef())


try:
    _with_scope_service(lambda *a, **k: {"ok": False, "error": "范围不存在或已删除"})
    try:
        _call_resolve(scope_ids=[5])
        _raised = None
    except ValueError as e:
        _raised = e
    except Exception as e:  # noqa: BLE001
        _raised = "wrong-type:%r" % e
    check("C2a 显式范围解析失败 ⇒ 抛 ValueError（不只是 ok:False 就算）",
          isinstance(_raised, ValueError), _raised)
    check("C2b 错误信息点明「拒绝放宽到全库」",
          isinstance(_raised, ValueError) and "放宽到全库" in str(_raised), _raised)

    # 正常路径不受影响
    _with_scope_service(lambda *a, **k: {"ok": True, "mode": "doc",
                                        "docs": ["a.md"], "fragments": "片段证据",
                                        "chunk_ids": []})
    _rs, _att, _eff = _call_resolve(scope_ids=[5])
    check("C2c 正常解析仍返回 req_scope（没把成功路径弄坏）",
          isinstance(_rs, dict) and _rs.get("ok") is True
          and _att == "片段证据" and _eff.get("docs") == ["a.md"], (_rs, _att, _eff))

    # 非 ValueError 的意外异常保持旧兼容（降级不阻断整轮）
    def _boom(*a, **k):
        raise RuntimeError("库连接炸了")

    _with_scope_service(_boom)
    _rs2, _att2, _eff2 = _call_resolve(scope_ids=[5])
    check("C2d 意外异常仍降级为 req_scope=None（保持旧兼容，不是一律硬失败）",
          _rs2 is None and _att2 == "", _rs2)
finally:
    ss.resolve_scope = _orig_resolve
    if _orig_db_conn is not None:
        _dbmod.db_conn = _orig_db_conn

# M4 变异：去掉「0 片段即失败」
_m4 = load_mod("services/scope_service.py", "_ss_m4",
               lambda s: s.replace("        if not parts:\n            return {", "        if False:\n            return {"))
_r_m4 = _get(_m4, "resolve_scope")(_c, scope=_scope_dead)
check("M4 变异（0 片段不再失败）⇒ C1a 判据判红", _r_m4.get("ok") is not False, _r_m4)

# M5 变异：把 else 分支改成永不执行（等价旧行为：退回 req_scope=None）
def _mut_m5(s):
    i = s.index("已拒绝放宽到全库检索")
    j = s.rindex("else:", 0, i)
    return s[:j] + "elif False:" + s[j + len("else:"):]


_m5 = load_mod("agent/pipeline_parts/tools.py", "agent.pipeline_parts._tl_m5",
               _mut_m5, package="agent.pipeline_parts")
try:
    _with_scope_service(lambda *a, **k: {"ok": False, "error": "范围不存在或已删除"})
    _rs_m5 = "UNSET"
    _m5_raised = None
    try:
        _rs_m5 = _call_resolve(scope_ids=[5], mod=_m5)
    except Exception as e:  # noqa: BLE001
        _m5_raised = "%s: %s" % (type(e).__name__, e)
    check("M5 变异（退回 req_scope=None）⇒ C2a 判据判红",
          _m5_raised is None and tuple(_rs_m5 or ())[:1] == (None,),
          {"raised": _m5_raised, "rs": _rs_m5})
finally:
    ss.resolve_scope = _orig_resolve
    if _orig_db_conn is not None:
        _dbmod.db_conn = _orig_db_conn


# ══════════════════════════════════════════════════════════════════════
section("D skill_improve：草稿继承源技能的发布形态")
# ══════════════════════════════════════════════════════════════════════
_BODY = ("技能正文：修改模型前必须先跑 sysml_v2_validate 取三路诊断，"
         "按位置修复后再校验，最多 3 轮；无回执不得声称完成。" * 2)


def _skills_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE skills (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, "
        "skill_type TEXT DEFAULT 'prompt', description TEXT DEFAULT '', content TEXT DEFAULT '', "
        "triggers TEXT DEFAULT '[]', version TEXT DEFAULT 'v1.0', status TEXT DEFAULT 'draft', "
        "source TEXT DEFAULT '', use_stats TEXT DEFAULT '{}', feedback_notes TEXT DEFAULT '[]', "
        "dependencies TEXT DEFAULT '[]', allowed_tools TEXT DEFAULT '[]', "
        "updated_at TEXT DEFAULT (datetime('now','localtime')))")
    conn.execute(
        "INSERT INTO skills (name, skill_type, description, content, triggers, version, status, "
        "use_stats, feedback_notes, dependencies, allowed_tools, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,datetime('now','localtime'))",
        ("AI建模自校验", "tool_call", "建模后自校验", _BODY, '["校验模型"]', "v1.0",
         "published", json.dumps({"uses": 20, "fail": 5}),
         json.dumps([{"note": "漏了第 3 轮校验"}], ensure_ascii=False),
         json.dumps(["sysml>=2.0"]), json.dumps(["sysml_v2_validate"])))
    conn.commit()
    return conn


class _FakeClient:
    @staticmethod
    def chat(messages, provider_id=None, **kw):
        return {"_meta": {"used_mock": False},
                "choices": [{"message": {"content": json.dumps(
                    {"content": _BODY, "triggers": ["校验模型"],
                     "description": "建模后自校验"}, ensure_ascii=False)}}]}


def _fake_llm():
    m = types.ModuleType("llm")
    m.llm_client = _FakeClient()
    return m


_orig_llm = _svsys.modules.get("llm")
_conn_d = _skills_db()
try:
    _svsys.modules["llm"] = _fake_llm()
    from services.skill_improve import SkillImprover as _SI

    _cands = _SI.candidates(_conn_d)
    check("D1a candidates 返回带发布形态字段（skill_type/dependencies/allowed_tools）",
          len(_cands) == 1 and _cands[0].get("skill_type") == "tool_call"
          and _cands[0].get("dependencies") == '["sysml>=2.0"]'
          and _cands[0].get("allowed_tools") == '["sysml_v2_validate"]',
          _cands[0] if _cands else "无候选")
    _res = _SI.improve_skill(_conn_d, _cands[0])
    _row = _conn_d.execute(
        "SELECT skill_type, dependencies, allowed_tools, source FROM skills "
        "WHERE status='draft_revision'").fetchone()
    check("D1b 草稿行真的写出来了（前提：LLM 非 mock）", _row is not None, _res)
    check("D1c 草稿继承 skill_type=dependencies=allowed_tools（不再硬编码 prompt/[]）",
          _row is not None and _row["skill_type"] == "tool_call"
          and _row["dependencies"] == '["sysml>=2.0"]'
          and _row["allowed_tools"] == '["sysml_v2_validate"]',
          dict(_row) if _row else None)
    check("D1d 草稿 source 标记为 ai_improve（可追溯）",
          _row is not None and _row["source"] == "ai_improve",
          _row["source"] if _row else None)
finally:
    if _orig_llm is not None:
        _svsys.modules["llm"] = _orig_llm
    else:
        _svsys.modules.pop("llm", None)

# M6 变异：草稿退回硬编码 prompt / []
_m6 = load_mod("services/skill_improve.py", "_si_m6",
               lambda s: s.replace('skill.get("skill_type") or "prompt"', '"prompt"')
                          .replace('skill.get("dependencies") or "[]"', '"[]"')
                          .replace('skill.get("allowed_tools") or "[]"', '"[]"'))
_conn_m6 = _skills_db()
try:
    _svsys.modules["llm"] = _fake_llm()
    _SI6 = _get(_m6, "SkillImprover")
    _ck = _SI6.candidates(_conn_m6)
    _SI6.improve_skill(_conn_m6, _ck[0])
    _row6 = _conn_m6.execute(
        "SELECT skill_type, allowed_tools FROM skills WHERE status='draft_revision'").fetchone()
    check("M6 变异（硬编码 prompt/[]）⇒ D1c 判据判红",
          _row6 is None or _row6["skill_type"] != "tool_call"
          or _row6["allowed_tools"] != '["sysml_v2_validate"]',
          dict(_row6) if _row6 else None)
finally:
    if _orig_llm is not None:
        _svsys.modules["llm"] = _orig_llm
    else:
        _svsys.modules.pop("llm", None)


# ══════════════════════════════════════════════════════════════════════
section("E frontmatter 只存 YAML 头（不把整份 SKILL.md 注入模型）")
# ══════════════════════════════════════════════════════════════════════
_SAMPLE = "---\nname: 文件操作\ndescription: 读写文件\n---\n\n# 文件操作\n\n正文一大堆说明。\n"
_rs_mod = load_mod("services/tools/register_skills.py", "_rsk")
_fm = _get(_rs_mod, "_frontmatter_of")
check("E1a register_skills._frontmatter_of 只取头部",
      _fm(_SAMPLE) == "---\nname: 文件操作\ndescription: 读写文件\n---", repr(_fm(_SAMPLE)))
check("E1b 头部不含正文（正文标记不出现）",
      "正文一大堆说明" not in _fm(_SAMPLE), repr(_fm(_SAMPLE)))
_pkg0 = (_get(_rs_mod, "SKILL_PACKAGES") or [{}])[0]
_pkg_md = str(_pkg0.get("skill_md") or "")
check("E1c 真实技能包：frontmatter 长度远小于 SKILL.md 全文",
      _pkg_md and len(_fm(_pkg_md)) < len(_pkg_md) / 2
      and _fm(_pkg_md).startswith("---"), (len(_fm(_pkg_md)), len(_pkg_md)))
_rs_src = _src_of("services/tools/register_skills.py")
check("E1d 三个写入点都改成 _frontmatter_of（UPDATE×2 + INSERT×1）",
      _rs_src.count('_frontmatter_of(pkg["skill_md"])') == 3
      and 'pkg["skill_md"], pkg["skill_md"]' not in _rs_src,
      _rs_src.count('_frontmatter_of(pkg["skill_md"])'))

_sc_mod = load_mod("services/tools/register_sysml_check_tools.py", "_rsct")
_fm2 = _get(_sc_mod, "_frontmatter_of")
_skmd = str(_get(_sc_mod, "SKILL_MD") or "")
check("E1e sysml_check 技能：frontmatter 只含头部",
      _fm2(_skmd).startswith("---") and len(_fm2(_skmd)) < len(_skmd) / 2,
      (len(_fm2(_skmd)), len(_skmd)))
_sc_src = _src_of("services/tools/register_sysml_check_tools.py")
check("E1f 两处写入都改成 _frontmatter_of，且不再出现「SKILL_MD, SKILL_MD」",
      _sc_src.count("SKILL_MD, _frontmatter_of(SKILL_MD)") == 2
      and "SKILL_MD, SKILL_MD" not in _sc_src,
      _sc_src.count("SKILL_MD, _frontmatter_of(SKILL_MD)"))

# M7 变异：frontmatter 退回整份 SKILL.md
_m7 = load_mod("services/tools/register_skills.py", "_rsk_m7",
               lambda s: s.replace(
                   '    m = re.match(r"^---\\s*\\n.*?\\n---\\s*", skill_md or "", re.S)\n'
                   '    return m.group(0).rstrip() if m else ""',
                   '    return skill_md or ""'))
check("M7 变异（frontmatter 存整份）⇒ E1b/E1c 判据判红",
      "正文一大堆说明" in _get(_m7, "_frontmatter_of")(_SAMPLE),
      repr(_get(_m7, "_frontmatter_of")(_SAMPLE)[:60]))


# ══════════════════════════════════════════════════════════════════════
section("F vector2graph：混合批次只拦未提交子集")
# ══════════════════════════════════════════════════════════════════════
import services.triple_commit as _tc  # noqa: E402
import services.vector2graph as _v2g  # noqa: E402

_V2G_DDL = """CREATE TABLE v2g_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id TEXT NOT NULL, chunk_id INTEGER DEFAULT 0,
    source_doc TEXT DEFAULT '', entity_name TEXT NOT NULL, entity_type TEXT DEFAULT '',
    properties TEXT DEFAULT '{}', rel_type TEXT DEFAULT '', rel_source TEXT DEFAULT '',
    rel_target TEXT DEFAULT '', status TEXT DEFAULT 'pending', errors TEXT DEFAULT '',
    created_by TEXT DEFAULT '', created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    confidence REAL DEFAULT 0, matching_status TEXT DEFAULT 'none',
    match_entity_id TEXT DEFAULT '', rel_matching_status TEXT DEFAULT 'none',
    rel_match_rel_id TEXT DEFAULT '', sysml_version_id INTEGER DEFAULT 0,
    reject_reason TEXT DEFAULT '', candidate_kind TEXT DEFAULT 'entity',
    mention_json TEXT DEFAULT '{}', source_type TEXT DEFAULT '',
    normalized_name TEXT DEFAULT '', _canopy_key TEXT DEFAULT '',
    review_status TEXT DEFAULT '', review_submitted_at TEXT)"""


def _v2g_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(_V2G_DDL)
    conn.execute("INSERT INTO v2g_candidates (batch_id, entity_name, entity_type, sysml_version_id, review_status) "
                 "VALUES ('b1','AI实体','Block',5,'')")
    conn.execute("INSERT INTO v2g_candidates (batch_id, entity_name, entity_type, sysml_version_id, review_status) "
                 "VALUES ('b1','已提交实体','Block',5,'submitted')")
    conn.execute("INSERT INTO v2g_candidates (batch_id, entity_name, entity_type, sysml_version_id, review_status) "
                 "VALUES ('b1','文档实体','Block',0,'')")
    conn.commit()
    return conn


_seen = {}
_orig_stage = _tc.stage_candidates_as_triples


def _fake_stage(conn, cands, batch_id, operator, linked_chunks=None):
    _seen["ids"] = [c["id"] for c in cands]
    _seen["names"] = [c["entity_name"] for c in cands]
    return {"triples": len(cands)}


_conn_f = _v2g_db()
try:
    _tc.stage_candidates_as_triples = _fake_stage
    _rf = _v2g.confirm_candidates(_conn_f, batch_id="b1", triple_only=True)
    _rv = {r["id"]: r["review_status"] for r in
           _conn_f.execute("SELECT id, review_status FROM v2g_candidates").fetchall()}
    check("F1a 只有未提交的那条被拦（转 submitted）",
          _rv.get(1) == "submitted", _rv)
    check("F1b 已提交的 V2 候选 + 普通候选继续走到确认（不被整批丢弃）",
          _seen.get("ids") == [2, 3], _seen)
    check("F1c 返回值可见 pending_review=1（前端能看到「另有 1 条待审」）",
          _rf.get("pending_review") == 1, _rf)
    check("F1d 继续确认的条数体现在 confirmed 上",
          _rf.get("confirmed") == 2, _rf)
finally:
    _tc.stage_candidates_as_triples = _orig_stage

# M8 变异：改回「命中一条未提交就整批 return」
_m8 = load_mod("services/vector2graph.py", "_v2g_m8",
               lambda s: s.replace("            if not cands:\n                return {",
                                   "            if True:\n                return {", 1))


def _run_m8():
    conn = _v2g_db()
    seen = {}
    _tc.stage_candidates_as_triples = lambda *a, **k: (seen.update(
        {"ids": [c["id"] for c in a[1]]}), {"triples": len(a[1])})[1]
    try:
        r = _get(_m8, "confirm_candidates")(conn, batch_id="b1", triple_only=True)
    finally:
        _tc.stage_candidates_as_triples = _orig_stage
    return r, seen


try:
    _r_m8, _seen_m8 = _run_m8()
    check("M8 变异（整批提前 return）⇒ F1b 判据判红",
          _seen_m8.get("ids") != [2, 3], _seen_m8)
finally:
    _tc.stage_candidates_as_triples = _orig_stage


# ══════════════════════════════════════════════════════════════════════
section("G skill_tools：空参也调 run()，且不二次执行模块级代码")
# ══════════════════════════════════════════════════════════════════════
from services.tools import skill_tools as _st  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="high11_")


def _run_script(script_src: str, runner: str = None):
    path = _svos.path.join(_TMP, "s_%d.py" % (len(_os_list())))
    with open(path, "w", encoding="utf-8") as f:
        f.write(script_src)
    payload = base64.b64encode(json.dumps(
        {"path": path, "args": {}, "argv": []}).encode("utf-8"))
    p = subprocess.run([sys.executable, "-X", "utf8", "-c", runner or _st._RUNNER],
                       input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=60)
    out = p.stdout.decode("utf-8", "replace")
    res = {}
    for line in out.splitlines():
        if line.startswith("__RES__"):
            res = json.loads(line[len("__RES__"):])
    return out, res


def _os_list():
    try:
        return _svos.listdir(_TMP)
    except Exception:
        return []


_out1, _res1 = _run_script('def run():\n    return "R42"\n\nif False:\n    pass\n')
check("G1a 只暴露 run()、无 __main__ 的脚本：空参也执行 run() 并打印",
      "R42" in (_res1.get("stdout") or ""), _res1)
check("G1b return 值同时回传在 return 字段",
      _res1.get("return") == "R42", _res1.get("return"))

_out2, _res2 = _run_script('def main():\n    return 0\n\nif __name__ == "__main__":\n'
                           '    print("MAIN_RAN")\n')
check("G1c 无 run() 的脚本仍走 runpy（__main__ 正常执行）",
      "MAIN_RAN" in (_res2.get("stdout") or ""), _res2)

_marker = _svos.path.join(_TMP, "double_run.flag")
_out3, _res3 = _run_script(
    'def run():\n    return "R43"\n\n'
    'if __name__ == "__main__":\n'
    '    open(%r, "w").write("x")\n' % _marker)
check("G1d 同时有 run() 与 __main__：调 run() 得结果",
      "R43" in (_res3.get("stdout") or ""), _res3)
check("G1e 且不触发 __main__ 块（模块级代码不二次执行）",
      not _svos.path.exists(_marker), "marker 被创建 = runpy 又跑了一遍")

# M9 变异：空参一律 runpy（旧实现）
_m9_runner = _st._RUNNER.replace("if argv or _has_run:", "if argv:")
_out_m9, _res_m9 = _run_script('def run():\n    return "R42"\n', runner=_m9_runner)
check("M9 变异（空参一律 runpy）⇒ G1a 判据判红",
      "R42" not in (_res_m9.get("stdout") or ""), _res_m9)


# ══════════════════════════════════════════════════════════════════════
print("\n" + "=" * 60)
print("A 震荡当 pass 证据 / B 注册表互斥与跨线程取消 / C fail-closed / "
      "D 草稿继承 / E frontmatter / F 混合批次 / G 空参 run()")
print("PASS %d / FAIL %d" % (PASS, FAIL))
print("=" * 60)
sys.exit(0 if FAIL == 0 else 1)
