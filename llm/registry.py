"""LLM Provider 注册表（P1-3 插件化核心）。

ProviderRegistry：name → provider 类 的注册映射。
- 内置 provider 在 llm/providers/__init__.py 注册；
- 新增 LLM = 新建 provider 类（继承 BaseLLM）+ 注册一行 + DB providers 表配置一行。
"""
from typing import Dict, Optional, Type

from .base import BaseLLM


class ProviderRegistry:
    """按名称注册/创建 LLM Provider 类。全局单例注册表。"""

    _classes: Dict[str, Type[BaseLLM]] = {}

    @classmethod
    def register(cls, name: str, provider_cls: Type[BaseLLM]) -> None:
        cls._classes[name] = provider_cls

    @classmethod
    def create(cls, name: str, cfg: Optional[dict] = None) -> BaseLLM:
        """按名称实例化 provider。未知名称 → ValueError（调用方负责兜底）。

        cfg=None 时按无参构造（兼容 MockLLM 等无需配置的 provider）。
        """
        if name not in cls._classes:
            raise ValueError(f"未注册的 LLM provider: {name}（已注册: {sorted(cls._classes)}）")
        provider_cls = cls._classes[name]
        if cfg is None:
            return provider_cls()
        # 2026-11-29 OCR 审查（high）：原 `except TypeError` 包住整个构造，
        # 构造体内部的 TypeError（配置字段类型错、真 bug）会被误当成「不接收配置」
        # 再无参重试 ⇒ 真实错误被吞、产出错误配置的实例，症状延后到首次 API 调用。
        # 改为按签名判断：构造只接受无参（不接收 cfg）才走无参路径，其余异常原样抛出。
        import inspect
        try:
            # 未自定义 __init__ 的类（沿用 object.__init__）只能无参构造，
            # 不能因为 object.__init__ 签名带 *args/**kwargs 就误判为接受 cfg。
            _own_init = provider_cls.__dict__.get("__init__")
            if _own_init is None:
                return provider_cls()
            sig = inspect.signature(_own_init)
            params = [p for p in sig.parameters.values()
                      if p.name != "self" and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)]
            # 只要构造签名能接收至少一个位置参数（含 **kwargs）就认为接受 cfg；
            # 无默认值不是「不接受」—— `def __init__(self, cfg)` 恰恰是标准形态。
            accepts_cfg = (any(p.kind == p.VAR_KEYWORD for p in sig.parameters.values())
                           or any(p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
                                  for p in params))
        except (TypeError, ValueError):
            accepts_cfg = True  # 签名不可解析（如 C 扩展）⇒ 按接收配置处理，不吞异常
        if not accepts_cfg:
            return provider_cls()
        return provider_cls(cfg)

    @classmethod
    def has(cls, name: str) -> bool:
        return name in cls._classes

    @classmethod
    def registered(cls) -> list:
        return sorted(cls._classes)
