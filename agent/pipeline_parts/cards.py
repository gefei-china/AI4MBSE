# -*- coding: utf-8 -*-
"""AgentPipeline Mixin：SysML 视图抽取与富卡片（变更影响/评审）生成。

由 tools/split_pipeline.py 从 agent/pipeline.py 机械切分而成；⚠️ 切分脚本**已一次性执行完毕、不可重跑**—— 此后本文件按普通源码维护（方法体与其它模块一样可直接改）。"""
from .common import *

import difflib


def _dedupe_sysml_blocks(blocks: list) -> list:
    """同一套模型被**重生成多次**时只保留一份（2026-11-18 R1）。

    ★ 为什么必须有（真库实证）：
      msg#6979 一条回复里有两个 ```sysml 块（6849 / 6570 字符，相似度 **97.4%**，
      第二段是同一套 CabinCoolingActivity 模型的重生成、仅少一个短语）。
      原实现 `"\n\n".join(blocks)` **无任何去重** ⇒ 产物 ver#1000495（13419 字符）里
      `package CabinCoolingActivity` 出现了 **2 次**。
      更危险的是：重复拼接版**照样通过 checker.jar（rc=0，0 error）**
      —— 校验器不查重，不能拿「校验通过」当「产物干净」的判据。

    判据（两条同时满足才判重，宁漏不误杀）：
      ① `package` 名集合**完全相同**（不同 package 的文件永不合并）
      ② 两级相似度（实测选型见 tmp/diag_metric.py）：
            a. 3-gram 字符集 Jaccard ≥ 0.55  —— 粗筛（重复对实测 0.714，负样本 ≤0.17）
            b. difflib SequenceMatcher ≥ 0.90 —— 精判（重复对实测 **0.974**，
               同包不同片段 0.542、同模型分段 0.036 ⇒ 分得很开）
         ⚠️ **不要退回"5-gram 集合 Jaccard"**：对零星改写过敏，实测重复对只有 0.655
            （difflib 却是 0.974）⇒ 判据失效、去重静默不生效。
    保留**更长**的那份（重生成通常有增补，长的更完整）。

    ⚠️ 永不抛：去重失败就原样返回（去重是优化，不是门禁）。
    ⚠️ 位置纪律：本函数必须在 `class CardMixin` **之前**定义。放进类体中间会
       （因缩进 0）提前结束 class，把后续方法变成嵌套函数，而 py_compile 不报错。
    """
    try:
        if not blocks or len(blocks) < 2:
            return blocks

        def _pkgset(s: str) -> set:
            return set(re.findall(r"^\s*package\s+([A-Za-z_]\w*)", s, re.M))

        def _tri(s: str) -> set:
            t = re.sub(r"\s+", "", s)
            return {t[i:i + 3] for i in range(max(0, len(t) - 2))}

        def _is_dup(a: str, b: str) -> bool:
            """两级判重：便宜的先算，贵的只在疑似时算。"""
            la, lb = len(a), len(b)
            if not la or not lb:
                return False
            # ① 长度比：重生成不会差出 30%（负样本"分段"长度比 1.0 但这步只是粗筛之一）
            if abs(la - lb) / max(la, lb) > 0.30:
                return False
            # ② 3-gram Jaccard 粗筛（实测：重复对 0.714 / 负样本 ≤0.17）
            sa, sb = _tri(a), _tri(b)
            if len(sa & sb) / (len(sa | sb) or 1) < 0.55:
                return False
            # ③ difflib 精判（0.53s/对，只在疑似时执行）
            return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.90

        kept = []
        for b in blocks:
            pkg = _pkgset(b)
            dup_at = -1
            for i, k in enumerate(kept):
                if _pkgset(k) != pkg:
                    continue
                if _is_dup(k, b):
                    dup_at = i
                    break
            if dup_at < 0:
                kept.append(b)
            elif len(b) > len(kept[dup_at]):
                # 更长的那份胜出（重生成通常带增补）
                kept[dup_at] = b
        return kept
    except Exception:
        return blocks


