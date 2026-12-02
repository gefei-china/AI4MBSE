# -*- coding: utf-8 -*-
"""SysML v1/v2 视图投影层（View Generator）。

从图谱（entities/relations）按视图类型投影为「视图模型 ViewModel」，
前端据此渲染 SVG 预览。视图类型覆盖 OMG SysML v1 九图 + v2 视图族，
并与知识库「运行视角-视图规范元素要求」文档的 11 个视图建立映射。

投影原则：
- 消费侧只读：默认只消费已发布(release)分支；显式传 branch 时按其过滤。
- 视图 = 节点筛选 + 边筛选 + 最小输入集校验（缺失元素 → warnings，不阻断）。
- ViewModel 结构统一：{view, nodes, edges, warnings}，前端按 kind 渲染。
"""
from __future__ import annotations

import json

from database import get_db


# ──────────────────────────────────────────────
# 视图类型注册表（v1 图 + v2 视图族 + 知识库视图映射）
# ──────────────────────────────────────────────
VIEW_TYPES = {
    # id: {name, v1(OMG SysML v1 图), v2(SysML v2 视图族), kind, kb(知识库11视图), desc}
    "BDD": {
        "name": "块定义图",
        "v1": "Block Definition Diagram",
        "v2": "Structural View / Definition View",
        "kind": "结构",
        "kb": "场景组成结构视图",
        "desc": "展示系统层级结构与部件间组合/引用关系（part def/part）。",
    },
    "IBD": {
        "name": "内部块图",
        "v1": "Internal Block Diagram",
        "v2": "Internal Connection View",
        "kind": "结构",
        "kb": "系统运行交互视图",
        "desc": "展示块内部部件与端口连接关系（part/port/connect）。",
    },
    "REQ": {
        "name": "需求图",
        "v1": "Requirement Diagram",
        "v2": "Requirement View",
        "kind": "需求",
        "kb": "利益相关方需求视图",
        "desc": "展示需求条目及其派生/满足/冲突关系（requirement/derive/satisfy）。",
    },
    "UC": {
        "name": "用例图",
        "v1": "Use Case Diagram",
        "v2": "Case View",
        "kind": "行为",
        "kb": "用户用例视图",
        "desc": "展示参与者与系统用例的交互边界（actor/use case）。",
    },
    "ACT": {
        "name": "活动图",
        "v1": "Activity Diagram",
        "v2": "Behavioral View (Activity)",
        "kind": "行为",
        "kb": "运行场景视图",
        "desc": "展示动作流与并发/分支控制（action/then/decide）。",
    },
    "SEQ": {
        "name": "顺序图",
        "v1": "Sequence Diagram",
        "v2": "Behavioral View (Sequence)",
        "kind": "行为",
        "kb": "运行资源交互接口及信息视图",
        "desc": "展示参与者/部件间的消息时序（lifeline/message）。",
    },
    "STM": {
        "name": "状态机图",
        "v1": "State Machine Diagram",
        "v2": "Behavioral View (State)",
        "kind": "行为",
        "kb": "运行场景视图",
        "desc": "展示状态及状态迁移（state/transition）。",
    },
    "PAR": {
        "name": "参数图",
        "v1": "Parametric Diagram",
        "v2": "Constraint View",
        "kind": "结构",
        "kb": "定义运行分析用例",
        "desc": "展示约束表达式与参数绑定关系（constraint/bind）。",
    },
    "PKG": {
        "name": "包图",
        "v1": "Package Diagram",
        "v2": "Package / Containment View",
        "kind": "结构",
        "kb": "视图组织（包划分）",
        "desc": "展示模型包的嵌套组织（package/containment）。",
    },
    "TRACE": {
        "name": "追溯视图",
        "v1": "Traceability Matrix / Allocation",
        "v2": "Traceability View",
        "kind": "需求",
        "kb": "追溯视图",
        "desc": "展示需求→设计→实现的跨层追溯（satisfy/derive/allocate）。",
    },
}

# v1 九图顺序（OMG SysML 1.x 标准图类型）
V1_DIAGRAMS = ["BDD", "IBD", "REQ", "UC", "ACT", "SEQ", "STM", "PAR", "PKG"]

# 视图 kind → 前端布局提示
KIND_LABEL = {"结构": "结构", "行为": "行为", "需求": "需求"}

# 实体类型 → 视图元素 kind 映射（投影语义层）
ENTITY_KIND_MAP = {
    # SysML v1/v2 元素kind：entity_type 命中 → 元素kind
    "需求": "requirement",
    "部件": "part",
    "载荷": "block",       # 领域具体类型按 block 渲染
    "转发器": "block",
    "TWTA": "block",
    "天线": "block",
    "系统": "block",
    "actor": "actor",
    "参与者": "actor",
    "use case": "usecase",
    "用例": "usecase",
    "action": "action",
    "动作": "action",
    "功能": "action",
    "state": "state",
    "状态": "state",
    "constraint": "constraint",
    "约束": "constraint",
    "parameter": "parameter",
    "参数": "parameter",
    "package": "package",
    "包": "package",
    "端口": "port",
    "项": "item",
    "interface": "interface",
    "接口": "interface",
    "occurrence": "occurrence",
    "发生": "occurrence",
    "event": "event",
    "事件": "event",
    "data": "data",
    "数据": "data",
    "analysis": "analysis",
    "分析": "analysis",
    "calculation": "calculation",
    "计算": "calculation",
    "view": "view",
    "视图": "view",
    "viewpoint": "viewpoint",
    "视角": "viewpoint",
    "metadata": "metadata",
    "元数据": "metadata",
    "属性": "attribute",
    "flow": "flow",
    "流": "flow",
    "lifeline": "lifeline",
}

