# -*- coding: utf-8 -*-
"""ocr scan（agent 批）第九批「台账清零」的修复门禁（2026-11-30）。

台账 `docs/agent_medlow_triage_2026-11-29.md` 里最后 5 条待办（#66 / #89 / #99 / #130 / #135）
在本批闭环。这批的共同特征是：**表面像"需要产品决策/数据"，读实现后是明确的代码缺陷**。

覆盖：
  A agent/agent_todo.py —— `user_only` 不可达（声明了 kind、映射了 ask_user，但没有任何
    特征组产出它）⇒ `ask_user_allowed` 恒 False，「唯一合法停下」的分支永远进不去（#66）
  B agent/import_target_guard.py —— `judge` 的 docstring 三处与实现不符（#89）
  C agent/loop_guard.py —— pass 拦截一刀切，换了产物（新视图/新包）也拦 ⇒ 八视图第 2~8 个
    视图永远验不了，而回执文案却承诺「换了产物才允许新一轮校验」（#99）
  D agent/pipeline_parts/execute.py —— 给了修复工具却丢掉返回的 `tool_calls`（#130）
  E agent/pipeline_parts/orchestration.py —— 每轮开库查 agents 表 + 噪声短路排在查库之后（#135）
  F 台账自身的一致性（19 行处置状态与汇总数字必须与逐条清单真实计数相符）

判据以**真函数调用**为主，每组配变异自证：把修复还原成旧写法 ⇒ 对应断言必须判红。
"""
import inspect
import io
import re
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OK = FAIL = SKIP = 0


