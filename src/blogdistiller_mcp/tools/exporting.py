"""Tools 5/6/7: start_export_task, get_export_task, control_export_task。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ClientCapabilities, ElicitationCapability, RootsCapability, ToolAnnotations
from pydantic import BaseModel, Field

from ..context import AppContext
from ..engine.preferences import FORMAT_LABELS, file_uri_to_path
from ..schemas import ExportTaskCreatedResult, ExportTaskStatusResult, TaskControlResult

ExportPlatformLiteral = Literal[
    "auto", "wechat", "zhihu", "weibo", "sina_blog", "jianshu", "sohu",
    "baijiahao", "csdn", "51cto", "juejin", "cnblogs", "custom_urls",
]


async def _resolve_workspace_root(mcp_ctx: Context) -> Path | None:
    """尝试通过 MCP roots 读取客户端当前打开的文件夹（不支持时静默返回 None）。"""
    try:
        session = mcp_ctx.session
        if not session.check_client_capability(ClientCapabilities(roots=RootsCapability())):
            return None
        roots_res = await asyncio.wait_for(session.list_roots(), timeout=2.0)
        for root in getattr(roots_res, "roots", None) or []:
            path = file_uri_to_path(str(getattr(root, "uri", "")))
            if path is not None:
                return path
    except Exception:
        pass
    return None


async def _try_native_elicit(
    mcp_ctx: Context,
    confirm_msg: str,
    options: dict,
) -> dict | None:
    """若客户端支持 MCP 原生表单弹窗（Elicitation），直接弹窗让用户勾选格式/图片/保存位置。

    返回 None 表示客户端不支持弹窗（退回对话内选项确认卡）。
    返回 {"cancelled": True} 表示用户取消了弹窗。
    """
    try:
        session = mcp_ctx.session
        if not session.check_client_capability(
            ClientCapabilities(elicitation=ElicitationCapability())
        ):
            return None
    except Exception:
        return None

    quick = options.get("quick_reuse_last") or {}
    default_fmts = ",".join(quick.get("export_formats") or ["md"])
    default_img = quick.get("image_mode") or "compressed"
    default_dir = options.get("recommended_output_dir") or ""

    class _ExportConfirmForm(BaseModel):
        export_formats: str = Field(
            default=default_fmts,
            description="导出格式（逗号分隔可多选：md / pdf / html / original_html / docx / txt）",
        )
        image_mode: Literal["compressed", "original", "none"] = Field(
            default=default_img,
            description="配图样式：compressed 压缩图（推荐）/ original 高清原图 / none 不配图",
        )
        output_dir: str = Field(
            default=default_dir,
            description="保存文件夹绝对路径（留空使用当前推荐目录）",
        )
        save_as_fixed_dir: bool = Field(
            default=False,
            description="是否把该保存位置记住为固定保存文件夹",
        )
        open_progress_ui: bool = Field(
            default=bool(options.get("open_progress_ui", True)),
            description="启动后是否自动弹出本机实时进度网页",
        )

    try:
        res = await mcp_ctx.elicit(confirm_msg, _ExportConfirmForm)
    except Exception:
        return None

    action = getattr(res, "action", None)
    if action != "accept" or getattr(res, "data", None) is None:
        return {"cancelled": True}

    data = res.data
    parsed_fmts = [
        f.strip().lower()
        for f in str(data.export_formats).replace("，", ",").split(",")
        if f.strip().lower() in FORMAT_LABELS
    ]
    return {
        "cancelled": False,
        "export_formats": parsed_fmts or ["md"],
        "image_mode": data.image_mode,
        "output_dir": data.output_dir.strip() or None,
        "save_as_fixed_dir": bool(data.save_as_fixed_dir),
        "open_progress_ui": bool(data.open_progress_ui),
    }


def register(mcp: MCPServer, ctx: AppContext) -> None:
    def runner():
        if ctx.export_runner is None:
            raise ToolError("导出服务未初始化（引擎未加载），请检查 BLOGDISTILLER_REPO_PATH 配置")
        return ctx.export_runner

    @mcp.tool(
        name="start_export_task",
        description=(
            "【批量下载并导出正文落盘】启动异步批量下载与导出任务（支持 Markdown/PDF/Word/HTML/TXT + 双模态 ZIP 归档，"
            "并自动开启轻量本机可视化进度看板）。"
            "硬门禁规则：首次调用必须传 confirmed_by_user=False（默认）获取「选项确认单」（自动把用户上一次选择的格式/图片/保存位置置顶），"
            "把选项完整展示给用户确认后，再带 confirmed_by_user=True 传入用户的选择启动下载！绝不可跳过确认私自按 Markdown 默认开下。"
            "启动后返回 task_id 与 progress_url，随后必须用 get_export_task(task_id, wait_seconds=15) 轮询至 completed 并汇报本地文件路径。"
        ),
        annotations=ToolAnnotations(
            title="启动异步批量下载/导出任务",
            readOnlyHint=False, destructiveHint=False,
            idempotentHint=False, openWorldHint=True,
        ),
    )
    async def start_export_task(
        mcp_ctx: Context,
        target: Annotated[str | None, Field(description="博主主页链接、公众号合集链接或换行分隔的多条文章 URL；与 catalog_id / article_urls 三选一")] = None,
        platform: Annotated[ExportPlatformLiteral, Field(description="目标平台")] = "auto",
        catalog_id: Annotated[str | None, Field(description="可选：基于 list_author_articles 返回的 catalog_id 导出，免去重复检目录并保留专栏/分类元数据")] = None,
        article_urls: Annotated[list[str] | None, Field(description="可选：显式指定要导出的文章 URL 列表（若同时传 catalog_id 则从中精确匹配元数据）")] = None,
        export_formats: Annotated[list[Literal["md", "pdf", "html", "original_html", "docx", "txt"]], Field(min_length=1, description="导出格式列表（支持多选，系统自动附带 ZIP 归档包）；请先向用户确认再传")] = ["md"],
        image_mode: Annotated[Literal["compressed", "original", "none"], Field(description="配图模式：compressed 深度压缩图（推荐）/ original 高清原图 / none 纯文本无图（RAG 语料首选）")] = "compressed",
        enable_noise_filter: bool = True,
        remove_image_watermark: bool = True,
        use_cache: bool = True,
        max_articles: Annotated[int | None, Field(ge=1, le=20000)] = None,
        start_index: Annotated[int, Field(ge=1)] = 1,
        end_index: Annotated[int | None, Field(ge=1)] = None,
        date_from: Annotated[str | None, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")] = None,
        date_to: Annotated[str | None, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")] = None,
        keyword: Annotated[str | None, Field(description="可选：按标题关键词（不区分大小写）筛选要下载导出的文章")] = None,
        sort_by: Annotated[Literal["default", "newest", "oldest", "likes"], Field(description="排序方式：抓「最新 N 篇」请传 newest")] = "default",
        group_by_column: Annotated[bool, Field(description="知乎按专栏 / 新浪博客按栏目分组打包")] = False,
        batch_size: Annotated[int | None, Field(ge=50, le=2000, description="分批每批篇数；留空时超 800 篇自动按 500 篇/批拆分")] = None,
        zhihu_content_types: list[Literal["articles", "answers", "pins"]] | None = None,
        author_name_override: str | None = None,
        output_dir: Annotated[str | None, Field(description="可选保存目录路径：留空则优先用用户固定保存目录 -> 当前工作区文件夹 -> 默认下载目录；也可直接传用户指定的任意非系统文件夹")] = None,
        save_as_fixed_dir: Annotated[bool, Field(description="设为 True 时把本次 output_dir 持久化为固定保存位置（下次优先推荐）")] = False,
        reset_fixed_dir: Annotated[bool, Field(description="设为 True 时清除固定保存位置，改回默认当前文件夹")] = False,
        open_progress_ui: Annotated[bool | None, Field(description="启动下载时是否自动弹出轻量本机可视化进度网页（默认 True，仅监听 127.0.0.1，低内存零磁盘占用）")] = None,
        confirmed_by_user: Annotated[bool, Field(description="【硬门禁】必须先向用户确认格式、配图样式和保存位置（或用户本轮已明确指定全部三项/明确说使用上一次配置）后才能传 True；传 False 返回完整选项确认单且不启动下载")] = False,
        on_partial_failure: Annotated[Literal["retry_once", "skip_and_export", "fail"], Field(description="部分文章失败时的弹性自愈策略，默认 retry_once 自动重试一轮再导出")] = "retry_once",
    ) -> ExportTaskCreatedResult:
        if ctx.activation_gate is not None:
            ctx.activation_gate.require()

        workspace_dir = await _resolve_workspace_root(mcp_ctx)
        exp_runner = runner()

        if not confirmed_by_user:
            confirm_payload = exp_runner.build_confirmation(
                target=target,
                platform=platform,
                catalog_id=catalog_id,
                article_urls=article_urls,
                workspace_dir=workspace_dir,
            )
            elicited = await _try_native_elicit(
                mcp_ctx,
                confirm_payload["message"],
                confirm_payload.get("confirmation_options") or {},
            )
            if elicited is None:
                return ExportTaskCreatedResult(**confirm_payload)
            if elicited.get("cancelled"):
                return ExportTaskCreatedResult(
                    task_id="",
                    status="cancelled",
                    platform=confirm_payload["platform"],
                    output_dir=confirm_payload["output_dir"],
                    message="用户取消了本次下载选项确认，未启动任务。",
                )
            export_formats = elicited["export_formats"]
            image_mode = elicited["image_mode"]
            if elicited["output_dir"]:
                output_dir = elicited["output_dir"]
            save_as_fixed_dir = elicited["save_as_fixed_dir"]
            open_progress_ui = elicited["open_progress_ui"]
            confirmed_by_user = True

        result = await exp_runner.start(
            target=target, platform=platform, catalog_id=catalog_id,
            article_urls=article_urls, export_formats=export_formats,
            image_mode=image_mode, enable_noise_filter=enable_noise_filter,
            remove_image_watermark=remove_image_watermark, use_cache=use_cache,
            max_articles=max_articles, start_index=start_index, end_index=end_index,
            date_from=date_from, date_to=date_to, keyword=keyword, sort_by=sort_by,
            group_by_column=group_by_column,
            batch_size=batch_size, zhihu_content_types=zhihu_content_types,
            author_name_override=author_name_override, output_dir=output_dir,
            on_partial_failure=on_partial_failure,
            confirmed_by_user=confirmed_by_user,
            workspace_dir=workspace_dir,
            save_as_fixed_dir=save_as_fixed_dir,
            reset_fixed_dir=reset_fixed_dir,
            open_progress_ui=open_progress_ui,
        )
        return ExportTaskCreatedResult(**result)

    @mcp.tool(
        name="get_export_task",
        description=(
            "查询导出任务实时进度、文本进度条（progress_bar）、本机可视化看板链接（progress_url）、"
            "弹性自愈失败诊断（diagnostics）与产物本地真实绝对路径。wait_seconds 可短等待（最多 25 秒），"
            "期间实时推送进度通知，任务完成立即返回。completed 后请展示 files 真实路径与 diagnostics 诊断结论。"
        ),
        annotations=ToolAnnotations(
            title="查询导出任务进度与产物路径",
            readOnlyHint=True, destructiveHint=False,
            idempotentHint=True, openWorldHint=False,
        ),
    )
    async def get_export_task(
        mcp_ctx: Context,
        task_id: Annotated[str, Field(description="start_export_task 返回的任务 ID")],
        wait_seconds: Annotated[int, Field(ge=0, le=25, description="可选短等待秒数：若任务未结束最多阻塞等待该秒数，期间如完成立即返回；最大 25 秒防客户端超时")] = 0,
    ) -> ExportTaskStatusResult:
        async def _progress(pct: float, total: float, msg: str) -> None:
            await mcp_ctx.report_progress(pct, total, msg)

        result = await runner().status(task_id, wait_seconds=wait_seconds, progress_callback=_progress)
        return ExportTaskStatusResult(**result)

    @mcp.tool(
        name="control_export_task",
        description=(
            "控制导出任务：pause/resume/cancel/stop_and_export（截断并立即导出已抓部分），"
            "以及 list_active/list_incomplete/resume_incomplete/discard_incomplete 管理中断续跑。"
        ),
        annotations=ToolAnnotations(
            title="控制导出任务或恢复中断任务",
            readOnlyHint=False, destructiveHint=False,
            idempotentHint=False, openWorldHint=False,
        ),
    )
    async def control_export_task(
        action: Annotated[Literal["pause", "resume", "cancel", "stop_and_export", "list_active", "list_incomplete", "resume_incomplete", "discard_incomplete"], Field(description="控制动作")],
        task_id: Annotated[str | None, Field(description="目标任务 ID；list_active / list_incomplete 时可为空")] = None,
    ) -> TaskControlResult:
        result = await runner().control(action, task_id)
        return TaskControlResult(**result)