# 关系类型 → 边 kind 映射
REL_KIND_MAP = {
    "CONTAINS": "composition",      # 组合/包含
    "包含": "composition",
    "SATISFIES": "satisfy",          # 满足
    "满足": "satisfy",
    "CONFLICTS": "conflict",         # 冲突
    "冲突": "conflict",
    "derive": "derive",              # 推导
    "DERIVE": "derive",
    "派生": "derive",
    "include": "include",
    "INCLUDE": "include",
    "extend": "extend",
    "EXTEND": "extend",
    "allocate": "allocate",
    "ALLOCATE": "allocate",
    "分配": "allocate",
    "connect": "connect",
    "CONNECT": "connect",
    "连接": "connect",
    "transition": "transition",
    "TRANSITION": "transition",
    "迁移": "transition",
    "message": "message",
    "MESSAGE": "message",
    "消息": "message",
    "flow": "flow",
    "FLOW": "flow",
    "流向": "flow",
    "控制流": "controlflow",  # parser 恢复的活动控制流——独立 kind，避免 SEQ 的 flow 兜底误收
    "CONTROLFLOW": "controlflow",
    "顺序": "flow",
    "验证": "verify",
    "verify": "verify",
    "VERIFY": "verify",
    "参与": "assoc",
    "执行": "assoc",
    "别名": "alias",
    "alias": "alias",
    "导入": "dependency",
    "import": "dependency",
    "绑定": "bind",
    "binding": "bind",
    "接续": "succession",
    "succession": "succession",
    "dependency": "dependency",
    "DEPENDENCY": "dependency",
    "DEPENDS_ON": "dependency",
    "依赖": "dependency",
}

# 各视图需要的元素 kind（最小输入集校验）
VIEW_REQUIRED_KINDS = {
    # 语义：**每个元组是一组同义词，命中任一即满足**；元组与元组之间是 AND。
    # ⚠️ 2026-09-20 修正：原写法是「平铺列表 = 全部 kind 都必须存在」，于是
    #   `"BDD": ["part", "block"]` 要求同时具备 part **和** block。
    #   但 **SysML v2 已无 `block` 关键字** —— v1 的 block 在 v2 就是 `part def`
    #   （本文件 VIEW_TYPES["BDD"].desc 自己写的也是「part def/part」）。
    #   结果：任何合规的 v2 模型都**不可能**产出 kind=block，BDD/IBD/SEQ/PKG
    #   **恒报**「视图最小输入集缺失：block」，而模型本身完全合规。
    #   实测 conv 375：checker.jar 校验 0 错 0 警，BDD 却报缺失 block，且投影出 0 条边。
    "BDD": [("part", "block")],
    "IBD": [("part", "block"), ("port",)],
    "REQ": [("requirement",)],
    "UC": [("actor",), ("usecase",)],
    "ACT": [("action",)],
    "SEQ": [("part", "block"), ("actor",)],
    "STM": [("state",)],
    "PAR": [("constraint",)],
    "PKG": [("package",), ("part", "block")],
    "TRACE": [("requirement",)],
}


def _release_branches(conn) -> list:
    """已发布(release)分支列表：branches 表 branch_type='release'，无则回退字面 'release'。"""
    try:
        rows = conn.execute(
            "SELECT name FROM branches WHERE branch_type='release' AND status='active'"
        ).fetchall()
        names = [r["name"] for r in rows]
        if names:
            return names
    except Exception:
        pass
    return ["release"]


def _project_id_of(conn) -> str:
    """取当前项目 id：**用户配置的默认项目**，未配置返回空串。

    2026-09-20：原实现是「`SELECT id FROM projects LIMIT 1`（**任意取一条**），失败则回退
    硬编码 `'project-satnet-broadband'`」—— 两者都与「当前项目」无关，且会让视图生成指向一个
    已归档项目。改为与写入链同源（repositories.project_repo.resolve_project_id）。
    """
    from repositories.project_repo import resolve_project_id
    return resolve_project_id(conn)


def _load_graph(conn, branch: str | None, project_id: str):
    """读取当前分支（或 release）下的实体与关系。

    ★ 2026-11-30（services 定向扫描 bug）：`project_id` 此前只被解析、从未参与查询 ⇒
    同分支下**所有项目**的实体/关系混进同一张视图（跨项目串数据）。
    现在：配置了默认项目就只取「本项目 + 未归属项目（空串，历史/手工写入）」的行，
    其它项目的数据不再混入；未配置项目（空串）时保持全量，行为与旧版一致。
    """
    if branch:
        branches = [branch]
    else:
        branches = _release_branches(conn) or ["dev"]
    ph = ",".join("?" * len(branches))
    _pcond, _pargs = "", []
    if project_id:
        _pcond = " AND (project_id=? OR COALESCE(project_id,'')='')"
        _pargs = [project_id]

    entities = []
    seen_ids = set()
    rows = conn.execute(
        f"SELECT id,name,entity_type,properties,branch FROM entities "
        f"WHERE status != 'deprecated' AND branch IN ({ph})" + _pcond +
        " ORDER BY entity_type, name",
        list(branches) + _pargs,
    ).fetchall()
    for r in rows:
        eid = r["id"]
        if eid in seen_ids:
            continue
        seen_ids.add(eid)
        entities.append({
            "id": eid,
            "name": r["name"],
            "entity_type": r["entity_type"],
            "properties": _parse_json(r["properties"] or "{}"),
            "branch": r["branch"],
        })

    rels = []
    seen_rels = set()
    rrows = conn.execute(
        f"SELECT id,source_id,target_id,relation_type,properties,branch FROM relations "
        f"WHERE status != 'deprecated' AND branch IN ({ph})" + _pcond,
        list(branches) + _pargs,
    ).fetchall()
    for r in rrows:
        key = (r["source_id"], r["target_id"], r["relation_type"])
        if key in seen_rels:
            continue
        seen_rels.add(key)
        rels.append({
            "id": r["id"],
            "source": r["source_id"],
            "target": r["target_id"],
            "type": r["relation_type"],
            "properties": _parse_json(r["properties"] or "{}"),
            "branch": r["branch"],
        })
    return entities, rels


def _parse_json(s):
    if isinstance(s, dict):
        return s
    try:
        return json.loads(s) if s else {}
    except Exception:
        return {}


