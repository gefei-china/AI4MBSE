#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_p2_pipeline_quality.py — OCR P2 第五批：知识管线（切片/去重/外部切片器/截断）。

覆盖（均为前批未处理的 medium，不与 critical/high 重复）：
  A  textlimit：rag.chunk_content_chars 缓存 30s TTL（运行中改配置生效）
  B  ragflow：解析超时不再把半解析分块当成功入库；轮询异常留 warning；
     list_chunks 20 页翻页上限显式 truncated 标记 + reason 口径
  C  chunking：句界集合与 docstring 对齐（省略号 … 是句子边界）
  D  dedup：tuple row_factory 下命中信息不再静默变 "#0《》（0 块）"

每条判据配变异自证；变异必须完整复刻旧实现，且对应判据必须翻红。
"""
import io
import logging
import os
import sys
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_OK, _FAIL = 0, 0


def check(name, cond, detail=""):
    global _OK, _FAIL
    if cond:
        _OK += 1
        print("[OK]   %s" % name)
    else:
        _FAIL += 1
        print("[FAIL] %s  %s" % (name, detail))


def _src(rel):
    return io.open(os.path.join(ROOT, rel), encoding="utf-8").read()


def load_mod(rel, name, mutate=None):
    path = os.path.join(ROOT, rel)
    src = io.open(path, encoding="utf-8").read()
    if mutate:
        src = mutate(src)
    mod = types.ModuleType(name)
    mod.__file__ = path
    if "/" in rel:
        mod.__package__ = rel.rsplit("/", 1)[0].replace("/", ".")
    sys.modules[name] = mod
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod


# ══════════════ A. textlimit TTL ══════════════
print("=== A. textlimit 配置缓存 ===")
import knowledge_pipeline.textlimit as TL
TL.reset_cache()
_v1 = TL.limit()
TL._CACHE["v"] = 777
TL._CACHE["t"] = time.time()          # TTL 内：命中缓存
check("A1 TTL 内仍命中缓存（热路径免查询）", TL.limit() == 777)
TL._CACHE["t"] = time.time() - 31     # TTL 过：重读配置
check("A2 TTL 过期后重读配置（运行中改配置生效）", TL.limit() == _v1)
TL.reset_cache()

# ══════════════ B. ragflow ══════════════
print("=== B. ragflow 适配层 ===")
import knowledge_pipeline.ragflow_adapter as RA


class _FakeDoc:
    def __init__(self, doc_id="d1", full_pages=0):
        self.id = doc_id
        self._full = full_pages

    def list_chunks(self, page=1, page_size=100):
        if page <= self._full:
            return [{"content": "块%d" % i} for i in range(page_size)]
        return []


class _FakeDS:
    def __init__(self, status="1", full_pages=0, poll_error=False):
        self._status = status
        self._full = full_pages
        self._poll_error = poll_error
        self.doc = _FakeDoc("d1", full_pages)

    def upload_documents(self, items):
        return [self.doc]

    def parse_documents(self, ids):
        pass

    def list_documents(self, ids=None):
        if self._poll_error:
            raise RuntimeError("list down")
        return [types.SimpleNamespace(run_status=self._status)]


class _FakeRF:
    def __init__(self, api_key=None, host=None):
        pass

    def create_dataset(self, **kw):
        return _ds


_ds = _FakeDS()


def _fake_cfg(key, default=None):
    return {"ragflow_base_url": "http://rf", "ragflow_api_key": "k",
            "ragflow_chunk_method": "qna"}.get(key, default)


_old = (RA.is_enabled, RA.sdk_available, RA._load_sdk, RA._cfg)
RA.is_enabled = lambda: True
RA.sdk_available = lambda: True
RA._load_sdk = lambda: _FakeRF
RA._cfg = _fake_cfg
_recs = []
class _H(logging.Handler):
    def emit(self, record):
        _recs.append(record)
_h = _H()
RA.logger.addHandler(_h)
RA.logger.setLevel(logging.WARNING)
try:
    # B1 解析一直未完成 ⇒ 拒绝入库半解析分块（返回 error，调用方降级本地切片）
    _ds = _FakeDS(status="1")
    _r = RA.ragflow_chunk("a.md", "md", b"x", timeout_s=4)
    check("B1 解析超时/未完成 ⇒ error（不把半解析分块当成功）",
          _r["mode"] == "error" and "解析未完成" in (_r.get("reason") or "")
          and _r["chunks"] == 0, _r)

    # B2 轮询异常留 warning（不再静默 break）
    _recs.clear()
    _ds = _FakeDS(status="3", poll_error=True)
    _r = RA.ragflow_chunk("a.md", "md", b"x", timeout_s=4)
    check("B2 轮询异常留 warning",
          any("轮询失败" in r.getMessage() for r in _recs), [str(r.getMessage()) for r in _recs])

    # B3 翻页上限：显式 truncated 标记 + reason 口径
    _recs.clear()
    _ds = _FakeDS(status="3", full_pages=20)
    _r = RA.ragflow_chunk("a.md", "md", b"x", timeout_s=4)
    check("B3 第 20 页满页 ⇒ truncated=True + reason 带截断口径 + warning",
          _r.get("truncated") is True and "可能截断" in (_r.get("reason") or "")
          and _r["chunks"] == 2000
          and any("翻页上限" in r.getMessage() for r in _recs), _r)

    # B4 正常完成（第 2 页不满）⇒ 无 truncated 标记
    _ds = _FakeDS(status="3", full_pages=1)
    _r = RA.ragflow_chunk("a.md", "md", b"x", timeout_s=4)
    check("B4 未触顶 ⇒ 无截断口径",
          _r.get("truncated") in (None, False) and "可能截断" not in (_r.get("reason") or ""), _r)
finally:
    RA.logger.removeHandler(_h)
    RA.is_enabled, RA.sdk_available, RA._load_sdk, RA._cfg = _old

# ══════════════ C. chunking 句界 ══════════════
print("=== C. chunking 句界 ===")
from knowledge_pipeline.chunking import _tail_sentence, _is_complete_sentence
_t = "第一句。第二句……尾部段落"
check("C1 省略号是句子边界（重叠尾巴只取边界后的新句）",
      _tail_sentence(_t, 90) == "尾部段落", repr(_tail_sentence(_t, 90)))
check("C2 完整句判据接受省略号结尾", _is_complete_sentence("效果待验证……") is True)
check("C3 常规句界行为不回归",
      _tail_sentence("第一句。第二句。尾部", 90) == "尾部"
      and _is_complete_sentence("完成。") is True)

# ══════════════ D. dedup tuple 行 ══════════════
print("=== D. dedup tuple row_factory ===")
from knowledge_pipeline.dedup import _row_info
_row = (5, "a.md", 100, 3, "completed", "2026-01-01 10:00:00", "标题")
_info = _row_info(_row)
check("D1 tuple 行按列序还原命中信息（不再全空）",
      _info["doc_id"] == 5 and _info["filename"] == "a.md"
      and _info["chunk_count"] == 3 and _info["title"] == "标题", _info)
check("D2 Row 行为不回归",
      _row_info({"id": 6, "filename": "b.md"})["doc_id"] == 6)

# ══════════════ 变异自证 ══════════════
print("=== 变异自证 ===")


def _m_textlimit(s):
    a = ('    if v is not None and (time.time() - _CACHE.get("t") or 0) < _TTL:\n'
         '        return v')
    assert a in s, "MA1 锚点失效"
    return s.replace(a, '    if v is not None:\n        return v', 1)


def _m_ragflow_guard(s):
    a = ('        if state not in ("3", "DONE"):\n'
         '            return {"ok": False, "mode": "error", "chunks": 0,\n'
         '                    "ms": int((time.time() - t0) * 1000),\n'
         '                    "reason": f"解析未完成（run_status={state}，等待 {waited}s）—— 拒绝入库半解析分块",\n'
         '                    "chunks_data": []}')
    assert a in s, "MA2 锚点失效"
    return s.replace(a, "        pass", 1)


def _m_ragflow_poll(s):
    a = ('            except Exception as e:\n'
         '                # 2026-12-01 OCR P2：轮询异常原来静默 break —— state 停在旧值，\n'
         '                # 后续按该值继续走。至少留痕，排障有迹可循。\n'
         '                logger.warning("RAGFlow 解析状态轮询失败（按当前状态继续）doc=%s: %s: %s",\n'
         '                               doc_id, type(e).__name__, str(e)[:120])\n'
         '                break')
    assert a in s, "MA3 锚点失效"
    return s.replace(a, "            except Exception:\n                break", 1)


def _m_ragflow_cap(s):
    a = ('            if page == 20:\n'
         '                # 2026-12-01 OCR P2：第 20 页仍是满页 ⇒ 后面还有块没取 ——\n'
         '                # 原实现直接停，>2000 块的文档**静默丢尾**（检索永远看不到末尾内容）。\n'
         '                # 本仓纪律：静默丢弃 = bug。显式标记 + 留痕，reason 里带截断口径。\n'
         '                _capped = True\n'
         '                logger.warning("RAGFlow 分块达到翻页上限（20 页 / %d 块），可能截断 doc=%s",\n'
         '                               len(rows), doc_id)\n'
         '                break')
    assert a in s, "MA4 锚点失效"
    return s.replace(a, "            # 变异：恢复静默截断（无上限检查，page 继续走完 while 退出）", 1)


def _m_tail(s):
    a = 'r"[。！？；;！?\\n…]+"'
    assert a in s, "MA5 锚点失效"
    return s.replace(a, 'r"[。！？；;！?\\n]+"', 1)


def _m_rowinfo(s):
    a = ('    if hasattr(r, "keys"):\n'
         '        d = dict(r)\n'
         '    elif isinstance(r, (tuple, list)):\n'
         '        d = dict(zip(_COLS, r))\n'
         '    else:\n'
         '        d = {}')
    assert a in s, "MA6 锚点失效"
    return s.replace(a, '    d = dict(r) if hasattr(r, "keys") else {}', 1)


# MA1 textlimit
_m = load_mod("knowledge_pipeline/textlimit.py", "_p2_tl_m1", _m_textlimit)
_m.reset_cache()
_v1 = _m.limit()
_m._CACHE["v"] = 999
_m._CACHE["t"] = time.time() - 31
check("MA1 恢复永久缓存 ⇒ A2 判红", _m.limit() == 999)

# MA2 ragflow 超时守卫
_m = load_mod("knowledge_pipeline/ragflow_adapter.py", "_p2_ra_m2", _m_ragflow_guard)
_old2 = (_m.is_enabled, _m.sdk_available, _m._load_sdk, _m._cfg)
_m.is_enabled = lambda: True
_m.sdk_available = lambda: True
_m._load_sdk = lambda: _FakeRF
_m._cfg = _fake_cfg
try:
    _ds = _FakeDS(status="1", full_pages=1)
    _r = _m.ragflow_chunk("a.md", "md", b"x", timeout_s=4)
    check("MA2 删掉超时守卫 ⇒ B1 判红",
          _r["mode"] == "ragflow" and _r["chunks"] > 0, _r)
finally:
    _m.is_enabled, _m.sdk_available, _m._load_sdk, _m._cfg = _old2

# MA3 轮询静默
_m = load_mod("knowledge_pipeline/ragflow_adapter.py", "_p2_ra_m3", _m_ragflow_poll)
_old3 = (_m.is_enabled, _m.sdk_available, _m._load_sdk, _m._cfg)
_m.is_enabled = lambda: True
_m.sdk_available = lambda: True
_m._load_sdk = lambda: _FakeRF
_m._cfg = _fake_cfg
_recs.clear()
_h3 = _H()
_m.logger.addHandler(_h3)
_m.logger.setLevel(logging.WARNING)
try:
    _ds = _FakeDS(status="3", poll_error=True)
    _m.ragflow_chunk("a.md", "md", b"x", timeout_s=4)
    check("MA3 恢复静默 break ⇒ B2 判红",
          not any("轮询失败" in r.getMessage() for r in _recs))
finally:
    _m.logger.removeHandler(_h3)
    _m.is_enabled, _m.sdk_available, _m._load_sdk, _m._cfg = _old3

# MA4 翻页上限
_m = load_mod("knowledge_pipeline/ragflow_adapter.py", "_p2_ra_m4", _m_ragflow_cap)
_old4 = (_m.is_enabled, _m.sdk_available, _m._load_sdk, _m._cfg)
_m.is_enabled = lambda: True
_m.sdk_available = lambda: True
_m._load_sdk = lambda: _FakeRF
_m._cfg = _fake_cfg
try:
    _ds = _FakeDS(status="3", full_pages=20)
    _r = _m.ragflow_chunk("a.md", "md", b"x", timeout_s=4)
    check("MA4 恢复静默截断 ⇒ B3 判红",
          _r.get("truncated") is not True and "可能截断" not in (_r.get("reason") or ""), _r)
finally:
    _m.is_enabled, _m.sdk_available, _m._load_sdk, _m._cfg = _old4

# MA5 句界
_m = load_mod("knowledge_pipeline/chunking.py", "_p2_ck_m5", _m_tail)
check("MA5 恢复旧句界 ⇒ C1 判红", _m._tail_sentence(_t, 90) != "尾部段落",
      repr(_m._tail_sentence(_t, 90)))

# MA6 dedup
_m = load_mod("knowledge_pipeline/dedup.py", "_p2_dd_m6", _m_rowinfo)
_info = _m._row_info(_row)
check("MA6 恢复 tuple⇒{} ⇒ D1 判红",
      _info["doc_id"] == 0 and _info["title"] == "", _info)

print("\n=== %d PASS / %d FAIL ===" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
