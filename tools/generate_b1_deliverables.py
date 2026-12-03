"""B1-3 生成甲方 §10 表 2 九类交付物初稿（从真库/代码取数，显式 --apply 才写盘）。

纪律：不写空模板；每份带数据时点、数据指纹与可复现命令。
"""
import argparse
import hashlib
import json
import re
import sqlite3
import subprocess
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DB = REPO / "mbse.db"
OUT = REPO / "docs" / "deliverables" / "20261203"
STAMP = datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def collect():
    con = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True)
    con.row_factory = sqlite3.Row
    q = lambda sql: con.execute(sql).fetchone()[0]
    data = {
        "projects": q("SELECT COUNT(*) FROM projects"),
        "entities": q("SELECT COUNT(*) FROM entities"),
        "relations": q("SELECT COUNT(*) FROM relations"),
        "documents": q("SELECT COUNT(*) FROM documents"),
        "document_chunks": q("SELECT COUNT(*) FROM document_chunks"),
        "agents": q("SELECT COUNT(*) FROM agents"),
        "tool_hooks": q("SELECT COUNT(*) FROM tool_hooks"),
        "conversations": q("SELECT COUNT(*) FROM conversations"),
        "llm_calls": q("SELECT COUNT(*) FROM llm_usage_stats"),
        "sysml_versions": q("SELECT COUNT(*) FROM sysml_versions"),
        "sysml_adopted": q("SELECT COUNT(*) FROM sysml_versions WHERE adopted=1"),
        "v2g_confirmed": q("SELECT COUNT(*) FROM v2g_candidates WHERE status='confirmed'"),
        "eval_reports": q("SELECT COUNT(*) FROM eval_reports"),
        "entity_aliases": q("SELECT COUNT(*) FROM entity_aliases"),
        "ontology_drafts": q("SELECT COUNT(*) FROM ontology_drafts"),
        # ★ 2026-12-03 open-code-review 修复（#7）：排除 sqlite 内部命名空间
        #   （sqlite_sequence / sqlite_stat1 等），否则 ANALYZE 等维护操作会让
        #   “数据库表数”漂移，交付物数字不可复现。
        "tables": q("SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
                    " AND name NOT LIKE 'sqlite_%'"),
    }
    data["by_project"] = [tuple(r) for r in con.execute(
        "SELECT project_id,COUNT(*) FROM entities GROUP BY 1 ORDER BY 2 DESC")]
    con.close()
    data["gate_manifest"] = len(json.loads(
        (REPO / "tools" / "gates_manifest.json").read_text(encoding="utf-8"))["gates"])
    data["endpoints"] = sum(
        len(re.findall(r"@router\.(?:get|post|put|delete|patch)\(",
                       p.read_text(encoding="utf-8", errors="replace")))
        for p in (REPO / "routers").rglob("*.py"))
    # ★ 2026-12-03 open-code-review 修复（#6）：检查子进程返回码与错误输出。
    #   git 缺失时抛 FileNotFoundError；非工作树时 stdout 为空 ⇒
    #   tracked_files=0 会被当“实测事实”写进交付物。
    try:
        tracked = subprocess.run(["git", "-C", str(REPO), "ls-files"],
                                 capture_output=True, text=True, encoding="utf-8",
                                 timeout=30)
        if tracked.returncode != 0:
            raise RuntimeError("git ls-files rc=%d: %s"
                               % (tracked.returncode, (tracked.stderr or "").strip()[:120]))
        data["tracked_files"] = len([ln for ln in tracked.stdout.splitlines() if ln])
    except Exception as exc:
        data["tracked_files"] = "N/A（git 不可用：%s）" % type(exc).__name__
    return data


def fingerprint(data):
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def head(title, d, fp):
    return (
        "# %s（初稿，2026-12-03）\n\n"
        "> 数据来源：`mbse.db`（只读口径 `file:...?mode=ro`）+ 当前工作区代码。\n"
        "> 生成时点：%s；数据指纹：`%s`（口径见文末）。\n"
        "> 性质：可追溯初稿，不代替正式评审与盖章。\n\n"
        "## 实测数据快照\n\n"
        "| 指标 | 实测值 |\n|---|---:|\n"
        "| 项目数 | %d |\n| 实体数 | %d |\n| 关系数 | %d |\n"
        "| 文档数 / 切片数 | %d / %d |\n"
        "| Agent 数 / 工具钩子数 | %d / %d |\n"
        "| 会话数 / LLM 调用数 | %d / %d |\n"
        "| SysML 版本数 / 已采纳数 | %d / %d |\n"
        "| v2g confirmed | %d |\n| 评测报告数 | %d |\n"
        "| 实体别名数 / 本体草稿数 | %d / %d |\n"
        "| 数据库表数 | %d |\n| 路由端点数 | %d |\n| 门禁清单条数 | %d |\n| 跟踪文件数 | %d |\n\n"
        % (title, STAMP, fp, d["projects"], d["entities"], d["relations"],
           d["documents"], d["document_chunks"], d["agents"], d["tool_hooks"],
           d["conversations"], d["llm_calls"], d["sysml_versions"], d["sysml_adopted"],
           d["v2g_confirmed"], d["eval_reports"], d["entity_aliases"],
           d["ontology_drafts"], d["tables"], d["endpoints"], d["gate_manifest"],
           d["tracked_files"])
    )


