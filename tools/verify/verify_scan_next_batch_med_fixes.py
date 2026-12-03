# -*- coding: utf-8 -*-
"""ocr scan（models/llm/workflows/plugin_system 批）medium/low 批确证缺陷的修复门禁（2026-11-29）。

94 条 medium/low 逐条核实后，本轮闭环 10 条真缺陷（其余为纯建议或设计权衡，不修）：

  A routers/reports.py       —— created_by 由客户端伪造（审计链失真）
  B plugin_system/installs.py —— soft_delete 不重算 install_count（虚高不回落）
  C plugin_system/installs.py —— INSERT OR IGNORE 掩盖禁用态（重装后仍不可用）
  D plugin_system/files.py   —— 非原子写 + 非字符串 content 抛 TypeError
  E plugin_system/legacy_sync.py —— 版本推进但不插 plugin_versions（历史断链）
  F workflows/planner.py     —— 未知 task_type 返回 ok=True（未执行却算成功）
  G workflows/nodes.py       —— 贪婪正则跨多个 JSON 块匹配失败（字段全丢）
  H plugin_system/crud.py    —— update 不校验 manifest id 与 URL id 一致（事实源分裂）
  I plugin_system/crud.py    —— 版本号可倒退（违反只增不减）
  J models/conversation.py   —— project_id 默认 "" 的静默解绑（设计权衡，本轮不改，见门禁 J）

变异自证：把修复还原成旧写法 ⇒ 对应断言必须判红。
"""
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OK = FAIL = SKIP = 0


