# -*- coding: utf-8 -*-
"""P1-3 分层压缩（五档总闸）—— 2026-10-02 米爸拍板实施（评估报告 §2.1 P1 最大缺口）。

演进关系：P1-2（09-24）的总闸只有两档（scale 0.6/0.35），且**可裁块只有检索区与两个历史块**
——实测 24~27k 尖峰压不动：system 本体+模板+规则占 prompt 大头，两档用尽仍超
（总闸日志会显示"到达档位 2"但 after 仍 >cap，输出侧 guard 兜底成常态）。

本模块把总闸从"两档重裁"升级为"五档逐层解锁更多可裁块"（压力 = 估算输入 tokens / total_cap）：

  档0 ≤100%    零开销（原样返回，常态路径）
  档1 >100%    scale 0.6 重裁检索/历史（= 旧档 1，行为不变）
  档2 >130%    scale 0.35 + 附件块裁到 ~1200 tok（= 旧档 2 + 附件纳入）
  档3 >160%    scale 0.2 + 【更早对话摘要】整块置一行占位（细节都在 DB，可追问恢复）
  档4 >200%    全量：scale 0.1，检索/历史/附件/摘要全部压到最小，只保 system 本体 + 当前输入

纪律：
· 不引入第二套裁剪原语——scale 重裁复用 `_apply_context_budget`，token 截断复用
  `HistoryMixin._truncate_tokens`，本模块只做「档位决策 + 块定位」，逻辑可独立单测；
· system 本体（角色/建模规则/工具约束）任何档都不裁——压它直接改变产出质量（P1-2 §3 既定）；
· 提前收敛：某档裁完已 ≤cap 即停，不做无用功；
· 调用方（history._apply_total_budget）保留既有开关与故障保护，本模块纯函数无副作用。
"""

import logging

logger = logging.getLogger(__name__)

#: 档 1..4 对应的检索/历史 scale（档 1/2 与旧两档数值一致 ⇒ 旧触发面行为零漂移）
TIER_SCALES = (0.6, 0.35, 0.2, 0.1)

#: 档 i 的触发线：pressure = before/total_cap **严格大于** TIER_TRIGGERS[i-1] 才进档 i
TIER_TRIGGERS = (1.0, 1.3, 1.6, 2.0)

#: 各档对「主路径历史块」（话题摘要 / 相关片段 / 既有产物）保留的正文 token 上限。
#:
#: ★ 为什么档 1 也要裁（2026-10-11，conv=514 实测修）：
#:   原设计里历史区只在档 1 做 `scale` 重裁，而 `_apply_context_budget` 的两个 `re.sub`
#:   只认 `【更早对话摘要】/【历史对话概览】` ⇒ **主路径下一档都不裁**。
#:   实测 pressure=1.37（13746/10000）只进**档 1** ⇒ 走完全程"裁掉 0 tok"，
#:   也就是**最常见的超窗区间（100%~130%）恰好是总闸完全空转的区间**。
#:   现在档 1 起就按上限裁历史块，档位越高上限越紧 ⇒ 每档都有真实收益。
TIER_HIST_BLOCK_TOKENS = (900, 600, 400, 200)

#: 附件块头（prompt.py::_build_attachment_block 唯一真源，勿在此复制第二份文案）
ATT_HEADER = "【用户上传资料（优先依据）】"

#: 主路径（话题分组成功）产出的块头 —— 2026-10-11 实测补齐。
#:
#: ★ 为什么必须补（这是一条 P0 级静默失效，conv=514 实测）：
#:   压缩器此前只认 `【更早对话摘要】/【历史对话概览】` 这两个块名，而它们**只在旧的三层
#:   窗口回退路径**产出（history.py:760/764，"话题打标失败 ⇒ _load_history_legacy"才走）。
#:   生产里话题打标基本都成功 ⇒ 历史区实际是下面这三种块 ⇒ **总闸触发了却一档都裁不到**
#:   （实测：13,692 tok 输入，裁完仍 11,692 tok；日志只留一行"裁掉 0 tok"）。
#:
#: ★ 纪律：**组装侧新增块名必须同步登记到这里**，否则总闸对该块静默失效。
#:   由 tools/verify/verify_compression_anchor.py 从 history.py/session_artifacts.py
#:   提取真实块名反向比对，新增块名而未登记 ⇒ 门禁判红。
HIST_TOPIC_PREFIX = "【话题："                     # 形如【话题：<label> 摘要】
HIST_FRAGMENT_PREFIX = "【相关历史片段（第"          # 形如【相关历史片段（第 N 轮 · …）】
ARTIFACT_HEADER = "【本会话既有产物】"               # session_artifacts.build_digest

