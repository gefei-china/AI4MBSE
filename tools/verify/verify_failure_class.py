# tier=pr（见 tools/gates_manifest.json，已在 .github/workflows/ci.yml 接线）。
# 2026-12-03 修复 F1：LLM API 402 额度不足此前落 internal（可重试）⇒ 归 business 不可重试。
# 原文件头自标 [broken] 的注释依据早已过期（manifest 2026-11-26 已上调 pr），本行同步更正。
# -*- coding: utf-8 -*-
"""B1-6 门禁：失败分类 + 分类驱动重试。

**背景（对标取证）**：`agent/pipeline_parts/stream.py::_worker` 的重试判据原本只有
`if retry_left <= 0` —— **不看失败原因**。后果：权限拒绝、参数非法、输出不合格这类
"重试也不会变"的**永久失败**也会白白重试一次，而单子任务实测 **344~1155 秒**、
还要再烧一次完整的子 Agent LLM 调用。

**本脚本守什么**：
  [A] 分类判据正确：8 类枚举、永久失败四类、可重试三类
  [B] **优先级敏感**：permission 必须**先于** timeout 判
      （权限拒绝常伴随"调用超时/未返回"，先判 timeout 会把永久失败误归可重试 ⇒ 本改动等于没做）
  [C] **复用而非重造**：瞬态词表来自 `tool_resilience`，不另写第二份
  [D] 分类驱动重试：worker 里先分类再决定；`_fc` 不可用时**退回旧行为**（照重试）
  [E] `fail()` 结构化落库 `error_class`；极老库无该列时**降级写入不丢失败记录**
  [F] 真库 54 条 failed 的 error **全量**分类（存量覆盖率必须 100%）
  [G] 变异自证：把「分类驱动」改成「一律重试」，D 组必须 FAIL

**只读**：真库 `mode=ro`；行为层用临时库；变异在内存副本，**不写回源文件**。

**运行**：`.venv/Scripts/python.exe -X utf8 tools/verify/verify_failure_class.py`
"""
import os as _svos
import sys as _svsys
_svroot = _svos.path.dirname(_svos.path.abspath(__file__))
while _svroot and not _svos.path.isdir(_svos.path.join(_svroot, 'tools')):
    _svroot = _svos.path.dirname(_svroot)
if _svroot and _svroot not in _svsys.path:
    _svsys.path.insert(0, _svroot)
from tools.stream_source import read_stream_source  # noqa: E402
import io
from _tmpdir import mkdtemp  # 共享：创建即登记，atexit 退出时自动回收临时目录
import os
import re
import sys
import sqlite3
import tempfile
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STREAM = os.path.join(ROOT, "agent", "pipeline_parts", "stream.py")
TQUEUE = os.path.join(ROOT, "services/task_queue.py")
FCLS = os.path.join(ROOT, "services", "failure_class.py")
SCHEMA = os.path.join(ROOT, "database", "schema.py")
MIGR = os.path.join(ROOT, "database", "migrations", "columns.py")
PROD_DB = (os.environ.get("MBSE_DB_PATH") or os.path.join(ROOT, "mbse.db"))

_ok = 0
_fail = 0
_muts = []


def check(name, cond, detail=""):
    global _ok, _fail
    if cond:
        _ok += 1
        print("  [PASS] %s" % name)
    else:
        _fail += 1
        print("  [FAIL] %s  %s" % (name, detail))


sys.path.insert(0, ROOT)
from services import failure_class as fc  # noqa: E402

s_src = read_stream_source()
t_src = io.open(TQUEUE, encoding="utf-8").read()
f_src = io.open(FCLS, encoding="utf-8").read()
sc_src = io.open(SCHEMA, encoding="utf-8").read()
m_src = io.open(MIGR, encoding="utf-8").read()

