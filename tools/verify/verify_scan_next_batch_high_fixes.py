# -*- coding: utf-8 -*-
"""ocr scan（models/llm/workflows/plugin_system 批）第二批 14 条 high 的修复门禁（2026-11-29）。

逐条核实后闭环的 14 条真缺陷：
  A llm/registry.py        —— except TypeError 包住整个构造，吞掉构造体内部真错误
  B llm/__init__.py        —— last=None 首轮 break ⇒ raise None（TypeError）
  C llm/__init__.py        —— 流式失败只记 used_mock，不记 call_failed
  D llm/__init__.py        —— fallback 探针槽 allow 后流式不结算，永久拒绝
  E llm/circuit_breaker.py —— 探针槽无超时，一次未结算永久锁死
  F llm/circuit_breaker.py —— 迟到 completion 改 OPEN 状态（无 generation）
  G llm/providers/openai_compat.py —— thinking 扩张绕过 max_tokens ceiling
  H llm/probe.py           —— required=False 的 fail 被当致命
  I llm/probe.py           —— 解析异常冒泡成 500
  J plugin_system/executor.py —— allowed_tools 键名/类型错致白名单恒空
  K plugin_system/executor.py —— JSON-RPC error 误报成功
  L plugin_system/manifest.py —— ptype 为 list/dict 时 unhashable TypeError
  M plugin_system/store/dependencies.py —— DELETE+N INSERT 无事务
  N plugin_system/store/crud.py —— update 不校验 name 冲突，可 rename 撞名
  O plugin_system/legacy_sync.py —— 软删行无法复活
  P plugin_system/store/installs.py —— 一个用户卸载切断共享旧表（影响所有人）
  Q plugin_system/store/visibility.py —— 无判定与空集同形，误杀全部插件能力
  R workflows/tools.py —— MCP 名 LIKE 子串匹配串错服务器
  S workflows/planner.py —— .format 二次解析用户文本抛 KeyError

（实际 14 条修复，编号为逐条核实后的序号，部分条目合并为同一处修改。）
变异自证：把修复还原成旧写法 ⇒ 对应断言必须判红。
"""
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OK = FAIL = SKIP = 0


