# -*- coding: utf-8 -*-
"""路径围栏（单一实现）—— 把「只允许读 X 目录下的文件」写成一条可复用判据。

⚠️ 2026-11-30（services 定向扫描 security）：本仓有 5 处各写一份裸前缀比较

    os.path.abspath(p).startswith(os.path.abspath(MODELS_DIR))

它有两个洞，且**只要有一处漏改，整条约束就等于不存在**：

1. 前缀没有分隔符锚定：`../sysml_models_evil/x.sysml` 规范成
   `<root>/sysml_models_evil/x.sysml`，字符串前缀命中 ⇒ 越界文件被放行；
2. 不解析符号链接：`sysml_models/link.sysml -> /etc/passwd` 的 abspath 仍在根内，
   `isfile` 也成立 ⇒ 「防 LLM 借工具读任意文件」的约束被一个软链绕过。

⇒ 统一在本模块实现：两侧都 `realpath`，再用 `os.path.commonpath` 比较（跨盘符抛
ValueError 视为越界）。调用方只需 `confine(p, MODELS_DIR)`。
"""
from __future__ import annotations

import os


def realpath(p) -> str:
    """展开 ~ 并解析符号链接后的绝对路径。"""
    return os.path.realpath(os.path.abspath(os.path.expanduser(str(p or ""))))


def is_under(path, root) -> bool:
    """path 是否落在 root 之内（含 root 本身）。两侧都先 realpath。"""
    try:
        p, r = realpath(path), realpath(root)
    except Exception:            # noqa: BLE001  空串/非法字符
        return False
    if not r:
        return False
    try:
        return os.path.commonpath([p, r]) == r
    except ValueError:           # Windows 跨盘符没有公共前缀
        return False


def confine(path, root, *, what: str = "路径越界") -> str:
    """校验并返回 path 的 realpath；越界抛 ValueError（调用方决定如何提示）。

    `what` 只用于错误文案前缀（如「路径越界（仅允许 sysml_models/ 下）」）。
    """
    p = realpath(path)
    if not is_under(p, root):
        raise ValueError(f"{what}：{path}")
    return p