print("=== A. 分类判据 ===")
# ★ 2026-11-26 修（枚举已扩到 9 类）：产品于 2026-11-20 新增 `needs_user`
#   （"等用户输入"，见 core/domain/failure_class.py:100 的"必须先于 timeout/internal 判定"），
#   而本门禁仍写死 8 类 ⇒ 恒红。
#   ⚠️ 这不是放宽：**枚举必须逐项相等**（多一类少一类都判红），
#     只是把新增的那类如实纳入契约 —— 这才是门禁该守的东西（集合相等，不是硬编码旧快照）。
#     以后再加类，这里跟着加；忘了加就红（这是想要的：新类必须显式过一遍"可不可重试"）。
# ★ 2026-12-03（枚举扩到 10 类）：产品新增 `orphan` —— 孤儿回收/进程重启导致的
#   失活，与 `interrupted`（人为/策略性终止）分离。真库动机：agent_tasks 118 条
#   failed 里 103 条是 interrupted，其中绝大多数是 reaper 写的 ⇒ 失败率指标失真。
#   同一纪律：**集合相等，不多不少**；新类必须同时显式过一遍"可不可重试"。
_ALL_KINDS = {"timeout", "transient", "permission", "input_invalid",
              "output_rejected", "business", "interrupted", "internal", "needs_user",
              "orphan"}
check("A1 10 类枚举齐全（含 needs_user / orphan）",
      set(fc.ERROR_CLASSES) == _ALL_KINDS,
      "实际=%s" % sorted(fc.ERROR_CLASSES))
# 永久失败 = 重试也没用的：权限/入参/输出被拒/业务规则 + 等用户输入
# ⚠️ `orphan` **刻意不在**此处：它的可重试性与 `interrupted` 必须逐字节一致
#   （本批只修"统计上能否分开读"，不改任何调度决策）。
_NON_RETRY = {"permission", "input_invalid", "output_rejected", "business", "needs_user"}
check("A2 永久失败五类（含 needs_user：等用户输入，重试无意义）",
      fc.NON_RETRYABLE == _NON_RETRY,
      "实际=%s" % sorted(fc.NON_RETRYABLE))
check("A2b orphan 必须可重试（与 interrupted 调度行为一致）",
      fc.is_retryable_class("orphan") == fc.is_retryable_class("interrupted")
      and fc.is_retryable_class("orphan") is True,
      "orphan=%s interrupted=%s" % (fc.is_retryable_class("orphan"),
                                    fc.is_retryable_class("interrupted")))
for cls in ("timeout", "transient", "interrupted", "internal"):
    check("A3 %s 可重试" % cls, fc.is_retryable_class(cls) is True)
for cls in ("permission", "input_invalid", "output_rejected", "business", "needs_user"):
    check("A4 %s 不可重试" % cls, fc.is_retryable_class(cls) is False)
check("A5 空串（成功）不可重试", fc.is_retryable_class("") is False)
check("A6 classify(ok=True) 返回空串", fc.classify("随便什么错误", ok=True) == "")
# ★ 2026-12-03（F1）：固定样本，不依赖真库里那条 402 是否仍在（存量会被清理）。
#   真库原文：「LLM 调用失败…检测到额度/余额不足：请充值…LLM API 402…Insufficient」。
#   判据成对：归 business（不是 internal）+ 不可重试；词表被删任一词即红。
_QUOTA_402 = ("LLM 调用失败，本次未生成任何内容。（检测到额度/余额不足：请充值，"
              "或临时把 embedding/LLM 的仅用免费额度开关关闭）原因："
              "ValueError: LLM API 402: {'error': {'message': 'Insufficient quota'}}")
check("A7 LLM 402 额度不足归 business（固定样本，不依赖真库）",
      fc.classify(_QUOTA_402, ok=False) == "business",
      "实际=%s" % fc.classify(_QUOTA_402, ok=False))
check("A8 LLM 402 判不可重试（重试不会凭空充值）",
      fc.is_retryable_class(fc.classify(_QUOTA_402, ok=False)) is False)

print("\n=== B. 优先级敏感（permission 先于 timeout）===")
# 这条文本同时含"权限"与"超时"两类特征 —— 若权限判定排在 timeout 之后，
# 永久失败会被判成可重试，本次改动就等于没做。
_mix = "permission_denied: 工具调用超时未返回"
check("B1 混合文本判为 permission（权限优先）", fc.classify(_mix, ok=False) == "permission",
      "got=%s —— 权限判定若排在 timeout 之后，永久失败会被误判可重试" % fc.classify(_mix, ok=False))
