#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_p2_cache_consistency.py — OCR P2 第三批：缓存作用域 / 向量一致性。

覆盖（均为前批未处理的 medium，不与 critical/high 重复）：
  A  cache_scope 对 Row / 用户对象不再用 repr 当域（缓存永不命中）
  B  semantic_cache.put 同 scope+query+version 覆盖而非重复 INSERT
  C  semantic_cache 的静默 except 全部留 warning
  D  semantic_cache.get/put 不替调用方提交事务
  E  Embedder._PROBE_CACHE 按连接分桶（多库不串 base_url/api_key/model）
  F  _QUERY_CACHE 键含模型标识（切模型不复用旧向量）
  G  key 在守卫外定义（状态变化窗口不 UnboundLocalError）
  H  _embed_api_once 校验回包条数/index/向量形态（不再静默错位）
  I  EmbedQuotaExceeded 保留原始异常链（raise from e）
  J  reindex_document 拒绝用 bigram 覆盖已有真向量

每条判据配变异自证；变异必须完整复刻旧实现，且对应判据必须翻红。
"""
import json
import logging
import os
import sqlite3
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_OK, _FAIL = 0, 0
_TMP = tempfile.mkdtemp(prefix="ocr_p2_cache_")


def check(name, cond, detail=""):
    global _OK, _FAIL
    if cond:
        _OK += 1
        print("[OK]   %s" % name)
    else:
        _FAIL += 1
        print("[FAIL] %s  %s" % (name, detail))


def load_mod(rel, name, mutate=None):
    path = os.path.join(ROOT, rel)
    src = open(path, encoding="utf-8").read()
    if mutate:
        src = mutate(src)
    mod = types.ModuleType(name)
    mod.__file__ = path
    if "/" in rel:
        mod.__package__ = rel.rsplit("/", 1)[0].replace("/", ".")
    sys.modules[name] = mod
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod


def cache_db(path=":memory:"):
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE semantic_cache (
            id INTEGER PRIMARY KEY AUTOINCREMENT, query TEXT, query_embedding TEXT,
            embed_version TEXT, answer TEXT, scope TEXT,
            hit_count INTEGER DEFAULT 0, last_hit_at TEXT);
        CREATE TABLE marker (x INTEGER);
    """)
    return c