def check(name, cond, detail=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("  [PASS] %s%s" % (name, ("  <- " + str(detail)) if detail else ""))
    else:
        FAIL += 1
        print("  [FAIL] %s%s" % (name, ("  <- " + str(detail)) if detail else ""))


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def mutate(func, old, new, label=""):
    """把函数源码里 `old` 换成 `new`，用同一份 globals 重新编译。返回 (命中?, 新函数或原因)。"""
    src = textwrap.dedent(inspect.getsource(func))
    if old not in src:
        return False, "锚点未命中: %r" % old[:50]
    ns = dict(func.__globals__)
    exec(compile(src.replace(old, new, 1), "<mut:%s>" % (getattr(func, "__name__", "f")), "exec"), ns)
    return True, ns[getattr(func, "__name__", "f")]


# ══════════════════════════════════════════════════════════════════
print("=== A #66 user_only 可达（障碍分类） ===")
import agent.agent_todo as at  # noqa: E402

_u = at.classify_obstacle("需要用户提供 API 密钥")
check("A1 「需要用户提供…」判为 user_only（原来恒不可达）",
      _u["kind"] == "user_only", _u)
check("A2 user_only 的恢复动作是 ask_user 且允许问人",
      _u["action"] == "ask_user" and _u["ask_user_allowed"] is True, _u)
_c = at.classify_obstacle("请用户确认要覆盖哪个包")
check("A3 「请用户确认…」也判为 user_only", _c["kind"] == "user_only", _c["kind"])
# 回归：既有五类分类不能被新组抢走
_reg = {
    "cannot connect to host": "transient",
    "认证失败，token 过期": "auth",
    "文件不存在": "not_found",
    "版本过期": "precondition",
    "not supported": "capability",
    "超时": "transient",
}
_bad = {k: at.classify_obstacle(k)["kind"] for k, v in _reg.items()
        if at.classify_obstacle(k)["kind"] != v}
check("A4 既有五类分类零回归（" + str(len(_reg)) + " 个样本）", not _bad, _bad)
# 误判防护：可自解决的「缺少 X」绝不能被判成问人
_fp = [t for t in ("缺少依赖包 numpy", "缺少环境变量 PATH", "需要重试一次",
                   "cannot connect to host", "缺少参数 name")
       if at.classify_obstacle(t)["kind"] == "user_only"]
check("A5 可自解决的「缺少/需要」不被误判成 user_only", not _fp, _fp)
_src_at = read("agent/agent_todo.py")
check("A6 user_only 特征组存在且顺序在 capability 之后、transient 之前",
      re.search(r'\(\s*"user_only"', _src_at) is not None
      and _src_at.index('("capability"') < _src_at.index('("user_only"')
      < _src_at.index('("transient", ('), "顺序见 _OBSTACLE_PATTERNS")

# 变异：把 user_only 组整段去掉 ⇒ A1 必须翻红
_ok_a, _newpats = mutate(at.classify_obstacle, 'for kind, pats in _OBSTACLE_PATTERNS:',
                         'for kind, pats in [x for x in _OBSTACLE_PATTERNS if x[0] != "user_only"]:')
if not _ok_a:
    check("A-V1 变异锚点存在", False, _newpats)
else:
    _m = _newpats("需要用户提供 API 密钥")
    check("A-V1 去掉 user_only 组 ⇒ A1 反例翻红（判据有牙齿）", _m["kind"] != "user_only", _m["kind"])

# ══════════════════════════════════════════════════════════════════
print("\n=== B #89 judge 的 docstring 与实现一致 ===")
import agent.import_target_guard as itg  # noqa: E402

_doc = itg.judge.__doc__ or ""
# 只查**契约条款那几行**（以 `· ` 开头），不查"旧说法已不成立"的历史说明 ——
# 否则会把"引用旧说法来纠正它"误判成"仍在声明旧说法"（判据看错对象）。
# 「原文「…」—— 已不成立」这类**历史纠错说明**也以 `·` 开头，必须排除，
# 否则会把"引用旧说法来纠正它"当成"仍在声明旧说法"（判据看错对象）。
_bullets = [ln.strip() for ln in _doc.splitlines()
            if ln.strip().startswith("·") and "原文" not in ln]
check("B1 契约条款里不再声称「互为子串」（实现已收紧为归一后完全相等）",
      _bullets and not any("互为子串" in b for b in _bullets)
      and any("完全相等" in b for b in _bullets), _bullets[:3])
check("B2 docstring 明确 block 只在「有候选但都不相等」时成立",
      "有候选" in _doc and "完全不" in _doc or "都不相等" in _doc)
# ⚠️ 包名抽取要求「」括起来（实测 "导入到 通信子系统" 抽不出候选），
#    所以三个样本必须与抽取器的真实口径一致，否则三态全落 unknown（假红）。
_v_allow = itg.judge("把内容导入到「通信子系统」", "P1", "通信子系统")
_v_none = itg.judge("把内容导入进去", "P1", "通信子系统")
_v_blk = itg.judge("把内容导入到「动力子系统」", "P1", "通信子系统")
check("B3 行为与 docstring 三态一致（allow / unknown / block）",
      _v_allow[0] == "allow" and _v_none[0] == "unknown" and _v_blk[0] == "block",
      (_v_allow[0], _v_none[0], _v_blk[0]))
# 变异：把「无候选 → unknown」改成 block ⇒ B3 的 unknown 反例翻红
_ok_b, _newjudge = mutate(itg.judge,
                          'if not cands:\n        return "unknown", "用户原话里没有可识别的包名候选 ⇒ 不阻断，交由人工确认"',
                          'if not cands:\n        return "block", "变异：无候选也拦"')
if not _ok_b:
    # 缩进可能不同：退一步用更短的锚点
    _ok_b, _newjudge = mutate(itg.judge, "if not cands:", "if False:")
if not _ok_b:
    check("B-V1 变异锚点存在", False, _newjudge)
else:
    try:
        _mv = _newjudge("把内容导入进去", "P1", "通信子系统")[0]
    except Exception as _e:                              # noqa: BLE001
        _mv = "EXC:%s" % _e
    check("B-V1 变异后 unknown 分支失效 ⇒ B3 反例翻红", _mv != "unknown", _mv)

# ══════════════════════════════════════════════════════════════════
print("\n=== C #99 pass 拦截按产物签名（换产物必须放行） ===")
from agent.loop_guard import LoopGuard  # noqa: E402

_PASS = {"result": "词法:0 语法:0 语义:0 判据：pass"}
_A = {"code": "viewA", "pkg": "P1"}
_B = {"code": "viewB", "pkg": "P1"}


def _fresh_passed():
    g = LoopGuard()
    g.validation_stalled("sysml_v2_validate", _PASS, args=_A)   # A 通过
    return g


g = LoopGuard()
check("C1 未 pass 前不拦任何校验", g.validation_pass_blocked_payload_for(_A) is None)
g = _fresh_passed()
check("C2 同一份产物重复校验 ⇒ 拦（原行为不变）",
      g.validation_pass_blocked_payload_for(_A) is not None)
check("C3 换了产物 ⇒ 放行（八视图第 2~8 个视图能验了）",
      g.validation_pass_blocked_payload_for(_B) is None)
check("C4 换产物 pass 不记成「第 2 次」（计数按产物分桶）",
      (lambda: (g.validation_stalled("sysml_v2_validate", _PASS, args=_B) is False,
                g.pass_confirmed_n() == 1))() == (True, True),
      "stalled=%s n=%s" % (g.validation_stalled("sysml_v2_validate", _PASS, args=_B), g.pass_confirmed_n()))
check("C5 取不到签名（args=None）⇒ 保守照旧拦",
      _fresh_passed().validation_pass_blocked_payload_for(None) is not None)
check("C6 dict 键顺序不同 ⇒ 仍算同一份产物（排序后摘要）",
      _fresh_passed().validation_pass_blocked_payload_for({"pkg": "P1", "code": "viewA"}) is not None)
_src_ex = read("agent/pipeline_parts/execute.py")
# ⚠️ stream.py 必须走统一读取入口（`verify_stream_source_view` 的 V9：读侧不许直读），
#    否则本门禁自己就成了"直读点"，将来 stream.py 拆 mixin 时这里会静默变假绿。
from tools.stream_source import read_stream_source  # noqa: E402
_src_st = read_stream_source()
check("C7 两条 ReAct 路径都改为按产物签名拦（不再 pass_confirmed_n 一刀切）",
      "validation_pass_blocked_payload_for(targs)" in _src_ex
      and "validation_pass_blocked_payload_for(targs)" in _src_st)
check("C8 两条路径的停滞/通过记录都把 args 传进去（否则签名为空、退化成旧行为）",
      re.search(r"validation_stalled\(tname, result, args=targs\)", _src_ex) is not None
      and re.search(r"validation_stalled\(tname, result, args=targs\)", _src_st) is not None,
      "execute/stream")
# 变异：把签名比较短路掉 ⇒ C3 必须翻红
_ok_c, _newfor = mutate(LoopGuard.validation_pass_blocked_payload_for,
                        "if _sig and self._pass_args_sig and _sig != self._pass_args_sig:",
                        "if False:")
if not _ok_c:
    check("C-V1 变异锚点存在", False, _newfor)
else:
    _g2 = _fresh_passed()
    _r = _newfor(_g2, _B)
    check("C-V1 退回一刀切 ⇒ C3 翻红（换产物也被拦）", _r is not None, "blocked=%s" % (_r is not None))

# ══════════════════════════════════════════════════════════════════
print("\n=== D #130 修复轮的 tool_calls 必须被执行 ===")
from agent.pipeline_parts.execute import _run_repair_tool_rounds as RR  # noqa: E402

_TOOLS = [{"function": {"name": "sysml_v2_autofix"}}]
_BASE = [{"role": "system", "content": "s"}]


def _resp(content=None, tcs=None):
    m = {"content": content}
    if tcs is not None:
        m["tool_calls"] = tcs
    return {"choices": [{"message": m}]}


def _tc(i, args="{}", name="sysml_v2_autofix"):
    return {"id": i, "function": {"name": name, "arguments": args}}


# D1/D2：首响带 tool_call ⇒ 真执行 + 协议配对
seen = []
kept = []


def _chat1(msgs, tools):
    kept.append(list(msgs))
    return _resp("已修复 3 处")


_r1, u1 = RR(_chat1, _BASE, _resp("", [_tc("c1", '{"code":"a"}')]), _TOOLS,
             lambda n, a: (seen.append((n, a)), {"ok": True, "result": "fixed"})[1])
check("D1 修复工具真被执行（原来 tool_calls 被直接丢掉）",
      u1 == ["sysml_v2_autofix"] and seen == [("sysml_v2_autofix", {"code": "a"})],
      (u1, seen))
_asst = [m for m in kept[0] if m.get("role") == "assistant"]
_tool = [m for m in kept[0] if m.get("role") == "tool"]
check("D2 assistant(tool_calls) 与 tool 回执成对、id 对齐、回执含结果",
      len(_asst) == 1 and len(_tool) == 1
      and _asst[0]["tool_calls"][0]["id"] == "c1"
      and _tool[0]["tool_call_id"] == "c1" and "fixed" in _tool[0]["content"],
      (_asst[:1], _tool[:1]))
check("D3 拿到正文后回填（不只保留旧正文）",
      _r1["choices"][0]["message"]["content"] == "已修复 3 处")

# D4：参数截断 ⇒ 不执行，但仍必须回一条 tool 消息（少一条 provider 就 400）
seen2 = []
kept2 = []


def _chat2(msgs, tools):
    kept2.append(list(msgs))
    return _resp("done")


_r2, u2 = RR(_chat2, _BASE, _resp("", [_tc("c2", '{"code":')]), _TOOLS,
             lambda n, a: (seen2.append((n, a)), {"ok": True})[1])
check("D4 参数被截断 ⇒ 不执行（半截参数跑覆盖导入就是事故）",
      u2 == [] and seen2 == [], (u2, seen2))
check("D5 截断时仍回 tool 消息且说明原因",
      len([m for m in kept2[0] if m.get("role") == "tool"]) == 1
      and "参数不完整" in [m for m in kept2[0] if m.get("role") == "tool"][0]["content"])

# D6：执行抛异常 ⇒ 转 ok=false 回执，不中断
kept3 = []


def _chat3(msgs, tools):
    kept3.append(list(msgs))
    return _resp("done")


_r3, u3 = RR(_chat3, _BASE, _resp("", [_tc("c3")]), _TOOLS,
             lambda n, a: (_ for _ in ()).throw(RuntimeError("boom")))
_t3 = [m for m in kept3[0] if m.get("role") == "tool"][0]["content"]
check("D6 工具执行异常 ⇒ 转 ok=false 回执（不把整轮带崩）",
      u3 == ["sysml_v2_autofix"] and '"ok": false' in _t3 and "boom" in _t3, _t3[:60])

# D7：没有修复工具 / 没有 tool_calls ⇒ 零请求零执行（零行为漂移）
n7 = []
RR(lambda m, t: n7.append(1) or _resp("x"), _BASE, _resp("", [_tc("c7")]), None, lambda n, a: None)
check("D7 无修复工具 ⇒ 零执行零请求（改动前行为不变）", n7 == [], n7)
n8 = []
RR(lambda m, t: n8.append(1) or _resp("x"), _BASE, _resp("正文", []), _TOOLS, lambda n, a: None)
check("D8 无 tool_calls ⇒ 零请求", n8 == [], n8)

# D9：上限 2 轮（模型每轮都还要工具时不能无限打）
rounds = []


def _chat9(msgs, tools):
    rounds.append(1)
    return _resp("", [_tc("r%d" % len(rounds))])


_r9, u9 = RR(_chat9, _BASE, _resp("", [_tc("r0")]), _TOOLS, lambda n, a: {"ok": True})
check("D9 最多 2 轮修复（第 3 次仍要工具也不再执行）", len(rounds) == 2 and len(u9) == 2,
      (len(rounds), len(u9)))

# D10：chat 抛异常 ⇒ 保留上一轮正文，不崩
_r10, _ = RR(lambda m, t: (_ for _ in ()).throw(RuntimeError("net")), _BASE,
             _resp("原正文", [_tc("c10")]), _TOOLS, lambda n, a: {"ok": True})
check("D10 重取正文失败 ⇒ 保留上一轮正文", _r10["choices"][0]["message"]["content"] == "原正文")

# D11：源码接线（收尾轮必须走这个闭环，而不是把 tool_calls 丢掉）
check("D11 execute 收尾轮接进 _run_repair_tool_rounds 并把执行数计入 _ac_tool_n",
      "_run_repair_tool_rounds(" in _src_ex and "_ac_tool_n += len(_rtn_used)" in _src_ex)
# 变异：不真调 exec_one ⇒ D1 必须翻红
_ok_d, _newrr = mutate(RR, "res = exec_one(name, args)", "res = {'ok': True}")
if not _ok_d:
    check("D-V1 变异锚点存在", False, _newrr)
else:
    _s2 = []
    _, _u_m = _newrr(lambda m, t: _resp("done"), _BASE, _resp("", [_tc("m1")]), _TOOLS,
                     lambda n, a: (_s2.append(n), {"ok": True})[1])
    # 只看「工具是否真被调用」（seen）。`executed` 记录的是**尝试过的工具名**，
    # 变异后仍会列名 —— 拿它当判据就会假绿，这是判据选错观测量的典型形态。
    check("D-V1 不真执行 ⇒ D1 翻红（按真实调用计，不按名字清单）",
          _s2 == [], "seen=%s executed=%s" % (_s2, _u_m))

# ══════════════════════════════════════════════════════════════════
print("\n=== E #135 可编排意图缓存（每轮开库 → TTL 复用） ===")
import database as _db  # noqa: E402
from agent.pipeline_parts import orchestration as ORCH  # noqa: E402

_real_get_db = _db.get_db
_opens = {"n": 0}


class _FakeConn:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, sql):
        rows = self._rows

        class _R:
            def fetchall(self):
                return rows
        return _R()

    def close(self):
        pass


