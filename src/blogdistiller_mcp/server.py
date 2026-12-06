"""MCPServer 实例、lifespan、Resources、Prompts 与 Tool 注册（规格书 5.1/5.3）。"""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager

from mcp.server import MCPServer

from . import __version__
from .config import Settings
from .context import AppContext

logger = logging.getLogger("blogdistiller.server")

INSTRUCTIONS = (
    "博萃（BlogDistiller）本地优先多平台博文抓取、批量下载与归档工具，支持微信公众号、知乎、微博、"
    "简书、新浪博客、搜狐号、百家号、CSDN、掘金、博客园、51CTO 及通用网页。\n"
    "核心工作流（必须严格遵守）：\n"
    "1. 单篇/少量仅在对话内阅读（用户直接给出 1~20 条具体文章链接并要求「在对话里读/总结」，且不保存文件）：\n"
    "   - 读 1 篇调 fetch_article；读 2~20 篇具体文章链接调 fetch_articles_batch。\n"
    "   - 【严禁偷跑绕过导出流程】只要用户给出「博主主页/合集链接」或要求「抓取/下载/保存某博主的文章（无论 3 篇、5 篇还是全部，哪怕本地已有旧目录文件）」，\n"
    "     绝不许用 fetch_articles_batch 或 fetch_article 循环再自己调用编辑器/命令行写 .md 文件！\n"
    "     无论几篇（哪怕只要最新 5 篇），一律必须走第 3 条 start_export_task(..., confirmed_by_user=False) 先让用户选格式/图片/保存位置再导出落盘。\n"
    "2. 严格区分「看目录」与「批量下载正文」：\n"
    "   - list_author_articles【仅查目录，不下载正文】：返回文章标题/链接列表与 catalog_id。\n"
    "   - export_article_links【仅导出链接清单 TXT，不抓正文】：用户只要文章链接不要正文时调用（支持直接传 target 或复用 catalog_id；可选 titles_and_urls 标题+链接 / urls_only 纯链接）。\n"
    "   - start_export_task【真正批量下载并导出正文落盘】：下载博主/合集文章为 Markdown/PDF/Word/HTML/TXT + ZIP，启动后必须用 get_export_task(task_id, wait_seconds=15) 轮询直到 completed，并汇报 files 中的真实本地绝对路径。\n"
    "3. 批量下载/爬取博主必须先确认选项（硬门禁，绝不私自按默认 Markdown 开下）：\n"
    "   - 每次用户说「抓取/下载/导出/爬取博主」，即使已指定内容类型（如只要文章），只要用户未同时写全【格式、图片样式、保存位置】三项，\n"
    "     必须先调用 start_export_task(..., confirmed_by_user=False) 获取选项确认单（系统会自动把「使用上一次配置」排在第一位），把以下选项清晰列给用户选：\n"
    "     ⭐ 快捷选项：使用上一次配置（如存在历史记录，放最前面，一眼看懂）；\n"
    "     ① 导出格式 export_formats（桌面端 5 大格式必须全部列出，绝不可漏掉 HTML！若客户端弹窗每题限 4 个选项，必须在文字里补全第 5 个）：PDF 电子书 (pdf) / Markdown 知识库 (md) / 单文件离线网页 (html) / Word 文档 (docx) / 纯文本 TXT (txt)（可多选，自动附 ZIP）；或只要文章链接清单（走 export_article_links）；\n"
    "     ② 配图样式 image_mode：压缩图（推荐，深度压缩省体积）/ 高清原图 / 不配图（上次选择排第一）；\n"
    "     ③ 保存位置 output_dir：上次或固定保存位置优先，其次默认当前工作区文件夹，也可自由指定任意路径，并支持设为固定保存位置（save_as_fixed_dir=True）或改回当前文件夹（reset_fixed_dir=True）。\n"
    "   - 用户回复选择后，立即带 confirmed_by_user=True 启动下载，把返回的本机可视化进度看板链接（progress_url）与实时进度条（progress_bar）展示给用户，并轮询 get_export_task 至 completed。\n"
    "   - 弹性自愈：默认 on_partial_failure=retry_once 自动重试偶发失败；完成后务必阅读 diagnostics，若提示登录失效则引导扫码，若提示单篇风控/超时可主动帮用户用 fetch_article(url, force_refresh=True) 补抓。\n"
    "4. 知乎/微博登录态（扫码优先，禁走弯路）：\n"
    "   - 先调 check_auth_status。未登录时征得用户同意后直接调 sync_platform_auth(platform, method=\"qr_login\") 弹窗扫码（优先复用本机 Edge/Chrome，无需安装 Chromium 内核）。\n"
    "   - sync_browser 仅在用户明确要求同步浏览器时使用；失败一次立即转 qr_login，绝不反复重试。\n"
    "   - 严禁要求用户粘贴 Cookie；严禁为绕开登录/激活走匿名浏览或公开接口。\n"
    "5. 一次性免费激活：批量检索/导出链接/批量下载需一次性激活（与桌面端互通）；提示未激活时，读取 blogdistiller://activation/qrcode 展示公众号二维码，引导用户微信搜索公众号【艺杯羹】发「文章」免费领 4 位口令，再调 activate_software。单篇抓取与缓存检索无需激活。"
)


