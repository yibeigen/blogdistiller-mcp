"""export_article_links 回归：链接清单导出（对齐桌面端两个按钮，零网络）。

覆盖：
1. titles_and_urls / urls_only 两种模式的文件内容与条数；
2. 日期/关键词筛选生效；
3. 输出白名单：白名单外路径必须拒绝；
4. 目录不存在/过期时给出清晰 ToolError；
5. 筛选后为空时拒绝并提示放宽条件。
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from blogdistiller_mcp.config import Settings
from blogdistiller_mcp.engine.catalog_store import CatalogRecord, CatalogService


def _record(tmp_path: Path) -> CatalogRecord:
    return CatalogRecord(
        catalog_id="abcd1234efgh",
        platform="zhihu",
        target="https://www.zhihu.com/people/demo",
        author="演示博主",
        category_name=None,
        declared_count=3,
        truncated=False,
        explanation=None,
        articles=[
            {"id": "1", "title": "RAG 实战指南", "url": "https://zhuanlan.zhihu.com/p/1",
             "publish_time": "2026-01-15", "content_type": "articles"},
            {"id": "2", "title": "向量数据库选型", "url": "https://zhuanlan.zhihu.com/p/2",
             "publish_time": "2026-03-20", "content_type": "articles"},
            {"id": "3", "title": "旧文一篇", "url": "https://zhuanlan.zhihu.com/p/3",
             "publish_time": "2025-06-01", "content_type": "articles"},
        ],
        created_at=time.monotonic(),
    )


def _service(tmp_path: Path) -> CatalogService:
    settings = Settings(
        repo_path=None,
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "out",
        allowed_output_roots=[tmp_path / "out"],
    )
    svc = CatalogService(settings, loader=None, router=None)  # type: ignore[arg-type]
    svc.store.put(_record(tmp_path))
    return svc


def test_titles_and_urls_mode(tmp_path):
    svc = _service(tmp_path)
    result = svc.export_links(svc.get_record("abcd1234efgh"), mode="titles_and_urls")
    assert result["total_links"] == 3
    p = Path(result["file_path"])
    assert p.is_file() and p.parent == tmp_path / "out"
    text = p.read_text(encoding="utf-8")
    assert "1. RAG 实战指南" in text
    assert "https://zhuanlan.zhihu.com/p/2" in text
    assert result["file_size_bytes"] == p.stat().st_size


def test_urls_only_mode_and_keyword_filter(tmp_path):
    svc = _service(tmp_path)
    result = svc.export_links(
        svc.get_record("abcd1234efgh"), mode="urls_only", keyword="rag"
    )
    assert result["total_links"] == 1
    text = Path(result["file_path"]).read_text(encoding="utf-8")
    assert text.strip() == "https://zhuanlan.zhihu.com/p/1"


def test_date_filter(tmp_path):
    svc = _service(tmp_path)
    result = svc.export_links(
        svc.get_record("abcd1234efgh"), mode="urls_only", date_from="2026-01-01"
    )
    assert result["total_links"] == 2


def test_output_path_whitelist_rejected(tmp_path):
    svc = _service(tmp_path)
    with pytest.raises(ToolError, match="白名单"):
        svc.export_links(
            svc.get_record("abcd1234efgh"),
            output_path=str(tmp_path / "outside" / "links.txt"),
        )


def test_custom_output_path_inside_whitelist(tmp_path):
    svc = _service(tmp_path)
    dest = tmp_path / "out" / "sub" / "mylinks.txt"
    result = svc.export_links(
        svc.get_record("abcd1234efgh"), output_path=str(dest)
    )
    assert Path(result["file_path"]) == dest.resolve()
    assert dest.is_file()


def test_missing_catalog_raises(tmp_path):
    svc = _service(tmp_path)
    with pytest.raises(ToolError, match="不存在或已过期"):
        svc.get_record("no-such-id")


def test_empty_filter_rejected(tmp_path):
    svc = _service(tmp_path)
    with pytest.raises(ToolError, match="为空"):
        svc.export_links(svc.get_record("abcd1234efgh"), keyword="不存在的关键词xyz")