class _F:
    _ORCH_EXCLUDE_INTENTS = ORCH.OrchestrMixin._ORCH_EXCLUDE_INTENTS
    _ORCH_WHITELIST_FALLBACK = ORCH.OrchestrMixin._ORCH_WHITELIST_FALLBACK
    _orchestrable_from_rows = ORCH.OrchestrMixin._orchestrable_from_rows
    _orchestrable_intents = ORCH.OrchestrMixin._orchestrable_intents


_f = _F()
try:
    def _mk_get_db(rows):
        def _g():
            _opens["n"] += 1
            return _FakeConn(rows)
        return _g

    _db.get_db = _mk_get_db([{"name": "design"}, {"name": "review"}, {"name": "chat"}])
    ORCH.invalidate_orchestrable_cache()
    _r1 = _f._orchestrable_intents()
    _r2 = _f._orchestrable_intents()
    _r3 = _f._orchestrable_intents()
    check("E1 TTL 内 3 次判定只开 1 次库（原为 3 次）", _opens["n"] == 1 and _r1 == _r2 == _r3,
          "opens=%d result=%s" % (_opens["n"], sorted(_r1)))
    check("E2 黑名单意图（chat）不进可编排集合", "chat" not in _r1 and "design" in _r1, sorted(_r1))
    ORCH.invalidate_orchestrable_cache()
    _f._orchestrable_intents()
    check("E3 invalidate 后立刻重查（管理端要即时生效时用它）", _opens["n"] == 2, _opens["n"])

    # 空集也是合法结果 ⇒ 必须缓存，不能每次重查
    _db.get_db = _mk_get_db([{"name": "chat"}])
    ORCH.invalidate_orchestrable_cache()
    _before = _opens["n"]
    _e1 = _f._orchestrable_intents()
    _e2 = _f._orchestrable_intents()
    check("E4 「全被黑名单排除」⇒ 空集，且是合法缓存值（不因空重查）",
          _e1 == set() and _e2 == set() and _opens["n"] - _before == 1, _opens["n"] - _before)

    # 读库失败不写缓存（否则一次瞬时故障把回退值钉住 TTL）
    def _boom():
        raise RuntimeError("db down")
    _db.get_db = _boom
    ORCH.invalidate_orchestrable_cache()
    _f._orchestrable_intents()
    check("E5 读库失败 ⇒ 不写缓存（瞬时故障不会被钉住 30s）",
          ORCH._ORCH_INTENTS_CACHE["value"] is None, ORCH._ORCH_INTENTS_CACHE)

    # 变异：TTL=0 ≡ 取消缓存 ⇒ E1 必须翻红
    _ttl_bak = ORCH._ORCH_INTENTS_TTL
    try:
        ORCH._ORCH_INTENTS_TTL = 0.0
        ORCH.invalidate_orchestrable_cache()
        _db.get_db = _mk_get_db([{"name": "design"}])
        _b0 = _opens["n"]
        for _ in range(3):
            _f._orchestrable_intents()
        check("E-V1 关掉缓存（TTL=0）⇒ E1 翻红（3 次判定 3 次开库）",
              _opens["n"] - _b0 == 3, _opens["n"] - _b0)
    finally:
        ORCH._ORCH_INTENTS_TTL = _ttl_bak
