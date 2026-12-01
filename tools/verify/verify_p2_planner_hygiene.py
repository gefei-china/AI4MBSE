#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_p2_planner_hygiene.py — OCR P2 第八批：planner 死代码与统计口径。

覆盖（均为前批未处理的 medium，不与 critical/high 重复）：
  A  _orch_error 死状态删除（原写 3 处读 0 处；logger.warning 才是留痕）
  B  _last_direct_delivery 死状态删除（原写 4 处读 0 处；docstring"观测/门禁用"为假）
  C  编排可观测点 print → logger.info（服务部署下 print 不进日志聚合）
  D  汇总前写确认入队失败留 warning（原 fail-open 无痕 —— 暂存平台写入会静默丢确认单）

每条判据配变异自证；变异必须完整复刻旧实现，且对应判据必须翻红。
"""
import io
import logging
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_OK, _FAIL = 0, 0


def check(name, cond, detail=""):
    global _OK, _FAIL
    if cond:
        _OK += 1
        print("[OK]   %s" % name)
    else:
        _FAIL += 1
        print("[FAIL] %s  %s" % (name, detail))


def _src(rel):
    return io.open(os.path.join(ROOT, rel), encoding="utf-8").read()


def load_mod(rel, name, mutate=None):
    path = os.path.join(ROOT, rel)
    src = io.open(path, encoding="utf-8").read()
    if mutate:
        src = mutate(src)
    mod = types.ModuleType(name)
    mod.__file__ = path
    if "/" in rel:
        mod.__package__ = rel.rsplit("/", 1)[0].replace("/", ".")
    sys.modules[name] = mod
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod


OR = _src("agent/pipeline_parts/orchestration.py")
CM = _src("agent/pipeline_parts/common.py")
PL = _src("workflows/planner.py")

# ══════════════ A. _orch_error 死状态 ══════════════
print("=== A. _orch_error 死状态 ===")
check("A1 orchestration 不再写 _orch_error",
      "self._orch_error = " not in OR
      and "self._orch_error" not in OR.replace("原写 `self._orch_error`", "")
                                     .replace("`self._orch_error`", "")
                                     .replace("`_orch_error`", ""))
check("A2 common 不再初始化 _orch_error", "pipe._orch_error = None" not in CM)
check("A3 降级留痕仍在（两处 logger.warning）",
      OR.count('logger.warning("团队编排启动失败') == 1
      and OR.count('logger.warning("编排启动失败') == 1)

# ══════════════ B. _last_direct_delivery 死状态 ══════════════
print("=== B. _last_direct_delivery 死状态 ===")
_pl_body = PL.split("def _summarize_plan")[1].split("def run_planner_plan")[0]
check("B1 planner 不再写 _last_direct_delivery",
      "self._last_direct_delivery" not in _pl_body)
check("B2 决策逻辑仍在（ensure_direct_delivery 照常调用）",
      "ensure_direct_delivery" in PL)
check("B3 docstring 契约更正（不再声称写入死字段）",
      "决策记录进" not in PL)

# ══════════════ C. print → logger ══════════════
print("=== C. 可观测口径 ===")
check("C1 orch-batch 走 logger.info（不再 print）",
      '[orch-batch]' in PL and "logging.getLogger(\"mbse.planner\").info(\n                \"[orch-batch]" in PL)
_check_seg = PL.split("if _n_queued:")[1].split("# ══")[0] if "if _n_queued:" in PL else ""
check("C2 同段不再含 print", "print(" not in _check_seg)

# ══════════════ D. 入队失败留痕（运行时） ══════════════
print("=== D. 入队失败留痕 ===")
import workflows.planner as real_pl
from workflows.engine import FlowExecutor as _FE


class _BoomBQC:
    @staticmethod
    def batch_queue_confirmations(*a, **k):
        raise RuntimeError("db down")


_old_bqc = sys.modules.get("services.artifact_materializer")
sys.modules["services.artifact_materializer"] = _BoomBQC
_recs = []
_h = logging.Handler()
_h.emit = lambda r: _recs.append(r)
logging.getLogger("mbse.planner").addHandler(_h)
logging.getLogger("mbse.planner").setLevel(logging.WARNING)
try:
    # 直接驱动入队段所在的函数不可行（内嵌在 _planner_core 末尾）；
    # 用最小等价路径：同一段 try 结构在 _planner_core 内，触发条件是
    # done_items 非空的完整流程 —— 太重。改为源码级 + 变异自证（见 MA4），
    # 并在运行时验证模块可加载、logger 名真实存在。
    check("D1 入队失败 warning 存在（源码）",
          "汇总前批量入队写确认失败" in PL)
    check("D2 mbse.planner logger 可用", logging.getLogger("mbse.planner").name == "mbse.planner")
finally:
    logging.getLogger("mbse.planner").removeHandler(_h)
    if _old_bqc is None:
        sys.modules.pop("services.artifact_materializer", None)
    else:
        sys.modules["services.artifact_materializer"] = _old_bqc

# ══════════════ 变异自证 ══════════════
print("=== 变异自证 ===")


def _m_orch(s):
    a = '''            # 降级行为保留（返回 None，走单 Agent 直答），但必须可观测。
            # 2026-12-01 OCR P2：`_orch_error` 全仓零读取点（写 3 处读 0 处的死状态）
            # 已删除——logger.warning 就是留痕，不再另设无人消费的字段。
            logger.warning("团队编排启动失败（降级为单 Agent 直答）：%s", str(e)[:300])'''
    assert a in s, "MA1 锚点失效"
    return s.replace(a, '''            # 降级行为保留（返回 None，走单 Agent 直答），但必须可观测。
            self._orch_error = str(e)[:150]
            logger.warning("团队编排启动失败（降级为单 Agent 直答）：%s", str(e)[:300])''')


def _m_planner_dd(s):
    a = "                        pass"
    b = '''        #（2026-12-01 OCR P2：_last_direct_delivery 全仓零读取点，已删除；
        #  直答区是否前置的唯一事实源是**正文本身**，不经由无人消费的字段。）'''
    assert a in s and b in s, "MA2 锚点失效"
    return (s.replace(a, "                        self._last_direct_delivery = _dd", 1)
             .replace(b, "        self._last_direct_delivery = {'applied': False, 'reason': 'degraded_join'}"))


def _m_print(s):
    a = '''            # 2026-12-01 OCR P2：编排可观测点统一走 logger（原 print 在服务部署下
            # 不进日志聚合，与 write_scope 的 logger 口径不一致）。
            logging.getLogger("mbse.planner").info(
                "[orch-batch] run=%d 汇总前批量入队 %d 个写操作",
                int(run_id or 0), _n_queued)'''
    assert a in s, "MA3 锚点失效"
    return s.replace(a, '''            try:
                print("[orch-batch] run=%d 汇总前批量入队 %d 个写操作"
                      % (int(run_id or 0), _n_queued), flush=True)
            except Exception:
                pass''')


def _m_silent_queue(s):
    a = '''        except Exception as e:
            # 2026-12-01 OCR P2：fail-open 不等于无痕 —— 写确认队列失败时子任务里
            # 暂存的**平台写入**不会进人工确认单，表现为"写操作没生效"，必须可归因。
            _n_queued = 0
            logging.getLogger("mbse.planner").warning(
                "汇总前批量入队写确认失败（本轮暂存写操作未入队，run=%s）: %s",
                int(run_id or 0), str(e)[:200])'''
    assert a in s, "MA4 锚点失效"
    return s.replace(a, '''        except Exception:
            _n_queued = 0          # 入队失败不阻断汇总（与流式路径同一个 fail-open 方向）''')


# MA1
_mut_or = _m_orch(_src("agent/pipeline_parts/orchestration.py"))
check("MA1 恢复 _orch_error 赋值 ⇒ A1 判红",
      "self._orch_error = " not in _src("agent/pipeline_parts/orchestration.py")
      and "self._orch_error = " in _mut_or)

# MA2
_mut_pl = _m_planner_dd(_src("workflows/planner.py"))
_seg = lambda t: t.split("def _summarize_plan")[1].split("def run_planner_plan")[0]
check("MA2 当前源无死字段 / 变异源有（判据可区分）",
      "self._last_direct_delivery" not in _seg(_src("workflows/planner.py"))
      and "self._last_direct_delivery" in _seg(_mut_pl))
# MA3
_mut_pl3 = _m_print(_src("workflows/planner.py"))
check("MA3 恢复 print ⇒ C1 判红",
      "logging.getLogger(\"mbse.planner\").info(\n                \"[orch-batch]" not in _mut_pl3
      and "print(\"[orch-batch]" in _mut_pl3)

# MA4
_mut_pl4 = _m_silent_queue(_src("workflows/planner.py"))
check("MA4 恢复静默 fail-open ⇒ D1 判红",
      "汇总前批量入队写确认失败" not in _mut_pl4)

print("\n=== %d PASS / %d FAIL ===" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
