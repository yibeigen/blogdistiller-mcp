"""Tool 4: list_author_articles（规格书 5.2）。"""

from __future__ import annotations

from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from ..context import AppContext
from ..schemas import CatalogPageResult

CatalogPlatformLiteral = Literal[
    "auto", "wechat", "zhihu", "weibo", "sina_blog", "jianshu", "sohu",
    "baijiahao", "csdn", "51cto", "juejin", "cnblogs",
]


def register(mcp: MCPServer, ctx: AppContext) -> None:
    @mcp.tool(
        name="list_author_articles",
        description=(
            "检索博主主页或微信公众号合集的文章目录（服务端分页缓存）。首次传 target 全量检索并返回 "
            "catalog_id；后续翻页/关键词筛选/排序只传 catalog_id，毫秒级零重复请求。"
            "大博主绝不整表灌入上下文，先看目录再按需精读或导出。"
        ),
        annotations=ToolAnnotations(
            title="检索博主或合集文章目录",
            readOnlyHint=True, destructiveHint=False,
            idempotentHint=True, openWorldHint=True,
        ),
    )
    async def list_author_articles(
        mcp_ctx: Context,
        target: Annotated[str | None, Field(description="博主主页 URL、博主 ID 或微信公众号合集链接；首次检索必填；翻页可省略并传 catalog_id")] = None,
        platform: Annotated[CatalogPlatformLiteral, Field(description="目标平台，默认 auto")] = "auto",
        catalog_id: Annotated[str | None, Field(description="复用上次检索的目录缓存 ID 进行翻页/筛选/排序，避免重复翻页请求")] = None,
        max_articles: Annotated[int | None, Field(ge=1, le=20000, description="最大检索篇数上限；不填表示尽量全量检索")] = None,
        zhihu_content_types: Annotated[list[Literal["articles", "answers", "pins"]] | None, Field(description="知乎专用：仅检索勾选类型")] = None,
        date_from: Annotated[str | None, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="起始日期 YYYY-MM-DD（含当天）")] = None,
        date_to: Annotated[str | None, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="结束日期 YYYY-MM-DD（含当天）")] = None,
        keyword: Annotated[str | None, Field(description="按标题关键词（不区分大小写）过滤目录")] = None,
        sort_by: Annotated[Literal["default", "newest", "oldest", "likes"], Field(description="排序方式")] = "default",
        page: Annotated[int, Field(ge=1, description="页码，从 1 开始")] = 1,
        page_size: Annotated[int, Field(ge=1, le=200, description="每页返回条数，默认 50")] = 50,
    ) -> CatalogPageResult:
        if ctx.activation_gate is not None:
            ctx.activation_gate.require()
        service = ctx.catalog_store
        if service is None:
            raise ToolError("目录检索服务未初始化（引擎未加载），请检查 BLOGDISTILLER_REPO_PATH 配置")

        if catalog_id:
            record = service.get_record(catalog_id)
        elif target:
            async def hook(count: int, total: int, msg: str) -> None:
                await mcp_ctx.report_progress(float(count), float(total) if total else None, msg)

            record = await service.discover(
                target, platform,
                max_articles=max_articles,
                zhihu_content_types=zhihu_content_types,
                progress_hook=hook,
            )
        else:
            raise ToolError("首次检索必须提供 target（博主主页/合集链接），或传 catalog_id 复用已有目录")

        result = service.page(
            record, date_from=date_from, date_to=date_to, keyword=keyword,
            sort_by=sort_by, page=page, page_size=page_size,
        )
        return CatalogPageResult(**result)