"""文档入库管道：extract_doc_title/_save_source_copy/_generate_hyde_questions/chunking_params/ingest_document。"""
import json
import logging
import os
import re
import time as _time_mod   # P2：阶段耗时留痕（避免与函数内 `import time as _time` 冲突）
import uuid
from .extract import extract_text, extract_text_ex
from .chunking import chunk_text_structured, _is_complete_sentence
from .embedder import Embedder, EmbedQuotaExceeded  # P0-2：配额耗尽时可阻断
from core.fs_guard import bounded_unlink

logger = logging.getLogger(__name__)

# 项目根目录（拆包后 __file__ 位于 knowledge_pipeline/ 子目录，须上溯一级）
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def extract_doc_title(filename: str, text: str) -> str:
    """自动提取文档自身标题（用户需求：标题应是文件自己的标题，非固定值）。

    优先级：Markdown 首个 # 标题 → 文档首行（非空、长度<60）→ 空（前端回落文件名）。
    """
    text = (text or "").strip()
    if not text:
        return ""
    for line in text.split("\n")[:20]:
        line = line.strip()
        if line.startswith("# "):
            return line.lstrip("# ").strip()[:80]
    first = text.split("\n")[0].strip()
    if first and len(first) <= 60 and not first.startswith(("=", "-", "*", "|")):
        return first[:80]
    return ""


def source_copy_dir() -> str:
    """原件副本目录（`data/uploads/`，扁平存放）。"""
    return os.path.join(_PROJECT_ROOT, "data", "uploads")


def safe_doc_name(filename: str) -> str:
    """文件名净化规则（**全仓唯一权威**）。

    ⚠️ 这条规则此前在 3 处各写一遍（`ingest._save_source_copy`、`routers/meta._safe_doc_name`、
    `search.retry_document`）—— 任何一处改了正则，另外两处就会**定位不到已落盘的副本**，
    且失败形态是静默的（预览空、重试报"副本不存在"）。此处收敛为单点。
    """
    return re.sub(r"[^\w.\-\u4e00-\u9fa5]", "_", filename or "doc") or "doc"


def source_copy_path(doc_id: int, filename: str) -> str:
    """定位副本 `data/uploads/{doc_id}_{safe}`。"""
    return os.path.join(source_copy_dir(), f"{doc_id}_{safe_doc_name(filename)}")


def remove_source_copy(doc_id: int, filename: str) -> bool:
    """删除文档时同步清理其原件副本（2026-09-21，D8）。

    为什么必须做：`data/uploads/` 是**只增不减**的。实测（2026-09-21）34 份副本里
    **27 份是孤儿**（`{id}_` 前缀对应的 documents 行早已不存在）——
    删除路径只清 `domain_review_queue` 与 `documents`，从不碰副本。
    在"回收站/物理清理"落地后这个数字只会更大（下线→清理的每一轮都留垃圾）。

    失败**不阻断主流程**（删文档是用户的意图，不能被一个残留文件挡住），返回是否删除成功。
    """
    try:
        p = source_copy_path(doc_id, filename)
        if os.path.exists(p):
            bounded_unlink(p)   # 看门狗删除：防 tsbx 沙箱钩子死锁（见 core/fs_guard.py）
            return True
    except Exception as e:
        print(f"[ingest] 清理源副本失败（不阻断删除）doc_id={doc_id}: {e}", flush=True)
    return False


def _save_source_copy(doc_id: int, filename: str, content) -> None:
    """保存源文件副本（供预览）到 data/uploads/（失败不阻断主流程）。"""
    try:
        import os
        if isinstance(content, str):
            content = content.encode("utf-8", errors="replace")
        base = source_copy_dir()
        os.makedirs(base, exist_ok=True)
        path = source_copy_path(doc_id, filename)
        with open(path, "wb") as f:
            f.write(content)
    except Exception as e:
        logger.warning("源文件副本保存失败（不阻断主流程）: %s", e)


def _record_parse_meta(conn, doc_id: int, meta: dict) -> None:
    """把解析诊断写进 documents.pipeline_detail.parse_meta 留痕。

    2026-09-21 新增：解析链路引入 OCR 后，"这一份到底是怎么解析出来的"必须可事后查证 ——
    kind（text/pdf/image/office）、ok、reason（失败原因）、
    ocr（可用性/页数/补充字数/耗时/未用原因）。
    排查"这份扫描件为什么没内容"、以及核对 OCR 是否按逐页判据生效，都靠它。
    """
    if not meta:
        return
    try:
        cur_d = json.loads(conn.execute(
            "SELECT pipeline_detail FROM documents WHERE id=?", (doc_id,)).fetchone()[0] or "{}")
    except Exception:
        cur_d = {}
    cur_d["parse_meta"] = {
        "kind": meta.get("kind", ""),
        "ok": bool(meta.get("ok")),
        "reason": meta.get("reason", ""),
        "ocr": meta.get("ocr") or {},
    }
    conn.execute("UPDATE documents SET pipeline_detail=? WHERE id=?",
                 (json.dumps(cur_d, ensure_ascii=False), doc_id))


def _generate_hyde_questions(content: str, section: str = "") -> list:
    """P2-1 Reverse HyDE：为 chunk 生成假设问题（用户可能怎么问这段话）→ 查询时问题对问题匹配。

    规则启发式（零外部依赖，确定性）：
    - 提取核心术语（SysML 关键字/领域词/章节词）
    - 组装 2-3 种问法（是什么/怎么做/定义是）
    索引期开销低，查询期无 LLM 调用（对齐 Anyscale Reverse HyDE 的索引侧方案）。
    v2：长度门槛 20→10，术语表扩充（MBSE 领域），section 参与度提高（无术语时用 section+首句兜底）。
    """
    if not content or len(content) < 10:
        return []
    text = content[:120]
    questions = []
    terms = []
    # SysML 关键字 + MBSE 领域词（v2 扩充）
    for kw in ("part def", "requirement", "package", "attribute", "连接", "约束", "需求",
               "部件", "功能", "导入", "端口", "状态", "动作", "SysML", "语法",
               "V波段", "宽带", "转发器", "载荷", "热管理", "温度", "设计", "规范", "错误", "修正",
               "接口", "系统", "验证", "模型", "活动", "场景", "验收", "指标", "参数", "性能",
               "可靠性", "安全性", "架构", "权衡", "基线", "配置项", "追溯", "覆盖率",
               "测试用例", "仿真", "试验", "质量", "成本", "风险", "标准", "需求规格",
               "变体", "variant", "上下文", "用例", "活动图", "状态机", "序", "模块"):
        if kw.lower() in content.lower() and kw not in terms:
            terms.append(kw)
        if len(terms) >= 3:
            break
    if section:
        terms.insert(0, _clean_section(section))
    if terms:
        questions.append(f"什么是{terms[0]}？")
        if len(terms) > 1:
            questions.append(f"{terms[0]}和{terms[1]}有什么关系？")
        questions.append(f"{terms[0]}怎么使用？")
    # 无术语兜底：直接问内容首句（v2：优先取首个完整句，而非裸截断）
    if not questions:
        m = re.search(r"^(.{8,60}?[。！？；])", text)
        questions.append((m.group(1) if m else text[:40]) + "？")
    return questions[:3]