class CardMixin:
    """SysML 视图抽取与富卡片（变更影响/评审）生成。"""

    # ── P0：消息结论速览生成（AI 输出可折叠+集中阅读）──
    @staticmethod
    def build_message_summary(card_data: dict | None, content: str = "") -> dict:
        """规则法生成「结论速览」摘要（资料库与AI建模优化 §2.2.2 数据契约）。

        字段：
          headline: 一句话结论（≤30字）
          bullets: 要点 3-5 条
          artifacts: 关联产物（kind/label/ref）
          stats: 关键指标（tokens/elapsed_ms/tool_calls/subtasks）
          source: 'rule' | 'llm'（本期仅 'rule'，P1 可选 LLM 升级）
        """
        cd = card_data or {}
        bullets: list[str] = []
        artifacts: list[dict] = []
        stats: dict = {}

        # 0) 规范化 sysml_views：dict{parsed,views,intent,quality_check} / list[dict] / list[str]
        sysml_views_raw = cd.get("sysml_views")
        sysml_views: list = []
        sysml_kinds: list[str] = []
        if isinstance(sysml_views_raw, dict):
            views = sysml_views_raw.get("views") or {}
            if isinstance(views, dict):
                sysml_views = list(views.values())
                sysml_kinds = list(views.keys())
            elif isinstance(views, list):
                sysml_views = views
                sysml_kinds = [v.get("kind", "") for v in views if isinstance(v, dict)]
        elif isinstance(sysml_views_raw, list):
            sysml_views = sysml_views_raw
            sysml_kinds = [(v.get("kind") if isinstance(v, dict) else str(v)) for v in sysml_views_raw]

        # 1) headline：取第一个已完成子任务的 title
        plan = cd.get("plan") or []
        done_items = [p for p in plan if p.get("status") == "done"]
        first_done = done_items[0].get("title") if done_items else None
        if not first_done:
            if cd.get("degraded"):
                first_done = "部分子任务已完成"
            elif cd.get("orchestrated_status") == "failed":
                first_done = "执行失败，请查看详情"
            elif cd.get("orchestrated_status") == "partial":
                first_done = "部分完成，建议补充"
        if not first_done:
            exec_meta = cd.get("exec") or {}
            sub_titles = [s.get("title") for s in (exec_meta.get("subtasks") or []) if s.get("status") == "done"]
            first_done = sub_titles[0] if sub_titles else None
        if not first_done and cd.get("intent"):
            first_done = f"{cd.get('intent')} 任务已执行"
        if not first_done:
            first_done = (content[:24] + "…") if content else "任务已执行"

        # 2) bullets：从 plan/tools/sysml_views 聚合
        if done_items:
            for it in done_items[:4]:
                title = it.get("title") or it.get("key") or ""
                if title:
                    bullets.append(f"已完成：{title[:36]}")
        exec_meta = cd.get("exec") or {}
        for s in (exec_meta.get("subtasks") or []):
            if s.get("status") == "done" and len(bullets) < 5:
                title = s.get("title") or s.get("key") or ""
                if title and not any(title in b for b in bullets):
                    bullets.append(f"已完成：{title[:36]}")
        tools = exec_meta.get("tools") or cd.get("tools") or []
        if tools and len(bullets) < 5:
            ok = sum(1 for t in tools if t.get("ok") is True)
            fail = sum(1 for t in tools if t.get("ok") is False)
            if ok + fail > 0:
                bullets.append(f"工具调用 {ok} 成功 / {fail} 失败")
        if sysml_kinds and len(bullets) < 5:
            kinds_clean = [k for k in sysml_kinds if k and k != "None"][:4]
            if kinds_clean:
                bullets.append(f"生成视图：{', '.join(kinds_clean)}")
        # 方案/对比（多方案平台工具 `alternatives_score` 实际被调用时才显示）
        # ⚠️ 2026-11-03（平台化改造）：原写法是 `intent == "design"` ⇒ **无条件**显示
        #    「生成多方案对比，等待确认」—— 属**假信号**（不论模型是否真产出多方案都显示）。
        #    改为按**实际工具调用**判定：数据源 = card_data.exec.tools（所有工具通用）。
        #    ⇒ 文案与事实一致；且不再需要为"多方案"在管线里留任何专用分支。
        try:
            _alt_called = any(
                str((t or {}).get("name") or "") == "alternatives_score"
                for t in ((cd.get("exec") or {}).get("tools") or []))
        except Exception:
            _alt_called = False
        if _alt_called and len(bullets) < 5:
            bullets.append("已生成多方案对比表")
        if cd.get("orchestrated_status") == "partial" and len(bullets) < 5:
            bullets.append("⚠️ 部分完成，建议补充缺失子任务")
        elif cd.get("degraded") and len(bullets) < 5:
            bullets.append("⚠️ 编排降级，建议手动调整")
        if not bullets:
            bullets.append(f"任务已处理（来源：{cd.get('intent') or 'chat'}）")

        # 3) artifacts：SysML 版本 + 工作流
        if sysml_views:
            first_v = sysml_views[0]
            ref = first_v.get("id", "") if isinstance(first_v, dict) else str(first_v)
            artifacts.append({
                "kind": "sysml", "label": f"SysML 视图 {len(sysml_views)} 个",
                "ref": f"views:{ref}"})
        if cd.get("saved_flow_id"):
            artifacts.append({"kind": "flow", "label": cd.get("saved_flow_name") or "自动编排流程",
                              "ref": f"flows:{cd['saved_flow_id']}"})

        # 4) stats
        # ★ 2026-11-20：优先读落库时的 `usage`（本轮真实 token/墙钟/工具数）。
        #   旧实现只读 run_budget.used_tokens + exec.elapsed_ms，而编排卡片的
        #   exec.tools 硬写 []、exec 根本没有 elapsed_ms ⇒ 用户看到"统计不见了"。
        usage = cd.get("usage") or {}
        rb = cd.get("run_budget") or {}
        if usage.get("tokens") or rb.get("used_tokens"):
            stats["tokens"] = int(usage.get("tokens") or rb.get("used_tokens"))
        if usage.get("elapsed_ms") or exec_meta.get("elapsed_ms"):
            stats["elapsed_ms"] = int(usage.get("elapsed_ms") or exec_meta["elapsed_ms"])
        stats["tool_calls"] = int(usage.get("tool_calls", len(tools)))
        _sub_total = (usage.get("subtasks") or
                      f"{len(done_items)}/{len(plan) or len(exec_meta.get('subtasks') or [])}")
        stats["subtasks"] = _sub_total

        from datetime import datetime as _dt
        return {
            "headline": first_done[:30] if first_done else "任务已执行",
            "bullets": bullets[:5],
            "artifacts": artifacts,
            "stats": stats,
            "source": "rule",
            "generated_at": _dt.now().isoformat(timespec="seconds"),
        }

    @staticmethod
    def _extract_sysml_code(text: str):
        """从 LLM 输出中提取 SysML v2 代码文本。

        2026-09-17 修复：原实现单遍正则把语言标签设为可选，导致前文 mermaid 等
        其他语言围栏的「闭合 ```」被误判为「开启围栏」，真正的 ```sysml 块开头
        被吞掉（实测：LLM 先给 mermaid BDD 再给 sysml 代码时，提取结果是标题
        + 尾注而非代码，视图投影 0 元素）。现改为两遍策略：
          1) 只匹配带 sysml/kerml 语言标签的围栏（精确，不受其他围栏干扰）；
          2) 无带标签围栏时才兜底匹配无标签围栏，且逐块校验内容含 V2 语态
             （part/requirement … def|usage、satisfies），不再整段放行。
        """
        if not text:
            return None
        feature_re = r"\b(?:part|requirement|action|attribute|interface|package|state|constraint|port)\s+(?:def|usage)\b"
        # 1) 带语言标签的围栏优先
        blocks = re.findall(r"```(?:sysml|kerml|SysML|SysMLv2|sysmlv2|kerml2|sysml_v2|sysmlv1)\s*\n(.*?)```", text, re.S)
        # 2) 无带标签围栏时，无标签围栏逐块按 V2 特征校验后兜底
        if not blocks:
            has_feature = bool(re.search(feature_re, text)) or " satisfies " in text
            if has_feature:
                blocks = [b for b in re.findall(r"```\s*\n(.*?)```", text, re.S)
                          if re.search(feature_re, b) or " satisfies " in b]
        if not blocks:
            return None
        cleaned = [b.strip() for b in blocks if b.strip()]
        # ★ 2026-11-18 R1：同一套模型被重生成多次 ⇒ 只留一份（真库实证 2 份拼接）
        cleaned = _dedupe_sysml_blocks(cleaned)
        return "\n\n".join(cleaned) if cleaned else None

    @classmethod
    def _ensure_sysml_blocks(cls, orch_content: str, source_items: list) -> str:
        """自动编排 LLM 摘要可能丢弃子任务交付的 SysML v2 代码块 → 汇总内容无可提取
        代码而子任务结果含代码时，从子任务补回（保证视图投影/版本建档/入库可用）。
        仅在汇总内容已无可提取 SysML 代码时补回，避免重复/污染。
        classmethod（原 staticmethod 裸引用 AgentPipeline 触发 NameError，致团队编排流中断：
        done 事件不发出 → 前端最终结果不渲染 + 主 Agent 卡停留「执行中」，2026-09-11 修复）"""
        if not source_items:
            return orch_content or ""
        if cls._extract_sysml_code(orch_content or ""):
            return orch_content or ""
        cands = []
        for it in source_items:
            res = (it.get("result") or "").strip()
            code = cls._extract_sysml_code(res) if res else None
            if code:
                cands.append((it.get("task_key") or "", it.get("agent_id") or "", code))
        if not cands:
            return orch_content or ""
        # 2026-09-20（实测 run 367）：多子任务各自产码时，把**所有**片段拼成一份交付物会得到一个
        # 「拼装体」——t2 的 335 行模型 + t3/t4 各自的片段拼在一起，单产物校验报 59 条错
        # （14 条硬错来自 t2，其余来自拼接错位），视图树也成了三份模型的混合（82 节点）。
        # 交付物必须对应**一份可校验的模型** → 默认只取代码最长的一份（通常即主设计交付物），
        # 并把来源子任务写进附录标题；`sysml.deliver_pick='all'` 可退回旧的全拼接行为。
        _pick = "longest"
        try:
            from core import config as _cfg
            _pick = str(_cfg.get("sysml", "deliver_pick", "longest") or "longest").strip().lower()
        except Exception:
            _pick = "longest"
        picked = cands if _pick == "all" else [max(cands, key=lambda x: len(x[2]))]
        _src = "、".join(f"{k}（{a}）" for k, a, _ in picked if k)
        _title = "（附：设计模型 SysML v2 代码" + (f"｜来源子任务 {_src}" if _src else "") + "）"
        return ((orch_content or "") + "\n\n" + _title + "\n\n"
                + "\n\n".join(f"```sysml\n{c}\n```" for _, _, c in picked))

    def _extract_view_types(self, user_input: str) -> list | None:
        """从用户输入抽取视图类型（BDD/IBD/PKG/PAR/REQ/UC/ACT/SEQ/STM/TRACE/视图）。

        仅在用户明确表达「要视图/图」诉求时提取（如「生成 BDD 视图」「只看需求图」），
        避免「需求」「参数」「活动」「状态」等普通词被误判为用户指定视图——
        视图类型应基于用户输入的真实意图动态确定。
        """
        if not user_input:
            return None
        # 视图诉求信号：输入须明确出现「视图/图/diagram/view」等要图字样才认定指定视图
        if not re.search(r"视图|图|diagram|view", user_input, re.I):
            return None
        # ★ 2026-11-20（真机 conv 999999977，米爸报"只要需求图却生成 3 个视图"）：
        #   用户在**喂视图含义规范**（"需求图回答…""读者是…""下游消费者：参数视图…"
        #   "追溯来源…"）——文本里出现多个视图词只是被描述的对象，不是请求生成。
        #   旧实现用中文词子串匹配 ⇒ 抽成 PAR/REQ/TRACE 三类全投影。
        #   修法：识别"规范/定义语境"信号 ⇒ 默认不是生成请求；
        #   但若同时有明确请求动词（生成/画出/只看…）则仍按请求处理，避免误伤真诉求。
        _spec_ctx = re.search(
            r"视图含义|回答[「\"：:]|读者是|上游输入|下游消费者|"
            r"在建模流程中的位置|本视图回答|它不是把", user_input)
        # ★★ 2026-11-24（真机 conv 1000000014 实证，用户报"生成了 8 个视图，
        #   视图数量应该基于 view 数量来定"）：
        #   **任务书的「视图声明」必须优先于一切关键词推断**。
        #   那次用户给的是标准任务书：「【视图含义】参数图 … （正文描述该视图）… 生成符合
        #   SysML v2 规范的代码」，全文只有 `【视图含义】参数图` 这一处**声明**要哪个视图，
        #   但没有 `生成参数图` 这种紧邻句式 ⇒ 本函数返回 None ⇒ 落到
        #   `_infer_view_types` 关键词匹配 ⇒ 正文里的「需求/结构/状态/用例/参数」
        #   全被当诉求 ⇒ 一轮生成 **8 个视图**（其中 STM/UC 还是 0 元素空壳）。
        #   修法：先认**声明式写法**（【视图含义】X / 【视图】X / 视图类型：X / 本视图：X），
        #   声明了几个视图就只生成几个 —— 这正是用户说的"基于 view 数量来定"。
        _decl = re.search(
            r"(?:【视图含义】|【视图】|视图类型\s*[:：]|本视图\s*[:：]|目标视图\s*[:：])\s*"
            r"(?P<names>[^\n]{1,40})", user_input)
        if _decl:
            _name_txt = _decl.group("names")
            _alias = {"BDD": "BDD", "块定义图": "BDD", "结构图": "BDD",
                      "IBD": "IBD", "内部块图": "IBD",
                      "PKG": "PKG", "包图": "PKG",
                      "PAR": "PAR", "参数图": "PAR", "参数视图": "PAR",
                      "REQ": "REQ", "需求图": "REQ", "需求视图": "REQ",
                      "UC": "UC", "用例图": "UC", "用例视图": "UC",
                      "ACT": "ACT", "活动图": "ACT",
                      "SEQ": "SEQ", "顺序图": "SEQ", "时序图": "SEQ",
                      "STM": "STM", "状态图": "STM", "状态机图": "STM", "状态视图": "STM",
                      "TRACE": "TRACE", "追溯图": "TRACE", "追溯视图": "TRACE"}
            _declared: list[str] = []
            for _k, _t in _alias.items():
                _pat = (r"\b" + re.escape(_k) + r"\b") if _k.isascii() else re.escape(_k)
                if re.search(_pat, _name_txt, re.I) and _t not in _declared:
                    _declared.append(_t)
            if _declared:
                return _declared
        # 请求动词必须**紧邻视图词**（间隔≤3字）才算真诉求：
        # "生成需求图"/"只看状态机图" ✅；规范文本里零散的"生成可验证需求" ❌
        # （旧版只查全文是否有"生成"，被规范文本里的"生成"推翻排除 → 仍抽 3 视图）
        # ★★ 2026-11-24：**具体视图词必须排在泛词「视图」之前**，且 `.{0,3}` 改非贪婪。
        #   实测「生成参数图视图」在旧写法下匹配成 group(1)='视图'（`.{0,3}` 贪婪吃掉
        #   "参数图"，再命中泛词"视图"）⇒ `_word2type` 查不到 ⇒ 整个声明被丢弃 ⇒
        #   退化成关键词全量推断。这是"明明说了参数图却生成 8 个视图"的直接原因之一。
        _view_word = (r"(BDD|IBD|PKG|PAR|REQ|UC|ACT|SEQ|STM|TRACE|"
                      r"需求图|参数图|结构图|状态图|状态机图|用例图|活动图|顺序图|时序图|"
                      r"追溯图|块定义图|内部块图|包图|视图)")
        _ask_near = re.search(
            r"(?:生成|画出|画个|给我|只看|只要|请建|请创建|来一个|输出一个).{0,3}?" + _view_word,
            user_input, re.I)
        if _spec_ctx:
            if not _ask_near:
                return None
            # 规范语境下确有紧邻请求（如"…规范…请生成需求图"）⇒ **只返回紧邻的那一个**，
            # 不能再用下面的别名子串匹配（那会把规范正文里被描述的其它视图也抽出来）。
            _asked_word = _ask_near.group(1)
            _word2type = {"需求图": "REQ", "参数图": "PAR", "结构图": "BDD",
                          "状态图": "STM", "用例图": "UC", "活动图": "ACT",
                          "顺序图": "SEQ", "时序图": "SEQ", "追溯图": "TRACE"}
            _t = _word2type.get(_asked_word, _asked_word.upper() if _asked_word.isascii() and len(_asked_word) <= 5 else None)
            return [_t] if _t else None
        # ⚠️ 2026-11-16（真机 conv 999999065，米爸报「只让生成状态机却展示 3 个视图」）：
        #   原实现用**大小写不敏感的子串**匹配 alias，在长需求文本上必然误命中：
        #     · 单字「包」→ PKG：命中「**包**含以下状态（State）」
        #     · 英文缩写 PAR → PAR：命中「实例化定义（**Par**t）」「**Park**ed」
        #     ⇒ 631 字的需求被抽成 ['PKG','PAR','STM'] ⇒ 前端展示 3 个视图。
        #   而本函数 docstring 明明写着「避免普通词被误判」—— 实现与契约自相矛盾。
        #
        #   修法（最小、保持既有正向用法）：
        #     ① 删掉单字词「包」（"包图" 仍保留，明确要图才能命中）
        #     ② 英文缩写走 **词边界** 正则（避免 Part/Parked/action 之类子串误命中）
        #     ③ 补「状态视图」「状态机视图」→ STM（用户原话就是"黑盒状态视图"，
        #        原 alias 只有"状态机"/"状态图"，导致这类说法抽不到）
        #   不删「参数/需求/用例/活动」等中文词：它们在「只看需求」这类省略说法里
        #   仍是有效诉求，贸然删会引入新的漏判。真正的代价不对称：
        #   **多出错误视图的代价 > 少生成视图**（用户会明确追问"为什么展示三个"）。
        alias = {
            "BDD": "BDD", "块定义图": "BDD", "块定义": "BDD", "结构图": "BDD",
            "IBD": "IBD", "内部块图": "IBD", "内部块": "IBD",
            "PKG": "PKG", "包图": "PKG",
            "PAR": "PAR", "参数图": "PAR", "参数": "PAR",
            "REQ": "REQ", "需求图": "REQ", "需求": "REQ",
            "UC": "UC", "用例图": "UC", "用例": "UC",
            "ACT": "ACT", "活动图": "ACT", "活动": "ACT",
            "SEQ": "SEQ", "顺序图": "SEQ", "时序": "SEQ",
            "STM": "STM", "状态机": "STM", "状态图": "STM",
            "状态视图": "STM", "状态机视图": "STM",
            "TRACE": "TRACE", "追溯图": "TRACE", "追溯": "TRACE",
        }
        hits = []
        for key, view_type in alias.items():
            if view_type is None or view_type in hits:
                continue
            # 英文缩写（纯 ASCII）必须有词边界；中文词保持原样子串匹配
            pat = (r"\b" + re.escape(key) + r"\b") if key.isascii() else re.escape(key)
            if re.search(pat, user_input, re.I):
                hits.append(view_type)
        return hits if hits else None

    def _infer_view_types(self, user_input: str) -> list | None:
        """基于用户输入内容识别建模视角 → 视图类型子集（无命中返回 None，不生成视图）。

        设计任务不再固定投影 BDD/IBD/PKG/PAR 四视图，而是按用户输入实际诉求
        （结构/需求/行为/接口/参数/用例/时序/状态/追溯）动态确定要生成的视图，
        避免无明确诉求时输出视图噪音。
        """
        if not user_input:
            return None
        # 建模视角关键词 → 对应视图类型（按 MBSE 视图语义分组，命中即加入）
        views_of_kind = [
            (["结构", "组成", "架构", "部件", "模块", "子系统", "拓扑", "块定义"], ["BDD", "PKG", "IBD"]),
            (["接口", "连接", "端口", "链路", "内部块", "交互关系"], ["IBD"]),
            (["需求", "指标", "任务书", "要求", "req"], ["REQ", "TRACE"]),
            (["行为", "流程", "活动", "过程", "动作", "act"], ["ACT", "SEQ"]),
            (["状态", "模式", "stm", "state"], ["STM"]),
            (["参数", "约束", "方程", "性能计算", "par"], ["PAR"]),
            (["用例", "场景", "用户", "uc"], ["UC"]),
            (["时序", "顺序", "交互", "消息", "seq"], ["SEQ"]),
            (["追溯", "trace", "满足", "验证"], ["TRACE"]),
            (["数据流", "数据", "dfd", "data flow"], ["ACT", "SEQ"]),
        ]
        text_lower = user_input.lower()
        hits: list[str] = []
        for kws, views in views_of_kind:
            if any(kw.lower() in text_lower for kw in kws):
                for v in views:
                    if v not in hits:
                        hits.append(v)
        return hits if hits else None

    @staticmethod
    def _code_has_structure(code: str) -> bool:
        """代码事实判据：这段 SysML v2 里是否真的定义了结构元素。

        为什么按「代码事实」而不按关键词：`_infer_view_types` 是纯关键词匹配，实测
        「先分析电动汽车热管理系统需求，再生成 SysML V2 模型代码并进行校验」只命中
        「需求」→ 只投影 REQ/TRACE，而交付代码里 20 个 `part def` / 27 个 `connect`
        一个结构视图都没出（2026-09-19 conv 369 实测）。
        关键词漏判不该让结构视图一起消失 —— 投影应服从模型里实际存在的东西。
        """
        if not code:
            return False
        return bool(re.search(
            r"\b(?:part|interface|port|item|occurrence|attribute)\s+def\b"
            r"|\bconnect\b|\ballocate\b|\bbind\b", str(code), re.I))

    @staticmethod
    def _check_generated_sysml(code: str) -> dict | None:
        """P2（集成指南 §2.2 接入点②）：生成后立刻用本地 `checker.jar` 校验 → 留痕摘要。

        为什么在这里：`_gen_sysml_views` 是 **5 个调用点的唯一收敛处**
        （`stream.py:598/686/1170`、`execute.py:363`、`orchestration.py:239`）——改一处全覆盖，
        避免「两函数同名并存被静默覆盖」那类事故重演。

        口径：**单产物**（只校验刚生成的这段代码，快且轻）→ 定位是**生成质量反馈**，
        不是工程门禁（工程门禁用项目级合并口径，见 `sysml_v2_check.check_project`）。
        单产物口径的跨文件伪错几乎全落在**语义路**，而门禁只认硬错（词法/语法）→ 伪错不影响判定。

        判据（2026-09-19 三路化：门禁只认**硬错** = 词法 + 语法，理由见 `sysml_v2_check` 纪律 ①③）：
          `pass` 放行 / `report` 只有语义错（**不阻断**，属建模决策）/ `block` 词法或语法硬错（待人工）。

        ⚠️ 本方法**只判错不修复**（集成指南 §5 边界：不自动改写代码）。
        ⚠️ 任何异常/校验器缺失/超时都降级为 `None` —— **绝不阻断建模主链路**。
        """
        try:
            from core import config as _cfg
            if not _cfg.get("sysml", "check_enabled", True):
                return None
            from core.domain import sysml_v2_check as _svc
            r = _svc.check_code(
                code, timeout=int(_cfg.get("sysml", "check_timeout", 90) or 90))
            try:
                print(_svc.line_text(r), flush=True)   # 生成端留一行日志，便于线上排查
            except Exception:
                pass
            return _svc.summarize(r)
        except Exception:
            return None

    def _ensure_sysml_from_tools(self, content):
        """单 Agent 路径兜底：正文无 V2 代码、但本轮调过 sysml_v2_validate 时，把那段代码补回正文。

        2026-09-20：`sysml_v2_validate` 让 LLM 学会「先校验再交付」，代码因此从**回答正文**
        迁移到**工具参数**，而交付通道只认正文 → 模型越规范越交付不出来（复盘缺陷④）。
        补救：工具层已缓存最近一次校验过的代码（`tools.py` 的 sysml_v2_ 分派），此处补成代码块。
        幂等：正文已含可提取代码时原样返回。
        """
        try:
            if not content:
                return content
            if self._extract_sysml_code(content):
                return content
            code = (getattr(self, "_sysml_last_pass_code", None)
                    or getattr(self, "_sysml_last_checked_code", None))
            if not code or not str(code).strip():
                return content
            return (content + "\n\n（附：本轮已校验的 SysML v2 模型代码）\n\n```sysml\n"
                    + str(code).strip() + "\n```")
        except Exception:
            return content

    @staticmethod
    def _has_sysml_declaration(code: str) -> bool:
        """代码真实性闸门：这段文本里是否存在真正的 SysML v2 声明语句。

        为什么需要（2026-11-18 conv 999999904 / msg#7008 米爸报「让 AI 生成提示词，
        提示词被放代码块后却声称 2 个视图」）：
          _extract_sysml_code 的无标签兜底路径靠「含 part def / item def 关键词」判代码，
          而**提示词正文恰恰在教 AI 写这些语法**，于是提示词被当成代码；
          _gen_sysml_views 在 design 意图、用户未指定视角时无条件兜底 BDD/IBD，
          投影出 nodes=0 的空壳视图 → 前端「视图 2」+ 把提示词搬进代码 tab。

        判据取「行首声明语句」而非全文关键词：SysML v2 代码必有
        `package X {` / `part def X` / `part X :> Y {` / `requirement <id>` 等声明行；
        提示词只在正文**提到**这些词（「各类 item def」「每方案一个 part def」），行首是
        序号/破折号/中文说明，声明行数为 0。

        已用真库 57 条有代码的 assistant 消息校准：提示词=0 行，合法代码≥3 行。
        这是**代码事实判据**，不依赖节点数阈值，合法小模型（1 个 part def）也不误伤。
        """
        if not code:
            return False
        decl_re = re.compile(
            r"^\s*(?:package\s+"
            r"|(?:part|interface|port|item|attribute|action|state|constraint|occurrence|requirement|enumeration|annotation|view)\s+(?:def|usage)\b"
            r"|(?:part|interface|port|item|attribute|action|state|requirement)\s+[^;{}]+?[:]{1,2}\s*\w"
            r"|requirement\s*<)", re.I)
        return any(decl_re.match(line) for line in str(code).split("\n"))

    def _gen_sysml_views(self, llm_content, intent=None, user_input: str = ""):
        """LLM 输出含 SysML v2 代码 → 解析并投影与用户诉求匹配的视图 ViewModel；无代码/解析失败返回 None。

        视图类型确定优先级：
          1) 用户输入显式指定视图（如「生成 BDD 视图」）→ 用用户指定的；
          2) 设计(design)任务 → 基于用户输入内容识别建模视角动态确定视图子集
             （不再固定 BDD/IBD/PKG/PAR 四视图）；识别不到具体视角 → 不生成视图；
          3) 其他意图（impact/review/report/requirement_analysis 等）→ 按意图映射输出
             对应视图；意图不在映射内/映射为空（chat/knowledge_qa）→ 不生成。
        P1b-1：生成后自动附加「模型质量三件套」校验（约束/追溯/一致性，对齐 VP 活模型）。
        P2：生成后追加**本地 checker.jar 校验**（语法/语义双路计数 → views["check"] → 版本留痕），
            让错误「在入库前暴露」；只挂诊断、不阻断、不自动修复。
        """
        if not llm_content:
            return None
        # 2026-09-16：impact 意图不投影 SysML 视图——影响分析是分析能力不是建模能力，
        # LLM 输出中的代码/图块曾被投影成「代码/视图」标签页 + 归一校验，与 AI 建模能力混淆（用户确认移除）。
        if intent == "impact":
            return None
        code = self._extract_sysml_code(llm_content)
        if not code:
            # 2026-09-20：正文里没有 V2 代码时，取工具层缓存（LLM 把代码只放进
            # sysml_v2_validate 的 code 参数的情形，见 tools.py 的缓存注释）。
            code = (getattr(self, "_sysml_last_pass_code", None)
                    or getattr(self, "_sysml_last_checked_code", None))
        if not code:
            return None
        # ★ 2026-11-18 代码真实性闸门：提示词正文含 V2 关键词会被 _extract_sysml_code
        #   误判为代码（msg#7008），必须先确认有真正的声明语句再投影，否则产出空壳视图。
        if not self._has_sysml_declaration(code):
            return None
        # ★ P2：生成后校验（挂诊断；失败/不可用一律降级，不影响下面的视图投影）
        _chk = self._check_generated_sysml(code)
        try:
            from services.view_generator import generate_views_from_sysml, INTENT_VIEWS
            # 1) 用户显式指定视图类型 → 优先于一切
            user_views = self._extract_view_types(user_input) if user_input else None
            if user_views:
                view_types = user_views
            # 2) 设计任务：按用户输入内容识别建模视角，动态确定视图子集
            elif intent == "design":
                view_types = self._infer_view_types(user_input)
                # 识别不到具体建模视角 → 不生成视图（避免 generate_views_from_sysml 内部
                # 对 None 兜底回退到 intent 固定映射，产生无诉求的视图噪音）
                if not view_types:
                    view_types = ["BDD", "IBD"]  # 问题3:识别不到视角时兜底默认结构视图,保证「代码/视图」切换可生成
                # 2026-09-19 conv 369：**部分命中**同样要看代码 —— 只命中「需求」时不该让结构视图消失。
                # 判据取「模型里确有结构元素」（代码事实），而非再加关键词：关键词必然有漏判，
                # 而 `part def`/`connect` 是模型事实。仅在**缺结构类视图且有结构元素**时补，不做无条件兜底。
                elif (not ({"BDD", "PKG", "IBD"} & set(view_types))
                      and self._code_has_structure(code)):
                    view_types = list(view_types) + ["BDD", "IBD"]
            # 3) 其他意图：按意图映射（chat/knowledge_qa 等映射为空 → 不生成视图）
            elif intent is not None:
                mapped = INTENT_VIEWS.get(intent)
                if not mapped:
                    return None
                view_types = mapped
            else:
                view_types = None
            views = generate_views_from_sysml(code, view_types=view_types, intent=intent)
            # P1b-1：模型质量三件套（约束/追溯/一致性）
            try:
                from core.domain.model_quality import attach_quality_to_views
                views = attach_quality_to_views(views, code)
            except Exception:
                pass
            # P2：校验摘要挂到 views 的兄弟键（与既有 quality_check 同级；前端只迭代 views.views，零影响）
            if _chk and isinstance(views, dict):
                views["check"] = _chk
            # ★ 2026-11-18 出口闸门（与入口闸门互补）：**投影后所有视图都空** ⇒ 返回 None。
            #   入口闸门挡的是「提示词被当代码」（无声明语句）；这道挡的是「代码形状对、
            #   但投影出来一个元素都没有」（如只有 package 壳、或引用全失效）。
            #   理由：一张 nodes=0/edges=0 的「块定义图」对用户没有任何信息量，
            #   却会让前端声称「视图 2」并把正文搬进代码 tab —— 正是米爸报的现象。
            #   ⚠️ **范围不许扩大**：用户**显式指定**了视图类型时保留（哪怕空）——
            #      他要的是「需求图」，而代码里没有需求，此时 `warnings`
            #      「视图最小输入集缺失：requirement（请先补充对应模型元素）」
            #      正是他需要的反馈。丢弃它等于把「缺什么」也一起藏了。
            if isinstance(views, dict):
                _vs = views.get("views") or {}
                # ★★ 2026-11-24（conv 1000000014 实证）：**逐视图剔除空壳**。
                #   原实现只在"全部视图都空"时整体返回 None ⇒ 8 个视图里
                #   STM(nodes=0)/UC(nodes=0) 两张空图照旧出现在切换区，
                #   用户看到"视图 8 个"却有两个点进去什么都没有。
                #   口径：**用户显式指定的保留**（空 = 缺输入的反馈，见下），
                #   自动推断出来的空壳直接丢掉（它们只是关键词误命中）。
                if _vs and not user_views:
                    _keep = {k: v for k, v in _vs.items()
                             if isinstance(v, dict) and (v.get("nodes") or v.get("edges"))}
                    if _keep and len(_keep) != len(_vs):
                        try:
                            _dropped = sorted(set(_vs) - set(_keep))
                            views["views"] = _keep
                            views["empty_dropped"] = _dropped
                        except Exception:
                            pass
                if _vs and not user_views and not any(
                        (isinstance(v, dict) and (v.get("nodes") or v.get("edges")))
                        for v in (views.get("views") or {}).values()):
                    return None
            return views
        except Exception:
            return None


    # ⚠️ 2026-11-03（平台化改造）：`_gen_alternatives` 已**移除**。
    #   多方案对比不再由管线抽取 LLM 正文生成，而是走**平台工具** `alternatives_score`：
    #   模型调用工具 → 结果进 `card_data.exec.tools` → 前端按**工具名**渲染（与覆盖性
    #   工具 covTryCard 同款机制）。
    #   ⇒ 管线**不认识**"多方案"这个概念；换维度/改权重/改编排规则**都不必改本文件**。

    @staticmethod
    def _extract_stream_deltas(chunk):
        """解析 OpenAI 兼容 SSE 块，提取 delta.reasoning_content（思考）与 delta.content（正文）。

        chunk 形如 'data: {...}\\n\\n'；返回 [{"reasoning": str, "content": str}, ...]。
        """
        text = chunk if isinstance(chunk, str) else str(chunk)
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("data:"):
                payload = line[5:].strip()
                if payload == "[DONE]":
                    continue
                try:
                    obj = json.loads(payload)
                    delta = obj.get("choices", [{}])[0].get("delta", {}) or {}
                    reasoning = delta.get("reasoning_content") or ""
                    content = delta.get("content") or ""
                    if reasoning or content:
                        yield {"reasoning": reasoning, "content": content}
                except Exception:
                    continue

    def _report_card_fields(self, intent, content, user_input="") -> dict:
        """报告类意图：在**落库前**把结构化章节写进 card_data（2026-11-27 根因闭合）。

        此前 `report = _rg.structure(...)` 在落库之后才算、只进 SSE done 事件，
        card_data 里根本没有 sections/report ⇒ `_archive_artifacts` 复用修复是死代码，
        产物恒为单节「正文」。这里统一算一次，流式/非流式两条路径共用。

        返回空 dict 表示非报告意图（零行为变更）。失败时返回空 dict（fail-safe）。
        """
        if intent != "report_generation":
            return {}
        try:
            from services.report_generator import report_generator as _rg
            _rtype = _rg.detect_report_type(str(user_input or "")[:120]
                                            + " " + str(content or "")[:80])
            _rep = _rg.structure(str(user_input or "")[:80], content or "",
                                 report_type=_rtype)
            _out = {"report": _rep, "sections": _rep.get("sections") or [],
                    "report_type": _rtype}
            # 变更影响图谱：_build_report_material 暂存的图数据随报告落库
            if _rtype == "impact":
                _g = getattr(self, "_last_impact_graph", None) or {}
                for _gk in ("impact_nodes", "impact_edges", "change_source",
                            "impact_levels", "depth", "direction", "risk_analysis"):
                    if _g.get(_gk) not in (None, "", [], {}):
                        _out[_gk] = _g[_gk]
            return _out
        except Exception:
            return {}

    def _build_rich_card(self, intent, retrieval, branch, user_input="", provider_id=None):
        """Build structured card data based on intent type."""
        if intent == "requirement_analysis":
            return self._card_candidates(retrieval, branch)
        elif intent == "impact":
            return self._card_impact(retrieval, branch, user_input, provider_id)
        elif intent == "review":
            return self._card_review(retrieval, branch)
        return {}

    def _card_candidates(self, retrieval, branch):
        """FR-MG-2/FR-HIL-1: Candidate requirement entries for human confirmation."""
        conn = get_db()
        try:
            candidates = conn.execute(
                "SELECT id, name, entity_type, properties, confidence FROM entities "
                "WHERE entity_type='需求' AND status='candidate' AND branch=? LIMIT 10", (branch,)
            ).fetchall()
        finally:
            # 2026-11-29 OCR 审查（medium）：查询抛异常时连接不回收（连接泄漏）。
            conn.close()
        conflicts = []
        rels = conn.execute(
            # 2026-11-29 OCR 审查（high）：候选需求按 branch 过滤，但 CONFLICTS
            # 关系查询无 branch 约束 ⇒ dev 分支的卡片会混入 personal/release
            # 同名实体的冲突关系（entities 主键是 (id, branch)）。
            "SELECT r.*, e1.name as src_name, e2.name as tgt_name FROM relations r "
            "JOIN entities e1 ON r.source_id=e1.id JOIN entities e2 ON r.target_id=e2.id "
            "WHERE r.relation_type='CONFLICTS' AND r.status='candidate' "
            "AND e1.branch=? AND e2.branch=?", (branch, branch)
        ).fetchall()
        conn.close()
        items = []
        for c in candidates:
            props = json.loads(c["properties"]) if c["properties"] else {}
            items.append({
                "id": c["id"], "text": props.get("text", c["name"]),
                "source": props.get("source", "-"), "score": props.get("score", 0),
            })
        for r in rels:
            conflicts.append({"new": r["src_name"], "existing": r["tgt_name"]})
        return {"candidates": items, "conflicts": conflicts, "total_candidates": len(items)}

    def _llm_extract_change(self, user_input: str, provider_id=None) -> dict:
        """D1 结构化变更抽取（2026-09-16）：从变更描述中提取 {name, attribute, old_value, new_value, reason}。

        - name：变更对象（模型元素/参数/指标名称），供变更源匹配；
        - attribute/old_value/new_value：填充报告 1.2 变更内容表（缺失项由前端标"待验证"）；
        - reason：变更理由（技术必要性/业务驱动）。
        Mock 或解析失败 → 返回 {}（调用方回退规则子串匹配，报告按"不臆造"标注待验证）。
        """
        if not user_input or len(str(user_input).strip()) < 2:
            return {}
        try:
            from llm import llm_client
            resp = llm_client.chat(
                [{"role": "system", "content": (
                    "你是 MBSE 变更影响分析助手。从用户的变更描述中提取结构化变更信息，只输出一个 JSON 对象："
                    '{"name": "变更对象元素名称（如 功耗预算/V波段链路）", '
                    '"attribute": "被变更的属性/参数名（如 发射功率），无则 null", '
                    '"old_value": "当前值/基线值，无则 null", '
                    '"new_value": "目标值，无则 null", '
                    '"reason": "变更理由（技术必要性/业务驱动），无则 null"}。'
                    "不得虚构数值；描述中没有的信息输出 null。不要输出任何其他文字。")},
                 {"role": "user", "content": str(user_input)[:400]}],
                provider_id=provider_id,
                _intent="impact_change_extract",
            )
            msg = (resp.get("choices") or [{}])[0].get("message", {})
            content = (msg.get("content") or "").strip()
            import re as _re
            m = _re.search(r"\{[^{}]*\}", content, _re.S)
            if not m:
                return {}
            obj = json.loads(m.group(0))
            out = {}
            for k in ("name", "attribute", "old_value", "new_value", "reason"):
                v = str(obj.get(k) or "").strip()
                if v and v.lower() not in ("null", "none", "unknown", "待验证"):
                    out[k] = v
            return out
        except Exception:
            return {}
        return None

    def _llm_impact_advice(self, change_source: dict, affected: list,
                           edges: list, provider_id=None) -> dict | None:
        """LLM 生成变更影响分析的「影响程度解读 + 风险建议」（FR-CIA-2 影响程度分析）。

        输入为结构化影响集（变更源 + 受影响节点 + 影响边），输出风险条目
        [{level, title, desc, advice}]；解析失败/无 LLM 时返回 None，由调用方规则兜底。
        """
        try:
            from llm import llm_client
            top = sorted(affected, key=lambda n: -(n.get("score") or 0))[:8]
            ctx = {
                "change_source": change_source.get("name", ""),
                "direct": sum(1 for n in affected if n.get("impact") == "direct"),
                "indirect": sum(1 for n in affected if n.get("impact") == "indirect"),
                "high": sum(1 for n in affected if n.get("level") == "high"),
                "mid": sum(1 for n in affected if n.get("level") == "mid"),
                "low": sum(1 for n in affected if n.get("level") == "low"),
                "top_nodes": [{"name": n.get("name"), "type": n.get("type"),
                               "depth": n.get("depth"), "score": n.get("score")} for n in top],
                "relation_types": sorted({e.get("type") for e in edges}),
            }
            resp = llm_client.chat(
                [{"role": "system", "content": (
                    "你是 MBSE 变更影响分析专家。基于给定的变更源与影响集，输出 2-5 条风险与处置建议。"
                    "只输出一个 JSON 数组，格式：[{\"level\":\"high|mid|low\",\"title\":\"风险标题\","
                    "\"desc\":\"影响说明（含影响深度与广度）\",\"advice\":\"处置建议\"}]。"
                    "不要输出任何其他文字。")},
                 {"role": "user", "content": json.dumps(ctx, ensure_ascii=False)[:2500]}],
                provider_id=provider_id, _intent="impact_advice",
            )
            msg = (resp.get("choices") or [{}])[0].get("message", {})
            content = (msg.get("content") or "").strip()
            import re as _re
            m = _re.search(r"\[[\s\S]*\]", content)
            if m:
                items = json.loads(m.group(0))
                if isinstance(items, list):
                    return [{"level": i.get("level", "mid"), "title": str(i.get("title", ""))[:60],
                             "desc": str(i.get("desc", ""))[:200], "advice": str(i.get("advice", ""))[:200]}
                            for i in items[:5] if i.get("title")]
        except Exception:
            return None
        return None

    def _card_impact(self, retrieval, branch=None, user_input="", provider_id=None):
        """FR-CIA-1~4: 参数化变更影响分析（会话入口路径）。

        从 user_input 解析影响深度/方向（「N 层」「全部」「上游/下游」）；
        变更源优先级：输入元素名匹配 → 检索实体 → 兜底 REQ-BC-002；
        支持直接/间接区分 + 影响度分级（高/中/低，关系权重 × 层衰减）+ 无源/歧义引导结构；
        结果附深度/广度结构化统计（depth_stats/type_stats/rel_type_stats/domain_stats）与风险建议。
        """
        import re as _re
        conn = get_db()
        try:
            # 消费侧：影响分析只基于已发布(release)分支图谱（不混入开发中 dev 数据）
            kb_branches = GraphRAG._release_branches(conn)
            in_sql = ",".join("?" * len(kb_branches))
            entities = [dict(e) for e in conn.execute(
                f"SELECT id, name, entity_type, status FROM entities WHERE status!='deprecated' AND branch IN ({in_sql})",
                kb_branches
            ).fetchall()]
            relations = [dict(r) for r in conn.execute(
                f"SELECT r.*, e1.name as src_name, e2.name as tgt_name FROM relations r "
                f"JOIN entities e1 ON r.source_id=e1.id JOIN entities e2 ON r.target_id=e2.id "
                f"WHERE r.status!='deprecated' AND r.branch IN ({in_sql})",
                kb_branches
            ).fetchall()]
        finally:
            # 2026-11-29 OCR 审查（medium）：任一查询抛异常时连接不回收（连接泄漏）。
            conn.close()

        # ── 参数解析（自然语言 → 深度/方向）──
        depth = 3
        m = _re.search(r"(\d+)\s*(层|hop|hops|级)", user_input or "", _re.I)
        if m:
            depth = max(1, min(int(m.group(1)), 10))
        elif any(k in (user_input or "") for k in ("全部", "不限", "所有层")):
            depth = 0  # 0 = 不限深度
        direction = "both"
        if _re.search(r"上游|up(stream)?", user_input or "", _re.I):
            direction = "up"
        elif _re.search(r"下游|down(stream)?", user_input or "", _re.I):
            direction = "down"

        # ── 变更源解析：LLM 抽取 → 图谱匹配 → 输入子串 → 检索实体 → 兜底 ──
        change_source, err = None, None

        def _ambig(cands):
            return {"ok": False, "code": "SOURCE_AMBIGUOUS",
                    "reason": f"匹配到 {len(cands)} 个候选变更源元素",
                    "impact": "需先确认分析对象后才能传播影响",
                    "actions": ["select_candidate"],
                    "candidates": [{"id": e["id"], "name": e["name"], "type": e["entity_type"]}
                                   for e in cands[:10]]}

        # 1) LLM 结构化变更抽取（name 供变更源匹配；attribute/old/new/reason 供报告 1.2/1.3，2026-09-16 D1）
        _chg_ext = self._llm_extract_change(user_input, provider_id) or {}
        _ext = (_chg_ext.get("name") or "").strip()
        if _ext:
            _eq = _ext.lower()
            _exact = [e for e in entities if (e.get("name") or "").lower() == _eq]
            if len(_exact) == 1:
                change_source = _exact[0]
            elif len(_exact) > 1:
                err = _ambig(_exact)
            else:
                _m = [e for e in entities
                      if (e.get("name") or "").lower()
                      and (_eq in e["name"].lower() or e["name"].lower() in _eq)]
                if len(_m) == 1:
                    change_source = _m[0]
                elif len(_m) > 1:
                    err = _ambig(_m)
        # 2) 回退：原始输入子串匹配（现状规则，LLM 抽取失败/无 key 时兜底）
        if not change_source and not err:
            q = (user_input or "").lower()
            if q:
                matched = [e for e in entities
                           if (e.get("name") or "").lower() and e["name"].lower() in q]
                if len(matched) == 1:
                    change_source = matched[0]
                elif len(matched) > 1:
                    err = _ambig(matched)
        # 3) 检索实体
        if not change_source and not err:
            for e in retrieval.get("entities", []):
                if e.get("status", "") != "deprecated":
                    change_source = e
                    break
        # 4) 兜底
        if not change_source and not err:
            for e in entities:
                if "REQ-BC-002" in e["id"] or "BC-002" in e["id"]:
                    change_source = e
                    break
        if not change_source and not err:
            err = {"ok": False, "code": "NO_CHANGE_SOURCE",
                   "reason": "未识别到变更源：描述过于宽泛或图谱中无匹配元素",
                   "impact": "无法确定分析起点，无法传播影响",
                   "actions": ["select_source", "retry"]}
        if err:
            return {**err, "params": {"depth": depth, "direction": direction, "relation_types": []}}

        # ── 变更类型解析（2026-09-15 报告 2.0：关键词 → LLM 兜底）──
        change_type, change_desc = "attribute", (user_input or "").strip()
        if _re.search(r"改名|重命名|更名|rename", user_input or "", _re.I):
            change_type = "rename"
        elif _re.search(r"删除|移除|去掉|delete", user_input or "", _re.I):
            change_type = "delete"
        elif _re.search(r"接口|端口|连接关系|interface", user_input or "", _re.I):
            change_type = "interface"
        elif _re.search(r"参数|取值|阈值|预算|指标值|value", user_input or "", _re.I):
            change_type = "value"

        # ── 调用共享影响引擎（报告 2.0：变更类型感知 + CPM-lite 路径枚举 + 组合风险）──
        # P1 2026-09-01：graph_db.enabled 时优先 SPARQL 真图遍历（分层 BFS，分支命名图），
        # 空网络/异常回退 SQLite 全量（分析结果字段与 analyze_graph 兼容）。
        try:
            from core import config
            if config.as_bool("graph_db", "enabled"):
                from adapters.graph_db import get_writer, fetch_impact_network
                _w = get_writer(True, config.get("graph_db", "backend", "pyoxigraph"),
                                config.get("graph_db", "path", ""),
                                config.get("graph_db", "use_memory", False))
                try:
                    _fc = get_db()
                    try:
                        _net = fetch_impact_network(_w, _fc, change_source, depth,
                                                    direction, branches=kb_branches)
                    finally:
                        _fc.close()
                    if _net and _net.get("nodes"):
                        entities, relations = _net["nodes"], _net["edges"]
                finally:
                    _w.close()
        except Exception:
            pass  # 图库路径失败 → 回退 SQLite 全量

        # rename 专用路径：名字是标识的显示层，结构依赖零传播 → 引用扫描（不跑 BFS）
        if change_type == "rename":
            from services.impact_engine import scan_name_references, decide_recommendation
            _rc = get_db()
            try:
                refs = scan_name_references(_rc, change_source.get("name", ""))
            finally:
                _rc.close()
            card = {"ok": True, "change": {"type": "rename", "desc": change_desc, "type_label": "改名"},
                    "change_source": change_source, "references": refs,
                    "params": {"depth": depth, "direction": direction, "change_type": "rename",
                               "change_desc": change_desc, "relation_types": [], "reference_sources": [],
                               "use_vector": False}}
            card["decisions"] = decide_recommendation(card)
            return card

        from services.impact_engine import analyze_graph_v2, decide_recommendation
        card = analyze_graph_v2(entities, relations, change_source, depth, direction,
                                change_type=change_type, change_desc=change_desc)
        # 混合溯源（FR-CIA-1，2026-09-15 落地）：受影响 Top 元素 → 向量库文档证据。
        # 图谱是主证据源；知识库不完整时用向量库检索补充佐证（evidence + use_vector 真实置位）。
        try:
            from services.impact_engine import attach_evidence
            _ev_conn = get_db()
            try:
                attach_evidence(_ev_conn, card)
            finally:
                _ev_conn.close()
        except Exception:
            pass
        # D1 结构化变更字段（2026-09-16）：填充报告 1.2 变更内容表 / 1.3 变更理由（缺失项前端标待验证）
        try:
            _chg = card.get("change") or {}
            _chg["attribute"] = _chg_ext.get("attribute") or ""
            _chg["old_value"] = _chg_ext.get("old_value") or ""
            _chg["new_value"] = _chg_ext.get("new_value") or ""
            _chg["reason"] = _chg_ext.get("reason") or ""
            card["change"] = _chg
        except Exception:
            pass
        # S2/C3 基线元数据（2026-09-16）：分支 + 已发布版本 + 悬空实例一致性扫描 → 报告第 2 章
        try:
            from services.impact_engine import baseline_meta
            _bm = get_db()
            try:
                card["baseline"] = baseline_meta(_bm, kb_branches)
            finally:
                _bm.close()
        except Exception:
            pass
        # 重测清单 + 工作量估算表（报告 2.0 P3，Wiegers 面向三）
        try:
            from services.impact_engine import build_retest_plan
            card = build_retest_plan(entities, relations, card)
        except Exception:
            pass
        # 决策建议（可解释规则引擎，FR-CIA 报告 2.0 执行摘要）
        try:
            card["decisions"] = decide_recommendation(card)
        except Exception:
            pass
        # LLM 风险建议（解析失败时引擎内的规则风险兜底已存在）
        affected = [n for n in card.get("impact_nodes", []) if n["impact"] != "source"]
        _advice = self._llm_impact_advice(change_source, affected,
                                          card.get("impact_edges", []), provider_id)
        if _advice:
            card["risk_analysis"]["risks"] = card["risk_analysis"]["risks"] + _advice[:4]
        return card

    def _card_review(self, retrieval, branch=None):
        """FR-VR-1/FR-VC-1~5: Review results structured data."""
        conn = get_db()
        total = conn.execute("SELECT COUNT(*) FROM entities WHERE status!='deprecated'").fetchone()[0]
        reviewed = conn.execute("SELECT COUNT(*) FROM entities WHERE status='reviewed'").fetchone()[0]
        candidates = conn.execute("SELECT COUNT(*) FROM entities WHERE status='candidate'").fetchone()[0]
        conflicts = conn.execute("SELECT COUNT(*) FROM relations WHERE relation_type='CONFLICTS'").fetchone()[0]
        conn.close()
        # 2026-11-29 OCR 审查（low）：原式为 `min(60 + reviewed*5 - conflicts*10, 100)`，
        # conflicts 一多 score 会变成负数（前端进度/评级显示异常）⇒ 补下限 0。
        score = max(0, min(60 + reviewed * 5 - conflicts * 10, 100))
        issues = []
        if conflicts > 0:
            issues.append({"level": "error", "type": "逻辑一致性", "desc": f"检测到 {conflicts} 项指标冲突", "fix": "发起变更影响分析后归并"})
        if candidates > 0:
            issues.append({"level": "warning", "type": "规范符合性", "desc": f"{candidates} 个候选元素待审核", "fix": "提交知识工程师审核"})
        # 2026-11-29 OCR 审查（low）：这两条原来是无条件 append 的**硬编码发现**
        # （"部分模块未应用构造型" / "吞吐指标高于近3年均值"），不论实际数据如何都报，
        # 等于伪造质量问题。无对应数据源 ⇒ 不输出；宁可比真实情况少报，不可编造。
        return {
            "score": score, "total_elements": total, "reviewed": reviewed, "candidates": candidates,
            "syntax_errors": conflicts,
            # 2026-11-29：logic_issues 原为 conflicts + 2、info_hints 恒为 1、
            # spec_deviations 借用 candidates —— 三处都不是真实计数，改为真实值。
            "logic_issues": conflicts,
            "spec_deviations": 0, "info_hints": 0,
            "issues": issues, "conclusion": "有条件通过" if score >= 70 else "不通过",
        }

    # ── 附件内容解析：上传资料 → 文本（参与检索与 LLM 上下文）──
    # 支持的文本类：txt/md/csv/json/xml/log/sysml；pdf（pdfplumber）；docx；xlsx（openpyxl）
    # 图片/zip/ppt 等无法直接解析 → 跳过并在返回中标注（前端展示"未解析"）
