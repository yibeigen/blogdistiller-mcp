"""Tools 5/6/7: start_export_task, get_export_task, control_export_task。"""

from __future__ import annotations

from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from ..context import AppContext
from ..schemas import ExportTaskCreatedResult, ExportTaskStatusResult, TaskControlResult

ExportPlatformLiteral = Literal[
    "auto", "wechat", "zhihu", "weibo", "sina_blog", "jianshu", "sohu",
    "baijiahao", "csdn", "51cto", "juejin", "cnblogs", "custom_urls",
]


def register(mcp: MCPServer, ctx: AppContext) -> None:
    def runner():
        if ctx.export_runner is None:
            raise ToolError("导出服务未初始化（引擎未加载），请检查 BLOGDISTILLER_REPO_PATH 配置")
        return ctx.export_runner

    @mcp.tool(
        name="start_export_task",
        description=(
            "启动异步批量导出任务（Markdown/PDF/Word/HTML/TXT + 双模态 ZIP 归档）。长耗时任务立即返回 "
            "task_id，用 get_export_task 轮询。支持博主主页、微信合集、catalog_id 精选或显式 URL 列表。"
            "部分抓取失败按 on_partial_failure 自动决策，绝不挂起等待人工确认。"
        ),
        annotations=ToolAnnotations(
            title="启动异步批量导出任务",
            readOnlyHint=False, destructiveHint=False,
            idempotentHint=False, openWorldHint=True,
        ),
    )
    async def start_export_task(
        target: Annotated[str | None, Field(description="博主主页链接、公众号合集链接或换行分隔的多条文章 URL；与 catalog_id / article_urls 三选一")] = None,
        platform: Annotated[ExportPlatformLiteral, Field(description="目标平台")] = "auto",
        catalog_id: Annotated[str | None, Field(description="可选：基于 list_author_articles 返回的 catalog_id 导出，免去重复检目录并保留专栏/分类元数据")] = None,
        article_urls: Annotated[list[str] | None, Field(description="可选：显式指定要导出的文章 URL 列表（若同时传 catalog_id 则从中精确匹配元数据）")] = None,
        export_formats: Annotated[list[Literal["md", "pdf", "html", "original_html", "docx", "txt"]], Field(min_length=1, description="导出格式列表，默认仅 ['md'] 兼顾速度；系统始终自动附带双模态 ZIP 归档包")] = ["md"],
        image_mode: Annotated[Literal["compressed", "original", "none"], Field(description="配图模式：compressed 推荐压缩图 / original 高清原图 / none 纯文本无图（RAG 语料首选）")] = "compressed",
        enable_noise_filter: bool = True,
        remove_image_watermark: bool = True,
        use_cache: bool = True,
        max_articles: Annotated[int | None, Field(ge=1, le=20000)] = None,
        start_index: Annotated[int, Field(ge=1)] = 1,
        end_index: Annotated[int | None, Field(ge=1)] = None,
        date_from: Annotated[str | None, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")] = None,
        date_to: Annotated[str | None, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")] = None,
        group_by_column: Annotated[bool, Field(description="知乎按专栏 / 新浪博客按栏目分组打包")] = False,
        batch_size: Annotated[int | None, Field(ge=50, le=2000, description="分批每批篇数；留空时超 800 篇自动按 500 篇/批拆分")] = None,
        zhihu_content_types: list[Literal["articles", "answers", "pins"]] | None = None,
        author_name_override: str | None = None,
        output_dir: Annotated[str | None, Field(description="可选自定义保存目录（须在允许目录白名单内），留空使用默认导出目录")] = None,
        on_partial_failure: Annotated[Literal["skip_and_export", "retry_once", "fail"], Field(description="当部分文章抓取失败时的自动处理策略，防止挂起死锁")] = "skip_and_export",
    ) -> ExportTaskCreatedResult:
        if ctx.activation_gate is not None:
            ctx.activation_gate.require()
        result = await runner().start(
            target=target, platform=platform, catalog_id=catalog_id,
            article_urls=article_urls, export_formats=export_formats,
            image_mode=image_mode, enable_noise_filter=enable_noise_filter,
            remove_image_watermark=remove_image_watermark, use_cache=use_cache,
            max_articles=max_articles, start_index=start_index, end_index=end_index,
            date_from=date_from, date_to=date_to, group_by_column=group_by_column,
            batch_size=batch_size, zhihu_content_types=zhihu_content_types,
            author_name_override=author_name_override, output_dir=output_dir,
            on_partial_failure=on_partial_failure,
        )
        return ExportTaskCreatedResult(**result)

    @mcp.tool(
        name="get_export_task",
        description=(
            "查询导出任务进度与产物本地真实绝对路径。wait_seconds 可短等待（最多 25 秒），"
            "任务完成立即返回。completed 后 files 内含各格式文件路径与字节大小。"
        ),
        annotations=ToolAnnotations(
            title="查询导出任务进度与产物路径",
            readOnlyHint=True, destructiveHint=False,
            idempotentHint=True, openWorldHint=False,
        ),
    )
    async def get_export_task(
        task_id: Annotated[str, Field(description="start_export_task 返回的任务 ID")],
        wait_seconds: Annotated[int, Field(ge=0, le=25, description="可选短等待秒数：若任务未结束最多阻塞等待该秒数，期间如完成立即返回；最大 25 秒防客户端超时")] = 0,
    ) -> ExportTaskStatusResult:
        result = await runner().status(task_id, wait_seconds=wait_seconds)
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