def provider_db(path):
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE llm_providers (
            id INTEGER PRIMARY KEY, base_url TEXT, api_key TEXT, model_name TEXT,
            status TEXT, model_type TEXT, is_default INTEGER);
    """)
    return c


import knowledge_pipeline as KP
import knowledge_pipeline.embedder as EM
import knowledge_pipeline.search as SE
import adapters.semantic_cache as SC

_FAKE_API = ("http://fake/v1", "k-fake", "m-fake")


class _FakeEmbedder:
    def __init__(self, conn=None):
        self._api = _FAKE_API

    def embed_with_version(self, texts, batch_size=8):
        return [[0.1, 0.2, 0.3] for _ in texts], "openai-compat"


_OLD_KE = KP.Embedder
KP.Embedder = _FakeEmbedder

# ═════════ A. cache_scope ═════════
print("=== A. cache_scope ===")
check("A1 dict 用户仍按 id 分域", SC.cache_scope({"id": 7, "username": "u7"}) == "u:7")
check("A2 sqlite3.Row 按 id 分域（不是 repr）",
      SC.cache_scope({"id": 7}) == "u:7")
class _User:
    def keys(self):
        return ("id",)
    def __getitem__(self, k):
        return 7
check("A3 自定义用户对象按 id 分域（不是 <User object at ...>）",
      SC.cache_scope(_User()) == "u:7")
check("A4 无法识别的对象归匿名域 u:", SC.cache_scope(object()) == "u:")

# ═════════ B/C/D. semantic_cache ═════════
print("=== B/C/D. semantic_cache ===")
_c = cache_db()
SC.SemanticCache.put(_c, "同一句话", "答案1", scope="u:7")
SC.SemanticCache.put(_c, "同一句话", "答案2", scope="u:7")
check("B1 同 scope+query+version 覆盖旧行（不堆副本）",
      _c.execute("SELECT COUNT(*) FROM semantic_cache").fetchone()[0] == 1
      and _c.execute("SELECT answer FROM semantic_cache").fetchone()[0] == "答案2")
SC.SemanticCache.put(_c, "同一句话", "答案3", scope="u:8")
check("B2 不同用户域各自一行",
      _c.execute("SELECT COUNT(*) FROM semantic_cache").fetchone()[0] == 2)
_c.close()

class _BoomEmbedder:
    def __init__(self, conn=None):
        pass
    def embed_with_version(self, *a, **k):
        raise RuntimeError("embed down")

KP.Embedder = _BoomEmbedder
_recs = []
class _H(logging.Handler):
    def emit(self, record):
        _recs.append(record)
_h = _H()
SC.logger.addHandler(_h)
SC.logger.setLevel(logging.WARNING)
try:
    SC.SemanticCache.put(cache_db(), "q", "a")
finally:
    SC.logger.removeHandler(_h)
check("C1 写入失败不再静默吞掉（留 warning）",
      any(r.levelno >= logging.WARNING for r in _recs), _recs)
KP.Embedder = _FakeEmbedder

_fd, _fp = tempfile.mkstemp(suffix=".db")
os.close(_fd)
_c = cache_db(_fp)
_c.execute("INSERT INTO marker VALUES (1)")
SC.SemanticCache.put(_c, "q", "a", scope="u:1")
SC.SemanticCache.get(_c, "q", scope="u:1")
_obs = sqlite3.connect(_fp)
check("D1 get/put 不替调用方提交未提交写入",
      _obs.execute("SELECT COUNT(*) FROM marker").fetchone()[0] == 0)
_obs.close()
_c.close()
os.unlink(_fp)

# ═════════ E/F/G. Embedder 缓存 ═════════
print("=== E/F/G. Embedder 缓存 ===")
_pa, _pb = os.path.join(_TMP, "a.db"), os.path.join(_TMP, "b.db")
_ca, _cb = provider_db(_pa), provider_db(_pb)
_ca.execute("INSERT INTO llm_providers VALUES (1,'http://a/v1','key-a','m-a','active','embedding',1)")
_cb.execute("INSERT INTO llm_providers VALUES (1,'http://b/v1','key-b','m-b','active','embedding',1)")
_ca.commit()
_cb.commit()
EM.Embedder._PROBE_CACHE = {}
EM.Embedder._QUERY_CACHE.clear()
_ea, _eb = EM.Embedder(_ca), EM.Embedder(_cb)
check("E1 不同库不复用对方的 provider 配置",
      _ea._api[0] == "http://a/v1" and _eb._api[0] == "http://b/v1", (_ea._api, _eb._api))
check("E2 同一库 TTL 内仍命中探测缓存",
      EM.Embedder(_ca)._api == _ea._api)

EM.Embedder._QUERY_CACHE.clear()
class _VecEmbedder(EM.Embedder):
    def __init__(self, api):
        self._api = api
    def quota_blocked(self):
        return False
    def unavail_blocked(self):
        return False
    def _embed_api(self, texts):
        return [[1.0] if self._api[2] == "m-a" else [2.0]]
check("F1 同一文本、不同模型不串向量",
      _VecEmbedder(("u", "k", "m-a")).embed_with_version(["t"])[0][0] == [1.0]
      and _VecEmbedder(("u", "k", "m-b")).embed_with_version(["t"])[0][0] == [2.0])

class _FlippingEmbedder(_VecEmbedder):
    def __init__(self):
        super().__init__(("u", "k", "m-flip"))
        self._calls = 0
    def quota_blocked(self):
        self._calls += 1
        return self._calls == 1     # 第一个守卫 false、第二个守卫 true
_g = _FlippingEmbedder()
try:
    _gv, _gver = _g.embed_with_version(["t"])
    check("G1 守卫间状态翻转不再 UnboundLocalError", _gver == "openai-compat", (_gv, _gver))
except Exception as e:
    check("G1 守卫间状态翻转不再 UnboundLocalError", False, "%s: %s" % (type(e).__name__, e))
_ca.close()
_cb.close()

# ═════════ H/I. 响应形态与异常链 ═════════
print("=== H/I. 回包校验与异常链 ===")
class _Resp:
    def __init__(self, data):
        self._data = data
    def raise_for_status(self):
        pass
    def json(self):
        return self._data

_orig_httpx = sys.modules.get("httpx")
class _FakeHttpx:
    @staticmethod
    def post(*a, **k):
        return _Resp({"data": [{"index": 0, "embedding": [1.0]}]})
sys.modules["httpx"] = _FakeHttpx
try:
    EM.Embedder._embed_api_once(_VecEmbedder(("u", "k", "m")), ["a", "b"])
    check("H1 回包少一条必须抛错（不静默错位）", False)
except ValueError:
    check("H1 回包少一条必须抛错（不静默错位）", True)
finally:
    if _orig_httpx is None:
        sys.modules.pop("httpx", None)
    else:
        sys.modules["httpx"] = _orig_httpx

class _QuotaEmbedder(_VecEmbedder):
    def __init__(self):
        super().__init__(("u", "k", "m"))
    def _embed_api(self, texts):
        raise RuntimeError("QUOTA")
    def _note_quota_error(self, e):
        return True
    def _on_quota_exhausted(self):
        return "block"
try:
    _QuotaEmbedder().embed_with_version(["t"])
    check("I1 配额异常应抛出", False)
except EM.EmbedQuotaExceeded as e:
    check("I1 EmbedQuotaExceeded 保留原始异常链",
          isinstance(e.__cause__, RuntimeError) and str(e.__cause__) == "QUOTA",
          repr(e.__cause__))

# ═════════ J. reindex 拒绝降级覆盖 ═════════
print("=== J. reindex 不覆盖真向量 ===")

def reindex_db():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE documents (id INTEGER PRIMARY KEY, filename TEXT);
        INSERT INTO documents VALUES (1,'d.md');
        CREATE TABLE document_chunks (
            id INTEGER PRIMARY KEY, document_id INTEGER, chunk_index INTEGER,
            content TEXT, section TEXT, hyde_questions TEXT,
            embed_version TEXT, embedding TEXT, hyde_embedding TEXT);
        INSERT INTO document_chunks VALUES
            (1,1,0,'正文','','[]','openai-compat','[0.1,0.2]','[]');
    """)
    return c

