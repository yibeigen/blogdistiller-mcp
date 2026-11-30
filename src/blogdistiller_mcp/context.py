"""应用运行时上下文：集中持有 settings / loader / router / 各服务实例。

server.py 的 lifespan 负责初始化；tools 模块从这里取依赖，便于单测注入 Mock。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .config import Settings
from .engine.cache_service import CacheService
from .engine.loader import EngineLoader
from .engine.router import PlatformRouter
from .engine.single_fetcher import SingleArticleFetcher


@dataclass
class AppContext:
    settings: Settings
    loader: EngineLoader
    router: PlatformRouter
    fetcher: SingleArticleFetcher
    cache_service: CacheService
    catalog_store: Any = None
    auth_service: Any = None
    export_runner: Any = None
    activation_gate: Any = None

    @classmethod
    def create(cls, settings: Settings) -> "AppContext":
        loader = EngineLoader(settings)
        router = PlatformRouter(loader)
        fetcher = SingleArticleFetcher(settings, loader, router)
        cache_service = CacheService(settings.data_dir / "article_cache.db")
        return cls(
            settings=settings,
            loader=loader,
            router=router,
            fetcher=fetcher,
            cache_service=cache_service,
        )