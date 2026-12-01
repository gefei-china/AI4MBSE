"""基础通用报告导出工具（report_export）：内容 → 对应格式文档（md/docx/pdf）。

与 file_* 文件工具 / 「报告生成」技能同层的基础能力，双链路可用：
- Agent 会话：LLM 生成报告后调用本工具导出（write 副作用，走写意图注入 + HIL 门控）
- 工作流 tool 节点：把上游 LLM/Agent 节点生成的报告直接导出为 Word/PDF 落盘

复用 report_generator（同一数据契约 Report = {title, sections:[{heading, body, table?}], summary}）。
"""
import json
import os

from services.report_generator import report_generator

REPORT_TOOL_DEFS = [
    {
        "name": "report_export",
        "description": "把报告内容导出为指定格式文档（md/docx/pdf）并落盘：path 输出文件路径（必填）、title 报告标题、"
                       "content 报告全文（markdown，按 ## 分节）与 sections JSON 分节二选一、fmt 格式（md|docx|pdf，默认 md）；写操作",
        "side_effect": "write", "risk_level": "low", "version": "v1.0",
        "input_schema": {"type": "object", "properties": {
            "path": {"type": "string", "description": "输出文件绝对路径或相对路径（必填）"},
            "title": {"type": "string", "description": "报告标题"},
            "content": {"type": "string", "description": "报告全文 markdown（按 ## 分节；与 sections 二选一）"},
            "sections": {"type": "string", "description": "结构化分节 JSON：[{\"heading\",\"body\"},...]（与 content 二选一）"},
            "fmt": {"type": "string", "description": "导出格式：md|docx|pdf（默认 md）"}},
            "required": ["path"]},
    },
]
REPORT_TOOL_NAMES = {d["name"] for d in REPORT_TOOL_DEFS}


def _sections_from_markdown(markdown: str) -> list:
    """markdown 全文 → 分节（按 ## 标题切分，无标题则整篇为「正文」）。"""
    sections, cur = [], None
    for line in (markdown or "").splitlines():
        if line.startswith("## "):
            if cur:
                sections.append(cur)
            cur = {"heading": line[3:].strip(), "body": []}
        elif cur is not None:
            cur["body"].append(line)
    if cur:
        sections.append(cur)
    for s in sections:
        s["body"] = "\n".join(s["body"]).strip()
    return sections or [{"heading": "正文", "body": (markdown or "").strip()}]


def _guard_path(path: str) -> str:
    """写路径准入：与常规写文件工具**同一把尺子**。返回空串表示放行。

    ★ 2026-11-30（services 定向扫描 security）：旧实现只调 `_is_critical`
    （平台运行时文件），漏掉 `check_write_path` 里的两条约束 ——
    `deny_roots` 系统目录清单 与 `allow_roots` 工作区白名单。而 `report_export`
    声明 side_effect=write、path 来自模型/用户 ⇒ 可以把 docx 写进 C:\\Windows
    或越出已授权工作区。另外 `except Exception: pass` 是 fail-open（判据崩了就当安全）
    ⇒ 改为按拒绝处理并留日志。
    """
    import logging
    try:
        # ① 平台运行时关键文件（db/配置/主程序）—— check_write_path 不含这条，必须单独判
        from services.tools.file_tools import check_write_path, _is_critical
        if _is_critical(path):
            return f"拒绝写入：{path} 为平台运行时关键文件"
        # ② 系统目录 deny_roots + 工作区 allow_roots
        from core import config as _cfg
        _ok, _why = check_write_path(
            path,
            allow_roots=_cfg.get("file_tools", "allow_roots", ""),
            deny_roots=_cfg.get("file_tools", "deny_roots", ""))
        if not _ok:
            return f"拒绝写入：{path} —— {_why}"
    except Exception as e:  # noqa: BLE001  —— 判据不可用 = 无法确认安全
        logging.getLogger(__name__).warning("report_export 写路径判据失败，按拒绝处理：%s", e)
        return f"拒绝写入：无法完成路径安全判定（{str(e)[:120]}）"
    return ""


def exec_report_tool(name: str, arguments: dict | None = None) -> dict:
    """统一入口：执行报告导出工具，返回 {"ok": bool, "result": str}。异常不抛出。"""
    args = arguments or {}
    if name != "report_export":
        return {"ok": False, "result": f"未知报告工具: {name}"}
    path = str(args.get("path") or "").strip()
    if not path:
        return {"ok": False, "result": "path（输出文件路径）必填"}
    guard = _guard_path(path)
    if guard:
        return {"ok": False, "result": guard}
    fmt = str(args.get("fmt") or "md").lower().lstrip(".")
    if fmt not in ("md", "docx", "pdf"):
        return {"ok": False, "result": f"不支持的格式: {fmt}（仅支持 md/docx/pdf）"}
    title = str(args.get("title") or "报告")
    # sections（JSON 字符串或对象）与 content（markdown 全文）二选一
    sections = args.get("sections")
    if isinstance(sections, str):
        try:
            sections = json.loads(sections)
        except Exception:
            sections = None
    if not sections or not isinstance(sections, list):
        content = str(args.get("content") or "")
        sections = _sections_from_markdown(content)
    # ★ 2026-12-01（services 定向扫描 high）：sections 来自用户/LLM JSON，
    #   元素可能是 str/int。原实现直接 `s.get("body")` ⇒ AttributeError 逃出
    #   "异常不抛出"的契约，把工具调度器带崩。先只保留 dict 元素。
    sections = [s for s in sections if isinstance(s, dict)] if sections else []
    if not sections or not any(s.get("body") for s in sections):
        return {"ok": False, "result": "报告内容为空：请提供 content（markdown 全文）或 sections（分节）"}
    report = {"title": title, "sections": sections, "summary": "", "report_type": "analysis"}
    try:
        out = report_generator.export(report, fmt, path)
        return {"ok": True, "result": f"已导出 {fmt.upper()} 报告（{len(sections)} 节）→ {out}"}
    except Exception as e:
        return {"ok": False, "result": f"报告导出失败: {str(e)[:200]}"}
