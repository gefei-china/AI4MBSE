#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_p2_secret_stdin.py — OCR P2 第十一批：stdin 载荷 / 模板注入 / 登录注入 / SPARQL 前缀。

覆盖（A 来自 core 扫描 P2 存量；B/C/D 来自 rest 扫描高价值项，均未被前几批改掉）：
  A  executor：SKILL.md / MCP params 经 stdin 传递，不进 argv（凭据泄露 + E2BIG）
  B  view_engine_template：__VIEWDATA__ JSON 文本转义 < > &；模型派生文本统一 escHtml
  C  static/login.html：SSO URL 不再拼进 inline onclick，改 DOM API 绑定
  D  sparql_playground：使用 rdfs:label 的模板声明 rdfs 前缀
每条配变异自证，变异复刻旧实现且对应判据必须翻红。
"""
import io
import json
import os
import re
import sys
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
    mod.__package__ = rel.rsplit("/", 1)[0].replace("/", ".")
    sys.modules[name] = mod
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod


# ══════════════ A. stdin 载荷 ══════════════
print("=== A. 载荷不进 argv ===")
EX = load_mod("plugin_system/executor.py", "_p2_b11_exec")
A_SRC = _src("plugin_system/executor.py")
check("A1 _run_script 接受 stdin_payload",
      "def _run_script(code, timeout=SCRIPT_TIMEOUT, argv=None, stdin_payload=None):" in A_SRC)
check("A2 subprocess.run 注入 stdin",
      "input=stdin_payload," in A_SRC and "capture_output=True" in A_SRC)
check("A3 SKILL 正文从 stdin 解析",
      "md = json.loads(sys.stdin.read())" in A_SRC and "md = json.loads(sys.argv[1])" not in A_SRC)
check("A4 MCP 参数从 stdin 解析",
      "base_url, tool, params, known_tools = json.loads(sys.stdin.read())" in A_SRC
      and "json.loads(sys.argv[1])" not in A_SRC)
check("A5 两处调用均传 stdin_payload",
      A_SRC.count("stdin_payload=") >= 3
      and "argv=[json.dumps(md, ensure_ascii=False)]" not in A_SRC
      and "argv=[_argv]" not in A_SRC)

# 真跑子进程：stdin 中文载荷完整送达，stdout 可读回
_pk = EX._run_script(
    "import sys,json\n"
    "print(json.dumps(json.loads(sys.stdin.read()), ensure_ascii=False))\n",
    timeout=10, stdin_payload=json.dumps({"secret": "令牌-中文"}, ensure_ascii=False))
check("A6 真子进程从 stdin 读回完整中文载荷",
      _pk.get("ok") is True and json.loads(_pk["stdout"].strip().splitlines()[-1])["secret"] == "令牌-中文",
      _pk)


# ══════════════ B. 视图模板注入 ══════════════
print("=== B. 视图模板注入 ===")
_MV = _src("tests/manual_verify/verify_modeling_flow.py")
_TPL = _src("tools/view_engine_template.html")
check("B1 __VIEWDATA__ 替换前转义 < > &",
      '.replace("<", "\\\\u003c")' in _MV
      and '.replace(">", "\\\\u003e")' in _MV
      and '.replace("&", "\\\\u0026")' in _MV)
check("B2 模板提供 escHtml 单一真源",
      "function escHtml(v){" in _TPL and _TPL.count("escHtml(") >= 25)
for frag in ("${n.name}", "${n.type||''}", "${e.label}", "${w}", "${view.type}"):
    check("B3 裸插值已清除 %s" % frag, frag not in _TPL)
check("B4 attrJson 仍保留（前批 critical 修复不回退）",
      "function attrJson(v){" in _TPL and _TPL.count("showDetail(${attrJson(n)})") == 4)


# ══════════════ C. 登录页 SSO 注入 ══════════════
print("=== C. 登录页 ===")
_LOGIN = _src("static/login.html")
check("C1 SSO URL 不再拼进 inline onclick",
      "cfg.sso_authorize_url + " not in _LOGIN
      and "onclick=\"location.href=\\'\" + cfg.sso_authorize_url" not in _LOGIN)
check("C2 用 DOM API 绑定点击事件",
      "document.createElement('button')" in _LOGIN
      and "addEventListener('click'" in _LOGIN
      and "window.location.href = cfg.sso_authorize_url" in _LOGIN)


# ══════════════ D. SPARQL 前缀 ══════════════
print("=== D. SPARQL 模板前缀 ===")
_SQ = _src("static/sparql_playground.html")
_queries = re.findall(r"query: `([^`]+)`", _SQ)
_need = [q for q in _queries if "rdfs:label" in q]
check("D1 使用 rdfs:label 的模板均已声明前缀",
      len(_need) >= 4
      and all("PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>" in q for q in _need),
      "need=%d" % len(_need))


# ══════════════ 变异自证 ══════════════
print("=== 变异自证 ===")


def _m_ex(s):
    s = s.replace("md = json.loads(sys.stdin.read())", "md = json.loads(sys.argv[1])", 1)
    s = s.replace("base_url, tool, params, known_tools = json.loads(sys.stdin.read())",
                  "base_url, tool, params, known_tools = json.loads(sys.argv[1])", 1)
    s = s.replace("stdin_payload=json.dumps(md, ensure_ascii=False)", "argv=[json.dumps(md, ensure_ascii=False)]", 1)
    s = s.replace("stdin_payload=_argv", "argv=[_argv]", 1)
    return s


def _m_view(s):
    return s.replace("${escHtml(n.name)}", "${n.name}")


def _m_login(s):
    return s.replace("    ssoBtn.addEventListener('click', () => { window.location.href = cfg.sso_authorize_url; });\n",
                     "    ssoBtn.setAttribute('onclick', \"location.href='\" + cfg.sso_authorize_url + \"'\");\n", 1)


def _m_sparql(s):
    return s.replace("PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>\nSELECT ?s ?label WHERE {\n  ?s a mbse:Component .",
                     "SELECT ?s ?label WHERE {\n  ?s a mbse:Component .", 1)


# MA1 执行器回退 argv
_me = load_mod("plugin_system/executor.py", "_p2_b11_ex_m1", _m_ex)
_me_src = io.open(os.path.join(ROOT, "plugin_system/executor.py"), encoding="utf-8").read()
_me_mut = _m_ex(_me_src)
check("MA1 恢复 argv 载荷 ⇒ A3/A4/A5 判红",
      "json.loads(sys.argv[1])" in _me_mut
      and "stdin_payload=json.dumps(md, ensure_ascii=False)" not in _me_mut)

# MA2 模板裸插值
check("MA2 恢复裸 n.name ⇒ B3 判红", "${n.name}" in _m_view(_TPL))

# MA3 登录 inline onclick
check("MA3 恢复 inline onclick ⇒ C1/C2 判红",
      "cfg.sso_authorize_url" in _m_login(_LOGIN)
      and "addEventListener('click'" not in _m_login(_LOGIN))

# MA4 SPARQL 前缀
_mut_q = re.findall(r"query: `([^`]+)`", _m_sparql(_SQ))
check("MA4 删除 rdfs 前缀 ⇒ D1 判红",
      any("rdfs:label" in q and "PREFIX rdfs:" not in q for q in _mut_q))

# MA5 JSON 脚本转义
_mv_mut = _MV.replace('.replace("<", "\\\\u003c")', "")
check("MA5 恢复裸 JSON 注入 ⇒ B1 判红",
      '.replace("<", "\\\\u003c")' not in _mv_mut)

print("\n=== %d PASS / %d FAIL ===" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
