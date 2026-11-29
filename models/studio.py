"""AI 设计工坊域模型（自 routers/studio.py 原样搬移，P1-2 Models 外置）。"""
from typing import List, Optional

from pydantic import BaseModel


class PromptIn(BaseModel):
    name: str
    scenario: Optional[str] = ""
    content: str
    variables: Optional[List[str]] = []
    version: Optional[str] = "v1"


class SkillIn(BaseModel):
    name: str
    description: Optional[str] = ""
    skill_type: Optional[str] = "text2json"  # text2json | tool_call | llm_score | package
    triggers: Optional[List[str]] = []
    category: Optional[str] = ""
    content: Optional[str] = ""   # SKILL.md 指令正文
    frontmatter: Optional[str] = "{}"
    # SK-RL：注册表生命周期 + 角色权限
    dependencies: Optional[list] = []        # [{"name","min_version"}] 或 ["name"]；发布时校验依赖存在且已发布
    allowed_roles: Optional[List[str]] = []  # 允许调用角色（空=全部角色）
    # D4：分层结构 + 工具白名单
    allowed_tools: Optional[List[str]] = []  # 工具白名单（skill 触发时限制可调用工具，空=不限制）
    references: Optional[list] = []          # 参考文档清单（渐进披露）
    examples: Optional[list] = []            # 示例清单
    scripts: Optional[list] = []             # 脚本清单


class MCPIn(BaseModel):
    name: str
    endpoint: str
    tools: Optional[List[str]] = []
    transport: Optional[str] = "sse"   # sse | stdio | http
    command: Optional[str] = ""
    args: Optional[List[str]] = []
    env: Optional[dict] = {}
    # ★ B5-2（2026-10-14）：外部 MCP 普遍需认证头（Authorization: Bearer …）。
    #   此前模型无此字段 ⇒ **需要认证的 MCP 根本无法接入**（新增"成功"但探测 401）。
    # ⚠️ B5-4 修正（2026-10-14，真流量抓到）：默认值**必须是 None，不能是 {}**。
    #   本模型用 `None = 未提供（保持原值）` / `{} = 显式清空` 这套语义区分"没传"与"清空"，
    #   而 `{}` 作默认值等于**把"字段没出现"直接翻译成"用户要清空"** ——
    #   后果：任何不提交 headers 的保存（编辑弹窗、第三方 API 调用、旧客户端）
    #        都会把已配好的 Authorization 抹成空串 ⇒ 下次探测直接 401，
    #        而界面显示"保存成功"。这是 Pydantic 可选字段用可变默认值最典型的坑。
    headers: Optional[dict] = None
    # ★ 2026-11-06：**精确删除指定请求头**。
    #   为什么需要单独字段：前端对已保存的 header 只能拿到掩码（`headers_masked` = {key:{set,len}}），
    #   拿不到明文 ⇒ 用户删掉「X-Extra」时，前端**无法**把"剩下的头"整体重写一遍
    #   （会把 Authorization 的值一并丢掉）。原语义只有 `None=保持` / `dict=整体覆盖` 两种，
    #   删单个头要么做不到、要么连带清空其它凭据。
    #   ⇒ 新增：后端先按此列表从现有 headers 里 pop，再 merge `headers`（若同时给了）。
    #   与其它字段同纪律：None / 空列表 = 未提供（不删任何东西）。
    header_delete: Optional[List[str]] = None
    # ★ B5-4（2026-10-14）：描述此前**只存在于前端表单**，后端既无模型字段也无表列
    #   ⇒ 用户填的描述在保存那一刻就被丢弃 ⇒ 再次编辑必然是空的（"描述信息也不见了"）。
    #   与 tools/args/env 同形态：None = 未提供（保持原值），"" = 显式清空。
    description: Optional[str] = None


class ToolIn(BaseModel):
    """TR-P1：工具注册表条目（行业标准：schema/版本/副作用/风险/负责人）。"""
    name: str
    description: Optional[str] = ""
    source: Optional[str] = "local"          # local | builtin | mcp
    input_schema: Optional[dict] = {}        # JSON Schema（function calling 参数定义）
    version: Optional[str] = "v1.0"
    side_effect: Optional[str] = "read"      # read | write | destructive
    risk_level: Optional[str] = "low"        # low | medium | high
    owner: Optional[str] = ""
    allowed_roles: Optional[List[str]] = []  # TR-P3：允许调用角色（空=全部角色）
    retry_policy: Optional[dict] = {}        # D2：重试策略 {"max_retries","backoff_base_ms","backoff_multiplier","retry_on"}
    fallback_to: Optional[str] = ""          # D2：降级工具名（失败自动切换）
    # HTTP 工具专属字段（写入 config JSON）
    method: Optional[str] = ""               # GET | POST | PUT | DELETE | PATCH
    url: Optional[str] = ""                  # HTTP 端点 URL
    param_in: Optional[dict] = {}            # 字段映射 {"city":"path","units":"query"}
    timeout: Optional[int] = 15              # 超时秒数
    headers: Optional[dict] = {}             # 请求头 {"Authorization":"Bearer ..."}
    # ★ 2026-11-07（P1b）：把 HTTP 工具接全 —— 没有这三项，界面建出来的工具只能发空请求。
    #   body/query 用 `{args:参数名}` 占位符（与 http_tool_executor 同一语法，
    #   整串为单个占位符时保留原生类型，可选参数写作 `{args:x,int,optional}`）。
    body: Optional[dict] = None              # 请求体模板 {"vc": "{args:vc}"}
    query: Optional[dict] = None             # 查询串模板 {"page": "{args:page,int}"}
    data_path: Optional[str] = ""            # 取响应的哪一层（默认 data）
    defaults: Optional[dict] = None          # 参数缺省回落（值支持 {cfg:group.key}）
    kind: Optional[str] = ""                 # '' 自动判定：有 url ⇒ http


