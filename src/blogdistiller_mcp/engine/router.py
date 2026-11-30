"""平台识别 + 全平台 Scraper 工厂（规格书 4.3 节，铁律 4/5）。

独立实现 PlatformRouter，修复上游 CustomURLsScraper.scrape_article_detail()
的三处缺陷：漏路由 sohu/baijiahao、未 close() 泄露资源、掘金缺数字 id。
"""

from __future__ import annotations

import importlib
from typing import Any
from urllib.parse import urlsplit

from mcp.server.mcpserver.exceptions import ToolError

from .loader import EngineLoader

#: 按域名后缀匹配（不区分大小写），顺序对齐上游 TaskManager._detect_platform
_DOMAIN_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("wechat", ("weixin.qq.com",)),
    ("zhihu", ("zhihu.com",)),
    ("weibo", ("weibo.com", "weibo.cn")),
    ("sina_blog", ("blog.sina.com.cn",)),
    ("jianshu", ("jianshu.com",)),
    ("sohu", ("sohu.com",)),
    ("baijiahao", ("baijiahao.baidu.com", "author.baidu.com")),
    ("csdn", ("csdn.net",)),
    ("51cto", ("51cto.com",)),
    ("juejin", ("juejin.cn",)),
    ("cnblogs", ("cnblogs.com",)),
)

SUPPORTED_PLATFORMS: tuple[str, ...] = (
    "wechat", "zhihu", "weibo", "sina_blog", "jianshu", "sohu",
    "baijiahao", "csdn", "51cto", "juejin", "cnblogs", "custom_urls",
)

#: platform -> (scraper 模块, 类名)
_SCRAPER_MAP: dict[str, tuple[str, str]] = {
    "wechat": ("app.scrapers.wechat", "WeChatScraper"),
    "zhihu": ("app.scrapers.zhihu", "ZhihuScraper"),
    "weibo": ("app.scrapers.weibo", "WeiboScraper"),
    "sina_blog": ("app.scrapers.sina_blog", "SinaBlogScraper"),
    "jianshu": ("app.scrapers.jianshu", "JianshuScraper"),
    "sohu": ("app.scrapers.sohu", "SohuScraper"),
    "baijiahao": ("app.scrapers.baijiahao", "BaijiahaoScraper"),
    "csdn": ("app.scrapers.csdn", "CSDNScraper"),
    "51cto": ("app.scrapers.cto51", "CTO51Scraper"),
    "juejin": ("app.scrapers.juejin", "JuejinScraper"),
    "cnblogs": ("app.scrapers.cnblogs", "CNBlogsScraper"),
    "custom_urls": ("app.scrapers.custom_urls", "CustomURLsScraper"),
}


def detect_platform(url: str) -> str:
    """按 URL 域名识别平台；无法识别的合法 http(s) URL 归 custom_urls。"""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        host = ""
    if not host:
        # 兼容传入裸域名/ID 的目录检索场景：退回子串匹配
        host = url.lower()
    for platform, domains in _DOMAIN_RULES:
        if any(host == d or host.endswith("." + d) or d in host for d in domains):
            return platform
    return "custom_urls"


class PlatformRouter:
    """统一平台路由器 + Scraper 工厂（延迟导入上游模块）。"""

    def __init__(self, loader: EngineLoader):
        self.loader = loader

    def resolve(self, url: str, platform: str = "auto") -> str:
        if platform and platform != "auto":
            if platform not in SUPPORTED_PLATFORMS:
                raise ToolError(f"不支持的平台标识：{platform}")
            return platform
        return detect_platform(url)

    def create_scraper(
        self,
        platform: str,
        target: str,
        *,
        enable_noise_filter: bool = True,
        max_articles: int | None = None,
        remove_image_watermark: bool = True,
        zhihu_content_types: list[str] | None = None,
        **extra: Any,
    ):
        """实例化平台专属 Scraper。调用方必须 try/finally await scraper.close()。"""
        if platform not in _SCRAPER_MAP:
            raise ToolError(f"不支持的平台标识：{platform}")
        # 确保引擎已完成路径重绑（幂等）
        self.loader.load()
        mod_name, cls_name = _SCRAPER_MAP[platform]
        from ..logging_setup import suppress_stdout_to_stderr

        with suppress_stdout_to_stderr():
            mod = importlib.import_module(mod_name)
            cls = getattr(mod, cls_name)
            kwargs: dict[str, Any] = dict(
                enable_noise_filter=enable_noise_filter,
                max_articles=max_articles,
                remove_image_watermark=remove_image_watermark,
            )
            if platform == "zhihu":
                kwargs["content_types"] = zhihu_content_types
            kwargs.update(extra)
            return cls(target, **kwargs)