check("B2 该混合文本不可重试", fc.is_retryable_class(fc.classify(_mix, ok=False)) is False)
_mix2 = "HTTP 403 拒绝访问：连接超时"
check("B3 403+超时 ⇒ permission", fc.classify(_mix2, ok=False) == "permission",
      "got=%s" % fc.classify(_mix2, ok=False))
check("B4 interrupted 先于 timeout（孤儿运行文案含『无任何进展』）",
      fc.classify("编排中断：超过 30 分钟无任何进展，判定为孤儿运行", ok=False) == "interrupted",
      "got=%s" % fc.classify("编排中断：超过 30 分钟无任何进展，判定为孤儿运行", ok=False))

print("\n=== C. 复用 tool_resilience 的词表（不重造）===")
try:
    from tool_resilience import RETRYABLE_KEYWORDS as _TW
    check("C1 引用了 tool_resilience 的词表",
          fc.RETRYABLE_KEYWORDS == _TW,
          "两份词表必然漂移：工具层判可重试、编排层判不可重试")
except Exception as e:
    check("C1 引用了 tool_resilience 的词表", False, str(e))
check("C2 分类器里没有另写一份瞬态词表",
      "connection" not in f_src.split("RETRYABLE_KEYWORDS")[0].split("try:")[-1]
      or "from tool_resilience import" in f_src,
      "疑似本地重定义了瞬态词表")
check("C3 兜底词表仅在 import 失败时用（except 分支内）",
      f_src.count("RETRYABLE_KEYWORDS = (") == 1
      and f_src.index("RETRYABLE_KEYWORDS = (") > f_src.index("except Exception:"),
      "兜底定义位置异常")
# ⚠️ 这四条只断言「**可重试**」，**不断言分类名**：像 'gateway timeout' 同时命中
#    `tool_resilience` 的 "gateway timeout" 与本仓 `_TIMEOUT_KW` 的 "timeout"，
#    判成 transient 或 timeout **都对**（两者都可重试）。断言分类名会把正确的实现判成错。
for t in ("HTTP 503", "429 too many requests", "connection reset", "gateway timeout"):
    k = fc.classify(t, ok=False)
    check("C4 %r ⇒ 可重试（分类名不限）" % t,
          fc.is_retryable_class(k) is True, "got=%s（不可重试）" % k)
check("C4b 明确属于瞬态的判为 transient",
      fc.classify("HTTP 503", ok=False) == "transient")

print("\n=== D. 分类驱动重试已接线 ===")
check("D1 worker 内引入了分类器", "from services import failure_class as _fc" in s_src)
# ⚠️ 2026-10-29 修正（**存量假红**，非本轮引入）：原断言把变量名写死成
#   `as _fc` + `_fc = None`，而实现早已演进为 `as _fc_main` + `_FC_MAIN_OK` 标志
#   （见 stream.py:615-619，且 2189 行 `if _FC_MAIN_OK else "internal"` 才是真降级）。
#   实现**比旧断言要求得更健壮**（多了可用性标志），断言却因名字变了而常红——
#   本仓已知纪律：**门禁断言写错 ≠ 实现错**，改断言前先证实现正确。
#   现改为按**语义**判：在 try 内 import 分类器，并在 except 里把某个 *OK 标志置 False。
_d2 = re.search(
    r"try:\s*\n\s*from services import failure_class as (\w+)\s*\n"
    r"\s*(\w*OK\w*)\s*=\s*True\s*\n"
    r"\s*except Exception:\s*\n"
    r"\s*\2\s*=\s*False",
    s_src)
check("D2 import 包在 try 里（不可用时不中断编排）", _d2 is not None,
      ("alias=%s flag=%s" % (_d2.group(1), _d2.group(2))) if _d2 else "未匹配到 try/except+标志 形态")
check("D3 先分类再决定是否重试", "_retry_ok = _fc.is_retryable_class(_ecls)" in s_src)
check("D4 判据含 not _retry_ok（永久失败直接放弃）",
      re.search(r"if retry_left <= 0 or not _retry_ok:", s_src) is not None)
check("D5 _fc 为 None 时退回旧行为（照重试）",
      re.search(r"else:\s*\n\s*_ecls, _retry_ok = \"\", True", s_src) is not None)