def _clean_section(section: str) -> str:
    """清洗 section 再用作假设问题的主语（2026-10-10 实测修复）。

    ★ **实测发现的真缺陷**：原实现直接 `section.strip()[:30]` 塞进问句，
      而 `section` 来自 markdown 标题行，**带原始标记**，导致真库里出现：
        - `什么是## 附录 C：标准库可导入包清单（95 个）？`（**1261 种**带 `##`/`#`）
        - `什么是0..* +elementId : String{id} +？`（把 KerML 基数语法当术语）
        - `什么是1.2.1.2.3 子系统架构设计？`（编号被截断成 `1.2.1.2.3`）
      ⇒ 16436 条 hyde 问题**重复率 60.4%**、语义大量失真。
    ⇒ 这里剥 markdown 标记、去纯符号/编号、限长。
    """
    s = str(section or "").strip()
    if not s:
        return ""
    # ① 剥 markdown 标记（# / ** / ` / >）
    #    ⚠️ **不要把 `*` 放进全局剥离集**：实测 `0..*` 是 KerML 基数语法
    #    （合法术语），全局剥 `*` 会变成 `0..`，反而破坏了有意义的术语。
    #    粗体 `**Systems**` 用成对替换单独处理。
    s = re.sub(r"^[#>\s]+", "", s)
    s = re.sub(r"[#`>]+", "", s)
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", s)
    # ② 剥编号前缀（"1.2.1 子系统架构" → "子系统架构"），但保留 "0..*" 这类有意义的
    s = re.sub(r"^\d+(?:\.\d+)*\.?\s+(?=\D)", "", s)
    s = re.sub(r"^\d+(?:\.\d+)*\.?$", "", s)          # 纯编号（如 "1.2.1"）→ 空
    # ③ 去首尾空白与残留标点。
    #   ⚠️ strip 时**不能**带上 `*`：`0..*` 是 KerML 基数语法（0..* 合法），
    #   实测带上 `*` 会把它削成 `0..`（反而破坏了原本有意义的术语）。
    #   同理不剥 `{}`——`String{id}` 的属性限定是有信息量的。
    s = s.strip(" 　:：;；,，、-—_#")
    if not s:
        return ""
    # ④ 长度限 30（与历史一致）
    return s[:30]