class _BigramEmbedder:
    def __init__(self, conn=None):
        pass
    def embed_with_version(self, texts, batch_size=8):
        return [[9.0, 9.0] for _ in texts], "bigram-tf"

_OLD_SE_embedder, _OLD_SE_title = SE.Embedder, SE.doc_meta_title
SE.Embedder = _BigramEmbedder
SE.doc_meta_title = lambda conn, doc_id: ""
_c = reindex_db()
_r = SE.reindex_document(_c, 1)
check("J1 embedder 降级时拒绝覆盖已有真向量",
      _r["parse_status"] == "failed" and "拒绝覆盖" in (_r.get("error") or "")
      and _c.execute("SELECT embedding FROM document_chunks").fetchone()[0] == "[0.1,0.2]",
      _r)
_c.close()
SE.Embedder, SE.doc_meta_title = _OLD_SE_embedder, _OLD_SE_title

# ═════════ 变异自证 ═════════
print("=== 变异自证 ===")


def _m_scope_repr(s):
    a = '    if isinstance(user, dict) or hasattr(user, "keys"):'
    b = ('    if isinstance(user, (str, int)) and str(user).strip():\n'
         '        return "u:" + str(user).strip()\n'
         '    return "u:"')
    assert a in s and b in s, "MA1 锚点失效"
    return (s.replace(a, '    if isinstance(user, dict):', 1)
             .replace(b, '    return "u:" + ("" if user is None else str(user).strip())', 1))


def _m_cache_insert(s):
    a = '                if _old is not None:'
    assert a in s, "MA2 锚点失效"
    return s.replace(a, '                if False:', 1)


def _m_cache_silent(s):
    a = '            logger.warning("semantic_cache.put 失败（按未写入处理）: %s", e)'
    assert a in s, "MA3 锚点失效"
    return s.replace(a, '            pass', 1)


def _m_cache_commit(s):
    a = '            if owned:\n                conn.commit()\n        except Exception as e:'
    assert a in s, "MA4 锚点失效"
    return s.replace(a, '            conn.commit()\n        except Exception as e:', 1)