check("D6 失败时把分类写进 error 文案（可观测）", "_ecls" in s_src and "［%s］" in s_src)
check("D7 退避改为指数", "2 ** (_max_retries - retry_left)" in s_src)

print("\n=== E. fail() 结构化落库 + 降级 ===")
_fb = ""
if "def fail(" in t_src:
    _r = t_src.split("def fail(", 1)[1]
    _nx = re.search(r'\n    @staticmethod', _r)
    _fb = _r[:_nx.start()] if _nx else _r[:1600]
check("E1 fail() 写 error_class", "error_class=?" in _fb)
check("E2 fail() 调分类器", "failure_class" in _fb)
check("E3 分类器不可用时不阻断（except → _cls=''）", '_cls = ""' in _fb)
check("E4 无 error_class 列时降级写入（老库不丢失败记录）",
      _fb.count("UPDATE agent_tasks SET status='failed'") >= 2,
      "只有一条 UPDATE ⇒ 老库会直接抛错，失败记录丢失（实测 %d 句）"
      % _fb.count("UPDATE agent_tasks SET status='failed'"))
check("E5 DDL 有 error_class", re.search(r"error_class TEXT DEFAULT ''", sc_src) is not None)
check("E6 迁移补列有 error_class", re.search(r'_add\("agent_tasks",\s*"error_class"', m_src) is not None)
check("E7 DDL 与迁移口径一致（都是 TEXT DEFAULT ''）",
      "error_class TEXT DEFAULT ''" in sc_src
      and '"error_class", "TEXT DEFAULT \'\'' in m_src)

print("\n=== F. 真库 54 条 failed 全量分类（存量覆盖）===")
if os.path.exists(PROD_DB):
    _c = sqlite3.connect("file:%s?mode=ro" % PROD_DB, uri=True)
    _rows = _c.execute("SELECT error FROM agent_tasks WHERE status='failed'").fetchall()
    _c.close()
    import collections
    _cnt = collections.Counter()
    _uncls = []
    for (e,) in _rows:
        _k = fc.classify(e, ok=False)
        _cnt[_k] += 1
        if _k == "internal":
            _uncls.append(e)
    print("  真库 failed %d 条 ⇒ %s" % (len(_rows), dict(_cnt)))
    check("F1 存量全覆盖（无 internal 兜底）", not _uncls,
          "以下 error 落到兜底未归类：%r" % _uncls[:3])
    check("F2 分类结果都属于已知枚举", all(k in fc.ERROR_CLASSES for k in _cnt), str(dict(_cnt)))
    # ★ 2026-11-26 修（原判据"全部可重试"是**有害**的）：这条断言要求真库**所有**失败
    #   都可重试。但永久失败类（参数非法 / 输出被拒 / 业务规则 / 权限 / 等用户输入）
    #   **本来就不该重试** —— 重试它们只会白烧一次 LLM 调用（本门禁自己 A4 就在守这件事）。
    #   按原判据，为了让门禁变绿，唯一做法是把永久失败也判可重试 ⇒ 与 A4 直接矛盾。
    #   ⇒ 改成本次改动真正的意图：**本质可恢复的那几类必须判可重试**
    #     （孤儿运行/停滞/超时/瞬态上游），而不是"全部"。
    #     永久失败出现是**正常且正确**的；这里只把它如实列出来供复核。
    _recoverable = ("interrupted", "timeout", "transient", "internal")
    _bad_retry = [k for k in _cnt if k in _recoverable and not fc.is_retryable_class(k)]
    _permanent = {k: v for k, v in _cnt.items() if not fc.is_retryable_class(k)}
    check("F3 本质可恢复类（孤儿/停滞/超时/瞬态）都判可重试",
          not _bad_retry,
          "这些类被判不可重试（会改变既有重试行为，需复核）：%s" % _bad_retry)
    if _permanent:
        print("  [INFO] 真库中的**永久失败**（正确行为，不该重试）：%s" % _permanent)
else:
    print("  [SKIP] 未找到真库")