def chunking_params(filename: str = "") -> dict:
    """读取 chunking 配置并解析出本文件的切片参数（按扩展名分派 size）。

    返回 {size, overlap, min_chunk, sentence_overlap, table_max_rows,
          code_block_chunk, title_enriched}
    """
    try:
        from core import config
        ck = config.get("chunking") or {}
    except Exception:
        ck = {}
    ext = os.path.splitext(filename or "")[1].lower() if filename else ""
    size_by_type = ck.get("size_by_type") or {}
    size = size_by_type.get(ext) or ck.get("default_size") or 600
    return {
        "size": int(size),
        "overlap": int(ck.get("overlap") or max(int(size) // 7, 60)),
        "min_chunk": int(ck.get("min_chunk") or 50),
        "sentence_overlap": bool(ck.get("sentence_overlap", True)),
        "table_max_rows": int(ck.get("table_max_rows") or 15),
        "code_block_chunk": bool(ck.get("code_block_chunk", True)),
        "title_enriched": bool(ck.get("title_enriched", True)),
    }


def _gen_llm_summary(text: str, filename: str, max_chars: int = 4000) -> str:
    """LLM 真摘要（2026-09-29 痛点2）：原 preview「摘要」= 前 2 块截断 260 字，只是开头原文。

    策略：短文（清洗后 ≤ max_chars）单遍生成；长文 map-reduce（均匀采样 ≤4 段 → 各段摘要 → 合并）。
    force_mock / 文本过短 / 无 provider / 任何异常 → 返回 ''（documents.summary 保持空，
    preview 端点自动回退「前2块截断」旧行为）——摘要失败绝不阻断入库主流程。
    """
    try:
        from core import config as _cfg
        from llm import llm_client
        from core.test_mode import force_mock_active as _fm
        if _fm():
            return ""
        clean = re.sub(r"```.*?```", " ", text or "", flags=re.S)
        clean = re.sub(r"\s+", " ", clean).strip()
        if len(clean) < 40:
            return ""
        _SYS = ("你是文档摘要助手：只输出一段不超过150字的中文摘要，概括文档的核心内容、"
                "方法或结论；不要照抄开头原文，不要输出任何前后缀说明。")

        def _ask(user_content: str) -> str:
            resp = llm_client.chat(
                [{"role": "system", "content": _SYS},
                 {"role": "user", "content": user_content}],
                _intent="doc_summary")
            return (resp["choices"][0]["message"]["content"] or "").strip()

        if len(clean) <= max_chars:
            return _ask(f"文件名：{filename}\n正文：\n{clean}")[:600]
        # 长文 map-reduce：均匀采样 ≤4 段（各 ≤900 字，头中尾覆盖）→ 各段摘要 → 合并终摘要
        n_parts = 4
        step = max(1, len(clean) // n_parts)
        parts = [clean[i:i + 900] for i in range(0, len(clean), step)][:n_parts]
        mini = []
        for idx, p in enumerate(parts, 1):
            try:
                s = _ask(f"以下是文档《{filename}》第 {idx}/{len(parts)} 段，用一句话概括该段要点：\n{p}")
                if s:
                    mini.append(s)
            except Exception:
                continue
        if not mini:
            return ""
        return _ask("以下是对同一份文档各段的摘要，请合并为一段不超过150字的整篇摘要：\n"
                    + "\n".join(f"{i}. {s}" for i, s in enumerate(mini, 1)))[:600]
    except Exception as e:
        logger.warning("LLM 摘要生成失败（summary 留空，preview 回退旧行为）: %s", e)
        return ""


def ingest_document(conn, filename: str, file_type: str, content: bytes,
                    uploaded_by: str = "未登录", metadata: dict | None = None,
                    doc_id: int | None = None, branch: str = "global") -> dict:
    """上传文档 → 状态机入库：解析 → 结构感知分块 → 向量化 → document_chunks + 元数据。

    metadata（KB-P0）：{title, author, version, tags, source, extra}
    doc_id：重试复用——传入时 UPDATE 原文档（不新建），清空旧 chunks 由调用方负责
    branch：全局资产——文档从分支体系抽离（默认 'global'，不随分支变化；实体/关系仍按分支）
    管道阶段明细：documents.pipeline_detail = {parse,chunk,embed,insert} 各阶段 done/failed
                 + parse_meta（2026-09-21：kind/ok/reason/ocr —— 解析诊断留痕，含 OCR 参与情况）
    返回 {doc_id, parse_status, chunk_count, error?, pipeline, parse_meta?}

    失败原因可操作性（2026-09-21）：error_msg 不再是固定的"无法从该格式提取文本"，
    而是 extract_text_ex 给出的具体原因（扫描件无文本层 / 图片需 OCR / 文件损坏加密 / 依赖未装），
    由前端 20-docs.js 直接展示（该字段经 /api/documents 列表下发）。
    """
    try:
        # 1) 登记文档（parsing 状态）——新建或复用
        if doc_id is None:
            cur = conn.execute(
                "INSERT INTO documents (filename, file_type, file_size, parse_status, uploaded_by, branch, pipeline_detail) "
                "VALUES (?,?,?, 'parsing', ?, ?, '{}')",
                (filename, file_type, len(content), uploaded_by, branch))
            doc_id = cur.lastrowid
        else:
            conn.execute(
                "UPDATE documents SET parse_status='parsing', chunk_count=0, error_msg='', pipeline_detail='{}' "
                "WHERE id=?", (doc_id,))

        # ── P2（2026-10-04）阶段耗时留痕 ──────────────────────────────────────
        # 由来（实测）：排查"大文件入库慢在哪"时 pipeline_detail 只有 done|failed、
        # **没有任何耗时** ⇒ 只能靠 cProfile 逐函数 cumtime 反推（本次花了 3 轮
        # 才定位到真因是"写事务跨越 LLM 调用"）。加了耗时后直接可查。
        # 口径：每个阶段记 {ms, status}；在写 pipeline_detail 时一并落库。
        _timing = {}
        _t0_all = _time_mod.time()

        def _stage(stage: str, status: str, error: str = ""):
            """记录单个管道阶段的状态 + 耗时（ms）。

            结算规则：进入某阶段时结算**上一段**（上一阶段到此刻的耗时）；
            异常路径（status=failed）立即结算当前段并保留 error 便于定位。
            """
            import json as _j
            now = _time_mod.time()
            prev = getattr(_stage, "_cur", None)
            if prev and prev[0] != stage:
                pname, pstart = prev
                _timing.setdefault(pname, {})["ms"] = int((now - pstart) * 1000)
            try:
                cur_d = _j.loads(conn.execute(
                    "SELECT pipeline_detail FROM documents WHERE id=?", (doc_id,)).fetchone()[0] or "{}")
            except Exception:
                cur_d = {}
            rec = _timing.setdefault(stage, {})
            rec["status"] = status
            if error:
                rec["error"] = error[:200]
            cur_d[stage] = status
            conn.execute(
                "UPDATE documents SET pipeline_detail=?, error_msg=? WHERE id=?",
                (_j.dumps(cur_d, ensure_ascii=False), error or conn.execute(
                    "SELECT error_msg FROM documents WHERE id=?", (doc_id,)).fetchone()[0] or "", doc_id))
            _stage._cur = (stage, now)

        _stage._cur = None

        # 1.2) 内容指纹（2026-11-10 上传去重的前提）
        #   为什么放在"保存源副本"之前：指纹是**入库这条路上唯一一次能拿到原始字节**
        #   的机会（异步路径的 worker 只读副本，读回来的字节可能已被换行翻译过）。
        #   失败不阻断（贴纸式信息，不是门禁）。
        try:
            from .dedup import stamp_content_hash as _stamp
            _stamp(conn, doc_id, content)
        except Exception:
            pass

        # 1.3) 保存源文件副本（源文件预览 + 失败重试）
        _save_source_copy(doc_id, filename, content)

        # 1.5) 元数据落库（KB-P0）——标题自动提取（用户未填时用文档自身标题）
        md = metadata or {}
        # 2026-09-21：改用 extract_text_ex —— 除文本外还要拿到诊断信息
        #（失败原因 / OCR 是否参与 / 扫描件判别），用于落库状态与可操作提示。
        # ── P1-3（2026-10-04）断点续跑 ──
        # `state` 承载"上次已识别的 OCR 页"，让分段 OCR 超预算后能**从断点继续**，
        # 而不是重复 OCR 前 N 页（实测OCR 1.4~4.7 s/页，重复 50 页 = 白等 1~4 分钟）。
        _state = {}
        if doc_id is not None:
            try:
                from core import config as _cfgp
                if _cfgp.as_bool("extract", "ocr_resume_enabled", True):
                    _prev = conn.execute(
                        "SELECT ocr_progress FROM documents WHERE id=?", (doc_id,)).fetchone()
                    if _prev and _prev[0]:
                        _pj = json.loads(_prev[0] or "{}")
                        if _pj.get("resume"):
                            _state["ocr_resume"] = {int(k): v for k, v in _pj["resume"].items()}
            except Exception as e:
                logger.warning("OCR 断点读取失败（按无断点处理）: %s", e)
        text0, parse_meta = extract_text_ex(filename, content, state=_state)
        # OCR 全跑完 ⇒ 清空断点（否则下次会拿过期文本重复并入正文）
        try:
            from core import config as _cfgp
            if doc_id is not None and _cfgp.as_bool("extract", "ocr_resume_enabled", True):
                _ocr_info = (parse_meta or {}).get("ocr") or {}
                if _ocr_info and not _ocr_info.get("pages_pending"):
                    conn.execute("UPDATE documents SET ocr_progress='' WHERE id=?", (doc_id,))
                elif _state.get("ocr_resume"):
                    conn.execute(
                        "UPDATE documents SET ocr_progress=? WHERE id=?",
                        (json.dumps({"resume": _state["ocr_resume"],
                                     "total": _state.get("ocr_resume_total")}, ensure_ascii=False),
                         doc_id))
        except Exception as e:
            logger.warning("OCR 断点写入失败（不阻断）: %s", e)
        detected_title = md.get("title", "").strip()
        if not detected_title:
            detected_title = extract_doc_title(filename, text0)
        conn.execute(
            "INSERT INTO doc_metadata (document_id, title, author, version, tags, source, extra) "
            "VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(document_id) DO UPDATE SET title=excluded.title, author=excluded.author, "
            "version=excluded.version, tags=excluded.tags, extra=excluded.extra",
            (doc_id, detected_title, md.get("author", ""),
             md.get("version", "v1.0"),
             json.dumps(md.get("tags", []), ensure_ascii=False),
             md.get("source", "upload"),
             json.dumps(md.get("extra", {}), ensure_ascii=False)))

        # 2) 解析文本（阶段：parse）
        text = text0
        if not text.strip():
            # 2026-09-21 修复：原提示固定为"无法从该格式提取文本（支持 txt/md/pdf/docx/csv/json）"，
            # 对"扫描版 PDF / 图片"毫无指导意义（用户既不知道为什么，也不知道该怎么办）。
            # 现直接用 extract_text_ex 的 reason，说清是什么挡住了：
            # 扫描件无文本层？图片需 OCR？文件损坏/加密？依赖未安装？
            reason = (parse_meta.get("reason") or "").strip() or \
                "无法从该格式提取文本（支持文本类 / Word / PDF / Excel / PPT / 图片）"
            _record_parse_meta(conn, doc_id, parse_meta)
            _stage("parse", "failed", reason)
            conn.execute("UPDATE documents SET parse_status='failed', chunk_count=0 WHERE id=?", (doc_id,))
            conn.commit()
            return {"doc_id": doc_id, "parse_status": "failed", "chunk_count": 0,
                    "error": reason, "pipeline": "parse", "parse_meta": parse_meta}
        _record_parse_meta(conn, doc_id, parse_meta)
        _stage("parse", "done")

        # 2026-09-29：documents.quality_score 的首个写入方——OCR 识别均分（含"低质放行"文档，
        # 前端/详情面板据此可见真实质量；此前该列全库无写入方）
        _q = ((parse_meta.get("ocr") or {}).get("quality") or {})
        if _q.get("avg_score") is not None:
            try:
                conn.execute("UPDATE documents SET quality_score=? WHERE id=?",
                             (float(_q["avg_score"]), doc_id))
            except Exception:
                pass

        # 3) 结构感知分块（v2：config 参数 + 表格/代码块分派 + title-enriched，阶段：chunk）
        # 2026-09-29 痛点1：图片 OCR 文本短且无句末标点，min_chunk 必须在分块源头放宽——
        # chunk_text 内部也做碎片过滤（<min_chunk 丢），只放宽下游去重不够（实测 35 字仍被丢光）。
        _is_image_doc = (parse_meta.get("kind") == "image")
        ck = chunking_params(filename)
        if _is_image_doc:
            ck = dict(ck, min_chunk=8)
        structured = chunk_text_structured(
            text, size=ck["size"], overlap=ck["overlap"], min_chunk=ck["min_chunk"],
            sentence_overlap=ck["sentence_overlap"], table_max_rows=ck["table_max_rows"],
            code_block_chunk=ck["code_block_chunk"], doc_title=detected_title or filename)
        # ── RAGFlow 可选切片（L3 路线，2026-10-10）──────────────────────────
        # 只替换「切片」这一段；检索/图谱/四项治理均不受影响。
        # ★ 默认 ragflow_enabled=false ⇒ 下面立刻返回 None，**行为与改动前逐字相同**。
        # ★ 失败也返回 None ⇒ 自动回落本地，**入库主链路不会被可选依赖拖垮**。
        # ⚠️ 只对**有文本层**的文档走 RAGFlow：图片/OCR 已在本地做了阈值放宽
        #    （min_chunk=8）与兜底单块包装，交给 RAGFlow 会丢这两个行为。
        try:
            from core import config as _rf_cfg      # 本函数作用域内无 config，需局部导入
            from knowledge_pipeline.ragflow_adapter import ingest_with_ragflow
            if _rf_cfg.as_bool("rag", "ragflow_enabled", False) and not _is_image_doc:
                _rf = ingest_with_ragflow(
                    conn, filename, file_type, content, doc_id=doc_id,
                    size=ck["size"], overlap=ck["overlap"])
                if _rf:
                    structured = _rf
        except Exception as e:      # 双保险：适配层内部已兜一层，这里再兜一层
            logger.warning("ragflow 切片失败，回落本地: %s", e)
        # P0-3 数据卫生：按 content hash 去重 + 长度阈值（防重复拼接文档污染向量库，如 113/116）
        # 长度阈值与 chunk_text 一致：<min_chunk 且非完整句才丢弃（完整句豁免，防误杀短文本文档）
        # 2026-09-29 痛点1：图片文档 _is_image_doc 已在分块源头把 ck.min_chunk 放宽为 8；
        # 此处豁免"完整句"判断（OCR 无标点是常态），任何 ≥8 字片段都保留。
        _min_keep = 8 if _is_image_doc else ck["min_chunk"]
        _seen_hashes = set()
        _deduped = []
        for sc in structured:
            c = sc["content"]
            c_len = len(c.strip())
            if c_len < _min_keep and not (_is_image_doc or (c_len >= 10 and _is_complete_sentence(c))):
                continue
            import hashlib
            h = hashlib.md5(c.encode("utf-8")).hexdigest()
            if h in _seen_hashes:
                continue
            _seen_hashes.add(h)
            _deduped.append(sc)
        structured = _deduped
        # 兜底（2026-09-29 痛点1）：OCR 有文本但全部片段被规则丢弃（如极短识别结果 <8 字）
        # → 整图包装成单块：前缀标注来源，可检索可溯源，绝不让"OCR 识别成功"伪装成"文本为空"。
        if not structured and _is_image_doc and text.strip():
            structured = [{
                "content": f"【图片OCR】{filename}\n{text.strip()}",
                "section": "图片OCR",
                "embed_text": f"{detected_title or filename} 图片OCR {text.strip()}",
                "bm25_text": f"{filename} 图片OCR {text.strip()}",
            }]
        # ★ H-2（2026-10-15 米爸验证附件链路时复现 3 次）：**超短但非空**的纯文本文档
        #   （如几行清单）被上方长度阈值全滤掉 ⇒ chunks 空 ⇒ 报"文本为空"——
        #   文案误导（实际是"内容过短被过滤"），且这类文档彻底进不了知识库。
        #   兜底与图片 OCR 同构：原文非空 ⇒ 整篇包成单块入库（前缀标注"短文档"），
        #   可检索可溯源；**只有原文真空**才走 failed。
        #   ⚠️ 不放宽阈值本身（数据卫生不变：长文档的碎片仍照滤），
        #      只在"全军覆没"时保底整篇一块 —— 与 2026-09-29 痛点1 的兜底思路一致。
        if not structured and not _is_image_doc and text.strip():
            structured = [{
                "content": f"【短文档】{filename}\n{text.strip()}",
                "section": "全文",
                "embed_text": f"{detected_title or filename} {text.strip()}",
                "bm25_text": f"{filename} {text.strip()}",
            }]
        chunks = [c["content"] for c in structured]
        if not chunks:
            _stage("chunk", "failed", "内容为空或过短，被分块规则过滤")
            conn.execute("UPDATE documents SET parse_status='failed' WHERE id=?", (doc_id,))
            conn.commit()
            return {"doc_id": doc_id, "parse_status": "failed", "chunk_count": 0,
                    "error": "内容为空或过短，被分块规则过滤",
                    "pipeline": "chunk"}
        _stage("chunk", "done")

        # 4) 向量化（v2：Title-Enriched——embed_text = 标题+section+content，检索侧有章节上下文；
        #    记录实际使用的版本：真 embedding API 或 bigram 降级，阶段：embed）
        embedder = Embedder(conn)
        if ck["title_enriched"]:
            embed_texts = [sc.get("embed_text") or sc["content"] for sc in structured]
        else:
            embed_texts = chunks
        # ── P0-2（2026-10-04）：配额耗尽且策略=block ⇒ **失败**而不是静默降级 ──
        # 事故背景：403 `Free quota exhausted` 被 except 吞掉 → 810 chunk 用词面向量
        # 写入库、界面报"成功"、检索被污染且**无任何指标异常**。
        # 降级向量会永久留在库里、事后无法区分 ⇒ 宁可失败重来。
        try:
            vectors, embed_version = embedder.embed_with_version(embed_texts)
        except EmbedQuotaExceeded as _qe:
            _msg = str(_qe)
            _stage("embed", "failed", _msg[:200])
            conn.execute("UPDATE documents SET parse_status='failed', error_msg=? WHERE id=?",
                         (_msg[:300], doc_id))
            conn.commit()
            # P2：失败路径也要留耗时（"失败得多快"是排查配额/限流问题的关键信息）
            _cur0 = getattr(_stage, "_cur", None)
            if _cur0:
                _timing.setdefault(_cur0[0], {})["ms"] = int((_time_mod.time() - _cur0[1]) * 1000)
            _timing["total_ms"] = int((_time_mod.time() - _t0_all) * 1000)
            try:
                import json as _j3
                _pd0 = _j3.loads(conn.execute(
                    "SELECT pipeline_detail FROM documents WHERE id=?", (doc_id,)).fetchone()[0] or "{}")
                _pd0["timing"] = _timing
                conn.execute("UPDATE documents SET pipeline_detail=? WHERE id=?",
                             (_j3.dumps(_pd0, ensure_ascii=False), doc_id))
                conn.commit()
            except Exception:
                pass
            return {"doc_id": doc_id, "parse_status": "failed", "chunk_count": 0,
                    "error": _msg, "pipeline": "embed", "embed_blocked": True,
                    "timing": dict(_timing)}
        # HyDE 在真向量模式下**也要调 embedding** —— 这里同样可能撞配额耗尽。
        # 注意：此处原有的 `except Exception: _hyde_vecs = [None]*len(...)`
        # 是**正确的降级**（HyDE 只是检索增强，缺失不应阻断入库），
        # 所以只把 EmbedQuotaExceeded 往上抛（但主向量已成功，所以这里不会触发）。
        _stage("embed", "done")

        # P0-2 域打标：按文件名/内容自动分类（高置信直接写库，低置信进 review 队列）
        from core.domain.glossary import infer_domain, log_domain_review
        domain, domain_conf = infer_domain(filename=filename, content=text0, return_score=True)
        if domain_conf < 0.9:
            log_domain_review(conn, doc_id, filename, domain, domain_conf, "入库自动分类置信度不足")
        conn.execute(
            "UPDATE documents SET domain=?, domain_confidence=? WHERE id=?",
            (domain, domain_conf, doc_id))

        # P2-1 Reverse HyDE：为每个 chunk 生成假设问题（v2 放宽门槛 + 扩充术语表）
        # 真向量模式下同步向量化问题 → hyde_embedding（检索侧问题对问题同版本余弦）
        _hyde_questions = []
        _hyde_vecs = []
        for sc in structured:
            qs = _generate_hyde_questions(sc["content"], sc.get("section", ""))
            # ── L1（2026-10-10）标题路径增强：仅在**含 markdown 标题**时接管─
            # ★ 默认 ingest.hyde_heading_enabled=False ⇒ enhanced 返回 None
            #   ⇒ 与改动前逐字相同（零漂移）。
            # ★ 生成不出增强版时回落到模板版 ⇒ **永不劣化**。
            try:
                from knowledge_pipeline.chunking_deepdoc import enhanced_hyde_questions
                _qs2 = enhanced_hyde_questions(sc["content"], sc.get("section", ""))
                if _qs2:
                    qs = _qs2
            except Exception:
                pass
            _hyde_questions.append(qs)
            _hyde_vecs.append(None)
        # ── P1-2（2026-10-04）入库侧成本闸：HyDE 向量化让 embedding 调用**翻倍** ──
        # 为什么要加这个开关（实测结论，与原排序文档的判断相反）：
        #   ① 成本：主向量 N 条 + HyDE N 条 = 2N 次向量化（分批 8 ⇒ 批数也×2）。
        #      270 块文档 = 33 + 33 批。
        #   ② **收益不可忽略**（这是关键）：实测 HyDE 开关切换后，
        #      8 条真实查询里**6 条排序不同、合计 44 处排名变动**
        #      （含"仅开/仅关各有独占命中"的情况，如仅开召回 800/202、
        #       仅关召回 812/57）。
        #      ⇒ **关掉 HyDE 是净损失**，不能为了省成本直接关。
        #   ③ 所以正确做法不是"关"，而是"**可关**"：给成本控制留一个旋钮，
        #      默认仍开；谁遇到 embedding 额度压力时可以按需降级，
        #      且**降级是显式的**（写入 pipeline_detail，不静默）。
        # ⚠️ 曾踩过的坑（务必别重复）：测这个开关时改的是
        #   `config.DEFAULT_CONFIG["rag"][...]`，而 `config.get()` 读的是
        #   **模块级 `_CONFIG`**（core/config.py:1209）⇒ 开关压根没切换，
        #   却据此得出"HyDE 零影响"的**错误结论**。
        #   正解：改 `_CONFIG`，并 `assert get(...) is 期望值` 验证读到。
        _hyde_cap = 0
        try:
            from core import config as _cfg
            if not bool(_cfg.get("rag", "hyde_enabled", True)):
                _hyde_cap = 0# 检索侧已关⇒ 入库侧不再白花这份 embedding
            else:
                _hyde_cap = int(_cfg.get("rag", "hyde_embed_max_chunks", 0) or 0)
        except Exception:
            _hyde_cap = 0
        _hyde_idx = list(range(len(_hyde_questions)))
        if _hyde_cap > 0:
            _hyde_idx = _hyde_idx[:_hyde_cap]
        if embed_version != "bigram-tf" and _hyde_idx and any(
                _hyde_questions[i] for i in _hyde_idx):
            try:
                # 2026-09-19 修复：原传 batch_size=0（不分批、一次全发）—— 对大文档必然失败：
                # hyde 条数 = chunk 数（数百上千），远超服务端单批上限。
                # 实测 text-embedding-v3 单批 >10 报 400 InvalidParameter（batch size is invalid,
                # it should not be larger than 10），失败后静默降级为 4096 维 bigram 向量，
                # 与主 embedding 的 1024 维不可比 → 污染 hyde_embedding（同表两个维度）。
                # 这里与主向量路径保持一致，分批 8 条（<10 上限）。
                # ★ 2026-12-01（OCR high）：请求列表必须只含**有问题的**索引。
                # 原实现把空问题也拼成 "" 发出去（hyde_vecs 与 _hyde_idx 全体对齐），
                # 而赋值循环 `next(_it) if _hyde_questions[i] else None` 对空问题
                # **不推进**迭代器 ⇒ 后续有问题的块拿到的是别的块的向量（错位污染）。
                _q_idx = [i for i in _hyde_idx if _hyde_questions[i]]
                hyde_vecs, _ = embedder.embed_with_version(
                    ["；".join(_hyde_questions[i]) for i in _q_idx], batch_size=8)
                _it = iter(hyde_vecs)
                for i in _q_idx:
                    _hyde_vecs[i] = next(_it)
            except Exception:
                for i in _hyde_idx:
                    _hyde_vecs[i] = None

        # 5) 落库 chunks（含 section / bm25_text / domain / hyde，阶段：insert）
        # P2-1 落库前向量归一化为单位向量（幂等，检索矩阵加载时免重复 sqrt）
        from adapters.vector_index import normalize_vector
        for i, (sc, vec) in enumerate(zip(structured, vectors)):
            conn.execute(
                "INSERT INTO document_chunks (document_id, chunk_index, content, embedding, embed_version, source_doc, section, bm25_text, branch, domain, hyde_questions, hyde_embedding) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (doc_id, i, sc["content"], json.dumps(normalize_vector(vec), ensure_ascii=False),
                 embed_version, filename, sc.get("section", ""), sc.get("bm25_text", ""), branch,
                 domain, json.dumps(_hyde_questions[i], ensure_ascii=False),
                 json.dumps(normalize_vector(_hyde_vecs[i]), ensure_ascii=False) if _hyde_vecs[i] else "[]"))
        # ⚠️ 2026-10-04（P0-1）：此处原有的 `ChunkVectorIndex.invalidate()` 已**下移**到
        #   落库 commit **之后** —— 它是一次写操作，放在长事务里会与"下次检索重建
        #   向量索引"抢写锁。下方"先 commit 再放锁"段落里有且只有一次 invalidate。
        _stage("insert", "done")

        # 6) 完成状态
        # 2026-09-10 米爸澄清：入库（committed）= 内容已进图库，必须人工切换。
        # 解析完成只到 stored（向量就绪/待入库），且不覆盖已 committed/archived/deprecated 的文档。
        conn.execute(
            "UPDATE documents SET parse_status='completed', chunk_count=?, "
            "lifecycle_status=CASE WHEN lifecycle_status IN ('uploaded','processing') "
            "THEN 'stored' ELSE lifecycle_status END WHERE id=?",
            (len(chunks), doc_id))

        # ── P0-1（2026-10-04 实测修正）：**先 commit，再调 LLM** ──
        # 为什么：cProfile 实测（143KB / 270 块 / 合计 177.1s）显示
        #   分块 0.005s + 写库 0.010s + embedding 0.6s，而 `_gen_llm_summary` 占 175.9s；
        #   其中 161s 花在 `_record_usage` 的 `sqlite3.execute` 上—— **全在等写锁**。
        # 机制：270 行 INSERT 之后没有 commit，事务一路跨到 LLM 摘要结束
        #      （叠加 `db_session` 的"请求结束才 commit"）⇒ 整个入库是**一个跨越
        #      全部 LLM 调用的写事务** ⇒ 全库所有写者被堵到 busy_timeout（30s），
        #      作业进度上报 / 租约心跳 / token 记账全被堵（这也是前端进度"卡住"的原因）。
        # ⇒ 落库完成即提交，把 LLM 摘要挪到**锁外**。
        #   语义不变：此前也不在同一事务里保证（摘要失败会整段 except 回滚，
        #   但chunks 已经插入成功过），改成显式提交后语义更正确 ——
        #   **摘要失败不再连带回滚已落库的 chunks**（这本来就是想要的：
        #   `_gen_llm_summary` 内部已try/except 保证失败返回 ''）。
        conn.commit()
        try:
            from adapters.vector_index import ChunkVectorIndex
            ChunkVectorIndex.invalidate()   # 放锁后再标脏，避免与检索重建抢写锁
        except Exception as e:
            logger.warning("向量索引失效标记失败（不阻断）: %s", e)

        # ── 8) 事件驱动（2026-11-01）：发一条"文档入库完成"事件 ──
        # ⚠️ **必须在 commit 之后**：此刻 chunks 已落库（"入库完成"为真），
        #    且已放锁（事件处理不与入库抢写锁 —— 与上面"先 commit 再调 LLM"同源纪律）。
        # ⚠️ **永不阻断入库**：emit 内部已 try/except，失败只留日志。
        #    事件是旁路，入库成功才是主流程。
        #    幂等：同一 doc_id 重复调用只产生一条 Trigger（不重复建工单）。
        try:
            from core.events.sources_docs import emit_document_stored
            _ev = emit_document_stored(
                conn, doc_id=doc_id, filename=filename,
                chunk_count=len(chunks), entity_count=0,
                file_type=str(file_type or ""), actor="system", actor_type="system")
            if _ev.get("error"):
                logger.info("文档入库事件未发出（不阻断入库）: %s", str(_ev.get("error"))[:120])
        except Exception as _e:
            logger.warning("文档入库事件发送异常（不阻断入库）: %s", str(_e)[:160])

        # 7) LLM 真摘要（2026-09-29 痛点2）：写 documents.summary（旧文档列为空 → preview 回退旧行为）。
        #    生成失败/mock 留空且**不覆盖旧值**（重解析失败时保住已有摘要）；绝不因摘要丢掉入库成果。
        _summary = _gen_llm_summary(text, filename)
        if _summary:
            conn.execute("UPDATE documents SET summary=? WHERE id=?", (_summary, doc_id))
            conn.commit()
        # ── P2：阶段耗时收尾（落进 pipeline_detail.timing，并随返回值给出）──
        _cur = getattr(_stage, "_cur", None)
        if _cur:
            _timing.setdefault(_cur[0], {})["ms"] = int((_time_mod.time() - _cur[1]) * 1000)
        _timing["total_ms"] = int((_time_mod.time() - _t0_all) * 1000)
        try:
            import json as _j2
            _pd = _j2.loads(conn.execute(
                "SELECT pipeline_detail FROM documents WHERE id=?", (doc_id,)).fetchone()[0] or "{}")
            _pd["timing"] = _timing
            conn.execute("UPDATE documents SET pipeline_detail=? WHERE id=?",
                         (_j2.dumps(_pd, ensure_ascii=False), doc_id))
        except Exception as _e:
            logger.debug("阶段耗时写入失败（不阻断）: %s", _e)
        return {"doc_id": doc_id, "parse_status": "completed", "chunk_count": len(chunks),
                "embed_version": embed_version, "detected_title": detected_title,
                "parse_meta": parse_meta, "summary_generated": bool(_summary),
                "timing": dict(_timing),
                "pipeline": {"parse": "done", "chunk": "done", "embed": "done", "insert": "done"}}
    except Exception as e:
        try:
            if doc_id:
                conn.execute("UPDATE documents SET parse_status='failed', error_msg=? WHERE id=?",
                             (str(e)[:300], doc_id))

                conn.commit()
        except Exception as _we:
            # 内层异常**不能**再绑 `e`：Python 3 在 except 块结束时删除该名字，
            # 外层 `e` 会被一起抹掉 ⇒ 下面 `str(e)` 抛 UnboundLocalError，
            # 于是「入库失败」变成 500，parse_status 与 error_msg 反而写不进去。
            logger.warning("失败状态回写失败: %s", _we)
        return {"doc_id": doc_id, "parse_status": "failed", "chunk_count": 0, "error": str(e)[:200]}


def stage_upload_document(conn, filename: str, file_type: str, content: bytes,
                          uploaded_by: str = "未登录", metadata: dict | None = None,
                          branch: str = "global") -> dict:
    """【P0-C异步】上传轻量登记：建 documents 行 + 落源文件副本，**不跑管道**。

    为什么拆这一步：异步入库要求"提交即返回"。若在 HTTP 线程里跑完整管道
    （实测三份规范 ≈ 13.4 分钟），提交动作本身就要占13 分钟 —— 那不叫异步。
    ⇒ HTTP 侧只做两件极快的事（一次 INSERT + 一次文件落盘），
    管道交给 worker（`run_staged_ingest`）跑。

    为什么把字节落到 `data/uploads/` 再让 worker 读回，而不是把字节塞进
    `job_jobs.payload`：payload 是 JSON 文本列，大文件既撑爆它，又让"提交"变慢。
    且这样 worker 走的是与失败重试（`retry_document`）**完全相同的读回路径**。

    `parse_status` 用 `queued`（新增状态）：前端文档列表据此显示"排队中"，
    不再把"刚上传"误显示成"解析失败"。既有前端只判failed/completed（已复核
    static/js/mods/20-docs.js），新增状态不会让旧前端报错。
    """
    md = metadata or {}
    # 生命周期沿用既有语义：uploaded →解析完成后 stored（见 ingest_document 第 6 步）
    cur = conn.execute(
        "INSERT INTO documents (filename, file_type, file_size, parse_status, uploaded_by, "
        "branch, lifecycle_status, pipeline_detail) VALUES (?,?,?,'queued',?,?,'uploaded',?)",
        (filename, file_type, len(content or b""), uploaded_by, branch,
         json.dumps({"staged": "queued"}, ensure_ascii=False)))
    doc_id = int(cur.lastrowid)
    conn.commit()
    # 异步路径同样要记指纹（否则异步上传的文档永远不参与内容判重）
    try:
        from .dedup import stamp_content_hash as _stamp
        _stamp(conn, doc_id, content)
    except Exception:
        pass
    _save_source_copy(doc_id, filename, content)
    # 元数据先落一份：worker 跑管道时会用同一份 ON CONFLICT 更新，不会重复插入
    try:
        detected = (md.get("title") or "").strip() or extract_doc_title(
            filename, extract_text(filename, content) or "")
        conn.execute(
            "INSERT INTO doc_metadata (document_id, title, author, version, tags, source, extra) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(document_id) DO UPDATE SET "
            "title=excluded.title, author=excluded.author, version=excluded.version, "
            "tags=excluded.tags, extra=excluded.extra",
            (doc_id, detected, md.get("author", ""), md.get("version", "v1.0"),
             json.dumps(md.get("tags", []), ensure_ascii=False),
             md.get("source", "upload"), json.dumps(md.get("extra", {}), ensure_ascii=False)))
        conn.commit()
    except Exception as e:
        logger.warning("异步入库：元数据预登记失败（不阻断，管道内会补写）: %s", e)
    return {"doc_id": doc_id, "filename": filename, "size": len(content or b""),
            "parse_status": "queued", "staged": True}


def auto_extract_stage(conn, doc_id: int, query: str) -> dict:
    """「上传即抽取」阶段（同步/异步**共用**）。

    为什么要抽出来：`ingest_upload_document`（同步上传）与 `run_staged_ingest`
    （P0-C 异步入库）都必须执行这一步，若各写一份必然漂移 —— 而抽取结果直接决定
    治理中心有没有待办候选，漂移的后果是"异步上传的文档不进治理面板"。
    受 `settings.file_auto_extract_enabled` 开关控制（默认关闭）。
    返回 auto_meta（结构与既有前端渲染契约一致，勿改字段名）。
    """
    import json as _j
    try:
        _sw = {r["key"]: r["value"] for r in conn.execute(
            "SELECT key, value FROM settings").fetchall()}
        extract_enabled = (_sw.get("file_auto_extract_enabled") or "0") == "1"
        _row_pd = conn.execute(
            "SELECT pipeline_detail FROM documents WHERE id=?", (doc_id,)).fetchone()
        cur_d = _j.loads((_row_pd[0] if _row_pd else "") or "{}")
        if not extract_enabled:
            # 开关关闭：跳过自动抽取（管道抽取阶段标记 disabled，前端隐藏补抽入口）
            cur_d["extraction"] = "disabled"
            conn.execute("UPDATE documents SET pipeline_detail=? WHERE id=?",
                         (_j.dumps(cur_d, ensure_ascii=False), doc_id))
            conn.commit()
            return {"enabled": False, "reason": "文件管理实体抽取开关未开启"}
        from services.vector2graph import extract_candidates
        ext = extract_candidates(conn, (query or "")[:80], doc_id=doc_id, top_k=5)
        cur_d["extraction"] = "done"
        cur_d["extract_candidates"] = len(ext.get("candidates") or [])
        conn.execute("UPDATE documents SET pipeline_detail=? WHERE id=?",
                     (_j.dumps(cur_d, ensure_ascii=False), doc_id))
        conn.commit()
        return {
            "enabled": True,
            "extracted": len(ext.get("candidates") or []),
            "node_count": ext.get("node_count", 0),
            "edge_count": ext.get("edge_count", 0),
            "batch_id": ext.get("batch_id", ""),
            "rejected": ext.get("rejected", []),
            # 候选摘要（前端直接渲染，避免重复调用抽取）；关系候选带两端对象
            "candidates": [{
                "name": c.get("name", ""),
                "entity_type": c.get("entity_type", ""),
                "rel_type": c.get("rel_type", ""),
                "rel_source": c.get("rel_source", ""),
                "rel_target": c.get("rel_target", ""),
            } for c in (ext.get("candidates") or [])][:12],
        }
    except Exception as e:
        return {"extracted": 0, "error": str(e)[:120]}


def run_staged_ingest(conn, doc_id: int, metadata: dict | None = None) -> dict:
    """【P0-C 异步】worker 侧执行：从源文件副本把管道跑完（含上传即抽取）。

    与 `ingest_upload_document` 的差别**仅在"字节从哪来"**：同步路径是上传请求内存里的
    bytes，异步路径是副本文件。管道本体**不复制第二份实现** —— 直接复用
    `retry_document`（它已经是"从副本读回并重跑整条管道"的既有实现），
    再接同一个 `auto_extract_stage`，两条路径的行为差异被压到最小。
    """
    from .search import retry_document
    res = retry_document(conn, doc_id, metadata=metadata)
    if res.get("parse_status") == "failed":
        # 解析失败 → 抽取跳过（与同步路径一致，不降级）
        res["auto_extract"] = {}
        return res
    try:
        _title = ""
        _r = conn.execute("SELECT title FROM doc_metadata WHERE document_id=?",
                          (doc_id,)).fetchone()
        if _r:
            _title = _r[0] or ""
        if not _title:
            _d = conn.execute("SELECT filename FROM documents WHERE id=?",
                              (doc_id,)).fetchone()
            _title = (_d[0] if _d else "") or ""
        res["auto_extract"] = auto_extract_stage(conn, doc_id, _title)
    except Exception as e:
        res["auto_extract"] = {"extracted": 0, "error": str(e)[:120]}
    return res


def ingest_upload_document(conn, filename: str, file_type: str, content: bytes,
                           uploaded_by: str = "未登录", metadata: dict | None = None,
                           branch: str = "global") -> dict:
    """文档上传统一入口：ingest_document 全管道（解析→分块→向量化→落库）+ 上传即抽取。

    供「文件管理上传」（meta.py upload_document）与「AI 建模会话附件上传」
    （conversations.py upload_file）共用同一套逻辑，避免两处行为漂移：
    - 解析失败 → parse_status='failed'，自动抽取跳过（不降级）；
    - 自动抽取受 settings.file_auto_extract_enabled 开关控制（默认关闭），
      开启且候选来源为 SysML 时命中模型实体/关系候选（conf 0.9/0.85，dup_high）。
    返回 {doc_id, filename, size, parse_status, chunk_count, embed_version,
          detected_title, auto_extract, error?}
    """
    result = ingest_document(conn, filename, file_type, content,
                             uploaded_by=uploaded_by, metadata=metadata, branch=branch)
    doc_id = result.get("doc_id")
    auto_meta = {}
    if result.get("parse_status") == "failed":
        return {"doc_id": doc_id, "filename": filename, "size": len(content),
                "parse_status": "failed", "chunk_count": 0, "embed_version": "",
                "detected_title": "", "auto_extract": auto_meta,
                "error": result.get("error", ""),
                "parse_meta": result.get("parse_meta", {})}
    # ── P0-C（2026-10-04）统一出口：抽取段抽为 `auto_extract_stage`，与异步入库
    #    （run_staged_ingest）共用同一实现。若两处各写一份，"异步上传的文档不进
    #    治理面板待办"这种漂移只在真数据上才显形 —— 故此处**委托**而非复制。
    #    query 口径与搬迁前逐字一致：detected_title → filename → 空串。
    auto_meta = auto_extract_stage(
        conn, doc_id, result.get("detected_title") or filename or "")
    return {"doc_id": doc_id, "filename": filename, "size": len(content),
            "parse_status": result.get("parse_status"), "chunk_count": result.get("chunk_count", 0),
            "embed_version": result.get("embed_version", ""),
            "detected_title": result.get("detected_title", ""),
            "parse_meta": result.get("parse_meta", {}),
            "auto_extract": auto_meta}

