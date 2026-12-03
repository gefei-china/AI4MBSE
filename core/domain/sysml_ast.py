"""SysML v2 语法树解析（2026-09-20）——**改用 OMG 官方解析器，不再自己扫文本**。

背景
----
`sysml_importer.parse_text` 是手写的关键字扫描 + 括号配对（正则），不是语法解析器。
实测 conv 375：它**漏建「包级 part usage」节点**（`part evThermalSystem : EVThermalManagementSystem{...}`
声明了却不在节点集），导致引用它的 126/220 条关系被整条丢弃 —— 这是 BDD 投影 0 条边、
追溯关系 verify/trace/refine 全 0、以及「1 项悬空引用」的**共同根因**。

而工程里本来就有行业标准解析器：`checker.jar` = OMG SysML v2 官方参考实现
（Pilot Implementation）+ Eclipse Xtext 语法 + 121 文件标准库。
本模块只是**胶水**：调用它导出语法树 JSON，再把官方元类映射成本工程的 {nodes, edges}。
**语法正确性 100% 由 OMG 解析器负责**，这里不含任何 SysML 语法知识。

对外
----
- `available()`            Java/jar/源码是否齐备
- `parse_ast(code_text)`   原始语法树 {"nodes":[{"id","type","name","qualifiedName"}],"edges":[...]}
- `parse_text_ast(code)`   与旧 `parse_text` **同构**的 {nodes, edges}（None 语义，适合渐进迁移）
- `parse_strict(code)`     同上但失败**抛 RuntimeError**（唯一实现，无自造兜底）

用法：`from sysml_ast import parse_strict`（导入/知识链路）；`parse_text_ast` 保留给需要
"拿不到就跳过"的调用方。旧 `sysml_importer.parse_text` 已于 2026-09-20 删除。
失败一律返回 None（调用方回落到旧解析器），绝不抛异常打断主流程。
"""
import json
import locale
import os
import subprocess
import tempfile
import threading

from core.fs_guard import bounded_unlink

from core.paths import repo_root  # 2026-11-25 P1：仓库根单点解析
ROOT = repo_root()
JAVA = os.path.join(ROOT, "java-runtime", "bin", "java.exe")
JAVAC = os.path.join(ROOT, "java-runtime", "bin", "javac.exe")
JAR = os.path.join(ROOT, "checker.jar")
LIB = os.path.join(ROOT, "sysml.library")
SRC = os.path.join(ROOT, "tools", "sysml_ast", "SysMLAstExport.java")
OUTDIR = os.path.join(ROOT, "tmp", "sysml_ast")
CLASS = os.path.join(OUTDIR, "SysMLAstExport.class")

# OMG 元类 → (中文实体类型, kind)。只收这些进 nodes；其余（Membership/Documentation/表达式等）是语法骨架。
NODE_KINDS = {
    "PartUsage": ("部件", "part"), "PartDefinition": ("部件", "part"),
    "ItemUsage": ("项", "item"), "ItemDefinition": ("项", "item"),
    "RequirementUsage": ("需求", "requirement"), "RequirementDefinition": ("需求", "requirement"),
    "PortUsage": ("端口", "port"), "PortDefinition": ("端口", "port"),
    "InterfaceUsage": ("接口", "interface"), "InterfaceDefinition": ("接口", "interface"),
    "Package": ("包", "package"),
    "AttributeUsage": ("属性", "attribute"), "AttributeDefinition": ("属性", "attribute"),
    "ActionUsage": ("功能", "action"), "ActionDefinition": ("功能", "action"),
    "StateUsage": ("状态", "state"), "StateDefinition": ("状态", "state"),
    "UseCaseUsage": ("用例", "use_case"), "UseCaseDefinition": ("用例", "use_case"),
    # 2026-12-02：`actor Op;` 在 OMG AST 里是**包级 ReferenceUsage**（无 ActorUsage 元类）。
    #   实测唯一性：同包内 item/attribute/port/part/usecase/requirement/constraint
    #   各有独立元类，只有 actor 落成包级 ReferenceUsage ⇒ 按「包级 ReferenceUsage」
    #   恢复为 actor 节点（不碰嵌套在 relation 里的 ReferenceUsage）。
    "ActorUsage": ("参与者", "actor"), "ActorDefinition": ("参与者", "actor"),
    "ConstraintUsage": ("约束", "constraint"), "ConstraintDefinition": ("约束", "constraint"),
    "ConnectionUsage": ("连接", "connection"), "ConnectionDefinition": ("连接", "connection"),
    "ViewUsage": ("视图", "view"), "ViewDefinition": ("视图", "view"),
    "OccurrenceUsage": ("发生", "occurrence"), "OccurrenceDefinition": ("发生", "occurrence"),
}