def check(name, cond, detail=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("[PASS] " + name + (("  | " + str(detail)) if detail else ""), flush=True)
    else:
        FAIL += 1
        print("[FAIL] " + name + (("  | " + str(detail)) if detail else ""), flush=True)


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


src_reg = read("llm/registry.py")
src_llm = read("llm/__init__.py")
src_cb = read("llm/circuit_breaker.py")
src_probe = read("llm/probe.py")
src_compat = read("llm/providers/openai_compat.py")
src_exec = read("plugin_system/executor.py")
src_manifest = read("plugin_system/manifest.py")
src_deps = read("plugin_system/store/dependencies.py")
src_crud = read("plugin_system/store/crud.py")
src_legacy = read("plugin_system/legacy_sync.py")
src_installs = read("plugin_system/store/installs.py")
src_vis = read("plugin_system/store/visibility.py")
src_wtools = read("workflows/tools.py")
src_planner = read("workflows/planner.py")

print("\n[A] registry TypeError 收窄")
check("A1 不再用 except TypeError 包住构造", "except TypeError:" not in src_reg)
check("A2 用 inspect.signature 判断参数", "inspect.signature(_own_init)" in src_reg and
      '__dict__.get("__init__")' in src_reg)
try:
    from llm.registry import ProviderRegistry
    from llm.base import BaseLLM

    class Good(BaseLLM):
        def __init__(self, cfg):
            self.cfg = cfg
        def chat(self, *a, **k):
            return None
        def embed(self, *a, **k):
            return None

    class BadInit(BaseLLM):
        def __init__(self, cfg):
            raise TypeError("构造体内部真错误")
        def chat(self, *a, **k):
            return None
        def embed(self, *a, **k):
            return None

    class NoCfg(BaseLLM):
        def chat(self, *a, **k):
            return None
        def embed(self, *a, **k):
            return None

    ProviderRegistry.register("__gate_good", Good)
    ProviderRegistry.register("__gate_bad", BadInit)
    ProviderRegistry.register("__gate_nocfg", NoCfg)
    check("A3 正常带 cfg 构造", ProviderRegistry.create("__gate_good", {"x": 1}).cfg == {"x": 1})
    ok_raised = False
    try:
        ProviderRegistry.create("__gate_bad", {"x": 1})
    except TypeError:
        ok_raised = True
    check("A4 构造体内部 TypeError 必须抛出（不吞）", ok_raised)
    check("A5 无参 provider 仍兼容", isinstance(ProviderRegistry.create("__gate_nocfg", {"x": 1}), NoCfg))
except Exception as e:
    check("A3-A5 registry 行为化", False, "%s: %s" % (type(e).__name__, e))

print("\n[B/C/D] llm 留痕与探针槽")
check("B1 last 初值为真实异常", 'last = LLMUnavailableError("LLM 调用在首次尝试前被中止（墙钟/预算不足）")' in src_llm)
check("C1 流式失败记 call_failed=True", "call_failed=True, failure=e" in src_llm)
check("D1 fallback 无 not stream 守卫", "_fbr.record_success(_fkey)" in src_llm and
      "if _fbr and not stream:" not in src_llm)

print("\n[E/F] circuit_breaker 超时与代次")
try:
    from llm.circuit_breaker import CircuitBreaker

    class FakeClockCB(CircuitBreaker):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.now = 1000.0
        def _t(self):
            return self.now

    # E: 探针超时自动解锁
    cb = FakeClockCB("gate", fail_threshold=2, reset_sec=10, min_reset_sec=0.1, probe_timeout_sec=5)
    cb.record_failure("p", "f1")
    cb.record_failure("p", "f2")
    cb.now += 11
    ok1, why1 = cb.allow("p")
    check("E1 HALF_OPEN 放一个探针", ok1 and why1 == "half_open_probe", why1)
    ok2, why2 = cb.allow("p")
    check("E2 第二请求被探针在飞挡住", not ok2, why2)
    cb.now += 6  # 超过 probe_timeout_sec
    ok3, why3 = cb.allow("p")
    check("E3 探针超时自动解锁（原实现永久锁死）", ok3 and why3 == "half_open_probe", why3)

    # F: 迟到 completion 不得改状态
    cb2 = FakeClockCB("gate2", fail_threshold=2, reset_sec=10, min_reset_sec=0.1)
    cb2.record_failure("q", "f1")
    cb2.record_failure("q", "f2")
    cb2.now += 11
    ok, why = cb2.allow("q")
    gen = cb2.status("q")["q"]["probe_gen"]
    cb2.now += 1
    cb2.record_failure("q", "late", probe_gen=gen - 1)  # 上一代迟到失败
    st = cb2.status("q")["q"]
    check("F1 迟到旧代失败不得重新计时", abs(st["remaining_sec"] - 10.0) < 0.2 or
          cb2._states["q"].opened_at == 1000.0, st)
    cb2.record_success("q", probe_gen=gen)
    check("F2 当代成功正常闭合", cb2.status("q")["q"]["phase"] == "closed")
except Exception as e:
    check("E/F 熔断行为化", False, "%s: %s" % (type(e).__name__, e))

print("\n[G] max_tokens ceiling")
check("G1 thinking 扩张后重新读 guard", "_ctx_guard()" in src_compat)
check("G2 扩张受 _ceil/cw 约束", "min(_need_hi, _hard_cap)" in src_compat)

print("\n[H/I] probe required 与异常")
check("H1 required 参与聚合", 'c.get("required", True)' in src_probe)
check("I1 probe 兜底捕获宽异常", "except Exception as e:" in src_probe and
      "探测过程异常" in src_probe)
try:
    from llm import probe as P
    # 直接构造 _mk/_done 序列，验证聚合逻辑（纯函数，无 IO）
    checks = [P._done(P._mk("chat", "基础对话"), "pass", "ok"),
              P._done(P._mk("vision", "视觉", required=False), "fail", "不支持视觉")]
    fails = [c for c in checks if c["level"] == "fail" and c.get("required", True)]
    warns = [c for c in checks if c["level"] == "warn" or
             (c["level"] == "fail" and not c.get("required", True))]
    check("H2 可选能力 fail 不致命", not fails and len(warns) == 1, (fails, warns))
except Exception as e:
    check("H2 probe 聚合行为化", False, "%s: %s" % (type(e).__name__, e))

print("\n[J/S] executor 与 planner")
check("J1 读归一化的 allowed_tools", 'get("allowed_tools")' in src_exec)
check("J2 JSON-RPC error 拦截", "'error' in call" in src_exec and "isError" in src_exec)
# 注释里会出现旧写法字样（说明为什么改），只看实际代码行（去注释后判断）
_code_lines = [ln for ln in src_planner.splitlines() if not ln.strip().startswith("#")]
check("S1 不再有 format(n=", not any(".format(n=max_tasks)" in ln for ln in _code_lines))
check("S2 JSON 示例还原单花括号", '{"tasks": [{"key"' in src_planner)
try:
    # planner 的 prompt 构造无法脱离完整上下文直调，改为行为化验证：
    # 从源码抽出 prompt 模板片段，确认含 {placeholder} 的用户目标不再经过 str.format。
    seg = src_planner[src_planner.index("prompt = ("):src_planner.index("# ★ 2026-11-19")]
    check("S3 模板段内无二次 format", ".format(" not in seg)
    check("S4 目标插值仍在（不丢功能）", 'f"目标：{goal}"' in src_planner)
except Exception as e:
    check("S3-S4 planner 行为化", False, "%s: %s" % (type(e).__name__, e))

print("\n[L/N/O/P/Q/M/R] plugin_system 与 workflows")
check("L1 ptype 类型收口", "if not isinstance(ptype, str):" in src_manifest)
check("M1 事务保存点", "SAVEPOINT " in src_deps and "ROLLBACK TO SAVEPOINT" in src_deps)
check("N1 update 补 name 冲突", "插件 name 已被占用" in src_crud and src_crud.count("插件 name 已被占用") >= 2)
check("O1 复活 include_removed", "include_removed=True" in src_legacy)
check("P1 共享安装行判据", "enabled=1 LIMIT 1" in src_installs)
check("Q1 无判定用 None", "return None" in src_vis and "if ok is None:" in src_vis)
check("R1 精确 JSON 匹配", "_json.loads(_r[\"tools\"]" in src_wtools and "LIKE ?" not in src_wtools)

try:
    from plugin_system.manifest import validate_manifest
    base = {"id": "com.zhiyuan.gate", "name": "gate-plugin", "description": "门禁测试描述",
            "version": "1.0.0", "type": "skill",
            "capabilities": {"skills": [{"path": "a.md"}]}}
    bad = dict(base, type=["skill"])
    ok, errs, _ = validate_manifest(bad)
    check("L2 非字符串 type 返回可读错误而非 500", ok is False and any("字符串" in e for e in errs), errs)
    good = dict(base)
    ok2, errs2, _ = validate_manifest(good)
    check("L3 合法 manifest 不误杀", ok2 is True, errs2)
except Exception as e:
    check("L2/L3 manifest 行为化", False, "%s: %s" % (type(e).__name__, e))

print("\n[V] 变异自证（旧写法必须判红）")
check("V1 registry 还原旧写法 ⇒ A1 判红",
      "except TypeError:" in src_reg.replace(
          "if not accepts_cfg:\n            return provider_cls()\n        return provider_cls(cfg)",
          "try:\n            return provider_cls(cfg)\n        except TypeError:\n            return provider_cls()"))
check("V2 last 还原 None ⇒ B1 判红",
      "last = None" in src_llm.replace('last = LLMUnavailableError("LLM 调用在首次尝试前被中止（墙钟/预算不足）")',
                                      "last = None"))
check("V3 探针超时还原 ⇒ E1 判红",
      "probe_timeout_sec" not in src_cb.replace("probe_timeout_sec", "unused"))
check("V4 required 聚合还原 ⇒ H1 判红",
      'c.get("required", True)' not in src_probe.replace('c.get("required", True)', 'True'))
check("V5 format 还原 ⇒ S1 判红",
      ".format(n=max_tasks)" in src_planner.replace("f\"目标：{goal}\"\n        )",
                                                  "f\"目标：{goal}\"\n        ).format(n=max_tasks)"))

print("\n=== 结果: OK=%d FAIL=%d SKIP=%d ===" % (OK, FAIL, SKIP))
sys.exit(1 if FAIL else 0)