finally:
    _db.get_db = _real_get_db
    ORCH.invalidate_orchestrable_cache()

_src_orch = read("agent/pipeline_parts/orchestration.py")
# 噪声短路必须在查库之前（顺序是这条缺陷的一半）
_i_noise = _src_orch.index('if len(t) < 6 and not (multi and len(multi.get("sequence") or []) >= 2):')
_i_db = _src_orch.index("if intent not in self._orchestrable_intents():")
check("E6 噪声短路排在查库判定之前（连「hi」不该开库）", _i_noise < _i_db,
      (min(_i_noise, _i_db), max(_i_noise, _i_db)))
check("E7 多意图 ≥2 阶段对噪声短路豁免（语义不变）",
      "not (multi and len(multi.get(\"sequence\") or []) >= 2)" in _src_orch)

# ══════════════════════════════════════════════════════════════════
print("\n=== F 台账自身一致性（汇总数字必须等于逐条清单真实计数） ===")
_led = io.open(ROOT / "docs/agent_medlow_triage_2026-11-29.md", encoding="utf-8", newline="").read()
_rows = [ln for ln in _led.splitlines() if ln.startswith("|") and ln.count("|") > 6]
_detail = [ln for ln in _rows if ln.split("|")[1].strip().isdigit()]
_n_fix = sum(1 for ln in _detail if "已修复" in ln.split("|")[5])
_n_keep = sum(1 for ln in _detail if "核实后不修" in ln.split("|")[5])
_n_maint = sum(1 for ln in _detail if "类别判定不修" in ln.split("|")[5])
_n_todo = sum(1 for ln in _detail if "待办" in ln.split("|")[5])
check("F1 逐条清单 140 行齐全", len(_detail) == 140, len(_detail))
check("F2 清单实际计数 = 已修 67 / 不修 22 / 维护性 51 / 待办 0",
      (_n_fix, _n_keep, _n_maint, _n_todo) == (67, 22, 51, 0),
      (_n_fix, _n_keep, _n_maint, _n_todo))
check("F3 汇总表数字与清单真实计数一致（不是手写死数）",
      "| 已修复 | 67 |" in _led and "| 核实后不修 | 22 |" in _led
      and "| 类别判定不修 | 51 |" in _led, "见汇总表")

print("\n=== 结果: OK=%d FAIL=%d SKIP=%d ===" % (OK, FAIL, SKIP))
sys.exit(0 if FAIL == 0 else 1)
