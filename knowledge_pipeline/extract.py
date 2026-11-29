"""文本抽取：按格式分派（txt/md 直读、pdf/pdfplumber、docx/python-docx、csv/json）。

**2026-09-21 修复（P0 + P1）—— 三个静默缺陷**：

1. **图片伪装成解析成功**：原实现对图片 `return "[图片文件：…需 OCR 能力…]"`（46 字符占位串），
   该串**非空** → 通过 `ingest.py` 的空值守卫 → 照常分块 + 向量化 →
   **垃圾 chunk 污染向量库**，且 `parse_status='completed'`，从数据上完全看不出问题。
   → 现改为：有 OCR 能力则真正识别；无能力则返回**空串**并给出可操作原因。

2. **扫描版 PDF 静默失败**：原 `_extract_pdf` 只抽 pdfplumber 文本层，且 `except → return ""`，
   把"库坏了 / 文件损坏 / 加密"与"扫描件"混为一谈。
   → 现改为：**异常留痕**（logger.warning + 原因写进 meta），扫描件走 OCR。

3. **无 OCR 能力**：新增 `_extract_pdf_ex` / `_extract_image_ex`，接入 `knowledge_pipeline.ocr`
   （离线 ONNX，模型内置、零网络下载）。

**逐页判据（实测得出，见 `tmp/ocr_probe/probe_compare.py`）**：
- OCR 约 1.4~4.7 s/页，文本层 0.01~0.06 s/页 → **慢 50~200 倍**，**绝不可无差别全量 OCR**；
- 文本层稀疏页（272~364 字）OCR 得 193%~239%（**捞到图内文字**，是 OCR 的独占价值）；
- 文本层充足页（1650~2632 字）OCR 仅 80%~100%（**反而丢信息**：多栏顺序 / 连字符 / 上标）。
→ 策略：**文本层优先，仅对稀疏页补 OCR**（阈值 `extract.ocr_min_chars_per_page`，默认 100）。

**2026-11-12 修复——PDF 水印字符层污染（doc 847 实证）**：
带水印的 PDF（星网受控类文档）文本层里混有**每页恒定的水印字符**——doc 847
实测：STSong-Light 20.4~26.3pt、每页 432 字符、字符集仅 14 个符号各重复 567 次。
原实现裸抽文本层 ⇒ 水印字符混入正文 ⇒ 163 个 chunk 全污染（每 chunk 仅 53~114
字符）⇒ 检索召回与 AI 引用全是乱码。→ `_pdf_text_layer` 按四合一判据
（A 异字体 / B 字号≥主体×1.5 / C 文档级高重复 / D 跨页出现）剔除水印字符层，
**宁漏勿误**；实测 4 份干净规范 0 字符误删，doc 847 删 33.5% 后正文条款完整。
开关与阈值：`extract.watermark_*`（见 core/config.py）。

**向后兼容**：`extract_text(filename, content) -> str` 签名与返回类型不变
（`ingest.py` / `search.py` / `tools/publish_release.py` 三处调用点无需改动）；
新增 `extract_text_ex(filename, content) -> (text, meta)` 供入库状态机读取诊断信息。
"""

import io
import logging
import os
import time
from collections import Counter, defaultdict

from . import ocr

logger = logging.getLogger(__name__)


def _cfg(key: str, default):
    """读 extract.* 配置（config 不可用时回退默认值）。"""
    try:
        from core import config
        return config.get("extract", key, default)
    except Exception:
        return default


def _ocr_meta(**over) -> dict:
    """构造 ocr 诊断块（入库侧把它写进 documents.pipeline_detail 留痕）。"""
    base = {
        "enabled": ocr.enabled(),
        "available": False,
        "pages_total": 0,
        "pages_ocr": 0,
        "chars_ocr": 0,
        "elapsed": 0.0,
        "note": "",
        "quality": None,      # {lines, avg_score, low_ratio} —— 仅在真正 OCR 后填
    }
    base.update(over)
    return base


def extract_text(filename: str, content) -> str:
    """按扩展名抽取纯文本；不支持格式返回空串（不抛错）。兼容 bytes 与 str 输入。

    支持：txt/md/csv/json/xml/yaml/log（文本）、docx/doc（段落+表格）、
    pdf（文本层 + 稀疏页 OCR）、xlsx/xls（表格转 Markdown）、pptx（文本）、
    图片（OCR 识别；无能力时返回空串而非占位串）。

    需要诊断信息（失败原因 / OCR 参与情况）时改用 `extract_text_ex`。
    """
    text, _meta = extract_text_ex(filename, content)
    return text