def build_server(settings: Settings | None = None, ctx: AppContext | None = None) -> MCPServer:
    """构建并注册全部 Tools / Resources / Prompts。ctx 可注入用于测试。"""
    if ctx is None:
        ctx = AppContext.create(settings or Settings.from_env())

    @asynccontextmanager
    async def app_lifespan(server: MCPServer):
        # stdio_server() 此时已接管原始 fd 1；引擎在 lifespan 内延迟加载（铁律 3）
        try:
            ctx.loader.load()
        except Exception as exc:
            # 引擎缺失不阻塞 server 启动：list_platforms / 缓存检索仍可用，
            # 抓取类工具调用时会抛出带修复建议的 ToolError
            logger.warning("上游引擎加载失败（抓取功能暂不可用）：%s", exc)
        # Milestone 2/3 服务始终实例化（未加载时调用会触发 load() 并抛出清晰 ToolError）
        from .engine.auth_service import AuthService
        from .engine.catalog_store import CatalogService
        from .engine.activation import ActivationGate

        if ctx.activation_gate is None:
            ctx.activation_gate = ActivationGate(ctx.settings)
        if ctx.catalog_store is None:
            ctx.catalog_store = CatalogService(ctx.settings, ctx.loader, ctx.router)
        if ctx.auth_service is None:
            ctx.auth_service = AuthService(ctx.loader)
        if ctx.export_runner is None:
            try:
                from .engine.export_runner import ExportRunner

                ctx.export_runner = ExportRunner(ctx.settings, ctx.loader, ctx)
            except ImportError:
                pass
        try:
            yield {"app": ctx}
        finally:
            if ctx.auth_service is not None:
                await ctx.auth_service.shutdown()
            if ctx.export_runner is not None:
                await ctx.export_runner.shutdown()

    mcp = MCPServer(
        name="blogdistiller-mcp",
        title="BlogDistiller · 博萃多平台文章抓取与知识归档引擎",
        version=__version__,
        instructions=INSTRUCTIONS,
        lifespan=app_lifespan,
    )

    from .tools import discovery, reading

    discovery.register(mcp, ctx)
    reading.register(mcp, ctx)

    # Milestone 2/3 工具（存在即注册，保持骨架阶段可运行）
    try:
        from .tools import catalog as catalog_tools  # type: ignore
        catalog_tools.register(mcp, ctx)
    except ImportError:
        pass
    try:
        from .tools import auth as auth_tools  # type: ignore
        auth_tools.register(mcp, ctx)
    except ImportError:
        pass
    try:
        from .tools import exporting as export_tools  # type: ignore
        export_tools.register(mcp, ctx)
    except ImportError:
        pass
    try:
        from .tools import activation as activation_tools  # type: ignore
        activation_tools.register(mcp, ctx)
    except ImportError:
        pass

    # ------------------------------------------------------------ Resources
    @mcp.resource(
        "blogdistiller://platforms",
        name="platforms",
        title="支持平台能力矩阵",
        mime_type="application/json",
    )
    async def platforms_resource() -> str:
        from .engine.platform_matrix import PLATFORM_CAPABILITIES

        return json.dumps(
            [p.model_dump(mode="json") for p in PLATFORM_CAPABILITIES], ensure_ascii=False
        )

    @mcp.resource(
        "blogdistiller://cache/stats",
        name="cache_stats",
        title="本地缓存文章统计",
        mime_type="application/json",
    )
    async def cache_stats_resource() -> str:
        return json.dumps(ctx.cache_service.stats(), ensure_ascii=False)

    @mcp.resource(
        "blogdistiller://activation/qrcode",
        name="activation_qrcode",
        title="公众号【艺杯羹】二维码（回复「文章」领激活口令）",
        mime_type="image/png",
    )
    async def activation_qrcode_resource() -> bytes:
        from pathlib import Path

        asset = Path(__file__).resolve().parent / "assets" / "wechat_qr.png"
        return asset.read_bytes()

    # ------------------------------------------------------------ Prompts
    @mcp.prompt(
        name="research_blogger",
        title="研究博主代表作",
        description="按目录检索 -> 挑选代表作 -> 批量精读 -> 结构化观点输出的工作流",
    )
    def research_blogger(target: str, topic: str = "") -> str:
        topic_line = f"围绕主题「{topic}」" if topic else ""
        return (
            f"请研究博主/合集：{target}\n"
            f"步骤：\n"
            f"1. 调用 list_author_articles(target=\"{target}\") 检索文章目录，了解规模与时间分布；\n"
            f"2. {topic_line}从目录中挑选 5~10 篇代表作（优先高赞/近期/标题相关）；\n"
            f"3. 用 fetch_articles_batch 批量抓取正文（超 20 篇分批），必要时对关键篇目用 "
            f"fetch_article 按 next_offset 续读全文；\n"
            f"4. 输出结构化总结：核心观点、方法论、代表性论据，每条附原文引用链接。"
        )

    @mcp.prompt(
        name="archive_to_knowledge_base",
        title="归档博主到本地知识库",
        description="检查登录态 -> 确认规模 -> 异步导出 -> 轮询落盘的工作流",
    )
    def archive_to_knowledge_base(target: str, output_dir: str = "", formats: str = "md") -> str:
        out_line = f"，output_dir=\"{output_dir}\"" if output_dir else ""
        return (
            f"请把博主/合集归档到本地知识库：{target}\n"
            f"步骤：\n"
            f"1. 若目标是知乎/微博，先调 check_auth_status 确认登录态，未登录时征求用户同意后 "
            f"sync_platform_auth；\n"
            f"2. 调 list_author_articles(target=\"{target}\") 确认文章规模；\n"
            f"3. 按用途选 image_mode：RAG 语料推荐 none（纯文本），阅读归档推荐 compressed；\n"
            f"4. 调 start_export_task(target=\"{target}\", export_formats={formats.split(',')}{out_line})；\n"
            f"5. 用 get_export_task(task_id, wait_seconds=15) 轮询直到 completed，"
            f"向用户汇报每个产物的本地真实绝对路径与文件大小。"
        )

    return mcp