#: 主路径历史区块头（作为前缀匹配使用）
HIST_MAIN_PATH_PREFIXES = (HIST_TOPIC_PREFIX, HIST_FRAGMENT_PREFIX)

#: 附件块的**下一个**块头候选（取最早出现者作为块尾；均无前导空行歧义）
_NEXT_BLOCK_MARKERS = (
    "检索到的互联数据：",       # stream.py 拼装 + execute assemble 的检索块头
    "【需求质量分析结果",        # 报告场景 context_text 尾巴（stream.py:1341）
    # ↓ 主路径块头（2026-10-11 补齐；缺了它们会把整段历史误算进上一块的正文）
    HIST_TOPIC_PREFIX,
    HIST_FRAGMENT_PREFIX,
    ARTIFACT_HEADER,
    ATT_HEADER,
    # ↓ 旧回退路径块头（保留：打标失败时仍会产出）
    "【更早对话摘要】",
    "【历史对话概览】",
)

#: 档 3 摘要占位（历史细节全部在 conversation_summaries / messages 表，追问即可恢复）
_SUMMARY_PLACEHOLDER = "（已达深度压缩：更早轮次摘要已省略，需要时直接追问即可恢复）"


def pressure_tier(before: int, total_cap: int) -> int:
    """按压力比返回档位 0..4（0=预算内零动作）。

    边界语义：**严格大于**才进档（r == 1.0 属预算内；r == 1.3 属档 1，不到档 2）。
    """
    if not total_cap or total_cap <= 0 or not before or before <= 0:
        return 0
    r = before / total_cap
    tier = 0
    for i, trig in enumerate(TIER_TRIGGERS, start=1):
        if r > trig:
            tier = i
        else:
            break
    return tier


def _block_span(text: str, header: str, start: int = 0):
    """定位「header 开头、到下一个已知块头/文末」的块 span（start, end）。

    附件/摘要等块以【块头】开头；块尾取 `_NEXT_BLOCK_MARKERS` 中最早出现者。
    找不到 header 返回 None。

    `start` 是**搜索起点**：同一前缀可能有多个块（每个块一条 system 消息），
    调用方处理完一块后必须把游标推到块尾继续找，否则永远只拿到第一块
    （2026-11-29 修复：原实现无游标，截完第一块后 `kept == body` 直接 break，
    后面所有同前缀块一个都没处理 —— 正是本模块声称已修好的"裁 0 tok"沉默空转）。
    """
    start = text.find(header, max(0, int(start)))
    if start < 0:
        return None
    body_start = start + len(header)
    end = len(text)
    for m in _NEXT_BLOCK_MARKERS:
        p = text.find(m, body_start)
        if 0 <= p < end:
            end = p
    return start, end


def cut_attachment_block(system_prompt: str, truncate_fn, keep_tokens: int = 1200) -> str:
    """档 2+：把附件块正文按 token 截断（保留头部——资料相关性在头部，对齐既有裁剪语义）。

    truncate_fn: HistoryMixin._truncate_tokens（token 驱动 + 迭代逼近）。
    块不存在 / 正文已在预算内 → 原样返回（幂等）。
    """
    try:
        span = _block_span(system_prompt or "", ATT_HEADER)
        if not span:
            return system_prompt
        start, end = span
        header_end = start + len(ATT_HEADER)
        body = system_prompt[header_end:end]
        if not body.strip():
            return system_prompt
        kept = truncate_fn(body, keep_tokens, keep_head=True)
        return system_prompt[:header_end] + kept + system_prompt[end:]
    except Exception:
        return system_prompt  # 裁剪失败不阻断主链路（与总闸同款故障保护）