def extract_text_ex(filename: str, content, state: dict = None):
    """抽取纯文本 + 诊断元信息 → (text, meta)。

    meta 结构：
        {
          "ok": bool,          # 是否拿到可用文本（False 时 text 为空串）
          "kind": str,         # text | office | pdf | image | unknown
          "reason": str,       # ok=False 时可直接落到 documents.error_msg 的可操作原因
          "ocr": {             # OCR 参与明细（未参与时 pages_ocr=0，note 说明原因）
              "enabled", "available", "pages_total", "pages_ocr",
              "chars_ocr", "elapsed", "note"
          },
        }
    """
    if isinstance(content, str):
        content = content.encode("utf-8", errors="replace")
    ext = os.path.splitext(filename or "")[1].lower()

    if ext in (".txt", ".md", ".json", ".xml", ".yaml", ".yml", ".log"):
        return content.decode("utf-8", errors="replace"), {
            "ok": True, "kind": "text", "reason": "", "ocr": _ocr_meta()}
    if ext == ".csv":
        return _extract_csv_table(content), {
            "ok": True, "kind": "text", "reason": "", "ocr": _ocr_meta()}
    if ext in (".docx", ".doc"):
        return _wrap_office(_extract_docx(content), "office",
                            "Word 文档解析失败（文件可能损坏，或为不支持的旧版 .doc 二进制格式）")
    if ext == ".pdf":
        return _extract_pdf_ex(content, state=state)
    if ext in (".xlsx", ".xls"):
        return _wrap_office(_extract_xlsx(content), "office",
                            "Excel 解析失败（请确认文件为有效 xlsx/xls）")
    if ext in (".pptx", ".ppt"):
        return _wrap_office(_extract_pptx(content), "office",
                            "PPT 解析失败（请确认文件为有效 pptx）")
    if ext in ocr.IMAGE_EXTS:
        return _extract_image_ex(content, ext)

    return "", {
        "ok": False, "kind": "unknown",
        "reason": (f"不支持的文件类型 {ext or '(无扩展名)'}；支持文本类(txt/md/csv/json/xml/yaml/log)、"
                   f"Word(docx)、PDF、Excel(xlsx/xls)、PPT(pptx)、图片(png/jpg/webp/...)"),
        "ocr": _ocr_meta(),
    }


def _wrap_office(text: str, kind: str, fail_reason: str):
    """Office 抽取结果包装：空结果给出明确原因，而不是让上游只看到"空文本"。"""
    text = text or ""
    if text.strip():
        return text, {"ok": True, "kind": kind, "reason": "", "ocr": _ocr_meta()}
    return "", {"ok": False, "kind": kind, "reason": fail_reason, "ocr": _ocr_meta()}


# ── 图片：无 OCR 能力时返回空串（而非占位串），由 meta.reason 说明原因 ──

