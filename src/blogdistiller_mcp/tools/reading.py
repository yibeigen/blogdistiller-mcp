"""Tools 2/3/10: fetch_article, fetch_articles_batch, search_cached_articles。"""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from ..context import AppContext
from ..schemas import (
    ArticleFetchMetadata,
    BatchArticleItem,
    BatchFetchResult,
    CachedArticleSummary,
    CacheSearchResult,
)
from ..security import redact_secrets

PlatformLiteral = Literal[
    "auto", "wechat", "zhihu", "weibo", "sina_blog", "jianshu", "sohu",
    "baijiahao", "csdn", "51cto", "juejin", "cnblogs", "custom_urls",
]


def register(mcp: MCPServer, ctx: AppContext) -> None:
    # ------------------------------------------------------------ Tool 2
    @mcp.tool(
        name="fetch_article",
        description=(
            "【仅限单篇阅读】抓取单篇文章的去噪正文（Markdown）与结构化元数据。支持微信公众号/知乎/微博/简书/新浪博客/"
            "搜狐号/百家号/CSDN/51CTO/掘金/博客园与通用网页。长文自动分片（truncated + next_offset 续读），"
            "可选 save_to_path 完整落盘。单篇绝不触发博主全量溯源。"
            "注意：若用户给出博主主页或要求批量抓取/下载博主的 N 篇文章（哪怕只有 3~5 篇），严禁循环调本工具落盘，必须改用 start_export_task！"
        ),
        annotations=ToolAnnotations(
            title="抓取单篇文章正文",
            readOnlyHint=False, destructiveHint=False,
            idempotentHint=True, openWorldHint=True,
        ),
    )
    async def fetch_article(
        url: Annotated[str, Field(description="单篇文章的完整 HTTP/HTTPS 链接")],
        platform: Annotated[PlatformLiteral, Field(description="目标平台，默认 auto 自动按域名识别")] = "auto",
        enable_noise_filter: Annotated[bool, Field(description="是否智能去噪（去除广告、引流关注语）")] = True,
        remove_image_watermark: Annotated[bool, Field(description="是否去除图片水印并还原原图 URL")] = True,
        include_images: Annotated[bool, Field(description="返回 Markdown 中是否保留图片语法；纯文本阅读分析可设为 False 省 Token")] = True,
        use_cache: Annotated[bool, Field(description="是否允许命中并写入本地 SQLite 缓存")] = True,
        force_refresh: Annotated[bool, Field(description="是否强制忽略旧缓存重新联网抓取")] = False,
        offset: Annotated[int, Field(ge=0, description="正文字符起始偏移，用于长文章分段续读")] = 0,
        max_chars: Annotated[int, Field(ge=500, le=100000, description="本次返回的正文最大字符数")] = 30000,
        save_to_path: Annotated[str | None, Field(description="可选：将完整未截断 Markdown 保存到本地路径（须在允许的输出目录内）")] = None,
    ) -> Annotated[CallToolResult, ArticleFetchMetadata]:
        outcome = await ctx.fetcher.fetch(
            url,
            platform=platform,
            enable_noise_filter=enable_noise_filter,
            remove_image_watermark=remove_image_watermark,
            use_cache=use_cache,
            force_refresh=force_refresh,
        )
        text, meta_dict = ctx.fetcher.render_metadata(
            outcome,
            include_images=include_images,
            offset=offset,
            max_chars=max_chars,
            save_to_path=save_to_path,
        )
        metadata = ArticleFetchMetadata(**meta_dict)
        return CallToolResult(
            content=[TextContent(type="text", text=text)],
            structured_content=metadata.model_dump(mode="json"),
        )

    # ------------------------------------------------------------ Tool 3
    @mcp.tool(
        name="fetch_articles_batch",
        description=(
            "【仅限对话内精读总结 1~20 条已知文章链接，严禁用于下载保存本地文件】返回截断摘要进上下文以防爆炸；"
            "只要用户要求「抓取/下载/导出某博主的文章（哪怕只有 3~5 篇）」或提供「博主主页/合集」，"
            "即使 ≤20 篇也严禁用本工具配合写文件代替导出，必须改用 start_export_task(..., confirmed_by_user=False)！"
        ),
        annotations=ToolAnnotations(
            title="在对话中精读多篇已知文章链接（不保存文件）",
            readOnlyHint=False, destructiveHint=False,
            idempotentHint=True, openWorldHint=True,
        ),
    )
    async def fetch_articles_batch(
        urls: Annotated[list[str], Field(min_length=1, max_length=20, description="文章链接列表（1~20 条，支持跨平台混合）；超过 20 篇请改用 start_export_task")],
        mcp_ctx: Context,
        enable_noise_filter: bool = True,
        include_images: Annotated[bool, Field(description="批量阅读默认不含图以节省上下文")] = False,
        use_cache: bool = True,
        max_chars_per_article: Annotated[int, Field(ge=500, le=20000, description="单篇最大返回字符数")] = 4000,
        total_char_budget: Annotated[int, Field(ge=2000, le=80000, description="本次响应总正文字符预算，超出后的篇目仅返回元数据并提示单篇续读")] = 40000,
    ) -> BatchFetchResult:
        sem = asyncio.Semaphore(ctx.settings.max_concurrency)
        budget_left = total_char_budget
        budget_exhausted = False
        items: list[BatchArticleItem] = []
        lock = asyncio.Lock()

        async def fetch_one(idx: int, url: str) -> BatchArticleItem:
            nonlocal budget_left, budget_exhausted
            platform = ctx.router.resolve(url, "auto")
            async with sem:
                try:
                    outcome = await ctx.fetcher.fetch(
                        url, platform=platform,
                        enable_noise_filter=enable_noise_filter, use_cache=use_cache,
                    )
                except ToolError as exc:
                    await mcp_ctx.report_progress(idx + 1, len(urls), f"已抓取 {idx + 1}/{len(urls)}: 失败")
                    return BatchArticleItem(
                        url=url, platform=platform, status="failed",
                        error_reason=redact_secrets(str(exc)),
                    )
                md_view = outcome.markdown
                if not include_images:
                    from ..engine.single_fetcher import strip_images_from_markdown
                    md_view = strip_images_from_markdown(md_view)
                async with lock:
                    if budget_left <= 0:
                        budget_exhausted = True
                        excerpt = ""
                        truncated = True
                    else:
                        take = min(max_chars_per_article, budget_left, len(md_view))
                        excerpt = md_view[:take]
                        truncated = take < len(md_view)
                        budget_left -= take
                        if budget_left <= 0 and (truncated or idx < len(urls) - 1):
                            budget_exhausted = True
                        if truncated:
                            excerpt += (
                                f"\n\n> [已截断：全文 {len(md_view)} 字符。"
                                f"用 fetch_article(url, offset={take}) 续读或 save_to_path 落盘]"
                            )
                await mcp_ctx.report_progress(
                    idx + 1, len(urls), f"已抓取 {idx + 1}/{len(urls)}: {outcome.title[:30]}"
                )
                return BatchArticleItem(
                    url=url, platform=outcome.platform, status="success",
                    title=outcome.title, author=outcome.author,
                    publish_time=outcome.publish_time,
                    total_chars=len(md_view), truncated=truncated,
                    from_cache=outcome.from_cache, markdown_excerpt=excerpt,
                )

        items = list(await asyncio.gather(*(fetch_one(i, u) for i, u in enumerate(urls))))
        succeeded = sum(1 for it in items if it.status == "success")
        return BatchFetchResult(
            total=len(items), succeeded=succeeded,
            failed=len(items) - succeeded,
            budget_exhausted=budget_exhausted, items=items,
        )

    # ------------------------------------------------------------ Tool 10
    @mcp.tool(
        name="search_cached_articles",
        description=(
            "检索本地已缓存的历史文章（零网络）。按标题/作者/正文模糊搜索，支持平台与作者过滤。"
            "看全文时把结果里的 url 传给 fetch_article(use_cache=True) 即可毫秒级获取。"
        ),
        annotations=ToolAnnotations(
            title="检索本地已缓存历史文章",
            readOnlyHint=True, destructiveHint=False,
            idempotentHint=True, openWorldHint=False,
        ),
    )
    async def search_cached_articles(
        query: Annotated[str | None, Field(description="按标题、作者或正文模糊搜索；留空则按缓存时间倒序列出最近文章")] = None,
        platform: Annotated[str | None, Field(description="按平台过滤（支持中英文标识）")] = None,
        author: Annotated[str | None, Field(description="按作者模糊过滤")] = None,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> CacheSearchResult:
        res = await asyncio.to_thread(
            ctx.cache_service.search, query, platform, author, limit, offset
        )
        stats = await asyncio.to_thread(ctx.cache_service.stats)
        return CacheSearchResult(
            total_matched=res["total_matched"],
            total_cached=stats["total_cached"],
            by_platform=stats["by_platform"],
            items=[CachedArticleSummary(**it) for it in res["items"]],
        )