def collapse_summary_block(system_prompt: str) -> str:
    """档 3+：【更早对话摘要】整块置一行占位（保留【历史对话概览】——它本来就是概览）。

    占位自身 ~40 tok，相比原块（上限 8000 字符正则域）净收益显著。

    ★ 2026-10-11：同时折叠**主路径**的 `【话题：…摘要】` 块（同一档）。
      旧实现只认 `【更早对话摘要】`，而主路径下该块根本不出现 ⇒ 档3 空转。
      折叠话题摘要的理由与 `【更早对话摘要】` 完全一致：细节都在 messages 表，
      追问即可恢复（占位文案已写明）。**按相关度保留**：块内的 `（第 N 轮…相关度 x）`
      已被剥离，真正的排序在组装侧完成（top-k），所以这里可以整块折叠。
    """
    try:
        import re as _re
        # 旧回退路径
        pat = _re.compile(r"【更早对话摘要】\n[\s\S]*?(?=\n【历史对话概览】|$)")
        system_prompt, n = pat.subn("【更早对话摘要】\n" + _SUMMARY_PLACEHOLDER,
                                    system_prompt, count=1)
        if n:
            return system_prompt
        # 主路径：连续多个【话题：…摘要】块（各自独立成段）→ 逐块折叠
        pat2 = _re.compile(
            r"【话题：[^\n】]{0,40}】\n[\s\S]*?(?=\n【|\Z)")
        system_prompt, n2 = pat2.subn(
            lambda m: m.group(0).split("\n")[0] + "\n" + _SUMMARY_PLACEHOLDER + "\n",
            system_prompt)
        # ★ 2026-11-30 OCR 审查（maintainability）：原 `return system_prompt if n2
        #   else _collapse_legacy_tail(system_prompt)`，而 `_collapse_legacy_tail`
        #   就是 `return system_prompt` ⇒ 三元两边等价，是恒等包裹（读代码的人会以为
        #   还有个"legacy 收尾"分支要维护）。已去掉包裹与该空函数。
        return system_prompt
    except Exception as _e:                             # noqa: BLE001
        logger.debug("摘要块整块压缩失败（保持原样，交给后续档位）: %s", _e)
        return system_prompt


def cut_history_main_path_blocks(system_prompt: str, truncate_fn,
                                 keep_tokens: int = 900) -> tuple:
    """档 2+：**主路径历史区**逐块截断（对话题摘要块 / 相关历史片段块 / 既有产物块）。

    为什么必须单独做（2026-10-11，conv=514 实测）：
      主路径的历史区是由 `_load_history` 组装成**多条 system 消息**（每块一条），
      而 `_apply_context_budget` 里的两个 `re.sub` 只在**单条 system 字符串**内匹配
      `【更早对话摘要】/【历史对话概览】` ⇒ 对 `【话题：…】/【相关历史片段…】` 完全无效。
      结果：总闸触发却 0 tok 收益（13,692 → 11,692，裁了个寂寞）。

    裁剪语义（与既有 `cut_attachment_block` 同款）：**保留块头 + 正文按 token 截断**。
      块头带 `（第 N 轮 · 助手，相关度 0.476）` 这类**检索元信息**，是模型判断
      "这段值不值得看"的唯一依据 ⇒ 绝不能裁掉。

    返回 (新 system 区, 被裁块数)。异常一律原样返回（与总闸同款故障保护）。
    """
    try:
        cut = 0
        for prefix in (HIST_TOPIC_PREFIX, HIST_FRAGMENT_PREFIX, ARTIFACT_HEADER):
            # 反复处理：同一前缀可能出现多次（每块一条消息）—— 必须用游标前进，
            # 否则每次 find 都拿回第一块，第二块起永远处理不到。
            cursor = 0
            for _ in range(64):          # 兜底上限：防异常 truncate_fn 造成无限循环
                span = _block_span(system_prompt, prefix, cursor)
                if not span:
                    break
                start, end = span
                # 块头 = 从 prefix 到第一个换行（含【…】整段）
                nl = system_prompt.find("\n", start)
                header_end = (nl + 1) if (0 <= nl < end) else end
                body = system_prompt[header_end:end]
                if not body.strip():
                    # 空块（只有块头）：把块头本身摘掉，游标保持在原位继续找下一块
                    system_prompt = system_prompt[:start] + system_prompt[end:]
                    cursor = start
                    continue
                kept = truncate_fn(body, keep_tokens, keep_head=True)
                if kept == body:
                    # 已在预算内：不计数，跳到块尾继续处理同前缀的下一块
                    cursor = end
                    continue
                system_prompt = system_prompt[:header_end] + kept + system_prompt[end:]
                cut += 1
                cursor = header_end + len(kept)
        return system_prompt, cut
    except Exception:
        return system_prompt, 0


