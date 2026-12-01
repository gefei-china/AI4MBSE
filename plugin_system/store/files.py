"""插件产物文件读写：SKILL.md / server.json 落盘与读取。"""
import json
import logging
import os

logger = logging.getLogger("mbse.plugin.store.files")

from plugin_system.store.base import _ensure_plugin_dir, _plugin_dir


def _read_path(plugin_id, name):
    """读取侧同样做路径收口；非法 id 记日志后按「无配置」处理（读取路径不抛）。"""
    try:
        return os.path.join(_plugin_dir(plugin_id), name)
    except ValueError as e:
        logger.warning("非法 plugin_id（按无文件处理）plugin=%r: %s", plugin_id, e)
        return None


def _atomic_write(path, write_fn):
    """临时文件 + os.replace 原子落盘（2026-11-29 OCR 审查 medium）。

    原直接 open(path,'w') 写入：进程中断/并发更新会留下半截文件，
    随后 read_* 静默解析成 None —— 表现为「配置莫名丢失」且无留痕。
    """
    tmp = path + ".tmp.%d" % os.getpid()
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            write_fn(f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError as _e:
                # 2026-11-29（静默兜底账本 B2）：临时文件删不掉 ⇒ 插件目录里
                # 会堆积 `*.tmp` 残片（Windows 上常见于文件被占用），
                # 下次排查「目录怎么越来越脏」时只有这条能对上。
                logger.warning("原子写入的临时文件清理失败（残留 %s）: %s", tmp, _e)


def save_server_json(plugin_id, server):
    """MCP 插件的 server.json 落盘（与 base_url/凭证解耦，对齐设计方案 §3.4）。"""
    d = _ensure_plugin_dir(plugin_id)
    path = os.path.join(d, "server.json")
    _atomic_write(path, lambda f: json.dump(server, f, ensure_ascii=False, indent=2))
    return path


def read_server_json(plugin_id):
    path = _read_path(plugin_id, "server.json")
    if path is None or not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        # 「文件坏了/读不了」与「没有 server.json」是两件事：前者会让插件静默退化成
        # 无端点状态，排障时只能靠猜。至少留一条可检索的日志。
        logger.warning("server.json 读取/解析失败（按无配置处理）plugin=%s path=%s: %s",
                       plugin_id, path, str(e)[:200])
        return None


def save_skill_md(plugin_id, content):
    # 2026-11-29 OCR 审查（medium/low）：原 `content or ""` 只兜假值，
    # 若传入 dict/list/number（接口直接透传 JSON body）f.write 抛 TypeError。
    # 明确类型收口：非字符串一律拒绝，不静默落空文件。
    if content is None:
        content = ""
    if not isinstance(content, str):
        raise TypeError("SKILL.md 内容必须是字符串，收到 %s" % type(content).__name__)
    d = _ensure_plugin_dir(plugin_id)
    path = os.path.join(d, "SKILL.md")
    _atomic_write(path, lambda f: f.write(content))
    return path


def read_skill_md(plugin_id):
    path = _read_path(plugin_id, "SKILL.md")
    if path is None or not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return f.read()
