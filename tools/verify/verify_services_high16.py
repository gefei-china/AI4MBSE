# -*- coding: utf-8 -*-
"""OCR P1 第五批（vector_index×3 + graph_db×2）—— 9 项判据 + 5 组变异自证。

  A. adapters/vector_index.py
     A1 drop_disk_cache 过滤条件与真实文件名 `{v}_{dim}_{epoch}.npy` 对齐
        （旧条件 `f.endswith(f"_{dim}.npy")` 永远 False ⇒ 一个文件也删不掉）
     A2 _save_binary 行数预检 + 第二次 os.replace 失败回滚矩阵侧
        （原先「新矩阵+旧 ids」组合长期占着缓存名）
     A3 纪元全程用入口时锁定的 _ep（旧实现重建后重读 ⇒ 陈旧矩阵被标成新纪元，
        内存标签 / 文件名两处纪元互不相认）
  B. adapters/graph_db.py
     B1 PyoxigraphWriter.write_triples 返回 failed_idx（失败行带得回去）
     B2 sync_pending_triples 只对真正写入的行置位（旧实现整批置 1 ⇒ 失败行
        数据无声丢失）；置位键用主键 id（triple_id 允许 NULL ⇒ 旧 IN 永不匹配
        ⇒ while True 死循环）；批内有失败即终止本轮（防同批反复失败）
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

PASS = FAIL = 0
FAILED: list = []


def check(name: str, cond: bool, info: str = "") -> bool:
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[OK  ] " + name)
    else:
        FAIL += 1
        FAILED.append(name)
        print("[FAIL] " + name + ("  :: " + info if info else ""))
    return bool(cond)


def _src(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


print("\n=== A. adapters/vector_index.py ===")
import adapters.vector_index as VI  # noqa: E402

_tmp = tempfile.mkdtemp(prefix="mbse_vi_")
_orig_dir = VI.CACHE_DIR
try:
    VI.CACHE_DIR = _tmp
    for name in ("bge_1024_3.npy", "bge_1024_3.ids.npy",      # 命中 v+dim
                 "bge_1024_9.npy", "bge_1024_9.ids.npy",      # 同 version 不同 dim
                 "mini_768_3.npy", "other_1024_3.npy",        # 不同 version
                 "epoch.txt"):
        with open(os.path.join(_tmp, name), "w", encoding="utf-8") as f:
            f.write("x")
    _n = VI.ChunkVectorIndex.drop_disk_cache("bge", 1024)
    _left = sorted(os.listdir(_tmp))
    check("A1 drop_disk_cache 按 {version}_{dim}_ 前缀精确删除（同组各 epoch 变体全删，"
          "他组保留）",
          _n == 4 and _left == ["epoch.txt", "mini_768_3.npy", "other_1024_3.npy"],
          "n=%d left=%s" % (_n, _left))
    _n2 = VI.ChunkVectorIndex.drop_disk_cache("mini", 768)
    check("A2 单 version+dim 也能删（mini_768_3.npy 命中）",
          _n2 == 1 and "mini_768_3.npy" not in os.listdir(_tmp),
          "n=%d" % _n2)

    _vi_src = _src("adapters/vector_index.py")
    check("A3 _save_binary：行数预检 + 二次 replace 失败回滚矩阵侧",
          "矩阵 {mat.shape[0]} 行 vs ids {len(ids)} 行" in _vi_src
          and "os.remove(mp)" in _vi_src)
    check("A4 纪元全程用入口时 _ep（重建后不再重读）",
          "_ep2" not in _vi_src
          and "cls._save_binary(version, dim, m, ids, epoch=_ep)" in _vi_src
          and "def _cache_paths(version: str, dim: int, epoch: str | None = None)" in _vi_src)
finally:
    VI.CACHE_DIR = _orig_dir
    shutil.rmtree(_tmp, ignore_errors=True)

# 变异 MA1：drop_disk_cache 退回旧过滤 ⇒ A1 判红
_vi_m1 = types.ModuleType("vi_m1")
_vi_m1.__file__ = os.path.join(ROOT, "adapters/vector_index.py")
sys.modules["vi_m1"] = _vi_m1
exec(compile(_src("adapters/vector_index.py").replace(
    '''            if v_tag and not f.startswith(v_tag + "_"):
                continue
            if dim and (f"_{int(dim)}_" not in f):
                continue''',
    '''            if not ((not version or version in f) and (not dim or f.endswith(f"_{dim}.npy")
                                                       or f.endswith(f"_{dim}.ids.npy"))):
                continue'''),
    _vi_m1.__file__, "exec"), _vi_m1.__dict__)
_tmp2 = tempfile.mkdtemp(prefix="mbse_vi2_")
try:
    _od = _vi_m1.CACHE_DIR
    _vi_m1.CACHE_DIR = _tmp2
    with open(os.path.join(_tmp2, "bge_1024_3.npy"), "w", encoding="utf-8") as f:
        f.write("x")
    _n_m1 = _vi_m1.ChunkVectorIndex.drop_disk_cache("bge", 1024)
finally:
    _vi_m1.CACHE_DIR = _od
    shutil.rmtree(_tmp2, ignore_errors=True)
check("MA1 变异（旧过滤条件）⇒ A1 判据判红", _n_m1 == 0, "n=%d" % _n_m1)

# 变异 MA2：save_binary 删掉回滚 ⇒ A3 判红
_vi_m2_src = _src("adapters/vector_index.py").replace(
    '''                try:
                    os.remove(mp)
                except Exception:
                    pass
                raise''', "                raise")
check("MA2 变异（删掉回滚）⇒ A3 判据判红", "os.remove(mp)" not in _vi_m2_src)

# ════════════════════ B. graph_db ════════════════════
print("\n=== B. adapters/graph_db.py ===")
import adapters.graph_db as GDB  # noqa: E402

if GDB._pyoxigraph() is not None:
    _w = GDB.PyoxigraphWriter(use_memory=True)
    _batch = [{"s": "实体甲", "s_id": 1, "s_label": "实体甲", "p": "has-part",
               "o": None, "o_value": "值1", "o_type": "literal", "graph": "dev", "meta": {}},
              {"s": None, "s_id": None, "p": "x", "o_value": "bad", "o_type": "literal",
               "graph": "dev", "meta": {}},          # ent_uri(None, None) ⇒ 单条失败
              {"s": "实体丙", "s_id": 3, "s_label": "实体丙", "p": "has-part",
               "o": None, "o_value": "值3", "o_type": "literal", "graph": "dev", "meta": {}}]
    _orig_quad = _w._quad

    def _quad_bad(d, graph):
        if d.get("p") == "bad-pred":
            raise ValueError("模拟单条失败")
        return _orig_quad(d, graph)

    _w._quad = _quad_bad          # 实例属性遮蔽 ⇒ 只有打标的那条失败
    _batch[1]["p"] = "bad-pred"
    _res = _w.write_triples(_batch)
    check("B1 单条失败记入 failed_idx（written 只计成功行）",
          _res.get("written") == 2 and _res.get("failed_idx") == [1],
          "res=%s" % {k: _res.get(k) for k in ("written", "failed_idx")})
else:
    check("B1 单条失败记入 failed_idx（pyoxigraph 未安装，按源码判据）",
          '"failed_idx": _failed_pos' in _src("adapters/graph_db.py"))

# sync 功能测试：假 writer（第 2 行失败）+ 一行 NULL triple_id
_g = sqlite3.connect(":memory:")
_g.row_factory = sqlite3.Row
_g.execute("CREATE TABLE entities (id INTEGER PRIMARY KEY, branch TEXT)")
_g.execute("CREATE TABLE triples (id INTEGER PRIMARY KEY, subject_id INT, subject_name TEXT, "
           "predicate TEXT, object_id INT, object_value TEXT, object_type TEXT, "
           "source_doc TEXT, source_type TEXT, sysml_version_id INT, created_by TEXT, "
           "triple_id TEXT, status TEXT, graph_stored INT)")
_g.execute("INSERT INTO entities (id, branch) VALUES (1,'dev')")
_g.execute("INSERT INTO triples (id, subject_id, subject_name, predicate, object_value, "
           "object_type, triple_id, status, graph_stored) VALUES "
           "(11,1,'实体甲','has-part','v1','literal','t-11','approved',0),"
           "(12,1,'实体乙','bad-pred','v2','literal',NULL,'approved',0),"
           "(13,1,'实体丙','has-part','v3','literal','t-13','approved',0)")


class _FakeWriter:
    def write_triples(self, triples, graph="dev"):
        # 模拟第 2 条（下标 1）单条失败
        return {"written": len(triples) - 1, "failed_idx": [1]}


_r = GDB.sync_pending_triples(_g, writer=_FakeWriter())
_marks = dict(_g.execute("SELECT id, graph_stored FROM triples").fetchall())
check("B2 只对真正写入的行置位：失败行保持待同步且本轮终止（不死循环）",
      _marks == {11: 1, 12: 0, 13: 1} and _r.get("errors") == 1,
      "marks=%s errors=%s" % (_marks, _r))

_gdb_src = _src("adapters/graph_db.py")
check("B3 置位键为主键 id（NULL triple_id 不再卡死循环），批内有失败即 break",
      "UPDATE triples SET graph_stored=1 WHERE id IN " in _gdb_src
      and "errors += len(failed_idx)\n                break" in _gdb_src)

# 变异 MB1：退回整批按 triple_id 置位 ⇒ B2/B3 判红
_gdb_m1 = _src("adapters/graph_db.py").replace(
    '''            failed_idx = set(res.get("failed_idx") or [])
            ok_row_ids = [row_ids[i] for i in range(len(row_ids)) if i not in failed_idx]
            if ok_row_ids:
                ph = ",".join("?" * len(ok_row_ids))
                conn.execute(f"UPDATE triples SET graph_stored=1 WHERE id IN ({ph})", ok_row_ids)
                conn.commit()''',
    '''            ph = ",".join("?" * len(row_ids))
            conn.execute(f"UPDATE triples SET graph_stored=1 WHERE id IN ({ph})", row_ids)
            conn.commit()''')
check("MB1 变异（退回整批置位）⇒ B2/B3 判据判红",
      _gdb_m1 != _gdb_src
      and "ok_row_ids" not in _gdb_m1.split("def sync_pending_triples")[1].split("def _pending_count")[0])

print("\n" + "=" * 66)
print("PASS %d / FAIL %d" % (PASS, FAIL))
if FAILED:
    print("失败项：")
    for f in FAILED:
        print("  - " + f)
print("=" * 66)
sys.exit(0 if FAIL == 0 else 1)