def is_main_path_hist_block(content: str) -> bool:
    """判断一条 system 消息是否是**主路径历史块**（可被总闸裁剪）。

    用于 `history._apply_total_budget`：主路径历史是**多条独立 system 消息**
    （`_load_history` 每块一条），必须逐条识别才能被裁到。

    只认三种块头（`【话题：` / `【相关历史片段（第` / `【本会话既有产物】`）。
    刻意**不认** role=system 的其它内容（如真实 system prompt、产物 digest 主体）
    —— 认错等于裁掉不该裁的东西，那是比"不裁"更严重的事故。
    """
    if not isinstance(content, str) or not content:
        return False
    head = content.lstrip()[:40]
    return head.startswith(HIST_TOPIC_PREFIX) or head.startswith(HIST_FRAGMENT_PREFIX) \
        or head.startswith(ARTIFACT_HEADER)


def count_block_tokens(content: str) -> int:
    """块 token 数（复用 core.token_counter；失败返回 0，不阻断主链路）。"""
    try:
        from core.token_counter import count_tokens
        return count_tokens(content or "")
    except Exception:
        return 0


def apply_tier(system_prompt: str, context_text: str, tier: int,
               budget_fn, truncate_fn) -> str:
    """执行档 `tier`（1..4）的**单档**动作，返回裁剪后的 system_prompt。

    budget_fn: 绑定的 HistoryMixin._apply_context_budget，签名兼容
    (system_prompt, retrieval_text, history_len, scale=...)——本函数补传 history_len=0
    （当前实现未消费该参数；缺失会让 TypeError 被 except 吞掉 ⇒ scale 重裁**静默失效**，
    2026-10-02 实测踩过：档1"裁掉 0 tok"即此根因，勿删）。
    逐档循环由调用方负责（每档后重算 tokens、够即停）。

    ★ 2026-10-11：主路径历史块的截断从**档 1** 起生效（原先挂在档 2 ⇒ 100%~130%
      这个最常见的超窗区间总闸完全空转，实测 conv=514：13746 tok 裁完仍 13746）。
      各档上限见 `TIER_HIST_BLOCK_TOKENS`，档位越高越紧。
    """
    if tier < 1 or tier > len(TIER_SCALES):
        return system_prompt
    try:
        system_prompt = budget_fn(system_prompt, context_text or "", 0,
                                  scale=TIER_SCALES[tier - 1])
    except Exception as _e:                             # noqa: BLE001
        # scale 重裁失败不阻断（后续档继续尝试别的块），但**必须留痕**：
        # 本模块历史上就吃过一次"签名不匹配（缺 history 形参）被静默吞掉"的亏，
        # 当时表现为"档位一路上升但 after 不降"，只能靠日志里 absence 反推。
        logger.warning("档 %d 重裁失败（本档不生效，继续后续档）: %s", tier, _e)
    # 主路径历史块（话题摘要 / 相关片段 / 既有产物）——**档 1 起**
    system_prompt, _cut = cut_history_main_path_blocks(
        system_prompt, truncate_fn, keep_tokens=TIER_HIST_BLOCK_TOKENS[tier - 1])
    if tier >= 2:
        system_prompt = cut_attachment_block(system_prompt, truncate_fn)
    if tier >= 3:
        system_prompt = collapse_summary_block(system_prompt)
    return system_prompt
