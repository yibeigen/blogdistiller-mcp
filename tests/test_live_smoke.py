"""Milestone 4：真实联网冒烟测试（@pytest.mark.live，默认跳过）。

运行方式：pytest -m live tests/test_live_smoke.py
至少验证 3 个免登录平台（CSDN / 掘金 / 博客园 / 微信公众号）单篇抓取与 MD 导出落盘。
需要 BLOGDISTILLER_REPO_PATH 指向真实上游仓库（或使用默认探测路径）。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from blogdistiller_mcp.config import Settings
from blogdistiller_mcp.context import AppContext

pytestmark = pytest.mark.live

#: 已实测验证的公开免登录样例文章（2026-11-30 实测通过；失效时可替换）
LIVE_URLS = {
    "csdn": "https://blog.csdn.net/weixin_34652797/article/details/171257835",
    "juejin": "https://juejin.cn/post/6844903988542849032",
    "cnblogs": "https://www.cnblogs.com/skywang12345/p/3603935.html",
}


@pytest.fixture(scope="module")
def live_ctx(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("live")
    settings = Settings.from_env()
    settings.data_dir = tmp / "data"
    settings.output_dir = tmp / "out"
    settings.allowed_output_roots = [settings.output_dir]
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.output_dir.mkdir(parents=True, exist_ok=True)
    ctx = AppContext.create(settings)
    ctx.loader.load()  # 需要真实上游引擎
    return ctx


@pytest.mark.parametrize("platform", ["csdn", "juejin", "cnblogs"])
async def test_live_single_fetch(live_ctx, platform):
    url = LIVE_URLS[platform]
    outcome = await live_ctx.fetcher.fetch(url, timeout_seconds=180.0)
    assert outcome.platform == platform
    assert outcome.title.strip(), "标题不得为空"
    assert len(outcome.markdown.strip()) > 100, "正文疑似空壳/被拦截"
    assert "抓取失败" not in outcome.markdown


async def test_live_fetch_and_md_export(live_ctx):
    """单篇抓取 + save_to_path MD 落盘（含 YAML Frontmatter）。"""
    url = LIVE_URLS["cnblogs"]
    outcome = await live_ctx.fetcher.fetch(url, timeout_seconds=180.0)
    target = live_ctx.settings.output_dir / "live_smoke.md"
    text, meta = live_ctx.fetcher.render_metadata(
        outcome, include_images=True, offset=0, max_chars=30000,
        save_to_path=str(target),
    )
    assert target.is_file()
    content = target.read_text(encoding="utf-8")
    assert content.startswith("---")
    assert outcome.title in content
    assert meta["saved_path"] == str(target)


async def test_live_cache_second_fetch_zero_network(live_ctx):
    url = LIVE_URLS["csdn"]
    first = await live_ctx.fetcher.fetch(url, timeout_seconds=180.0)
    second = await live_ctx.fetcher.fetch(url)
    assert second.from_cache is True
    assert second.markdown == first.markdown