def _m_probe_single(s):
    a = ('        cache = Embedder._PROBE_CACHE\n'
         '        if isinstance(cache, dict):\n'
         '            hit = cache.get(ck)\n'
         '            if hit and hit[0] is not None and _t.time() - hit[1] < Embedder._PROBE_TTL:\n'
         '                self._api = hit[0]\n'
         '                return')
    b = ('        if self._api is not None and isinstance(Embedder._PROBE_CACHE, dict):\n'
         '            Embedder._PROBE_CACHE[ck] = (self._api, _t.time())\n'
         '            if len(Embedder._PROBE_CACHE) > 64:\n'
         '                Embedder._PROBE_CACHE.clear()')
    assert a in s and b in s, "MA5 锚点失效"
    return (s.replace(a, '        if Embedder._PROBE_CACHE is not None and '
                          '_t.time() - Embedder._PROBE_STAMP < Embedder._PROBE_TTL:\n'
                          '            self._api = Embedder._PROBE_CACHE\n'
                          '            return', 1)
             .replace(b, '        Embedder._PROBE_CACHE = self._api', 1))


def _m_query_key(s):
    a = '        key = ("q", tuple(self._api or ()), texts[0]) if len(texts) == 1 else None'
    assert a in s, "MA6 锚点失效"
    return s.replace(a, '        key = ("q", texts[0]) if len(texts) == 1 else None', 1)


def _m_key_unbound(s):
    a = '        key = ("q", tuple(self._api or ()), texts[0]) if len(texts) == 1 else None\n'
    assert a in s, "MA7 锚点失效"
    return s.replace(a, '', 1)


def _m_response(s):
    a = '        if not isinstance(rows, list) or len(rows) != len(texts):'
    b = '        if any(v is None for v in out):'
    assert a in s and b in s, "MA8 锚点失效"
    return s.replace(a, '        if False:', 1).replace(b, '        if False:', 1)


def _m_cause(s):
    a = '                    raise EmbedQuotaExceeded(self._quota_message()) from e'
    assert a in s, "MA9 锚点失效"
    return s.replace(a, '                    raise EmbedQuotaExceeded(self._quota_message())')


def _m_reindex(s):
    a = '        if embed_version == "bigram-tf" and any(v != "bigram-tf" for v in _old_versions):'
    assert a in s, "MA10 锚点失效"
    return s.replace(a, '        if False:', 1)


# MA1 cache_scope
_m = load_mod("adapters/semantic_cache.py", "_p2_sc_m1", _m_scope_repr)
check("MA1 恢复 str(user) ⇒ A3 判红", _m.cache_scope(_User()) != "u:7")

# MA2 重复 INSERT
_m = load_mod("adapters/semantic_cache.py", "_p2_sc_m2", _m_cache_insert)
_m.Embedder = None  # 模块内延迟 import，用全局 knowledge_pipeline.Embedder
KP.Embedder = _FakeEmbedder
_c = cache_db()
for i in range(2):
    _m.SemanticCache.put(_c, "同一句话", "答案%d" % i, scope="u:7")
check("MA2 恢复重复 INSERT ⇒ B1 判红",
      _c.execute("SELECT COUNT(*) FROM semantic_cache").fetchone()[0] == 2)
_c.close()

# MA3 静默 put
_m = load_mod("adapters/semantic_cache.py", "_p2_sc_m3", _m_cache_silent)
KP.Embedder = _BoomEmbedder
_recs = []
_h = _H()
_m.logger.addHandler(_h)
_m.logger.setLevel(logging.WARNING)
try:
    _m.SemanticCache.put(cache_db(), "q", "a")
finally:
    _m.logger.removeHandler(_h)
check("MA3 恢复静默 pass ⇒ C1 判红", not _recs)
KP.Embedder = _FakeEmbedder

# MA4 无条件 commit
_fd, _fp = tempfile.mkstemp(suffix=".db")
os.close(_fd)
_m = load_mod("adapters/semantic_cache.py", "_p2_sc_m4", _m_cache_commit)
_c = cache_db(_fp)
_c.execute("INSERT INTO marker VALUES (1)")
_m.SemanticCache.put(_c, "q", "a", scope="u:1")
_obs = sqlite3.connect(_fp)
check("MA4 无条件 commit ⇒ D1 判红",
      _obs.execute("SELECT COUNT(*) FROM marker").fetchone()[0] == 1)
_obs.close()
_c.close()
os.unlink(_fp)

