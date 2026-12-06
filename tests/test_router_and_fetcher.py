"""Milestone 1 验收：12 平台路由、单篇不溯源、掘金/微博边界、字符分片。

全部使用 Mock 引擎（不联网、不依赖真实上游仓库）。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import types
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from blogdistiller_mcp.engine.loader import EngineLoader
from blogdistiller_mcp.engine.router import PlatformRouter, detect_platform
from blogdistiller_mcp.engine.single_fetcher import (
    SingleArticleFetcher,
    is_valid_cache,
    slice_markdown,
    strip_images_from_markdown,
)
from blogdistiller_mcp.engine.cache_service import CacheService


# ---------------------------------------------------------------- Mock 引擎
class FakeArticle:
    def __init__(self, **kw):
        self.id = kw.get("id", "a1")
        self.title = kw.get("title", "测试标题")
        self.author = kw.get("author", "测试作者")
        self.publish_time = kw.get("publish_time", "2026-01-01")
        self.url = kw.get("url", "")
        self.platform = kw.get("platform", "")
        self.content_markdown = kw.get("content_markdown", "正文")
        self.content_html = kw.get("content_html", "<p>正文</p>")
        self.images = kw.get("images", [])
        self.tags = kw.get("tags", [])
        self.category = kw.get("category")
        self.content_type = kw.get("content_type")
        self.column_title = kw.get("column_title")
        self.is_failed = kw.get("is_failed", False)
        self.error_reason = kw.get("error_reason")
        self.summary = kw.get("summary", "")


class FakeScraper:
    """记录调用的假 Scraper：scrape 成功 / get_article_list 一旦被调即记录违规。"""

    instances: list["FakeScraper"] = []

    def __init__(self, target, **kwargs):
        self.target = target
        self.kwargs = kwargs
        self.detail_calls: list[dict] = []
        self.list_calls = 0
        self.closed = False
        self.article = FakeArticle(url=target, content_markdown="Mock 正文 " * 10)
        FakeScraper.instances.append(self)

    async def scrape_article_detail(self, meta):
        self.detail_calls.append(dict(meta))
        return self.article

    async def get_article_list(self, progress_callback=None):
        self.list_calls += 1
        raise AssertionError("铁律 4 违规：单篇抓取触发了博主全量溯源！")

    async def get_author_info(self):
        return {"name": "Mock 博主"}

    async def close(self):
        self.closed = True


class FakeSohuCrypto:
    @staticmethod
    def has_encrypted_image_urls(html="", images=None):
        return False


class FakeCache:
    def __init__(self):
        self.store: dict[str, Any] = {}
        self.saved: list[Any] = []

    def get_cached_article(self, url):
        return self.store.get(url)

    def save_cached_article(self, article):
        self.saved.append(article)
        self.store[article.url] = article


@pytest.fixture
def mock_engine(settings, monkeypatch):
    """构造完全 Mock 的 EngineLoader：跳过真实上游 import。"""
    FakeScraper.instances = []
    loader = EngineLoader(settings)
    fake_cache = FakeCache()
    loader.modules = {
        "cache": fake_cache,
        "sohu_img_crypto": FakeSohuCrypto,
        "weibo_auth": types.SimpleNamespace(get_saved_weibo_cookies=lambda: {}),
    }
    loader._loaded = True
    router = PlatformRouter(loader)
    # create_scraper 直接返回 FakeScraper（记录平台）
    created: list[tuple[str, FakeScraper]] = []

    def fake_create(platform, target, **kw):
        s = FakeScraper(target, **kw)
        created.append((platform, s))
        return s

    monkeypatch.setattr(router, "create_scraper", fake_create)
    fetcher = SingleArticleFetcher(settings, loader, router)
    return types.SimpleNamespace(
        settings=settings, loader=loader, router=router,
        fetcher=fetcher, cache=fake_cache, created=created,
    )


# ---------------------------------------------------------------- 路由
@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://mp.weixin.qq.com/s/AbCdEf", "wechat"),
        ("https://zhuanlan.zhihu.com/p/123456", "zhihu"),
        ("https://www.zhihu.com/question/1/answer/2", "zhihu"),
        ("https://weibo.com/1234567890/ABCde", "weibo"),
        ("https://m.weibo.cn/status/4987654321", "weibo"),
        ("https://blog.sina.com.cn/s/blog_abc.html", "sina_blog"),
        ("https://www.jianshu.com/p/abcdef", "jianshu"),
        ("https://www.sohu.com/a/123456_789", "sohu"),
        ("https://mp.sohu.com/profile?xpt=abc", "sohu"),
        ("https://baijiahao.baidu.com/s?id=1234567890", "baijiahao"),
        ("https://author.baidu.com/home?app_id=123456", "baijiahao"),
        ("https://blog.csdn.net/foo/article/details/123", "csdn"),
        ("https://blog.51cto.com/u_123/456", "51cto"),
        ("https://juejin.cn/post/7300000000000000001", "juejin"),
        ("https://www.cnblogs.com/foo/p/123.html", "cnblogs"),
        ("https://example.com/some/article", "custom_urls"),
        ("https://MY-BLOG.ORG/post/1", "custom_urls"),
    ],
)
def test_detect_platform(url, expected):
    assert detect_platform(url) == expected


def test_explicit_platform_wins(mock_engine):
    assert mock_engine.router.resolve("https://example.com/x", "csdn") == "csdn"
    with pytest.raises(ToolError):
        mock_engine.router.resolve("https://example.com/x", "not_a_platform")


# ---------------------------------------------------------------- 单篇不溯源 + close
@pytest.mark.parametrize(
    "url,platform",
    [
        ("https://zhuanlan.zhihu.com/p/123456", "zhihu"),
        ("https://www.sohu.com/a/123456_789", "sohu"),
        ("https://baijiahao.baidu.com/s?id=1234567890", "baijiahao"),
    ],
)
async def test_single_fetch_never_lists_and_always_closes(mock_engine, url, platform):
    outcome = await mock_engine.fetcher.fetch(url)
    assert outcome.platform == platform
    assert outcome.markdown
    assert len(mock_engine.created) == 1
    got_platform, scraper = mock_engine.created[0]
    assert got_platform == platform
    assert scraper.list_calls == 0, "严禁触发博主全量溯源"
    assert len(scraper.detail_calls) == 1
    assert scraper.closed, "必须 await scraper.close() 回收资源"


async def test_close_called_even_on_failure(mock_engine):
    url = "https://blog.csdn.net/foo/article/details/1"

    original_create = mock_engine.router.create_scraper

    def create_failing(platform, target, **kw):
        s = original_create(platform, target, **kw)
        s.article = FakeArticle(url=target, is_failed=True, error_reason="HTTP 521 拦截")
        return s

    mock_engine.router.create_scraper = create_failing
    with pytest.raises(ToolError, match="521"):
        await mock_engine.fetcher.fetch(url)
    assert mock_engine.created[-1][1].closed
    assert mock_engine.cache.saved == [], "失败结果绝不写缓存"


async def test_close_called_on_exception(mock_engine):
    url = "https://www.cnblogs.com/foo/p/1.html"

    original_create = mock_engine.router.create_scraper

    def create_boom(platform, target, **kw):
        s = original_create(platform, target, **kw)

        async def boom(meta):
            raise RuntimeError("网络爆炸")

        s.scrape_article_detail = boom
        return s

    mock_engine.router.create_scraper = create_boom
    with pytest.raises(ToolError):
        await mock_engine.fetcher.fetch(url)
    assert mock_engine.created[-1][1].closed


async def test_timeout_closes_scraper(mock_engine):
    url = "https://www.jianshu.com/p/abc"
    original_create = mock_engine.router.create_scraper

    def create_slow(platform, target, **kw):
        s = original_create(platform, target, **kw)

        async def slow(meta):
            await asyncio.sleep(5)

        s.scrape_article_detail = slow
        return s

    mock_engine.router.create_scraper = create_slow
    with pytest.raises(ToolError, match="超时"):
        await mock_engine.fetcher.fetch(url, timeout_seconds=0.05)
    assert mock_engine.created[-1][1].closed


# ---------------------------------------------------------------- 掘金 ID
async def test_juejin_numeric_id_injected(mock_engine):
    url = "https://juejin.cn/post/7300000000000000001"
    await mock_engine.fetcher.fetch(url)
    _, scraper = mock_engine.created[0]
    assert scraper.detail_calls[0]["id"] == "7300000000000000001"


async def test_juejin_missing_id_raises(mock_engine):
    with pytest.raises(ToolError, match="掘金"):
        await mock_engine.fetcher.fetch("https://juejin.cn/user/123456")
    assert mock_engine.created == []


# ---------------------------------------------------------------- 知乎 content_type
@pytest.mark.parametrize(
    "url,ctype",
    [
        ("https://www.zhihu.com/question/1/answer/2", "answer"),
        ("https://www.zhihu.com/pin/123456", "pin"),
        ("https://zhuanlan.zhihu.com/p/123", "article"),
    ],
)
async def test_zhihu_content_type(mock_engine, url, ctype):
    await mock_engine.fetcher.fetch(url)
    _, scraper = mock_engine.created[0]
    assert scraper.detail_calls[0]["content_type"] == ctype


# ---------------------------------------------------------------- 微信合集拦截
async def test_wechat_album_url_rejected(mock_engine):
    with pytest.raises(ToolError, match="合集"):
        await mock_engine.fetcher.fetch(
            "https://mp.weixin.qq.com/mp/appmsgalbum?__biz=MzA&album_id=123"
        )
    assert mock_engine.created == []


# ---------------------------------------------------------------- 微博 mblog 补齐
async def test_weibo_mblog_filled(mock_engine, monkeypatch):
    url = "https://m.weibo.cn/status/4987654321"
    mblog = {"id": 4987654321, "text": "微博正文", "user": {"screen_name": "博主"}}

    class FakeResp:
        def json(self):
            return {"ok": 1, "data": mblog}

    class FakeClient:
        def __init__(self, **kw):
            assert kw.get("trust_env") is False, "铁律 9：httpx 必须 trust_env=False"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, u):
            assert "statuses/show?id=4987654321" in u
            return FakeResp()

    import blogdistiller_mcp.engine.single_fetcher as sf
    monkeypatch.setattr(sf.httpx, "AsyncClient", FakeClient)
    await mock_engine.fetcher.fetch(url)
    _, scraper = mock_engine.created[0]
    meta = scraper.detail_calls[0]
    assert meta["mblog"] == mblog
    assert meta["id"] == "4987654321"


async def test_weibo_blocked_raises_auth_hint(mock_engine, monkeypatch):
    class FakeResp:
        def json(self):
            return {"ok": 0, "msg": "need login"}

    class FakeClient:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, u):
            return FakeResp()

    import blogdistiller_mcp.engine.single_fetcher as sf
    monkeypatch.setattr(sf.httpx, "AsyncClient", FakeClient)
    with pytest.raises(ToolError, match="check_auth_status"):
        await mock_engine.fetcher.fetch("https://weibo.com/detail/4987654321")


async def test_reject_blogger_homepage_in_single_fetch(mock_engine):
    """博主主页 URL 传入 fetch_article 时必须明确拒绝并引导走 start_export_task。"""
    for hp in (
        "https://www.zhihu.com/people/yibeigen",
        "https://www.jianshu.com/u/abcdef",
        "https://blog.sina.com.cn/u/1234567890",
        "https://author.baidu.com/home?app_id=123456",
    ):
        with pytest.raises(ToolError, match="start_export_task"):
            await mock_engine.fetcher.fetch(hp)


# ---------------------------------------------------------------- 缓存
async def test_valid_cache_hit_skips_network(mock_engine):
    url = "https://blog.csdn.net/foo/article/details/9"
    cached = FakeArticle(url=url, title="缓存标题", content_markdown="缓存正文", platform="csdn")
    mock_engine.cache.store[url] = cached
    outcome = await mock_engine.fetcher.fetch(url)
    assert outcome.from_cache is True
    assert outcome.title == "缓存标题"
    assert mock_engine.created == [], "命中有效缓存必须零网络开销"


async def test_dirty_cache_refetched(mock_engine):
    url = "https://blog.csdn.net/foo/article/details/10"
    dirty = FakeArticle(url=url, content_markdown="正文\\x0a乱码", platform="csdn")
    mock_engine.cache.store[url] = dirty
    outcome = await mock_engine.fetcher.fetch(url)
    assert outcome.from_cache is False
    assert len(mock_engine.created) == 1


async def test_force_refresh_ignores_cache(mock_engine):
    url = "https://www.cnblogs.com/foo/p/2.html"
    mock_engine.cache.store[url] = FakeArticle(url=url, content_markdown="旧缓存")
    outcome = await mock_engine.fetcher.fetch(url, force_refresh=True)
    assert outcome.from_cache is False


def test_cache_validity_rules():
    crypto = FakeSohuCrypto
    assert not is_valid_cache(None, crypto)
    assert not is_valid_cache(FakeArticle(is_failed=True), crypto)
    assert not is_valid_cache(FakeArticle(content_markdown="", images=[]), crypto)
    assert not is_valid_cache(FakeArticle(content_markdown="抓取失败：xxx"), crypto)
    assert not is_valid_cache(FakeArticle(content_markdown="内容获取异常"), crypto)
    # 知乎占位文案：上游不置 is_failed，必须靠失败标记识别（v0.1.3 假成功 bug 回归）
    assert not is_valid_cache(
        FakeArticle(title="知乎文章", content_markdown="内容提取失败或需要登录知乎账号"), crypto
    )
    assert not is_valid_cache(FakeArticle(author="a\nb"), crypto)
    assert is_valid_cache(FakeArticle(content_markdown="正常正文"), crypto)
    assert is_valid_cache(FakeArticle(content_markdown="", images=["https://x/a.jpg"]), crypto)


async def test_success_writes_cache(mock_engine):
    url = "https://www.cnblogs.com/foo/p/3.html"
    await mock_engine.fetcher.fetch(url)
    assert len(mock_engine.cache.saved) == 1


# ------------------------------------------- 占位符假成功回归（v0.1.3 → v0.1.4）
# 上游知乎抓取失败时返回 is_failed=False + 占位文案"内容提取失败或需要登录知乎账号"，
# 旧版 _FAILURE_MARKERS 未覆盖该文案：假成功返回调用方 + 污染缓存 + 重试秒回假正文。
@pytest.mark.parametrize(
    "placeholder",
    [
        "内容提取失败或需要登录知乎账号",  # zhihu.py:1230（不置 is_failed）
        "内容获取异常，请稍后重试",        # cnblogs/juejin/sina_blog 同款兜底
        "抓取失败",                        # cto51 兜底
    ],
)
async def test_placeholder_body_is_failure_never_cached(mock_engine, placeholder):
    url = "https://zhuanlan.zhihu.com/p/2080788757842870985"
    original_create = mock_engine.router.create_scraper

    def create_placeholder(platform, target, **kw):
        s = original_create(platform, target, **kw)
        s.article = FakeArticle(
            url=target, title="知乎文章", content_markdown=placeholder,
            content_html=f"<p>{placeholder}</p>", platform="知乎",
        )
        return s

    mock_engine.router.create_scraper = create_placeholder
    with pytest.raises(ToolError, match="抓取失败"):
        await mock_engine.fetcher.fetch(url)
    assert mock_engine.created[-1][1].closed
    assert mock_engine.cache.saved == [], "占位文案绝不能当正文写缓存"


async def test_poisoned_cache_self_heals(mock_engine):
    """历史脏缓存（占位文案）必须被判无效：重新联网抓取，成功则覆盖、失败则报错，绝不回假正文。"""
    url = "https://zhuanlan.zhihu.com/p/2059432877637506344"
    poison = FakeArticle(
        url=url, title="知乎文章", platform="知乎",
        content_markdown="内容提取失败或需要登录知乎账号",
    )
    mock_engine.cache.store[url] = poison
    outcome = await mock_engine.fetcher.fetch(url)  # FakeScraper 默认返回真实 Mock 正文
    assert outcome.from_cache is False, "占位缓存必须触发重新抓取"
    assert "内容提取失败" not in outcome.markdown
    assert outcome.title != "知乎文章"
    assert mock_engine.cache.saved and mock_engine.cache.saved[-1].content_markdown == outcome.markdown


# ---------------------------------------------------------------- 分片
def test_slice_roundtrip():
    md = "abcdefghij" * 100  # 1000 chars
    pieces = []
    offset = 0
    while True:
        piece, truncated, next_offset, total = slice_markdown(md, offset, 300)
        assert total == 1000
        body = piece.split("\n\n> [内容已截断")[0]
        pieces.append(body)
        if not truncated:
            assert next_offset is None
            break
        assert next_offset == offset + 300
        assert "offset=" in piece
        offset = next_offset
    assert "".join(pieces) == md, "分片拼接必须无损还原全文"


def test_slice_no_truncation():
    piece, truncated, next_offset, total = slice_markdown("short", 0, 30000)
    assert piece == "short" and not truncated and next_offset is None and total == 5


def test_strip_images():
    md = "前文\n![图1](https://x/a.jpg)\n中段 ![图2](https://x/b.png) 后段\n\n末段"
    out = strip_images_from_markdown(md)
    assert "![" not in out
    assert "前文" in out and "中段" in out and "后段" in out and "末段" in out


# ---------------------------------------------------------------- 渲染 + save_to_path
async def test_render_metadata_and_save(mock_engine):
    url = "https://www.cnblogs.com/foo/p/4.html"
    outcome = await mock_engine.fetcher.fetch(url)
    outcome.markdown = "X" * 5000
    save_target = mock_engine.settings.output_dir / "full.md"
    text, meta = mock_engine.fetcher.render_metadata(
        outcome, include_images=True, offset=0, max_chars=1000, save_to_path=str(save_target)
    )
    assert meta["truncated"] is True
    assert meta["next_offset"] == 1000
    assert meta["total_chars"] == 5000
    assert meta["returned_chars"] == 1000
    assert meta["saved_path"] == str(save_target)
    saved = save_target.read_text(encoding="utf-8")
    assert saved.startswith("---")
    assert "X" * 5000 in saved, "落盘必须完整未截断"
    assert "offset=1000" in text


async def test_save_to_path_outside_whitelist_rejected(mock_engine):
    url = "https://www.cnblogs.com/foo/p/5.html"
    outcome = await mock_engine.fetcher.fetch(url)
    outside = mock_engine.settings.output_dir.parent / "evil.md"
    with pytest.raises(ToolError, match="白名单"):
        mock_engine.fetcher.render_metadata(
            outcome, include_images=True, offset=0, max_chars=1000, save_to_path=str(outside)
        )


# ---------------------------------------------------------------- CacheService（真实 SQLite）
def _make_cache_db(path: Path):
    conn = sqlite3.connect(str(path))
    conn.execute(
        """CREATE TABLE article_cache (
        url TEXT PRIMARY KEY, platform TEXT, article_id TEXT, title TEXT, author TEXT,
        publish_time TEXT, summary TEXT, content_html TEXT, content_markdown TEXT,
        images_json TEXT, tags_json TEXT, content_type TEXT, column_title TEXT,
        category TEXT, cached_at TEXT)"""
    )
    rows = [
        ("https://a/1", "csdn", "1", "Python 教程", "张三", "2026-01-01", "", "", "正文A", "[]", "[]", None, None, None, "2026-01-02 10:00:00"),
        ("https://a/2", "知乎", "2", "深度学习入门", "李四", "2026-01-02", "", "", "正文B", "[]", "[]", None, None, None, "2026-01-03 10:00:00"),
        ("https://a/3", "csdn", "3", "Rust 笔记", "张三", "2026-01-03", "", "", "正文C", "[]", "[]", None, None, None, "2026-01-04 10:00:00"),
    ]
    conn.executemany("INSERT INTO article_cache VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()


def test_cache_service_search_and_stats(settings):
    db = settings.data_dir / "article_cache.db"
    _make_cache_db(db)
    svc = CacheService(db)
    stats = svc.stats()
    assert stats["total_cached"] == 3
    assert stats["by_platform"]["csdn"] == 2

    res = svc.search(query="Python")
    assert res["total_matched"] == 1
    assert res["items"][0]["title"] == "Python 教程"

    # 中文平台名归一
    res = svc.search(platform="zhihu")
    assert res["total_matched"] == 1

    res = svc.search(author="张三")
    assert res["total_matched"] == 2
    # 默认按缓存时间倒序
    assert res["items"][0]["title"] == "Rust 笔记"

    res = svc.search(limit=1, offset=1)
    assert res["total_matched"] == 3 and len(res["items"]) == 1


def test_cache_service_missing_db(settings):
    svc = CacheService(settings.data_dir / "nonexistent.db")
    assert svc.stats() == {"total_cached": 0, "by_platform": {}}
    assert svc.search()["total_matched"] == 0


def test_cache_service_filters_poisoned_placeholders(settings):
    """search_cached_articles 与 stats 必须过滤历史占位脏缓存，绝不返回假正文。"""
    db = settings.data_dir / "article_cache.db"
    _make_cache_db(db)
    conn = sqlite3.connect(str(db))
    poison_rows = [
        ("https://zhuanlan.zhihu.com/p/1", "知乎", "p1", "知乎文章", "未知", "", "", "", "内容提取失败或需要登录知乎账号", "[]", "[]", None, None, None, "2026-12-04 10:00:00"),
        ("https://www.cnblogs.com/p/2", "博客园", "p2", "异常文章", "未知", "", "", "", "内容获取异常，请稍后重试", "[]", "[]", None, None, None, "2026-12-04 10:01:00"),
        ("https://blog.51cto.com/p/3", "51CTO", "p3", "失败文章", "未知", "", "", "", "抓取失败", "[]", "[]", None, None, None, "2026-12-04 10:02:00"),
        ("https://a/empty", "知乎", "p4", "空文章", "未知", "", "", "", "   ", "[]", "[]", None, None, None, "2026-12-04 10:03:00"),
    ]
    conn.executemany("INSERT INTO article_cache VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", poison_rows)
    conn.commit()
    conn.close()

    svc = CacheService(db)
    stats = svc.stats()
    assert stats["total_cached"] == 3, "4 条脏缓存必须全部被 stats 过滤"
    all_res = svc.search(limit=20)
    assert all_res["total_matched"] == 3
    urls = {it["url"] for it in all_res["items"]}
    assert urls == {"https://a/1", "https://a/2", "https://a/3"}
    assert svc.search(query="内容提取失败")["total_matched"] == 0


async def test_loader_guards_block_poison_in_export_pipeline():
    """批量导出走上游 task_manager 时，loader 守卫必须拦截脏缓存并把占位假正文归一为 is_failed=True。"""
    from blogdistiller_mcp.engine.loader import (
        _install_cache_guards,
        _install_task_manager_scraper_guard,
    )

    saved: list[FakeArticle] = []
    store = {
        "https://zhuanlan.zhihu.com/p/poison": FakeArticle(
            url="https://zhuanlan.zhihu.com/p/poison",
            title="知乎文章",
            content_markdown="内容提取失败或需要登录知乎账号",
        ),
        "https://zhuanlan.zhihu.com/p/ok": FakeArticle(
            url="https://zhuanlan.zhihu.com/p/ok",
            title="好文章",
            content_markdown="真实正文内容",
        ),
    }
    cache_mod = types.SimpleNamespace(
        get_cached_article=lambda url: store.get(url),
        save_cached_article=lambda item: saved.append(item),
    )
    _install_cache_guards(cache_mod)
    assert cache_mod.get_cached_article("https://zhuanlan.zhihu.com/p/poison") is None
    assert cache_mod.get_cached_article("https://zhuanlan.zhihu.com/p/ok") is not None

    cache_mod.save_cached_article(store["https://zhuanlan.zhihu.com/p/poison"])
    assert saved == [], "占位失败文章绝不能被上游 task_manager 写入缓存"
    cache_mod.save_cached_article(store["https://zhuanlan.zhihu.com/p/ok"])
    assert len(saved) == 1

    class DummyScraper:
        async def scrape_article_detail(self, meta):
            return FakeArticle(
                url=meta["url"],
                title="知乎文章",
                content_markdown="内容提取失败或需要登录知乎账号",
                is_failed=False,
            )

    tm = types.SimpleNamespace(_get_scraper=lambda *a, **kw: DummyScraper())
    _install_task_manager_scraper_guard(tm)
    scraper = tm._get_scraper()
    item = await scraper.scrape_article_detail({"url": "https://zhuanlan.zhihu.com/p/99"})
    assert item.is_failed is True
    assert "内容提取失败" in (item.error_reason or "")