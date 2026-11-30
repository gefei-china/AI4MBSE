# -*- coding: utf-8 -*-
"""AgentPipeline Mixin：附件加载、历史检索、话题标注与上下文预算。

由 tools/split_pipeline.py 从 agent/pipeline.py 机械切分而成；⚠️ 切分脚本**已一次性执行完毕、不可重跑**—— 此后本文件按普通源码维护（方法体与其它模块一样可直接改）。"""
from .common import *

import time as _time

# P2 视觉通道（2026-09-21）：图片附件扩展名（与 routers/conversations.py 的 IMAGE_EXTS 保持同一集合）
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}


def _static_path(url):
    """把客户端给的 /static/... URL 解析为落盘路径；越界返回 None（2026-11-29 OCR critical）。

    原实现只有 `startswith("/static/")` + `os.path.join`，`/static/../../etc/passwd`
    可穿越到 STATIC_DIR 之外读取任意文件。两处附件通道（文本 OCR / 多模态图片）
    共用本守卫，避免两处口径漂移。
    """
    if not isinstance(url, str) or not url.startswith("/static/"):
        return None
    # 先做一次 URL 解码，避免 %2e%2e%2f 这类编码绕过（虽文件系统不解码，
    # 但下游若有任何解码/转发就会变穿越，统一在这里收口）。
    import urllib.parse as _up
    rel = _up.unquote(url[len("/static/"):])
    if not rel or "\x00" in rel:
        return None
    try:
        base = os.path.realpath(STATIC_DIR)
        path = os.path.realpath(os.path.join(base, rel))
        if os.path.commonpath([base, path]) != base:
            return None
        return path
    except (OSError, ValueError):
        return None

# ★ 2026-11-13（米爸反馈「上传附件做需求分析，仍未完整读取」）：**章节标题识别**。
#   用于分层注入的「提纲层」——注入侧只取正文前 4 块/4000 字符，模型看不到后续章节，
#   于是会误以为文档到第 4 章就结束（截图实证：只读到 4.1，说「第 5/6/7 章未读到」）。
#   提纲让模型**知道全文有哪些章节**，从而能定向索取、并在答复里如实交代章节边界。
#   ⚠️ 只认**行首**标题（可选 Markdown # 前缀 + 编号 + 标题文字），避免把正文里
#      "3.2.1 某某" 这类行内编号、表格里的数字行误判成章节 —— 宁可漏提纲不可提错。
#   ⚠️ 2026-11-13 首版实测抓到两类误判（doc 847）：「2026 年 4 月」被当章节、
#      「1) 轻量级查询：…」这类列表项混进提纲。故加两条硬约束：
#      ① 编号前后**不得被非数字字符黏连**（`2026 年` 前有数字+空格+中文 ⇒ 判为日期行）；
#      ② 括号列表项 `1) / (1) / ①` 不算章节；
#      ③ **中文时间/日期行不算章节**：「2026 年 4 月」「2026 年」这类会被 `[0-9]+` 编号分支
#         命中（实测 doc 847 封面日期误判），显式排除。
_ATT_DATE_LINE_RE = re.compile(
    r"^\s*\d{2,4}\s*(?:年|月份|月|日|/\-|\.)"
)

# ★ 2026-11-13（#56）：会话级附件继承的**数量上限**（防一个会话挂几十个文件把 prompt 撑爆）。
_ATT_INHERIT_MAX = 5

# ★ 2026-11-28：会话图片 OCR 降级 —— 复用文档库同一套 OCR 引擎与质量门禁。
# 上传时模型不直接看图 → mode=image_ocr → 发送时用 knowledge_pipeline.extract.extract_text_ex
# 把图片转成正文文本（与文档库同源、同门禁），而不是把图片静默丢弃。
# 会话级附件会被后续多轮继承，故按 (落盘路径, mtime_ns, size) 做小缓存，避免每轮重复 OCR。
_OCR_ATT_CACHE = {}
_OCR_ATT_CACHE_MAX = 32
# ★ 审查 #2/#4：失败结论既不能永久缓存（开 OCR、调低门禁后重试永远无效，只能重启），
#   也不能完全不缓存（会话附件每轮继承，失败图会每轮重跑一次 OCR）。
#   折中：失败结论只复用 60s —— 一轮会话内不重复跑，配置调整后一分钟内自动生效。
_OCR_FAIL_TTL = 60.0


def _ocr_attachment_text(path, fname):
    """图片附件 → (text, reason)。绝不抛异常；失败时 text='' + 可操作原因。"""
    try:
        st = os.stat(path)
        sig = (st.st_mtime_ns, st.st_size)
    except Exception as e:
        return "", f"无法读取图片：{type(e).__name__}: {e}"
    hit = _OCR_ATT_CACHE.get(path)
    if hit and hit[0] == sig:
        # 成功结果长期有效；失败结果只复用 _OCR_FAIL_TTL 秒（见常量注释）
        if hit[1] or (_time.monotonic() - float(hit[3] or 0)) < _OCR_FAIL_TTL:
            return hit[1], hit[2]
    text, reason = "", ""
    try:
        import io as _io
        from PIL import Image
        from knowledge_pipeline.extract import extract_text_ex
        with open(path, "rb") as _f:
            raw = _f.read()
        # ★ 实测（doc=真机架构图 11090x5155）：原图 OCR 16.30s；
        #   等比缩到长边 1280 后 0.99s，且均分 0.721→0.737、低置信行 39.7%→21.7%。
        #   大图缩放是“又快又好”，聊天轮里必须做（复用 vision.max_side，不新增配置项）。
        try:
            from core.config import get as _cfg_get
            max_side = int(_cfg_get("vision", "max_side", 1280) or 0)
        except Exception:
            max_side = 1280
        try:
            with Image.open(_io.BytesIO(raw)) as _im:
                _im.load()
                _resized = False
                if max_side > 0 and max(_im.size) > max_side:
                    _r = float(max_side) / float(max(_im.size))
                    _im = _im.resize((max(1, int(_im.width * _r)), max(1, int(_im.height * _r))))
                    _resized = True
                # ★ 审查 #1/#10：透明通道不能直接 convert("RGB")（会压成黑底，黑字压黑底
                #   ⇒ 架构图/截图 OCR 乱码）。且这段处理必须在**缩放分支之外**：
                #   否则长边 ≤ max_side 的透明图会绕过白底合成，仍以原样进入识别。
                if (_im.mode in ("RGBA", "LA")
                        or (_im.mode == "P" and "transparency" in _im.info)):
                    _rgba = _im.convert("RGBA")
                    _bg = Image.new("RGB", _rgba.size, (255, 255, 255))
                    _bg.paste(_rgba, mask=_rgba.split()[-1])
                    _buf = _io.BytesIO()
                    _bg.save(_buf, format="PNG")          # 保住白底，不能存 JPEG
                    raw = _buf.getvalue()
                elif _resized:
                    if _im.mode not in ("RGB", "L"):
                        _im = _im.convert("RGB")
                    _buf = _io.BytesIO()
                    _im.save(_buf, format="JPEG", quality=90)
                    raw = _buf.getvalue()
        except Exception:
            pass  # 缩放失败就用原图识别，不阻断
        text, meta = extract_text_ex(fname, raw)
        if not meta.get("ok"):
            reason = meta.get("reason") or "OCR 未识别出可用文本"
    except Exception as e:
        text = ""
        reason = f"OCR 失败：{type(e).__name__}: {e}"
    # ★ 审查 #2/#4：成功结果长期缓存；失败结果带时间戳，只复用 _OCR_FAIL_TTL 秒。
    if len(_OCR_ATT_CACHE) >= _OCR_ATT_CACHE_MAX:
        _OCR_ATT_CACHE.clear()
    _OCR_ATT_CACHE[path] = (sig, text, reason, 0.0 if text else _time.monotonic())
    return text, reason


def _is_att_heading(line: str) -> bool:
    """行是否为章节标题：正则命中 + 排除日期行（纯函数，可门禁单测）。"""
    if _ATT_DATE_LINE_RE.match(line):
        return False
    return bool(_ATT_HEADING_RE.match(line))


def _att_section_key(title: str) -> str:
    """章节标题 → 归一化章号（'第 7 章 验收交付'→'7'、'5.3.1 建模'→'5.3.1'、非章节→''）。

    用于 `read_attachment_section` 的参数匹配：让模型传 '5' / '第5章' / '5.3' 都能命中。
    纯函数，可门禁单测。
    """
    s = str(title or "").strip().lstrip("#").strip()
    m = re.match(r"^第\s*([0-9]+(?:\.[0-9]+)*)\s*[章节部分篇]", s)
    if m:
        return m.group(1)
    m = re.match(r"^([0-9]+(?:\.[0-9]+)*)(?:[\s、．]+|$)", s)
    if m:
        return m.group(1)
    m = re.match(r"^([一二三四五六七八九十]+)\s*[、.．]", s)
    if m:
        return m.group(1)
    return ""
_ATT_HEADING_RE = re.compile(
    r"^\s{0,3}#{0,6}\s*"
    r"(?:第\s*[0-9一二三四五六七八九十百]+\s*[章节部分篇]\s*"
    r"|[0-9]+(?:\.[0-9]+){0,3}[\s\.、．]+"
    r"|[一二三四五六七八九十]+\s*[、.．]\s*)"
    r"\s*[^\d\s].{0,60}$"
)


def build_attachment_outline(blocks, cap: int = 2000) -> str:
    """从附件分块里抽**章节提纲**（≤cap 字符），供注入 prompt 补全"全文有哪些章"。

    ★ 2026-11-13：这是「附件全文消费闭环」的**提纲层**。与正文首部（`_ATT_INJECT_CAP`）
    并列注入，解决"后半段章节整段不在上下文里、模型却以为文档到此结束"的问题。

    实测口径（doc 847，8 章需求文档）：正文首部只覆盖第 1~3 章 + 4.1，
    提纲层把「第 5 章 功能要求 / 第 6 章 接口与服务质量 / 第 7 章 验收交付」等
    章节标题显式列出 ⇒ 模型能据此判断"第 5 章的条款我还没拿到，需要索取"。

    纯函数（无 I/O、不碰 self）⇒ 可被门禁直接单测。
    抽不到任何标题（纯表格/无结构文档）时返回 ""，调用方据此跳过提纲层 —— 不塞占位噪声。

    ★ 2026-11-13（#56）：**顶层章优先 + 章号净化**。原实现按「每块取前 3 个标题」抽取，
      实测 doc 848 的提纲里**顶层「第 5/6/7 章」被同块的小节挤掉**（只剩 5.3.1/6.4/7.1）
      ⇒ 模型看到的是一串碎片小节，**不知道有「第 5 章」这个整章**
      ⇒ 自然也不知道该按 "5" 去取整章正文。
      现改为：**先收集全部标题 → 顶层章（无点号）优先入纲 → 再补小节**。

    ★ #56 再深一层（doc 848 实测）：PDF 解析把**顶层章标题切成了裸数字行**
      （"5" 独占一行、**章名丢失**），而文档**目录区**里才有 "5 文协议 向 LLM 提供上下文的方式"
      这类「章号 + 术语表词条」形态的行 —— 直接把目录行当章标题会得到**语义完全错误的章名**
      （模型按提纲判断"第 5 章叫『文协议』"⇒ 误以为文档讲的是协议，不是功能要求）。
      故顶层章在提纲里**只呈现章号**（"第 5 章"），不呈现标题文本：
      章名不可靠时，章号才是模型的**取回入口**（`read_attachment_section("5")`）。
      同时从**裸数字行**（"5" 独占一行）补齐章号，覆盖目录区根本没列出的章。
    """
    if not blocks or cap <= 0:
        return ""
    seen, out, top = set(), [], []
    # 裸数字行（"5"）单独收集：它是 PDF 解析丢失章名后的**真实顶层章号**。
    bare_keys, bare_seen = [], set()
    for b in blocks:
        for raw in str(b or "").splitlines():
            s = raw.strip()
            if re.fullmatch(r"[0-9]{1,2}", s) and s not in bare_seen:
                bare_seen.add(s)
                bare_keys.append(s)
    for b in blocks:
        # 块头形如【文件名#3】/【图片附件】…，跳过块头行（它不是章节标题）
        _in_block = 0
        for raw in str(b or "").splitlines():
            line = raw.strip()
            if not line or line.startswith("【"):
                continue
            if not _is_att_heading(line):
                continue
            # 归一化后去重（同名章节在长文档里可能重复出现，如各章下的"概述"）
            key = re.sub(r"[\s#\.．、]+", "", line)[:60]
            if not key or key in seen:
                continue
            seen.add(key)
            _k = _att_section_key(line)
            # ★ #56：顶层章（章号无点号，如 "5"）单独收集，优先入纲。
            #   判据用**归一化章号**而非原文有无点号（"5.3.1 设计数据管理" 的章号是 "5.3.1"）。
            if _k and "." not in _k:
                top.append(_k)
            else:
                out.append(line)
            _in_block += 1
            # ★ #56：收集阶段**不再早退**（原 `if _in_block >= 3: break`）。
            #   实测 doc 848：顶层「第 5 章」标题落在第 5 块内的第 4+ 个标题位
            #   ⇒ 早退把它整个丢掉 ⇒ 提纲里既无 "5" 也无 "6"/"7"
            #   ⇒ 模型不知道存在「第 5 章」这个整章，自然不会按 "5" 去取。
            #   现在全量收集，排序 + 截断交给后面的 cap 逻辑（cap 是真正的预算闸）。
            #   单块上限放宽到 12（防「全是短标题行」的文档收集量失控）。
            if _in_block >= 12:
                break
    # ★ #56：顶层章集合 = 标题行里归一化出的顶层章 ∪ **裸数字行**（补齐目录区未列出的章）
    #   ∪ **小节号的父章**（如 3.1/3.2 ⇒ 第 3 章；doc 848 的第 3 章既无标题行也无裸数字行）。
    parent_keys = []
    for x in out:
        _pk = _att_section_key(x)
        if _pk and "." in _pk:
            _p = _pk.split(".")[0]
            if _p and _p not in parent_keys:
                parent_keys.append(_p)
    top_keys, top_seen = [], set()
    for k in top + bare_keys + parent_keys:
        if k and k not in top_seen:
            top_seen.add(k)
            top_keys.append(k)
    def _top_sort(k):
        try:
            return (0, int(k))
        except Exception:
            return (1, 0)
    top_keys.sort(key=_top_sort)
    # ★ #56：顶层章**只呈现章号**（章名在 PDF 解析里不可靠，见上方 docstring）。
    ordered = [("第 %s 章" % k) for k in top_keys] + out
    if not ordered:
        return ""
    out = ordered
    text = "\n".join("- " + x for x in out)
    if len(text) > cap:
        # 超预算时**保留头部若干条**并显式说明被截断（让模型知道"还有章节没列出"，
        # 而不是以为提纲就是全部 —— 这正是本次修复要消灭的那类误导）
        kept, used = [], 0
        for x in out:
            piece = "- " + x + "\n"
            if used + len(piece) > cap - 60:
                break
            kept.append(x)
            used += len(piece)
        if not kept:                      # cap 极小：至少留 1 条，别把提纲整体丢掉
            kept = out[:1]
        tail = f"- …（提纲已截断，仍有 {len(out) - len(kept)} 个章节标题未列出）"
        text = "\n".join("- " + x for x in kept) + "\n" + tail
    return text


