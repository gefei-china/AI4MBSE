# -*- coding: utf-8 -*-
"""编排子任务超时的协作式收敛判据（2026-11-27）。

为什么不直接杀线程：Python 无法安全终止正在持有 LLM 流 / DB 事务的线程。
正确做法是落一个"取消"意图，跑在后台线程里的 `_run_subtask` 在每次产出后
经 `TaskQueue.is_cancel_requested` 看到并自行 break —— 正在飞行的那一次调用会跑完，
但后续步骤全部跳过。

本模块把两个动作收成纯函数，便于判据级验证（真库临时实例，零 LLM）：
  · request_timeout_cancel(task_id, reason) —— 用**独立连接**写取消意图
  · was_timeout_cancelled(conn, task_id)    —— 主循环据此避免被 fail() 覆写状态
"""
import logging

from services.task_queue import TaskQueue

logger = logging.getLogger("mbse.orchestration.timeout")

#: 落取消意图时允许等写锁的上限（秒）。刻意远小于全局 connect_timeout（默认 30s）。
#: 2026-11-29 OCR 审查（medium）：本函数由**编排主线程**调用，而该线程自己的主连接
#: 此刻可能持未提交写事务；WAL 下只允许一个写者，独立连接要拿同一把锁 ⇒ 会一直等到
#: busy_timeout 耗尽才失败。原来用全局 30s ⇒ 编排线程被硬等 30 秒，期间整个批次停摆。
#: 主事务的实际持锁时间是一次写操作的毫秒级量级，等不到就说明真撞上了长事务，
#: 此时早失败（并留痕）远好于卡死。真正"取消"的兜底由后台线程的周期性探针保证。
_CANCEL_LOCK_WAIT_S = 2.0


def _short_wait_conn():
    """取一个**短 busy_timeout** 的独立连接，专供落取消意图用。

    刻意**不**包 try/except：PRAGMA 若真的失败，说明连接本身不可用 —— 此时让异常
    冒到调用方的 `except` 去留 warning，比在这里静默吞掉、然后拿着一个 30s 超时的
    连接继续写要好（本仓治理纪律：新增 `except: pass` 会让静默兜底账本劣化）。
    """
    from database import get_db
    c = get_db()
    c.execute("PRAGMA busy_timeout=%d" % int(_CANCEL_LOCK_WAIT_S * 1000))
    return c


def request_timeout_cancel(task_id: int, reason: str = "") -> bool:
    """超时时落取消意图；任何异常都当"未取消"（fail-safe：不误改任务状态）。"""
    try:
        c = _short_wait_conn()
        try:
            return bool(TaskQueue.cancel(c, int(task_id), reason=reason or "子任务超时"))
        finally:
            c.close()
    except Exception as e:
        # 2026-11-29 OCR 审查（medium）：原来是裸 `return False`，写锁超时
        # （`database is locked`，主线程正持未提交事务）时会静默失败 ⇒ 取消意图没落成、
        # 子任务继续跑完，却没有任何痕迹。降级行为保留，但必须可观测。
        logger.warning("超时取消意图写入失败（按未取消处理，子任务会继续跑完）: %s", e)
        return False


def was_timeout_cancelled(conn, task_id: int) -> bool:
    """主循环失败分支用：已取消的任务不能再被 fail() 覆写成 failed。"""
    try:
        return bool(TaskQueue.is_cancel_requested(conn, int(task_id)))
    except Exception as e:
        # 2026-11-29 OCR 审查（medium）：这里返回 False 会让调用方走 TaskQueue.fail()，
        # 把一个**真被超时取消**的任务覆写成 failed —— 正是本函数要防止的状态丢失。
        # 至少留痕，让"取消标记丢失"可诊断。
        logger.warning("超时取消探针查询失败（该任务可能被 fail() 覆写状态）: %s", e)
        return False
