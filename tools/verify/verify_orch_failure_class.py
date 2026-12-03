# CI-OPTIONAL: 2026-11-05 干净克隆+空库实测红 ⇒ 降 local。F 段断言「真库 agent_tasks 有 failed 记录并可按 error_class 分解」；空库无失败样本
"""S5 门禁：编排失败必须可按类别分解，且孤儿回收不能因缺列而整体失败（2026-10-29）。

## 要防的三件事

1. **失败率不可分解**：实测（真库）全量 65 条 `agent_tasks.failed` 里
   **57 条（87.7%）** 是「孤儿运行回收」（进程重启导致失活），
   而 `error_class` 填充率只有 **2/65 = 3%** ⇒「编排子任务失败率 20.6%」
   这个数字**无法拆解**，读起来像"编排逻辑不可靠"，实际绝大多数是宿主重启的副产品。
   `failure_class` 早已把 `interrupted` 与 `timeout` 分开（一个是宿主挂了、
   一个是逻辑停滞），缺的只是那条 UPDATE 没把结果写进列——「能力在、没接线」。

2. **补归因却把回收搞挂**（本轮自己差点引入）：如果无条件写 `error_class=?`，
   极老库无该列时会抛 `no such column` ⇒ **整批孤儿一条都收不掉**
   （僵尸任务永久堆积）。这比"少一列归因"严重得多 ⇒ 必须有降级路径。

3. **分类编造**：分类器不可用时应留空，不能写个猜出来的类别。

## 污染
全部在独立临时库上跑，不碰生产库。
"""
from __future__ import annotations

import importlib
import os
import sqlite3
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
os.chdir(_ROOT)

_PASS, _FAIL = [], []


def check(name, cond, detail=""):
    (_PASS if cond else _FAIL).append(name)
    print("  %s %s%s" % ("PASS" if cond else "FAIL", name,
                         ("  <- " + str(detail)) if detail else ""), flush=True)


_TMP = os.path.join(_ROOT, "tmp", "_s5_gate.db")


def _fresh_db(with_error_class=True):
    if os.path.exists(_TMP):
        os.remove(_TMP)
    os.environ["MBSE_DB_PATH"] = os.path.abspath(_TMP)
    import database
    importlib.reload(database)
    con = database.get_db()
    cols = ("id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, task_key TEXT, title TEXT,"
            " agent_id TEXT, status TEXT, error TEXT, conversation_id INTEGER,"
            " updated_at TEXT DEFAULT CURRENT_TIMESTAMP, retry_count INTEGER DEFAULT 0"
            + (", error_class TEXT" if with_error_class else ""))
    con.execute("CREATE TABLE agent_tasks (%s)" % cols)
    con.execute("INSERT INTO agent_tasks (run_id,task_key,title,agent_id,status,updated_at)"
                " VALUES (999,'t1','孤儿','a1','running',datetime('now','-40 minutes'))")
    con.commit()
    import core.run_registry as RR
    importlib.reload(RR)
    return con, RR


print("== A 分类器对孤儿原因的判定（不自己发明类别）==")
from services.failure_class import classify, classify_terminal, ERROR_CLASSES   # noqa: E402
orphan = ("编排中断：超过 30 分钟无任何进展，判定为孤儿运行"
          "（进程重启或执行线程丢失），已保留上下文可重跑")
# ★ 2026-12-03（语义升级，非放宽）：孤儿**不再**与人为取消同归 interrupted。
#   A1 保留「纯文本分类器」的既有判定（词表不变，timeout 仍单列），
#   A1b 新增「终态归因」口径：带 origin="orphan" ⇒ orphan。
#   两者**故意并存**：`classify()` 只看文本（上层拿不到 origin 时仍用它），
#   `classify_terminal()` 才是写 error_class 的唯一真源。
check("A1 孤儿原因文本 → interrupted（纯文本分类器口径不变）",
      classify(orphan, ok=False) == "interrupted", classify(orphan, ok=False))
check("A1b ★终态归因(origin=orphan) → orphan（与人为取消分离）",
      classify_terminal("failed", orphan, origin="orphan") == "orphan",
      classify_terminal("failed", orphan, origin="orphan"))
check("A1c 反向：无 origin 时仍判 interrupted（不误伤用户取消）",
      classify_terminal("cancelled", "用户取消") == "interrupted",
      classify_terminal("cancelled", "用户取消"))
check("A2 interrupted 是合法枚举", "interrupted" in ERROR_CLASSES)
check("A2b orphan 是合法枚举（新增类必须显式进 ERROR_CLASSES）",
      "orphan" in ERROR_CLASSES)
check("A3 与 timeout 区分开（不同源）", classify("timeout", ok=False) == "timeout")

print()
print("== B 端到端：孤儿回收必须写 error_class ==")
con, RR = _fresh_db(with_error_class=True)
out = RR.reap_orphans(con)
row = con.execute("SELECT status, error_class, error FROM agent_tasks WHERE run_id=999").fetchone()
check("B1 任务已被回收", out.get("reaped") == 1, out)
check("B2 状态为 failed", row[0] == "failed", row[0])
# ★ 2026-12-03：原期望是 interrupted —— 那正是被修掉的失真本身
#   （孤儿回收被记成"人为取消"，把进程重启次数读成编排失败率）。
check("B3 error_class 落为 orphan（不再与人为取消混类）",
      row[1] == "orphan", row[1])