def _ocr_quality_gate(quality: dict) -> tuple:
    """★ OCR 结果质量门禁 → (是否可用, 人类可读原因)。

    为什么必须有：RapidOCR 对低质截图照样能"吐出"几百字，只是**全是错字**
    （实测 doc 811：均分 0.595、95.7% 行 <0.7，"宽体客机"→"更体客机"）。
    只看"有没有字"（`if text.strip()`）会让这些乱码以 `parse_status=completed`
    入库 → 进向量库 → **被检索召回**（实测 query「宽体客机 定义」命中该乱码 chunk）。
    这是"静默污染"的升级版：占位串没了，换成"看起来像正文的乱码"，更难发现。

    判据（双条件，实测基线见 `tmp/ocr_probe/bench_score_baseline.py`）：
      ① avg_score >= extract.ocr_min_avg_score（默认 0.70）
      ② low_ratio <= extract.ocr_max_low_score_ratio（默认 50%，即低置信行占比）
    正例（清晰中文图 / 扫描 PDF / 混合 PDF 图页）实测 0.870~0.936、低分行 0% —— 余量 0.17；
    反例（低质截图）0.595~0.675、低分行 51.9%~95.7% —— **两维同时被挡，冗余安全**。

    第三分支（2026-09-29 用户拍板）：**密集文本低质放行**——
    行数 >= extract.ocr_dense_min_lines（默认 30）且 avg >= extract.ocr_dense_min_avg（默认 0.65）
    → 放行并打"低质放行"标（note + ocr.degraded，质量分如实落 documents.quality_score）。
    动机：doc 819 密集界面截图 84 行、均分 0.696（差 0.004 被拒）——行数多本身就是
    "真实内容结构"的证据，纯图形/照片不会吐出几十行；真乱码（doc 811：0.595/95.7%）仍被挡。
    """
    min_avg = _safe_float(_cfg("ocr_min_avg_score", 0.70), 0.70)
    max_low = _safe_float(_cfg("ocr_max_low_score_ratio", 50.0), 50.0)
    dense_lines = _safe_float(_cfg("ocr_dense_min_lines", 30.0), 30.0)
    dense_avg = _safe_float(_cfg("ocr_dense_min_avg", 0.65), 0.65)
    q = quality or {}
    # ⚠️ 坑：这里**绝不能**写 `q.get("low_ratio") or 100.0` —— `0.0` 是**合法且最好**的值
    # （低置信行 0%），而 `or` 会把 0.0 当 falsy 顶成 100% → 把最清晰的样本误杀成"全部低置信"。
    # 实测踩到：清晰中文图 quality={avg:0.87, low:0.0} 被判"低置信行 100% > 50%"而失败。
    def _num(key, default):
        v = q.get(key)
        return float(v) if v is not None else default
    avg = _num("avg_score", 0.0)
    low = _num("low_ratio", 100.0)
    lines = int(q.get("lines") or 0)
    if lines and avg >= min_avg and low <= max_low:
        return True, ""
    # 2026-09-29 密集文本低质放行（用户拍板）：见 docstring 第三分支
    if lines >= dense_lines and avg >= dense_avg:
        return True, (f"低质放行（密集文本）：{lines} 行、均分 {avg:.3f}、低置信行 {low:.1f}% "
                      f"未达常规门槛（均分 {min_avg:.2f} / 低置信 ≤{max_low:.0f}%），"
                      f"但行数 ≥{dense_lines:.0f} 判为真实内容结构，放行入库")
    # 2026-09-29 修复：原模板把两个条件**都**硬印出来（"均分 x < 门槛、低置信行 y% > 上限"），
    # 实测 doc 819 低置信 48.8% 本已达标（≤50%）却被印成 "49% > 50%"，误导排障。
    # 现只列**真正未达标**的条件，且均分给 3 位小数（0.696 vs 0.70 的 0.004 级差距靠 .2f 看不见）。
    _why = []
    if not lines:
        _why.append("未识别出文本行")
    else:
        if avg < min_avg:
            _why.append(f"均分 {avg:.3f} < 门槛 {min_avg:.2f}")
        if low > max_low:
            _why.append(f"低置信行 {low:.1f}% > 上限 {max_low:.0f}%")
    return False, (f"OCR 识别质量过低（{lines} 行、{'、'.join(_why)}）—— "
                   f"疑似纯图形/照片或分辨率过低；未入库以免污染检索"
                   f"（如需放行可在 config 调 extract.ocr_min_avg_score / ocr_max_low_score_ratio 后重试）")


def _extract_image_ex(content: bytes, ext: str):
    info = _ocr_meta(pages_total=1)
    ok, why = ocr.available()
    info["available"] = ok
    if not ok:
        info["note"] = f"OCR 不可用：{why}"
        return "", {
            "ok": False, "kind": "image",
            "reason": f"图片（{ext}）需 OCR 能力才能提取文本，当前不可用 —— {why}",
            "ocr": info,
        }
    t0 = time.time()
    text, quality = ocr.recognize_image_bytes_scored(content)
    info["pages_ocr"] = 1
    info["elapsed"] = round(time.time() - t0, 3)
    info["chars_ocr"] = len(text)
    info["quality"] = quality          # 均分 / 低置信行占比 / 行数，前端详情面板可查
    if not text.strip():
        return "", {
            "ok": False, "kind": "image",
            "reason": "图片 OCR 未识别出文本（可能是纯图形/照片，或分辨率过低）",
            "ocr": info,
        }
    # ★ 质量门禁：低质结果判失败并给出可操作原因，绝不让它以 completed 入库
    usable, reason = _ocr_quality_gate(quality)
    if not usable:
        info["note"] = reason
        return "", {"ok": False, "kind": "image", "reason": reason, "ocr": info}
    if reason:
        # 密集文本低质放行：note 说明放行原因（详情面板可见），degraded 标记供下游统计
        info["note"] = reason
        info["degraded"] = True
    return text, {"ok": True, "kind": "image", "reason": "", "ocr": info}


# ── PDF：文本层优先 + 稀疏页补 OCR ──

