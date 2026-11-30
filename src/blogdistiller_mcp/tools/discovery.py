"""Tool 1: list_platforms（规格书 5.2）。"""

from __future__ import annotations

from typing import Annotated

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from ..context import AppContext
from ..engine.platform_matrix import PLATFORM_CAPABILITIES
from ..schemas import EnvironmentStatus, PlatformMatrixResult


def register(mcp: MCPServer, ctx: AppContext) -> None:
    @mcp.tool(
        name="list_platforms",
        description="列出博萃支持的 11+1 平台能力矩阵与本机环境状态（引擎加载、Playwright、缓存统计）",
        annotations=ToolAnnotations(
            title="列出支持平台与环境状态",
            readOnlyHint=True, destructiveHint=False,
            idempotentHint=True, openWorldHint=False,
        ),
    )
    async def list_platforms() -> PlatformMatrixResult:
        return PlatformMatrixResult(
            platforms=PLATFORM_CAPABILITIES,
            environment=EnvironmentStatus(
                engine_loaded=ctx.loader.loaded,
                playwright_available=ctx.loader.playwright_available(),
                data_dir=str(ctx.settings.data_dir),
                output_dir=str(ctx.settings.output_dir),
                cached_articles_count=ctx.cache_service.count(),
            ),
        )