check("B4 error 文本保留（未丢原因）", "孤儿运行" in (row[2] or ""))
check("B5 返回值里回带类别（可观测）", out.get("error_class") == "orphan", out.get("error_class"))
con.close()

print()
print("== C 关键负例：老库无 error_class 列时必须降级，而不是整批收不掉 ==")
con2, RR2 = _fresh_db(with_error_class=False)
out2 = RR2.reap_orphans(con2)
row2 = con2.execute("SELECT status, error FROM agent_tasks WHERE run_id=999").fetchone()
check("C1 仍成功回收（不因缺列失败）", out2.get("reaped") == 1, out2)
check("C2 状态仍置 failed", row2[0] == "failed", row2[0])
check("C3 error 文本仍写入", "孤儿运行" in (row2[1] or ""))
check("C4 未报错退出", not out2.get("error"), out2.get("error"))
con2.close()

print()
print("== D 源码级：降级路径与接线都在 ==")
src = open(os.path.join(_ROOT, "core", "run_registry.py"), encoding="utf-8").read()
code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
check("D1 调用了 failure_class 分类器（方向正确的域层入口）",
      "from core.domain.failure_class import classify_terminal" in code)
# ★ 2026-12-03：原锚点写的是 `from services.failure_class import classify` ——
#   那是 2026-11-25 P1 下沉**之前**的路径。下沉后 core 层正确地从
#   `core.domain.*` 取，而本门禁仍按旧路径比对 ⇒ 长期假红（"调用了分类器"明明在）。
#   顺便把**真正该守的不变量**也写上：core 不得反向依赖 services（上层）。
check("D1b core 层不得反向 import services（方向不变量）",
      "from services.failure_class" not in code
      and "import services.failure_class" not in code)
check("D2 UPDATE 带 error_class 列", "error_class=?" in code)
check("D3 有降级分支（不带 error_class 的 UPDATE）",
      code.count("UPDATE agent_tasks SET status='failed'") >= 2,
      code.count("UPDATE agent_tasks SET status='failed'"))
check("D4 分类失败不阻断（except 留空）", "_ek = \"\"" in code or "_ek = ''" in code)

print()
print("== E task_queue.fail 口径一致（同一词表，不另造）==")
tq = open(os.path.join(_ROOT, "services/task_queue.py"), encoding="utf-8").read()
check("E1 fail() 也调同一分类器", "from services import failure_class" in tq)
check("E2 fail() 也写 error_class", "error_class=?" in tq)
check("E3 fail() 也有降级", tq.count("status='failed'") >= 2, tq.count("status='failed'"))

print()
print("== F 真实库：可按 error_class 分解（证明这个维度有意义）==")
# ⚠️ 2026-11-05：此处**故意不跟随 MBSE_DB_PATH**（真库金标，见 agent_archive 同款注释）。
_db = os.path.join(_ROOT, "mbse.db")
if not os.path.isfile(_db):
    check("F 库存在", False, _db)
else:
    c2 = sqlite3.connect(f"file:{_db}?mode=ro", uri=True)
    rows = list(c2.execute(
        "SELECT COALESCE(NULLIF(error_class,''),'(未分类)') k, COUNT(*) n"
        " FROM agent_tasks WHERE status='failed' GROUP BY 1 ORDER BY n DESC"))
    tot = sum(n for _, n in rows)
    c2.close()
    print("  全量 failed 分类分布：" + "；".join("%s=%d" % (k, n) for k, n in rows))
    check("F1 存在 failed 记录", tot > 0, tot)
    if tot:
        unc = dict(rows).get("(未分类)", 0)
        print("  未分类占比 %.1f%%（修复前为 96.9%%：63/65）" % (unc * 100.0 / tot))
        # ★ 2026-11-17 **判据反转**：原判据是「存量确实大量未分类」—— 那是
        #   「修复对象存在」的**前置条件断言**，修复达成后它必然翻红（实测 0.0%，
        #   正是 F2 报 FAIL 的唯一原因：门禁在惩罚自己的修复成果）。
        #   反转成**目标达成断言**：存量未分类必须近乎归零。
        #   ⚠️ 为什么不直接删掉这条：删掉即"这个维度不再受保护"，
        #   日后 A~D 组若被改坏（分类器静默失效）就再也无人报警。
        #   反转后它同时管两件事：① 修复成果不许回退；② 分类器失效会立刻翻红。
        check("F2 ★修复已达成：存量未分类占比 <= 5%（反转自原「修复对象存在」断言）",
              tot > 0 and (unc * 100.0 / tot) <= 5.0,
              "未分类 %d/%d = %.1f%%" % (unc, tot, unc * 100.0 / tot))

try:
    os.remove(_TMP)
except Exception:
    pass

print()
print("[RESULT] PASS %d / FAIL %d" % (len(_PASS), len(_FAIL)))
if _FAIL:
    print("[FAILED]", _FAIL)
    sys.exit(1)
print("[ALL GREEN]")