def _font_base(fontname) -> str:
    """去掉字体子集前缀：'FAAADB+SimSun' -> 'SimSun'（pdfplumber 对嵌入子集字体
    统一带 6 位随机前缀，不去掉没法跨页比较同一字体）。"""
    return (fontname or "").split("+")[-1]


def _cluster_key(ch: dict):
    """字符的 (字体基名, 字号) 簇键；字号保留 1 位小数（同字体微差 0.1pt 无意义）。"""
    return (_font_base(ch.get("fontname")), round(float(ch.get("size") or 0), 1))


def _pdf_watermark_clusters(pages, ratio: float, max_distinct: float, min_pages: int):
    """识别水印字符簇（2026-11-12，doc 847 实证）。返回 ({cluster: 字符数}, 文档级分布)。

    四合一判据——**全部满足才删，宁漏勿误**（误删正文条款比漏删水印更糟）：
      A 字体基名 ≠ 主体字体基名（同字体的标题/表格放大不误伤）；
      B 字号 ≥ 主体字号 × ratio（默认 1.5；正文 12pt 文档的 16pt 章节横幅不误伤）；
      C 文档级高重复：distinct/total ≤ max_distinct 且 total ≥ 20
        （水印字符集极小——doc 847 仅 14 个符号各重复 567 次；封面大标题/
         表格数字 distinct 比高，不误伤）；
      D 跨页出现 ≥ max(3, 20% 页数)（局部页面的大字段/表格不误伤）。

    实测（tools/verify/verify_pdf_watermark_filter.py）：
      · 4 份干净规范（KerML 454p / SysMLv2 691p / ISO29148 95p / IREB 140p）
        **0 字符被删**；
      · doc 847（星网受控件，每页恒定 432 个 STSong-Light 20.4~26.3pt 水印字符）
        删 8 簇共 9072/27099 字符（33.5%），正文条款完整保留。
    """
    dist = Counter()                    # 文档级 cluster -> 字符数
    per_page = []                       # 每页 cluster -> 字符数
    chars_of = defaultdict(Counter)     # cluster -> 字符频次（判 C 的重复度）
    for page in pages:
        pc = Counter()
        for ch in page.chars:
            key = _cluster_key(ch)
            pc[key] += 1
            chars_of[key][ch.get("text") or ""] += 1
        per_page.append(pc)
        dist.update(pc)
    if not dist:
        return {}, dist
    (body_font, body_size), _body_n = dist.most_common(1)[0]
    need_pages = max(min_pages, int(len(pages) * 0.2))
    wm = {}
    for key, n in dist.items():
        f, s = key
        if f == body_font:                                  # A 同字体不动
            continue
        if s < body_size * ratio:                           # B 字号不够大
            continue
        if sum(1 for pc in per_page if pc.get(key)) < need_pages:   # D 不跨页
            continue
        cc = chars_of[key]
        total = sum(cc.values())
        if total < 20:                                      # C 规模下限
            continue
        if len(cc) / total > max_distinct:                  # C 不够重复
            continue
        wm[key] = n
    return wm, dist


def _pdf_text_layer(pages):
    """逐页抽文本层；开启水印过滤时先剔除水印字符层再抽（doc 847：不滤则
    每页 432 个水印字符混进正文 ⇒ chunk 全污染 ⇒ 检索/引用乱码）。

    返回 (texts, meta)。meta 为空 dict = 未开过滤或未识别到水印（零额外成本）。
    """
    def _plain():
        return [(p.extract_text() or "").strip() for p in pages]

    try:
        from core import config as _c
        _on = _c.as_bool("extract", "watermark_filter_enabled", True)
    except Exception:
        _on = True
    if not _on:
        return _plain(), {}
    wm, dist = _pdf_watermark_clusters(
        pages,
        _safe_float(_cfg("watermark_min_size_ratio", 1.5), 1.5),
        _safe_float(_cfg("watermark_max_distinct_ratio", 0.1), 0.1),
        _safe_int(_cfg("watermark_min_pages", 3), 3))
    if not wm:
        return _plain(), {}
    layer, removed = [], 0
    for page in pages:
        fp = page.filter(lambda ch: _cluster_key(ch) not in wm)
        layer.append((fp.extract_text() or "").strip())
        removed += sum(1 for ch in page.chars if _cluster_key(ch) in wm)
    return layer, {"clusters": ["%s@%.1fpt" % (f, s) for (f, s) in sorted(wm)],
                   "chars_removed": removed,
                   "chars_total": sum(dist.values())}


