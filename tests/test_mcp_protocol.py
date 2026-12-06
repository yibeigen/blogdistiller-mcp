"""Milestone 4 验收：MCP Client 内存直连协议全栈测试。

验证全部 10 Tools 的 input_schema / output_schema / annotations /
structured_content / ToolError，以及 2 Resources + 2 Prompts。
使用隔离 Settings + Mock 引擎（不联网）。
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest
from mcp import Client

from blogdistiller_mcp.config import Settings
from blogdistiller_mcp.context import AppContext
from blogdistiller_mcp.server import build_server

EXPECTED_TOOLS = {
    "list_platforms", "fetch_article", "fetch_articles_batch",
    "list_author_articles", "export_article_links", "start_export_task", "get_export_task",
    "control_export_task", "check_auth_status", "sync_platform_auth",
    "search_cached_articles", "activate_software",
}

#: readOnlyHint 契约（规格书 5.2）
EXPECTED_ANNOTATIONS = {
    "list_platforms": (True, False, True, False),
    "fetch_article": (False, False, True, True),
    "fetch_articles_batch": (False, False, True, True),
    "list_author_articles": (True, False, True, True),
    "export_article_links": (False, False, True, True),
    "start_export_task": (False, False, False, True),
    "get_export_task": (True, False, True, False),
    "control_export_task": (False, False, False, False),
    "check_auth_status": (True, False, True, True),
    "sync_platform_auth": (False, False, False, True),
    "search_cached_articles": (True, False, True, False),
    "activate_software": (False, False, True, False),
}


class FakeArticle:
    def __init__(self, url):
        self.id = "a1"
        self.title = "协议测试文章"
        self.author = "协议作者"
        self.publish_time = "2026-01-01"
        self.url = url
        self.platform = "cnblogs"
        self.content_markdown = "# 正文\n\n这是协议测试正文，长度足够触发分片截断。" * 100
        self.content_html = "<p>正文</p>"
        self.images = []
        self.tags = ["测试"]
        self.category = None
        self.content_type = None
        self.column_title = None
        self.is_failed = False
        self.error_reason = None
        self.summary = ""


class FakeScraper:
    def __init__(self, target, **kw):
        self.target = target
        self.closed = False

    async def scrape_article_detail(self, meta):
        return FakeArticle(self.target)

    async def get_article_list(self, progress_callback=None):
        raise AssertionError("单篇绝不溯源")

    async def get_author_info(self):
        return {"name": "Mock"}

    async def close(self):
        self.closed = True


@pytest.fixture
def protocol_ctx(tmp_path, monkeypatch):
    data = tmp_path / "data"
    out = tmp_path / "out"
    data.mkdir()
    out.mkdir()
    settings = Settings(
        repo_path=None, data_dir=data, output_dir=out, allowed_output_roots=[out]
    )
    ctx = AppContext.create(settings)
    # 协议测试聚焦 schema/annotations/structured_content，关闭激活门槛
    from blogdistiller_mcp.engine.activation import ActivationGate
    import os
    monkeypatch.setenv("BLOGDISTILLER_DISABLE_ACTIVATION", "1")
    ctx.activation_gate = ActivationGate(settings)
    # Mock 引擎模块
    ctx.loader.modules = {
        "cache": types.SimpleNamespace(
            get_cached_article=lambda url: None,
            save_cached_article=lambda a: None,
        ),
        "sohu_img_crypto": types.SimpleNamespace(
            has_encrypted_image_urls=lambda *a, **k: False
        ),
        "weibo_auth": types.SimpleNamespace(get_saved_weibo_cookies=lambda: {}),
        "task_manager": types.SimpleNamespace(
            task_manager=types.SimpleNamespace(
                get_task=lambda tid: None,
                tasks={},
            )
        ),
    }
    ctx.loader._loaded = True
    monkeypatch.setattr(
        ctx.router, "create_scraper",
        lambda platform, target, **kw: FakeScraper(target, **kw),
    )
    return ctx


@pytest.fixture
async def client(protocol_ctx):
    # 注意：anyio cancel scope 必须在同一 task 内进入/退出，
    # 因此不用 async fixture yield，而是提供工厂让测试在自己的 task 里开合。
    server = build_server(ctx=protocol_ctx)

    def make_client() -> Client:
        return Client(server)

    return make_client


# ---------------------------------------------------------------- 注册完整性
async def test_all_ten_tools_registered(client):
    async with client() as c:
        tools = await c.list_tools()
        names = {t.name for t in tools.tools}
        assert names == EXPECTED_TOOLS



async def test_input_and_output_schemas(client):
    async with client() as c:
        tools = await c.list_tools()
        for t in tools.tools:
            assert t.input_schema is not None, f"{t.name} 缺 input_schema"
            assert t.input_schema.get("type") == "object"
            assert t.output_schema is not None, f"{t.name} 缺 output_schema（铁律 7）"
        fa = next(t for t in tools.tools if t.name == "fetch_article")
        props = fa.input_schema["properties"]
        assert "url" in props and "offset" in props and "save_to_path" in props
        assert props["max_chars"].get("maximum") == 100000
        batch = next(t for t in tools.tools if t.name == "fetch_articles_batch")
        urls_schema = batch.input_schema["properties"]["urls"]
        assert urls_schema.get("maxItems") == 20 and urls_schema.get("minItems") == 1



async def test_annotations_match_spec(client):
    async with client() as c:
        tools = await c.list_tools()
        for t in tools.tools:
            expected = EXPECTED_ANNOTATIONS[t.name]
            ann = t.annotations
            assert ann is not None, f"{t.name} 缺 annotations"
            actual = (ann.read_only_hint, ann.destructive_hint, ann.idempotent_hint, ann.open_world_hint)
            assert actual == expected, f"{t.name} annotations 不符规格: {actual}"
            assert ann.title, f"{t.name} 缺中文 title"



async def test_server_metadata(client):
    async with client() as c:
        assert c.server_info.name == "blogdistiller-mcp"
        assert c.instructions and "fetch_article" in c.instructions
        assert "export_article_links" in c.instructions
        assert "start_export_task" in c.instructions
        assert "qr_login" in c.instructions
        tools = {t.name: t for t in (await c.list_tools()).tools}
        # start_export_task 必须暴露 keyword/confirmed_by_user/save_as_fixed_dir；export_article_links 支持 target 直传
        exp_props = tools["start_export_task"].input_schema["properties"]
        assert {"keyword", "confirmed_by_user", "save_as_fixed_dir", "reset_fixed_dir", "open_progress_ui"} <= set(exp_props)
        assert {"catalog_id", "target"} <= set(tools["export_article_links"].input_schema["properties"])
        assert "next_step_hint" in tools["list_author_articles"].output_schema["properties"]

        # 硬门禁协议级验收：未传 confirmed_by_user=True 时绝不私自开下，直接返回选项确认单
        gate_res = await c.call_tool("start_export_task", {"target": "https://www.zhihu.com/people/yibeigen"})
        assert not gate_res.is_error
        gsc = gate_res.structured_content
        assert gsc["status"] == "needs_confirmation"
        assert gsc["task_id"] == ""
        assert gsc["confirmation_options"] is not None
        assert "导出格式" in gsc["message"] and "配图样式" in gsc["message"] and "保存位置" in gsc["message"]


# ---------------------------------------------------------------- structured_content
async def test_list_platforms_structured(client):
    async with client() as c:
        res = await c.call_tool("list_platforms", {})
        assert not res.is_error
        sc = res.structured_content
        assert sc is not None
        assert len(sc["platforms"]) == 12
        ids = {p["id"] for p in sc["platforms"]}
        assert {"wechat", "zhihu", "weibo", "csdn", "juejin", "custom_urls"} <= ids
        assert sc["environment"]["engine_loaded"] is True



async def test_fetch_article_structured_no_body_duplication(client, protocol_ctx):
    async with client() as c:
        res = await c.call_tool(
            "fetch_article", {"url": "https://www.cnblogs.com/foo/p/1.html", "max_chars": 500}
        )
        assert not res.is_error
        sc = res.structured_content
        assert sc["platform"] == "cnblogs"
        assert sc["title"] == "协议测试文章"
        assert sc["truncated"] is True
        assert sc["next_offset"] == 500
        assert sc["returned_chars"] == 500
        # 正文只在 content[0].text 出现，structured_content 绝不重复塞正文（规格书设计亮点）
        assert "content_markdown" not in sc and "markdown" not in sc
        text = res.content[0].text
        assert "协议测试文章" in text and "offset=500" in text



async def test_fetch_article_offset_continuation(client):
    async with client() as c:
        url = "https://www.cnblogs.com/foo/p/2.html"
        r1 = await c.call_tool("fetch_article", {"url": url, "max_chars": 500})
        r2 = await c.call_tool(
            "fetch_article", {"url": url, "max_chars": 500, "offset": r1.structured_content["next_offset"]}
        )
        assert r2.structured_content["offset"] == 500
        assert not r2.is_error



async def test_fetch_article_save_to_path(client, protocol_ctx):
    async with client() as c:
        target = protocol_ctx.settings.output_dir / "saved.md"
        res = await c.call_tool(
            "fetch_article",
            {"url": "https://www.cnblogs.com/foo/p/3.html", "save_to_path": str(target), "max_chars": 500},
        )
        assert res.structured_content["saved_path"] == str(target)
        assert target.is_file()
        assert target.read_text(encoding="utf-8").startswith("---")



async def test_batch_structured_and_budget(client):
    async with client() as c:
        urls = [f"https://www.cnblogs.com/foo/p/{i}.html" for i in range(5)]
        res = await c.call_tool(
            "fetch_articles_batch",
            {"urls": urls, "max_chars_per_article": 500, "total_char_budget": 2000},
        )
        assert not res.is_error
        sc = res.structured_content
        assert sc["total"] == 5 and sc["succeeded"] == 5 and sc["failed"] == 0
        assert sc["budget_exhausted"] is True
        total_excerpt = sum(len(it["markdown_excerpt"].split("\n\n> [已截断")[0]) for it in sc["items"])
        assert total_excerpt <= 2000



async def test_search_cached_structured(client):
    async with client() as c:
        res = await c.call_tool("search_cached_articles", {"limit": 5})
        assert not res.is_error
        sc = res.structured_content
        assert "total_matched" in sc and "by_platform" in sc and "items" in sc


# ---------------------------------------------------------------- ToolError
async def test_tool_error_invalid_url(client):
    async with client() as c:
        res = await c.call_tool("fetch_article", {"url": "file:///C:/secret"})
        assert res.is_error
        assert "http/https" in res.content[0].text
        assert "Traceback" not in res.content[0].text



async def test_tool_error_private_network(client):
    async with client() as c:
        res = await c.call_tool("fetch_article", {"url": "http://169.254.169.254/meta"})
        assert res.is_error
        assert "内网" in res.content[0].text or "安全" in res.content[0].text



async def test_tool_error_wechat_album(client):
    async with client() as c:
        res = await c.call_tool(
            "fetch_article", {"url": "https://mp.weixin.qq.com/mp/appmsgalbum?album_id=1"}
        )
        assert res.is_error and "合集" in res.content[0].text



async def test_tool_error_juejin_no_id(client):
    async with client() as c:
        res = await c.call_tool("fetch_article", {"url": "https://juejin.cn/user/123"})
        assert res.is_error and "掘金" in res.content[0].text



async def test_tool_error_unknown_export_task(client):
    async with client() as c:
        res = await c.call_tool("get_export_task", {"task_id": "nonexist"})
        assert res.is_error and "不存在" in res.content[0].text



async def test_tool_error_path_traversal(client, protocol_ctx):
    async with client() as c:
        evil = protocol_ctx.settings.output_dir.parent / "evil.md"
        res = await c.call_tool(
            "fetch_article",
            {"url": "https://www.cnblogs.com/foo/p/9.html", "save_to_path": str(evil)},
        )
        assert res.is_error and "白名单" in res.content[0].text
        assert not evil.exists()



async def test_validation_error_out_of_range(client):
    async with client() as c:
        # Pydantic 入参校验：max_chars 超上限
        res = await c.call_tool(
            "fetch_article", {"url": "https://www.cnblogs.com/foo/p/1.html", "max_chars": 999999}
        )
        assert res.is_error


# ---------------------------------------------------------------- Resources & Prompts
async def test_resources(client):
    async with client() as c:
        resources = await c.list_resources()
        uris = {str(r.uri) for r in resources.resources}
        assert uris == {
            "blogdistiller://platforms",
            "blogdistiller://cache/stats",
            "blogdistiller://activation/qrcode",
        }
        import json

        r1 = await c.read_resource("blogdistiller://platforms")
        data = json.loads(r1.contents[0].text)
        assert len(data) == 12
        r2 = await c.read_resource("blogdistiller://cache/stats")
        stats = json.loads(r2.contents[0].text)
        assert "total_cached" in stats
        # 激活二维码资源：PNG 二进制完整可读
        r3 = await c.read_resource("blogdistiller://activation/qrcode")
        blob_item = r3.contents[0]
        assert blob_item.mime_type == "image/png"
        import base64
        blob = base64.b64decode(blob_item.blob)
        assert blob[:8] == b"\x89PNG\r\n\x1a\n" and len(blob) > 10000



async def test_prompts(client):
    async with client() as c:
        prompts = await c.list_prompts()
        names = {p.name for p in prompts.prompts}
        assert names == {"research_blogger", "archive_to_knowledge_base"}
        pr = await c.get_prompt("research_blogger", {"target": "https://blog.csdn.net/foo", "topic": "AI"})
        text = pr.messages[0].content.text
        assert "list_author_articles" in text and "AI" in text
        pr2 = await c.get_prompt("archive_to_knowledge_base", {"target": "https://www.zhihu.com/people/x"})
        text2 = pr2.messages[0].content.text
        assert "start_export_task" in text2 and "check_auth_status" in text2