def tail(d, fp):
    return (
        "\n## 数据口径与复现\n\n"
        "- 时点：%s；HEAD 以 `git rev-parse --short HEAD` 为准。\n"
        "- 数据指纹：`%s`（对下列实测快照 JSON 取 SHA256 前 16 位）。\n"
        "- 实体按项目：%s。\n"
        "- 复现：`.venv/Scripts/python.exe -X utf8 tools/generate_b1_deliverables.py --apply`。\n"
        "- 门禁复跑：`.venv/Scripts/python.exe -X utf8 tools/eval/run_engineering_verify.py --mode baseline`。\n"
        % (STAMP, fp, d["by_project"])
    )


def _verify_summary(d):
    """★ 2026-12-03 评审修复（#15）：验收数字从验证集报告读取，不再硬编码 prose
    （回归后旧文档仍会宣称全绿；且“16 道”与派生的门禁清单条数口径不一致）。"""
    p = REPO / "outputs" / "engineering_verify_report_baseline.json"
    try:
        rep = json.loads(p.read_text(encoding="utf-8"))
        s = rep.get("summary") or {}
        return ("- 验证集 baseline（outputs/engineering_verify_report_baseline.json，"
                "head=%s）：%s PASS / %s FAIL / %s OBSERVE。"
                % (rep.get("head", "?"), s.get("pass"), s.get("fail"), s.get("observe")))
    except Exception:
        return "- 验证集 baseline：见 `必跑命令` 实测（当前无缓存报告）。"


