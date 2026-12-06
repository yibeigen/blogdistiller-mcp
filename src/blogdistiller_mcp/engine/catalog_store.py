"""博主/合集目录抓取 + 内存 TTL 缓存 + 筛选排序分页（规格书 4.5）。

两阶段分页缓存：首次 get_article_list 全量检索 -> 清洗 -> 存 CatalogStore
（LRU 100 / TTL 1800s）-> 后续翻页/筛选/排序毫秒级零网络。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable

from mcp.server.mcpserver.exceptions import ToolError

from ..config import Settings
from ..logging_setup import suppress_stdout_to_stderr
from ..security import validate_external_url
from .loader import EngineLoader
from .router import PlatformRouter

logger = logging.getLogger("blogdistiller.engine.catalog")

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_BR_RE = re.compile(r"<br\s*/?>", re.I)

_DATE_PATTERNS = ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y年%m月%d日", "%Y/%m/%d")


def clean_explanation(text: str | None) -> str | None:
    """去除 explanation 中的 <b>/<br> 等 HTML 标签转为纯文本。"""
    if not text:
        return None
    text = _BR_RE.sub("\n", text)
    text = _HTML_TAG_RE.sub("", text)
    return text.strip() or None


def parse_publish_date(raw: Any) -> date | None:
    if not raw:
        return None
    s = str(raw).strip()
    # 常见相对时间不解析（保留原条目，交给排序时置底）
    for fmt in _DATE_PATTERNS:
        try:
            return datetime.strptime(s[: len(fmt) + 6], fmt).date()
        except ValueError:
            continue
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    return None


@dataclass
class CatalogRecord:
    catalog_id: str
    platform: str
    target: str
    author: str
    category_name: str | None
    declared_count: int | None
    truncated: bool
    explanation: str | None
    articles: list[dict[str, Any]]
    created_at: float = field(default_factory=time.monotonic)


class CatalogStore:
    """LRU(100) + TTL 内存目录缓存。"""

    def __init__(self, ttl_seconds: int = 1800, max_entries: int = 100):
        self.ttl = ttl_seconds
        self.max_entries = max_entries
        self._entries: OrderedDict[str, CatalogRecord] = OrderedDict()

    def put(self, record: CatalogRecord) -> None:
        self._entries[record.catalog_id] = record
        self._entries.move_to_end(record.catalog_id)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)

    def get(self, catalog_id: str) -> CatalogRecord | None:
        rec = self._entries.get(catalog_id)
        if rec is None:
            return None
        if time.monotonic() - rec.created_at > self.ttl:
            del self._entries[catalog_id]
            return None
        self._entries.move_to_end(catalog_id)
        return rec


def filter_and_sort(
    articles: list[dict[str, Any]],
    *,
    date_from: str | None = None,
    date_to: str | None = None,
    keyword: str | None = None,
    sort_by: str = "default",
) -> list[dict[str, Any]]:
    """日期/关键词过滤 + 排序。无发布时间的条目在日期过滤时保留（与上游一致）。"""
    d_from = date.fromisoformat(date_from) if date_from else None
    d_to = date.fromisoformat(date_to) if date_to else None
    kw = keyword.strip().lower() if keyword else None

    result = []
    for a in articles:
        if kw and kw not in (a.get("title") or "").lower():
            continue
        if d_from or d_to:
            d = parse_publish_date(a.get("publish_time"))
            if d is not None:
                if d_from and d < d_from:
                    continue
                if d_to and d > d_to:
                    continue
        result.append(a)

    if sort_by in ("newest", "oldest"):
        dated = [a for a in result if parse_publish_date(a.get("publish_time"))]
        undated = [a for a in result if not parse_publish_date(a.get("publish_time"))]
        dated.sort(
            key=lambda a: parse_publish_date(a.get("publish_time")).isoformat(),
            reverse=(sort_by == "newest"),
        )
        # 无日期的条目始终排最后
        result = dated + undated
    elif sort_by == "likes":
        result.sort(key=lambda a: int(a.get("like_count") or 0), reverse=True)
    return result


class CatalogService:
    """目录检索服务：首次全量检索并缓存，后续翻页零网络。"""

    def __init__(self, settings: Settings, loader: EngineLoader, router: PlatformRouter,
                 store: CatalogStore | None = None):
        self.settings = settings
        self.loader = loader
        self.router = router
        self.store = store or CatalogStore(ttl_seconds=settings.catalog_ttl_seconds)

    async def discover(
        self,
        target: str,
        platform: str = "auto",
        *,
        max_articles: int | None = None,
        zhihu_content_types: list[str] | None = None,
        progress_hook: Callable[[int, int, str], Any] | None = None,
    ) -> CatalogRecord:
        """执行 get_author_info + get_article_list（目录检索是唯一合法的列表通道）。"""
        # target 可能是博主 ID（如微博 uid），含 http 才做 URL 校验
        if target.strip().lower().startswith(("http://", "https://")):
            target = await validate_external_url(
                target, allow_private=self.settings.allow_private_network
            )
        resolved = self.router.resolve(target, platform)
        if resolved == "custom_urls":
            raise ToolError(
                "list_author_articles 仅支持 11 大平台的博主主页/合集链接；"
                "通用网页单篇请直接用 fetch_article"
            )
        scraper = self.router.create_scraper(
            resolved, target=target, max_articles=max_articles,
            zhihu_content_types=zhihu_content_types,
        )
        loop = asyncio.get_running_loop()

        def sync_cb(msg: str, count: int, total: int) -> None:
            # 同步回调中安全调度协程（可能来自其他线程）
            if progress_hook is None:
                return
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop:
                asyncio.ensure_future(_safe_call(progress_hook, count, total, msg))
            else:
                loop.call_soon_threadsafe(
                    lambda: asyncio.ensure_future(_safe_call(progress_hook, count, total, msg))
                )

        try:
            with suppress_stdout_to_stderr():
                author_info = await scraper.get_author_info()
                articles = await scraper.get_article_list(progress_callback=sync_cb)
        except ToolError:
            raise
        except Exception as exc:
            from ..security import redact_secrets
            raise ToolError(
                f"检索 {resolved} 目录失败：{redact_secrets(str(exc))}。"
                "知乎/微博全量目录建议先 check_auth_status 确认登录态"
            ) from exc
        finally:
            try:
                with suppress_stdout_to_stderr():
                    await scraper.close()
            except Exception as close_exc:
                logger.warning("回收目录 scraper 失败：%s", close_exc)

        # 标题清洗（复用上游 dedupe_wechat_title）
        try:
            dedupe = self.loader.module("custom_urls").dedupe_wechat_title
        except Exception:
            dedupe = None
        cleaned: list[dict[str, Any]] = []
        for a in articles or []:
            a = dict(a)
            if a.get("title") and dedupe is not None:
                a["title"] = dedupe(a["title"])
            cleaned.append(a)

        record = CatalogRecord(
            catalog_id=f"cat_{uuid.uuid4().hex[:8]}",
            platform=resolved,
            target=target,
            author=(author_info or {}).get("name") or "目标博主",
            category_name=getattr(scraper, "category_name", None),
            declared_count=getattr(scraper, "declared_count", None),
            truncated=bool(getattr(scraper, "list_truncated", False)),
            explanation=clean_explanation(getattr(scraper, "explanation", None)),
            articles=cleaned,
        )
        self.store.put(record)
        return record

    def get_record(self, catalog_id: str) -> CatalogRecord:
        rec = self.store.get(catalog_id)
        if rec is None:
            raise ToolError(
                f"目录缓存 {catalog_id} 不存在或已过期（TTL {self.store.ttl} 秒），"
                "请重新传 target 调用 list_author_articles 检索"
            )
        return rec

    def export_links(
        self,
        record: CatalogRecord,
        *,
        mode: str = "titles_and_urls",
        date_from: str | None = None,
        date_to: str | None = None,
        keyword: str | None = None,
        sort_by: str = "default",
        output_path: str | None = None,
        default_dir: Any = None,
    ) -> dict[str, Any]:
        """把目录缓存导出为链接清单文件（对齐桌面端「仅链接 / 标题+链接」按钮）。

        零网络：只读 CatalogRecord，不抓正文。落盘走输出白名单校验。
        """
        from pathlib import Path

        from ..security import validate_output_path
        from .preferences import PreferenceStore, validate_user_chosen_output_dir

        filtered = filter_and_sort(
            record.articles, date_from=date_from, date_to=date_to,
            keyword=keyword, sort_by=sort_by,
        )
        if not filtered:
            raise ToolError("筛选后目录为空，没有可导出的链接；请放宽 date_from/date_to/keyword 条件")

        lines: list[str] = []
        if mode == "urls_only":
            lines = [a.get("url") or "" for a in filtered if a.get("url")]
        else:  # titles_and_urls：与桌面端 exportTitlesAndUrls 一致的纯文本排版
            for i, a in enumerate(filtered, 1):
                lines.append(f"{i}. {a.get('title') or '(无标题)'}")
                lines.append(a.get("url") or "")
                lines.append("")
        content = "\n".join(lines).rstrip() + "\n"

        if output_path:
            if self.settings.allow_user_chosen_output_dir:
                p = Path(output_path).expanduser().resolve()
                validate_user_chosen_output_dir(str(p.parent))
                dest = p
            else:
                dest = validate_output_path(output_path, self.settings.allowed_output_roots)
        else:
            prefs = PreferenceStore(self.settings.data_dir).load()
            base_dir_str = prefs.fixed_output_dir or (str(default_dir) if default_dir else None)
            if base_dir_str and (self.settings.allow_user_chosen_output_dir or default_dir is not None):
                base_dir = validate_user_chosen_output_dir(base_dir_str)
            else:
                base_dir = self.settings.output_dir
            safe_author = re.sub(r'[\\/:*?"<>|]', "_", record.author or record.platform).strip() or "catalog"
            suffix = "链接清单" if mode == "urls_only" else "标题与链接"
            target_file = base_dir / f"{safe_author}_{suffix}_{record.catalog_id[:8]}.txt"
            if self.settings.allow_user_chosen_output_dir or default_dir is not None:
                dest = target_file
            else:
                dest = validate_output_path(str(target_file), self.settings.allowed_output_roots)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
        return {
            "file_path": str(dest),
            "file_size_bytes": dest.stat().st_size,
            "mode": mode,
            "total_links": len(filtered),
            "author": record.author,
            "platform": record.platform,
            "message": f"已导出 {len(filtered)} 条文章链接（零网络，来自目录缓存 {record.catalog_id}）",
        }

    def page(
        self,
        record: CatalogRecord,
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        keyword: str | None = None,
        sort_by: str = "default",
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        filtered = filter_and_sort(
            record.articles, date_from=date_from, date_to=date_to,
            keyword=keyword, sort_by=sort_by,
        )
        total_filtered = len(filtered)
        total_pages = max(1, (total_filtered + page_size - 1) // page_size)
        start = (page - 1) * page_size
        page_items = filtered[start : start + page_size]
        items = []
        for i, a in enumerate(page_items, start + 1):
            items.append({
                "index": i,
                "id": str(a.get("id") or a.get("url") or ""),
                "title": a.get("title") or "",
                "url": a.get("url") or "",
                "publish_time": a.get("publish_time") or "",
                "content_type": a.get("content_type"),
                "column_title": a.get("column_title"),
                "like_count": a.get("like_count"),
            })
        return {
            "catalog_id": record.catalog_id,
            "platform": record.platform,
            "author": record.author,
            "category_name": record.category_name,
            "declared_count": record.declared_count,
            "total_discovered": len(record.articles),
            "total_filtered": total_filtered,
            "truncated": record.truncated,
            "explanation": record.explanation,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "has_more": page < total_pages,
            "items": items,
        }


async def _safe_call(hook: Callable, *args: Any) -> None:
    try:
        result = hook(*args)
        if asyncio.iscoroutine(result):
            await result
    except Exception as exc:
        logger.debug("目录进度上报失败（忽略）：%s", exc)