# 解析「满足方」时要穿过的语法骨架（表达式/链式引用等），不是语义节点
_REL_CONTAINMENT = "包含"
_REL_CONNECT = "连接"
_REL_SATISFY = "满足"
_REL_GENERAL = "泛化"
_REL_TYPE = "类型"
_REL_CONTROL = "控制流"    # 活动图控制流（FlowUsage/SuccessionAsUsage，2026-12-01）
_REL_TRANSITION = "迁移"   # 状态机迁移（仅 AST 残留 ReferenceUsage，成对恢复）
_REL_BIND = "绑定"         # 参数图绑定（BindingConnectorAsUsage，2026-12-02）


def available() -> bool:
    return all(os.path.isfile(p) for p in (JAVA, JAR, SRC)) and os.path.isdir(LIB)


def _ensure_class():
    """首次使用时用自带 javac 编译胶水类（源码入版本库，产物落 tmp/）。"""
    if os.path.isfile(CLASS) and os.path.getmtime(CLASS) >= os.path.getmtime(SRC):
        return True
    if not os.path.isfile(JAVAC):
        return False
    os.makedirs(OUTDIR, exist_ok=True)
    p = subprocess.run([JAVAC, "-encoding", "UTF-8", "-cp", JAR, "-d", OUTDIR, SRC],
                       capture_output=True)
    return p.returncode == 0 and os.path.isfile(CLASS)


def _decode_stdout(raw: bytes) -> str:
    """解码 Java 子进程的 stdout，**先严格后兜底**。

    2026-11-09 实测事故：JVM 在 Windows 上按系统代码页（GBK）写 stdout，
    而这里按 utf-8 解码 ⇒ `通信子系统时序图` 变成 `ͨ����ϵͳʱ��ͼ`
    （GBK 的 CD A8 恰是合法的 utf-8 两字节序列 U+0368，所以 `replace`
    连「出现了替换符」都不会报，乱码静默流进视图标签和产物名）。

    对策：① Java 侧已把 System.out 钉成 UTF-8（见 SysMLAstExport.java）；
         ② 这里仍按「utf-8 严格 → 系统代码页严格 → utf-8 replace」三级解码，
            因为胶水类可能被旧 class 文件顶替（编译失败时沿用旧产物）。
    判据：只要严格 utf-8 解出来**不含替换符**就用它。
    """
    if not raw:
        return ""
    for enc in ("utf-8", locale.getpreferredencoding(False) or "gbk", "gbk"):
        try:
            s = raw.decode(enc)
            if "\ufffd" not in s:
                return s
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


#: 最近一次解析失败的**具体原因**（供 parse_strict 组装可行动的错误信息）。
#: 为什么要它：`parse_ast` 返回 None 的四种成因（资产缺失 / 胶水类编译失败 /
#: 子进程异常 / 模型语法错）在旧实现里被压成同一句"解析器不可用"，
#: 实测排查时完全无法区分 —— 2026-12-03 真机验证时 500 的根因是**模型语法错**，
#: 但报错把方向指向"缺 java-runtime"，白查了两轮。
_FAIL = threading.local()


def _fail_set(msg: str) -> None:
    """记录本次解析失败原因（threading.local：并发请求之间不互相覆盖）。"""
    _FAIL.reason = msg


def _fail_get() -> str:
    return getattr(_FAIL, "reason", "") or ""


def _asset_gaps():
    """返回缺失的解析器资产清单（空列表 = 齐全）。"""
    gaps = []
    for label, path, is_dir in (("java", JAVA, False), ("checker.jar", JAR, False),
                                ("胶水源码", SRC, False), ("sysml.library", LIB, True)):
        exists = os.path.isdir(path) if is_dir else os.path.isfile(path)
        if not exists:
            gaps.append("%s=%s" % (label, path))
    return gaps