def _elem_kind(entity: dict) -> str:
    # 优先 properties.kind（解析器精确标记 lifeline/use_case/state 等）；无则按 entity_type 映射
    props = entity.get("properties") or {}
    pk = props.get("kind") or props.get("entity_type") or ""
    _prop_map = {"lifeline": "lifeline", "use_case": "usecase", "actor": "actor",
                 "state": "state", "constraint": "constraint", "package": "package",
                 "action": "action", "control": "control", "port": "port", "part": "part",
                 "requirement": "requirement", "block": "block", "attribute": "attribute",
                 "parameter": "parameter", "item": "item", "interface": "interface",
                 "occurrence": "occurrence", "event": "event", "data": "data",
                 "analysis": "analysis", "calculation": "calculation", "view": "view",
                 "viewpoint": "viewpoint", "metadata": "metadata", "flow": "flow"}
    if pk in _prop_map:
        return _prop_map[pk]
    et = (entity.get("entity_type") or "").strip()
    # 精确映射 → 类型名包含映射 → 默认 block
    if et in ENTITY_KIND_MAP:
        return ENTITY_KIND_MAP[et]
    for key, kind in ENTITY_KIND_MAP.items():
        if key and key in et:
            return kind
    return "block"


def _edge_kind(rtype: str) -> str:
    return REL_KIND_MAP.get(rtype, "dependency")


def _view_node(entity: dict) -> dict:
    props = entity.get("properties", {})
    return {
        "id": entity["id"],
        "name": entity["name"],
        "kind": _elem_kind(entity),
        "type": entity.get("entity_type", ""),
        "attrs": {
            "stereotype": props.get("stereotype", ""),
            "ports": props.get("ports", []),
            "value": props.get("value", ""),
            # usage 类型引用（IBD 端口继承用）：part cabin : Cabin → ref_type=Cabin
            "ref_type": props.get("part_type") or props.get("port_type") or "",
        },
    }


def generate_view(view_type: str, branch: str | None = None, project_id: str | None = None) -> dict:
    """按视图类型投影图谱为 ViewModel。

    :param view_type: VIEW_TYPES 的 id（如 BDD/REQ/UC...）
    :param branch: 指定分支；None → 默认消费 release 已发布分支
    :return: {view, nodes, edges, warnings}
    """
    vt = VIEW_TYPES.get(view_type or "")
    if not vt:
        return {
            "view": {"type": view_type or "", "name": "未知视图", "v1": "", "v2": "", "kind": "", "kb": "", "desc": ""},
            "nodes": [], "edges": [], "warnings": [f"不支持的视图类型：{view_type}，可选：{', '.join(VIEW_TYPES)}"],
        }

    conn = get_db()
    if not project_id:
        project_id = _project_id_of(conn)
    entities, rels = _load_graph(conn, branch, project_id)

    nodes, edges, warnings = _project(view_type, entities, rels, conn)
    return _finalize(view_type, nodes, edges, warnings)