def ctx_budget_tokens(kind: str, fallback_char_key: str, fallback: int) -> int:
    """P1-4b（2026-09-21）上下文预算取值：**占比制优先 → 绝对值 → 字符版兜底**。

    kind ∈ {'retrieval','history'}。占比键 `context.budget_{kind}_ratio` > 0 时，
    以「窗口 × 占比」为准（换模型自适应，依据调研 §4.3）；
    否则回落 T6 绝对值键 `budget_{kind}_tokens`（0 则再回落字符版键）。
    与既有「token 项填 0 回退字符版」的兼容模式同构。任何异常返回 fallback。

    ★ 2026-11-11：分母改为 **provider 真实 `context_window`**（原先恒用
      `budget_window_tokens=65536` 固定值）。口径同 `_total_budget_cap`：
      拿跟真实约束无关的固定值当分母，等于把"换模型自适应"做成了一半 ——
      窗口涨到 128K 时占比预算仍按 64K 算，检索/历史区被无谓压到一半。
      取不到 provider 窗口时才回落 `budget_window_tokens`。
    """
    try:
        from core import config as _cfg
        ratio = float(_cfg.get("context", f"budget_{kind}_ratio", 0) or 0)
        if ratio > 0:
            win = 0
            try:
                from database import get_db
                conn = get_db()
                try:
                    row = conn.execute(
                        "SELECT context_window FROM llm_providers WHERE status='active' "
                        "AND model_type<>'embedding' AND is_default=1 "
                        "ORDER BY priority DESC, id ASC LIMIT 1"
                    ).fetchone()
                    win = int((row["context_window"] if row else 0) or 0)
                finally:
                    conn.close()
            except Exception:
                win = 0
            if win <= 0:
                win = int(_cfg.get("context", "budget_window_tokens", 65536) or 65536)
            return max(16, int(win * ratio))
        return (int(_cfg.get("context", f"budget_{kind}_tokens", 0))
                or int(_cfg.get("context", fallback_char_key, fallback)))
    except Exception:
        return fallback


#: 历史裁剪标记的**唯一前缀**（2026-10-22）。
#: 为什么单独提出来做常量：标记文本本身会占 token，
#: 门禁 `verify_multiturn_context` 的 E11/M23 用「最新一条原文 token 数 > 均分份额」
#: 判断"余量回填是否生效"——若不把标记剔除，标记会把度量稀释掉，
#: 变异自证就抓不到"去掉回填"（实测：加上标记后 M23 由 PASS 转 FAIL）。
#: ⇒ 度量原文的地方一律 `content.split(HIST_CUT_MARK)[0]`。
HIST_CUT_MARK = "…（系统注："


def clip_hist_msg(content: str, max_chars: int) -> str:
    """历史消息超长时的**显式**裁剪（2026-10-22，米爸反馈「输出会被截断」）。

    真因不是 LLM 截断，是**我们自己静默硬切**（原实现 `content[:msg_max]`，msg_max=1500）：
      会话 9587 消息 4776 在库里 21628 字、章节 1.1~5 全在、结尾是完整代码块，
      `finish_reason` 近 3 天 length = 0 条；但装配历史时被切到 1500 字，
      **切点正好落在「1.2 需求条目化分析」的 `- 【m` 半个词上**。
      ⇒ 第 2 轮用户只发「继续」，模型看到一份"在需求阶段中途断掉"的报告，
        于是如实汇报「上一轮汇总报告在「需求阶段」处被截断，本轮从断点继续」，
        并把 1.2 之后**重写了一遍**（消息 4778），既费钱又让用户以为系统会截断输出。

    这与本仓既有铁律同族（「降级本身不是 bug，静默降级才是 bug」），也与
    `build_attachment_outline` 的既有处置同构：附件注入超预算时会给**章节提纲**
    + 明说"提纲已截断"，而不是让模型以为文档到那儿就结束了。

    处置：
      ① 保留头部 `max_chars` 字（预留标记位，保证标记**不会被后续 token 预算再裁掉**）；
      ② 追加**明确标记**：原文共 N 字、这是系统省略、原文并未被截断、请勿重复补写；
      ③ 追加**未显示部分的章节提纲**（≤300 字）：模型据此知道后续还有哪些章节，
         既不会把"没显示"当"缺失"，也不会重复生产已有章节。
    """
    t = content or ""
    try:
        cap = int(max_chars)
    except Exception:
        cap = 1500
    if cap <= 0 or len(t) <= cap:
        return t
    total = len(t)
    # ① 先按"未显示部分"抽章节提纲（只用省掉的那段，避免把已显示章节又列一遍）
    tail_from = max(0, cap - 200)          # 略往前取，容忍切点落在标题行中间
    heads = re.findall(r"^#{1,4}\s+\S.*$", t[tail_from:], re.M)
    outline = ""
    if heads:
        names = []
        for h in heads:
            name = h.lstrip("#").strip()
            if name and name not in names:
                names.append(name)
            if len(names) >= 12:
                break
        if names:
            outline = "\n【原文后续章节（已有内容，不是缺失）】" + " / ".join(names)

    # ② 标记写成定长短语，便于预留预算
    note = (f"\n\n{HIST_CUT_MARK}本条历史因上下文预算仅展示前 {cap} 字，**原文共 {total} 字且是完整的**，"
            f"并非被截断。请勿把未展示部分当成缺失内容去重写或补写；"
            f"若用户要求延续，请先确认要延续的具体章节。）")
    if len(outline) > 420:
        outline = outline[:420] + " …"

    head_len = max(120, cap - len(note))
    return t[:head_len] + note + outline


