"""Milestone 2 验收：目录分页/筛选/排序/TTL、explanation 清洗、鉴权脱敏。"""

from __future__ import annotations

import time
import types

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from blogdistiller_mcp.engine.auth_service import AuthService
from blogdistiller_mcp.engine.catalog_store import (
    CatalogRecord,
    CatalogService,
    CatalogStore,
    clean_explanation,
    filter_and_sort,
    parse_publish_date,
)
from blogdistiller_mcp.engine.loader import EngineLoader
from blogdistiller_mcp.engine.router import PlatformRouter


def make_articles(n=25):
    arts = []
    for i in range(1, n + 1):
        arts.append({
            "id": str(i),
            "title": f"文章{i} Python技巧" if i % 2 == 0 else f"文章{i} Rust笔记",
            "url": f"https://blog.csdn.net/foo/article/details/{i}",
            "publish_time": f"2026-01-{i:02d}",
            "like_count": i * 3,
        })
    return arts


def make_record(articles=None, **kw) -> CatalogRecord:
    return CatalogRecord(
        catalog_id=kw.get("catalog_id", "cat_test1234"),
        platform=kw.get("platform", "csdn"),
        target="https://blog.csdn.net/foo",
        author="测试博主",
        category_name=None,
        declared_count=kw.get("declared_count"),
        truncated=kw.get("truncated", False),
        explanation=kw.get("explanation"),
        articles=articles if articles is not None else make_articles(),
    )


# ---------------------------------------------------------------- 分页
def test_pagination_basics():
    store = CatalogStore()
    svc = CatalogService.__new__(CatalogService)
    svc.store = store
    rec = make_record()
    store.put(rec)
    p1 = svc.page(rec, page=1, page_size=10)
    assert p1["total_discovered"] == 25
    assert p1["total_filtered"] == 25
    assert p1["total_pages"] == 3
    assert p1["has_more"] is True
    assert len(p1["items"]) == 10
    assert p1["items"][0]["index"] == 1
    p3 = svc.page(rec, page=3, page_size=10)
    assert len(p3["items"]) == 5
    assert p3["has_more"] is False
    assert p3["items"][0]["index"] == 21


def test_keyword_filter_case_insensitive():
    arts = make_articles()
    out = filter_and_sort(arts, keyword="python")
    assert len(out) == 12
    assert all("Python" in a["title"] for a in out)


def test_date_filter():
    arts = make_articles()
    out = filter_and_sort(arts, date_from="2026-01-10", date_to="2026-01-15")
    assert len(out) == 6
    assert out[0]["publish_time"] == "2026-01-10"
    assert out[-1]["publish_time"] == "2026-01-15"


def test_date_filter_keeps_undated():
    arts = make_articles(3)
    arts[1]["publish_time"] = ""
    out = filter_and_sort(arts, date_from="2026-01-01", date_to="2026-01-01")
    # 无日期的保留（与上游行为一致）
    assert len(out) == 2


def test_sort_newest_oldest_likes():
    arts = make_articles(5)
    arts.append({"id": "x", "title": "无日期", "url": "https://x", "publish_time": "", "like_count": 999})
    newest = filter_and_sort(arts, sort_by="newest")
    assert newest[0]["publish_time"] == "2026-01-05"
    assert newest[-1]["publish_time"] == "", "无日期条目必须排最后"
    oldest = filter_and_sort(arts, sort_by="oldest")
    assert oldest[0]["publish_time"] == "2026-01-01"
    assert oldest[-1]["publish_time"] == ""
    likes = filter_and_sort(arts, sort_by="likes")
    assert likes[0]["like_count"] == 999


def test_filtered_index_is_1_based_continuous():
    store = CatalogStore()
    svc = CatalogService.__new__(CatalogService)
    svc.store = store
    rec = make_record()
    store.put(rec)
    page = svc.page(rec, keyword="Python", page=2, page_size=5)
    assert page["total_filtered"] == 12
    assert [it["index"] for it in page["items"]] == [6, 7, 8, 9, 10]


# ---------------------------------------------------------------- TTL / LRU
def test_ttl_expiry():
    store = CatalogStore(ttl_seconds=1)
    rec = make_record()
    store.put(rec)
    assert store.get(rec.catalog_id) is not None
    rec.created_at = time.monotonic() - 2
    assert store.get(rec.catalog_id) is None


def test_lru_eviction():
    store = CatalogStore(ttl_seconds=1000, max_entries=3)
    for i in range(4):
        store.put(make_record(catalog_id=f"cat_{i}"))
    assert store.get("cat_0") is None
    assert store.get("cat_3") is not None


def test_expired_catalog_raises_tool_error():
    store = CatalogStore(ttl_seconds=1)
    svc = CatalogService.__new__(CatalogService)
    svc.store = store
    with pytest.raises(ToolError, match="过期|不存在"):
        svc.get_record("cat_missing")