def generate_views_from_sysml(code_text: str, view_types: list | None = None, intent: str | None = None) -> dict:
    """AI 建模联动：将 LLM 生成的 SysML v2 代码解析为内存图谱并投影各视图 ViewModel。

    不落库、不依赖已有图谱——直接预览「本次生成代码」对应的视图。
    内部复用 sysml_ast.parse_strict（**OMG 官方解析器**出语法树 → nodes/edges）与 _project（视图投影）。

    :param code_text: SysML v2 代码文本（可含多个代码块，自动拼接）
    :param view_types: 视图类型子集；None → 按意图映射或全部 10 种
    :param intent: 意图识别结果；命中 INTENT_VIEWS 时只投影该意图匹配的视图类型
    :return: {"parsed": {"nodes": n, "edges": m}, "views": {type: ViewModel, ...}, "intent": intent}
    """
    # ── 解析器：OMG 官方解析器（Pilot Implementation），**唯一实现，无自造兜底** ──────
    # 2026-09-20：旧的 `sysml_importer.parse_text` 是手写关键字扫描，**不是语法解析器**，
    # 实测会漏建「包级 part usage」节点（conv375 的 `evThermalSystem`）→ 引用它的
    # 126/220 条关系整条丢弃（含 14 条 satisfy + 18 条 connect）→ BDD 投影 0 条边。
    # 现已删除（见 sysml_importer._parse_v2 的说明）。解析失败会抛 RuntimeError，
    # 调用方 `cards.py` 的 try 会接住（失败可见，不再静默产出空视图）。
    from core.domain.sysml_ast import parse_strict
    parsed = parse_strict(code_text)
    nodes_in = parsed.get("nodes") or []
    edges_in = parsed.get("edges") or []

    entities = []
    for i, n in enumerate(nodes_in):
        eid = str(n.get("def_id") or n.get("name") or f"n{i}")
        entities.append({
            "id": eid,
            "name": str(n.get("name") or eid),
            "entity_type": str(n.get("entity_type") or "部件"),
            "properties": n.get("properties") or {},
        })
    name2id = {e["name"]: e["id"] for e in entities}
    rels = []
    for i, r in enumerate(edges_in):
        src, tgt = name2id.get(str(r.get("source_name") or "")), name2id.get(str(r.get("target_name") or ""))
        if not src or not tgt:
            continue
        rels.append({
            "id": f"r{i}",
            "source": src,
            "target": tgt,
            "type": str(r.get("relation_type") or "依赖"),
            "properties": r.get("props") or {},
        })

    # 视图类型选择：显式指定 > 意图映射 > 全量 10 种
    # ★ 2026-11-30（services 定向扫描 bug）：INTENT_VIEWS 里 knowledge_qa / chat 明确映射成
    #   **空列表**（语义 = 不生成视图），而 `if not types` 把空列表当成"未指定"⇒ 落到
    #   `list(VIEW_TYPES)` 生成全部 10 张图 —— 恰好与意图映射的意图相反。
    #   判据要区分「None=未指定」与「[]=明确不生成」。
    types = view_types
    if types is None:
        types = INTENT_VIEWS.get(intent) if intent else None
    if types is None:
        types = list(VIEW_TYPES)

    # ★ 2026-12-02：源码合法性必须**透传到视图告警**。
    #   此前导出器只把 issues 的个数当统计值、无人消费 ⇒ 语法错静默 → 残缺 AST →
    #   视图「少了边」，只能被误读成投影缺陷（上一轮就是这样误判去补启发式的）。
    #   现在先告诉用户真因：第几行、什么错；视图缺边是**结果**不是病因。
    _issues = parsed.get("parse_issues") or []
    _icount = parsed.get("issue_count")
    _unres = parsed.get("unresolved") or {}
    _rfail = parsed.get("resolve_failed") or {}
    # OCR 复核（#9）：库外端点表被截断 ⇒ 有合法端点没报到上层，会被当「解不开」而
    # 静默漏边。这条与「源码有问题」无关，单独作为一条告警追加。
    _ext_warn = ""
    if parsed.get("external_truncated"):
        _ext_warn = ("库外端点记录已超上限被截断 —— 部分指向标准库（start/done）的"
                     "控制流可能因端点丢失而缺边，请缩小单次建模规模")
    # ★ 2026-12-02 OCR 第三轮复核（#10）：节点表被 MAX_NODES 截断时，导出器对
    #   「目标仍是本资源内的元素、但不在已导出节点里」的引用**直接丢弃**（不写边、
    #   不算 external）。于是节点被裁掉的模型会**静默丢控制流边**，而唯一线索
    #   `truncated` 此前既没被透传也没被消费 —— 与 `externalTruncated` 的「截断必须留痕」
    #   纪律不对称。这里补上：两条截断通道都要能被上层看见。
    if parsed.get("truncated"):
        _tr_warn = ("元素节点数超上限被截断 —— 未进入导出范围的节点之间的边会缺失，"
                    "视图呈现不全（这不是投影缺陷，请缩小单次建模规模或分片建模）")
        _ext_warn = (_ext_warn + "；" if _ext_warn else "") + _tr_warn
    # ★ 2026-12-02 OCR 复核：判定「源码可信吗」不能只看 issueDetails 非空。
    #   导出器在校验器抛异常时给 issue_count = -1（**未知**），此时 details 必为空；
    #   旧写法把「未知」当成「干净」⇒ 既不告警、又照旧补链，等于把这次要消灭的
    #   「解析问题被补链掩盖」原样放回来了。未知与脏一律按**不可信**处理
    #   （宁可无边不臆造）；只有明确 issue_count == 0 才允许补链。
    _known_clean = (isinstance(_icount, int) and _icount == 0)
    # 注：`unresolved`（单条引用指错对象）**不**计入 `_src_dirty`。它说明的是某条
    # 关系写错（如 satisfy 指向 definition），模型整体仍然合法、控制流骨架完好；
    # 因此只告警、不停止补链。`resolve_failed` 同理（那是导出侧异常，与源码无关）——
    # OCR 复核 #11 指出的「告警口径与补链行为不一致」，在这里被显式定为**有意为之**：
    # 只有「校验器明确报错 / 状态未知」才没收补链资格。
    _src_dirty = bool(_issues) or not _known_clean
    # ★ 2026-12-02 OCR 第三轮复核（#7）：`unresolved` 与 `resolve_failed` 必须能**同时**报告。
    #   它们是两个独立通道（源码引用写错 / 导出侧 eGet 抛异常回落），同一条引用完全可能
    #   先进 resolveFailed 再仍是代理 —— 两者同时非空是**正常**的。旧写法是 `elif` 链，
    #   一旦 _unres 非空就把 _rfail 整条吞掉，用户只看到「改源码」、看不到导出侧异常。
    #   故前三条（校验器报错 / 状态未知 / 引用写错）保持互斥语义（说的是同一件事的不同
    #   严重级），而 `_rfail` 独立成条。
    src_warns = []
    if _issues:
        _f = _issues[0] or {}
        src_warns.append("源码存在 %s 处语法/语义错误（首条：第 %s 行 %s）——"
                         "出错的写法会让相关关系在 AST 里消失，视图缺失的边请先修源码"
                         % (_icount if isinstance(_icount, int) and _icount >= 0 else len(_issues),
                            _f.get("line") or "?", str(_f.get("message") or "")[:100]))
    elif not _known_clean:
        src_warns.append("源码未通过校验且拿不到错误明细（校验器不可用或超时，issue_count=%s）——"
                         "无法确认模型合法，视图已按「不做补链」处理" % (_icount,))
    else:
        if _unres:
            src_warns.append("源码有 %d 处引用无法解析（%s）——常见原因是 satisfy/perform/"
                             "allocate 引用了 definition 而非 usage"
                             % (sum(int((v or {}).get("count") or 0) for v in _unres.values()),
                                ", ".join(sorted(_unres)[:4])))
        # ★ 2026-12-02 OCR 复核（#11/#7）：`resolve_failed` 与 `unresolved` **不是一回事**。
        #   unresolved = 目标仍在代理态 ⇒ 源码里的引用确实写错了（该改源码）；
        #   resolve_failed = 导出器 `eGet(ref,true)` 抛异常后回落 false 的次数 ⇒
        #   导出侧的异常，源码可能完全合法。把两者加进同一个数字、再统一给
        #   「引用了 definition」的修法建议，会把用户推去改一段没问题的源码。
        #   另：同一条引用完全可能先进 resolveFailed 再仍是代理 ⇒ 求和会**重复计数**。
        #   因此不做 `elif`：两者可以同时成立，各出一条，不合并不加总。
        if _rfail:
            src_warns.append("导出器有 %d 次引用解析失败（%s）——这是**导出侧**异常后回落到"
                             "未解析代理，相关关系可能整条缺失；请先看导出日志，不要先怀疑模型写错"
                             % (sum(int(v or 0) for v in _rfail.values()),
                                ", ".join(sorted(_rfail)[:4])))

    views = {}
    for vt in types:
        if vt not in VIEW_TYPES:
            continue
        nodes, edges, warnings = _project(vt, entities, rels, None,
                                          allow_chain=not _src_dirty)
        if src_warns:
            warnings = list(src_warns) + list(warnings or [])
        if _ext_warn:
            warnings = list(warnings or []) + [_ext_warn]
        views[vt] = _finalize(vt, nodes, edges, warnings)
    return {"parsed": {"nodes": len(entities), "edges": len(rels)}, "views": views,
            "intent": intent,
            "issue_count": _icount if isinstance(_icount, int) else len(_issues),
            "issues": _issues, "unresolved": _unres, "resolve_failed": _rfail}