class HistoryMixin:
    """附件加载、历史检索、话题标注与上下文预算。"""

    def _load_doc_chunks(self, doc_id: int, fname: str = "") -> str:
        """★ B5-9：按 `doc_id` 取文档库**已解析**的 chunk 文本（供附件入模）。

        为什么需要：产物/文档库选文件时前端给的是
        `/api/documents/{doc_id}/download`（`10-chatinput.js:240`），
        而本方法原先只认 `/static/` 下的本地文件 ⇒ 附件在入口被静默丢弃。
        取**已入库的 chunk** 而不再解一遍文件：① 省一次解析；
        ② 与知识库检索口径一致（同一份内容不会"库里一份、附件里另一份"）。

        ★ 2026-11-12（米爸反馈2）补章节上下文：chunk 的 `content` 常以
        「a) ★[FR-KG-2]…」直接开头，**条款号/章节名只在 `section` 列**
        （如「11.4 扩展性要求」）⇒ 原实现只 SELECT content，注入后 AI
        看不到片段归属，用户问「第 5 章有什么要求」时连章节都对不上。
        改为 section 非空时以「section\ncontent」拼入（doc 847：54/55
         chunk 有 section）。

        返回拼接文本；取不到返回空串（调用方据此回落到 url 分支/ 记 skipped）。
        ⚠️ 只读、失败即返回空串 —— 附件取不到绝不能让整轮对话失败。
        """
        try:
            from database import db_conn
            with db_conn() as conn:
                return self._attachment_chunks_from(conn, doc_id)
        except Exception:
            return ""

    def _attachment_chunks_from(self, conn, doc_id) -> str:
        """（内部）在给定连接上拼接附件分块正文。

        ⚠️ 列名是 **`document_id`**（不是 `doc_id`）—— 写错会抛 `no such column: doc_id`，
        而调用方用 `except: return ""` 兜底 ⇒ 附件又变成"取不到" ⇒ 静默退回原路径，
        **症状与改动前完全一样**。（判据纪律：这类"查表"必须先 PRAGMA 看列名。）
        """
        rows = conn.execute(
            "SELECT content, section FROM document_chunks WHERE document_id=? "
            "ORDER BY chunk_index",
            (int(doc_id),)).fetchall()
        if not rows:
            return ""
        parts = []
        for r in rows:
            c = r[0] if not isinstance(r, dict) else (r.get("content") or "")
            sec = r[1] if not isinstance(r, dict) else (r.get("section") or "")
            if c:
                c = str(c)
                # 章节上下文（见 docstring）：条款号只在 section 列
                parts.append(f"{sec}\n{c}" if sec else c)
        return "\n".join(parts).strip()

    # ★ 2026-11-13：提纲层取用入口（薄封装）。
    #   做成方法而非让 stream.py 直接 import 模块函数 —— 各 Mixin 之间靠 `self.` 协作
    #   （`pipeline.py` 只把 Mixin 拼成类，**模块级函数不跨文件可见**，直接 import 会踩坑）。
    def _attachment_outline(self, blocks, cap: int = 0) -> str:
        """返回附件章节提纲；cap<=0 时取默认 `_ATT_OUTLINE_CAP`。抽不到标题返回 ""。"""
        try:
            return build_attachment_outline(blocks, cap or _ATT_OUTLINE_CAP)
        except Exception:
            return ""

    # ★ 2026-11-13（#56）：**待取回章节清单** —— 明确告诉模型"哪几章的正文你没拿到"。
    #   为什么必须有它（行业方案「locate-then-read」的关键在 locate 这一步）：
    #   只给「章节提纲」时，模型看到的是"文档有这些章"，但**分不清哪些章的正文已在上下文里**、
    #   哪些还没读到 ⇒ 它会保守地说"第 5/6/7 章正文缺失"（实测截图原话），
    #   却**不确定该不该调工具** ⇒ 于是回头找用户要原文。
    #   本方法用**注入边界**做确定性判据：注入的是 `att_blocks[:4]`（正文首部），
    #   落在第 4 块**之后**的顶层章 ⇒ 正文肯定没进上下文 ⇒ 必须取回。
    #   返回章号列表（如 ["5","6","7"]）；没有缺失章时返回 []。
    def _attachment_pending_sections(self, blocks, cap: int = 0) -> list:
        """返回「正文未进入注入部分」的顶层章号列表（升序，字符串形式）。

        判据（确定性，不猜）：**章节区间 vs 注入边界**。
        用 `_index_attachment_sections` 建的字符区间：某顶层章的**区间终点**超出注入
        覆盖的字符数 ⇒ 这一章的条款正文没进上下文 ⇒ 必须取回。

        ⚠️ 不能用「顶层标题行是否在注入里」判：doc 848 的**目录区**（在注入范围内）
          就列着 "5 文协议 …" ⇒ 会把第 5 章误判为「已读」⇒ 模型以为不用取（实测踩过）。
        ⚠️ 也不能用「章号是否在注入里」判：同上，章号在目录区出现过。
        ⚠️ 更不能用「子标题是否在注入里」判：doc 848 的 5.1 起点 5919 已超边界，
          但若某章的**首个小节**恰好落在边界内（如 4.2.1 在 4075、4.2.7 在 5519），
          单看首个小节会漏判 ⇒ 必须看**整章区间终点**。
        """
        if not blocks:
            return []
        from .common import _ATT_INJECT_CAP
        limit = int(cap or _ATT_INJECT_CAP)
        # 注入侧的字符口径：att_text = ("\n\n".join(att_blocks[:4]))[:cap]
        # 而索引侧的 full 口径是 "\n".join（每块去块头）⇒ 两者有微小偏差，
        # 这里用**块数**换算成保守下界：注入只覆盖前 4 块。
        # ⇒ 落在第 5 块及之后的章号一定没读到；第 4 块内再按字符细判。
        injected_blocks = 4
        # 每块在 full 口径下的累计长度
        texts = []
        for b in blocks:
            t = str(b or "")
            if t.startswith("【") and "\n" in t:
                t = t.split("\n", 1)[1]
            texts.append(t)
        bounds, acc = [], 0
        for t in texts:
            acc += len(t) + 1
            bounds.append(acc)
        # 注入覆盖到第几块：att_text 取前 4 块再截 cap ⇒ 覆盖 blocks[:4]，
        # 但若 4 块总长 > cap，实际只到 cap 字符处 ⇒ 用字符边界细判。
        covered_chars = min(limit, sum(len(t) + 2 for t in texts[:injected_blocks]))
        secs = self._index_attachment_sections(blocks) or []
        # 收集每章的最大区间终点
        end_of, keys = {}, []
        for k, _t, st, en in secs:
            if not k:
                continue
            top = k.split(".")[0]
            if top not in end_of:
                keys.append(top)
                end_of[top] = en
            else:
                end_of[top] = max(end_of[top], en)
        # 顶层章也可能没有子标题（只有裸数字行）⇒ 顶层条目自身的终点也计入
        missing = [k for k in keys if end_of[k] > covered_chars]
        def _sk(x):
            try:
                return (0, int(x))
            except Exception:
                return (1, 0)
        return sorted(missing, key=_sk)



    # ★ 2026-11-13（#56）：**会话级附件继承** —— 附件是会话资源，不该每轮重传。
    #   实测根因（会话 9571，DB 存 UTC）：
    #     · 02:49 那轮 user 消息带 attachments=[doc 848] ⇒ 提纲生效、模型知道有 5/6/7 章；
    #     · 04:26、04:41 两轮追问「再次分析上传附件的内容」时 **attachments=[]**
    #       ⇒ `_load_attachment_text` 返回空 ⇒ `_att_sections` 为空
    #       ⇒ `read_attachment_section` **工具压根没进 tools_def**（注入判据是
    #         `if getattr(self, "_att_sections", None)`）
    #       ⇒ 模型手里没有正文、也没有取正文的工具 ⇒ 只能重复「读不到第 5/6/7 章」。
    #   ⇒ 修法：追问轮**自动继承本会话历史消息上的附件**（行业通行做法：
    #     Claude/ChatGPT 的文件在会话内持续可用，不必每轮重传）。
    #   安全边界（跨用户数据泄漏是本仓红线，务必守住）：
    #     · 只从**本 conversation_id** 的 user 消息取附件 ⇒ 跨会话/跨用户取不到；
    #     · 只取**附件元数据**（url/filename/doc_id），不复制文件本体；
    #     · 本轮**显式传入**的附件优先，不与继承的合并（用户可能想换文件）；
    #     · 继承上限 `_ATT_INHERIT_MAX`（防一个会话挂几十个文件把 prompt 撑爆）；
    #     · 继承到的附件**不落库**到本轮 user 消息（避免每次追问都堆一份）。
    def _inherit_session_attachments(self, conversation_id, attachments=None) -> list:
        """返回本轮**实际生效**的附件列表：本轮显式附件优先，否则继承本会话历史附件。"""
        explicit = list(attachments or [])
        if explicit or not conversation_id:
            return explicit
        try:
            from database import get_db
            conn = get_db()
            try:
                rows = conn.execute(
                    "SELECT attachments FROM messages "
                    "WHERE conversation_id=? AND role='user' AND attachments IS NOT NULL "
                    "AND attachments NOT IN ('', '[]') "
                    "ORDER BY id DESC LIMIT 20",
                    (int(conversation_id),)).fetchall()
            finally:
                conn.close()
        except Exception:
            return []
        merged, seen = [], set()
        for r in (rows or []):
            raw = r[0] if not isinstance(r, dict) else (r.get("attachments") or "")
            if isinstance(raw, list):
                items = raw
            else:
                try:
                    items = json.loads(raw or "[]")
                except Exception:
                    items = []
            if not isinstance(items, list):
                continue
            for a in items:
                if not isinstance(a, dict):
                    continue
                key = a.get("doc_id") or a.get("url") or a.get("filename")
                if not key or key in seen:
                    continue
                seen.add(key)
                merged.append(a)
                if len(merged) >= _ATT_INHERIT_MAX:
                    return merged
        return merged

    # ★ 2026-11-13（#55）：本轮附件的**章节索引**（供 read_attachment_section 按需取正文）。
    #   为什么必须建索引而不是让模型现查：章节号 → 字符区间要在**解析时**算好，
    #   工具调用时才做是纯正则全文扫描（长文档每次调用都扫一遍，纯浪费）。
    def _index_attachment_sections(self, blocks):
        """从附件分块建章节索引 → [(章号, 标题, 起, 止)]，并缓存全文到 `_att_full_text`。

        ⚠️ 索引的字符偏移必须与 `_att_full_text` 的拼接方式**逐字一致**，否则取章会错位。
        ⇒ 两者都走同一个 `"\n".join(...)` 拼接（不额外加分隔符）。
        只认行首标题（复用 `_is_att_heading`）；首个标题之前的内容归入开篇（键 ""）。
        """
        texts = []
        for b in blocks or []:
            t = str(b or "")
            if t.startswith("【") and "\n" in t:
                t = t.split("\n", 1)[1]
            texts.append(t)
        full = "\n".join(texts)
        self._att_full_text = full
        index, base = [], 0
        for t in texts:
            # ⚠️ 必须收**块内全部**标题（与 `build_attachment_outline` 的「每块≤3 个」不同）：
            #   索引是**取章的定位依据**，漏一个标题 ⇒ 该标题到下一标题之间的内容会被
            #   并进上一节 ⇒ 要第 7 章却拿到第 6 章内容。宁可索引全收（几十条量级）。
            off = 0
            for line in t.splitlines():
                s = line.strip()
                if s and _is_att_heading(s):
                    index.append((_att_section_key(s), s, base + off))
                off += len(line) + 1     # +1 = 换行符，与 join 口径一致
            base += len(t) + 1
        out = []
        for i, (k, title, st) in enumerate(index):
            en = index[i + 1][2] if i + 1 < len(index) else len(full)
            out.append((k, title, st, en))
        self._att_sections = out
        return out

    def _read_attachment_section(self, section: str = "", doc_index: int = 1) -> dict:
        # 2026-11-30 OCR 审查（maintainability）：`doc_index` 是工具协议里的
        # **保留位**，当前实现不使用 —— `_index_attachment_sections` 会把
        # `self._att_sections` 覆盖成"最后一份附件"的章节表，多附件尚未支持。
        # 保留形参是为了不改动 tool schema 与既有调用方；语义明确写在这里，
        # 免得后来者以为传了它就能读第二份附件。
        """`read_attachment_section` 工具的实现：取本轮附件某章节正文。

        ★ 2026-11-13（#55，米爸实测截图）：上一版只补了「章节提纲」层，模型知道了
          第 5/6/7 章存在，却**没有任何工具能取到它** ⇒ 只能反过来向用户索要正文
          （原话「请把第 5、6、7 章的正文贴进来」）。提纲没有通道就是空头承诺，
          本方法补上这个通道。

        口径：
        · section 为空 ⇒ 返回章节清单（提纲），不返回全文（避免一次塞爆 token）；
        · 命中不到 ⇒ **明确说清"没有该章 + 现有章列表"**，绝不静默返回空串
          （静默空串会被模型当成"这章是空的"继续编造）；
        · 只读本轮 `self._att_sections`（由 `reset_request_state` 清零）⇒
          既不越权读别人的附件，也不额外读库。
        """
        secs = list(getattr(self, "_att_sections", None) or [])
        if not secs:
            return {"ok": False,
                    "result": "本轮没有可读取的附件正文（可能是本轮未上传附件，"
                              "或附件未被解析）。不要凭空猜测附件内容。"}
        # 章号归一化：'第6章' / '6' / '6.4' / '第 7 章 验收交付' → '6' / '6.4' / '7'
        want = _att_section_key(section) if section else ""
        if not want:
            lines = ["本轮附件的章节清单（用 section 参数指定要读的章节号）："]
            for k, title, _st, _en in secs:
                lines.append("- %s%s" % (k + " " if k else "(开篇) ", title))
            return {"ok": True, "result": "\n".join(lines)}
        # ★ 2026-11-13（#57）：**已取章节记忆** —— 取过整章后再取其子节，直接回同一份，
        #   不重跑切片。实测模型会「取整章 → 又逐个小节取一遍」（5、5.1、5.2…），
        #   每次都把整章正文再灌一遍上下文 ⇒ 上下文爆炸 + 40+ 次工具调用。
        #   记在 `self._att_fetched`（请求级，由 reset_request_state 清零）。
        _fetched = getattr(self, "_att_fetched", None)
        if not isinstance(_fetched, dict):
            _fetched = {}
            self._att_fetched = _fetched
        if want in _fetched:
            return {"ok": True,
                    "result": ("【%s 已取回】\n%s\n\n（该章正文上一轮已取回，"
                               "此处为同一份内容，**不要**再逐个小节重复调用。）"
                               % (want, _fetched[want]))}
        # ★ #57：取**子节**时，若其**父章已取回** ⇒ 直接回父章那份（子节内容已包含在内）。
        #   治"取整章 → 又逐个小节取一遍"的重复灌上下文。
        #   ⚠️ 也要覆盖「先取子节、后取父章」的反向：取过 5.1 后再取 5 ⇒ 5 的正文
        #   仍要真取（父章内容多于单个子节），但取过后不应再逐个子节重复取。
        _parent = want.split(".")[0] if "." in want else ""
        if _parent and _parent in _fetched and _parent != want:
            return {"ok": True,
                    "result": ("【%s 已取回】\n%s\n\n（父章 %s 上一轮已取回，"
                               "本小节内容已包含其中，**不要**重复调用。）"
                               % (want, _fetched[_parent], _parent))}
        # 同一章号可能有多个候选（doc 847 实测：**术语表区**的「5/6/7/8」条目与正文
        #   「5.1…5.4」共存，术语表那条会抢占顶层章号，span只有 ~100 字符）。
        #   ⇒ 顶层精确命中优先；同key 多个候选取**跨度最大**者（正文节远长于术语表条目）。
        #   ⇒ 顶层章号还要**并入其子节**（要第 5 章不能只拿到 5.1 那一小段）。
        cands = [s for s in secs if s[0] == want]
        if not cands:
            cands = [s for s in secs
                     if s[0].startswith(want + ".") or want.startswith(s[0] + ".")]
        if not cands:
            avail = "、".join(sorted({s[0] for s in secs if s[0]}) or ["(无章节结构)"])
            return {"ok": False,
                    "result": "附件里没有找到章节「%s」。现有章节：%s。"
                              "请从现有章节中选一个再试；确实需要该章内容时，"
                              "才向用户说明并索要。" % (section, avail)}
        cands.sort(key=lambda s: (0 if s[0] == want else 1, -(s[3] - s[2])))
        pick = cands[0]
        st, en = pick[2], pick[3]
        # ⚠️ doc 847 实证的硬骨头：顶层「5/6/7」**只出现在术语表区**（span ~100 字符的
        #   条目），真正的正文是「5.1…5.5」这些子节 ⇒ 按 key 精确命中会取到术语表碎片。
        #   判据：**顶层命中的内容偏短 ⇒ 回落到"其子节的合并区间"**（子节才是本章正文）。
        subs_all = [s for s in secs if s[0].startswith(want + ".")] if want else []
        # ★ #56：展示用标题 —— 顶层命中若来自**目录/术语表区**（标题是术语词条，
        #   如「5 文协议 向 LLM 提供上下文的方式」），拿它当章名会**误导模型**
        #   （以为第 5 章讲协议）。此时改用**首个真实子节标题**（如「5.1 系统架构要求」）。
        _disp_title = pick[1]
        if subs_all and (en - st) < 2000:
            _sub_titles = [s[1] for s in sorted(subs_all, key=lambda s: s[2]) if s[1]]
            if _sub_titles:
                _disp_title = "、".join(_sub_titles[:2])
        if subs_all and (en - st) < 2000:
            s0 = min(s[2] for s in subs_all)
            e0 = max(s[3] for s in subs_all)
            if (e0 - s0) > (en - st):
                st, en = s0, e0
                # ★ #56：回落子节区间时，**丢弃目录区的顶层标题行**。
                #   doc 848 实测：顶层 "5" 命中的是术语表条目「5 文协议 向 LLM 提供上下文的方式」
                #   （span 仅 76 字符）⇒ 取回正文开头挂着这句**语义完全错误**的章名
                #   ⇒ 模型据此以为"第 5 章讲协议"，而非功能要求。
                #   修法：区间起点对齐到**第一个子节的起点**（子节标题才是正文的真实起点）。
                _subs_sorted = sorted(subs_all, key=lambda s: s[2])
                if _subs_sorted and _subs_sorted[0][2] > st:
                    st = _subs_sorted[0][2]
        elif pick[0] == want:
            # 顶层本身有实质内容 ⇒ 并入落在其区间内的子节
            subs = [s for s in subs_all if s[2] >= st and s[3] <= en + 1]
            if subs:
                en = max(s[3] for s in subs)
        full = str(getattr(self, "_att_full_text", "") or "")
        body = full[st:en].strip()
        if not body:
            avail = "、".join(sorted({s[0] for s in secs if s[0]}) or ["(无章节结构)"])
            return {"ok": False,
                    "result": "章节「%s」在附件里没有正文内容（可能是目录页条目）。"
                              "现有章节：%s。请换一个章节号再试。" % (section, avail)}
        # ★ #57：记录**顶层章**已取回（子节取回则归到其父章）⇒ 后续取同一章/其子节
        #   直接复用，不再重复灌上下文。
        _memo_key = _parent if (_parent and subs_all) else want
        if _memo_key:
            _fetched[_memo_key] = body
        return {"ok": True,
                "result": "【%s %s】\n%s%s" % (
                    pick[0], _disp_title, body,
                    ("\n\n（本条已包含该章**全部**子节正文，无需再逐个小节重复调用。）"
                     if subs_all else ""))}

    def _load_attachment_text(self, attachments):
        """返回 (parsed_blocks, parsed_count, skipped_names)。parsed_blocks 为 ["[文件名]\n内容…"] 列表。

        ★ B5-9（2026-10-14 米爸报「上传附件 / 从产物中选择文件后建模，流程异常，
          没真正发起会话」）：原先只认 `/static/` 开头的 URL，其余**静默 `continue`**：

              if not url.startswith("/static/"):
                  continue# ⚠️ 不进 skipped、不留任何痕迹

          而前端**两条**入队路径给的是**不同形态**的 url：
            · `10-chatinput.js:413` 上传文件   → `/api/upload` 返回的 `r.url`（`/static/...`）✅ 能读
            · `10-chatinput.js:240` **从产物/文档库选文件** → `/api/documents/{doc_id}/download` ❌ **被丢弃**
              （有 `d.url` 时才用；否则按 doc_id 拼 download 路径 —— 那条必然落到 continue）
          ⇒ 用户看到的是「选完文件、发出去，模型说**没携带任何附件**」，
             看起来像"流程没发起"，实际是**附件在入口就被扔了、且无任何提示**。

          修法（两条，缺一不可）：
            ① 支持按 `doc_id` 直取文档库已解析的 chunk 文本（不必再解一遍文件）；
            ② **所有无法解析的附件一律进 `skipped`**（前端会显示"未消费"），
               **绝不静默丢弃** —— 静默丢弃正是"看起来没发起会话"的直接成因。
        """
        blocks, parsed, skipped = [], 0, []
        for a in attachments or []:
            if not isinstance(a, dict):
                skipped.append("附件(结构非法)")
                continue
            url = a.get("url") or ""
            fname = a.get("filename") or url.split("/")[-1] or "附件"
            doc_id = a.get("doc_id") or 0
            # ★ B5-9①：先按 doc_id 取文档库**已解析**的 chunk 文本。
            #   产物/文档库选文件走的就是这条（url 是 download 路径、文件本体不一定在 static 下）。
            if doc_id:
                _txt = self._load_doc_chunks(int(doc_id), fname)
                if _txt:
                    # ★ 2026-11-12（米爸反馈2：「从产物文档选文件发会话，只能识别封面和
                    #   章节，具体内容无法识别到」）：原实现整篇截断 `_txt[:2500]`
                    #   ⇒ 两条消费通道都只剩文档头部：
                    #     · att_text（前 4 块进 prompt）= 封面+目录；
                    #     · retrieval_att（全文召回候选池）同样只有 2500 字符
                    #       ⇒ 第 4~8 章条款**语义/词力召回根本捞不到**。
                    #   改为与 /static/ 路径**同口径**：2500 字/块、≤40 块、
                    #   块头带序号（【文件名#2】）——retrieval_att 因此覆盖全文，
                    #   中后段条款能进 attachment_hits；att_text 覆盖也扩大 4 倍。
                    for i, seg in enumerate(_txt[j:j + 2500] for j in range(0, len(_txt), 2500)):
                        # 2026-09-17 S3：解析上限维持 40（曾试降到 8，但该值决定附件语义召回候选池 retrieval_att，
                        #                 降它只省解析耗时、不省 token，故回退；token 侧改由 _ATT_INJECT_CAP 在注入点封顶）
                        if len(blocks) >= 40:
                            break
                        head = f"【{fname}】" if i == 0 else f"【{fname}#{i + 1}】"
                        blocks.append(f"{head}\n{seg}")
                    parsed += 1
                    continue
            if not url:
                # 无 url 又没取到 doc_id 文本 ⇒ 明确告知"未消费"，而不是无声消失
                skipped.append(fname + "(无可用来源)")
                continue
            path = _static_path(url)
            if path is None:
                # ★ B5-9②：不认的 URL **进 skipped**，前端会显示"未消费"
                skipped.append(fname + "(不支持的地址)")
                continue
            if not os.path.exists(path):
                skipped.append(fname)
                continue
            ext = os.path.splitext(fname)[1].lower()
            text = ""
            try:
                # 审查 #3：`image_ocr_failed` 全仓无写入方（upload_file 只产出 image_vision /
                # image_ocr，失败只进 skipped）⇒ 该值恒不出现，判断它属于死代码，已移除。
                if ext in _IMAGE_EXTS and a.get("mode") == "image_ocr":
                    text, _ocr_why = _ocr_attachment_text(path, fname)
                    if not text:
                        skipped.append(fname + "（" + _ocr_why + "）")
                        continue
                elif ext in (".txt", ".md", ".csv", ".json", ".xml", ".log", ".sysml", ".yaml", ".yml"):
                    raw = open(path, "rb").read()
                    for enc in ("utf-8", "gbk", "latin-1"):
                        try:
                            text = raw.decode(enc)
                            break
                        except Exception:
                            continue
                elif ext == ".pdf":
                    # ★ 2026-11-12（米爸反馈1/2）：原实现内联 pdfplumber **裸抽**——
                    #   ① 绕过 knowledge_pipeline.extract 的水印过滤（星网受控 PDF 的
                    #      STSong-Light 水印字符照样混进附件文本，doc 847 实证每页 432 个）；
                    #   ② 与知识库入库口径不一致（同一文件「库里一份、附件里另一份」）。
                    #   改走 extract.pdf_text_layer：复用四合一判据剔水印，但仍**只抽
                    #   文本层**（不触发 OCR——聊天轮里跑 1.4~4.7s/页 会把轮次拖死，
                    #   扫描件由入库路径兜底）。
                    from knowledge_pipeline.extract import pdf_text_layer as _pTL
                    text = _pTL(open(path, "rb").read(), max_pages=20)
                elif ext == ".docx":
                    import docx
                    d = docx.Document(path)
                    text = "\n".join(p.text for p in d.paragraphs[:300])
                elif ext == ".xlsx":
                    import openpyxl
                    # 2026-11-29 OCR 审查（medium）：read_only 模式的 workbook
                    # 持有底层文件句柄，异常时不 wb.close() 会泄漏句柄
                    #（Windows 上后续删除/覆盖该附件会报占用）。
                    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
                    try:
                        rows = []
                        for ws in wb.worksheets[:3]:
                            for row in ws.iter_rows(max_row=50, values_only=True):
                                rows.append(" | ".join(str(c) for c in row if c is not None))
                        text = "\n".join(rows)
                    finally:
                        try:
                            wb.close()
                        except Exception as _ce:      # noqa: BLE001
                            # 2026-11-29（静默兜底账本 B2）：close 失败本身不致命，
                            # 但句柄没释放 ⇒ Windows 上后续删除/覆盖该附件会报占用，
                            # 届时只有这条日志能证明「是当初没关掉」。
                            logger.debug("xlsx 句柄释放失败（可能影响该附件的后续删除）: %s", _ce)
            except Exception:
                skipped.append(fname)
                continue
            text = (text or "").strip()
            if not text:
                skipped.append(fname)
                continue
            # 全文按段分块（每块 ≤2500 字符），保证长文档后半部分同样参与检索与上下文注入
            for i, seg in enumerate(text[i:i + 2500] for i in range(0, len(text), 2500)):
                # 2026-09-17 S3：解析上限维持 40（曾试降到 8，但该值决定附件语义召回候选池 retrieval_att，
                #                 降它只省解析耗时、不省 token，故回退；token 侧改由 _ATT_INJECT_CAP 在注入点封顶）
                if len(blocks) >= 40:
                    break
                head = f"【{fname}】" if i == 0 else f"【{fname}#{i + 1}】"
                blocks.append(f"{head}\n{seg}")
            parsed += 1
        return blocks, parsed, skipped

    # ── P2 视觉通道（2026-09-21）：图片附件 → 多模态 content 块 ───────────────
    #   背景（实测）：`_load_attachment_text` 的后缀白名单**不含任何图片格式**，
    #   图片 → text="" → 落进 skipped → att_blocks=[] → prompt 里连文件名都没有
    #   → **模型从未见过图**（会话里传架构图，AI 收到的是一片空白）。
    #   本节把图片按 OpenAI 多模态 image_url 块注入 user 消息，让图真正进入模型。
    def _load_attachment_images(self, attachments, max_images=2, max_side=1280,
                                max_bytes=4194304, jpeg_quality=85):
        """把图片附件读为 OpenAI 多模态 image_url 块（base64 data URL）。

        返回 (blocks, loaded, skipped)：
          blocks  —— [{"type":"image_url","image_url":{"url":"data:image/png;base64,..."}}]
          loaded  —— 成功载入的文件名（用于在 prompt 里告知模型「有图可看」）
          skipped —— ["文件名（原因）"]，**必须留痕**（不得静默丢弃，这是本通道的纪律）

        为什么要重编码而不是直接 base64 原图：
          · 视觉 token 与**像素数**成正比、与压缩率无关 → 直接传原图（如 4000px 截图）
            会白烧几千 token，且大图对架构图这类线框内容的识别收益接近于零；
          · 统一压到长边 max_side 后再编码，token 可控、体积可控（20MB 上限的附件
            直接内联进请求体会把请求体撑爆）。
        逐图防护：路径必须落在 STATIC_DIR 下且存在 → PIL 能打开 → 重编码后 ≤ max_bytes。
        任一不满足**只跳过该图**并给出原因，不影响其他图与主链路。
        """
        blocks, loaded, skipped = [], [], []
        try:
            import io as _io
            import base64 as _b64
            from PIL import Image
        except Exception as e:
            return blocks, loaded, ["（图片能力不可用：缺少 Pillow）"] if attachments else []
        cap = max(0, int(max_images or 0))
        for a in attachments or []:
            if len(blocks) >= cap:
                break
            url = (a.get("url") or "") if isinstance(a, dict) else ""
            fname = (a.get("filename") or url.split("/")[-1] or "附件") if isinstance(a, dict) else "附件"
            if os.path.splitext(fname)[1].lower() not in _IMAGE_EXTS:
                continue  # 非图片附件归文本通道处理，不算「被跳过」
            if isinstance(a, dict) and a.get("mode") == "image_ocr":
                continue  # OCR 文本通道已消费，避免同一张图既进正文又进多模态（双份注入）
            path = _static_path(url)
            if path is None:
                skipped.append(f"{fname}（附件地址非 /static/ 或越界，无法定位落盘副本）")
                continue
            if not os.path.exists(path):
                skipped.append(f"{fname}（落盘副本不存在）")
                continue
            try:
                with Image.open(path) as im:
                    im.load()
                    w0, h0 = im.size
                    has_alpha = im.mode in ("RGBA", "LA") or (
                        im.mode == "P" and "transparency" in im.info)
                    if max(w0, h0) > max_side:  # 等比缩小（视觉 token ∝ 像素数）
                        r = float(max_side) / float(max(w0, h0))
                        im = im.resize((max(1, int(w0 * r)), max(1, int(h0 * r))))
                    buf = _io.BytesIO()
                    if has_alpha:  # 有透明通道一律 PNG，避免 JPEG 把透明压成黑底
                        im.convert("RGBA").save(buf, format="PNG", optimize=True)
                        mime = "image/png"
                    else:
                        im.convert("RGB").save(buf, format="JPEG",
                                               quality=int(jpeg_quality or 85), optimize=True)
                        mime = "image/jpeg"
                    raw = buf.getvalue()
            except Exception as e:
                skipped.append(f"{fname}（图片解码/编码失败：{type(e).__name__}）")
                continue
            if len(raw) > max_bytes:
                skipped.append(f"{fname}（重编码后 {len(raw) // 1024}KB 超过 {max_bytes // 1024}KB 上限）")
                continue
            blocks.append({"type": "image_url",
                           "image_url": {"url": f"data:{mime};base64," + _b64.b64encode(raw).decode("ascii")}})
            loaded.append(fname)
        return blocks, loaded, skipped

    def _prepare_attachment_vision(self, attachments, provider_id=None, conn=None):
        """视觉通道统一入口：决定「这次要不要把图片喂给模型」，并给出**可审计留痕**。

        返回 (blocks, info)：
          blocks —— 可直接并入 user 消息的多模态块（不需要时为空列表）
          info   —— 留痕字典（并入 attachments_info.vision，随响应可见）：
                    enabled / provider_vision / reason / loaded / skipped / images

        三重条件**全满足**才注入（任一不满足 → 不注入，但逐条写明原因）：
          ① `vision.enabled` = true（总开关，默认 false）
          ② 所选 provider 标了视觉能力（`llm.provider_supports_vision`）
          ③ 附件里确实有图片文件

        纪律：条件不满足时**绝不静默**。老实现是把图片塞进 skipped 就完事（连"为什么"都没有），
        本通道必须把原因写进 info 落进响应——否则「图没生效」与「模型看图了但没看懂」
        在现象上无法区分（同族教训：静默兜底会把真故障藏起来）。
        """
        info = {"enabled": False, "provider_vision": False, "reason": "",
                "loaded": [], "skipped": [], "images": 0}
        try:
            imgs = [a for a in (attachments or [])
                    if isinstance(a, dict)
                    and os.path.splitext(a.get("filename") or a.get("url") or "")[1].lower() in _IMAGE_EXTS]
            if not imgs:
                return [], info
            info["images"] = len(imgs)
            from core import config as _cfg
            enabled = bool(_cfg.as_bool("vision", "enabled", False))
            info["enabled"] = enabled
            from llm import resolve_provider_cfg, provider_supports_vision
            cfg = resolve_provider_cfg(provider_id, conn=conn)
            vision_ok = provider_supports_vision(cfg)
            info["provider_vision"] = vision_ok
            if not enabled:
                info["reason"] = "视觉通道未启用（配置 vision.enabled=false）"
                info["skipped"] = [f"{a.get('filename') or '图片'}（{info['reason']}）" for a in imgs]
                return [], info
            if not vision_ok:
                _who = cfg.get("name") or (f"provider#{cfg.get('id')}" if cfg.get("id") else "默认模型")
                info["reason"] = (f"当前模型未声明图像输入能力（{_who}；"
                                  "需 model_type=vision 或 tags 含 vision）")
                info["skipped"] = [f"{a.get('filename') or '图片'}（{info['reason']}）" for a in imgs]
                return [], info
            blocks, loaded, skipped = self._load_attachment_images(
                imgs,
                max_images=int(_cfg.get("vision", "max_images", 2) or 2),
                max_side=int(_cfg.get("vision", "max_side", 1280) or 1280),
                max_bytes=int(_cfg.get("vision", "max_bytes", 4194304) or 4194304),
                jpeg_quality=int(_cfg.get("vision", "jpeg_quality", 85) or 85))
            info["loaded"] = loaded
            info["skipped"] = skipped
            info["reason"] = f"已注入 {len(blocks)} 张" if blocks else "图片均未能载入（见 skipped）"
            return blocks, info
        except Exception as e:
            info["reason"] = f"视觉通道异常（已降级为不注入）：{type(e).__name__}: {e}"
            try:
                logger.warning("[vision] %s", info["reason"])
            except Exception:
                pass
            return [], info

    # ── 会话历史注入 v2：话题感知组装（P0+P1，替代纯时间窗口）──
    #   ① 当前话题原文段（最近 N 条）+ 上一话题切换边界（2 条）→ 原文逐字
    #   ② 语义拉回：与当前输入相关、未被原文注入的历史片段（top-k 原文，解决切回旧话题）
    #   ③ 其他话题：分话题独立摘要（scope=topic:{label}，消除混合摘要稀释，缓存复用）
    #   预算驱动：①占 50% → ②到 75% → ③剩余（不足则低优先级停，不送全量）
    #   话题打标失败/无话题 → 回退 _load_history_legacy（三层窗口）
    #   P1-8（2026-10-01）「输入/输出都按相关性评估」三处收口：
    #     · ① 由「吃满为止」改**均分份额**（防单条长输出独占，用户输入不再被挤成残句）；
    #     · `used_ids` 只记**真正注入**的（旧写法的「被考虑过」会让消息彻底消失）；
    #     · ② 分角色配额（user/assistant 各有名额）+ 块头带轮次/角色 + 丢弃与当前输入逐字重复的块。
    def _load_history(self, conversation_id, limit=None, cur_input=None):
        from core import config as _cfg
        msg_max = int(_cfg.get("context", "history_msg_max_chars", 0))
        summary_chars = int(_cfg.get("context", "history_summary_chars", 800))
        cur_max = int(_cfg.get("context", "topic_current_max_msgs", 20))
        boundary = int(_cfg.get("context", "topic_boundary_keep", 2))
        pull_topk = int(_cfg.get("context", "topic_retrieve_topk", 6))
        pull_th = float(_cfg.get("context", "topic_retrieve_threshold", 0.18))
        # P1-8（2026-10-01）历史（输入/输出）相关性召回收口 —— 三个新旋钮
        pull_per_role = int(_cfg.get("context", "topic_retrieve_per_role_cap", 5))
        raw_min_share = int(_cfg.get("context", "history_raw_min_share_tokens", 96))
        drop_echo = _cfg.as_bool("context", "topic_retrieve_drop_echo", True)
        # P0-6（2026-09-30）：会话产物摘要块。多轮上下文此前只有「消息」一种载体 ——
        # sysml_versions / artifacts 里的产物**没有任何注入通道**（全仓读它们的生产代码
        # 只有 agent/utils.py，且全在归档写入路径）。实测会话 514 第 2 轮因此把第 1 轮
        # 建好的需求模型当成不存在。无产物 → _digest 为空列表 → 返回值与改动前逐字一致。
        _digest = []
        try:
            # 2026-11-29（ocr scan high）：连接生命周期交给 db_conn() ——
            # 原来 `conn.close()` 写在 `_tag_topics` 之后，它抛错就直接漏一条连接
            # （且异常被外层吞成"空历史"）。db_conn 保证 commit/rollback/close 必达。
            from database import db_conn
            with db_conn() as conn:
                rows = conn.execute(
                    "SELECT id, role, content FROM messages WHERE conversation_id=? "
                    "AND role IN ('user','assistant') ORDER BY id", (conversation_id,)).fetchall()
                topics = self._tag_topics(conn, conversation_id)
                try:
                    from agent.session_artifacts import build_digest
                    _dgt = build_digest(conn, conversation_id)
                    if _dgt:
                        _digest = [{"role": "system", "content": _dgt}]
                except Exception:
                    _digest = []
        except Exception:
            return []
        if not rows:
            return _digest
        # ★ 2026-10-22：原 `(r["content"] or "")[:msg_max]` 是**静默硬切** ——
        #   切点落在标题/词中间时，模型会以为上一轮输出就到那儿结束了，
        #   于是「继续」被它演成"从断点补写"，把后半篇重写一遍。改用显式裁剪。
        msgs = [{"id": r["id"], "role": r["role"], "content": clip_hist_msg(r["content"], msg_max),
                 "topic": topics.get(r["id"], "")} for r in rows]
        if not any(m["topic"] for m in msgs):  # 打标失败 → 回退旧三层窗口
            return _digest + self._load_history_legacy(conversation_id, limit)
        # 按话题顺序分组（保持原顺序）
        groups = []
        for m in msgs:
            t = m["topic"]
            if groups and groups[-1]["topic"] == t:
                groups[-1]["msgs"].append(m)
            else:
                groups.append({"topic": t, "msgs": [m]})
        # 当前话题判定：当前输入未落库（execute 先回复后落库），不能用最后一组；
        # 用当前输入与各组代表向量相似度匹配（真 embedding 优先，dense 阈值独立量纲；
        # bigram 降级：≥0.12 取最佳组 → 切回旧话题时命中旧组；否则视为新话题取最后一组兜底）
        from collections import Counter
        from services.knowledge_engine import VectorEngine
        _ve = VectorEngine()
        cur_group = groups[-1]
        if cur_input:
            best_g, best_s = None, 0.0
            dense_th = float(_cfg.get("context", "topic_group_match_dense", 0.30))
            # dense：每组代表 = 段首 3 条消息（各截 200 字）拼接，与当前输入同批向量化
            reprs = [" ".join((m["content"] or "")[:200] for m in g["msgs"][:3]) for g in groups]
            scores, backend = self._semantic_scores(reprs, cur_input)
            if backend == "dense":
                for g, s in zip(groups, scores):
                    if s > best_s:
                        best_s, best_g = s, g
                if best_g is not None and best_s >= dense_th:
                    cur_group = best_g
            else:  # bigram 降级：段内全部消息 bigram 累加为段代表向量
                qv = _ve._vector(cur_input)
                for g in groups:
                    tv = Counter()
                    for m in g["msgs"]:
                        tv.update(_ve._vector(m["content"]))
                    s = _ve._cosine(qv, tv) if tv else 0.0
                    if s > best_s:
                        best_s, best_g = s, g
                if best_g is not None and best_s >= 0.12:
                    cur_group = best_g
        raw_list = []
        pull_blocks = []
        sum_blocks = []
        used = 0
        # T6：预算改 token 驱动（budget_history_tokens 优先，旧字符配置兜底）
        # P1-4b：改为占比制优先（context.budget_history_ratio > 0 时按窗口比例算）
        from core.token_counter import count_tokens as _ct
        budget_tok = ctx_budget_tokens("history", "budget_history_chars", 3000)
        raw_cap = int(budget_tok * 0.5)
        pull_cap = int(budget_tok * 0.75)

        def _mark_budget_cut(text, full_len):
            """token 预算裁剪后补标记 —— 同一病灶的第二道：这一层**也在静默切**。
            实测：msg_max=1500 先切一刀，`_clip(share)` 可能再切到几百字，
            若不带标记，模型同样会把"被预算切掉"当成"上一轮输出就到这儿结束"。"""
            if not text or len(text) >= full_len:
                return text
            return text + f"\n{HIST_CUT_MARK}此处因上下文预算省略原文 {full_len - len(text)} 字，原文完整、并非截断）"

        def _clip(text, cap_tokens):
            """按 token 上限裁剪文本（字符比例逼近，中英混排近似）。"""
            if not text or _ct(text) <= cap_tokens:
                return text
            ratio = max(len(text) / max(_ct(text), 1), 0.5)
            cut = text[:int(max(cap_tokens, 16) * ratio)]
            for _ in range(2):
                if _ct(cut) <= cap_tokens:
                    return _mark_budget_cut(cut, len(text))
                cut = cut[:int(len(cut) * cap_tokens / max(_ct(cut), 1))]
            return _mark_budget_cut(cut, len(text))

        def push_raw(m, share, abs_cap=None):
            """把一条消息按额度压进 raw_list。

            `abs_cap`：本条可用的**绝对上限**（用于按角色预分预算），None = 全预算 raw_cap。
            """
            nonlocal used
            if not m["content"]:
                return
            room = (raw_cap if abs_cap is None else min(raw_cap, abs_cap)) - used
            if room <= 0:
                return
            # 每条**最多** share：这才是「装几条」与「装多长」的分离点（见下方均分说明）
            c = _clip(m["content"], min(share, room))
            if not c:
                return
            raw_list.append({"role": m["role"], "content": c, "id": m["id"]})
            used += _ct(c)

        # ① 当前话题原文（最近 cur_max 条）：**均分份额**填充，防被单条长输出吃满。
        #   P1-8 实测（真库 conv=514，raw_cap=1000 tok）：旧实现「newest-first 吃满为止」⇒
        #   最新一条 4843 字符的助手回复独占 994 tok，紧接着的**最新用户输入**只拿到
        #   `max(1000-994,16)=16` tok（残句「按上述方案落地：在既有」），更早 3 条用户输入
        #   整条消失 —— 而用户输入才是「意图与约束」的载体（它们是短文本，本来就几乎不占预算）。
        #   均分后 8 条各得 raw_cap//n（≥ min_share）⇒ 近 N 轮连续可见；
        #   用不完的余量自然流向 ② 相关性通道（按相关度挑出来的内容更该吃预算）。
        _tail = list(cur_group["msgs"][-cur_max:])
        _bnd = []
        # 切换边界：当前组很短（正在切换话题）时补其前一组最后 boundary 条原文，保证语义连续
        if len(cur_group["msgs"]) <= 2 and cur_group is not groups[0]:
            gi = groups.index(cur_group)
            _bnd = list(groups[gi - 1]["msgs"][-boundary:])
        # P1-18：keep-last-N 轮（跨话题）verbatim —— 话题快速切换时，最近 N 轮不因话题边界被压成摘要。
        #   默认 4 = 最近 4 轮跨话题 verbatim（标定见 tmp/mt_ctx/probe_keep_n_calib.py：真库 4 会话回放，
        #   keep_n ≤ 6 保留率 100%、>6 因 raw_cap=50% 预算吃紧开始下降，故取 4 兼顾保留与预算）；
        #   置 0 = 关闭（回到「只 keep 当前话题」旧行为）。
        #   ⚠️ 只补**跨话题**的消息：当前话题内的最近消息已由 _tail 负责，若无条件把最近 N 轮全拉进来，
        #      单一话题会话的 raw_list 会被塞进「当前话题更早的消息」，破坏 _tail 的近因窗口语义（实测
        #      verify_multiturn_context E1/E2 因此失效）。
        _keep_n = int(_cfg.get("context", "keep_last_n_turns", 4))
        _keep_msgs = []
        if _keep_n > 0:
            _uidx = [i for i, m in enumerate(msgs) if m["role"] == "user"]
            if _uidx:
                _start = _uidx[-_keep_n] if len(_uidx) >= _keep_n else _uidx[0]
                _tail_ids = {m["id"] for m in _tail}
                _keep_msgs = [m for m in msgs[_start:]
                              if m["topic"] != cur_group["topic"] and m["id"] not in _tail_ids]
        # 合并候选按 id 升序去重（时间序）；单一话题下 _keep_msgs 空 → 严格等于旧 _bnd+_tail（零漂移）
        _cand = {}
        for m in (_keep_msgs + _bnd + _tail):
            _cand[m["id"]] = m
        _rcands = [_cand[k] for k in sorted(_cand)]
        # 两级分配：① 先按「人均份额」保**条数**（谁也不许独占）；② 余量再回填给被截断的
        #   （见下方第二轮）。只做 ① 会把短会话里唯一那条长回复白切一半；只做「吃满为止」
        #   就是本批要修的病灶。两者组合才同时满足「条数覆盖」与「不浪费」。
        _share = max(raw_min_share, raw_cap // max(len(_rcands), 1))
        # ★ 2026-10-27（截断清单 P0-A3）：**user / assistant 分级 + 角色优先两轮**。
        #   ① 分级：用户输入是「意图与约束」的唯一载体，且天然短文本；助手回复可达数万字。
        #      共用份额时，一条 12,476 字的「贴 V2 代码要求校验」会被切到 1,500（丢 88%），
        #      模型只看到代码前 12% ⇒ 校验类任务必然失败（真库 msg 4761 实测）。
        #   ② 优先：原先单纯 newest-first 交错分配，老的大段用户输入只能捡剩余额度
        #      （实测该条仍只进 4,815 字）—— 助手刚写的几段叙述反而先占掉预算。
        #      现在先给 user 一轮（封顶 raw_cap 的 75%，给 assistant 留 25% 防"助手结论全消失"），
        #      再给 assistant 一轮（按人均份额）。两轮内部仍 newest-first（预算真不够时优先保最新）。
        #   ③ 顺序：两轮 append 会打乱时间序 ⇒ 结束后按消息 id 重排（不改内容、只还原顺序）。
        #   所有裁剪都走 `_clip` ⇒ 必带「此处因上下文预算省略 N 字」标记，不静默。
        _user_share = max(_share, int(raw_cap * 0.6))
        _user_cap = int(raw_cap * 0.75)
        for m in reversed([x for x in _rcands if x["role"] == "user"]):
            push_raw(m, _user_share, abs_cap=_user_cap)
        for m in reversed([x for x in _rcands if x["role"] != "user"]):
            push_raw(m, _share)
        raw_list.sort(key=lambda x: x.get("id") or 0)   # 还原时间顺序（后文回填按"倒序=最新优先"）
        # 第二轮：把**没用完**的额度回填给被截断的条目（newest-first，上不封顶至原文全长）。
        # 理由：① 的额度就是 50%（`raw_cap`），不用满等于把预算白扔；② 的额度是**另外**的 25%
        #   （`pull_cap = 75%`），① 用满后 ② 仍有 500 tok（约 3 条 300 字符片段），不是被 ① 抢走。
        # 实测两种取法的差别（真库 8 会话）：带回填 ① 用满 1000 tok、user 覆盖 36.2%；
        #   不回填 ① 只用 752 tok、user 覆盖 40.4%（② 多出 1 块）—— 差 1 块换「最新一条原文
        #   从 125 tok 涨到 ~370 tok」，取带回填（额度语义与设计一致，且不浪费）。
        if used < raw_cap and raw_list:
            _rmap = {m["id"]: m for m in _rcands}
            for _i in range(len(raw_list) - 1, -1, -1):   # raw_list 已时间序 ⇒ 倒序=newest-first
                _room = raw_cap - used
                if _room < raw_min_share:
                    break
                _src = _rmap.get(raw_list[_i].get("id"))
                if _src is None:
                    continue
                _cur_tok = _ct(raw_list[_i]["content"])
                _full = _src["content"] or ""
                if _ct(_full) <= _cur_tok:
                    continue                              # 本来就没被截断
                _c2 = _clip(_full, min(_ct(_full), _cur_tok + _room))
                _new_tok = _ct(_c2)
                if _new_tok > _cur_tok:
                    raw_list[_i]["content"] = _c2
                    used += _new_tok - _cur_tok
        used_ids = {m["id"] for m in raw_list if m.get("id")}
        # ⚠️ 此处**不得**再写 `used_ids.update(cur_group["msgs"][-cur_max:])`。
        #   那是「被考虑过」而非「已注入」。旧写法把因预算不足没进去的消息也标成已用
        #   ⇒ 它们既不在①原文、也不在②相关性拉回 ⇒ **彻底消失**。铁证（真库）：
        #   conv=1 里相似度 **0.988** 的用户输入、conv=325 里 **0.927** 的那条，都是这么丢的
        #   —— 被吞掉的恰恰是最该被拉回的内容。
        # ② 语义拉回（query=当前输入+当前话题，排除已注入原文；同话题域加权）
        query = f"{cur_input or ''} {cur_group['topic']}"
        rest = [m for m in msgs if m["id"] not in used_ids]
        # 逐字重复当前输入的历史消息 → **不参与相关性评估**（零信息量：模型当前输入里已有）。
        # 实测（真库 conv=1）：两条 13 字符的追问以 **0.988** 的高分占据拉回槽位，
        # 内容与当前输入一字不差 —— 高相似度 ≠ 有信息量。
        # ⚠️ 必须在**候选层**过滤，不能只丢块：它分数最高，先占掉一个配额槽再被丢弃，
        #    等于白瞎一个名额（把过滤放在这里，配额才算给了真有内容的片段）。
        _echo = re.sub(r"\s+", "", cur_input or "")
        if drop_echo and _echo:
            rest = [m for m in rest if re.sub(r"\s+", "", m.get("content") or "") != _echo]
        pulled = self._search_history(rest, query, pull_topk, pull_th,
                                      cur_topic=cur_group["topic"], per_role_cap=pull_per_role)
        # 轮次表（user 消息序号 = 轮次）：拉回块必须能被回指到「第几轮的谁说的」，
        # 而不是一句无出处的「相关历史片段」（延续 §7「可追溯」纪律）。
        _turn_of, _t = {}, 0
        for m in msgs:
            if m["role"] == "user":
                _t += 1
            _turn_of[m["id"]] = _t
        for p in pulled:
            if used >= pull_cap or not p["content"]:
                break
            c = _clip(p["content"], max(pull_cap - used, 16))
            if not c:
                continue
            head = "【相关历史片段（第 %d 轮 · %s，相关度 %s）】" % (
                _turn_of.get(p["id"], 0), "用户" if p.get("role") == "user" else "助手", p["score"])
            pull_blocks.append({"role": "system", "content": head + "\n" + c})
            used += _ct(c) + _ct(head)
        # ③ 其他话题分话题摘要（剩余预算，低优先级不足则停；排除当前话题组避免重复）
        for g in groups:
            if g is cur_group:
                continue
            if used >= budget_tok:
                break
            seg = [m for m in g["msgs"] if m["id"] not in used_ids]
            if not seg:
                continue
            s = self._history_summary(conversation_id, f"topic:{g['topic'][:40]}", seg, summary_chars)
            if not s:
                continue
            c = _clip(s, max(0, budget_tok - used))
            if not c:
                break
            sum_blocks.append({"role": "system", "content": f"【话题：{g['topic']} 摘要】\n{c}"})
            used += _ct(c)
        # 输出按时间序：会话产物摘要（最稳定的事实）→ 话题摘要（最老）→ 拉回（中间）
        # → 当前话题原文（最近，紧邻当前输入）
        return _digest + sum_blocks + pull_blocks + raw_list

    def _tag_topics(self, conn, conversation_id):
        """会话消息话题打标（惰性全量重算+回写 messages.topic，规则确定性）。
        相邻用户消息与「当前话题段代表向量」（段内全部消息 bigram 累加）余弦 < 阈值 → 话题切换
        （以承接词开头则继承当前话题）；助手消息继承前一条用户消息话题并并入段代表向量。
        返回 {message_id: topic}。
        """
        from collections import Counter
        from core import config as _cfg
        from services.knowledge_engine import VectorEngine
        threshold = float(_cfg.get("context", "topic_sim_threshold", 0.15))
        label_chars = int(_cfg.get("context", "topic_label_chars", 14))
        rows = conn.execute(
            "SELECT id, role, content, topic FROM messages WHERE conversation_id=? AND role IN ('user','assistant') "
            "ORDER BY id", (conversation_id,)).fetchall()
        if not rows:
            return {}
        mapping = {r["id"]: (r["topic"] or "") for r in rows}
        # 无未打标消息 → 直接复用
        if all(t for t in mapping.values()):
            return mapping
        ve = VectorEngine()
        # 延续词：承接式追问继承当前话题；回指词（刚才/前面/之前）不在此列，
        # 其与段代表向量相似度低时自然开新话题 → 语义拉回负责把回指的历史原文拉回
        # 2026-09-29（用户五轮反馈1）：补"重试/重跑/重新/再来"——任务终止/失败后用户打"重试"，
        # 若按新话题切走，当前话题原文就只剩"重试"两个字，AI 表现为"不知道之前做了什么"。
        carry = TOPIC_CARRY_WORDS   # P1-4：单一来源，见 common.py（与 _is_topic_switch 共用）
        cur_topic = ""
        topic_vec = None  # 段代表向量（段内消息 bigram 累加，随对话增长）
        last_user_id = None
        for r in rows:
            content = (r["content"] or "").strip()
            if r["role"] == "user":
                vec = ve._vector(content) if content else None
                if topic_vec is None:
                    cur_topic = content[:label_chars] or "话题1"
                    topic_vec = Counter(vec) if vec else Counter()
                elif vec is not None:
                    sim = ve._cosine(vec, topic_vec)
                    # 切换需「相似度低 + 无共同 bigram 词」双重条件：短承接句（仅 1 个共享业务词）
                    # 相似度天然低但语义承接（如"链路余量校核"承接"链路预算"），默认偏不切，
                    # 宁多合并（靠语义拉回兜底）也不误切
                    shared = bool(set(vec.keys()) & set(topic_vec.keys()))
                    if is_topic_switch(sim, shared, content.startswith(carry), threshold):
                        cur_topic = content[:label_chars] or cur_topic
                        topic_vec = Counter(vec)  # 新话题段
                    else:
                        topic_vec.update(vec)  # 承接：并入段代表
                last_user_id = r["id"]
            else:  # assistant 继承前一条用户消息话题，并入段代表
                cur_topic = mapping.get(last_user_id, cur_topic) if last_user_id is not None else cur_topic
                if topic_vec is not None:
                    topic_vec.update(ve._vector(content))
            mapping[r["id"]] = cur_topic
            conn.execute("UPDATE messages SET topic=? WHERE id=?", (cur_topic, r["id"]))
        conn.commit()
        return mapping

    def _is_topic_switch(self, conversation_id, user_input, _max_msgs: int = 40) -> bool:
        """P1-4 L2：本轮输入是否**换了话题**（决定 `_merge_slots` 是否丢弃历史槽位）。

        取段：本轮消息尚未落库（execute/stream 是**先回复后落库**），无法走 `_tag_topics`
        的全量循环 → 取**最后一个已打标话题段**作为当前话题。

        ⚠️ 判据**不直接复用** `_tag_topics` 的两个条件，实测理由（都是踩过才写的）：
          ① `_tag_topics` 的「段代表向量」是**全段 user+assistant 累加**且随对话无限增长
             —— 实测 conv=514 达 7879 个 bigram，于是「无共同 bigram」条件对**任何**输入
             恒为假（异话题句也命中 '分析'/'报告'/'项目' 等泛词）→ 判据永不触发。
             佐证：该会话全程只被分成 **1 个**话题段（不同话题的消息混在同段）。
          ② 复用 `context.topic_sim_threshold=0.15` 也不行：该阈值是在**大词袋**下标定的，
             同话题句被稀释到 0.09~0.19 → 实测**误切 4/7**（把追问轮的对象清掉）。
        故改为：**只累加段内 user 消息**（词袋 ~310，不随 assistant 长文膨胀）+
        独立键 `slots.topic_switch_threshold`。标定见 `tmp/mt_ctx/calib2_variants.py`
        （conv=514 真实段 + 8 同话题 / 8 异话题样本，四种构造对比）:

            构造         同话题区间           异话题区间           间隙比  词袋
            A 全段累加   [0.0922, 0.1889]   [0.0000, 0.0475]   1.94x  7879
            C user 累加  [0.1342, 0.4813]   [0.0000, 0.0350]   3.83x   310   ← 采用

        取 0.08（落在 C 的分离带 (0.0350, 0.1342) 内）：8/8 同话题不切、8/8 异话题切。

        任何异常 / 无历史 / 未打标 → False（**保守：不重置**）。
        宁可多留（有上限兜底），也不因判据抖动把追问轮的对象清掉。
        """
        try:
            if not conversation_id or int(conversation_id) <= 0:
                return False
            txt = (user_input or "").strip()
            if not txt:
                return False
            from core import config as _cfg
            if not bool(_cfg.get("slots", "reset_on_topic_switch", True)):
                return False
            # 独立于 `context.topic_sim_threshold`（0.15）—— 那个阈值对应「全段累加」的
            # 大词袋；本判据用「段内 user 消息累加」，标定见方法 docstring。
            threshold = float(_cfg.get("slots", "topic_switch_threshold", 0.08))
            _ref_n = int(_cfg.get("slots", "topic_ref_msgs", 10) or 10)
            conn = get_db()
            try:
                rows = conn.execute(
                    "SELECT id, role, content, topic FROM messages "
                    "WHERE conversation_id=? AND role IN ('user','assistant') "
                    "ORDER BY id DESC LIMIT ?",
                    (int(conversation_id), int(_max_msgs))).fetchall()
            finally:
                conn.close()
            rows = list(reversed(rows))
            if not rows:
                return False
            # ⚠️ 尾部的消息**可能尚未打标** —— `_tag_topics` 是**惰性全量重算**（全部已打标
            #   才直接复用），而落库与打标之间存在窗口：实测 conv=514 最后 4 条
            #   （3010~3013，正是最近一轮）topic 为空。若直接取 `rows[-1]["topic"]`，
            #   判据在这些会话上**恒为 False**（换了话题也不重置），整个 L2 形同未接。
            #   故取**最后一条已打标**消息的 topic 作为当前话题，其后的未打标消息
            #   并入该段（它们是当前话题的延续，内容同样计入代表向量）。
            k = None
            for i in range(len(rows) - 1, -1, -1):
                if (rows[i]["topic"] or ""):
                    k = i
                    break
            if k is None:
                return False   # 整段都没打过标 → 保守不重置
            last_topic = rows[k]["topic"]
            # 只取 **user** 消息：话题由用户说的话定义；assistant 的长篇产出混进来会把
            # 词袋从 ~300 撑到 ~8000，既稀释相似度又让「无共同 bigram」恒真（见 docstring）。
            seg = [rows[i]["content"] or "" for i in range(k + 1, len(rows))
                   if rows[i]["role"] == "user"]
            for i in range(k, -1, -1):
                if (rows[i]["topic"] or "") != last_topic:
                    break
                if rows[i]["role"] == "user":
                    seg.append(rows[i]["content"] or "")
            seg.reverse()
            seg = seg[-_ref_n:]   # 段内最近 N 条 user 消息（词袋规模稳定）
            from collections import Counter
            ve = VectorEngine()
            topic_vec = Counter()
            for c in seg:
                topic_vec.update(ve._vector(c))
            if not topic_vec:
                return False
            vec = ve._vector(txt)
            if not vec:
                return False
            sim = ve._cosine(vec, topic_vec)
            # use_shared=False：标定集上「仅相似度」已 8/8 + 8/8 完全分离；再加 shared 条件
            # 只会带来漏切风险（`_tag_topics` 加它是因为它的词袋大到 shared 恒真、需要额外约束，
            # 此处词袋小、无此问题）。
            return bool(is_topic_switch(sim, True, txt.startswith(TOPIC_CARRY_WORDS),
                                        threshold, use_shared=False))
        except Exception:
            return False

    def _semantic_scores(self, texts, query):
        """统一语义出口：真 embedding（texts+query 同批向量化保维度一致）→ bigram 降级。

        返回 (scores, backend)：backend='dense' 时 scores 与 texts 对齐（embedding 余弦 0~1）；
        否则 (None, 'bigram')，调用方走 VectorEngine bigram 打分。
        embedding.enabled=False（Mock/离线确定性）强制 bigram；Embedder 自带 probe/query 缓存。
        """
        try:
            from core import config as _cfg_s
            if not _cfg_s.as_bool("embedding", "enabled", True):
                return None, "bigram"
            if not query or not texts:
                return None, "bigram"
            from knowledge_pipeline import Embedder
            from database import get_db
            conn = get_db()
            try:
                ed = Embedder(conn)
            finally:
                conn.close()
            all_texts = list(texts) + [query]
            vecs, version = ed.embed_with_version(all_texts, batch_size=0)
            if version != "openai-compat" or not vecs or len(vecs) != len(all_texts):
                return None, "bigram"
            import math as _math
            qv = vecs[-1]
            qn = _math.sqrt(sum(x * x for x in qv)) or 1.0
            scores = []
            for v in vecs[:-1]:
                if not v or len(v) != len(qv):
                    scores.append(0.0)
                    continue
                vn = _math.sqrt(sum(x * x for x in v)) or 1.0
                scores.append(sum(a * b for a, b in zip(qv, v)) / (qn * vn))
            return scores, "dense"
        except Exception:
            return None, "bigram"

    def _search_history(self, msgs, query, topk=6, threshold=0.15, cur_topic="", per_role_cap=0):
        """会话内语义拉回：真 embedding 优先（同批向量化余弦），bigram 降级。

        dense 路：embedding 余弦独立量纲，阈值用 topic_retrieve_threshold_dense；
        话题域加权不再需要（稠密向量对措辞差异鲁棒，query 已拼当前话题文本）。
        bigram 路：余弦打分 + 话题域加权（候选 topic 与当前话题 ts≥0.2 加 0.25*ts，
        补偿细节词在长 query 中被稀释）；候选截最近 120 条控 embedding 成本。

        `per_role_cap`（P1-8，默认 0=不限制，回调方传 3）：**输入/输出分角色配额**。
        为什么必须分：短文本在余弦打分上系统性偏高（模长归一化后语义方向更"纯"）——
        实测（真库）13 字符的追问得 **0.988**、4 字符的「继续优化」得 0.66，而助手历轮的
        数千字结论只有 0.5~0.6。修好 `used_ids` 后 conv=1 的混合 top-6 **全是 user**，
        助手此前产出的结论/版本一条都进不来 —— 那既不是「相关性评估」也不符合
        「输入、输出都应被评估」的要求。配额后：先各取 ≤cap，**名额未满再按分数补齐**
        （单角色场景不因配额减产）。返回项带 `role`，调用方据此拼可追溯块头。
        """
        # 2026-11-30 OCR 审查（maintainability）：原同时导入 `_cfg` 与 `_cfg_s`，
        # 前者本函数内从未使用（只用 `_cfg_s`）⇒ 去掉，避免误读为"有两套配置口径"。
        from core import config as _cfg_s
        cands = [(m, (m.get("content") or "")[:400]) for m in msgs if (m.get("content") or "")[:400]]
        if not query or not cands:
            return []
        cands = cands[-120:]  # 成本护栏：拉回只需 top-k，候选过多按时间取最近
        dense_th = float(_cfg_s.get("context", "topic_retrieve_threshold_dense", 0.35))
        scores, backend = self._semantic_scores([c for _, c in cands], query)
        if backend == "dense":
            scored = [(s, m) for (m, _), s in zip(cands, scores) if s >= dense_th]
        else:
            from services.knowledge_engine import VectorEngine
            ve = VectorEngine()
            qv = ve._vector(query or "")
            if not qv:
                return []
            tqv = ve._vector(cur_topic) if cur_topic else None
            scored = []
            for m, c in cands:
                s = ve._cosine(qv, ve._vector(c))
                if tqv:
                    mt = ve._vector(m.get("topic") or "")
                    ts = ve._cosine(tqv, mt) if mt else 0.0
                    if ts >= 0.2:
                        s += 0.25 * ts  # 同话题域加权（上限约 +0.25）
                if s >= threshold:
                    scored.append((s, m))
        scored.sort(key=lambda x: x[0], reverse=True)
        picked = []
        if per_role_cap and per_role_cap > 0:
            cnt = {}
            for s, m in scored:                     # 第一轮：分角色配额
                if len(picked) >= topk:
                    break
                r = m.get("role") or ""
                if cnt.get(r, 0) >= per_role_cap:
                    continue
                cnt[r] = cnt.get(r, 0) + 1
                picked.append((s, m))
            if len(picked) < topk:                  # 第二轮：名额没满 → 按分数补齐（防单角色减产）
                chosen = {m["id"] for _s, m in picked}
                for s, m in scored:
                    if len(picked) >= topk:
                        break
                    if m["id"] in chosen:
                        continue
                    picked.append((s, m))
        else:
            picked = scored[:topk]
        return [{"id": m["id"], "role": m["role"], "content": m["content"][:300], "score": round(s, 3)}
                for s, m in picked]

    # ── 会话历史注入 v1（旧三层窗口，话题打标失败时兜底）──
    def _load_history_legacy(self, conversation_id, limit=None):
        from core import config as _cfg
        limit = limit or int(_cfg.get("context", "history_immediate_turns", 6))
        mid_turns = int(_cfg.get("context", "history_mid_turns", 20))
        msg_max = int(_cfg.get("context", "history_msg_max_chars", 0))
        summary_chars = int(_cfg.get("context", "history_summary_chars", 800))
        # 2026-11-29 OCR 审查（high）：原 conn.close() 在 fetchall() 之后，
        # 查询抛异常时跳过关闭 ⇒ 连接泄漏（长驻进程会耗尽连接池）。
        conn = None
        try:
            conn = get_db()
            rows = conn.execute(
                "SELECT id, role, content FROM messages WHERE conversation_id=? AND role IN ('user','assistant') "
                "ORDER BY id", (conversation_id,)).fetchall()
        except Exception as _e:                          # noqa: BLE001
            # 2026-11-29（静默兜底账本 B2）：legacy 兜底路径读库失败 ⇒ 返回空历史，
            # 与「这个会话真的没有消息」同形。上层的「上下文为什么是空的」排查全靠这条。
            logger.warning("legacy 历史读取失败（按空历史降级）: %s", _e)
            return []
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception as _ce:              # noqa: BLE001
                    # 2026-11-29（静默兜底账本 B2）：连接没关掉 = 连接泄漏，
                    # 长驻进程会慢慢耗尽连接池，只在日志里能看见。
                    logger.warning("legacy 历史读取的连接释放失败（连接泄漏）: %s", _ce)
        if not rows:
            return []
        msgs = []
        for r in rows:
            # ★ 2026-10-22：同 _load_history —— 显式裁剪，不做静默硬切（理由见 clip_hist_msg）
            c = clip_hist_msg(r["content"], msg_max)
            msgs.append({"id": r["id"], "role": r["role"], "content": c})
        immediate = msgs[-(limit * 2):] if limit else msgs
        # ★ 2026-10-27（截断清单 P0-A1）：`msg_max=0`（不限）时，本兜底路径**必须自己按预算兜底**。
        #   原因：本路径把最近 `limit*2` 条消息**全量**塞进 out（无 push_raw 的份额机制），
        #   而单条可达数万字 ⇒ 12 条全长消息能到几十万字符，直接撞总闸被整段砍掉。
        #   口径：历史预算（token）× 2.2（中英混排 char/token 近似）→ 均分给这些消息，
        #   下限 2000 字符（不至于把正常回复切碎）；裁剪仍走 clip_hist_msg（带标记 + 章节提纲）。
        if msg_max <= 0 and immediate:
            _bud_tok = ctx_budget_tokens("history", "budget_history_chars", 3000)
            _per = max(2000, int(_bud_tok * 2.2) // max(len(immediate), 1))
            immediate = [dict(m, content=clip_hist_msg(m["content"], _per)) for m in immediate]
        older = msgs[:-(limit * 2)] if (limit and len(msgs) > limit * 2) else []
        out = []
        if older:
            mid_seg = older[-(mid_turns * 2):]
            hist_seg = older[:-(mid_turns * 2)] if len(older) > mid_turns * 2 else []
            mid_sum = self._history_summary(conversation_id, "mid", mid_seg, summary_chars)
            if mid_sum:
                out.append({"role": "system", "content": f"【更早对话摘要】\n{mid_sum}"})
            if hist_seg:
                hist_sum = self._history_summary(conversation_id, "hist", hist_seg, summary_chars)
                if hist_sum:
                    out.append({"role": "system", "content": f"【历史对话概览】\n{hist_sum}"})
        for m in immediate:
            out.append({"role": m["role"], "content": m["content"]})
        return out

    def _history_summary(self, conversation_id, scope, seg, max_chars=800):
        """生成/复用某段历史的摘要（缓存锚点 = 段内最大消息 id，段变化自动重算）。"""
        if not seg:
            return ""
        anchor = seg[-1]["id"]
        try:
            from database import db_conn
            with db_conn() as conn:
                return self._history_summary_on(conn, conversation_id, scope, anchor, seg, max_chars)
        except Exception:
            return ""

    def _history_summary_on(self, conn, conversation_id, scope, anchor, seg, max_chars=800):
        """（内部）在给定连接上取/生成摘要；生命周期由调用方的 db_conn() 负责。"""
        row = conn.execute(
            "SELECT summary FROM conversation_summaries WHERE conversation_id=? AND scope=? AND anchor_id=?",
            (conversation_id, scope, anchor)).fetchone()
        if row and row["summary"]:
            return row["summary"][:max_chars]
        text = "\n".join(f"{'用户' if m['role'] == 'user' else '助手'}: {m['content'][:300]}"
                          for m in seg)
        summary = self._llm_summarize(text, scope)
        conn.execute(
            "INSERT OR REPLACE INTO conversation_summaries (conversation_id, scope, anchor_id, summary) "
            "VALUES (?,?,?,?)",
            (conversation_id, scope, anchor, summary))
        conn.commit()
        return summary[:max_chars]

    def _llm_summarize(self, text, scope):
        """LLM 摘要（P1-3 四段式契约：目标/状态/约束/下一步，防目标漂移）；Mock/失败 → 规则降级（首句拼接）。

        四段式依据：《上下文-记忆-意图识别-能力评估-20261002》§2.1（标杆：摘要缺目标/下一步 ⇒ 任务漂移）。
        旧格式摘要仍会被复用（anchor 未变时读缓存）→ 渐进切换，无需迁移。
        """
        try:
            from llm import llm_client
            prompt = ("将以下对话历史压缩为**四段式摘要**，每段一行、总长 250 字以内：\n"
                      "目标：<用户要做什么，一句话>\n"
                      "状态：<已完成什么/进行到哪，关键产出与结论>\n"
                      "约束：<已确认的约束、偏好、技术选型>\n"
                      "下一步：<待办，或建议的下一步>\n"
                      "丢弃客套与重复内容；某段无内容可写「无」。\n\n对话历史：\n" + text[:4000])
            resp = llm_client.chat([{"role": "user", "content": prompt}], _intent="history_summary")
            s = ((resp.get("choices") or [{}])[0].get("message", {}) or {}).get("content") or ""
            s = s.strip()
            if len(s) > 30:
                return s
        except Exception:
            pass
        parts = []
        for line in text.split("\n"):
            if line.startswith(("用户:", "助手:")) and line[3:].strip():
                parts.append(line[:80])
        return "；".join(parts[:10]) or ""

    @staticmethod
    def _truncate_budget(text: str, max_chars: int, keep_head: bool = True) -> str:
        """P1a-2 Token 预算裁剪（字符版兜底）：超限时保留头部（检索数据相关性在头部，对齐 Lost-in-the-Middle 经验）。

        粗估：1 中文字 ≈ 1.5 token，字符上限 ≈ token 预算 × 2/3。
        """
        if not text or max_chars <= 0 or len(text) <= max_chars:
            return text
        if keep_head:
            return text[:max_chars] + "\n…（超预算已裁剪）"
        return "…（超预算已裁剪）\n" + text[-max_chars:]

    @staticmethod
    def _truncate_tokens(text: str, max_tokens: int, keep_head: bool = True, model_hint: str | None = None) -> str:
        """T6 Token 驱动裁剪：按 token 估算超限后以字符近似比例截断并复测（最多 2 次迭代，防中英混排误差）。

        返回裁剪后文本；超限时附裁剪标记。未超限原样返回。
        """
        from core.token_counter import count_tokens
        if not text or max_tokens <= 0:
            return text
        n = count_tokens(text, model_hint)
        if n <= max_tokens:
            return text
        # 裁剪标记自身也占预算：预留标记 token 开销，避免"裁到上限+标记"最终超限
        marker = "\n…（超预算已裁剪）" if keep_head else "…（超预算已裁剪）\n"
        budget = max_tokens - count_tokens(marker, model_hint)
        if budget < 16:
            budget = max_tokens  # 预算过小时退回原值（标记开销可忽略）
        # 粗比例：字符数 / token 数 → 目标字符数；逐轮逼近（token 数非严格线性）
        ratio = max(len(text) / max(n, 1), 0.5)
        target_chars = int(budget * ratio)
        for _ in range(2):
            cut = text[:target_chars] if keep_head else text[-target_chars:]
            cn = count_tokens(cut, model_hint)
            if cn <= budget:
                return (cut + marker) if keep_head else (marker + cut)
            target_chars = int(target_chars * budget / max(cn, 1))
        cut = text[:target_chars] if keep_head else text[-target_chars:]
        return (cut + marker) if keep_head else (marker + cut)

    def _apply_context_budget(self, system_prompt: str, retrieval_text: str, history_len: int,
                             scale: float = 1.0) -> str:
        """P1a-2/T6 上下文预算分区：检索区与历史区分别裁剪，防超窗（对齐 Levelop Context Spec）。

        T6 升级：以 token 预算为准（budget_retrieval_tokens / budget_history_tokens），
        旧字符配置（budget_retrieval_chars 等）保留为估算回退路径兜底。
        P1-4b：占比制优先（context.budget_{retrieval,history}_ratio > 0 时按窗口比例算）。
        返回裁剪后的 system_prompt。检索区保留头部（最相关），历史区保留尾部（最近）。
        """
        try:
            from core import config as _cfg
            from core.token_counter import count_tokens
            # P1-2：scale 是**总闸降档系数**（1.0=默认行为；<1 时检索/历史同步收紧）。
            # 只由 _apply_total_budget 传入；两个既有调用点不传 ⇒ 行为不变。
            retr_tok = int(ctx_budget_tokens("retrieval", "budget_retrieval_chars", 4000) * scale)
            hist_tok = int(ctx_budget_tokens("history", "budget_history_chars", 3000) * scale)
            if retrieval_text:
                system_prompt = system_prompt.replace(
                    retrieval_text,
                    self._truncate_tokens(retrieval_text, retr_tok, keep_head=True),
                    1)
            # 历史区：system_prompt 中「更早对话摘要/历史对话概览」两块截断（token 驱动）
            def _cut_hist(m, half):
                seg = m.group(2)
                if count_tokens(seg) <= (hist_tok // 2 if half else hist_tok):
                    return m.group(1) + seg
                return m.group(1) + self._truncate_tokens(seg, hist_tok // 2 if half else hist_tok, keep_head=True)
            system_prompt = re.sub(
                r"(【更早对话摘要】\n)(.{1,8000}?)(?=\n【历史对话概览】|$)",
                lambda m: _cut_hist(m, True), system_prompt, flags=re.S)
            system_prompt = re.sub(
                r"(【历史对话概览】\n)(.{1,8000}?)(?=\n【|$)",
                lambda m: _cut_hist(m, False), system_prompt, flags=re.S)
            return system_prompt
        except Exception:
            return system_prompt

    def _total_budget_cap(self, provider_id=None) -> int:
        """总闸上限：**按本次调用的真实 provider 窗口自适应**，不再拍固定值。

        ★ 为什么必须改（2026-11-11，米爸"不要为了省 token 导致产品流程走不通"）：
          原实现硬编码兜底 `10000`，而实测生产全部 active provider 的
          `context_window` 都是 **128000**（`llm_providers` 表：DeepSeek-V3 /
          deepseek-v4-flash / qwen3.8-max / ds-v4-flash-neibu 均 128000）。
          ⇒ **12.8 倍的差距**：总闸在 128K 模型上按 10K 裁剪，
            13.7k 的正常请求被强行压到 10k，触发本可不必的压缩与裁剪
            （conv=514 实测就是被它判红的），**这正是"为省 token 牺牲流程"**。

        口径（优先级从高到低）：
          1. `context.total_budget_tokens` 显式配置 > 0 ⇒ 直接用它（运维最高优先）
          2. `context.total_budget_window_ratio`（默认 **0.75**）× provider 的
             `context_window` ⇒ 留 25% 余量给**输出**（Anthropic/DeepSeek 惯例：
             输入占比 70~80% 即开始压缩）
          3. provider 窗口取不到 ⇒ 回落 `context.budget_window_tokens`
             （默认 **65536**，与 config 既有值一致 —— 原写 32000 是我随手取的值，
               与 config 的 65536 口径矛盾，会在 provider 窗口缺失时又收紧一半）

        ⚠️ **宁可放宽，不可误伤**：上限只用于"触发压缩"，不用于"限制输入"。
          真撞到 provider 硬上限时，上游会返回明确错误（而不是静默截断），
          那时再降级比"提前把用户的上下文砍掉 90%"要好得多。
        """
        try:
            from core import config as _cfg
            explicit = int(_cfg.get("context", "total_budget_tokens", 0) or 0)
            if explicit > 0:
                return explicit
            # ★ 2026-10-31：**本轮上下文覆盖优先**（会话入口「本轮临时调整」）。
            #   为什么必须接进来（实测发现的真实不一致）：
            #     `openai_compat` 已按本轮覆盖夹 max_tokens，但本函数只读 DB 的
            #     context_window ⇒ 用户在入口把上下文调成 8K，**历史/检索预算仍是
            #     128K 的口径（96000）** ⇒ 表现为"调了没效果"（正是本仓最忌的静默失效）。
            #   实测证据：`tools/verify/experiment_context_window.py` C 组
            #     不覆盖 → 96000；本轮覆盖 8192 → 仍 96000（修前）。修后应为 6144。
            #   未登记覆盖 ⇒ 空 dict ⇒ 走原路径，零行为漂移。
            try:
                from core import runtime_state as _rs_cw
                _ov_cw = int((_rs_cw.llm_overrides() or {}).get("context_window") or 0)
                if _ov_cw > 0:
                    _r = float(_cfg.get("context", "total_budget_window_ratio", 0.75) or 0.75)
                    if _r <= 0 or _r > 1:
                        _r = 0.75
                    return int(_ov_cw * _r)
            except Exception:
                pass
            cw = 0
            try:
                from database import get_db
                conn = get_db()
                try:
                    if provider_id:
                        row = conn.execute(
                            "SELECT context_window FROM llm_providers "
                            "WHERE id=? AND status='active'", (provider_id,)).fetchone()
                    else:
                        # ⚠️ **必须带 model_type 过滤**（2026-11-11 补）。
                        #   主路由 `llm/__init__.py:52` 有 `model_type='chat'` 过滤，
                        #   而本函数首版照抄时漏了 ⇒ 可能取到 **embedding 模型的窗口**
                        #   （库里有 `Qwen3-Embedding-0.6B` 且 is_default=1、cw=128000）。
                        #   后果：预算按 embedding 的窗口算 —— 看似"更宽"，
                        #   实则把 chat 模型的真实上限算错，属于**我引入的缺陷**。
                        #   取不到时回落 `budget_window_tokens`（保守），不静默用错的。
                        row = conn.execute(
                            "SELECT context_window FROM llm_providers WHERE status='active' "
                            "AND model_type<>'embedding' AND is_default=1 "
                            "ORDER BY priority DESC, id ASC LIMIT 1").fetchone()
                    cw = int((row["context_window"] if row else 0) or 0)
                finally:
                    conn.close()
            except Exception:
                cw = 0
            if cw <= 0:
                cw = int(_cfg.get("context", "budget_window_tokens", 65536) or 65536)
            ratio = float(_cfg.get("context", "total_budget_window_ratio", 0.75) or 0.75)
            if ratio <= 0 or ratio > 1:
                ratio = 0.75
            return int(cw * ratio)
        except Exception:
            return 49152        # 65536 × 0.75：与上面同口径的兜底

    def _apply_total_budget(self, messages, context_text: str, provider_id=None):
        """P1-2（2026-09-24）上下文**总闸**：分段预算之和可超窗，发送前算总账、超了降档重裁。

        P1-3（2026-10-02，米爸拍板）升级为**五档分层压缩**（compression.py，评估报告 §2.1 P1）：
        旧两档只裁检索/历史两块，实测 24~27k 尖峰压不动（本体+模板+规则占大头，两档用尽仍超）。
        新档位逐层解锁更多可裁块：档2 纳入附件块、档3 更早摘要置占位、档4 全量压缩；
        档1/2 的 scale 与旧两档数值一致 ⇒ 旧触发面行为零漂移。
        system 本体（建模规则）任何档都不裁——压它直接改变产出质量。

        · 常态（预算内）**零开销**：只算一次 token 就返回
        · 降档 = compression.apply_tier（同一套 _apply_context_budget + _truncate_tokens 原语）
        · 可关：`context.total_budget_guard=false`
        · **上限按 provider 真实窗口自适应**（见 `_total_budget_cap`；2026-11-11 起
          不再是硬编码 10000 —— 生产 provider 均为 128K，按 10K 裁会误伤正常请求）
        · 每次降档打日志留痕（before/after/档位）——总闸若静默，等于没做
        """
        try:
            from core import config as _cfg
            from core.token_counter import count_messages_tokens
            from agent.pipeline_parts import compression as _cp
            # UX规范 D1（2026-10-03）：压缩信息透传载体——每次调用先复位，
            # 防止上一轮触发过压缩的残留值在本轮误发 compact 事件（pipeline 对象跨轮存活）。
            self._last_compaction = None
            if not messages:
                return messages
            if not _cfg.as_bool("context", "total_budget_guard", True):
                return messages
            total_cap = self._total_budget_cap(provider_id)
            before = count_messages_tokens(messages)
            if before <= total_cap:
                return messages
            tier = _cp.pressure_tier(before, total_cap)
            if tier < 1:  # 双保险：理论不可达（before>total_cap 时 tier≥1）
                return messages
            sys0 = messages[0].get("content") or ""
            after = before
            step = 0
            for step in range(1, tier + 1):
                sys0 = _cp.apply_tier(sys0, context_text, step,
                                      budget_fn=self._apply_context_budget,
                                      truncate_fn=self._truncate_tokens)
                messages[0]["content"] = sys0
                # ★ 2026-10-11（conv=514 实测修）：历史区在**主路径**下不是拼进
                #   messages[0]，而是 `_load_history` 组装出的**多条独立 system 消息**
                #   （`【话题：…摘要】` / `【相关历史片段…】` 各占一条，实测合计 1592 tok）。
                #   原实现只裁 messages[0] ⇒ 这些块一档都不被裁 ⇒ 总闸静默失效
                #   （实测 13692 tok 输入，裁完仍 11692 tok，日志只留"裁掉 0 tok"）。
                #   这里对 messages[1:] 里 role=system 的块逐条走同一套档位动作。
                #   ⚠️ 只动 role=system：user/assistant 历史**永不裁**（保住对话连续性与
                #   tool_call 配对），这与既有"旧三层窗口把历史拼进 system 区"不冲突。
                for _mi in range(1, len(messages)):
                    _m = messages[_mi]
                    if _m.get("role") != "system":
                        continue
                    _c = _m.get("content") or ""
                    if not _cp.is_main_path_hist_block(_c):
                        continue        # 产物摘要等非历史块另由档 2 规则处理
                    _c2 = _cp.apply_tier(_c, "", step,
                                         budget_fn=self._apply_context_budget,
                                         truncate_fn=self._truncate_tokens)
                    _m["content"] = _c2
                after = count_messages_tokens(messages)
                if after <= total_cap:
                    break
            try:
                import logging as _lg
                _lg.getLogger("mbse.llm").warning(
                    "[context_total] 总闸触发：估算输入 %d > 预算 %d（provider=%s），"
                    "五档压缩档位 %d/%d，降档后 %d（裁掉 %d tok，messages=%d 条）",
                    before, total_cap, provider_id, step, tier, after,
                    before - after, len(messages))
            except Exception:
                pass
            # UX规范 D1（2026-10-03）：实际执行的档位是 step（逐档循环可能提前收敛），
            # 不是计划档位 tier——前端展示「压缩到哪一档」必须用真实值，否则详情与事实不符。
            self._last_compaction = {"tier": step, "tiers_planned": tier,
                                     "before": before, "after": after,
                                     "cap": total_cap, "trimmed": before - after}
            return messages
        except Exception:  # noqa: BLE001 —— 总闸自身故障绝不阻断主链路，但必须留痕
            import traceback as _tb
            _tb.print_exc()
            return messages

    # ── 工作流匹配：词法 + 语义双通道 + RRF 融合（行业对齐：Voiceflow 混合检索 / juejin RRF / 百度漏斗式）──

    # ── 续作短语判别（2026-09-29 用户五轮反馈1）──
    #  场景：任务终止/失败后用户只打"重试"/"继续"——这不是新任务，是要求 AI 衔接上文。
    #  此前两个断点叠加导致"AI 不知道之前的内容"：
    #    ① carry 承接词表没有"重试"→ 话题被打成新段，当前话题原文只剩"重试"两字；
    #    ② 被终止的那轮产出根本没落库（见 stream.py 尾部 except 固化逻辑）→ 历史里无货可接。
    #  本判别供 stream.py 在组装 prompt 时追加显式"续作指令"。
    _CONTINUATION_RE = None

    @classmethod
    def _is_continuation_input(cls, text):
        """是否为纯续作短语（重试/继续/接着来/retry…）。判据：短（≤12字）且命中模式。

        2026-09-29 修订：初版漏了「重试一下 / 重跑一遍 / 继续一次」这类**量词后缀**
        （自检 L1 正例 '重试一下' 未命中 → 会被判成新任务）。现把「一下吧/一遍/一回/一次」
        收进统一后缀组，并对每个动词后统一允许。
        """
        import re as _re
        if cls._CONTINUATION_RE is None:
            # 量词后缀（可省）：一下/一遍/一回/一次/一个/下/遍
            _suf = r"(?:一下|一遍|一回|一次|一个|下|遍)?"
            cls._CONTINUATION_RE = _re.compile(
                r"^(?:"
                r"重试" + _suf + r"|"
                r"重跑" + _suf + r"|"
                r"重新" + _suf + r"(?:来|跑|执行|生成)" + _suf + r"|"
                r"再来" + _suf + r"|"
                r"继续" + _suf + r"(?:吧|执行|做)?" + _suf + r"|"
                r"接着" + _suf + r"(?:来|做|干)?" + _suf + r"|"
                r"go\s*on|retry|continue"
                r")[吧，,。！!？?～~\s]*$",
                _re.IGNORECASE)
        t = (text or "").strip()
        return bool(t) and len(t) <= 12 and bool(cls._CONTINUATION_RE.match(t))
