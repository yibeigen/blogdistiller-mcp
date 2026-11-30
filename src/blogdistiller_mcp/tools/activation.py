"""Tool 11: activate_software（一次性激活，与桌面客户端口令互通）。"""

from __future__ import annotations

from typing import Annotated

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from ..context import AppContext
from ..schemas import ActivationResult


def register(mcp: MCPServer, ctx: AppContext) -> None:
    @mcp.tool(
        name="activate_software",
        description=(
            "一次性激活博萃批量检索与导出功能（永久有效，与桌面客户端共享激活状态）。"
            "口令免费获取：微信公众号【艺杯羹】后台发送「文章」。"
            "已在桌面客户端激活过的用户无需调用本工具。单篇抓取/批量阅读/缓存检索不需要激活。"
        ),
        annotations=ToolAnnotations(
            title="激活软件（一次验证永久有效）",
            readOnlyHint=False, destructiveHint=False,
            idempotentHint=True, openWorldHint=False,
        ),
    )
    async def activate_software(
        code: Annotated[str, Field(description="4 位激活口令（公众号【艺杯羹】回复「文章」免费获取）")],
    ) -> ActivationResult:
        if ctx.activation_gate is None:
            raise ToolError("激活服务未初始化")
        if ctx.activation_gate.is_activated():
            return ActivationResult(
                activated=True,
                message="软件已处于激活状态（可能与桌面客户端共享），无需重复激活。",
                shared_with_desktop=True,
            )
        ctx.activation_gate.activate(code)
        return ActivationResult(
            activated=True,
            message="🎉 激活成功！批量检索与导出特权已永久解锁，激活状态已保存并与桌面客户端共享。",
            shared_with_desktop=True,
        )