# 意图识别 → 视图类型映射（AI 建模按意图只输出匹配视图，避免全量 10 图噪音）
INTENT_VIEWS = {
    "requirement_analysis": ["REQ", "TRACE"],            # 需求分析：需求视图 + 追溯视图
    "design": ["BDD", "IBD", "PKG", "PAR"],              # 方案设计：结构族（块定义/内部块/包/参数）
    "impact": ["TRACE", "REQ"],                          # 变更影响：追溯链路 + 需求
    "review": ["REQ", "BDD", "UC"],                      # 预评审：需求/结构/用例规范性校验
    "report_generation": ["BDD", "REQ", "UC", "ACT", "TRACE"],  # 报告：核心结构/需求/行为/追溯
    "knowledge_qa": [],                                  # 知识问答：不生成视图
    "chat": [],                                          # 通用问答：不生成视图
}


def _attach_package_hierarchy(nodes: list, edges: list) -> list:
    """把「包包含」关系提升为真正的父子层级（Cytoscape 复合节点）。

    为什么需要（2026-11-09 实测）：全库 332 个视图、其中 BDD 54 + PKG 30，
    **节点里 parent 字段一个都没有**。渲染层的 `node:parent` 样式（包框）因此从未生效，
    层级视图一律画成扁平方块 —— 这是"元素与布局不好看"的第一因，与布局算法无关。
    根因在投影层：解析器其实已产出 package→X 的包含边（`_REL_CONTAINMENT`），
    但这里只把它当普通 `composition` 连线输出，没有转成 parent。

    语义边界（很重要）：
      · **只有 package 能当父节点**。BDD 里 part/block 之间的组合关系是**连线语义**，
        画成嵌套会改变模型含义（组合 ≠ 包归属）。
      · 一个节点只能有一个父（多父在 SysML 里要经由 import，不在本层处理）。
      · 防环：A 包 B、B 包 A 这种脏数据不能让渲染层无限递归。
    """
    ids = {n["id"] for n in nodes}
    kind_of = {n["id"]: n.get("kind") for n in nodes}
    parent_of = {}
    # ① 包 → 成员（非包）
    for e in edges:
        if e.get("kind") != "composition":
            continue
        s, t = e.get("source"), e.get("target")
        if s in ids and t in ids and s != t and kind_of.get(s) == "package" \
                and kind_of.get(t) != "package" and t not in parent_of:
            parent_of[t] = s
    # ② 包 → 子包
    for e in edges:
        if e.get("kind") != "composition":
            continue
        s, t = e.get("source"), e.get("target")
        if s in ids and t in ids and s != t and kind_of.get(s) == "package" \
                and kind_of.get(t) == "package" and t not in parent_of:
            parent_of[t] = s
    # ③ 防环（脏数据兜底：出现环就断开该节点的父关系）
    for c in list(parent_of.keys()):
        seen, cur = set(), parent_of.get(c)
        while cur and cur not in seen:
            if cur == c:
                parent_of.pop(c, None)
                break
            seen.add(cur)
            cur = parent_of.get(cur)
    for n in nodes:
        p = parent_of.get(n["id"])
        if p:
            n["parent"] = p
    return nodes


def _dedupe_view(nodes: list, edges: list) -> tuple:
    """同 id 节点去重、同 (source,target,kind) 边去重。

    ★ 2026-11-09 实测：模型给的代码本身可能整块重复（conv 9736 的 634 行里有
    5 份一模一样的 `package '通信子系统时序图'`），解析器如实产出 90 个节点、
    其中每个名字各 5 份 ⇒ 视图 45 个节点里只有 9 个是唯一的。
    Cytoscape 的 id 必须唯一，重复项要么被静默合并、要么把布局撑成 5 层重叠方块。
    判据是「视图里每个 id 只出现一次」，与代码是否重复无关 —— 去重是**布局的
    前置条件**，不是对数据问题的掩盖（代码重复本身另有 `sysml_v2_validate` 兜底）。
    """
    seen, out = {}, []
    for n in nodes:
        k = str(n.get("id"))
        if k in seen:
            # 保留首条，但把后续重复项里**携带的信息**补进来（如 parent/attrs）
            cur = seen[k]
            for kk, vv in n.items():
                if vv not in (None, "", [], {}) and cur.get(kk) in (None, "", [], {}):
                    cur[kk] = vv
            continue
        seen[k] = n
        out.append(n)
    ekey, eout = set(), []
    for e in edges:
        s, t = str(e.get("source")), str(e.get("target"))
        if s not in seen or t not in seen:
            continue
        k = (s, t, str(e.get("kind") or ""))
        if k in ekey:
            continue
        ekey.add(k)
        eout.append(e)
    return out, eout


def _finalize(view_type: str, nodes: list, edges: list, warnings: list) -> dict:
    """统一收尾：过滤无效边 → 最小输入集校验 → 组装 ViewModel（DB 投影与代码投影共用）。"""
    vt = VIEW_TYPES.get(view_type)
    nodes, edges = _dedupe_view(nodes or [], edges or [])
    # 边有效性兜底：两端节点必须都在本视图节点集内
    nids = {n["id"] for n in nodes}
    edges = [e for e in edges if e["source"] in nids and e["target"] in nids]

    # 2026-11-09：包包含 → 父子层级（渲染层据此画包框并自动包裹子节点）
    try:
        from core import config as _cfg
        if _cfg.as_bool("sysml", "view_package_nesting", True):
            _attach_package_hierarchy(nodes, edges)
    except Exception:
        _attach_package_hierarchy(nodes, edges)

    # 最小输入集校验：每组（同义词元组）命中任一即算满足，未命中的组才计入 missing
    required = VIEW_REQUIRED_KINDS.get(view_type, [])
    have = {n["kind"] for n in nodes}
    # 派生 kind：端口在 BDD/IBD 里**不是独立节点**（规范 7.12：端口是部件边界特征，
    # 由渲染层按节点 attrs.ports 在部件边界画方块）→ 若只按 kind 取，IBD 要求的 `port`
    # **永远不可能满足**，会恒报「最小输入集缺失：port」。这里按 attrs 补一个派生 kind。
    if any((n.get("attrs") or {}).get("ports") for n in nodes):
        have.add("port")
    missing = ["/".join(g) for g in required if not (have & set(g))]
    if missing:
        warnings.append("视图最小输入集缺失：" + "、".join(missing) + "（请先补充对应模型元素）")

    return {
        "view": {
            "type": view_type,
            "name": vt["name"],
            "v1": vt["v1"],
            "v2": vt["v2"],
            "kind": vt["kind"],
            "kb": vt["kb"],
            "desc": vt["desc"],
        },
        "nodes": nodes,
        "edges": edges,
        "warnings": warnings,
    }