# ---------------------------------------------------------------- explanation 清洗
def test_clean_explanation_strips_html():
    raw = "共检索到 <b>120</b> 篇。<br>因平台风控仅展示部分<br/>请谅解"
    out = clean_explanation(raw)
    assert "<" not in out and ">" not in out
    assert "120" in out
    assert "\n" in out


def test_parse_publish_date_variants():
    assert parse_publish_date("2026-01-02").isoformat() == "2026-01-02"
    assert parse_publish_date("2026-01-02 10:30:00").isoformat() == "2026-01-02"
    assert parse_publish_date("2026年1月2日").isoformat() == "2026-01-02"
    assert parse_publish_date("3天前") is None
    assert parse_publish_date("") is None


# ---------------------------------------------------------------- discover（Mock scraper）
class FakeCatalogScraper:
    def __init__(self, target, **kw):
        self.target = target
        self.declared_count = 100
        self.category_name = "全部博文"
        self.explanation = "实际可见 <b>25</b> 篇<br>其余被平台隐藏"
        self.list_truncated = True
        self.closed = False
        self.progress_cb = None

    async def get_author_info(self):
        return {"name": "Mock博主"}

    async def get_article_list(self, progress_callback=None):
        if progress_callback:
            progress_callback("检索中", 10, 0)
        return make_articles()

    async def close(self):
        self.closed = True


@pytest.fixture
def catalog_env(settings, monkeypatch):
    loader = EngineLoader(settings)
    loader.modules = {"custom_urls": types.SimpleNamespace(dedupe_wechat_title=lambda t: t)}
    loader._loaded = True
    router = PlatformRouter(loader)
    created = []

    def fake_create(platform, target, **kw):
        s = FakeCatalogScraper(target, **kw)
        created.append(s)
        return s

    monkeypatch.setattr(router, "create_scraper", fake_create)
    svc = CatalogService(settings, loader, router)
    return types.SimpleNamespace(svc=svc, created=created, settings=settings)


async def test_discover_caches_and_cleans(catalog_env):
    rec = await catalog_env.svc.discover("https://blog.csdn.net/foo")
    assert rec.catalog_id.startswith("cat_")
    assert rec.author == "Mock博主"
    assert rec.declared_count == 100
    assert rec.truncated is True
    assert "<b>" not in rec.explanation
    assert len(rec.articles) == 25
    assert catalog_env.created[0].closed
    # 第二次 get_record 零网络
    again = catalog_env.svc.get_record(rec.catalog_id)
    assert again is rec
    assert len(catalog_env.created) == 1


async def test_discover_rejects_custom_urls(catalog_env):
    with pytest.raises(ToolError, match="11 大平台"):
        await catalog_env.svc.discover("https://example.com/blog")


async def test_discover_progress_hook(catalog_env):
    calls = []

    async def hook(count, total, msg):
        calls.append((count, msg))

    await catalog_env.svc.discover("https://blog.csdn.net/foo", progress_hook=hook)
    import asyncio
    await asyncio.sleep(0.05)
    assert calls and calls[0][0] == 10


async def test_discover_closes_on_error(catalog_env, monkeypatch):
    original = catalog_env.svc.router.create_scraper

    def create_boom(platform, target, **kw):
        s = original(platform, target, **kw)

        async def boom(cb=None):
            raise RuntimeError("风控拦截")

        s.get_article_list = boom
        return s

    monkeypatch.setattr(catalog_env.svc.router, "create_scraper", create_boom)
    with pytest.raises(ToolError):
        await catalog_env.svc.discover("https://blog.csdn.net/foo")
    assert catalog_env.created[-1].closed


# ---------------------------------------------------------------- 鉴权脱敏
SECRET_COOKIE = "SUPER_SECRET_z_c0_VALUE"


@pytest.fixture
def auth_env(settings):
    loader = EngineLoader(settings)

    async def zhihu_check():
        return {"is_logged_in": True, "username": "知乎用户", "message": f"已连接 z_c0={SECRET_COOKIE}"}

    async def weibo_check():
        return {"authenticated": False, "message": f"未配置 SUB={SECRET_COOKIE}"}

    async def wechat_check():
        return {"authenticated": False, "message": "未配置微信公众平台凭证", "token": SECRET_COOKIE}

    async def zhihu_sync():
        return {"success": True, "message": "同步成功", "user_info": {"username": "知乎用户"}, "cookie": SECRET_COOKIE}

    async def weibo_sync_fail():
        return {"success": False, "message": f"未找到登录态 Cookie: SUB={SECRET_COOKIE}"}

    loader.modules = {
        "zhihu_auth": types.SimpleNamespace(
            check_zhihu_auth_status=zhihu_check,
            sync_local_browser_cookies=zhihu_sync,
            SESSION_FILE=settings.data_dir / "zhihu_session.json",
        ),
        "weibo_auth": types.SimpleNamespace(
            check_weibo_auth_status=weibo_check,
            sync_local_weibo_cookies=weibo_sync_fail,
            WEIBO_AUTH_FILE=settings.data_dir / "weibo_session.json",
        ),
        "wechat_auth": types.SimpleNamespace(check_wechat_auth_status=wechat_check),
    }
    loader._loaded = True
    return AuthService(loader)


