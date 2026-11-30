"""Agent 定义（P0-4 可配置化）：名称/描述/工具绑定/技能/HIL 级别/知识库依赖。

★ 2026-11-30 OCR 审查（maintainability）：本模块**只定义 AgentDefinition**，此前却
  从 database / services / llm / core 拖进来 10 个模块级导入，全部未使用。它们不是无害
  噪音：任何一个都可能形成**循环导入**或让"只想要一个值对象"的调用方被迫拉起整个
  知识引擎（实测 `tools/verify` 里有 2 处导入本模块只是为了构造对象）。已按实际使用清空。
"""
import logging

logger = logging.getLogger("mbse.agent.definition")

#: HIL 三级（与下方类 docstring 对齐）。L0 直出 / L1 Review / L2 逐条确认。
HIL_LEVELS = ("L0", "L1", "L2")


def normalize_hil_level(v, agent_name: str = "") -> str:
    """把 `agents.hil_level` 归一成 HIL_LEVELS 之一。

    ★ 2026-11-30 OCR 审查（bug）：原样存值，而下游
      `agent/pipeline_parts/tools.py: if _agent_lvl in ("L1", "L2")` 是**大小写敏感**比较。
      agents 表里写成 "l2" / "l2 " / "2" 都会**静默跳过人工确认闸**（写库不再逐条确认），
      配置层因此存在一个真实逃逸口。未知取值降级 L0 —— 与改动前"没匹配上"的
      实际效果等价（零行为漂移），但会留痕，便于发现配置写错。
    """
    s = str(v or "").strip().upper().replace(" ", "")
    if s in HIL_LEVELS:
        return s
    if s:
        logger.warning("未知 hil_level=%r（agent=%s），按 L0 处理", v, agent_name)
    return "L0"


class AgentDefinition:
    """Agent 定义（P0-4 可配置化）：名称/描述/工具绑定/技能/HIL 级别/知识库依赖。

    hil_level 对齐方案 HIL 三级分级：
    - L0 Direct 纯问答直出不打断
    - L1 Review 生成草稿/候选预览 + 一键采纳/丢弃
    - L2 Confirm 写库/对外生效逐条确认队列（FR-HIL-1 强制）
    """

    def __init__(self, name, description, tools=None, hil_level="L0",
                 kb_required=False, skill=None, model_hint="", kb_scope=None, system_prompt=None,
                 agent_role="sub", intent_name="", output_schema=None):
        self.name = name
        self.description = description
        self.tools = tools or []
        self.hil_level = normalize_hil_level(hil_level, name)
        self.kb_required = kb_required
        self.skill = skill
        self.model_hint = model_hint
        # KB-S: Agent 级知识库消费范围 {"mode":"all_release"|"custom","branches":[],"docs":[]}
        # mode=all_release（默认/空）：仅已发布(release)分支；mode=custom：按 branches/docs 过滤
        self.kb_scope = kb_scope or {}
        # SP-O：角色化系统提示词（内置角色 prompt；DB 自定义 system_prompt 优先覆盖）
        self.system_prompt = system_prompt
        # 主/子 Agent 团队：main=团队负责人（可设置子 Agent 成员）| sub=团队成员（两级封顶）
        self.agent_role = agent_role
        # DB 意图标识（agents.name；self.name 为 display_name，查库/路由用 intent_name）
        self.intent_name = intent_name or name
        # ★ 2026-11-14：`agents.output_schema`（结构化输出 JSON Schema）此前**只入 registry
        #   元数据、从不进提示词** —— 实测 `requirement_rule_check` 等 Agent 的
        #   system_prompt 写着「输出必须是结构化 JSON（见 output_schema）」，而模型
        #   从头到尾看不到这份 schema ⇒ 字段名全靠猜（如 `covered_categories` 猜错
        #   就会让「类别是否覆盖齐」的判定恒判 insufficient）。
        #   与 2026-10-13 `tools.input_schema` 未注入是同一类缺陷，故同样由配置驱动注入。
        self.output_schema = output_schema if isinstance(output_schema, dict) else {}

    def to_dict(self):
        return {
            "name": self.name,
            "description": self.description,
            "tools": self.tools,
            "hil_level": self.hil_level,
            "kb_required": self.kb_required,
            "kb_scope": self.kb_scope,
            "system_prompt": self.system_prompt,
            "skill": self.skill,
            "model_hint": self.model_hint,
            "agent_role": self.agent_role,
            "intent_name": self.intent_name,
            "output_schema": self.output_schema,
        }

