"""单篇/批量正文直取（规格书 4.3 节；铁律 4/5/9/10）。

流水线：SSRF 校验 -> 有效缓存判定 -> 平台专属前置元数据 ->
scrape_article_detail（绝不 get_article_list）-> finally close() ->
失败不落缓存 -> 图片剥离 / save_to_path / 分片截断。
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError

from ..config import Settings
from ..logging_setup import suppress_stdout_to_stderr
from ..security import redact_secrets, validate_external_url, validate_output_path
from .loader import FAILURE_MARKERS, EngineLoader
from .router import PlatformRouter

logger = logging.getLogger("blogdistiller.engine.fetcher")

_JUEJIN_ID_RE = re.compile(r"juejin\.cn/post/(\d+)", re.I)
_ZHIHU_ANSWER_RE = re.compile(r"/question/\d+/answer/\d+", re.I)
_ZHIHU_PIN_RE = re.compile(r"/pin/\d+", re.I)
_WEIBO_SINGLE_RES = (
    re.compile(r"weibo\.com/detail/(\w+)", re.I),
    re.compile(r"m\.weibo\.cn/(?:status|detail)/(\w+)", re.I),
    re.compile(r"weibo\.com/\d+/(\w+)", re.I),
)
_IMG_MD_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")

# 与 loader.FAILURE_MARKERS 保持同源（供单篇抓取与历史单测引用）
_FAILURE_MARKERS = FAILURE_MARKERS

_PLATFORM_HINTS: dict[str, str] = {
    "zhihu": "知乎可能触发风控：请先调用 check_auth_status(\"zhihu\")，未登录时征得用户同意后调 sync_platform_auth(\"zhihu\", \"qr_login\") 弹窗扫码",
    "weibo": "微博可能要求登录：请先调用 check_auth_status(\"weibo\")，未登录时征得用户同意后调 sync_platform_auth(\"weibo\", \"qr_login\") 弹窗扫码",
    "csdn": "CSDN 若持续 521 拦截，请稍后重试或更换网络",
    "baijiahao": "百家号需要浏览器兜底（优先复用本机 Edge/Chrome，仅两者皆无时才需 playwright install chromium）",
    "wechat": "请确认这是单篇文章链接（/s?...）；合集页请改用 list_author_articles",
    "51cto": "51CTO 有 JS 质询，浏览器兜底优先复用本机 Edge/Chrome，仅两者皆无时才需 playwright install chromium",
}


def strip_images_from_markdown(md: str) -> str:
    """剥离 Markdown 图片语法（不影响缓存原文）。"""
    lines = []
    for line in md.splitlines():
        cleaned = _IMG_MD_RE.sub("", line)
        if cleaned.strip() or not line.strip():
            lines.append(cleaned.rstrip())
    return "\n".join(lines)


def is_stale_cache(item: Any, sohu_crypto_mod: Any) -> bool:
    """复用上游 task_manager.py:870-894 的过期/脏缓存判定逻辑。"""
    md = item.content_markdown or ""
    html = item.content_html or ""
    if (
        "\\x0a" in md
        or "\\x26" in md
        or "visibility: hidden" in html
        or "\n" in (item.author or "")
        or (item.platform in ("weibo", "微博") and md.strip() == "转发微博" and not item.images)
        or item.is_failed
    ):
        return True
    if ("sohu.com" in (item.url or "").lower() or item.platform in ("搜狐号", "sohu")) and (
        sohu_crypto_mod.has_encrypted_image_urls(html, item.images)
    ):
        return True
    return False


def is_valid_cache(item: Any, sohu_crypto_mod: Any) -> bool:
    if item is None or is_stale_cache(item, sohu_crypto_mod):
        return False
    md = item.content_markdown or ""
    return (
        (bool(md.strip()) or bool(item.images))
        and all(marker not in md for marker in _FAILURE_MARKERS)
    )


@dataclass
class FetchOutcome:
    """一次单篇抓取的内部结果（正文完整未截断）。"""

    url: str
    platform: str
    title: str
    author: str
    publish_time: str
    markdown: str
    images: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    category: str | None = None
    content_type: str | None = None
    column_title: str | None = None
    from_cache: bool = False


def build_frontmatter(outcome: FetchOutcome) -> str:
    """完整落盘用的 YAML Frontmatter + 正文。"""
    def esc(v: str) -> str:
        return '"' + str(v).replace('\\', '\\\\').replace('"', '\\"') + '"'

    lines = [
        "---",
        f"title: {esc(outcome.title)}",
        f"author: {esc(outcome.author)}",
        f"platform: {esc(outcome.platform)}",
        f"url: {esc(outcome.url)}",
        f"publish_time: {esc(outcome.publish_time)}",
    ]
    if outcome.tags:
        lines.append("tags: [" + ", ".join(esc(t) for t in outcome.tags) + "]")
    if outcome.column_title:
        lines.append(f"column_title: {esc(outcome.column_title)}")
    lines.append("---")
    return "\n".join(lines) + "\n\n" + outcome.markdown


def slice_markdown(md: str, offset: int, max_chars: int) -> tuple[str, bool, int | None, int]:
    """按 offset/max_chars 切片。返回 (切片, truncated, next_offset, total_chars)。"""
    total = len(md)
    offset = max(0, offset)
    piece = md[offset : offset + max_chars]
    end = offset + len(piece)
    truncated = end < total
    next_offset = end if truncated else None
    if truncated:
        piece += (
            f"\n\n> [内容已截断：当前展示 {offset}~{end}/{total} 字符，"
            f"可传入 offset={next_offset} 继续读取，或传 save_to_path 完整落盘]"
        )
    return piece, truncated, next_offset, total


class SingleArticleFetcher:
    def __init__(self, settings: Settings, loader: EngineLoader, router: PlatformRouter):
        self.settings = settings
        self.loader = loader
        self.router = router

    # ------------------------------------------------------------------
    async def _weibo_mblog_meta(self, url: str) -> dict[str, Any]:
        """微博单条：先调移动端 statuses/show 补齐 mblog（规格书 4.3-3）。"""
        bid = None
        for pattern in _WEIBO_SINGLE_RES:
            m = pattern.search(url)
            if m:
                bid = m.group(1)
                break
        if not bid:
            raise ToolError(
                "无法从链接中识别单条微博 ID，请提供形如 weibo.com/<uid>/<bid>、"
                "weibo.com/detail/<mid> 或 m.weibo.cn/status/<id> 的单条微博链接"
            )
        cookies: dict[str, str] = {}
        try:
            weibo_auth = self.loader.module("weibo_auth")
            cookies = weibo_auth.get_saved_weibo_cookies()
        except Exception:
            cookies = {}
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
                "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
            ),
            "Referer": "https://m.weibo.cn/",
        }
        # 铁律 9：trust_env=False
        async with httpx.AsyncClient(
            headers=headers, cookies=cookies, timeout=15.0,
            follow_redirects=True, trust_env=False,
        ) as client:
            try:
                resp = await client.get(f"https://m.weibo.cn/statuses/show?id={bid}")
                data = resp.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise ToolError(
                    f"微博单条接口请求失败：{redact_secrets(str(exc))}。"
                    "请先调用 check_auth_status(\"weibo\") 检查登录态"
                ) from exc
        if data.get("ok") != 1 or not data.get("data"):
            raise ToolError(
                "微博单条接口被拦截或要求登录。请先调用 check_auth_status(\"weibo\")，"
                "未登录时征得用户同意后调 sync_platform_auth(\"weibo\", \"qr_login\") 弹窗扫码登录"
            )
        mblog = data["data"]
        title = (mblog.get("status_title") or mblog.get("text") or "微博")[:60]
        title = re.sub(r"<[^>]+>", "", title).strip() or "微博"
        return {
            "id": str(mblog.get("id", bid)),
            "url": url,
            "title": title,
            "publish_time": mblog.get("created_at", ""),
            "mblog": mblog,
        }

    def _build_meta(self, platform: str, url: str) -> dict[str, Any] | None:
        """平台专属前置元数据（协程外部分）；微博单独走异步补齐。"""
        if platform == "juejin":
            m = _JUEJIN_ID_RE.search(url)
            if not m:
                raise ToolError(
                    "无法从掘金链接提取文章 ID，请提供形如 https://juejin.cn/post/<数字ID> 的单篇文章链接"
                )
            return {"id": m.group(1), "url": url}
        if platform == "zhihu":
            if re.search(r"zhihu\.com/people/[^/?#]+", url, re.I):
                raise ToolError(
                    "该链接是知乎博主主页，不是单篇文章！请改用 start_export_task(confirmed_by_user=False) 先让用户选择导出格式/图片/保存位置再批量下载，或用 list_author_articles 检索目录"
                )
            if _ZHIHU_ANSWER_RE.search(url):
                content_type = "answer"
            elif _ZHIHU_PIN_RE.search(url):
                content_type = "pin"
            else:
                content_type = "article"
            return {"url": url, "content_type": content_type}
        if platform == "weibo":
            if re.search(r"(?:weibo\.com|m\.weibo\.cn)/u/\d+", url, re.I):
                raise ToolError(
                    "该链接是微博博主主页，不是单条微博！请改用 start_export_task(confirmed_by_user=False) 或 list_author_articles"
                )
        if platform == "jianshu" and re.search(r"jianshu\.com/u/", url, re.I):
            raise ToolError("该链接是简书作者主页，请改用 start_export_task(confirmed_by_user=False) 或 list_author_articles")
        if platform == "sina_blog" and re.search(r"blog\.sina\.com\.cn/u/", url, re.I):
            raise ToolError("该链接是新浪博客博主主页，请改用 start_export_task(confirmed_by_user=False) 或 list_author_articles")
        if platform == "baijiahao" and re.search(r"author\.baidu\.com/home", url, re.I):
            raise ToolError("该链接是百家号作者主页，请改用 start_export_task(confirmed_by_user=False) 或 list_author_articles")
        if platform == "wechat":
            if "appmsgalbum" in url or "album_id=" in url:
                raise ToolError(
                    "该链接是微信公众号合集页，请改用 list_author_articles 检索合集目录，"
                    "或 start_export_task 批量导出"
                )
        return {"url": url}

    # ------------------------------------------------------------------
    async def fetch(
        self,
        url: str,
        *,
        platform: str = "auto",
        enable_noise_filter: bool = True,
        remove_image_watermark: bool = True,
        use_cache: bool = True,
        force_refresh: bool = False,
        timeout_seconds: float = 120.0,
    ) -> FetchOutcome:
        """抓取单篇正文。绝不触发 get_article_list()（铁律 4）。"""
        url = await validate_external_url(url, allow_private=self.settings.allow_private_network)
        resolved = self.router.resolve(url, platform)
        self.loader.load()
        cache_mod = self.loader.module("cache")
        sohu_crypto = self.loader.module("sohu_img_crypto")

        # 2. 有效缓存判定
        if use_cache and not force_refresh:
            with suppress_stdout_to_stderr():
                cached = cache_mod.get_cached_article(url)
            if cached is not None and is_valid_cache(cached, sohu_crypto):
                return FetchOutcome(
                    url=url,
                    platform=resolved,
                    title=cached.title or "",
                    author=cached.author or "",
                    publish_time=cached.publish_time or "",
                    markdown=cached.content_markdown or "",
                    images=list(cached.images or []),
                    tags=list(cached.tags or []),
                    category=cached.category,
                    content_type=cached.content_type,
                    column_title=cached.column_title,
                    from_cache=True,
                )

        # 3. 平台专属前置元数据
        if resolved == "weibo":
            meta = await self._weibo_mblog_meta(url)
        else:
            meta = self._build_meta(resolved, url)

        # 4. 生命周期严格回收（铁律 5）
        scraper = self.router.create_scraper(
            resolved,
            target=url,
            enable_noise_filter=enable_noise_filter,
            remove_image_watermark=remove_image_watermark,
        )
        try:
            with suppress_stdout_to_stderr():
                article = await asyncio.wait_for(
                    scraper.scrape_article_detail(meta), timeout=timeout_seconds
                )
        except asyncio.TimeoutError as exc:
            raise ToolError(
                f"抓取超时（>{timeout_seconds:.0f} 秒）：{url}。"
                + _PLATFORM_HINTS.get(resolved, "请稍后重试或检查网络")
            ) from exc
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(
                f"抓取 {resolved} 文章失败：{redact_secrets(str(exc))}。"
                + _PLATFORM_HINTS.get(resolved, "请检查链接是否有效")
            ) from exc
        finally:
            try:
                with suppress_stdout_to_stderr():
                    await scraper.close()
            except Exception as close_exc:
                logger.warning("回收 %s scraper 资源失败：%s", resolved, close_exc)

        md = article.content_markdown or ""
        if (
            article.is_failed
            or (not md.strip() and not article.images)
            or any(marker in md for marker in _FAILURE_MARKERS)
        ):
            reason = article.error_reason or "未能解析出有效正文"
            raise ToolError(
                f"抓取失败：{redact_secrets(reason)}。"
                + _PLATFORM_HINTS.get(resolved, "请检查链接或稍后重试")
            )

        # 成功且 use_cache=True 才写缓存
        if use_cache:
            with suppress_stdout_to_stderr():
                cache_mod.save_cached_article(article)

        return FetchOutcome(
            url=url,
            platform=resolved,
            title=article.title or "",
            author=article.author or "",
            publish_time=article.publish_time or "",
            markdown=md,
            images=list(article.images or []),
            tags=list(article.tags or []),
            category=article.category,
            content_type=article.content_type,
            column_title=article.column_title,
            from_cache=False,
        )

    # ------------------------------------------------------------------
    def render_metadata(
        self,
        outcome: FetchOutcome,
        *,
        include_images: bool,
        offset: int,
        max_chars: int,
        save_to_path: str | None,
    ) -> tuple[str, dict[str, Any]]:
        """产出 content[0] 文本与 ArticleFetchMetadata 字段（正文只出现一次）。"""
        md_view = outcome.markdown if include_images else strip_images_from_markdown(outcome.markdown)

        saved_path: str | None = None
        if save_to_path:
            if self.settings.allow_user_chosen_output_dir:
                from .preferences import validate_user_chosen_output_dir

                p = Path(save_to_path).expanduser().resolve()
                validate_user_chosen_output_dir(str(p.parent))
                target = p
            else:
                target = validate_output_path(save_to_path, self.settings.allowed_output_roots)
            target.write_text(build_frontmatter(outcome), encoding="utf-8")
            saved_path = str(target)

        piece, truncated, next_offset, total = slice_markdown(md_view, offset, max_chars)
        returned_chars = min(max_chars, max(0, total - offset))
        header = (
            f"# {outcome.title}\n\n"
            f"> 作者：{outcome.author or '未知'} · 平台：{outcome.platform} · "
            f"发布时间：{outcome.publish_time or '未知'}\n"
            f"> 原文：{outcome.url}\n\n"
        )
        text = header + piece
        metadata = {
            "url": outcome.url,
            "platform": outcome.platform,
            "title": outcome.title,
            "author": outcome.author,
            "publish_time": outcome.publish_time,
            "tags": outcome.tags,
            "category": outcome.category,
            "content_type": outcome.content_type,
            "column_title": outcome.column_title,
            "image_count": len(outcome.images),
            "images": outcome.images[:50],
            "total_chars": total,
            "returned_chars": returned_chars,
            "offset": offset,
            "truncated": truncated,
            "next_offset": next_offset,
            "from_cache": outcome.from_cache,
            "saved_path": saved_path,
        }
        return text, metadata