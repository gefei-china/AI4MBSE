# -*- coding: utf-8 -*-
"""`sysml_ast.parse_strict` 的**失败原因可区分性**（2026-12-03）。

事故背景（真机验证时踩中）
--------------------------
`parse_ast` 的四种失败成因被压成同一句「解析器不可用（缺少 java-runtime /
checker.jar / sysml.library，或解析超时）」：

| 真实成因 | 旧报错指向 | 后果 |
|---|---|---|
| 资产缺失 | 资产缺失 ✅ | — |
| 胶水类编译失败（javac 非零退出） | 资产缺失 ❌ | 去查 java-runtime，白查 |
| 子进程异常（超时/OSError） | 解析超时 ✅ | — |
| **模型本身语法错（ok=false）** | 资产缺失 ❌ | 改代码环境，实际要改模型 |

实测代价：`POST /import-candidates` 500，报「缺 java-runtime」，而 `java.exe` /
`checker.jar` / `sysml.library` 全在，CLI 直调同一段代码也能解析成功 —— 方向被带偏两轮。

判据（本测试锁定的契约）
------------------------
**每一种失败都必须报出「属于哪一类」**，且资产缺失时**点名是哪个路径**。
只断言"抛了 RuntimeError"是不够的 —— 那正是旧实现也能通过的空转断言。
"""
import types

import pytest

from core.domain import sysml_ast as sa

_CODE = "package Demo { part def Alpha; part def Beta; }"


def test_资产缺失时点名路径(monkeypatch, tmp_path):
    """缺 java 时必须说「资产缺失」并给出缺失路径，而不是笼统的"解析器不可用"。"""
    missing = str(tmp_path / "nope" / "java.exe")
    monkeypatch.setattr(sa, "JAVA", missing)
    with pytest.raises(RuntimeError) as ei:
        sa.parse_strict(_CODE)
    msg = str(ei.value)
    assert "资产缺失" in msg, msg
    assert "java.exe" in msg and tmp_path.name in msg, msg


def test_胶水类编译失败必须单独成类(monkeypatch):
    """资产齐全但 javac 失败 ⇒ 必须报「胶水类编译失败」，不能混进"资产缺失"。"""
    monkeypatch.setattr(sa, "_asset_gaps", lambda: [])
    monkeypatch.setattr(sa, "_ensure_class", lambda: False)
    with pytest.raises(RuntimeError) as ei:
        sa.parse_strict(_CODE)
    msg = str(ei.value)
    assert "胶水类编译失败" in msg, msg
    assert "资产缺失" not in msg, msg


def test_子进程异常带上异常类型(monkeypatch):
    """java 拉不起来 ⇒ 报「子进程异常 + 异常类型」，便于区分"机器/权限"与"模型错"。"""
    monkeypatch.setattr(sa, "_asset_gaps", lambda: [])
    monkeypatch.setattr(sa, "_ensure_class", lambda: True)

    def _boom(*a, **k):
        raise TimeoutExpiredStub("模拟超时")

    class TimeoutExpiredStub(Exception):
        pass

    monkeypatch.setattr(sa.subprocess, "run", _boom)
    with pytest.raises(RuntimeError) as ei:
        sa.parse_strict(_CODE)
    msg = str(ei.value)
    assert "子进程异常" in msg and "TimeoutExpiredStub" in msg, msg


def test_模型语法错不得被报成环境问题(monkeypatch):
    """解析器正常返回 ok=false（模型语法错）⇒ 报错必须指向**模型**，不是 java/库。"""
    monkeypatch.setattr(sa, "_asset_gaps", lambda: [])
    monkeypatch.setattr(sa, "_ensure_class", lambda: True)
    fake = types.SimpleNamespace(
        stdout=b'{"ok": false, "error": "no viable alternative at input \'part def\'"}',
        stderr=b"", returncode=0)
    monkeypatch.setattr(sa.subprocess, "run", lambda *a, **k: fake)
    monkeypatch.setattr(sa, "bounded_unlink", lambda p: None)
    with pytest.raises(RuntimeError) as ei:
        sa.parse_strict(_CODE)
    msg = str(ei.value)
    assert "ok=false" in msg and "语法错" in msg, msg
    assert "no viable alternative" in msg, msg
    assert "资产缺失" not in msg, msg