def pdf_text_layer(content: bytes, max_pages: int = 20) -> str:
    """PDF **文本层**抽取（水印过滤后；**不触发 OCR**）——会话附件路径专用。

    为什么单独开这个口子（2026-11-12，米爸反馈1/2）：
    `agent/pipeline_parts/history.py` 的 /static/ 附件分支原先**内联**
    `pdfplumber.open().extract_text()` 裸抽 ⇒ ① 绕过 `_pdf_text_layer` 的水印
    过滤（星网受控 PDF 的水印字符照样混进附件文本）；② 与知识库入库口径
    不一致（同一份文件「库里一份、附件里另一份」）。
    本函数复用 `_pdf_text_layer`（四合一判据剔水印），但**只抽文本层**——
    会话内联路径不付 OCR 的时间成本（扫描件由知识库入库路径兜底，
    那里有分段/续跑/预算；聊天轮里跑 1.4~4.7s/页 的 OCR 会直接把轮次拖死）。

    失败返回空串（调用方记 skipped，绝不让一轮对话失败）。
    """
    try:
        import pdfplumber
    except ImportError as e:
        logger.warning("PDF 解析不可用（缺 pdfplumber）：%s", e)
        return ""
    try:
        with pdfplumber.open(io.BytesIO(content)) as pdf:
            pages = pdf.pages[:max_pages] if max_pages else pdf.pages
            layer, _wm_meta = _pdf_text_layer(pages)
        return "\n".join(t for t in layer if t).strip()
    except Exception as e:
        logger.warning("PDF 文本层抽取失败: %s: %s", type(e).__name__, e)
        return ""


def ocr_page_budget(sparse, resume, cap) -> tuple:
    """按 `cap`（本次 OCR 的**页数预算**）切出「本次要处理」与「真正未处理」的页号。

    ⚠️ 为什么单独抽成函数（2026-11-29 审查修复）：原实现内联在 `_extract_pdf_ex` 里，写作
    `todo = [i for i in todo if i < cap]` —— 拿**页号**去比**页数**。`sparse` 是 0 起的**全局页号**
    （如 [5, 50, 100]），一旦它们都 ≥ cap（如 cap=2），过滤后 `todo` 全空：
      · **一页都不 OCR**，而 note 只声称"第 3 页起未处理"、dropped 只记 1 页；
      · 上层看到的是"解析成功"⇒ 典型的"静默丢失伪装成正常"。
    而这段判据藏在 200 行的 PDF 主流程里，除了读代码**无法验证**。抽出来后门禁可以直接喂数据。

    语义（三句话）：
      1. `cap` 是本次**处理页数**上限，按**位置**切，不按页号；
      2. 已续跑的页（`resume`）也算进本次预算，否则续跑轮会突破上限；
      3. `dropped` 必须按**待办队列**算（`pending[keep:]`），不能按 `sparse[cap:]` 猜 ——
         续跑页可能夹在稀疏页中间，按位置切会把"其实已经处理过"的页报成丢弃。

    返回 `(todo, dropped)`；`cap` 为假值（0/None）⇒ 不限，`dropped` 恒空。
    """
    pending = [i for i in sparse if i not in resume]
    if not cap:
        return pending, []
    try:
        _keep = max(0, int(cap) - len(resume))
    except Exception:                        # noqa: BLE001
        _keep = 0
    return pending[:_keep], pending[_keep:]