def _project(view_type: str, entities: list, rels: list, conn,
             allow_chain: bool = True) -> tuple:
    """各视图类型投影：返回 (nodes, edges, warnings)。

    :param allow_chain: ACT 在「没有显式控制流边」时是否允许按文档序补
        开始→动作→结束 主链。**源码本身有语法错时传 False** —— 那种情况下补出来的
        链是「把解析失败画成流程」，会掩盖真因（2026-12-02）。
    """
    warnings = []
    emap = {e["id"]: e for e in entities}
    # 关系仅保留两端都在实体集内的
    valid_rels = [r for r in rels if r["source"] in emap and r["target"] in emap]

    if view_type == "BDD":
        # 结构层级：包 + 部件/块/参与者 + 组合/依赖边（端口是部件特征，不独立显示）
        # ★ 2026-11-09：把 package 纳入节点集 —— 层级要靠包节点承载（见 _attach_package_hierarchy）。
        #   此前不含包，于是"包内元素"没有可挂的父，BDD 只能是平铺方块。
        sel = [e for e in entities if _elem_kind(e) in ("package", "block", "part", "actor")]
        edges = []
        for r in valid_rels:
            k = _edge_kind(r["type"])
            if k in ("composition", "dependency"):
                edges.append(_edge(emap[r["source"]], emap[r["target"]], k, r))
        return [_view_node(e) for e in sel], edges, warnings

    if view_type == "IBD":
        # 内部连接：仅部件/块节点；端口不独立显示——端口是部件边界特征（规范 7.12），
        # 由渲染层按节点 attrs.ports 在部件边界画端口方块，connect 边 props.ports 锚定
        sel = [e for e in entities if _elem_kind(e) in ("block", "part")]
        edges = []
        for r in valid_rels:
            k = _edge_kind(r["type"])
            if k in ("connect", "composition"):
                edges.append(_edge(emap[r["source"]], emap[r["target"]], k, r))
        return [_view_node(e) for e in sel], edges, warnings

    if view_type == "REQ":
        # 需求视图：requirement 节点 + satisfy 边连接的被满足元素（引用节点，标准需求图语义）
        sel = [e for e in entities if _elem_kind(e) == "requirement"]
        sel_ids = {e["id"] for e in sel}
        edges = []
        ref_ids = set()
        for r in valid_rels:
            k = _edge_kind(r["type"])
            if k in ("satisfy", "derive", "conflict", "dependency", "verify"):
                edges.append(_edge(emap[r["source"]], emap[r["target"]], k, r))
                # satisfy/conflict 边连接的被满足/冲突对象（非 requirement）→ 引用节点
                if k in ("satisfy", "conflict"):
                    for nid in (r["source"], r["target"]):
                        if nid not in sel_ids and nid in emap:
                            ref_ids.add(nid)
        if ref_ids:
            sel += [emap[nid] for nid in ref_ids]
        return [_view_node(e) for e in sel], edges, warnings

    if view_type == "UC":
        sel = [e for e in entities if _elem_kind(e) in ("actor", "usecase")]
        edges = []
        for r in valid_rels:
            k = _edge_kind(r["type"])
            if k in ("include", "extend", "dependency", "satisfy", "assoc"):
                edges.append(_edge(emap[r["source"]], emap[r["target"]], k, r))
        # 兜底关联（规范 7.22：actor 是用例的外部参与者）：
        # 无参与边的 use case → 连所有 actor；无参与边的 actor → 连所有 use case
        actor_ids = [e for e in sel if _elem_kind(e) == "actor"]
        uc_ids = [e for e in sel if _elem_kind(e) == "usecase"]
        if actor_ids and uc_ids:
            linked = {e["source"] for e in edges} | {e["target"] for e in edges}
            for u in uc_ids:
                if u["id"] in linked:
                    continue
                for a in actor_ids:
                    edges.append({"source": a["id"], "target": u["id"],
                                  "kind": "assoc", "type": "参与", "label": ""})
            for a in actor_ids:
                if a["id"] in linked:
                    continue
                for u in uc_ids:
                    edges.append({"source": a["id"], "target": u["id"],
                                  "kind": "assoc", "type": "参与", "label": ""})
        return [_view_node(e) for e in sel], edges, warnings

    if view_type == "ACT":
        sel = [e for e in entities if _elem_kind(e) in ("action", "control")]
        # ★ 2026-12-02 OCR：`action def F { … }` 这类**定义**不是流程步骤。
        #   上一版只在补链时把它排除，节点仍留在 sel 里 ⇒ 视图里多出一个零边的
        #   孤立方块「F」，正是这次要消除的症状（实测 `action def transmitFlow`
        #   被画成游离框）。定义在这里**整体剔除**：它既不是步骤，也不该占画面。
        #   动作/状态的历史使用关系仍由 BDD/IBD 表达（定义在那里是正主）。
        sel = [e for e in sel
               if _elem_kind(e) != "action"
               or not (e.get("properties") or {}).get("is_definition")]
        # ★ 2026-12-02 OCR 复核（high）：边集必须与节点集同步收窄。
        #   上一版只把定义从 `sel` 剔除，`edges` 仍按 valid_rels 全量构建 ⇒ 指向被
        #   剔除定义的边（如 `action x : Foo` 的 类型→dependency 边 x→Foo）虽然稍后
        #   会被 `_finalize` 丢弃，却**先参与了拓扑/补链判定**：`outs[x]={Foo}` 让
        #   补链循环的 `if outs.get(a) ...: continue` 跳过合法主链 x→y ⇒ 主链断在 x、
        #   y 变游离方块（实测：`action def Foo{…} action x:Foo; action y;` 出
        #   开始→x 但缺 x→y；无定义的对照源码则 开始→x→y→结束 正常）。
        #   与 PAR 分支的 `sel_ids` 过滤保持一致。
        sel_ids = {e["id"] for e in sel}
        edges = []
        for r in valid_rels:
            k = _edge_kind(r["type"])
            if k in ("flow", "controlflow", "succession", "dependency") \
                    and r["source"] in sel_ids and r["target"] in sel_ids:
                edges.append(_edge(emap[r["source"]], emap[r["target"]], k, r))
        # 2026-12-01（视图规范：活动图必须是正式流程，不是孤立动作方块）：
        # OMG AST 导出层会丢掉 `flow a -> b` 的端点（FlowUsage 无 containment 子），
        # 因此即便源码写了控制流也可能解析出 0 条边 ⇒ 投影层按**文档序**补全
        # 「开始 → 动作1 → … → 动作N → 结束」主链，已有显式边（如 then done）
        # 保留并跳过重复，孤立节点不再出现。异常分支由 decide/分支边单独表达。
        linked = {(e.get("source"), e.get("target")) for e in edges}
        # 文档序：生成源码路径的 entities 按 AST 出现序（parse_text_ast）；DB 路径
        # `_load_graph` 的 ORDER BY entity_type, name 是字母序，**不是文档序**。
        # 2026-12-02 OCR：DB 路径必须按 relation 里的显式先后重建顺序 ——
        # 有显式控制流边时以其拓扑序为准；无显式边才退回 entities 原序。
        def _ensure_ctl_node(name):
            # 2026-12-02 OCR：只复用 kind=control 的同名节点 —— 若源码真有
            # `action 开始;`，复用它会产生 开始→开始 自环且吞掉真正的控制节点。
            for e in sel:
                if e["name"] == name and _elem_kind(e) == "control":
                    return e["id"]
            # 仅当 name 已被实体占用时才加后缀（默认 id=name，兼容前端/门禁）
            cid = name
            if any(e["id"] == cid for e in sel):
                cid = "__ctl_" + name
            ctl = {"id": cid, "name": name, "entity_type": "控制节点",
                   "properties": {"kind": "control"}}
            sel.append(ctl)
            return cid

        actions = [e for e in sel if _elem_kind(e) == "action"
                   and not (e.get("properties") or {}).get("is_definition")]
        if actions and allow_chain:
            aid = {e["id"] for e in actions}
            # 显式边构成的局部顺序：按出度分层（Kahn 拓扑），确定性同层按原序。
            explicit = [(e["source"], e["target"]) for e in edges
                        if e.get("source") in aid and e.get("target") in aid]
            order = None
            if explicit:
                indeg = {i: 0 for i in aid}
                adj = {i: [] for i in aid}
                for s, t in explicit:
                    if t not in adj[s]:
                        adj[s].append(t)
                        indeg[t] += 1
                queue = [e["id"] for e in actions if indeg[e["id"]] == 0]
                topo = []
                while queue:
                    cur = queue.pop(0)
                    topo.append(cur)
                    for nx in adj[cur]:
                        indeg[nx] -= 1
                        if indeg[nx] == 0:
                            queue.append(nx)
                if len(topo) == len(aid):
                    order = topo
            seq = list(order) if order else [e["id"] for e in actions]
            _start = _ensure_ctl_node("开始")
            _end = _ensure_ctl_node("结束")   # 2026-12-02 OCR：用返回的 id，不再写死字面量
            seq.insert(0, _start)
            seq.append(_end)
            # 已有显式边保留；补链只连「无入边」/「无出边」的端点，绝不
            # 在已有后继的动作上再串一条（否则分支 a→b / a→c 会被臆造 b→c，
            # 甚至与回边成环）——2026-12-02 OCR medium。
            outs, ins = {}, {}
            for s, t in linked:
                outs.setdefault(s, set()).add(t)
                ins.setdefault(t, set()).add(s)
            for a, b in zip(seq, seq[1:]):
                if (a, b) in linked:
                    continue
                if outs.get(a) or ins.get(b):
                    continue
                edges.append({"source": a, "target": b, "kind": "controlflow",
                              "type": "控制流", "label": ""})
                linked.add((a, b))
                outs.setdefault(a, set()).add(b)
                ins.setdefault(b, set()).add(a)
        return [_view_node(e) for e in sel], edges, warnings

    if view_type == "SEQ":
        # 顺序图：生命线顶部横排，消息自上而下按时间序（标准时序图布局）
        # 消息按出现顺序编号 seq；生命线按消息首次出现顺序排列
        # 生命线优先取 lifeline 节点；无 lifeline 时回退消息两端实体 ∪ 部件/参与者
        lifelines_only = [e for e in entities if _elem_kind(e) == "lifeline"]
        if lifelines_only:
            sel = lifelines_only
        else:
            sel = [e for e in entities if _elem_kind(e) in ("part", "actor", "block", "port")]
        edges = []
        msg_rels_all = []
        for r in valid_rels:
            k = _edge_kind(r["type"])
            if k in ("message", "flow"):
                msg_rels_all.append((r, k))
        # 标准时序图只消费 message 边；无 message 时 flow 兜底（避免活动/状态边混入）
        msg_rels = [x for x in msg_rels_all if x[1] == "message"] or msg_rels_all
        msg_rels.sort(key=lambda x: (x[1] != "message",))  # message 优先，flow 次之（保序）
        for i, (r, k) in enumerate(msg_rels, 1):
            e = _edge(emap[r["source"]], emap[r["target"]], k, r)
            e["seq"] = i  # 时序编号（1 起），前端按此垂直排列
            e["label"] = ((r.get("properties") or r.get("props") or {}).get("name")
                          or (r.get("type") or k))
            edges.append(e)
        # 生命线：消息两端实体 ∪ 显式 lifeline（实体多重身份如 actor/part 也纳入，按消息出现顺序排前）
        msg_side = set()
        for r, _k in msg_rels:
            msg_side.add(r["source"])
            msg_side.add(r["target"])
        if msg_side or any(_elem_kind(e) == "lifeline" for e in entities):
            sel = [e for e in entities
                   if e["id"] in msg_side or _elem_kind(e) == "lifeline"]
        else:
            sel = [e for e in entities if _elem_kind(e) in ("part", "actor", "block", "port")]
        # 生命线排序：出现在消息边的实体按首次出现顺序排前，其余按名称
        linked_order = {}
        for r, _k in msg_rels:
            for nid in (r["source"], r["target"]):
                if nid not in linked_order:
                    linked_order[nid] = len(linked_order)
        sel.sort(key=lambda e: (e["id"] not in linked_order, linked_order.get(e["id"], 1 << 30), e["name"]))
        return [_view_node(e) for e in sel], edges, warnings

    if view_type == "STM":
        sel = [e for e in entities if _elem_kind(e) == "state"]
        edges = []
        for r in valid_rels:
            k = _edge_kind(r["type"])
            if k in ("transition", "dependency"):
                edges.append(_edge(emap[r["source"]], emap[r["target"]], k, r))
        return [_view_node(e) for e in sel], edges, warnings

    if view_type == "PAR":
        # 2026-12-02：参数图 = 约束 + 参数（attribute 即参数位）。此前只选
        # constraint/parameter ⇒ `bind s.x = c.y` 的 x/y 两端（attribute）被排除
        # ⇒ 即便解析器恢复了 bind 边，投影层也因端点不在 sel 而全部丢弃。
        # 2026-12-02 OCR：不是所有 attribute 都是参数位（部件属性/状态属性满地都是）。
        # 只收「出现在 bind 边两端」的 attribute，约束本身无条件保留。
        _bind_attrs = set()
        for r in valid_rels:
            if _edge_kind(r["type"]) == "bind":
                for nid in (r["source"], r["target"]):
                    if _elem_kind(emap[nid]) == "attribute":
                        _bind_attrs.add(nid)
        sel = [e for e in entities
               if _elem_kind(e) in ("constraint", "parameter")
               or e["id"] in _bind_attrs]
        sel_ids = {e["id"] for e in sel}
        edges = []
        for r in valid_rels:
            k = _edge_kind(r["type"])
            if k in ("bind", "dependency", "flow") \
                    and r["source"] in sel_ids and r["target"] in sel_ids:
                edges.append(_edge(emap[r["source"]], emap[r["target"]], k, r))
        return [_view_node(e) for e in sel], edges, warnings

    if view_type == "PKG":
        # 包图：包 + 包内元素（composition 边表达包含）
        sel = [e for e in entities if _elem_kind(e) in ("package", "block", "part", "requirement")]
        edges = []
        for r in valid_rels:
            k = _edge_kind(r["type"])
            if k in ("composition", "dependency"):
                edges.append(_edge(emap[r["source"]], emap[r["target"]], k, r))
        return [_view_node(e) for e in sel], edges, warnings

    if view_type == "TRACE":
        # 追溯：需求→设计→实现 的 satisfy/derive/allocate 全链
        sel = [_view_node(e) for e in entities]
        edges = []
        for r in valid_rels:
            k = _edge_kind(r["type"])
            if k in ("satisfy", "derive", "allocate", "dependency", "composition", "conflict"):
                edges.append(_edge(emap[r["source"]], emap[r["target"]], k, r))
        return sel, edges, warnings

    # 兜底：全量
    return [_view_node(e) for e in entities], [_edge(emap[r["source"]], emap[r["target"]], _edge_kind(r["type"]), r) for r in valid_rels], warnings


