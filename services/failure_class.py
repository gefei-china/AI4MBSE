# -*- coding: utf-8 -*-
"""子任务失败分类（★ 2026-10-13，B1-6）。

**为什么需要**（对标取证）：`agent/pipeline_parts/stream.py::_worker` 的重试判据原本
只有 `if retry_left <= 0` —— **不看失败原因**。后果是**权限拒绝、参数非法、输出不合格
这类"重试也不会变"的永久失败，也会白白重试一次**，而每个子任务实测 344~1155 秒、
还要烧一次完整的子 Agent LLM 调用。

**分类维度**（对齐文章《企业级多 Agent 架构》§RESILIENCE 的四类失败 + 本仓实际形态）：

| 类 | 含义 | 可重试 |
|---|---|---|
| `timeout` | 超时/停滞/硬上限 | ✅ |
| `transient` | 瞬态外部故障（连接、5xx、429） | ✅ |
| `permission` | 权限/授权被拒 | ❌ 永久 |
| `input_invalid` | 输入或参数不合法 | ❌ 永久 |
| `output_rejected` | 模型输出不合格（协议校验失败） | ❌ 永久（重试同样 prompt 大概率同样输出） |
| `business` | 业务规则拒绝（如"无数据可算"） | ❌ 永久 |
| `needs_user` | 人在回路中断（ask_user / 写前确认），等用户回答 | ❌ 永久（2026-11-20 新增，见下） |
| `internal` | 未归类的内部错误 | ✅ 默认当瞬态（保守：宁可多重试一次，也不把瞬态错判成永久） |

⚠️ **`internal` 归为可重试是刻意的**：分类器的职责是"避免确定的永久失败被无谓重试"，
而不是"精准预测"。把不确定的归到可重试侧，最坏后果是多花一次调用；
归到不可重试侧，最坏后果是**瞬态故障被永久放弃**——后者严重得多。

**复用而非重造**：瞬态关键词表直接引用 `tool_resilience.RETRYABLE_KEYWORDS` 与
`is_retryable_error()`（该模块是本仓既有事实源，工具层重试已在用）。
**不另写一份关键词表** —— 两份词表必然漂移，而漂移的后果是"工具层判可重试、编排层判不可重试"。

**真库口径（2026-10-12 只读，`agent_tasks` 54 条 failed 的 error 全量聚类）**：
    46 × '编排中断：超过 30 分钟无任何进展，判定为孤儿运行（进程重启或执行线程丢失）…'
     7 × 'timeout'
     1 × 'timeout（240s 无产出）'
⇒ 现有历史错误**全部落在 `timeout` / `interrupted`** 两类，判据对存量 100% 覆盖。
`interrupted`（孤儿运行）单列一类：它是"进程重启导致的失活"，**与 timeout 不同源**
（一个是逻辑停滞、一个是宿主挂了），单独归类便于运维区分。

**运行**：`python -c "from services.failure_class import classify; print(classify('timeout'))"`
"""
import re
from core.domain.failure_class import _BUSINESS_KW, _INPUT_KW, _INTERRUPTED_KW, _NEEDS_USER_KW, _OUTPUT_KW, _PERMISSION_KW, _TIMEOUT_KW, classify  # noqa: F401  (P1 收敛：下沉域层，旧路径不再是第二份实现)

# ── 复用既有瞬态词表（不重造第二份）────────────────────────────────────────
try:
    from core.tool_resilience import RETRYABLE_KEYWORDS, is_retryable_error
except Exception:      # pragma: no cover - tool_resilience 不可用时的兜底
    RETRYABLE_KEYWORDS = (
        "timeout", "timed out", "connection", "network", "getaddrinfo",
        "refused", "reset", "unreachable", "bad gateway", "service unavailable",
        "gateway timeout", "too many requests", "5xx", "503", "502", "504", "429",
    )

    def is_retryable_error(msg, policy=None):
        low = str(msg or "").lower()
        if not low:
            return False
        for kw in RETRYABLE_KEYWORDS:
            if kw in low:
                return True
        return False