def _extract_pdf_ex(content: bytes, state: dict = None):
    info = _ocr_meta()
    try:
        import pdfplumber
    except ImportError as e:
        logger.warning("PDF 解析不可用（缺 pdfplumber）：%s", e)
        return "", {
            "ok": False, "kind": "pdf",
            "reason": f"PDF 解析依赖 pdfplumber 未安装：{e}",
            "ocr": info,
        }

    limit = _pdf_max_pages()
    try:
        with pdfplumber.open(io.BytesIO(content)) as pdf:
            pages = pdf.pages[:limit] if limit else pdf.pages
            layer, wm_meta = _pdf_text_layer(pages)
    except Exception as e:
        # 留痕：原实现 `except: return ""` 会把"文件损坏/加密/库异常"伪装成"空文件"
        logger.warning("PDF 文本层抽取失败: %s: %s", type(e).__name__, e)
        return "", {
            "ok": False, "kind": "pdf",
            "reason": f"PDF 打开/解析失败（{type(e).__name__}: {e}）—— 文件可能损坏、加密或格式异常",
            "ocr": info,
        }

    info["pages_total"] = len(layer)
    if wm_meta:
        info["watermark"] = wm_meta      # 入库侧写进 pipeline_detail 留痕（删了哪些簇/多少字符）
    threshold = _safe_int(_cfg("ocr_min_chars_per_page", 100), 100)
    sparse = [i for i, t in enumerate(layer) if len(t) < threshold]

    # 文本层充足 → 直接用文本层，不付 OCR 的时间成本（实测快 50~200 倍）
    if not sparse:
        text = "\n".join(t for t in layer if t)
        info["note"] = f"文本层充足（每页 >= {threshold} 字），未使用 OCR"
        if text.strip():
            return text, {"ok": True, "kind": "pdf", "reason": "", "ocr": info}
        return "", {"ok": False, "kind": "pdf",
                    "reason": "PDF 无文本内容（未提取到任何字符）", "ocr": info}

    ok, why = ocr.available()
    info["available"] = ok
    if not ok:
        info["note"] = f"{len(sparse)}/{len(layer)} 页文本层稀疏，但 OCR 不可用：{why}"
        text = "\n".join(t for t in layer if t)
        if text.strip():
            # 部分页有文本 → 仍入库（总比没有好），缺失部分已在 ocr.note 留痕
            return text, {"ok": True, "kind": "pdf", "reason": "", "ocr": info}
        return "", {
            "ok": False, "kind": "pdf",
            "reason": (f"扫描版 PDF：{len(layer)} 页均无文本层，需 OCR 能力，"
                       f"而当前不可用 —— {why}"),
            "ocr": info,
        }

    cap = ocr.max_ocr_pages()          # 文档级硬上限（默认 0=不限，见 ocr.max_ocr_pages 的说明）
    batch_n = ocr.ocr_page_batch()  # 分段粒度（只影响内存峰值）
    budget = ocr.ocr_time_budget_sec()   # 时间预算（超预算 → 落盘 + 可续跑）
    # 断点续跑：`state` 由 ingest_document 传入（含上次已识别的 {页号: 文本}）
    resume = dict((state or {}).get("ocr_resume") or {})

    todo = [i for i in sparse if i not in resume]
    info["pages_sparse"] = len(sparse)
    info["pages_resumed"] = len(resume)
    if cap and len(sparse) > cap:
        # 硬上限仍保留（有人显式配置），但**必须显式告警**，不能静默丢页
        # ⚠️ 2026-11-29 审查修复：原实现 `todo = [i for i in todo if i < cap]` 拿**页号**比
        #   **页数**。稀疏页号是 0 起的全局页号，一旦它们都 ≥ cap（如 sparse=[5,50,100] 而 cap=2），
        #   过滤后 todo 全空 ⇒ **一页都不 OCR**，而 info["note"] 只声称"第 3 页起未处理"、
        #   dropped 只记 1 页，上层看到的是"解析成功"（本仓最忌讳的"静默丢失伪装成正常"）。
        # 正确语义见 `ocr_page_budget` 的文档：cap 是**页数预算**，按位置切，续跑页也占预算。
        todo, dropped = ocr_page_budget(sparse, resume, cap)
        info["pages_dropped_by_cap"] = len(dropped)
        info["truncated"] = True
        info["note"] = (f"⚠️ 稀疏页共 {len(sparse)} 页（其中 {len(resume)} 页已续跑），"
                        f"但 extract.ocr_max_pages={cap} ⇒ 本次仅处理 {len(resume) + len(todo)} 页，"
                        f"仍有 {len(dropped)} 页**未处理**"
                        f"（把 ocr_max_pages 设为 0 可解除该限制）")
    else:
        info["truncated"] = False

    merged = list(layer)
    # 续跑：先把上次已识别的页并回来（避免重复 OCR）
    for i, t in resume.items():
        if 0 <= i < len(merged) and t:
            merged[i] = (merged[i] + "\n" + t) if merged[i].strip() else t

    added = 0
    rejected = []            # ★ 因质量不达标被丢弃的页（不并入正文，只留痕）
    qsum = {"lines": 0, "avg_score": [], "low_ratio": []}
    elapsed_total = 0.0
    t_start = time.time()
    processed_now = 0

    # ── P1-3：分段处理（而不是截断）────────────────────────────────────────
    # 每批 ocr_page_batch 页；批结束即合并 + 释放该批 ⇒ 内存峰值与总页数解耦。
    # 超时间预算则**停下并落盘**（done_map），下次续跑从断点继续。
    for bstart in range(0, len(todo), batch_n):
        batch = todo[bstart:bstart + batch_n]
        if budget and (time.time() - t_start) > budget and processed_now > 0:
            info["pages_pending"] = len(todo) - bstart
            info["truncated"] = True
            info["note"] = ((info.get("note", "") + "；" if info.get("note") else "") +
                            f"已达 OCR 时间预算 {budget}s，本轮处理 {processed_now} 页，"
                            f"剩余 {len(todo) - bstart} 页**已保存进度，下次入库自动续跑**")
            break
        got, elapsed = ocr.recognize_pdf_pages_scored(content, batch)
        elapsed_total += float(elapsed or 0.0)
        processed_now += len(batch)
        for i, item in got.items():
            t, quality = item
            if not (t and t.strip()) or not (0 <= i < len(merged)):
                continue
            usable, _why = _ocr_quality_gate(quality)
            if not usable:
                rejected.append(i + 1)     # 页面号按人类习惯（1 起）
                continue
            merged[i] = (merged[i] + "\n" + t) if merged[i].strip() else t
            resume[i] = t                  # 落盘用：已识别页 → 文本
            added += len(t)
            qsum["lines"] += int(quality.get("lines") or 0)
            qsum["avg_score"].append(float(quality.get("avg_score") or 0))
            qsum["low_ratio"].append(float(quality.get("low_ratio") or 0))
        # 批次检查点：每批结束把进度回写 `state`（由调用方落 documents.ocr_progress）
        #⇒ 中途崩溃/超预算都不丢已完成页，下次入库从断点继续。
        if state is not None:
            state["ocr_resume"] = dict(resume)
            state["ocr_resume_total"] = len(sparse)
        if budget and (time.time() - t_start) > budget:
            # 本批跑完但已超预算 ⇒ 剩余页留给下次
            _done = processed_now
            if _done < len(todo):
                info["pages_pending"] = len(todo) - _done
                info["truncated"] = True
                info["note"] = ((info.get("note", "") + "；" if info.get("note") else "") +
                                f"已达 OCR 时间预算 {budget}s，剩余 {len(todo) - _done} 页"
                                f"**已保存进度，下次入库自动续跑**")
            break

    info["elapsed"] = round(elapsed_total, 2)
    info["pages_ocr"] = len(resume)
    info["pages_ocr_this_run"] = processed_now
    if info.get("pages_pending"):
        # 部分完成 ⇒ 进度落盘（由调用方 ingest_document 写入 documents.ocr_progress）
        info["resume_token"] = "%s/%s" % (len(resume), len(sparse))
    else:
        # 全部完成 ⇒ 清掉续跑状态
        info["resume_token"] = ""
    if not info.get("note"):
        info["note"] = f"稀疏页 {len(sparse)}/{len(layer)} 页已全部 OCR（分 {batch_n} 页/批）"
    info["chars_ocr"] = added
    if qsum["avg_score"]:
        info["quality"] = {
            "lines": qsum["lines"],
            "avg_score": round(sum(qsum["avg_score"]) / len(qsum["avg_score"]), 3),
            "low_ratio": round(sum(qsum["low_ratio"]) / len(qsum["low_ratio"]), 1),
        }
    if rejected:
        info["rejected_pages"] = rejected
        prev = info["note"]
        info["note"] = ((prev + "；" if prev else "") +
                        f"第 {','.join(str(x) for x in rejected)} 页 OCR 质量未达门禁，已丢弃未并入正文")

    text = "\n".join(t for t in merged if t.strip())
    if not text.strip():
        return "", {
            "ok": False, "kind": "pdf",
            "reason": ("扫描版 PDF：无文本层，且 OCR 结果全部未通过质量门禁"
                       + (f"（第 {','.join(str(x) for x in rejected)} 页被丢弃）" if rejected else "")
                       + "（可能是纯图形页或图片质量过低）"),
            "ocr": info,
        }
    if not info["note"]:
        info["note"] = f"OCR 补充 {len(todo)} 页，新增 {added} 字"
    return text, {"ok": True, "kind": "pdf", "reason": "", "ocr": info}


