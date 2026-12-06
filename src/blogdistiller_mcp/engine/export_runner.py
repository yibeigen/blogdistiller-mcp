"""异步导出任务编排（规格书 4.6；铁律 6：自动化解 WAITING_CONFIRMATION 死锁）。

start_export_task -> get_export_task -> control_export_task 异步状态机。
每个 MCP 创建的任务有独立监控协程订阅 task_manager.subscribe()，
检测到 WAITING_CONFIRMATION 立即按 on_partial_failure 策略自动决策。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from mcp.server.mcpserver.exceptions import ToolError

from ..config import Settings
from ..logging_setup import suppress_stdout_to_stderr
from ..security import redact_secrets, validate_external_url, validate_output_path
from .loader import EngineLoader
from .preferences import (
    PreferenceStore,
    build_confirmation_summary,
    validate_user_chosen_output_dir,
)
from .progress_ui import (
    ProgressDashboardServer,
    compute_smooth_progress,
    diagnose_failures,
    render_text_progress_bar,
)

logger = logging.getLogger("blogdistiller.engine.export")

_TERMINAL_STATUSES = {"completed", "failed", "cancelled"}
_ACTIVE_STATUSES = {
    "pending", "fetching_list", "scraping_articles",
    "waiting_confirmation", "paused", "cleaning", "exporting",
}
_JUEJIN_POST_ID_RE = re.compile(r"juejin\.cn/post/(\d+)", re.I)
_JIANSHU_POST_ID_RE = re.compile(r"jianshu\.com/p/([0-9a-zA-Z]+)", re.I)


def _article_meta_from_url(url: str, index: int) -> dict[str, Any]:
    """为 article_urls 直传模式构造平台兼容的最小 article_meta（修掉掘金/简书假 ID 缺陷）。"""
    u = url.strip()
    m_jj = _JUEJIN_POST_ID_RE.search(u)
    if m_jj:
        return {"id": m_jj.group(1), "url": u}
    m_js = _JIANSHU_POST_ID_RE.search(u)
    if m_js:
        return {"id": m_js.group(1), "url": u}
    return {"id": f"mcp_{index}", "url": u}


def _detect_target_platform(target: str) -> str:
    """对齐上游 TaskManager._detect_platform：多条 URL 除微信多合集外一律归 custom_urls。"""
    from .router import detect_platform

    urls = re.findall(r'https?://[^\s,"\'<>]+', target or "")
    if len(urls) > 1:
        if all("weixin.qq.com" in u.lower() for u in urls) and any(
            ("appmsgalbum" in u.lower() or "album_id=" in u.lower()) for u in urls
        ):
            return "wechat"
        return "custom_urls"
    first = urls[0] if urls else (target.splitlines()[0].strip() if target else "")
    return detect_platform(first) if first.lower().startswith("http") else "custom_urls"


class ExportRunner:
    def __init__(self, settings: Settings, loader: EngineLoader, ctx: Any = None,
                 task_manager: Any = None):
        self.settings = settings
        self.loader = loader
        self.ctx = ctx
        self._tm_override = task_manager
        self._sem = asyncio.Semaphore(settings.max_export_jobs)
        self.preferences = PreferenceStore(settings.data_dir)
        #: task_id -> 任务簿记
        self._jobs: dict[str, dict[str, Any]] = {}
        self._monitors: dict[str, asyncio.Task] = {}
        self._finalize_lock = threading.Lock()
        self._dashboard = ProgressDashboardServer(
            self._dashboard_snapshot, self._dashboard_control
        )

    @property
    def tm(self):
        if self._tm_override is not None:
            return self._tm_override
        try:
            return self.loader.task_manager
        except KeyError as exc:
            raise ToolError(
                "上游引擎尚未加载完成，无法访问任务管理器；请检查 BLOGDISTILLER_REPO_PATH 配置"
            ) from exc

    # ------------------------------------------------------------------
    def _resolve_save_dir(
        self,
        output_dir: str | None,
        *,
        workspace_dir: Path | None,
        reset_fixed_dir: bool = False,
    ) -> Path | None:
        """解析并校验保存目录：显式指定 > 固定保存目录 > 当前工作区文件夹 > 默认下载目录。"""
        prefs = self.preferences.load()
        chosen: str | None = output_dir
        from_workspace = False
        if not chosen:
            if not reset_fixed_dir and prefs.fixed_output_dir:
                chosen = prefs.fixed_output_dir
            elif workspace_dir is not None:
                chosen = str(workspace_dir)
                from_workspace = True
        if not chosen:
            return None
        if self.settings.allow_user_chosen_output_dir or from_workspace:
            return validate_user_chosen_output_dir(chosen)
        return validate_output_path(chosen, self.settings.allowed_output_roots, is_dir=True)

    def build_confirmation(
        self,
        *,
        target: str | None,
        platform: str,
        catalog_id: str | None,
        article_urls: list[str] | None,
        workspace_dir: Path | None = None,
    ) -> dict[str, Any]:
        """构造导出前选项确认载荷（上次选择永远排第一，不启动任何下载）。"""
        prefs = self.preferences.load()
        resolved_platform = platform
        author: str | None = None
        article_count: int | None = None
        if catalog_id and self.ctx is not None and self.ctx.catalog_store is not None:
            try:
                rec = self.ctx.catalog_store.get_record(catalog_id)
                resolved_platform = rec.platform
                author = rec.author
                article_count = len(rec.articles)
            except Exception:
                pass
        elif article_urls:
            article_count = len(article_urls)
            if platform == "auto":
                from .router import detect_platform
                plats = {detect_platform(u) for u in article_urls}
                resolved_platform = plats.pop() if len(plats) == 1 else "custom_urls"
        elif target and platform == "auto":
            resolved_platform = _detect_target_platform(target)

        msg, options = build_confirmation_summary(
            prefs,
            workspace_dir=workspace_dir,
            fallback_output_dir=self.settings.output_dir,
            platform=resolved_platform,
            author=author,
            article_count=article_count,
        )
        return {
            "task_id": "",
            "status": "needs_confirmation",
            "platform": resolved_platform,
            "output_dir": options["recommended_output_dir"],
            "message": msg,
            "progress_url": None,
            "confirmation_options": options,
        }

    # ------------------------------------------------------------------
    def _build_articles_meta(
        self,
        *,
        catalog_id: str | None,
        article_urls: list[str] | None,
        date_from: str | None,
        date_to: str | None,
        start_index: int,
        end_index: int | None,
        max_articles: int | None,
        keyword: str | None = None,
        sort_by: str = "default",
    ) -> tuple[list[dict[str, Any]] | None, str | None]:
        """catalog_id / article_urls 路径：MCP 预先完成筛选切片，防上游二次切片错位。"""
        from .catalog_store import filter_and_sort

        if catalog_id:
            if self.ctx is None or self.ctx.catalog_store is None:
                raise ToolError("目录服务未初始化，无法基于 catalog_id 导出")
            record = self.ctx.catalog_store.get_record(catalog_id)
            articles = list(record.articles)
            if article_urls:
                wanted = {u.strip() for u in article_urls}
                by_url = {a.get("url"): a for a in articles}
                missing = wanted - set(by_url)
                if missing:
                    raise ToolError(
                        f"以下 URL 不在目录 {catalog_id} 中：{sorted(missing)[:3]}；"
                        "请核对链接或重新检索目录"
                    )
                articles = [by_url[u] for u in article_urls if u.strip() in by_url]
            articles = filter_and_sort(
                articles, date_from=date_from, date_to=date_to, keyword=keyword, sort_by=sort_by
            )
            # MCP 侧切片（1-based，含端点）
            s = max(1, start_index) - 1
            e = min(len(articles), end_index) if end_index else len(articles)
            articles = articles[s:e]
            if max_articles:
                articles = articles[:max_articles]
            if not articles:
                raise ToolError("筛选/切片后没有可导出的文章，请调整 date/keyword/index 参数")
            return articles, record.author
        if article_urls:
            metas = [_article_meta_from_url(u, i) for i, u in enumerate(article_urls, 1)]
            s = max(1, start_index) - 1
            e = min(len(metas), end_index) if end_index else len(metas)
            metas = metas[s:e]
            if max_articles:
                metas = metas[:max_articles]
            if not metas:
                raise ToolError("切片后没有可导出的文章，请调整 start_index/end_index/max_articles")
            return metas, None
        return None, None

    # ------------------------------------------------------------------
    async def start(
        self,
        *,
        target: str | None,
        platform: str,
        catalog_id: str | None = None,
        article_urls: list[str] | None = None,
        export_formats: list[str],
        image_mode: str = "compressed",
        enable_noise_filter: bool = True,
        remove_image_watermark: bool = True,
        use_cache: bool = True,
        max_articles: int | None = None,
        start_index: int = 1,
        end_index: int | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        keyword: str | None = None,
        sort_by: str = "default",
        group_by_column: bool = False,
        batch_size: int | None = None,
        zhihu_content_types: list[str] | None = None,
        author_name_override: str | None = None,
        output_dir: str | None = None,
        on_partial_failure: str = "retry_once",
        confirmed_by_user: bool = True,
        workspace_dir: Path | None = None,
        save_as_fixed_dir: bool = False,
        reset_fixed_dir: bool = False,
        open_progress_ui: bool | None = None,
    ) -> dict[str, Any]:
        if not any([target, catalog_id, article_urls]):
            raise ToolError("target / catalog_id / article_urls 必须至少提供一个")
        if on_partial_failure not in ("skip_and_export", "retry_once", "fail"):
            raise ToolError(f"不支持的 on_partial_failure 策略：{on_partial_failure}")

        if not confirmed_by_user:
            return self.build_confirmation(
                target=target,
                platform=platform,
                catalog_id=catalog_id,
                article_urls=article_urls,
                workspace_dir=workspace_dir,
            )

        custom_out = self._resolve_save_dir(
            output_dir,
            workspace_dir=workspace_dir,
            reset_fixed_dir=reset_fixed_dir,
        )

        self.loader.load()
        models = self.loader.module("models")

        # 解析平台与目标
        articles_meta = None
        catalog_author = None
        resolved_platform = platform
        effective_target = target or ""
        if catalog_id or article_urls:
            if article_urls:
                for u in article_urls:
                    await validate_external_url(u, allow_private=self.settings.allow_private_network)
            articles_meta, catalog_author = self._build_articles_meta(
                catalog_id=catalog_id, article_urls=article_urls,
                date_from=date_from, date_to=date_to,
                start_index=start_index, end_index=end_index,
                max_articles=max_articles, keyword=keyword, sort_by=sort_by,
            )
            if catalog_id:
                record = self.ctx.catalog_store.get_record(catalog_id)
                resolved_platform = record.platform
                effective_target = record.target
            elif article_urls:
                if platform == "auto":
                    from .router import detect_platform
                    plats = {detect_platform(u) for u in article_urls}
                    resolved_platform = plats.pop() if len(plats) == 1 else "custom_urls"
                # 微博单条直传 article_urls（非 catalog_id）缺少 mblog 时自动补齐，防止空正文
                if (
                    resolved_platform == "weibo"
                    and articles_meta
                    and self.ctx is not None
                    and getattr(self.ctx, "fetcher", None) is not None
                ):
                    for meta in articles_meta:
                        if not meta.get("mblog"):
                            try:
                                enriched = await self.ctx.fetcher._weibo_mblog_meta(meta["url"])
                                meta.update(enriched)
                            except Exception:
                                pass
                effective_target = "\n".join(article_urls)
        else:
            if effective_target.strip().lower().startswith(("http://", "https://")):
                # 多行 URL 目标逐条校验
                lines = [l.strip() for l in effective_target.splitlines() if l.strip()]
                for line in lines:
                    if line.lower().startswith(("http://", "https://")):
                        await validate_external_url(line, allow_private=self.settings.allow_private_network)
            if platform == "auto":
                resolved_platform = _detect_target_platform(effective_target)
            # target 模式带 keyword 或非默认排序时，自动先检目录再按条件精确排序切片
            if (keyword and keyword.strip()) or sort_by != "default":
                if self.ctx is None or self.ctx.catalog_store is None:
                    raise ToolError("目录服务未初始化，无法按关键词/排序筛选导出；请先调 list_author_articles")
                record = await self.ctx.catalog_store.discover(
                    effective_target,
                    resolved_platform,
                    max_articles=None if sort_by != "default" else max_articles,
                    zhihu_content_types=zhihu_content_types,
                )
                articles_meta, catalog_author = self._build_articles_meta(
                    catalog_id=record.catalog_id,
                    article_urls=None,
                    date_from=date_from,
                    date_to=date_to,
                    start_index=start_index,
                    end_index=end_index,
                    max_articles=max_articles,
                    keyword=keyword,
                    sort_by=sort_by,
                )
                resolved_platform = record.platform
                effective_target = record.target

        # 同目标防写冲突：同 (platform, target) 不允许两个运行中任务
        for tid, job in self._jobs.items():
            task = self.tm.get_task(tid)
            if (
                task is not None
                and task.status.value in _ACTIVE_STATUSES
                and job["platform"] == resolved_platform
                and job["target_key"] == effective_target
            ):
                return {
                    "task_id": tid,
                    "status": task.status.value,
                    "platform": resolved_platform,
                    "output_dir": str(job.get("custom_output_dir") or self.settings.output_dir),
                    "progress_url": job.get("progress_url"),
                    "confirmation_options": None,
                    "message": f"同一目标已有运行中的导出任务 {tid}，已返回现有任务（防止同名产物写冲突）",
                }

        # 并发上限：清晰提示（不无限排队）
        if self._sem.locked():
            raise ToolError(
                f"同时运行的导出任务已达上限（{self.settings.max_export_jobs}），"
                "请等待现有任务完成（get_export_task 查询）或 control_export_task 取消后再试"
            )
        await self._sem.acquire()

        try:
            effective_override = author_name_override
            if not effective_override and catalog_author and catalog_author != "目标博主":
                # 若 catalog_author 只是 URL 末段 slug（如 zhihu.com/people/yibeigen 退化成 yibeigen），
                # 不要锁死 author_name_override，让上游从抓到的文章中提炼真实博主昵称（如「艺杯羹」）。
                tail = effective_target.rstrip("/").rsplit("/", 1)[-1] if effective_target else ""
                if catalog_author != tail:
                    effective_override = catalog_author
            request_kwargs: dict[str, Any] = dict(
                platform=resolved_platform,
                target=effective_target,
                export_formats=export_formats,
                image_mode=image_mode,
                enable_noise_filter=enable_noise_filter,
                remove_image_watermark=remove_image_watermark,
                use_cache=use_cache,
                group_by_column=group_by_column,
                batch_size=batch_size,
                zhihu_content_types=zhihu_content_types,
                author_name_override=effective_override,
            )
            if articles_meta is not None:
                # 防上游二次切片：筛选切片已由 MCP 完成（规格书 4.6-3）
                request_kwargs.update(
                    articles_meta=articles_meta,
                    start_index=1, end_index=None, max_articles=None,
                    date_from=None, date_to=None,
                )
            else:
                request_kwargs.update(
                    start_index=start_index, end_index=end_index,
                    max_articles=max_articles, date_from=date_from, date_to=date_to,
                )
            with suppress_stdout_to_stderr():
                request = models.TaskCreateRequest(**request_kwargs)
                task_id = self.tm.create_task(request)
        except ToolError:
            self._sem.release()
            raise
        except Exception as exc:
            self._sem.release()
            raise ToolError(f"创建导出任务失败：{redact_secrets(str(exc))}") from exc

        final_out_dir = str(custom_out or self.settings.output_dir)
        prefs = self.preferences.save(
            last_export_formats=export_formats,
            last_image_mode=image_mode,
            last_output_dir=final_out_dir,
            fixed_output_dir=final_out_dir if save_as_fixed_dir else None,
            clear_fixed_output_dir=reset_fixed_dir,
            open_progress_ui=open_progress_ui,
        )
        should_open_ui = prefs.open_progress_ui if open_progress_ui is None else bool(open_progress_ui)
        progress_url = self._dashboard.open_for_task(task_id, auto_open=should_open_ui)

        self._jobs[task_id] = {
            "platform": resolved_platform,
            "target_key": effective_target,
            "on_partial_failure": on_partial_failure,
            "custom_output_dir": custom_out,
            "retried": False,
            "finalized": False,
            "files": [],
            "started_at": time.monotonic(),
            "progress_url": progress_url,
        }
        self._monitors[task_id] = asyncio.create_task(self._monitor(task_id))
        return {
            "task_id": task_id,
            "status": "pending",
            "platform": resolved_platform,
            "output_dir": final_out_dir,
            "progress_url": progress_url,
            "confirmation_options": None,
            "message": (
                f"批量下载任务已启动（{resolved_platform}，保存至 {final_out_dir}）。"
                f"本机可视化进度看板：{progress_url} 。"
                f"请用 get_export_task(task_id=\"{task_id}\", wait_seconds=15) 轮询进度；"
                f"部分失败将按 {on_partial_failure} 策略自动自愈处理。"
            ),
        }

    # ------------------------------------------------------------------
    async def _monitor(self, task_id: str) -> None:
        """独立监控协程：自动化解 WAITING_CONFIRMATION（铁律 6）。"""
        job = self._jobs[task_id]
        try:
            queue = await self.tm.subscribe(task_id)
        except Exception as exc:
            logger.error("订阅任务 %s 失败：%s", task_id, exc)
            self._release_sem(task_id)
            return
        try:
            while True:
                task = self.tm.get_task(task_id)
                if task is None:
                    break
                status = task.status.value
                if status == "waiting_confirmation":
                    await self._auto_decide(task_id, job, queue)
                    continue
                if status in _TERMINAL_STATUSES:
                    break
                try:
                    frame = await asyncio.wait_for(queue.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                try:
                    data = json.loads(frame)
                    if data.get("status") == "waiting_confirmation":
                        await self._auto_decide(task_id, job, queue)
                    if data.get("status") in _TERMINAL_STATUSES:
                        break
                except (ValueError, TypeError):
                    continue
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("监控任务 %s 异常：%s", task_id, exc)
        finally:
            try:
                self.tm.unsubscribe(task_id, queue)
            except Exception:
                pass
            self._release_sem(task_id)
            self._maybe_release_image_memory()

    def _maybe_release_image_memory(self) -> None:
        """当没有其他运行中任务时，主动清空上游图片内存缓存，控制常驻运行内存。"""
        try:
            any_active = any(
                (t := self.tm.get_task(tid)) is not None and t.status.value in _ACTIVE_STATUSES
                for tid in self._jobs
            )
            if not any_active:
                img_mod = sys.modules.get("app.core.image_helper")
                clear_fn = getattr(img_mod, "clear_image_caches", None) if img_mod else None
                if callable(clear_fn):
                    clear_fn()
        except Exception:
            pass

    async def _auto_decide(self, task_id: str, job: dict[str, Any], queue: asyncio.Queue | None = None) -> None:
        policy = job["on_partial_failure"]
        will_retry = policy == "retry_once" and not job["retried"]
        if will_retry:
            action = "retry_failed"
        elif policy == "fail":
            action = "cancel"
        else:
            action = "skip_and_export"
        logger.info("任务 %s 进入 WAITING_CONFIRMATION，自动决策：%s", task_id, action)

        # 上游 task_manager 先 _broadcast(WAITING_CONFIRMATION) 再建 decision_events[task_id]，
        # 存在短暂竞态导致首次 handle_decision 返回 False。必须重试同一 action 直到被真正接收，
        # 绝不能提前消耗 job["retried"] 导致 retry_once 退化成 skip_and_export。
        handled = False
        for _ in range(30):
            try:
                res = await self.tm.handle_decision(task_id, action)
            except Exception as exc:
                logger.error("自动决策失败（任务 %s）：%s，兜底 skip_and_export", task_id, exc)
                try:
                    await self.tm.handle_decision(task_id, "skip_and_export")
                except Exception:
                    pass
                handled = True
                break
            if res is not False:
                handled = True
                break
            task = self.tm.get_task(task_id)
            if task is None or task.status.value != "waiting_confirmation":
                break
            await asyncio.sleep(0.02)

        if handled and will_retry:
            job["retried"] = True
        if queue is not None:
            while not queue.empty():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
        await asyncio.sleep(0)

    def _release_sem(self, task_id: str) -> None:
        job = self._jobs.get(task_id)
        if job is not None and not job.get("sem_released"):
            job["sem_released"] = True
            self._sem.release()

    # ------------------------------------------------------------------
    def _map_files(self, task: Any, job: dict[str, Any]) -> list[dict[str, Any]]:
        """Web 下载路由 -> 本机真实绝对路径；自定义目录时加锁原子迁移并清理中转副本省磁盘。"""
        with self._finalize_lock:
            if job and job.get("finalized") and job.get("files"):
                return list(job["files"])
            files: list[dict[str, Any]] = []
            custom_out: Path | None = job.get("custom_output_dir")
            for key, route in (task.export_files or {}).items():
                name = str(route).rsplit("/", 1)[-1]
                src = self.settings.output_dir / name
                final = src
                if custom_out is not None and src.is_file():
                    dst = custom_out / name
                    if dst.resolve() != src.resolve():
                        tmp = dst.with_suffix(dst.suffix + ".part")
                        shutil.copy2(src, tmp)
                        tmp.replace(dst)  # 原子替换
                        try:
                            src.unlink(missing_ok=True)  # 清理中转副本，不占双份磁盘空间
                        except OSError:
                            pass
                    final = dst
                size = final.stat().st_size if final.is_file() else 0
                files.append({"format_key": key, "file_path": str(final), "size_bytes": size})
            if job and task.status.value == "completed":
                job["finalized"] = True
                job["files"] = files
            return files

    def _dashboard_snapshot(self, task_id: str) -> dict[str, Any] | None:
        """供本机进度看板读取的线程安全任务快照（最多返回最近 80 条文章流水，低内存）。"""
        try:
            task = self.tm.get_task(task_id)
        except Exception:
            return None
        if task is None:
            return None
        job = self._jobs.get(task_id, {})
        files = job.get("files") or []
        if task.status.value == "completed" and not job.get("finalized", False) and task.export_files:
            try:
                files = self._map_files(task, job)
                if job:
                    job["finalized"] = True
                    job["files"] = files
            except Exception:
                pass
        articles_meta = list(getattr(task, "articles_meta", None) or [])
        cached_count = sum(1 for a in articles_meta if a.get("is_cached"))
        recent_articles = [
            {
                "index": a.get("index"),
                "title": a.get("title") or "",
                "status": a.get("status") or "success",
                "is_cached": bool(a.get("is_cached")),
                "error_reason": redact_secrets(a.get("error_reason") or "") if a.get("error_reason") else None,
            }
            for a in articles_meta[-80:]
        ]
        failed_samples = [
            {
                "title": f.get("title", ""),
                "url": f.get("url", ""),
                "error_reason": redact_secrets(f.get("error_reason", "")),
            }
            for f in (task.failed_articles or [])[:20]
        ]
        started_at = job.get("started_at")
        elapsed = (time.monotonic() - started_at) if started_at else 0.0
        pct = compute_smooth_progress(
            status=task.status.value,
            raw_percent=float(task.progress_percent or 0.0),
            current_index=int(task.current_article_index or 0),
            total_articles=int(task.total_articles or 0),
            message=str(task.message or ""),
        )
        eta = (elapsed * (100.0 - pct) / pct) if (5.0 <= pct < 99.5 and elapsed > 1.0) else None
        return {
            "task_id": task.task_id,
            "platform": task.platform,
            "author_name": task.author_name,
            "status": task.status.value,
            "progress_percent": pct,
            "total_articles": task.total_articles,
            "current_article_index": task.current_article_index,
            "current_article_title": task.current_article_title,
            "succeeded_count": len(task.success_articles or []) or sum(1 for a in articles_meta if a.get("status") == "success"),
            "failed_count": len(task.failed_articles or []) or sum(1 for a in articles_meta if a.get("status") == "failed"),
            "cached_count": cached_count,
            "elapsed_seconds": round(elapsed, 1),
            "eta_seconds": round(eta, 1) if eta is not None else None,
            "message": redact_secrets(task.message or ""),
            "error_message": redact_secrets(task.error_message) if task.error_message else None,
            "output_dir": str(job.get("custom_output_dir") or self.settings.output_dir),
            "files": files,
            "diagnostics": diagnose_failures(
                failed_samples, platform=str(task.platform or ""), retried=bool(job.get("retried"))
            ),
            "recent_articles": recent_articles,
        }

    def _dashboard_control(self, task_id: str, action: str) -> dict[str, Any]:
        """看板页面按钮回调（在 HTTP 线程内安全调用上游同步控制方法）。"""
        try:
            tm = self.tm
            fn = {
                "pause": tm.pause_task,
                "resume": tm.resume_task,
                "cancel": tm.cancel_task,
                "stop_and_export": tm.stop_and_export,
            }.get(action)
            if fn is None:
                return {"ok": False, "message": f"不支持的动作：{action}"}
            ok = bool(fn(task_id))
            return {"ok": ok, "message": "操作已生效" if ok else "当前状态无法执行该操作"}
        except Exception as exc:
            return {"ok": False, "message": f"操作异常：{redact_secrets(str(exc))}"}

    async def status(
        self,
        task_id: str,
        wait_seconds: int = 0,
        progress_callback: Callable[[float, float, str], Any] | None = None,
    ) -> dict[str, Any]:
        task = self.tm.get_task(task_id)
        if task is None:
            raise ToolError(
                f"任务 {task_id} 不存在（可能属于其他会话或进程已重启）。"
                "可用 control_export_task(action=\"list_incomplete\") 查看可恢复的中断任务"
            )
        deadline = asyncio.get_running_loop().time() + max(0, min(25, wait_seconds))
        last_sig: tuple[Any, ...] | None = None
        while task.status.value not in _TERMINAL_STATUSES:
            smooth_pct = compute_smooth_progress(
                status=task.status.value,
                raw_percent=float(task.progress_percent or 0.0),
                current_index=int(task.current_article_index or 0),
                total_articles=int(task.total_articles or 0),
                message=str(task.message or ""),
            )
            sig = (task.status.value, smooth_pct, task.current_article_index)
            if progress_callback is not None and sig != last_sig:
                last_sig = sig
                bar = render_text_progress_bar(
                    smooth_pct,
                    current=int(task.current_article_index or 0),
                    total=int(task.total_articles or 0),
                    status=redact_secrets(task.message or task.status.value)[:60],
                )
                try:
                    res = progress_callback(smooth_pct, 100.0, bar)
                    if asyncio.iscoroutine(res):
                        await res
                except Exception:
                    pass
            if asyncio.get_running_loop().time() >= deadline:
                break
            await asyncio.sleep(0.25)
            task = self.tm.get_task(task_id) or task

        job = self._jobs.get(task_id, {})
        files: list[dict[str, Any]] = []
        if task.status.value == "completed" and not job.get("finalized", False):
            files = await asyncio.to_thread(self._map_files, task, job)
            if job:
                job["finalized"] = True
                job["files"] = files
        elif job.get("files"):
            files = job["files"]
        elif task.export_files:
            files = await asyncio.to_thread(self._map_files, task, job)

        failed_samples = [
            {
                "title": f.get("title", ""),
                "url": f.get("url", ""),
                "error_reason": redact_secrets(f.get("error_reason", "")),
            }
            for f in (task.failed_articles or [])[:20]
        ]
        articles_meta = list(getattr(task, "articles_meta", None) or [])
        succeeded_count = len(task.success_articles or []) or sum(
            1 for a in articles_meta if a.get("status") == "success"
        )
        failed_count = len(task.failed_articles or []) or sum(
            1 for a in articles_meta if a.get("status") == "failed"
        )
        smooth_pct = compute_smooth_progress(
            status=task.status.value,
            raw_percent=float(task.progress_percent or 0.0),
            current_index=int(task.current_article_index or 0),
            total_articles=int(task.total_articles or 0),
            message=str(task.message or ""),
        )
        progress_bar = render_text_progress_bar(
            smooth_pct,
            current=int(task.current_article_index or 0),
            total=int(task.total_articles or 0),
            succeeded=succeeded_count,
            failed=failed_count,
            status=task.status.value,
        )
        diagnostics = diagnose_failures(
            failed_samples,
            platform=str(task.platform or ""),
            retried=bool(job.get("retried")),
        )
        return {
            "task_id": task.task_id,
            "platform": task.platform,
            "author_name": task.author_name,
            "status": task.status.value,
            "progress_percent": smooth_pct,
            "progress_bar": progress_bar,
            "progress_url": job.get("progress_url"),
            "total_articles": task.total_articles,
            "current_article_index": task.current_article_index,
            "current_article_title": task.current_article_title,
            "succeeded_count": succeeded_count,
            "failed_count": failed_count,
            "failed_samples": failed_samples,
            "diagnostics": diagnostics,
            "message": redact_secrets(task.message or ""),
            "error_message": redact_secrets(task.error_message) if task.error_message else None,
            "output_dir": str(job.get("custom_output_dir") or self.settings.output_dir),
            "files": files,
            "created_at": task.created_at,
            "completed_at": task.completed_at,
        }

    # ------------------------------------------------------------------
    async def control(self, action: str, task_id: str | None) -> dict[str, Any]:
        self.loader.load()
        tm = self.tm
        if action in ("list_active", "list_incomplete"):
            if action == "list_active":
                tasks = [
                    {
                        "task_id": t.task_id, "platform": t.platform,
                        "author_name": t.author_name, "status": t.status.value,
                        "progress_percent": t.progress_percent,
                        "total_articles": t.total_articles,
                        "message": redact_secrets(t.message or ""),
                    }
                    for t in tm.tasks.values()
                    if t.status.value in _ACTIVE_STATUSES
                ]
                return {"ok": True, "action": action, "task_id": None,
                        "message": f"当前有 {len(tasks)} 个运行中任务", "tasks": tasks}
            with suppress_stdout_to_stderr():
                incomplete = tm.list_incomplete_tasks(client_id="mcp")
            return {"ok": True, "action": action, "task_id": None,
                    "message": f"发现 {len(incomplete)} 个可恢复的中断任务", "tasks": incomplete}

        if not task_id:
            raise ToolError(f"action={action} 需要提供 task_id")

        if action == "resume_incomplete":
            if self._sem.locked():
                raise ToolError(
                    f"同时运行的导出任务已达上限（{self.settings.max_export_jobs}），"
                    "请等待现有任务完成或取消后再恢复中断任务"
                )
            await self._sem.acquire()
            try:
                with suppress_stdout_to_stderr():
                    new_id, err = tm.resume_incomplete_task(task_id, client_id="mcp")
                if err or not new_id:
                    raise ToolError(f"恢复中断任务失败：{redact_secrets(err or '未知原因')}")
            except Exception:
                self._sem.release()
                raise
            prefs = self.preferences.load()
            progress_url = self._dashboard.open_for_task(new_id, auto_open=prefs.open_progress_ui)
            self._jobs[new_id] = {
                "platform": "", "target_key": f"resumed:{task_id}",
                "on_partial_failure": "retry_once", "custom_output_dir": None,
                "retried": False, "finalized": False, "files": [],
                "started_at": time.monotonic(),
                "progress_url": progress_url,
            }
            self._monitors[new_id] = asyncio.create_task(self._monitor(new_id))
            return {"ok": True, "action": action, "task_id": new_id,
                    "message": f"中断任务已恢复为新任务 {new_id}（进度看板：{progress_url}），请用 get_export_task 轮询", "tasks": []}

        if action == "discard_incomplete":
            with suppress_stdout_to_stderr():
                ok = tm.discard_incomplete_task(task_id, client_id="mcp")
            if not ok:
                raise ToolError(f"丢弃中断任务 {task_id} 失败：快照不存在或已清理")
            return {"ok": True, "action": action, "task_id": task_id,
                    "message": "中断任务快照已丢弃", "tasks": []}

        fn = {
            "pause": tm.pause_task,
            "resume": tm.resume_task,
            "cancel": tm.cancel_task,
            "stop_and_export": tm.stop_and_export,
        }.get(action)
        if fn is None:
            raise ToolError(f"不支持的控制动作：{action}")
        with suppress_stdout_to_stderr():
            ok = fn(task_id)
        if not ok:
            raise ToolError(
                f"对任务 {task_id} 执行 {action} 失败：任务不存在或当前状态不允许该操作"
            )
        messages = {
            "pause": "任务已暂停，可用 resume 恢复",
            "resume": "任务已恢复运行",
            "cancel": "任务已取消",
            "stop_and_export": "已指令任务截断抓取并立即导出已抓取部分",
        }
        return {"ok": True, "action": action, "task_id": task_id,
                "message": messages[action], "tasks": []}

    # ------------------------------------------------------------------
    async def shutdown(self) -> None:
        """lifespan 关闭：优雅取消监控与运行中任务。"""
        for tid, mon in list(self._monitors.items()):
            mon.cancel()
        for tid, mon in list(self._monitors.items()):
            try:
                await mon
            except (asyncio.CancelledError, Exception):
                pass
        self._monitors.clear()
        self._dashboard.shutdown()
        try:
            tm = self.tm
            for tid in list(self._jobs):
                task = tm.get_task(tid)
                if task is not None and task.status.value in _ACTIVE_STATUSES:
                    tm.cancel_task(tid)
        except Exception:
            pass
        self._maybe_release_image_memory()