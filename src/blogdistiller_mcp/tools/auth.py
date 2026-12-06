"""Tools 8/9: check_auth_status, sync_platform_auth（严格脱敏）。"""

from __future__ import annotations

from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from ..context import AppContext
from ..schemas import AuthStatusBatchResult, PlatformAuthStatus


def register(mcp: MCPServer, ctx: AppContext) -> None:
    @mcp.tool(
        name="check_auth_status",
        description=(
            "检查知乎/微博/微信的本地登录态是否有效（只返回脱敏状态，绝不回显 Cookie/Token）。"
            "知乎全量主页、微博长文与深翻页需要登录态。"
        ),
        annotations=ToolAnnotations(
            title="检查平台本地登录态",
            readOnlyHint=True, destructiveHint=False,
            idempotentHint=True, openWorldHint=True,
        ),
    )
    async def check_auth_status(
        platform: Annotated[Literal["zhihu", "weibo", "wechat", "all"], Field(description="待检查的平台")] = "all",
    ) -> AuthStatusBatchResult:
        if ctx.auth_service is None:
            raise ToolError("鉴权服务未初始化（引擎未加载），请检查 BLOGDISTILLER_REPO_PATH 配置")
        if platform == "all":
            statuses = await ctx.auth_service.check_all()
        else:
            statuses = [await ctx.auth_service.check(platform)]
        return AuthStatusBatchResult(statuses=statuses)

    @mcp.tool(
        name="sync_platform_auth",
        description=(
            "同步或重置平台本地登录态。qr_login 弹本机浏览器窗口扫码（首选推荐，优先复用本机 Edge/Chrome 无需安装 Chromium，"
            "单次等待最长 45s 防客户端超时，超时后窗口保持打开最长 3 分钟并在扫完后自动保存）；"
            "sync_browser 从本机浏览器解密同步（仅 Windows，新版浏览器加密大概率失败，仅用户明确要求时用，失败一次立即转扫码）；"
            "logout 清除本地凭证。所有返回均脱敏。调用前请征得用户同意。"
        ),
        annotations=ToolAnnotations(
            title="同步或重置平台本地登录态（扫码优先）",
            readOnlyHint=False, destructiveHint=False,
            idempotentHint=False, openWorldHint=True,
        ),
    )
    async def sync_platform_auth(
        platform: Annotated[Literal["zhihu", "weibo"], Field(description="支持知乎与微博的官方扫码登录（推荐）与注销")],
        method: Annotated[Literal["qr_login", "sync_browser", "logout"], Field(description="qr_login 弹本机浏览器窗口扫码（推荐，复用系统 Edge/Chrome）；sync_browser 从本机浏览器解密同步（仅用户明确要求时用，失败一次转扫码）；logout 清除本地凭证")] = "qr_login",
    ) -> PlatformAuthStatus:
        if ctx.auth_service is None:
            raise ToolError("鉴权服务未初始化（引擎未加载），请检查 BLOGDISTILLER_REPO_PATH 配置")
        return await ctx.auth_service.sync(platform, method)