def parse_ast(code_text: str, timeout: int = 180):
    """用 OMG 解析器解析代码 → 语法树 JSON。失败返回 None（原因见 `_fail_get()`）。"""
    _fail_set("")
    if not (code_text or "").strip():
        _fail_set("输入为空")
        return None
    gaps = _asset_gaps()
    if gaps:
        _fail_set("资产缺失：" + "; ".join(gaps))
        return None
    if not _ensure_class():
        _fail_set("胶水类编译失败（javac 非零退出或无产物）：%s" % CLASS)
        return None
    fd, path = tempfile.mkstemp(suffix=".sysml")
    try:
        os.close(fd)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(code_text)
        p = subprocess.run([JAVA, "-Dfile.encoding=UTF-8", "-Dstdout.encoding=UTF-8",
                            "-cp", "%s;%s" % (JAR, OUTDIR), "SysMLAstExport", path, LIB],
                           cwd=ROOT, capture_output=True, timeout=timeout)
    except Exception as e:
        _fail_set("子进程异常 %s: %s" % (type(e).__name__, str(e)[:200]))
        return None
    finally:
        # ⚠️ 不能 `os.remove(path)`：WorkBuddy 沙箱 tsbx.dll 挂钩 DeleteFileW → 回收站
        # 语义，实测在 COM 临界区死锁 40+ 分钟，把编排流整条卡死（见 core/fs_guard.py）。
        # 用看门狗删除：超时即泄漏一个临时文件，绝不阻塞解析/管线。
        bounded_unlink(path)
    out = _decode_stdout(p.stdout or b"")
    # ⚠️ 官方实现会在 stdout 前面打 100+ 行 `Reading <库文件>...`，必须先过滤再取 JSON
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                j = json.loads(s)
            except Exception:
                continue
            if j.get("ok"):
                return j
            _fail_set("解析器返回 ok=false（多半是模型语法错）：%s" % (
                json.dumps({k: v for k, v in j.items() if k != "ast"}, ensure_ascii=False)[:400]))
    if not _fail_get():
        _fail_set("无 JSON 输出（java 退出码=%s）：%s" % (
            getattr(p, "returncode", "?"),
            _decode_stdout((p.stderr or b"")[:400])))
    return None


# 解析引用目标时要穿过的语法骨架（表达式/链式引用/Membership…），这些不是语义节点
_TRAVERSE_REFS = (
    "owned", "ownedMember", "ownedElement", "ownedRelatedElement", "relatedElement",
    "featureTarget", "chainingFeature", "feature", "member", "referenceType", "target",
)


def _resolve_leaf(ast, nid, out, skip_kinds=()):
    """把一个引用目标解析成**语义节点**。

    为什么需要：`satisfy X by evThermalSystem.batteryThermal.pump` / `connect a.p1 to b.p2`
    直接指向的往往是 ReferenceUsage / FeatureReferenceExpression 这类**语法骨架**，
    真正要的是引用链末端的语义元素。这些骨架之间是**引用**关系（FeatureChaining），
    不是包含关系 —— 只走包含边会一无所获（实测：全部解析成 None）。

    :param skip_kinds: 要跳过的 kind（如端口 —— connect 的两端要解析到**部件**而非端口）
    :return: 语义节点 id，或 None
    """
    nmap = ast["_nmap"]
    stack, seen, found = [nid], {nid}, []
    while stack:
        cur = stack.pop()
        n = nmap.get(cur)
        if not n:
            continue
        k = NODE_KINDS.get(n["type"])
        if k and n["name"]:
            if k[1] not in skip_kinds:
                found.append(cur)
            continue          # 语义节点：记录，不再往下钻
        if len(seen) > 400:   # 兜底：防止在语法骨架里打转
            break
        for r, t in out.get(cur, ()):
            if r in _TRAVERSE_REFS and t not in seen:
                seen.add(t)
                stack.append(t)
    if not found:
        return None
    # 路径末端 = 限定名最长者（`a.b.c` 取 `c`），比栈序确定
    return max(found, key=lambda i: len(nmap[i].get("qualifiedName") or ""))


def parse_strict(code_text: str, timeout: int = 180) -> dict:
    """解析失败**直接抛 RuntimeError** —— 供把 OMG 解析器当唯一权威的调用方使用。

    为什么要有它：`parse_text_ast` 返回 None 的"静默回落"语义适合渐进迁移，
    但一旦旧解析器（`sysml_importer.parse_text`）退役，"解析失败"必须**可见**，
    不能再退回一个会静默丢节点/丢关系的实现（那正是本次要消灭的问题形态）。
    失败只可能来自：Java/checker.jar/标准库缺失、超时、或模型本身语法错。
    """
    r = parse_text_ast(code_text, timeout=timeout)
    if r is None:
        raise RuntimeError(
            "OMG SysML v2 解析失败：%s。"
            "（资产：java-runtime / checker.jar / sysml.library；"
            "本工程已改用 OMG 官方参考实现做代码→图谱抽取，不再提供自造解析器兜底）"
            % (_fail_get() or "原因未知"))
    return r