# ── 枚举 ────────────────────────────────────────────────────────────────────
ERROR_CLASSES = (
    "timeout", "transient", "permission", "input_invalid",
    "output_rejected", "business", "interrupted", "internal", "needs_user",
    # ★ 2026-12-03（孤儿归因分离）：`orphan` = **系统判定失活**（reaper 回收 /
    #   进程重启 / 执行线程丢失），与 `interrupted`（人为或策略性终止：用户点停止、
    #   提前收敛）语义不同，此前被 `classify_terminal` 按 status 一律压成 interrupted。
    #   真库后果：`agent_tasks` 118 条 failed 里 103 条（87%）是 interrupted，
    #   其中绝大多数是 `reap_stuck_runs` 的孤儿标记 ⇒ **失败率指标完全失真**，
    #   "编排质量差"这个结论其实来自进程重启留下的空记录。
    #   ⚠️ 归为可重试（不在 NON_RETRYABLE）：与 interrupted 的重试行为**逐字节一致**，
    #      本类只解决"统计上能否分开读"，不改变任何调度决策。
    "orphan",
)

#: 明确**不可重试**的类别（其余均可重试，见模块头"internal 归可重试"的取舍说明）。
# ★ 2026-11-20：`needs_user` 加进来 —— 子任务 ask_user/确认闸中断后**再重试只会让
#   模型改写成散文绕开确认**（真机 conv 999999952 的 t5 重试 2 次，最终既没卡片
#   也没暂停语义）。"等用户回答"是终态，不是故障，重试既不合法也不省时。
NON_RETRYABLE = frozenset({"permission", "input_invalid", "output_rejected",
                           "business", "needs_user"})

#: 等用户输入的中断文案（由 stream._run_subtask 统一以 `pending_clarify:` /
#: `pending_confirm:` 前缀写出；额外保留工具回执原文以兼容历史数据）。

# ── 永久失败特征词（小写匹配；顺序有讲究：先判权限再判参数）─────────────────
#: 停滞/超时/孤儿运行（本仓编排侧的真实形态，取自真库 54 条 failed 的全量聚类）




# ★ 2026-12-03（下沉，与 2026-11-25 `classify` 的 P1 收敛同因）：
#   `classify_terminal` 原实现在本文件。但**唯一的生产孤儿回收路径**
#   `core/run_registry.reap_orphans`（main.py 启动任务 + routers/monitor 端点）
#   属于 core 层，而本仓已判定 `core/ → services/`（上层）是**方向错误**。
#   ⇒ 判据下沉到 `core/domain/failure_class.classify_terminal`（纯函数、零业务依赖），
#     本文件改为 re-export：旧 import 路径（`agent/orch_interrupt.py`、
#     `services/task_queue.py`、`tools/_p0_6_*` 回填脚本）拿到**同一对象**，
#     全仓仍只有一份实现（不是两份漂移）。
#   ⚠️ 本轮同时补了 `origin="orphan"` 对 `status='failed'` 也分叉 ——
#     reap_orphans 写的是 failed 而非 cancelled，此前无论怎么传都只能落 interrupted。
from core.domain.failure_class import classify_terminal  # noqa: E402,F401  (re-export 单一真源)


def is_retryable_class(cls: str) -> bool:
    """该分类是否值得重试。空串（成功）返回 False。"""
    if not cls:
        return False
    return cls not in NON_RETRYABLE


def describe(cls: str) -> str:
    """分类 → 中文说明（用于日志/事件，避免下游再各写一套映射）。"""
    return {
        "": "成功",
        "timeout": "超时/停滞（可重试）",
        "transient": "瞬态外部故障（可重试）",
        "interrupted": "人为/策略性终止（可重试）",
        "orphan": "孤儿运行·系统判定失活（可重试；不计为编排失败）",
        "internal": "未归类内部错误（可重试）",
        "permission": "权限被拒（永久，不重试）",
        "input_invalid": "输入/参数不合法（永久，不重试）",
        "output_rejected": "输出不合格（永久，不重试）",
        "business": "业务规则拒绝（永久，不重试）",
    }.get(cls or "", cls or "")