async def test_check_all_redacts_secrets(auth_env):
    statuses = await auth_env.check_all()
    assert len(statuses) == 3
    for st in statuses:
        dumped = st.model_dump_json()
        assert SECRET_COOKIE not in dumped, "凭据明文绝不允许出现在返回模型中"
        assert "z_c0=" not in dumped.replace("z_c0=[REDACTED]", "")
    assert statuses[0].authenticated is True
    assert statuses[0].username == "知乎用户"
    assert statuses[1].authenticated is False
    assert statuses[1].next_step_hint


async def test_sync_success_redacted(auth_env):
    st = await auth_env.sync("zhihu", "sync_browser")
    assert st.authenticated is True
    assert SECRET_COOKIE not in st.model_dump_json()


async def test_sync_failure_redacted(auth_env):
    st = await auth_env.sync("weibo", "sync_browser")
    assert st.authenticated is False
    assert SECRET_COOKIE not in st.model_dump_json()
    assert "[REDACTED]" in st.message
    assert st.next_step_hint


async def test_logout_removes_session_file(auth_env, settings):
    f = settings.data_dir / "zhihu_session.json"
    f.write_text('{"z_c0": "x"}', encoding="utf-8")
    st = await auth_env.sync("zhihu", "logout")
    assert st.authenticated is False
    assert not f.exists()


async def test_sync_invalid_platform(auth_env):
    with pytest.raises(ToolError):
        await auth_env.sync("wechat", "sync_browser")


async def test_weibo_qr_uses_mobile_channel(auth_env, monkeypatch):
    """微博 qr_login 必须走 MCP 修复版移动端通道，而非上游桌面页（假 SUB 缺陷）。"""
    called = []

    async def fake_mobile():
        called.append("mobile")
        return {"success": True, "message": "ok", "user_info": {"username": "微博用户"}}

    monkeypatch.setattr(auth_env, "_weibo_mobile_qr_login", fake_mobile)
    st = await auth_env.sync("weibo", "qr_login")
    assert called == ["mobile"]
    assert st.authenticated is True
    assert st.username == "微博用户"


async def test_qr_headless_rejected(auth_env, monkeypatch):
    import blogdistiller_mcp.engine.auth_service as auth_mod
    monkeypatch.setattr(auth_mod.sys, "platform", "linux")
    with pytest.raises(ToolError, match="图形界面"):
        await auth_env.sync("zhihu", "qr_login")


# ---------------------------------------------------------------- 凭证轮换审计
async def test_rotation_audit_on_resync(auth_env, settings):
    """已有旧凭证时重新登录：覆盖前把脱敏元数据写入 auth_history.md，不含凭证明文。"""
    import json
    f = settings.data_dir / "zhihu_session.json"
    f.write_text(json.dumps({
        "z_c0": "OLD_SECRET_VALUE",
        "_saved_at": "2026-11-01 10:00:00",
        "_username": "艺杯羹",
    }), encoding="utf-8")
    st = await auth_env.sync("zhihu", "sync_browser")
    assert st.authenticated is True
    audit = settings.data_dir / "auth_history.md"
    assert audit.is_file()
    text = audit.read_text(encoding="utf-8")
    assert "zhihu" in text and "艺杯羹" in text and "2026-11-01" in text
    assert "OLD_SECRET_VALUE" not in text, "审计文档绝不允许含凭证明文"
    assert "已被覆盖" in text


async def test_first_login_no_audit(auth_env, settings):
    """首次登录（无旧凭证）不产生审计记录。"""
    st = await auth_env.sync("zhihu", "sync_browser")
    assert st.authenticated is True
    assert not (settings.data_dir / "auth_history.md").exists()


async def test_logout_writes_audit(auth_env, settings):
    import json
    f = settings.data_dir / "weibo_session.json"
    f.write_text(json.dumps({"SUB": "OLD_SUB_SECRET", "_username": "微博账号"}), encoding="utf-8")
    st = await auth_env.sync("weibo", "logout")
    assert st.authenticated is False and not f.exists()
    text = (settings.data_dir / "auth_history.md").read_text(encoding="utf-8")
    assert "注销" in text and "OLD_SUB_SECRET" not in text