def parse_text_ast(code_text: str, timeout: int = 180):
    """与 `sysml_importer.parse_text` 同构的 {nodes, edges}；失败返回 None。"""
    ast = parse_ast(code_text, timeout=timeout)
    if not ast:
        return None
    nmap = {n["id"]: n for n in ast["nodes"]}
    ast["_nmap"] = nmap
    out = {}
    for e in ast["edges"]:
        out.setdefault(e["source"], []).append((e["ref"], e["target"]))
    # 库外端点（导出器 2026-12-02 起单独给出）：**按 (source, ref) 精确索引**。
    # 目标 id 形如 "ext1"，不在本资源节点表里。用它把两种「端点解析不出来」分开：
    #   该 (节点, 引用名) 确有库外记录 ⇒ 链尾是标准库元素（start/done），补虚拟节点是对的；
    #   没有                        ⇒ 引用根本解不开（源码错），绝不能补 —— 否则"幻觉连线"。
    # ★ 2026-12-02 OCR 复核（#10）：旧实现只按 source 索引、且在校验「这个节点有外部
    #   引用」时就置 saw_ext，**不看是哪个引用名** ⇒ 一个节点只要有**任意**外部引用，
    #   另一条真正解不开的端点链也会被判成「库外」，于是补出幻影 开始/结束。
    #   现在按 (节点, 引用名) 精确索引，判定时要求该引用名**属于会被跟随的端点级引用**。
    _EXT_BY_SRC = {}
    for _x in (ast.get("external") or []):
        try:
            _EXT_BY_SRC.setdefault(_x["source"], set()).add(_x["ref"])
        except (KeyError, TypeError):
            continue

    # ── 1) 节点：只收语义元素，且必须有名字（匿名元素只是语法骨架）─────────────────
    #    端口**不独立成节点**（规范 7.12：端口是部件边界特征），只挂到所属部件
    #    properties.ports —— 与旧解析器及 view_generator 的约定保持一致。
    nodes, id_of = [], {}
    for n in ast["nodes"]:
        if n["type"] == "PortUsage":
            continue
        k = NODE_KINDS.get(n["type"])
        if not k or not n["name"]:
            continue
        entity_type, kind = k
        props = {"kind": kind}
        # 定义 vs 使用（XxxDefinition / XxxUsage）：活动图/状态机的「流程节点」只能是
        # **usage**（动作/状态的实例）；把 `action def F` 也串进 开始→…→结束 会把
        # 类型定义画成流程里的一个步骤（2026-12-02 实测：legal 无 flow 源码出现
        # 开始→F→a→b→结束）。这里如实标注，由投影层决定要不要用。
        if n["type"].endswith("Definition"):
            props["is_definition"] = True
        # 类型（usage → definition）：part X : Y → part_type=Y
        for r, t in out.get(n["id"], ()):
            if r == "definition" and t in nmap and nmap[t]["name"]:
                props["part_type"] = nmap[t]["name"]
                break
        # 端口：本元素拥有的 PortUsage。
        # ⚠️ 不能只看包含边 `owned`：SysML v2 的 EMF 包含要经过 **Membership 中间对象**
        #    （PartDefinition → OwnedMembership → PortUsage），所以端口是**引用**
        #    （`feature`/`ownedMember`）而非直接包含 —— 只看 `owned` 会一个都收不到。
        ports = []
        for r, t in out.get(n["id"], ()):
            if r in ("feature", "ownedMember", "owned") and t in nmap \
                    and nmap[t]["type"] in ("PortUsage", "PortDefinition") and nmap[t]["name"]:
                ports.append(nmap[t]["name"])
        if ports:
            props["ports"] = ports
        nid = n["name"]
        id_of[n["id"]] = nid
        nodes.append({"name": nid, "entity_type": entity_type,
                      "properties": props, "def_id": nid})

    # ── 1b) actor（2026-12-02 重写：改成**只认 ActorMembership**）──────────────
    #   ⚠️ 上一版按「包级 ReferenceUsage」恢复 actor —— 但探针实证 `actor Op;` 写在
    #   **包级是语法错**（"mismatched input 'actor' expecting '}'"），那一版其实是在
    #   非法源码的残缺 AST 上做启发式，和活动图补链是同一类自欺。
    #   v2 的 actor 只能作为**用例/用例定义的成员**出现：
    #       use case Transmit { subject s : Operator; actor operator; }
    #   合法写法（issue_count==0）会生成 ActorMembership --owned--> PartUsage。
    #   这里只做「把那个 PartUsage 的 kind 改标成 actor」，不新增节点、不猜名字。
    for am in ast["nodes"]:
        if am["type"] != "ActorMembership":
            continue
        for r, t in out.get(am["id"], ()):
            if r not in ("owned", "memberElement", "ownedMemberElement"):
                continue
            tid = id_of.get(t)
            if not tid:
                continue
            for nd in nodes:
                if nd["name"] == tid:
                    nd["entity_type"] = "参与者"
                    nd["properties"]["kind"] = "actor"
                    nd["properties"]["in_use_case"] = True
                    break

    # ── 2) 边 ────────────────────────────────────────────────────────────────────
    def nm(i):
        return id_of.get(i) or (nmap.get(i) or {}).get("name") or None

    edges = []

    def add(src, tgt, rel, props=None):
        if src and tgt:
            edges.append({"source_name": src, "target_name": tgt,
                          "relation_type": rel, "props": props or {}})

    # 只有落到"结构级"元素的包含才建边（属性/端口/表达式等一律不建，否则噪声淹没 BDD）
    _CONTAIN_KINDS = ("part", "item", "requirement", "package", "interface", "occurrence")
    for n in ast["nodes"]:
        for r, t in out.get(n["id"], ()):
            if r in ("feature", "ownedMember", "owned"):
                tk = NODE_KINDS.get((nmap.get(t) or {}).get("type", ""))
                if tk and tk[1] in _CONTAIN_KINDS and (nmap.get(t) or {}).get("name"):
                    add(nm(n["id"]), nm(t), _REL_CONTAINMENT, {"sysml": r})
            elif r == "subclassification" or r == "superclassifier":
                add(nm(n["id"]), nm(t), _REL_GENERAL, {"sysml": r})
            elif r == "definition":
                add(nm(n["id"]), nm(t), _REL_TYPE, {"sysml": r})

        # 连接：connect a.p1 to b.p2 → 两端解析到**部件**（跳过端口）
        if n["type"] == "ConnectionUsage":
            ends = [t for r, t in out.get(n["id"], ()) if r in ("connectorEnd", "endFeature")]
            if len(ends) >= 2:
                a = _resolve_leaf(ast, ends[0], out, skip_kinds=("port",))
                b = _resolve_leaf(ast, ends[1], out, skip_kinds=("port",))
                add(nm(a), nm(b), _REL_CONNECT, {"sysml": "connect"})
        # 满足：satisfy <需求 usage> by <部件>
        elif n["type"] == "SatisfyRequirementUsage":
            # ★ 2026-12-02：需求端要从 **satisfiedRequirement** 读（派生引用）。
            #   此前只读 assertedConstraint（指向自身）⇒ 需求图/追溯图永远 0 条
            #   满足边。探针实证（导出器升级后）：`requirement r : R; satisfy r by s;`
            #   → satisfiedRequirement → RequirementUsage(r)、satisfyingFeature → PartUsage(s)。
            #   ⚠️ 源码写成 `satisfy R by s;`（R 是 requirement **def**）时该引用本身
            #   非法（"Couldn't resolve reference to Feature 'R'. Must reference a
            #   requirement."），解析器不会凭空造出端点 —— 由 parse_issues 上报。
            req = None
            for r, t in out.get(n["id"], ()):
                if r == "satisfiedRequirement":
                    req = t
                    break
            if req is None:
                for r, t in out.get(n["id"], ()):
                    if r in ("assertedConstraint", "constraintDefinition", "definition"):
                        req = t
                        break
            who = None
            for r, t in out.get(n["id"], ()):
                if r in ("satisfyingFeature", "directedFeature", "directedUsage",
                         "subjectParameter"):
                    who = _resolve_leaf(ast, t, out)
                    break
            if who and req and nm(req) and nm(req) != nm(who):
                add(nm(who), nm(req), _REL_SATISFY, {"sysml": "satisfy"})
        # 绑定：bind a.x = b.y → 两端沿 FeatureChaining 钻到末端语义节点
        elif n["type"] == "BindingConnectorAsUsage":
            ends = [t for r, t in out.get(n["id"], ()) if r in ("connectorEnd", "endFeature")]
            if len(ends) >= 2:
                a = _resolve_leaf(ast, ends[0], out)
                b = _resolve_leaf(ast, ends[1], out)
                add(nm(a), nm(b), _REL_BIND, {"sysml": "bind"})

    # ── 2b) 活动控制流 ─────────────────────────────────────────────────────────
    #   ★ 2026-12-02 重写。此前这里是「文档序补链 + 成对 ReferenceUsage 配对」的启发式，
    #   根因不是导出层丢数据，而是**源码写的是非法语法**：`activity def`（应 action def）、
    #   `flow a -> b;`（v2 无此写法）、`transition a -> b;`（应 transition first a then b）。
    #   OMG 解析器对非法源直接报语法错（IssueProbe 实测 15 条）⇒ AST 只剩残缺骨架 ⇒
    #   端点全丢。启发式再把「解析失败」画成「有连线的流程」，把真因藏了起来。
    #
    #   合法写法在 AST 里**端点完整**（探针实证）：
    #     SuccessionAsUsage --owned--> EndFeatureMembership --> ReferenceUsage
    #        --owned--> ReferenceSubsetting --target--> ActionUsage
    #     TransitionUsage --owned--> Membership(memberElement=state) + 嵌套 SuccessionAsUsage
    #   所以：只按真实端点建边；端点解析不出来就不建（宁可无边，不臆造）。
    #   端点落在标准库（`first start` / `then done` 的 start/done 是 Actions 库元素，
    #   导出器按「目标不在本资源内」丢弃）⇒ 补虚拟「开始 / 结束」节点。
    _CTL_TYPES = ("SuccessionAsUsage", "ControlFlow", "Succession")
    _ctl_virtual = set()                           # 虚拟控制节点（开始/结束，去重）
    nodes_name_set = {nd["name"] for nd in nodes}

    _LEAF_REFS = ("owned", "memberElement", "ownedMemberElement",
                  "target", "subsettedFeature", "referencedFeature", "featureTarget")
    # 库外端点哨兵：与「解不开(None)」严格区分，见 _leaf_of 文档。
    _EXT = "\x00EXT"

    def _leaf_of(start):
        """语法骨架（Membership / ReferenceUsage …）→ 语义节点 id。

        返回三种值，**必须区分**（2026-12-02 OCR 复核整改）：
          · 语义节点 id   —— 唯一候选，认；
          · `_EXT` 哨兵   —— 链尾落在**库外**（导出器记录了 external）⇒ 合法端点，
                            上层可补虚拟「开始/结束」；
          · `None`        —— 解不开 / 有多个候选（歧义）⇒ 不猜、不补。

        旧实现有两个真缺陷（同一段代码各一处）：
          ① 取 `out` 里**第一个**命中就返回 —— `out` 是 EMF 引用遍历序，不保证
             源码序，于是端点靠遍历顺序决定（与 `_slot_leaf` 文档里"不能靠边序"
             自相矛盾）；`ReferenceSubsetting` 同时暴露 target/subsettedFeature 时
             会随机二选一。
          ② 一条链走不通就返回 None，不再试兄弟分支 ⇒ 明明可解得开的端点被报成
             缺失，随后又被补成 开始/结束 幻影节点。
        改法：BFS 收**全部**可达语义候选，去重后只有一个才返回；顺带记下途中是否
        走到库外。
        """
        seen, frontier = {start}, [start]
        cands, saw_ext = [], False
        for _ in range(8):
            if not frontier:
                break
            nxt = []
            for cur in frontier:
                nd = nmap.get(cur) or {}
                # 注：`cur != start` 这一分支在当前实现里**不可达**（语义节点在父层
                # 边循环中就直接进 cands，从不入 nxt；而 start 自身被排除）。
                # 保留为不变量守卫：若日后改成「整层先入 frontier 再判定」，
                # 这里能挡住「把语义节点当骨架继续下穿」。OCR 复核 #5 已指出，
                # 删掉反而会让后续改动的失败形态变成静默多解。
                if cur != start and NODE_KINDS.get(nd.get("type")) and nd.get("name"):
                    cands.append(cur)
                    continue                      # 语义节点是终点，不再往下穿
                # ★ OCR 复核（#10）：库外端点**不是边**（导出器对库外目标不写悬空边，
                #   只写进 external[]），所以它永远不会出现在 `out` 里 —— 判定不能放在
                #   边循环中匹配。正确问法是「本节点有没有一个**会被跟随的端点级引用**
                #   是库外的」：这样的分支在 BFS 里是合法的死胡同（链尾 = 标准库元素），
                #   而不是「解不开」。要求「无同名 in-model 边」是关键 —— 同名边存在时
                #   说明这条引用其实解得开，库外记录属于另一条同名引用，不算本分支终点。
                for _r in (_EXT_BY_SRC.get(cur) or ()):
                    if _r in _LEAF_REFS and not any(rr == _r for rr, _t in out.get(cur, ())):
                        saw_ext = True
                for r, t in out.get(cur, ()):
                    if t in seen or r not in _LEAF_REFS:
                        continue
                    seen.add(t)
                    tn = nmap.get(t) or {}
                    if NODE_KINDS.get(tn.get("type")) and tn.get("name"):
                        cands.append(t)           # 直接命中，同样不再往下
                    else:
                        nxt.append(t)
            frontier = nxt
        uniq = []
        for c in cands:
            if c not in uniq:
                uniq.append(c)
        if len(uniq) == 1:
            return uniq[0]
        if not uniq and saw_ext:
            return _EXT
        return None

    def _slot_leaf(mid):
        """EndFeatureMembership → (槽位 earlier/later, 语义节点 id)。

        槽位取自成员特征的规范名：`first a then b` 会生成 `earlierOccurrence`
        与 `laterOccurrence` 两个端点特征。顺序不能靠边序猜——EMF 引用遍历顺序
        不保证源码序，只有这两个**语义名**是稳定的判据。
        """
        feat = None
        for r, t in out.get(mid, ()):
            if r == "owned":
                feat = t
                break
        fname = (nmap.get(feat) or {}).get("name") or ""
        slot = "earlier" if fname == "earlierOccurrence" else (
            "later" if fname == "laterOccurrence" else "")
        return slot, _leaf_of(mid)

    # 迁移里嵌的 SuccessionAsUsage **不是**活动控制流（它只承载迁移目标端，
    # 源端在 TransitionUsage 的 Membership 上）⇒ 先排掉，否则会多出「开始→状态」的假边。
    # 注意嵌套路径是 TransitionUsage --owned--> OwningMembership --owned--> SuccessionAsUsage，
    # 只查一层会漏，必须按 owned 边做一次下行。
    # ★ 下行的**边界**必须限定在语法骨架内（OCR 复核整改）：旧实现把 owned 子树**全部**
    #   压栈，于是迁移的 guard/effect 里若带 `first … then …`，那些**合法**的活动控制流
    #   也会被当成"迁移内嵌"而整条丢掉 —— 静默漏边比假边更难发现。
    _SKELETON = ("Membership", "OwningMembership", "EndFeatureMembership",
                 "ParameterMembership", "FeatureMembership", "SuccessionAsUsage",
                 "Succession", "ControlFlow")
    _kids = {}
    for e in ast["edges"]:
        if e["ref"] == "owned":
            _kids.setdefault(e["source"], []).append(e["target"])
    _nested_ctl = set()
    _stack = [n["id"] for n in ast["nodes"] if n["type"] == "TransitionUsage"]
    while _stack:
        cur = _stack.pop()
        for c in _kids.get(cur, ()):
            cn = nmap.get(c) or {}
            ct = cn.get("type")
            if ct in _CTL_TYPES:
                _nested_ctl.add(c)
            if ct in _SKELETON:          # 只沿语法骨架下行，不穿进语义元素子树
                _stack.append(c)

    for n in ast["nodes"]:
        if n["type"] in _CTL_TYPES:
            if n["id"] in _nested_ctl:
                continue
            src = tgt = None
            ext_src = ext_tgt = False
            for r, c in out.get(n["id"], ()):
                if r != "owned":
                    continue
                cn = nmap.get(c) or {}
                if cn.get("type") not in ("EndFeatureMembership", "Membership",
                                          "ParameterMembership", "OwningMembership"):
                    continue
                slot, leaf = _slot_leaf(c)
                if slot == "earlier":
                    if leaf == _EXT:
                        ext_src = True          # 库外端点（`first start`）⇒ 补「开始」是对的
                    elif leaf and src is None:
                        src = nm(leaf)
                elif slot == "later":
                    if leaf == _EXT:
                        ext_tgt = True
                    elif leaf and tgt is None:
                        tgt = nm(leaf)
            # ★ 只有**确认**是库外端点才补虚拟节点。`leaf is None`（解不开 / 歧义）
            #   一律不补 —— 那是源码有错，补出来就是 OCR 指出的"幻觉连线"。
            # ★ OCR 复核（#15）：两个替换不能互为前置，否则「两端都在库外」双双跳过。
            #   实测 `first start then done;`（合法）⇒ ext_src=True, ext_tgt=True 而
            #   src/tgt 全为 None：旧写法 `if ext_src and tgt:` 因 tgt 空不执行、
            #   `if ext_tgt and src:` 因 src 空也不执行 ⇒ 这条 开始→结束 被静默丢弃，
            #   正是本次要消灭的「漏边」。对侧判据要**把库外端点也算作有端点**。
            if ext_src and (tgt or ext_tgt):
                src = "开始"
                _ctl_virtual.add("开始")
            if ext_tgt and (src or ext_src):
                tgt = "结束"
                _ctl_virtual.add("结束")
            if src and tgt and src != tgt:
                add(src, tgt, _REL_CONTROL, {"sysml": n["type"]})
        elif n["type"] == "TransitionUsage":
            # 源状态挂在 Membership.memberElement 上；目标状态在嵌套 SuccessionAsUsage
            # 的 laterOccurrence 里（源侧在同一条 succession 上通常缺省）。
            # ★ OCR 复核整改：旧实现把两端塞进一个 `cand` 列表，再按 `uniq[0]→uniq[1]`
            #   定方向 —— 而 `cand` 的填充顺序就是 EMF 引用遍历序（正是 `_slot_leaf`
            #   文档里说「不保证源码序」的那个序）。一旦嵌套 Succession 被先遍历到，
            #   迁移边就会**反向**发出，状态机静默错向。
            #
            #   实测骨架（探针 2026-12-02，`transition first idle then transmitting`）：
            #     TransitionUsage --owned--> Membership(空)
            #                    --owned--> ParameterMembership→ReferenceUsage(linkSource)
            #                    --owned--> OwningMembership --owned--> SuccessionAsUsage
            #                                 --owned--> EndFeatureMembership(earlierOccurrence)
            #                                 --owned--> EndFeatureMembership(laterOccurrence)
            #   ⇒ 两个槽位**都在**，方向直接读槽位名即可，不必靠成员类型或遍历序。
            #     （也说明「谁是 Membership 谁是源」是错的判据：目标链包在
            #     OwningMembership 里，按类型分会把目标当源。）
            src_l = tgt_l = None

            def _succs_of(tu_id):
                """TU 子树里的 SuccessionAsUsage（直接挂 或 包一层 OwningMembership）。"""
                found = []
                for r, c in out.get(tu_id, ()):
                    if r != "owned":
                        continue
                    if (nmap.get(c) or {}).get("type") in _CTL_TYPES:
                        found.append(c)
                    else:
                        for r2, c2 in out.get(c, ()):
                            if r2 == "owned" and (nmap.get(c2) or {}).get("type") in _CTL_TYPES:
                                found.append(c2)
                return found

            for succ in _succs_of(n["id"]):
                for r2, c2 in out.get(succ, ()):
                    if r2 != "owned":
                        continue
                    slot2, leaf2 = _slot_leaf(c2)
                    if not leaf2 or leaf2 == _EXT:
                        continue                      # 库外/解不开：不猜端点
                    if slot2 == "earlier" and src_l is None:
                        src_l = nm(leaf2)
                    elif slot2 == "later" and tgt_l is None:
                        tgt_l = nm(leaf2)
            # 槽位拿不到源端（某些写法把源挂在 Membership.memberElement 上）时回落，
            # 但要排掉「这一支其实是 succession 链」的情况。
            if src_l is None:
                for r, c in out.get(n["id"], ()):
                    if r != "owned":
                        continue
                    cn = nmap.get(c) or {}
                    if cn.get("type") not in ("Membership", "OwningMembership",
                                              "ParameterMembership", "FeatureMembership"):
                        continue
                    if any(r2 == "owned" and (nmap.get(c2) or {}).get("type") in _CTL_TYPES
                           for r2, c2 in out.get(c, ())):
                        continue
                    leaf = _leaf_of(c)
                    if leaf and leaf != _EXT:
                        src_l = nm(leaf)
                        break
            if src_l and tgt_l and src_l != tgt_l:
                add(src_l, tgt_l, _REL_TRANSITION, {"sysml": "TransitionUsage"})

    # ── 3) 虚拟控制节点并入节点集（与语义节点同名时不重复建）─────────────────────
    for vn in sorted(_ctl_virtual):
        if vn not in nodes_name_set:
            nodes.append({"name": vn, "entity_type": "控制节点",
                          "properties": {"kind": "control"}, "def_id": vn})


    # 同一对 (source, target, relation) 只留一条：EMF 的 `feature` / `ownedMember` / `owned`
    # 会指向同一个成员（Membership 中间对象导致），不去重会让每个组合重复 2~3 次。
    seen_e = {}
    for e in edges:
        k = (e["source_name"], e["target_name"], e["relation_type"])
        if k not in seen_e:
            seen_e[k] = e
    # ★ 2026-12-02：把官方校验器的**逐条诊断**透传出去。
    #   此前只导出 issues 的**个数**且无人消费 ⇒ 语法错被静默吞掉，残缺 AST 被当成
    #   正常模型，视图缺边只能靠猜。现在上层（视图/建模联动）能直接告诉用户
    #   「第 6 行：mismatched input ';' expecting 'then'」。
    return {"nodes": nodes, "edges": list(seen_e.values()),
            "issue_count": ast.get("issues") if isinstance(ast.get("issues"), int) else -1,
            "parse_issues": ast.get("issueDetails") or [],
            "unresolved": ast.get("unresolved") or {},
            "resolve_failed": ast.get("resolveFailed") or {},
            "external": ast.get("external") or [],
            # OCR 复核（#9）：external 数组超上限被截断 ⇒ 有库外端点没报上来，
            # 上层会把它当「解不开」而漏边。必须让上层看得见，而不是静默。
            "external_truncated": bool(ast.get("externalTruncated")),
            # ★ 2026-12-02 OCR 第三轮复核（#10）：节点表被 MAX_NODES 截断是**另一条**
            #   截断通道 —— 导出器对「目标在本资源内、但不在已导出节点里」的引用是
            #   直接丢弃（不写边、也不进 external），于是节点被裁掉的模型会静默丢边。
            #   与 externalTruncated 同一条纪律「截断必须留痕」，一并透传给上层告警。
            "truncated": bool(ast.get("truncated"))}