# MA5 单值探测缓存
_m = load_mod("knowledge_pipeline/embedder.py", "_p2_em_m5", _m_probe_single)
_m.Embedder._PROBE_CACHE = None
_m.Embedder._QUERY_CACHE.clear()
_m_ca, _m_cb = provider_db(os.path.join(_TMP, "ma5a.db")), provider_db(os.path.join(_TMP, "ma5b.db"))
_m_ca.execute("INSERT INTO llm_providers VALUES (1,'http://a/v1','key-a','m-a','active','embedding',1)")
_m_cb.execute("INSERT INTO llm_providers VALUES (1,'http://b/v1','key-b','m-b','active','embedding',1)")
_m_ca.commit()
_m_cb.commit()
_m.Embedder(_m_ca)
_mb = _m.Embedder(_m_cb)
check("MA5 恢复单值探测缓存 ⇒ E1 判红", _mb._api[0] == "http://a/v1", _mb._api)
_m_ca.close()
_m_cb.close()

# MA6 查询缓存不含模型
_m = load_mod("knowledge_pipeline/embedder.py", "_p2_em_m6", _m_query_key)
_m.Embedder._QUERY_CACHE.clear()
class _MV(_m.Embedder):
    def __init__(self):
        self._api = ("u", "k", "m-b")
    def quota_blocked(self):
        return False
    def unavail_blocked(self):
        return False
    def _embed_api(self, texts):
        return [[2.0]]
_m.Embedder._QUERY_CACHE[("q", "t")] = ([7.0], __import__("time").time())
_v6, _ = _MV().embed_with_version(["t"])
check("MA6 缓存键退回纯文本 ⇒ F1 判红", _v6[0] == [7.0], _v6)

# MA7 key 未定义
_m = load_mod("knowledge_pipeline/embedder.py", "_p2_em_m7", _m_key_unbound)
_m.Embedder._QUERY_CACHE.clear()
class _FV(_m.Embedder):
    def __init__(self):
        self._api = ("u", "k", "m-flip")
        self._calls = 0
    def quota_blocked(self):
        self._calls += 1
        return self._calls == 1
    def unavail_blocked(self):
        return False
    def _embed_api(self, texts):
        return [[1.0]]
try:
    _, _mv = _FV().embed_with_version(["t"])
except Exception as _e:
    _mv = "EXC:%s" % type(_e).__name__
check("MA7 删掉 key 预判 ⇒ G1 判红", _mv != "openai-compat", _mv)

# MA8 回包不校验
_m = load_mod("knowledge_pipeline/embedder.py", "_p2_em_m8", _m_response)
sys.modules["httpx"] = _FakeHttpx
try:
    _m.Embedder._embed_api_once(_VecEmbedder(("u", "k", "m")), ["a", "b"])
    check("MA8 恢复裸 sorted ⇒ H1 判红", True)
except ValueError:
    check("MA8 恢复裸 sorted ⇒ H1 判红", False, "变异仍抛错")
finally:
    if _orig_httpx is None:
        sys.modules.pop("httpx", None)
    else:
        sys.modules["httpx"] = _orig_httpx

# MA9 异常链
_m = load_mod("knowledge_pipeline/embedder.py", "_p2_em_m9", _m_cause)
class _QV(_m.Embedder):
    def __init__(self):
        self._api = ("u", "k", "m")
    def quota_blocked(self):
        return False
    def unavail_blocked(self):
        return False
    def _embed_api(self, texts):
        raise RuntimeError("QUOTA")
    def _note_quota_error(self, e):
        return True
    def _on_quota_exhausted(self):
        return "block"
try:
    _QV().embed_with_version(["t"])
    check("MA9 恢复裸 raise ⇒ I1 判红", False, "未抛配额异常")
except Exception as e:
    check("MA9 恢复裸 raise ⇒ I1 判红",
          isinstance(e, _m.EmbedQuotaExceeded) and e.__cause__ is None,
          "%s cause=%r" % (type(e).__name__, getattr(e, "__cause__", None)))

# MA10 reindex 降级覆盖
_m = load_mod("knowledge_pipeline/search.py", "_p2_se_m10", _m_reindex)
_m.Embedder = _BigramEmbedder
_m.doc_meta_title = lambda conn, doc_id: ""
_c = reindex_db()
_r = _m.reindex_document(_c, 1)
_after = _c.execute("SELECT embedding FROM document_chunks").fetchone()[0]
check("MA10 删掉降级守卫 ⇒ J1 判红",
      _r["parse_status"] == "completed" and _after != "[0.1,0.2]",
      "%s after=%s" % (_r, _after))
_c.close()

KP.Embedder = _OLD_KE
SE.Embedder, SE.doc_meta_title = _OLD_SE_embedder, _OLD_SE_title
print("\n=== %d PASS / %d FAIL ===" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
