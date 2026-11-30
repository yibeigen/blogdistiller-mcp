"""异步导出任务编排（规格书 4.6；铁律 6：自动化解 WAITING_CONFIRMATION 死锁）。

start_export_task -> get_export_task -> control_export_task 异步状态机。
每个 MCP 创建的任务有独立监控协程订阅 task_manager.subscribe()，
检测到 WAITING_CONFIRMATION 立即按 on_partial_failure 策略自动决策。
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from pathlib import Path
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from ..config import Settings
from ..logging_setup import suppress_stdout_to_stderr
from ..security import redact_secrets, validate_external_url, validate_output_path
from .loader import EngineLoader

logger = logging.getLogger("blogdistiller.engine.export")

_TERMINAL_STATUSES = {"completed", "failed", "cancelled"}
_ACTIVE_STATUSES = {
    "pending", "fetching_list", "scraping_articles",
    "waiting_confirmation", "paused", "cleaning", "exporting",
}


class ExportRunner:
    def __init__(self, settings: Settings, loader: EngineLoader, ctx: Any = None,
                 task_manager: Any = None):
        self.settings = settings
        self.loader = loader
        self.ctx = ctx
        self._tm_override = task_manager
        self._sem = asyncio.Semaphore(settings.max_export_jobs)
        #: task_id -> 任务簿记
        self._jobs: dict[str, dict[str, Any]] = {}
        self._monitors: dict[str, asyncio.Task] = {}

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
            articles = filter_and_sort(articles, date_from=date_from, date_to=date_to, keyword=keyword)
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
            metas = [{"id": f"mcp_{i}", "url": u.strip()} for i, u in enumerate(article_urls, 1)]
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
        group_by_column: bool = False,
        batch_size: int | None = None,
        zhihu_content_types: list[str] | None = None,
        author_name_override: str | None = None,
        output_dir: str | None = None,
        on_partial_failure: str = "skip_and_export",
    ) -> dict[str, Any]:
        if not any([target, catalog_id, article_urls]):
            raise ToolError("target / catalog_id / article_urls 必须至少提供一个")
        if on_partial_failure not in ("skip_and_export", "retry_once", "fail"):
            raise ToolError(f"不支持的 on_partial_failure 策略：{on_partial_failure}")

        custom_out: Path | None = None
        if output_dir:
            custom_out = validate_output_path(output_dir, self.settings.allowed_output_roots, is_dir=True)

        self.loader.load()
        models = self.loader.module("models")

        # 解析平台与目标
        articles_meta = None
        catalog_author = None
        resolved_platform = platform
        effective_target = target or ""
        if catalog_id or article_urls:
            articles_meta, catalog_author = self._build_articles_meta(
                catalog_id=catalog_id, article_urls=article_urls,
                date_from=date_from, date_to=date_to,
                start_index=start_index, end_index=end_index, max_articles=max_articles,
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
                effective_target = "\n".join(article_urls)
        else:
            if effective_target.strip().lower().startswith(("http://", "https://")):
                # 多行 URL 目标逐条校验
                lines = [l.strip() for l in effective_target.splitlines() if l.strip()]
                for line in lines:
                    if line.lower().startswith(("http://", "https://")):
                        await validate_external_url(line, allow_private=self.settings.allow_private_network)
            if platform == "auto":
                from .router import detect_platform
                first = effective_target.splitlines()[0].strip() if effective_target else ""
                resolved_platform = detect_platform(first) if first.lower().startswith("http") else "custom_urls"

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
                    "output_dir": str(custom_out or self.settings.output_dir),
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
                author_name_override=author_name_override or catalog_author,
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

        self._jobs[task_id] = {
            "platform": resolved_platform,
            "target_key": effective_target,
            "on_partial_failure": on_partial_failure,
            "custom_output_dir": custom_out,
            "retried": False,
            "finalized": False,
            "files": [],
        }
        self._monitors[task_id] = asyncio.create_task(self._monitor(task_id))
        return {
            "task_id": task_id,
            "status": "pending",
            "platform": resolved_platform,
            "output_dir": str(custom_out or self.settings.output_dir),
            "message": (
                f"导出任务已启动（{resolved_platform}）。请用 get_export_task(task_id=\"{task_id}\", "
                "wait_seconds=15) 轮询进度；部分失败将按 "
                f"{on_partial_failure} 策略自动处理，不会挂起。"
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
                    await self._auto_decide(task_id, job)
                if status in _TERMINAL_STATUSES:
                    break
                try:
                    frame = await asyncio.wait_for(queue.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                try:
                    data = json.loads(frame)
                    if data.get("status") == "waiting_confirmation":
                        await self._auto_decide(task_id, job)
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

    async def _auto_decide(self, task_id: str, job: dict[str, Any]) -> None:
        policy = job["on_partial_failure"]
        if policy == "retry_once" and not job["retried"]:
            job["retried"] = True
            action = "retry_failed"
        elif policy == "fail":
            action = "cancel"
        else:
            action = "skip_and_export"
        logger.info("任务 %s 进入 WAITING_CONFIRMATION，自动决策：%s", task_id, action)
        try:
            await self.tm.handle_decision(task_id, action)
        except Exception as exc:
            logger.error("自动决策失败（任务 %s）：%s，兜底 skip_and_export", task_id, exc)
            try:
                await self.tm.handle_decision(task_id, "skip_and_export")
            except Exception:
                pass

    def _release_sem(self, task_id: str) -> None:
        job = self._jobs.get(task_id)
        if job is not None and not job.get("sem_released"):
            job["sem_released"] = True
            self._sem.release()

    # ------------------------------------------------------------------
    def _map_files(self, task: Any, job: dict[str, Any]) -> list[dict[str, Any]]:
        """Web 下载路由 -> 本机真实绝对路径；自定义目录时原子复制。"""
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
                final = dst
            size = final.stat().st_size if final.is_file() else 0
            files.append({"format_key": key, "file_path": str(final), "size_bytes": size})
        return files

    async def status(self, task_id: str, wait_seconds: int = 0) -> dict[str, Any]:
        task = self.tm.get_task(task_id)
        if task is None:
            raise ToolError(
                f"任务 {task_id} 不存在（可能属于其他会话或进程已重启）。"
                "可用 control_export_task(action=\"list_incomplete\") 查看可恢复的中断任务"
            )
        deadline = asyncio.get_running_loop().time() + max(0, min(25, wait_seconds))
        while task.status.value not in _TERMINAL_STATUSES:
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
        return {
            "task_id": task.task_id,
            "platform": task.platform,
            "author_name": task.author_name,
            "status": task.status.value,
            "progress_percent": task.progress_percent,
            "total_articles": task.total_articles,
            "current_article_index": task.current_article_index,
            "current_article_title": task.current_article_title,
            "succeeded_count": len(task.success_articles or []),
            "failed_count": len(task.failed_articles or []),
            "failed_samples": failed_samples,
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
            with suppress_stdout_to_stderr():
                new_id, err = tm.resume_incomplete_task(task_id, client_id="mcp")
            if err or not new_id:
                raise ToolError(f"恢复中断任务失败：{redact_secrets(err or '未知原因')}")
            self._jobs[new_id] = {
                "platform": "", "target_key": f"resumed:{task_id}",
                "on_partial_failure": "skip_and_export", "custom_output_dir": None,
                "retried": False, "finalized": False, "files": [],
            }
            await self._sem.acquire()
            self._monitors[new_id] = asyncio.create_task(self._monitor(new_id))
            return {"ok": True, "action": action, "task_id": new_id,
                    "message": f"中断任务已恢复为新任务 {new_id}，请用 get_export_task 轮询", "tasks": []}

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
        try:
            tm = self.tm
            for tid in list(self._jobs):
                task = tm.get_task(tid)
                if task is not None and task.status.value in _ACTIVE_STATUSES:
                    tm.cancel_task(tid)
        except Exception:
            pass