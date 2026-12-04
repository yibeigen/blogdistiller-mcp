"""全部 Tool 的 Pydantic 出参/子结构模型（规格书第 5 节，铁律 7）。

所有结构化工具返回值必须使用强类型模型，mcp==2.3.0 才会填充 structured_content。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


# ---------------------------------------------------------------- Tool 1
class PlatformCapability(BaseModel):
    id: str
    name: str
    category: str
    supports_single_article: bool
    supports_author_catalog: bool
    requires_playwright: bool
    auth_requirement: Literal["none", "optional", "recommended_for_catalog"]
    url_examples: list[str]
    notes: str


class EnvironmentStatus(BaseModel):
    engine_loaded: bool
    playwright_available: bool
    data_dir: str
    output_dir: str
    cached_articles_count: int
    #: 上游引擎根目录（未探测到为空字符串）
    repo_path: str = ""
    #: 引擎不可用时的具体原因，便于 Agent 直接按提示修复
    engine_error: str | None = None
    #: 已加载的引擎模块数（engine_loaded=false 时通常为 0）
    engine_modules: int = 0


class PlatformMatrixResult(BaseModel):
    platforms: list[PlatformCapability]
    environment: EnvironmentStatus


# ---------------------------------------------------------------- Tool 2
class ArticleFetchMetadata(BaseModel):
    url: str
    platform: str
    title: str
    author: str
    publish_time: str
    tags: list[str]
    category: str | None = None
    content_type: str | None = None
    column_title: str | None = None
    image_count: int
    images: list[str] = Field(description="最多返回前 50 张")
    total_chars: int
    returned_chars: int
    offset: int
    truncated: bool
    next_offset: int | None = None
    from_cache: bool
    saved_path: str | None = None


# ---------------------------------------------------------------- Tool 3
class BatchArticleItem(BaseModel):
    url: str
    platform: str
    status: Literal["success", "failed"]
    title: str = ""
    author: str = ""
    publish_time: str = ""
    total_chars: int = 0
    truncated: bool = False
    from_cache: bool = False
    markdown_excerpt: str = ""
    error_reason: str | None = None


class BatchFetchResult(BaseModel):
    total: int
    succeeded: int
    failed: int
    budget_exhausted: bool
    items: list[BatchArticleItem]


# ---------------------------------------------------------------- Tool 4
class CatalogArticleEntry(BaseModel):
    index: int = Field(description="在当前过滤结果中的 1-based 序号")
    id: str
    title: str
    url: str
    publish_time: str = ""
    content_type: str | None = None
    column_title: str | None = None
    like_count: int | None = None


class CatalogPageResult(BaseModel):
    catalog_id: str
    platform: str
    author: str
    category_name: str | None = None
    declared_count: int | None = None
    total_discovered: int
    total_filtered: int
    truncated: bool
    explanation: str | None = None
    page: int
    page_size: int
    total_pages: int
    has_more: bool
    items: list[CatalogArticleEntry]


class CatalogLinksExportResult(BaseModel):
    """链接清单导出结果（对齐桌面端「仅链接 / 标题+链接」，零网络）。"""

    file_path: str
    file_size_bytes: int
    mode: str
    total_links: int
    author: str
    platform: str
    message: str


# ---------------------------------------------------------------- Tool 5
class ExportTaskCreatedResult(BaseModel):
    task_id: str
    status: str
    platform: str
    output_dir: str
    message: str


# ---------------------------------------------------------------- Tool 6
class ExportedFileInfo(BaseModel):
    format_key: str = Field(description='"md", "pdf", "zip", "zip_batch_1" 等')
    file_path: str = Field(description="本机真实绝对路径")
    size_bytes: int


class FailedArticleSummary(BaseModel):
    title: str
    url: str
    error_reason: str


class ExportTaskStatusResult(BaseModel):
    task_id: str
    platform: str
    author_name: str
    status: str
    progress_percent: float
    total_articles: int
    current_article_index: int
    current_article_title: str
    succeeded_count: int
    failed_count: int
    failed_samples: list[FailedArticleSummary] = Field(description="最多返回前 20 条失败样例")
    message: str
    error_message: str | None = None
    output_dir: str
    files: list[ExportedFileInfo]
    created_at: str
    completed_at: str | None = None


# ---------------------------------------------------------------- Tool 7
class TaskControlResult(BaseModel):
    ok: bool
    action: str
    task_id: str | None = None
    message: str
    tasks: list[dict[str, Any]] = Field(default_factory=list)


# ---------------------------------------------------------------- Tool 8/9
class PlatformAuthStatus(BaseModel):
    """安全约束：严禁包含 cookie/token/z_c0/SUB 等任何凭据明文！"""

    platform: str
    authenticated: bool
    username: str | None = None
    message: str
    next_step_hint: str | None = None


class AuthStatusBatchResult(BaseModel):
    statuses: list[PlatformAuthStatus]


# ---------------------------------------------------------------- Tool 10
class CachedArticleSummary(BaseModel):
    url: str
    title: str
    author: str
    platform: str
    publish_time: str
    cached_at: str
    chars_count: int
    summary: str = Field(description="前 200 字摘要")


class CacheSearchResult(BaseModel):
    total_matched: int
    total_cached: int
    by_platform: dict[str, int]
    items: list[CachedArticleSummary]


# ---------------------------------------------------------------- Tool 11（激活）
class ActivationResult(BaseModel):
    """安全约束：绝不回显口令本体。"""

    activated: bool
    message: str
    shared_with_desktop: bool = Field(description="激活状态是否与博萃桌面客户端共享同一文件")