def _extract_pdf(content: bytes) -> str:
    """（兼容壳）只返回文本 —— 保留 2026-08 拆包以来的对外导入契约。

    消费者：`knowledge_pipeline/__init__.py` 的 re-export、`tmp/v2docs/pdf_recap.py`。
    新代码请用 `_extract_pdf_ex`（带诊断 meta 与 OCR 参与明细）；
    本函数语义等同旧版：拿不到文本即返回空串（不抛错）。
    """
    text, _meta = _extract_pdf_ex(content)
    return text


def _safe_int(v, default: int) -> int:
    try:
        return int(v)
    except Exception:
        return default


def _safe_float(v, default: float) -> float:
    try:
        return float(v)
    except Exception:
        return default


# ── 各格式基础抽取（失败一律返回空串 + 留痕，由上层 meta 给原因）──

def _extract_csv_table(content: bytes) -> str:
    """CSV 表格化：保留表头与行列结构（信息不丢失）。"""
    try:
        import io as _io
        import csv as _csv
        text = content.decode("utf-8", errors="replace")
        rows = list(_csv.reader(_io.StringIO(text)))
        if not rows:
            return ""
        lines = []
        for i, row in enumerate(rows):
            cells = [c.strip() for c in row]
            lines.append(" | ".join(cells))
            if i == 0:
                lines.append(" | ".join(["---"] * len(cells)))  # Markdown 表头分隔
        return "\n".join(lines)
    except Exception:
        return content.decode("utf-8", errors="replace")


