# -*- coding: utf-8 -*-
"""AgentPipeline Mixin：任务分解、本体提示与提示词模板。

由 tools/split_pipeline.py 从 agent/pipeline.py 机械切分而成；⚠️ 切分脚本**已一次性执行完毕、不可重跑**—— 此后本文件按普通源码维护（方法体与其它模块一样可直接改）。

注：切分脚本自身已声明「一次性、不可重跑」（见其文件头），故此处可安全叠加人工增强。
P0（2026-09-19）：_build_model_code_req 追加 L0 硬约束卡，见 v2_constraints。
"""
from .common import *
from .v2_constraints import build_l0_card


class PromptMixin:
    """任务分解、本体提示与提示词模板。"""

    def task_decompose(self, user_input: str, intent: str) -> dict:
        """P1 意图结构化拆解（文章：意图识别不是分类任务，是拆解任务）。

        仅对建模类意图执行（需求/设计/影响/评审/报告），输出 slots
        {goal, entities[], constraints[], scope{}}；LLM 不可用/Mock/解析失败 → {} 降级（确定性）。
        """
        if intent not in ("requirement_analysis", "design", "impact", "review", "report_generation"):
            return {}
        # P1-4 L3（2026-10-01）：澄清续答文本是**整段**进来的，直接拆会把
        #   「问题「…」→ 回答：设计/建模：理解用户意图，SysML v2建模与视图代码」这类
        #   **元对话壳**也拆成"约束"。实测 conv=514：同一段 132 字符文本出现 3 次
        #   （id 3002/3010/3012），产出的 constraints 里有 7~8 条是这类噪声
        #   （`先理解用户意图`/`需先理解用户意图`/`使用SysMLv2建模与视图代码` 等）。
        #   这里先抽取 `原请求：` 之后的用户本意再拆。
        try:
            from core import config as _cfg
            if bool(_cfg.get("slots", "sanitize_clarify_input", True)):
                user_input = extract_original_request(user_input)
        except Exception:
            user_input = extract_original_request(user_input)
        try:
            from llm import llm_client
            resp = llm_client.chat([
                {"role": "system", "content": (
                    "你是 MBSE 任务拆解器。把用户任务拆成结构化 JSON："
                    '{"goal":"任务目标(20字内)","entities":["涉及实体/对象"],"constraints":["约束条件"],"scope":{"time":"时间范围","region":"区域范围","metric":"关注指标"}}。'
                    '只输出 JSON 对象，无法拆解时输出 {"goal":"","entities":[],"constraints":[],"scope":{}}，不要其他文字。')},
                {"role": "user", "content": str(user_input)[:500]}],
                _intent="task_decompose")
            content = (resp.get("choices") or [{}])[0].get("message", {}).get("content") or ""
            slots = self._parse_json_block(content)
            if not isinstance(slots, dict):
                return {}
            slots.setdefault("goal", "")
            slots.setdefault("entities", [])
            slots.setdefault("constraints", [])
            slots.setdefault("scope", {})
            return slots
        except Exception:
            return {}

    @staticmethod
    def _parse_json_block(text: str):
        """容错解析 LLM 输出的 JSON 块：剥代码围栏 → 首尾大括号/中括号整体截取 → json.loads。

        用首尾配对而非非贪婪正则——避免嵌套对象（如 scope{...}）被提前截断。
        解析失败返回 None。
        """
        if not text:
            return None
        t = re.sub(r"```(?:json)?|```", "", text).strip()
        for open_ch, close_ch in (("{", "}"), ("[", "]")):
            s, e = t.find(open_ch), t.rfind(close_ch)
            if s != -1 and e > s:
                try:
                    return json.loads(t[s:e + 1])
                except Exception:
                    continue
        return None

    def _build_ontology_hint(self) -> str:
        """KB-P4：本体语义层——从本体加载类型/关系约束文本注入 system prompt，
        约束 LLM 按本体 schema 抽取实体/关系（对齐米爸要求：本体用于 AI Agent 语义层）。"""
        try:
            from database import get_db
            conn = get_db()
            try:
                from core.domain.ontology_semantics import OntologyValidator
                text = OntologyValidator(conn).schema_text()
                # 2026-11-24 第二期：告诉模型「对象级上下文可按需查询」。
                # 本函数仍只注入 schema + 能力提示（保持块可缓存）；
                # 具体对象数据由 ContextMixin._render_ontology_context 在检索命中时
                # 注入 retrieval 块（A1，2026-11-24），避免在此处提前暴露/膨胀 prompt。
                text += ("\n\n【运行期本体查询能力】当用户问到具体对象（需求/部件/接口编号或名称）时，"
                         "应先通过实体链接取得该对象的属性、关系与类型约束，再组织回答；"
                         "不得仅凭名称相似度推测对象间关系。查不到对象时明确说明，不要编造。")
                return text
            finally:
                conn.close()
        except Exception:
            return ""

    def _build_boundary_hint(self) -> str:
        """P0-③（2026-09-11）：本体边界说明——注入 AI system_prompt 约束 LLM 不超纲回答。

        依据：本体技术栈报告（文章三）§3.5——本体的 3 大局限（常识边界/完全未知/自我意识）。
        静态函数（ontology_semantics.boundary_text）不需要 DB 连接；Agent 端拼装 system
        prompt 时在 schema 之后追加，确保 AI 看到"本体给不了什么"的边界。
        """
        try:
            from core.domain.ontology_semantics import boundary_text
            return boundary_text()
        except Exception:
            return ""

    @staticmethod
    def _is_v2_code_agent(agent_def) -> bool:
        """该 Agent 是否「产出/处理 SysML v2 代码」。

        2026-09-20 新增。**单一事实来源 = `agent_tools` 是否绑定 `sysml_v2_validate`**：
        该绑定由 register_sysml_check_tools.py 的「显式名单 + 规则发现」在**服务启动时**幂等写入，
        规则是「active 且 system_prompt 含 SysML 且含『代码』」⇒ 谁产码，谁就同时拿到
        「本地校验工具」与「L0 硬约束卡」，两者不会漂移。
        为什么不用 prompt 直判：chat / knowledge_qa 的 prompt 里也出现「SysML」「代码」
        （它们是**路由/问答**措辞：「SysML v2建模与代码生成 → MBSE模型设计专家」），
        直判会把 1473 token 的 L0 卡撒给通用闲聊（实测副作用，已回退）。
        新建的建模 Agent 在下次服务启动时自动被规则发现并绑定，故无需改任何代码。
        查不到（未绑定 / DB 不可用）→ False，回到改动前行为。
        """
        name = ""
        if isinstance(agent_def, dict):
            name = str(agent_def.get("name") or "")
        else:
            name = str(getattr(agent_def, "name", "") or "")
        if not name:
            return False
        try:
            from database import get_db
            conn = get_db()
            try:
                row = conn.execute(
                    "SELECT 1 FROM agent_tools at JOIN agents a ON a.id=at.agent_id "
                    "WHERE a.name=? AND at.tool_name='sysml_v2_validate' AND at.enabled=1",
                    (name,)).fetchone()
                return bool(row)
            finally:
                conn.close()
        except Exception:
            return False

    def _build_model_code_req(self, intent: str, agent_def=None) -> str:
        """建模类意图：要求 LLM 在正文末尾输出完整 SysML v2 (KerML) 模型代码块，
        供自动投影 BDD/IBD/REQ 等视图与前端「代码/视图」切换查看（问题3修复）。

        P0（2026-09-19）：追加 **L0 硬约束卡**（v2_constraints.L0_CARD）——
        此前这里只有输出格式要求、一条语法规则都没有，LLM 每轮重复犯同样的语法/语义错
        （真机实测一个 156 行 TMS 模型 7 条语义错）。本方法是**流式与非流式两条路径的
        唯一共用注入点**（stream.py / execute.py 同调），改一处即两条路径同时生效。
        开关：core/config.py → sysml.l0_card_enabled / sysml.l0_card_extra。
        """
        if not intent and not self._is_v2_code_agent(agent_def):
            return ""
        if intent in ("design", "requirement_analysis", "impact", "review"):
            pass
        elif "建模" in str(intent) or "sysml" in str(intent).lower():
            pass
        elif self._is_v2_code_agent(agent_def):
            # 2026-09-20：编排会把「生成 V2 模型代码」派给**视图生成类 Agent**（实测 run 367
            # 派给「结构视图生成」），而这些名字里没有 design/sysml/建模 字样 → 此前整段 L0 卡
            # 漏注入，模型直接带着 14 条语法错交付。改为按 Agent **能力**判定 —— 判据是
            # `_is_v2_code_agent`（**查 `agent_tools` 是否绑定 `sysml_v2_validate`**），
            # 与 register_sysml_check_tools 的绑定规则同源；**不是**用 prompt 文本直判
            # （prompt 直判会把 L0 卡撒给 chat/knowledge_qa，实测副作用已回退）。
            pass
        else:
            return ""
        return ("\n【建模输出要求】当前为系统建模任务，请在正文末尾以天然语言围栏代码块输出一份完整、"
                "可直接导入建模工具的 SysML v2 (KerML) 模型代码，代码块统一使用 ```sysml 语言标签包裹；"
                "内容覆盖：包(package)、块定义(part def/part usage)、接口(interface def/usage)、"
                "需求(requirement def)+满足关系(satisfies)、以及必要的结构或行为语义；"
                "代码用于自动投影 BDD/IBD/REQ 等视图与前端「代码/视图」切换查看，请确保代码语义完整、可解析。\n"
                + build_l0_card())
    def _build_prompt_template(self, intent: str, user_input: str, user=None) -> str:
        """提示词实验室接入：按意图匹配 published 提示词模板（scenario/name 含意图关键词），
        变量插值（{{ontology_profile}}/{{user_input}}/{{intent}}）后注入 system prompt。
        无匹配返回空串——提示词实验室管理的模板自此真实作用于 AI 建模会话。

        P1-6「安装即可消费」（2026-09-16）：过一遍可消费判定——有插件映射但未安装/
        已停用/已下架的模板不参与匹配；无映射的旧体系原生模板不受影响。
        """
        try:
            from database import get_db
            conn = get_db()
            try:
                rows = conn.execute(
                    "SELECT id, name, scenario, content FROM prompts WHERE status='published'"
                ).fetchall()
                rows = list(rows)
                try:
                    from plugin_system import store as _pstore
                    _keep = _pstore.consumable_filter(conn, user)
                    rows = [r for r in rows if _keep("prompts", r["id"])]
                    # P1-6：插件侧提示词（无旧表承载）——须在 manifest.content 自带正文
                    for _pid in _pstore.plugin_ids_of_types(conn, "prompt", user):
                        _pe = _pstore.prompt_entry_from_plugin(conn, _pid)
                        if _pe:
                            rows.append({"id": 0, "name": _pe["name"],
                                         "scenario": _pe["scenario"], "content": _pe["content"]})
                except Exception as _e:                 # noqa: BLE001
                    # Fail-open 保留（插件侧异常不该让正常提示词消失），但这道 except
                    # 把 `consumable_filter` 自身也算在内 —— 它一炸就是"插件提示词全部
                    # 不出现"，属于用户可见的能力缺失，必须留痕。
                    logger.warning("插件提示词并入失败（本轮不注入插件提示词）: %s", _e)
            finally:
                conn.close()
        except Exception:
            return ""
        if not rows:
            return ""
        # P1-16 删 INTENTS：原用硬编码关键词匹配模板 name/scenario，改为意图名本身匹配
        #（prompts 表当前为空，无实际影响；未来模板应按意图名标注 scenario）
        intent_kws = [intent]
        best = None
        for r in rows:
            hay = f"{r['name'] or ''} {r['scenario'] or ''}"
            if any(k and str(k).lower() in hay.lower() for k in intent_kws):
                best = r
                break
        if not best or not best["content"]:
            return ""
        content = best["content"]
        content = content.replace("{{ontology_profile}}", self._build_ontology_hint())
        # ★ 2026-10-27（截断清单 P0-C1）：**取消** `str(user_input)[:2000]`。
        #   原实现把用户请求静默砍到 2000 字再注入模板 —— 而 user_input 本身已在
        #   messages 里、也在总预算之内，这里再切一刀纯属"凭固定字符数砍高信号内容"。
        #   实测：用户贴 V2 代码要求校验（12,476 字）时，模板段只剩前 16%，且**无任何标记**，
        #   模型以为用户只给了这么点东西。现按原文注入，总闸（total_budget_*）兜底。
        content = content.replace("{{user_input}}", str(user_input))
        content = content.replace("{{intent}}", intent)
        # 2026-09-17 S4：补齐模板声明过但此前未替换的占位符——种子模板
        # （database/seeds.py:170）声明的 variables 是 ["ontology_profile","linked_data_scope","output_schema"]，
        # 而旧实现只替换了 ontology_profile，导致 {{linked_data_scope}} / {{output_schema}} 原样进入
        # system prompt（模型读到裸占位符：既浪费 token 又语义残缺）。
        # 取值口径：这两项在 system prompt 里分别由「检索到的互联数据」段与「输出规范」段承载，
        # 故此处替换为指向该段的等价描述，而不是留空（留空会破坏模板句子结构）。
        content = content.replace("{{linked_data_scope}}", "下方「检索到的互联数据」段所列来源")
        content = content.replace("{{output_schema}}", "自然语言正文（不展示需求/实体编号）")
        # 兜底清扫：模板作者写错/新增了未识别的 {{变量}} 时，不允许裸占位符泄漏进 prompt
        content = re.sub(r"\{\{[A-Za-z0-9_]+\}\}", "", content)
        return f"\n【提示词模板 · {best['name']}（来自提示词实验室）】\n{content}\n"

    # ══ 2026-09-17 S4：流式(stream) 与非流式(execute) 两条路径**共用**的装配片段 ══
    # 背景：这两个路径各自内联了一份约 2,100 字的 system prompt（约 95% 相同），
    #   任何一处改文案都要记得改另一处，已出现过口径漂移。此处收敛为单一实现，两侧只负责拼接顺序。

    #: Agent prompt 的**段名契约**（8 个视图生成 Agent 实测完全一致，2026-11）。
    #: 顺序即优先级，越前越必留。
    _ROLE_SECTIONS = ("职责", "输入", "输出", "工作流程", "约束",
                      "视图规范参考", "输出示例")

    #: 必留段：砍掉任一段都会直接损害产出正确性。
    #:   · 约束 / 输出示例 —— 这些 Agent 的 prompt 里明写"语法形式以【输出示例】为唯一依据"，
    #:     示例是**唯一的语法权威**；砍掉它模型就自由发挥 ⇒ 回到"每轮重复犯同样的语法错"
    #:     （v2_constraints 模块注释里记录的就是这个原始事故）。
    #:   · 职责 / 输入 / 输出 / 工作流程 —— 干活必需的规程，量小（8 Agent 合计 8.5k tok）。
    _ROLE_MUST_KEEP = ("职责", "输入", "输出", "工作流程", "约束", "输出示例")

    #: 可裁段：与示例高度重叠，信息可从示例推出。整段留一行占位（细节在 DB，追问可恢复）。
    _ROLE_TRIMMED = ("视图规范参考",)

    _ROLE_TRIM_PLACEHOLDER = "（本段已折叠：内容与上方【输出示例】高度重叠，需要时可直接查看 Agent 定义原文）"

    @classmethod
    def _split_role_sections(cls, raw: str):
        """把 Agent prompt 按段名切成 [(标题, 原始标题行, 正文)]。

        ★ 标题写法**不统一**（实测 2026-11，8 个视图 Agent 全是 mixed）：
            活动图生成/需求/IBD/结构/用例 → `## 职责`（二级+空格）
            参数视图/状态机/顺序视图      → `#职责`（一级+无空格），但 `## 视图规范参考` 是二级
          首版正则要求 `#{2,3}\\s+` ⇒ **3 个 Agent 整段解析为空**（实测 Q2 表"全 0"）。
          ⇒ 这里必须同时容忍两种写法。

        ★ 返回**原始标题行**而不是规范化标题：装配时必须原样写回，
          否则 `## 职责` 被拼成 `职责` ⇒ 下游再解析就认不出段名（首版踩过：
          装配后 token 回来了但段名全丢，等于把"有序结构"退化成"一堆文本"）。

        无标题（短 prompt / 聊天类 Agent）→ 返回单段，调用方按原样处理。
        """
        import re as _re
        secs, cur, head, buf = [], None, None, []
        pat = _re.compile(r"^(#{1,6})\s*(.+?)\s*$")
        for line in (raw or "").splitlines():
            m = pat.match(line)
            title = m.group(2).strip() if m else ""
            if title and any(k in title for k in cls._ROLE_SECTIONS):
                secs.append((cur, head, "\n".join(buf)))
                cur, head, buf = title, line, []
            else:
                buf.append(line)
        secs.append((cur, head, "\n".join(buf)))
        return secs

    def _build_output_contract(self, agent_def) -> str:
        """结构化输出契约块（来自 `agents.output_schema`，**不是**代码里的字面量）。

        ★ 2026-11-14（为什么必须有）：实测 `requirement_rule_check` / `requirement_conflict_check`
          等 Agent 的 system_prompt 末尾写着「输出必须是结构化 JSON（见 output_schema）」，
          但全仓 `output_schema` 只有两处消费：`registry` 存进 `_db_meta`、`studio` 保存接口 ——
          **提示词装配侧一次都没读过**。模型因此看不到契约，字段名全靠猜：
            · `covered_categories` 猜成 `checked_categories` ⇒ 「类别是否覆盖齐」恒判未覆盖
              ⇒ verdict 恒 `insufficient`（真机形态是"怎么检查都是数据不足"）；
            · `conflicts` / `checks` 猜错 ⇒ `parse_result_json` 拿不到数组 ⇒ 结论丢失。
          与 2026-10-13 `tools.input_schema`「SQL 早查了、从不注入」属同一类缺陷。

        安全边界：只注入**本 Agent 自己的** schema（DB 配置），不做任何推导或补全；
        schema 为空 ⇒ 返回 ""（绝大多数 Agent 无此配置，prompt 逐字节不变）。

        ★ 2026-11-15（米爸拍板 A）**从"只输出 JSON"改为"结论摘要 + JSON 块"**：
          原文案是"最终答复只输出一个 JSON 对象…JSON 之外不要写解释性散文"，
          于是聊天里看到的是一坨 2 万+ 字符的 ```json 代码块 —— 用户读不到结论，
          更关键的是**没有论述可以挂引用标识**：实测同一套引用机制，普通问答正文
          有 7 个 `[n]`，而需求校验 0 个（`§x.y` 却出现 88 次，全在 JSON 字符串里）。
          ⇒ 改为两段式：`≤6 行结论摘要（带 [n]）` + `一个 ```json 结构化块`。
          结构化解析不受影响：`services.requirement_checks.parse_result_json`
          已支持"围栏 + 前后文字"（raw_decode 逐段解码合并，见 §13.7）。
        """
        schema = getattr(agent_def, "output_schema", None)
        if not isinstance(schema, dict) or not schema:
            return ""
        import json as _json                          # 局部导入：本模块靠 `import *` 取名字，不依赖再导出
        try:
            body = _json.dumps(schema, ensure_ascii=False, indent=2)
        except Exception:
            return ""
        if len(body) > 4000:                      # 防御：异常大 schema 会挤掉语法权威段
            # 2026-11-29 OCR 审查（medium）：按字节硬切会产生半截 JSON（截断在
            # 对象/字符串中间）⇒ 模型读到坏契约。回退到最后一个完整行再截。
            _cut = body[:4000]
            _nl = _cut.rfind("\n")
            if _nl > 2000:
                _cut = _cut[:_nl]
            body = _cut + "\n…（schema 过长已截断）"
        return (
            "## 输出契约（OUTPUT CONTRACT · 必须遵守）\n"
            "最终答复由**两部分**组成，顺序不可颠倒：\n"
            "\n"
            "**第一部分：结论摘要（面向用户，≤6 行）**\n"
            "- 每行一个要点：对象/需求 + 结论 + 依据；先说结论，不要复述需求原文；\n"
            "- 凡引用标准条款，**必须紧跟该条款所在片段的来源序号**，"
            "写成 `§5.2.7 [2]` 这种样式（序号见检索块「可引用编号对照」）；\n"
            "- 这一部分**不写 JSON、不出现字段名**。\n"
            "\n"
            "**第二部分：结构化结果（面向系统）**\n"
            "- 紧跟**一个** ```json 代码块，内含**唯一一个** JSON 对象；"
            "字段名与层级必须与下列 JSON Schema 逐一对应"
            "（字段名不得改写、不得省略 required、不得用同义中文键替代）；\n"
            "- 只允许这一个代码块，其后不要再写任何内容。\n"
            "```json\n%s\n```\n" % body
        )

    def _build_role_block(self, agent_def, cap: int = 0) -> str:
        """角色化首段（Agent 专属角色块）。

        cap>0 → **段级装配**（流式路径）：超上限时折叠可裁段（`视图规范参考`），
               必留段（`约束` / `输出示例` / `职责` / …）**永不裁剪**；
        cap=0 → 不截断（非流式路径原行为）。

        ★ 2026-11-11 修正（此前是 `raw[:cap] + "…"` **纯字符腰斩**）：
          实测 8 个视图 Agent 的 prompt 为 2361~5956 tok，而 `_AGENT_ROLE_CAP=1200` **字符**
          （≈1098 tok）⇒ 活动图生成被砍 82%、参数视图 -74%，且：
            · 截断点落在 `## 工作流程` 第 3 条中间（句子腰斩）
            · `## 约束`(906) / `### 视图规范参考`(844) / `## 输出示例`(2309) **整段消失**
          即"省下的 token 是把最有约束力的部分删掉换来的"。而唯一能暴露这件事的
          `verify_sysml_baseline_cases.py` 只校验 L0 卡内容、不看 Agent prompt 是否被腰斩
          ⇒ 该问题长期未被发现。
        """
        raw = (getattr(agent_def, "system_prompt", "") or "").strip()
        if not raw:
            raw = "你是网络总体MBSE设计助手。"
        if not cap or len(raw) <= cap:
            return raw
        return self._assemble_role_sections(raw, cap)

    def _assemble_role_sections(self, raw: str, cap: int) -> str:
        """段级装配：超 cap 时折叠 `_ROLE_TRIMMED`，其余必留段**原样保留原始标题行**。

        仍超 cap 时（必留段本身就超）**不再腰斩** —— 按 Anthropic 建议
        "minimal ≠ short"：宁可多发，也不能把语法权威（示例/约束）砍掉。
        超出部分交由 `_apply_total_budget` 的总闸统一处置。
        """
        secs = self._split_role_sections(raw)
        if not any(t for t, _, _ in secs):
            # 无可识别段（短 prompt / 聊天类 Agent）⇒ 保持原截断行为，不改变既有语义
            return raw[:cap] + "…"
        out = []
        for title, head, body in secs:
            if title and any(k in title for k in self._ROLE_TRIMMED):
                out.append("%s\n%s\n" % (head, self._ROLE_TRIM_PLACEHOLDER))
            elif title:
                out.append("%s\n%s\n" % (head, body))
            else:
                out.append(body)          # 标题行本身等无标题内容
        res = "\n".join(out).strip()
        # 2026-11-29 OCR 审查（low）：原三元条件写反 —— 超长时不加省略号（被静默截断
        # 却看不出少了内容），短的时候反而加"…"。改为「超长才标省略」。
        return (res + "…") if len(res) > cap else res

    def _apply_role_manual_filter(self, role_text: str, ctx) -> str:
        """P0-7（2026-10-26）：按本轮**实际暴露的 MCP 工具**裁剪 role 里的工具手册段。

        实测依据（生产快照 + 真实 execute 链路）：
          · `智源对接agent` 的 `system_prompt` = **14,538 字符 / 8,995 tok**，
            其中 **14,531 字符（100%）是 58 个 MCP 工具的手册**，非工具叙述仅 7 字符；
          · 其余 16 个 active Agent 的手册占比**全部为 0%**（不受本改动影响）；
          · 上一轮已把 MCP 工具按需暴露到 `mcp_min_keep=8` ⇒ 手册里 50 个工具的说明
            对应的工具**本轮根本没进 tools payload** ⇒ 纯噪音；
          · 生产库该 MCP server `status='offline'` ⇒ 8,987 tok **100% 死重**。

        保守设计（任一情形 ⇒ 逐字节原样返回）：
          · 开关 `context_audit.role_manual_filter` 关闭（**默认关闭**）
          · role 里未识别到任何"工具名独占行首"的手册段
          · 本轮暴露集为空（不能把"没算出来"当成"全删"）
          · 切分拼回不等于原文（防正则吃字符）

        ⚠️ 为什么默认关闭：这是**改模型可见内容**，风险等级高于前几项（那些只改注入量）。
           必须先在生产看到 token 实际下降且任务正确率不掉，再逐步打开。
        """
        try:
            from core import config as _cfg
            if not bool(_cfg.as_bool("context_audit", "role_manual_filter", False)):
                return role_text
            _min_keep = int(_cfg.get("context_audit", "mcp_min_keep", 8) or 0)
            _top_n = int(_cfg.get("context_audit", "mcp_top_n", 0) or 0)
        except Exception:
            return role_text
        if not role_text:
            return role_text
        try:
            bound = self.registry.get_bound_mcp(ctx.intent)
        except Exception:
            return role_text
        if not bound:
            return role_text          # 该 Agent 不涉及 MCP ⇒ 零影响（其余 16 个 Agent 走这里）
        try:
            from agent.role_manual_filter import (
                collect_mcp_tool_names, compute_exposed, filter_role_manual,
            )
            all_names = collect_mcp_tool_names(bound)
            if not all_names:
                return role_text
            exposed, _any_meta = compute_exposed(
                bound, ctx.user_input, _min_keep, _top_n)
            out, stats = filter_role_manual(role_text, all_names, exposed)
        except Exception:
            return role_text          # 任何异常 ⇒ 不裁（观测失败绝不改内容）
        # 归因：让"裁了多少"可观测（判断开关该不该打开的**唯一依据**）
        # ⚠️ `record_blocks(extra=...)` 的值**只支持数值**（内部按累加计数处理，
        #    字符串会被记成 1）。故 mode 用 `mode_xxx: 1` 形式编码，不要塞字符串 ——
        #    否则落库后只剩一个 `1`，诊断时看不出裁没裁。
        try:
            from agent.context_audit import record_blocks
            _mode = stats.get("mode")
            if _mode in ("applied", "nothing_to_drop", "no_exposed"):
                record_blocks({}, phase="role_manual", extra={
                    "role_manual_" + _mode: 1,
                    "role_manual_segments": stats.get("segments"),
                    "role_manual_manual": stats.get("manual"),
                    "role_manual_kept": stats.get("kept"),
                    "role_manual_dropped_chars": stats.get("dropped_chars"),
                    "role_manual_exposed": len(exposed),
                })
        except Exception:
            pass
        return out

    def _build_output_rules(self) -> str:
        """输出规范段（两条路径共用同一份文案）。

        ★ 2026-11-21（米爸反馈「生成的代码文件里有大量文档性描述」）：
          补 SysML 注释密度约束。判据经过真库核验（conv 999999977 产物 2074）：
          `doc /* */` 是 SysML v2 需求文档**正式语法**，需求文本就写在这里
          ⇒ 必须保留；而 `/* ===== */` 横幅与 `/* ---- 1. 涉众 ---- */` 分节注释
          是模型书写习惯，实测单文件此类注释 25 行 ⇒ 压到每处最多 2~3 行。
          ⚠️ 放在**共享块**而不是各 agent 的 system_prompt 里：6 个建模相关
          agent 各写一份必然漂移（"同一语义各写一份必错位"纪律）。
        """
        return ("输出规范：正文一律用自然语言描述，不要展示任何需求/实体编号（如 REQ-xxx / BR-x / A-xxx 等全局编号）；"
                "涉及具体条目时用「第 1 条、第 2 条」或直接陈述内容；"
                "若调用了工具，工具返回内容仅作参考素材，最终回答必须重新组织为完整、连贯的分析文本，"
                "严禁直接复述工具返回的 JSON 或执行状态。\n"
                "生成 SysML/KerML 代码时：需求与元素的语义说明一律写在 `doc /* */` 内"
                "（这是 SysML v2 正式文档语法，必须保留）；"
                "代码块内的横幅注释（/* ==== */ 之类）与分节注释每个不超过 2~3 行，"
                "不写与代码语义无关的长篇说明文字。\n")

    def _build_citation_rules(self) -> str:
        """引用规范段（两条路径共用同一份文案）。

        ★ B5-10（2026-10-14 米爸报「引用内容区域总是显示 8 条」，
          追问「正文里还有没有引用展示逻辑」）：
          原文案是**软约束**——「作答时**若**引用了…**请**在对应论述末尾标注」，
          "若/请"让标引变成可选项 ⇒ LLM 输出结构化建模说明时**不标也没有任何代价**。
          实测 4 条真实消息（msg3995/3993/3991/3985）正文里 `[n]` 标注**全为 0**，
          而界面固定给 8 个可点条目 ⇒ 用户看到一排点不动的编号。

          另一个结构性原因：本段在 `common.py` 的 blocks 里排第 **7** 位，
          而真正带【来源n】的 `retrieval` 块排第 **19** 位 —— **相距 12 个 block**
          （中间夹 skill_prompt / template / memory / model_context / slots …），
          稀释效应明显。

          修法（两条一起上）：
            ① **改硬约束 + 给可直接照抄的编号清单**：把"若引用请标"改成
               "凡用到检索数据必须标"，并显式列出本次可用的编号
               ⇒ LLM 不需要"记得"前面有编号，抄即可；
            ② **在检索数据尾部就近复述一句**（见 `common.py` 的 retrieval 块），
               让指令与数据零距离 —— 这是本次的关键改动。

        ⚠️ 文案改动会进所有路径的 prompt，属**行为变更**；已配自检
           `tools/verify/verify_citation_alignment.py` 锁住条数对齐与硬约束措辞。
        """
        return ("引用规范（硬性要求）：凡回答中用到下方「检索到的互联数据」的任一条内容，"
                "**必须在对应论述末尾标注来源序号**，形如 [1] 或 [1,2]（可一次标多个）。"
                "可标注的编号范围以「检索到的互联数据」中实际出现的【来源n】为准，"
                "编号连续从 1 开始；**不得标注不存在的编号**，也不得整段复制来源原文。"
                # ★ 2026-11-14：条款号与来源序号**成对**出现（实测只写 §、[n] 为 0）。
                "**凡正文写出条款号（如 §5.2.7），必须紧跟该条款所在片段的来源序号，"
                "写成 `§5.2.7 [2]`；参考文献尾部列出的编号对照表照抄即可。**"
                "若本次回答完全没有使用检索数据，则不标注。\n")

    def _build_attachment_block(self, att_text: str) -> str:
        """用户上传资料块（优先依据 + 注入上限已由 _ATT_INJECT_CAP 在调用侧封顶）。"""
        if not att_text:
            return ""
        return ("【用户上传资料（优先依据）】\n请优先依据以上用户上传资料回答；资料未覆盖的部分再引用下方检索到的互联数据，"
                "并在引用处标注来源（📎上传资料/🧬知识库）。\n" + str(att_text) + "\n\n")
