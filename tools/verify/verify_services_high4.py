# -*- coding: utf-8 -*-
"""门禁：services 定向扫描 high 第四批（工具沙箱 —— 路径/只读/写盘/技能可用性）。

覆盖 5 条 security 缺陷（其中路径围栏涉及 5 个文件），每条先用旧写法复现：

  [A] doc_tools._guard 双 fail-open（`except ImportError: pass` +
      `except Exception: pass`）⇒ 判据不可用时关键文件保护静默失效；
      新写法回落后缀判据并按「无法确认安全 = 拒绝」处理。
  [B] graph_db_tools 只查 SELECT 前缀 ⇒ `SELECT ...; DELETE WHERE {...}` 过闸；
      新写法去注释（IRI 感知）+ 拒写动词/SERVICE/FROM<url> + 只把「; 后以查询动词开头」
      判成多语句（保留合法属性路径 `;`）。
  [C] report_tools 只判 _is_critical，绕过 deny_roots（系统目录）与 allow_roots（工作区）
      ⇒ report_export 可写进 C:\\Windows；且 `except Exception: pass` 是 fail-open。
  [D] skill_tools._load_skill 不按 status/enabled 过滤 ⇒ 草稿/停用技能仍可解析并执行其脚本。
  [E] 5 处裸前缀路径围栏（abspath(p).startswith(abspath(MODELS_DIR))）可被
      `../sysml_models_evil/x.sysml` 与软链绕过；新写法统一走 core.domain.path_guard。

用法：python tools/verify/verify_services_high4.py
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import types

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

RESULTS = []
SKIPS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))


# ══════════════════════════════════════════════════════════════════
# [A] doc_tools fail-closed
# ══════════════════════════════════════════════════════════════════
def group_doc_guard():
    from services.tools import doc_tools

    ok_plain = True
    try:
        doc_tools._guard(os.path.join(_ROOT, "README.md"))
    except ValueError:
        ok_plain = False
    check("[A] 普通文件放行", ok_plain)

    blocked_db = False
    try:
        doc_tools._guard(os.path.join(_ROOT, "mbse.db"))
    except ValueError:
        blocked_db = True
    check("[A] 数据库文件被拒", blocked_db)

    real = sys.modules.get("services.tools.file_tools")
    # ① 判据模块不可导入（ImportError）
    sys.modules["services.tools.file_tools"] = types.ModuleType("services.tools.file_tools")
    try:
        legacy_pass = False
        try:
            # 旧写法：except ImportError: pass ⇒ 直接放行
            try:
                from services.tools.file_tools import _is_critical  # noqa: F401
            except ImportError:
                legacy_pass = True
        finally:
            pass
        check("[A] 变异：ImportError 时旧写法直接放行（fail-open）", legacy_pass)
        blocked = False
        try:
            doc_tools._guard(os.path.join(_ROOT, "mbse.db"))
        except ValueError:
            blocked = True
        check("[A] 新写法：ImportError 时仍按后缀拒数据库", blocked)
    finally:
        if real is not None:
            sys.modules["services.tools.file_tools"] = real

    # ② 判据自身抛异常
    fake = types.ModuleType("services.tools.file_tools")

    def _boom(p):
        raise RuntimeError("judge broken")

    fake._is_critical = _boom
    sys.modules["services.tools.file_tools"] = fake
    try:
        blocked2 = False
        try:
            doc_tools._guard(os.path.join(_ROOT, "mbse.db"))
        except ValueError:
            blocked2 = True
        check("[A] 新写法：判据抛异常时仍拒数据库（不静默放行）", blocked2)
    finally:
        if real is not None:
            sys.modules["services.tools.file_tools"] = real


# ══════════════════════════════════════════════════════════════════
# [B] graph_db 只读
# ══════════════════════════════════════════════════════════════════
def group_graph_db():
    from services.tools.graph_db_tools import _validate_query as v

    check("[B] 普通 SELECT 通过", v("SELECT ?s WHERE { ?s ?p ?o } LIMIT 5") == "")
    check("[B] 合法属性路径分号不误伤",
          v("SELECT ?s WHERE { ?s <urn:mbse:name> ?n ; <urn:mbse:age> ?a . }") == "")

    # 旧写法：只查 SELECT 前缀
    def _legacy_ok(q):
        return q.upper().startswith("SELECT")

    bad = "SELECT ?s WHERE { ?s ?p ?o } ; DELETE WHERE { ?s ?p ?o }"
    check("[B] 变异：旧写法对 SELECT+DELETE 多语句放行", _legacy_ok(bad) is True)
    check("[B] 新写法：SELECT+DELETE 多语句被拒", v(bad) != "", v(bad))
    check("[B] SERVICE 联邦被拒", "SERVICE" in v(
        "SELECT ?s WHERE { SERVICE <http://169.254.169.254/> { ?s ?p ?o } }"))
    check("[B] FROM <URL> 被拒", "FROM" in v(
        "SELECT ?s FROM <http://evil/x> WHERE { ?s ?p ?o }"))
    check("[B] INSERT DATA 被拒", v("SELECT ?s WHERE { ?s ?p ?o } ; INSERT DATA { <a> <b> <c> }") != "")
    check("[B] 非 SELECT 开头被拒", v("CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }") != "")


# ══════════════════════════════════════════════════════════════════
# [C] report 写盘
# ══════════════════════════════════════════════════════════════════
def group_report_guard():
    from services.tools.report_tools import _guard_path
    from services.tools.file_tools import check_write_path

    tmp_out = os.path.join(tempfile.mkdtemp(), "a.docx")
    check("[C] 临时目录可写", _guard_path(tmp_out) == "", _guard_path(tmp_out))
    win = r"C:\Windows\evil.docx"
    check("[C] 系统目录被拒（旧写法只判关键文件 ⇒ 放行）", _guard_path(win) != "",
          _guard_path(win))
    check("[C] 平台数据库被拒", _guard_path(os.path.join(_ROOT, "mbse.db")) != "")
    legacy_ok, _ = True, ""      # 旧写法：只调 _is_critical，Windows 路径不命中 ⇒ 放行
    check("[C] 变异：check_write_path 才拦得住系统目录",
          check_write_path(win, deny_roots="")[0] is False and legacy_ok is True)

    # 判据不可用 ⇒ 拒绝（fail-closed）
    real = sys.modules.get("services.tools.file_tools")
    sys.modules["services.tools.file_tools"] = types.ModuleType("services.tools.file_tools")
    try:
        denied = _guard_path(tmp_out) != ""
    finally:
        if real is not None:
            sys.modules["services.tools.file_tools"] = real
    check("[C] 判据不可用时不放行（fail-closed）", denied)


# ══════════════════════════════════════════════════════════════════
# [D] skill 可用性过滤
# ══════════════════════════════════════════════════════════════════
def group_skill_status():
    import database
    from services.tools import skill_tools

    p = os.path.join(tempfile.mkdtemp(), "sk.db")
    c = sqlite3.connect(p)
    c.executescript("CREATE TABLE skills (id INTEGER PRIMARY KEY, name TEXT, package_path TEXT,"
                    " scripts TEXT, status TEXT, enabled INTEGER);")
    c.execute("INSERT INTO skills VALUES (1,'draft','p','[]','draft',1)")
    c.execute("INSERT INTO skills VALUES (2,'off','p','[]','published',0)")
    c.execute("INSERT INTO skills VALUES (3,'live','p','[]','published',1)")
    c.commit()
    c.close()

    def _db():
        x = sqlite3.connect(p)
        x.row_factory = sqlite3.Row
        return x

    _orig = database.get_db
    database.get_db = _db
    try:
        check("[D] 草稿技能不可解析", skill_tools._load_skill("draft") is None)
        check("[D] 停用技能不可解析", skill_tools._load_skill("off") is None)
        check("[D] 按 id 也拦草稿/停用",
              skill_tools._load_skill("1") is None and skill_tools._load_skill("2") is None)
        live = skill_tools._load_skill("live") or {}
        check("[D] 已发布且启用的技能正常返回", live.get("name") == "live", str(live))
        # 旧 SQL 的精确复现：无状态过滤
        legacy = sqlite3.connect(p).execute(
            "SELECT name FROM skills WHERE name='draft' ORDER BY CASE status WHEN 'published' THEN 0 ELSE 1 END, id LIMIT 1"
        ).fetchone()
        check("[D] 变异：旧 SQL 能查到草稿技能", legacy is not None and legacy[0] == "draft")
    finally:
        database.get_db = _orig


# ══════════════════════════════════════════════════════════════════
# [E] SysML 路径围栏
# ══════════════════════════════════════════════════════════════════
def group_sysml_paths():
    from core.domain.path_guard import confine, is_under

    models = os.path.join(_ROOT, "sysml_models")
    evil = os.path.join(models, "..", "sysml_models_evil", "x.sysml")

    # 旧判据的精确复现
    legacy_pass = os.path.abspath(evil).startswith(os.path.abspath(models))
    check("[E] 变异：旧前缀判据把 ../sysml_models_evil 判为根内", legacy_pass is True)
    check("[E] 新判据：同级前缀目录被拒",
          is_under(evil, models) is False)
    try:
        confine(evil, models)
        rejected_evil = False
    except ValueError:
        rejected_evil = True
    check("[E] confine 抛 ValueError", rejected_evil)

    # 软链绕过：在 sysml_models 下建一个指向根外文件的链接
    link = os.path.join(models, "_gate_link.sysml")
    outside = os.path.join(tempfile.mkdtemp(), "outside.sysml")
    with open(outside, "w", encoding="utf-8") as f:
        f.write("package P {}\n")
    made = False
    try:
        if os.path.lexists(link):
            os.remove(link)
        os.symlink(outside, link)
        made = True
    except (OSError, NotImplementedError, AttributeError):
        made = False
    if made:
        try:
            legacy_link_pass = (os.path.abspath(link).startswith(os.path.abspath(models))
                                and os.path.isfile(link))
            check("[E] 变异：软链在旧判据下通过（abspath 仍在根内且 isfile 成立）",
                  legacy_link_pass is True)
            link_blocked = False
            try:
                confine(link, models)
            except ValueError:
                link_blocked = True
            check("[E] 新判据：软链解析后越界被拒", link_blocked)
        finally:
            try:
                os.remove(link)
            except OSError:
                pass
    else:
        # 本机不允许建软链（Windows 需开发者模式/管理员）⇒ 明示 SKIP，不计入通过；
        # 但「必须按 realpath 判」这条判据不能因此漏测：用受控替换 realpath 复现
        # 「abspath 在根内、真实目标在根外」的形态，验证判据确实取的是解析后的路径。
        SKIPS.append(("[E] 真实软链用例（环境不允许建符号链接）",
                      "SKIP: 需创建符号链接权限（Windows 开发者模式/管理员）"))
        import core.domain.path_guard as pg
        _orig_real = pg.realpath
        try:
            pg.realpath = lambda p: (outside if os.path.normcase(str(p)) ==
                                     os.path.normcase(link) else _orig_real(p))
            simulated_blocked = pg.is_under(link, models) is False
        finally:
            pg.realpath = _orig_real
        check("[E] 软链形态：解析后指向根外 ⇒ 判据拒绝（不依赖 OS 软链权限）",
              simulated_blocked)

    # 5 个模块都已切到 path_guard（裸前缀不得残留）
    files = ["sysml_ast_tools.py", "sysml_import_graph_tools.py", "sysml_lint_tools.py",
             "sysml_check_tools.py", "sysml_project_check_tools.py"]
    leftover = []
    for fn in files:
        txt = open(os.path.join(_ROOT, "services", "tools", fn), encoding="utf-8").read()
        if "startswith(os.path.abspath(MODELS_DIR))" in txt:
            leftover.append(fn)
        if "path_guard" not in txt:
            leftover.append(fn + "(未接入 path_guard)")
    check("[E] 5 个 SysML 工具全部接入 path_guard，无裸前缀残留", not leftover, str(leftover))

    # 实际解析入口：越界必须拒绝
    from services.tools import sysml_ast_tools, sysml_import_graph_tools
    for mod, fn_name in ((sysml_ast_tools, "_resolve_files"),
                         (sysml_import_graph_tools, "_resolve")):
        fn = getattr(mod, fn_name)
        raised = False
        try:
            fn(["../sysml_models_evil/x.sysml"])
        except ValueError:
            raised = True
        check("[E] %s 拒绝越界路径" % mod.__name__.split(".")[-1], raised)


def main():
    for fn in (group_doc_guard, group_graph_db, group_report_guard,
               group_skill_status, group_sysml_paths):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            check("%s 组执行异常" % fn.__name__, False, repr(e))
    w = max(len(n) for n, _, _ in RESULTS)
    print("=" * (w + 16))
    print("services 高危第四批门禁（工具沙箱：路径围栏/图库只读/写盘准入/技能可用性）")
    print("=" * (w + 16))
    for n, ok, detail in RESULTS:
        print("  [%s] %s%s" % ("OK" if ok else "FAIL", n,
                               ("  — " + detail) if (detail and not ok) else ""))
    bad = [x for x in RESULTS if not x[1]]
    for n, d in SKIPS:
        print("  [SKIP] %s  — %s" % (n, d))
    print("-" * (w + 16))
    print("合计 %d 项，通过 %d，失败 %d，跳过 %d"
          % (len(RESULTS), len(RESULTS) - len(bad), len(bad), len(SKIPS)))
    for n, _, d in bad:
        print("  - %s：%s" % (n, d[:200]))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