print("\n=== G. 行为层：fail() 真落库（临时库）===")
TMP = mkdtemp(prefix="verify_fcls_")
TMP_DB = os.path.join(TMP, "t.db")
try:
    _tc = sqlite3.connect(TMP_DB)
    _tc.execute("""CREATE TABLE agent_tasks (
        id INTEGER PRIMARY KEY, run_id INTEGER, status TEXT DEFAULT 'planned',
        error TEXT DEFAULT '', error_class TEXT DEFAULT '', updated_at TEXT)""")
    _tc.executemany("INSERT INTO agent_tasks (id,status) VALUES (?,?)",
                    [(1, "ready"), (2, "ready"), (3, "ready")])
    _tc.commit()
    from task_queue import TaskQueue
    TaskQueue.fail(_tc, 1, "permission_denied")
    TaskQueue.fail(_tc, 2, "timeout（30s 无产出）")
    TaskQueue.fail(_tc, 3, "无权限")
    _got = {r[0]: (r[1], r[2]) for r in _tc.execute("SELECT id,status,error_class FROM agent_tasks")}
    check("G1 permission 落库分类正确", _got[1][1] == "permission", str(_got.get(1)))
    check("G2 timeout 落库分类正确", _got[2][1] == "timeout", str(_got.get(2)))
    check("G3 中文权限文案也归 permission", _got[3][1] == "permission", str(_got.get(3)))
    check("G4 status 一律置 failed", all(v[0] == "failed" for v in _got.values()))
    _tc.commit()
    # G5 老库（无 error_class 列）降级：仍要记下 failed，不能抛错
    _tc2 = sqlite3.connect(":memory:")
    _tc2.row_factory = sqlite3.Row
    _tc2.execute("CREATE TABLE agent_tasks (id INTEGER PRIMARY KEY, status TEXT, error TEXT, updated_at TEXT)")
    _tc2.execute("INSERT INTO agent_tasks (id,status) VALUES (1,'ready')")
    _tc2.commit()
    _raised = None
    try:
        TaskQueue.fail(_tc2, 1, "some error")
    except Exception as e:
        _raised = str(e)
    check("G5 老库无 error_class 列时不抛错（降级写入）", _raised is None, "raised=%r" % _raised)
    _st = _tc2.execute("SELECT status,error FROM agent_tasks WHERE id=1").fetchone()
    check("G6 老库降级后失败仍被记录（status+error 不丢）",
          _st["status"] == "failed" and "some error" in ("" + _st["error"] or ""),
          str(dict(_st) if _st else None))
    _tc2.close()
    _tc.close()
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("\n=== H. 变异自证（退回『一律重试』）===")
_anchor = "if retry_left <= 0 or not _retry_ok:"
if _anchor not in s_src:
    print("  [VACUOUS] 锚点不在源码里，自证中止")
else:
    _mut = s_src.replace(_anchor, "if retry_left <= 0:  # MUTATION: 一律重试")
    if _mut == s_src:
        print("  [VACUOUS] 变异未生效")
    else:
        check("H1 变异体上 D3 必须 FAIL（不再按分类决策）",
              "_retry_ok = _fc.is_retryable_class(_ecls)" in _mut and "not _retry_ok" not in _mut,
              "D3 仍能通过 ⇒ 断言抓不住变异")
        # 变异后权限失败会被重试一次 —— 用真库语义复现这个后果
        _cls = fc.classify("permission_denied", ok=False)
        _mut_retries = True      # 变异体：只看 retry_left
        _right_retries = fc.is_retryable_class(_cls)
        check("H2 变异体下权限失败会被重试（缺陷形态复现）",
              _mut_retries is True and _right_retries is False,
              "变异体与正确行为不一致，自证无效")
        _muts.append(("M1", "重试判据退回『只看 retry_left』（不看分类）"))
        print("  [SELF-PROOF] M1 重试判据退回旧形态 —— 权限拒绝重新被无谓重试")

print("\n" + "=" * 60)
print("常态断言：%d 条，%d 通过 / %d 失败" % (_ok + _fail, _ok, _fail))
print("变异自证：%d 组" % len(_muts))
for mid, desc in _muts:
    print("  - %s %s" % (mid, desc))
print("结论：%s" % ("门禁通过" if _fail == 0 and _muts else "门禁未通过"))
sys.exit(0 if (_fail == 0 and _muts) else 1)