class AgentIn(BaseModel):
    name: str
    display_name: str
    description: Optional[str] = ""
    system_prompt: Optional[str] = ""
    model_provider_id: Optional[int] = None
    model_params: Optional[dict] = {}
    # 2026-10-16：缺省改 None（与原 "L0" 的区别是语义关键的）—— PUT 更新时 None=保留既有值。
    #   原缺省 "L0" 会让未感知该字段的调用方（前端表单此前未曝光 hil_level）把 L1/L2 的
    #   Agent **静默降级**成 L0（实测：requirement_analysis 种子 L2、库中已被存成 L0）。
    #   POST 新建时由 router 归一为 "L0"。
    hil_level: Optional[str] = None
    # 2026-11-29 OCR 审查（high）：原缺省 False 会让「未感知该字段的 PUT」把既有
    # kb_required=1 静默覆盖成 0 —— 与 hil_level/intent_keywords 同一类缺陷。
    # None = 本次不更新（保留既有值）；显式 True/False 才更新；POST 新建由 router 归一。
    kb_required: Optional[bool] = None
    kb_scope: Optional[dict] = None  # KB-S：None=不更新（保留既有值）；{}=清空；{mode,branches,docs}=自定义范围
    # ★★ 2026-10-30：缺省改 None（与 hil_level / kb_scope 同一纪律）—— PUT 更新时
    #   None = **保留既有值**，只有显式传 [] 才表示"清空"。
    #   事故（本机真库实证）：原缺省 `[]` ⇒ 任何**未感知该字段**的保存（改显示名、
    #   改提示词、设团队成员等）都会把 `agents.intent_keywords` 覆盖成空数组 ⇒
    #   意图路由的关键词层对该 Agent 失效。今天一天内已有 7 个 Agent 中招：
    #     design(2) / report_generation(5) / knowledge_qa(6) / chat(7) /
    #     requirement_quality(568) / view_expansion(637) / 智源对接agent(735)
    #   ⇒ "生成视图" 类请求不再命中原意图，全落到 chat ⇒ 工具集不对 ⇒
    #     用户看到的是"老是走不通 / MCP 工具不全"（真实数据见 asset_change_logs
    #     field='intent_keywords' 的 7 条 old_value → []）。
    #   语义分界：`[]` 是"我确实想清空关键词"，`null/缺省` 是"这次不改这项"。
    intent_keywords: Optional[List[str]] = None
    icon: Optional[str] = "🤖"
    status: Optional[str] = "active"
    version: Optional[str] = "v1.0.0"
    # Task 14：Agent 能力元数据（DB 列已就绪，Task 12 起 SQL 未写，本次补齐）
    capabilities: Optional[List[str]] = []        # 专长标签（registry._CAPABILITIES_ENUM 枚举词表 + 自定义短词）
    input_schema: Optional[dict] = {}             # 输入 JSON Schema
    output_schema: Optional[dict] = {}            # 输出 JSON Schema
    max_concurrency: Optional[int] = 2            # 最大并发子任务数（1-10）
    protocol_range: Optional[str] = ">=1,<3"      # A2A 协议版本范围
    agent_role: Optional[str] = "sub"             # main=主Agent（团队负责人，可设置子Agent成员）| sub=子Agent（团队成员）


class AgentToolIn(BaseModel):
    tool_type: str  # skill | mcp | tool | plugin
    tool_name: str
    # 2026-09-30 移除 params：原"工具默认入参"字段全仓只有写入、零处读取，且 agent_tools.params 列已删。


class A2AIn(BaseModel):
    """A2A 入站消息：支持两种形态——
    1) 直接字段：topic/content（快捷写入消息池）；
    2) 标准 A2A message：{protocol,version,message:{id,kind,contents},sender:{name,type,role}}。
    """
    protocol: Optional[str] = "a2a"
    version: Optional[str] = "0.1"
    message: Optional[dict] = None
    sender: Optional[dict] = None
    topic: Optional[str] = "external"
    content: Optional[object] = None
    run_id: Optional[int] = 0


class EventSubIn(BaseModel):
    run_id: Optional[int] = 0            # 0=全局订阅（任意 run 触发）
    node_id: Optional[str] = ""          # ''=全部节点；否则仅匹配该节点 id
    event_type: str = "node_done"        # node_done | node_error | run_completed
    webhook_url: str
    secret: Optional[str] = ""