async def test_stamp_session_adds_metadata(auth_env, settings):
    """登录成功后元数据独立写入 auth_meta.json，不误删知乎真实 _xsrf/_zap Cookie，但清除 _username/_saved_at。"""
    import json
    f = settings.data_dir / "zhihu_session.json"
    f.write_text(
        json.dumps({"z_c0": "NEW_VALUE", "_xsrf": "csrf123", "_zap": "zap456", "_username": "旧残留中文", "_saved_at": "2026-12-04"}),
        encoding="utf-8",
    )
    st = await auth_env.sync("zhihu", "sync_browser")
    assert st.authenticated is True
    data = json.loads(f.read_text(encoding="utf-8"))
    assert data == {"z_c0": "NEW_VALUE", "_xsrf": "csrf123", "_zap": "zap456"}
    meta = json.loads((settings.data_dir / "auth_meta.json").read_text(encoding="utf-8"))
    assert "saved_at" in meta["zhihu"] and meta["zhihu"].get("username") == "知乎用户"


def test_cookie_sanitizer_strips_non_ascii_metadata():
    """仅剔除 _username/_saved_at 与非 ASCII 字段，绝不能误杀知乎真实的 _xsrf / _zap / __snaker__id Cookie。"""
    import types
    from blogdistiller_mcp.engine.loader import _install_cookie_sanitizers

    zh = types.SimpleNamespace(
        get_saved_zhihu_cookies=lambda: {
            "z_c0": "abc",
            "_xsrf": "csrf_token",
            "_zap": "zap_id",
            "__snaker__id": "snaker_id",
            "_username": "艺杯羹",
            "_saved_at": "2026-12-04",
        }
    )
    wb = types.SimpleNamespace(
        get_saved_weibo_cookies=lambda: {"SUB": "xyz", "_username": "微博昵称"}
    )
    _install_cookie_sanitizers(zh, wb)
    assert zh.get_saved_zhihu_cookies() == {
        "z_c0": "abc",
        "_xsrf": "csrf_token",
        "_zap": "zap_id",
        "__snaker__id": "snaker_id",
    }
    assert wb.get_saved_weibo_cookies() == {"SUB": "xyz"}


async def test_sync_guest_cookie_not_reported_as_authenticated(auth_env, settings):
    """上游只抓到游客 Cookie（is_logged_in=False）但返回 success=True 时，MCP 绝不能谎报已登录。"""
    import json

    f = settings.data_dir / "zhihu_session.json"
    f.write_text(json.dumps({"z_c0": "OLD_VALID", "_username": "原用户"}), encoding="utf-8")

    async def guest_only():
        return {
            "success": True,
            "message": "仅读取到基础游客 Cookie",
            "user_info": {"is_logged_in": False, "has_cookie": True},
        }

    auth_env.loader.modules["zhihu_auth"].sync_local_browser_cookies = guest_only
    st = await auth_env.sync("zhihu", "sync_browser")
    assert st.authenticated is False
    assert "qr_login" in (st.next_step_hint or "")
    assert "重试 sync_browser" not in (st.next_step_hint or "")
    assert not (settings.data_dir / "auth_history.md").exists(), "失败登录不得写虚假覆盖审计"


async def test_failed_sync_does_not_write_rotation_audit(auth_env, settings):
    """同步失败/取消时，不得向 auth_history.md 写入虚假的「旧凭证已被覆盖」。"""
    import json

    f = settings.data_dir / "weibo_session.json"
    f.write_text(json.dumps({"SUB": "OLD_SUB", "_username": "原微博"}), encoding="utf-8")
    st = await auth_env.sync("weibo", "sync_browser")
    assert st.authenticated is False
    assert not (settings.data_dir / "auth_history.md").exists()


async def test_qr_login_timeout_returns_cleanly_without_killing_window(auth_env, monkeypatch):
    """扫码耗时超过单次等待阈值时，优雅返回不抛超时异常，后台任务继续完成并保存。"""
    import asyncio
    import blogdistiller_mcp.engine.auth_service as auth_mod

    monkeypatch.setattr(auth_mod.sys, "platform", "win32")
    auth_env._qr_wait_seconds = 0.05
    completed = asyncio.Event()

    async def slow_zhihu_qr():
        await asyncio.sleep(0.15)
        completed.set()
        return {"success": True, "message": "扫码成功", "user_info": {"is_logged_in": True, "username": "慢扫用户"}}

    monkeypatch.setattr(auth_env, "_zhihu_qr_login", slow_zhihu_qr)
    st = await auth_env.sync("zhihu", "qr_login")
    assert st.authenticated is False
    assert "扫码窗口已在桌面打开" in st.message
    assert "check_auth_status" in (st.next_step_hint or "")
    # 后台扫码任务未被取消，继续运行直至完成
    await asyncio.wait_for(completed.wait(), timeout=2.0)
    await auth_env.shutdown()