def _extract_xlsx(content: bytes) -> str:
    """Excel 转 Markdown 表格：保留 sheet 名 / 表头 / 行列（信息不丢失）。失败返回空串。"""
    try:
        import io as _io
        from openpyxl import load_workbook
        wb = load_workbook(_io.BytesIO(content), read_only=True, data_only=True)
        parts = []
        for ws in wb.worksheets:
            parts.append(f"## Sheet: {ws.title}（{ws.max_row}行 x {ws.max_column}列）")
            rows = []
            for row in ws.iter_rows(values_only=True):
                cells = ["" if v is None else str(v).strip() for v in row]
                if any(cells):
                    rows.append(cells)
            if rows:
                parts.append(" | ".join(rows[0]))
                parts.append(" | ".join(["---"] * len(rows[0])))
                for r in rows[1:]:
                    parts.append(" | ".join(r))
            parts.append("")
        wb.close()
        return "\n".join(parts)
    except Exception as e:
        # 原实现返回 "[Excel 解析失败：…]" 占位串 → 非空 → 会进向量库。改为留痕 + 空串。
        logger.warning("Excel 解析失败: %s: %s", type(e).__name__, e)
        return ""


def _extract_pptx(content: bytes) -> str:
    """PPT 文本抽取（每页标题+正文，保留页序）。失败返回空串并留痕。"""
    try:
        import io as _io
        from pptx import Presentation
        prs = Presentation(_io.BytesIO(content))
        parts = []
        for i, slide in enumerate(prs.slides, 1):
            slide_parts = []
            for shape in slide.shapes:
                if shape.has_text_frame:
                    txt = "\n".join(p.text for p in shape.text_frame.paragraphs if p.text.strip())
                    if txt:
                        slide_parts.append(txt)
                if getattr(shape, "has_table", False):
                    for row in shape.table.rows:
                        cells = [c.text.strip() for c in row.cells if c.text.strip()]
                        if cells:
                            slide_parts.append(" | ".join(cells))
            if slide_parts:
                parts.append(f"## 第{i}页\n" + "\n".join(slide_parts))
        return "\n\n".join(parts)
    except Exception as e:
        logger.warning("PPT 解析失败: %s: %s", type(e).__name__, e)
        return ""


def _extract_docx(content: bytes) -> str:
    """Word 段落 + 表格文本。失败返回空串并留痕。"""
    try:
        import io as _io
        from docx import Document
        doc = Document(_io.BytesIO(content))
        parts = [p.text for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells:
                    parts.append(" | ".join(cells))
        return "\n".join(parts)
    except Exception as e:
        logger.warning("Word 解析失败: %s: %s", type(e).__name__, e)
        return ""


def _pdf_max_pages() -> int:
    """PDF 抽取页数上限（config: extract.pdf_max_pages，默认 1200；<=0 表示不限制）。

    2026-09-19 修复：原实现硬编码 `pdf.pages[:50]`，使页数多的规范类文档只能入库约 17%
    （实测 SysML v2 官方规范 691 页 → 全量 1,229,264 字符，截 50 页仅 215,265 字符 = 17.5%；
     KerML 规范 454 页 → 937,324 字符，截 50 页仅 172,773 字符 = 18.4%）。
    全量抽取耗时分别仅 23.6s / 17.6s，原上限并非性能所需。改为可配置 + 提高默认值，
    同时保留上限防超大文件拖垮入库。
    """
    try:
        from core import config
        n = int(config.get("extract", "pdf_max_pages", 1200))
        return n if n > 0 else 0
    except Exception:
        return 1200
