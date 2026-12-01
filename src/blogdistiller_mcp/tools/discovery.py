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
        description=(
            "列出博萃支持的 11+1 平台能力矩阵与本机环境状态。"
            "判断安装是否可用必须看 environment.engine_loaded（false 表示抓取不可用，"
            "原因见 environment.engine_error）；platforms 是静态能力表，"
            "引擎未安装时同样返回 12 个平台，不能作为可用性依据。"
        ),
        annotations=ToolAnnotations(
            title="列出支持平台与环境状态",
            readOnlyHint=True, destructiveHint=False,
            idempotentHint=True, openWorldHint=False,
        ),
    )
    async def list_platforms() -> PlatformMatrixResult:
        # 主动触发一次加载：让引擎缺失/损坏在环境状态里直接可见，
        # 而不是等 Agent 调抓取工具时才失败。
        engine_error: str | None = ctx.loader.last_error
        if not ctx.loader.loaded:
            try:
                ctx.loader.load()
                engine_error = None
            except Exception as exc:  # noqa: BLE001 - 状态查询不应抛出
                engine_error = str(exc)
        repo_path = ctx.settings.repo_path
        return PlatformMatrixResult(
            platforms=PLATFORM_CAPABILITIES,
            environment=EnvironmentStatus(
                engine_loaded=ctx.loader.loaded,
                playwright_available=ctx.loader.playwright_available(),
                data_dir=str(ctx.settings.data_dir),
                output_dir=str(ctx.settings.output_dir),
                cached_articles_count=ctx.cache_service.count(),
                repo_path=str(repo_path) if repo_path else "",
                engine_error=engine_error,
                engine_modules=len(ctx.loader.modules),
            ),
        )