def _edge(src: dict, tgt: dict, kind: str, rel: dict) -> dict:
    return {
        "source": src["id"],
        "target": tgt["id"],
        "kind": kind,
        "type": rel.get("type", ""),
        "label": rel.get("type", ""),
    }


def list_view_types() -> list:
    """视图类型清单（供前端下拉）。"""
    out = []
    for vid, v in VIEW_TYPES.items():
        out.append({
            "id": vid,
            "name": v["name"],
            "v1": v["v1"],
            "v2": v["v2"],
            "kind": v["kind"],
            "kb": v["kb"],
            "desc": v["desc"],
            "v1_standard": vid in V1_DIAGRAMS,
        })
    return out


def check_view(view_type: str, branch: str | None = None, project_id: str | None = None) -> dict:
    """P0-2 视图检查（SRS-GN-MG-BJYH）：类型正确性 + 元素覆盖完整性，结构化结果。

    - 类型正确性：view_type 必须在 VIEW_TYPES 注册表内
    - 覆盖完整性：复用 _finalize 的最小输入集判据（同义词组命中任一即满足）
    - 返回 {ok, view, stats, coverage}；coverage.pass=False 时 missing 列缺失组
    - 布局合理性不在后端判：布局坐标由前端布局引擎计算，质量指标随本接口回传落库
    """
    vm = generate_view(view_type, branch, project_id)
    vt_ok = view_type in VIEW_TYPES
    warnings = vm.get("warnings") or []
    # 从 warnings 中剥离最小输入集缺失组（_finalize 的文案："视图最小输入集缺失：A、B（…）"）
    missing = []
    for w in warnings:
        if w.startswith("视图最小输入集缺失："):
            seg = w[len("视图最小输入集缺失："):].split("（")[0]
            missing = [x.strip() for x in seg.split("、") if x.strip()]
    coverage_pass = vt_ok and not missing
    return {
        "ok": True,
        "check": {
            "type_ok": vt_ok,
            "coverage_pass": coverage_pass,
            "missing": missing,
            "warnings": warnings,
        },
        "stats": {
            "node_count": len(vm.get("nodes") or []),
            "edge_count": len(vm.get("edges") or []),
        },
        "view": vm.get("view") or {},
    }
