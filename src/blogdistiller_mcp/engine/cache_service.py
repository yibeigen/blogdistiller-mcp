"""SQLite 缓存搜索与统计（规格书 6.4 节：WAL + timeout 并发保护，不改表结构）。"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any

from .loader import FAILURE_MARKERS

logger = logging.getLogger("blogdistiller.engine.cache")


def _valid_cache_sql_clauses() -> tuple[list[str], list[Any]]:
    """过滤历史占位假正文，避免脏缓存污染检索与计数。"""
    clauses = ["(TRIM(COALESCE(content_markdown, '')) != '' OR COALESCE(images_json, '') NOT IN ('', '[]'))"]
    params: list[Any] = []
    for marker in FAILURE_MARKERS:
        clauses.append("COALESCE(content_markdown, '') NOT LIKE ?")
        params.append(f"%{marker}%")
    return clauses, params

#: 平台中英文标识归一（缓存表中可能存中文平台名）
_PLATFORM_ALIASES: dict[str, tuple[str, ...]] = {
    "wechat": ("wechat", "微信公众号", "微信"),
    "zhihu": ("zhihu", "知乎"),
    "weibo": ("weibo", "微博"),
    "sina_blog": ("sina_blog", "新浪博客"),
    "jianshu": ("jianshu", "简书"),
    "sohu": ("sohu", "搜狐号", "搜狐"),
    "baijiahao": ("baijiahao", "百家号"),
    "csdn": ("csdn", "CSDN"),
    "51cto": ("51cto", "51CTO"),
    "juejin": ("juejin", "掘金"),
    "cnblogs": ("cnblogs", "博客园"),
    "custom_urls": ("custom_urls", "通用网页", "多源聚合"),
}


class CacheService:
    """只读为主的文章缓存访问层；绝不修改上游 article_cache 表结构。"""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)

    def _connect(self, readonly: bool = False) -> sqlite3.Connection | None:
        if not self.db_path.is_file():
            return None
        try:
            if readonly:
                conn = sqlite3.connect(
                    f"file:{self.db_path.as_posix()}?mode=ro", uri=True, timeout=10.0
                )
            else:
                conn = sqlite3.connect(str(self.db_path), timeout=10.0)
                try:
                    conn.execute("PRAGMA journal_mode=WAL;")
                    conn.execute("PRAGMA synchronous=NORMAL;")
                except sqlite3.DatabaseError:
                    # 只读目录等场景：静默回退只读连接，不崩溃
                    conn.close()
                    conn = sqlite3.connect(
                        f"file:{self.db_path.as_posix()}?mode=ro", uri=True, timeout=10.0
                    )
            conn.row_factory = sqlite3.Row
            return conn
        except sqlite3.Error as exc:
            logger.warning("打开缓存库失败（降级为无缓存）：%s", exc)
            return None

    # ------------------------------------------------------------------
    def stats(self) -> dict[str, Any]:
        conn = self._connect(readonly=True)
        if conn is None:
            return {"total_cached": 0, "by_platform": {}}
        try:
            valid_clauses, valid_params = _valid_cache_sql_clauses()
            valid_where = " WHERE " + " AND ".join(valid_clauses)
            cur = conn.execute(f"SELECT COUNT(*) AS n FROM article_cache{valid_where}", valid_params)
            total = int(cur.fetchone()["n"])
            cur = conn.execute(
                f"SELECT platform, COUNT(*) AS n FROM article_cache{valid_where} GROUP BY platform",
                valid_params,
            )
            by_platform = {row["platform"] or "unknown": int(row["n"]) for row in cur.fetchall()}
            return {"total_cached": total, "by_platform": by_platform}
        except sqlite3.Error as exc:
            logger.warning("读取缓存统计失败：%s", exc)
            return {"total_cached": 0, "by_platform": {}}
        finally:
            conn.close()

    def count(self) -> int:
        return int(self.stats()["total_cached"])

    def search(
        self,
        query: str | None = None,
        platform: str | None = None,
        author: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        """按标题/作者/正文模糊搜索；无 query 时按缓存时间倒序。自动排除历史占位脏缓存。"""
        conn = self._connect(readonly=True)
        if conn is None:
            return {"total_matched": 0, "items": []}
        try:
            where, params = _valid_cache_sql_clauses()
            if query and query.strip():
                like = f"%{query.strip()}%"
                where.append("(title LIKE ? OR author LIKE ? OR content_markdown LIKE ?)")
                params.extend([like, like, like])
            if platform and platform.strip():
                key = platform.strip().lower()
                aliases = _PLATFORM_ALIASES.get(key, (platform.strip(),))
                where.append(
                    "(" + " OR ".join(["platform = ? COLLATE NOCASE"] * len(aliases)) + ")"
                )
                params.extend(aliases)
            if author and author.strip():
                where.append("author LIKE ?")
                params.append(f"%{author.strip()}%")
            where_sql = (" WHERE " + " AND ".join(where)) if where else ""

            cur = conn.execute(f"SELECT COUNT(*) AS n FROM article_cache{where_sql}", params)
            total_matched = int(cur.fetchone()["n"])

            cur = conn.execute(
                "SELECT url, title, author, platform, publish_time, cached_at, "
                "content_markdown, summary FROM article_cache"
                f"{where_sql} ORDER BY cached_at DESC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            )
            items = []
            for row in cur.fetchall():
                md = row["content_markdown"] or ""
                items.append(
                    {
                        "url": row["url"],
                        "title": row["title"] or "",
                        "author": row["author"] or "",
                        "platform": row["platform"] or "",
                        "publish_time": row["publish_time"] or "",
                        "cached_at": row["cached_at"] or "",
                        "chars_count": len(md),
                        "summary": (row["summary"] or md[:200]).replace("\n", " ").strip()[:200],
                    }
                )
            return {"total_matched": total_matched, "items": items}
        except sqlite3.Error as exc:
            logger.warning("缓存搜索失败：%s", exc)
            return {"total_matched": 0, "items": []}
        finally:
            conn.close()