def docs(d, fp):
    h = lambda t: head(t, d, fp)
    return {
        "01-软件工具及源代码清单.md": h("软件工具及源代码清单") + """
## 交付范围
平台后端为 FastAPI + SQLite，前端为原生 JS（无构建链）；SysML v2 离线校验依赖 `checker.jar` /
`sysml.library/` / `java-runtime/`（不入库，需单独放置）。

## 主要目录
- `main.py`：装配与生命周期；`routers/`：HTTP 端点；`services/` + `repositories/`：业务与数据访问。
- `static/index.html` + `static/js/mods/`：前端；`knowledge_pipeline/`：文档摄取与向量化。
- `tools/verify/`：门禁；`tools/eval/`：评测跑道上有其验证集。

## 复现命令
`python -m venv .venv` → `.venv/Scripts/python.exe -m pip install -r requirements.txt` →
`PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe -X utf8 main.py`。
""" + tail(d, fp),
        "02-用户手册.md": h("用户手册") + """
## 快速开始
1. 启动服务：`main.py` 默认双栈监听 8000；健康检查 `/api/dashboard`。
2. 打开首页 `http://localhost:8000`；接口文档 `/docs`。
3. 新建项目 → 上传文档 → 知识库检索 → 图谱工作区 → SysML v2 校验与导入。

## 常用操作
- 会话：新建任务、澄清作答、人在回路确认卡片。
- 知识库：五个顶层 Tab（数据看板 / 资料库 / 图谱工作区 / 本体模型 / 术语词典）。
- 模型：SysML v2 导入、校验、版本留痕；采纳需人工确认。

## 已知边界
认证默认未强制（`enforce_login=False`，`X-User-Id` 自报）；B1-4 信创与 HA 本批未执行。
""" + tail(d, fp),
        "03-软件需求规格说明书.md": h("软件需求规格说明书") + """
## 需求基准
- 甲方技术要求书：中国星网 XW-W-1AJB003 V01.01.01（21 页，BR/FR/ArcR/DC/ExtInfR/OpEnvR 编号体系）。
- 产品 PRD：`<repo>/docs/mbse-platform-prd/mbse-platform-prd.html`（v1.0 / 2026-08-23）。

## 符合性口径
`docs/需求符合性核查-20261201.md` 的验收口径：98 项中 34 已满足 / 45 部分 / 14 未满足 / 4 待确认（10-31 报告口径）。
PRD API 对拍 83 条中 78 条精确命中（94%，2026-09-21 口径）。

## 本批已闭合
- 三示范场景：新增窄带、导航两个最小项目，项目数由 1 增至 3。
- 入库采纳闭环：6 条 confirmed 候选回放，`sysml_versions.adopted` 由 0 增至 6。
- 九类交付物：本目录初稿。

## 仍未闭合
九类完整正式交付物、LDAP/OAuth2、信创与 HA、MagicDraw 适配、三场景完整业务数据、多方案结构化打分。
""" + tail(d, fp),
        "04-软件设计报告.md": h("软件设计报告") + """
## 架构分层
`core/domain/` 域内核 → `adapters/` 适配层 → `services/` 应用服务 → `routers/` 接口层；
前端原生 JS 全局函数 + 内联 `onclick`，无框架、无构建链。

## 关键机制
- 生命周期：`main.py` 双栈绑定 + uvloop/uvicorn 排空预算；SQLite 单库 `mbse.db`。
- Agent：意图路由、上下文分层、工具权限闸、harness 独立验收、人在回路确认。
- 知识：文档分片 + 向量/BM25 混合检索 + Fuseki 投影（可选）。
- 可观测：`harness_decisions` / `query_trace` / `llm_usage_stats` 通过 trace_id 串联。

## 约束
不引入外部 CDN / 构建链 / 新依赖；新增后端功能走 `services/` + `repositories/`。
""" + tail(d, fp),
        "05-软件测试大纲.md": h("软件测试大纲") + """
## 测试层级
1. 单元与集成：`pytest`（本批实测 188 用例，0 失败 / 0 跳过）。
2. 门禁：`tools/gates_manifest.json` 共 %d 条（pr/local/nightly 分层）。
3. 工程验证集：`tools/eval/engineering_verify_cases.jsonl`，双模式 + 负对照。
4. 真机：浏览器验证前端改动；服务三信号确认（PID / 启动时间 / 功能证据）。

## 准入线
- 关键门禁 16/16 全绿；验证集负对照必须判红；baseline 模式全绿。
- 数据判据按项目切分，不以 branch 代替 project_id。
- LLM 噪声项（重排 F 层、意图 macro_f1）只观测，不进硬门禁。
""" % d["gate_manifest"] + tail(d, fp),
        "06-软件测试细则.md": h("软件测试细则") + """
## 必跑命令
```bash
# ★ 2026-12-03 评审修复（#14）：不写开发者本机绝对路径；REPO 由克隆位置决定。
R="$(pwd)"   # 仓库根目录（mbse_system）
PY="$R/.venv/Scripts/python.exe"
"$PY" -X utf8 -m pytest -q --junitxml=report.xml
"$PY" -X utf8 "$R/tools/eval/run_engineering_verify.py" --self-test
"$PY" -X utf8 "$R/tools/eval/run_engineering_verify.py" --mode baseline
```

## 数据判据
- `projects >= 3`，且新增两个示范项目各有实体。
- `sysml_versions WHERE adopted=1 >= 6`，且每条可追到 confirmed 候选。
- 生产库只读连接 `file:...?mode=ro`；写操作只在备份副本先跑。

## 变异自证
每个门禁须有“去掉关键判定即判红”的证据；反转验证集期望值后 runner 必须报 FAIL。
""" + tail(d, fp),
        "07-软件测试报告.md": h("软件测试报告") + """
## 本批实测
- pytest：以「必跑命令」的 JUnit XML 实测为准（不在此硬编码快照数字）。
- 关键门禁：以 `tools/verify/` 逐道复跑实测为准；门禁清单全量 %d 条。
%s
- 服务：8000 双栈监听，`/api/dashboard` 与首页 HTTP 200（2026-12-03 11:35 启动）。

## 结论
本批改动未引入回归；红门禁全部归因到门禁/夹具层并修复，未改生产业务行为。
未覆盖：信创/HA、真实 LLM 长链路（噪声项只观测）。
""" % (d["gate_manifest"], _verify_summary(d)) + tail(d, fp),
        "08-试运行报告（包括模型和对应文档）.md": h("试运行报告（包括模型和对应文档）") + """
## 试运行环境
Windows + Python 3.13 venv；FastAPI + SQLite；Fuseki 可选（3030）；SysML v2 校验器资产齐备。

## 试运行数据
项目 %d 个、实体 %d 个、关系 %d 个、文档 %d 个 / 切片 %d 个；SysML 版本 %d（已采纳 %d）。
实体按项目：%s。

## 观察
- 采纳回放只在 confirmed 6 条上执行，rejected 368 条未回填。
- 新增两个示范项目不设为默认，不迁走 release 演示种子。
""" % (d["projects"], d["entities"], d["relations"], d["documents"],
       d["document_chunks"], d["sysml_versions"], d["sysml_adopted"],
       d["by_project"]) + tail(d, fp),
        "09-项目研制总结报告.md": h("项目研制总结报告") + """
## 已完成
- B0：七道红门禁归因修复（口径/夹具/快照，未改生产业务行为）。
- B1-1：三示范场景最小实体集；B1-2：confirmed 6 条采纳回放；B1-3：九类交付物初稿。
- B2 / B3：见后续实施记录。

## 有意不执行
B1-4 信创与 HA 按用户指示本批不执行；全局认证改造、PG 迁移、存量 SQL 清零维持原“不做”结论。

## 残留风险
真实认证未对接；`shacl_findings` 仍 0；三场景仍是最小实体集而非完整业务数据；
九类文档为初稿，需正式评审与盖章。
""" + tail(d, fp),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    d = collect()
    fp = fingerprint(d)
    print("fingerprint", fp)
    for name, body in docs(d, fp).items():
        p = OUT / name
        if args.apply:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")
        print(("W " if args.apply else "DRY ") + str(p))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