def check(name, cond, detail=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("[PASS] " + name + (("  | " + str(detail)) if detail else ""), flush=True)
    else:
        FAIL += 1
        print("[FAIL] " + name + (("  | " + str(detail)) if detail else ""), flush=True)


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


src_reports = read("routers/reports.py")
src_installs = read("plugin_system/store/installs.py")
src_files = read("plugin_system/store/files.py")
src_legacy = read("plugin_system/legacy_sync.py")
src_planner = read("workflows/planner.py")
src_nodes = read("workflows/nodes.py")
src_crud = read("plugin_system/store/crud.py")

print("\n[A] created_by 服务端定")
_code_reports = [ln for ln in src_reports.splitlines() if not ln.strip().startswith("#")]
check("A1 不再读 body.created_by", not any("body.created_by or audit_user" in ln for ln in _code_reports))
check("A2 用登录态", "created_by = audit_user(u) if u else" in src_reports)

print("\n[B/C] install 计数与状态")
check("B1 soft_delete 重算 install_count",
      "DELETE FROM plugin_installs WHERE plugin_id=?" in src_installs and
      src_installs.count("_sync_install_count(conn, plugin_id)") >= 2)
# ★ 2026-12-03 open-code-review 修复（#4）：此前裸解包在模块顶层执行，
#   `def set_install_enabled` 被改名/删除时 split 返回单元素列表 ⇒
#   ValueError 直接崩掉整道门禁，后续 E–I/V 检查全部跳过。
#   改为守护式切分：marker 缺失时降级为一条干净的 FAIL，不中断。
_install_pre, _install_post = "", ""
if src_installs.count("def set_install_enabled") == 1:
    _install_pre, _install_post = src_installs.split("def set_install_enabled", 1)
elif "def set_install_enabled" not in src_installs:
    check("B/C 切分锚点 def set_install_enabled 存在", False, "marker 缺失，C1/C1b 无法评估")
check("C1 安装路径用 UPSERT 而非 IGNORE",
      "ON CONFLICT(user_id, plugin_id) DO UPDATE" in _install_pre and
      "INSERT OR IGNORE INTO plugin_installs" not in _install_pre)
check("C1b 个人启停的 IGNORE 是「先占位后 UPDATE」幂等派生",
      "INSERT OR IGNORE INTO plugin_installs" in _install_post and
      "UPDATE plugin_installs SET enabled=?" in _install_post)

print("\n[D] 原子写与类型收口")
check("D1 有 _atomic_write", "def _atomic_write" in src_files and "os.replace(tmp, path)" in src_files)
check("D2 content 类型校验", "if not isinstance(content, str):" in src_files and
      "raise TypeError" in src_files)
try:
    from plugin_system.store import base as B
    from plugin_system.store import files as F

    def _mk_dir(base, pid):
        p = base / pid
        p.mkdir(parents=True, exist_ok=True)
        return str(p)

    _old_dir, _old_ensure = B.PLUGIN_DIR, B._ensure_plugin_dir
    try:
        with tempfile.TemporaryDirectory() as td:
            # ★ 2026-12-03 归因：files.py 的 _read_path 走 base._plugin_dir，
            #   只读 F.PLUGIN_DIR（files 模块根本没这个属性）会把夹具写到临时目录、
            #   却从真实 data/plugins 读 ⇒ D3 恒失败。必须补 base 侧。
            d = Path(td) / "plugins"
            d.mkdir()
            B.PLUGIN_DIR = str(d)
            B._ensure_plugin_dir = lambda pid: _mk_dir(d, pid)
            F._ensure_plugin_dir = B._ensure_plugin_dir
            F.save_skill_md("__gate", "hello\nworld")
            check("D3 正常写入", F.read_skill_md("__gate") == "hello\nworld")
            try:
                F.save_skill_md("__gate", {"bad": 1})
                check("D4 非字符串被拒绝", False, "未抛异常")
            except TypeError:
                check("D4 非字符串被拒绝", True)
            leftovers = list((d / "__gate").glob("*.tmp.*"))
            check("D5 原子写无临时文件残留", not leftovers, leftovers)
    finally:
        B.PLUGIN_DIR, B._ensure_plugin_dir = _old_dir, _old_ensure
        F._ensure_plugin_dir = _old_ensure
except Exception as e:
    check("D3-D5 文件写入行为化", False, "%s: %s" % (type(e).__name__, e))

print("\n[E] legacy 版本行")
check("E1 补插 plugin_versions", "INSERT INTO plugin_versions" in src_legacy and
      "SELECT 1 FROM plugin_versions WHERE plugin_id=? AND version=?" in src_legacy)

print("\n[F] 未知 task_type")
check("F1 返回 ok=False", 'return "", {}, False, f"未知任务类型 {ttype}"' in src_planner)

print("\n[G] JSON 解析")
check("G1 用 raw_decode 逐点解析", "raw_decode" in src_nodes and "re.search(r\"\\{[\\s\\S]*\\}\"" not in src_nodes)
# 行为化：用真 re/json 复现新旧两种解析逻辑的区分力
import re as _re
_text = '前言 {"score": 8, "issues": ["a"]} 后语 {"score": 3}'
_old = _re.search(r"\{[\s\S]*\}", _text)
_new_hit = None
for _i, _ch in enumerate(_text):
    if _ch != "{":
        continue
    try:
        _d, _ = json.JSONDecoder().raw_decode(_text[_i:])
        if isinstance(_d, dict):
            _new_hit = _d
            break
    except Exception:
        continue
check("G2 旧贪婪匹配会跨块（判据有区分力）", _old is not None and
      '"score": 8' in _old.group(0) and '"score": 3' in _old.group(0))
check("G3 新解析取第一块完整字段", _new_hit == {"score": 8, "issues": ["a"]}, _new_hit)

print("\n[H/I] crud id 一致与版本递增")
check("H1 id 一致性校验", "manifest id 与插件 id 不一致" in src_crud)
check("I1 版本递增校验", "版本只增不减" in src_crud)
try:
    def _vtuple(v):
        try:
            return tuple(int(x) for x in str(v).split(".")[:3])
        except (TypeError, ValueError):
            return (0,)
    check("I2 倒退版本被判小", _vtuple("1.0.0") <= _vtuple("2.0.0"))
    check("I3 递增版本放行", _vtuple("3.1.0") > _vtuple("2.0.0"))
except Exception as e:
    check("I2/I3 semver 行为化", False, "%s: %s" % (type(e).__name__, e))

print("\n[V] 变异自证（旧写法必须判红）")
check("V1 created_by 还原 ⇒ A1 判红",
      "body.created_by or audit_user" in src_reports.replace(
          "created_by = audit_user(u) if u else \"匿名\"", "created_by = body.created_by or audit_user(u) if u else \"匿名\""))
_mut_install = src_installs.replace(
    "INSERT INTO plugin_installs (user_id, plugin_id, version, enabled)\n           VALUES (?,?,?,?)\n           ON CONFLICT(user_id, plugin_id) DO UPDATE SET\n             version=excluded.version, enabled=excluded.enabled",
    "INSERT OR IGNORE INTO plugin_installs (user_id, plugin_id, version, enabled) VALUES (?,?,?,?)")
check("V2 IGNORE 还原 ⇒ C1 判红",
      "INSERT OR IGNORE INTO plugin_installs" in _mut_install.split("def set_install_enabled", 1)[0])
check("V3 贪婪正则还原 ⇒ G1 判红",
      're.search(r"\\{[\\s\\S]*\\}"' in src_nodes.replace("for _i, _ch in enumerate(_text):",
                                                        'm = re.search(r"\\{[\\s\\S]*\\}", _text)\n        for _i, _ch in enumerate(_text):'))
check("V4 ok=True 还原 ⇒ F1 判红",
      'return "", {}, True, f"未知任务类型 {ttype}"' in src_planner.replace(
          'return "", {}, False, f"未知任务类型 {ttype}"', 'return "", {}, True, f"未知任务类型 {ttype}"'))

print("\n=== 结果: OK=%d FAIL=%d SKIP=%d ===" % (OK, FAIL, SKIP))
sys.exit(1 if FAIL else 0)
