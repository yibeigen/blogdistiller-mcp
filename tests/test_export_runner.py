"""Milestone 3 验收：WAITING_CONFIRMATION 自动解死锁、路径映射、防二次切片、控制。

FakeTaskManager 忠实复刻上游死锁行为：部分失败 -> WAITING_CONFIRMATION ->
无限 await decision_event.wait()（task_manager.py:1066-1075 同款）。
"""

from __future__ import annotations

import asyncio
import json
import types
from enum import Enum
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from blogdistiller_mcp.engine.catalog_store import CatalogRecord, CatalogStore
from blogdistiller_mcp.engine.export_runner import ExportRunner
from blogdistiller_mcp.engine.loader import EngineLoader


class St(str, Enum):
    PENDING = "pending"
    SCRAPING = "scraping_articles"
    WAITING = "waiting_confirmation"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class FakeTask:
    def __init__(self, task_id, platform="csdn", target="https://blog.csdn.net/foo"):
        self.task_id = task_id
        self.platform = platform
        self.target = target
        self.author_name = "测试博主"
        self.status = St.PENDING
        self.progress_percent = 0.0
        self.total_articles = 0
        self.current_article_index = 0
        self.current_article_title = ""
        self.message = ""
        self.created_at = "2026-11-30 10:00:00"
        self.completed_at = None
        self.export_files = {}
        self.success_articles = []
        self.failed_articles = []
        self.error_message = None
        self.is_cancelled = False
        self.is_paused = False


class FakeRequest:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class FakeTaskManager:
    """复刻上游死锁契约的最小 TaskManager。"""

    def __init__(self, settings, *, fail_count=1, ok_count=2, fail_on_retry=True):
        self.settings = settings
        self.tasks: dict[str, FakeTask] = {}
        self.subscribers: dict[str, list[asyncio.Queue]] = {}
        self.decision_events: dict[str, asyncio.Event] = {}
        self.user_decisions: dict[str, str] = {}
        self.requests: dict[str, FakeRequest] = {}
        self.fail_count = fail_count
        self.ok_count = ok_count
        self.fail_on_retry = fail_on_retry
        self.decisions_seen: list[tuple[str, str]] = []
        self._n = 0

    async def subscribe(self, task_id):
        q = asyncio.Queue(maxsize=1)
        self.subscribers.setdefault(task_id, []).append(q)
        if task_id in self.tasks:
            await q.put(self._frame(task_id))
        return q

    def unsubscribe(self, task_id, q):
        if q in self.subscribers.get(task_id, []):
            self.subscribers[task_id].remove(q)

    def _frame(self, task_id):
        t = self.tasks[task_id]
        return json.dumps({"task_id": task_id, "status": t.status.value})

    async def _broadcast(self, task_id):
        for q in list(self.subscribers.get(task_id, [])):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(self._frame(task_id))
            except asyncio.QueueFull:
                pass

    def get_task(self, task_id):
        return self.tasks.get(task_id)

    def create_task(self, request):
        self._n += 1
        tid = f"task{self._n:04d}"
        task = FakeTask(tid, platform=str(request.platform), target=request.target)
        self.tasks[tid] = task
        self.requests[tid] = request
        asyncio.create_task(self._run(tid, request))
        return tid

    async def handle_decision(self, task_id, action):
        self.decisions_seen.append((task_id, action))
        self.user_decisions[task_id] = action
        if task_id in self.decision_events:
            self.decision_events[task_id].set()
            return True
        return False

    async def _run(self, tid, request):
        task = self.tasks[tid]
        await asyncio.sleep(0.01)
        task.status = St.SCRAPING
        await self._broadcast(tid)
        await asyncio.sleep(0.02)
        task.success_articles = [{"title": f"ok{i}", "url": f"https://x/{i}"} for i in range(self.ok_count)]
        task.failed_articles = [
            {"title": f"bad{i}", "url": f"https://x/bad{i}", "error_reason": "HTTP 521"}
            for i in range(self.fail_count)
        ]
        task.total_articles = self.ok_count + self.fail_count

        if self.fail_count and self.ok_count:
            # ==== 上游死锁点：无限等待人工确认 ====
            task.status = St.WAITING
            await self._broadcast(tid)
            self.decision_events[tid] = asyncio.Event()
            await self.decision_events[tid].wait()

            if task.is_cancelled:
                task.status = St.CANCELLED
                await self._broadcast(tid)
                return
            decision = self.user_decisions.get(tid, "skip_and_export")
            if decision == "cancel":
                task.status = St.CANCELLED
                await self._broadcast(tid)
                return
            if decision == "retry_failed":
                if self.fail_on_retry:
                    # 重试仍失败 -> 再次进入等待（考验 retry_once 的兜底）
                    task.status = St.WAITING
                    await self._broadcast(tid)
                    self.decision_events[tid] = asyncio.Event()
                    await self.decision_events[tid].wait()
                    if self.user_decisions.get(tid) == "cancel":
                        task.status = St.CANCELLED
                        await self._broadcast(tid)
                        return
                else:
                    task.success_articles += task.failed_articles
                    task.failed_articles = []

        if task.is_cancelled:
            task.status = St.CANCELLED
            await self._broadcast(tid)
            return

        # 导出产物：写真实文件 + Web 路由
        for name in ("测试博主_CSDN.md", "测试博主_CSDN.zip"):
            (self.settings.output_dir / name).write_text("产物内容" * 10, encoding="utf-8")
        task.export_files = {
            "md": "/api/download/测试博主_CSDN.md",
            "zip": "/api/download/测试博主_CSDN.zip",
        }
        task.status = St.COMPLETED
        task.progress_percent = 100.0
        task.completed_at = "2026-11-30 10:05:00"
        await self._broadcast(tid)

    # 控制动作
    def cancel_task(self, tid):
        t = self.tasks.get(tid)
        if not t:
            return False
        t.is_cancelled = True
        t.status = St.CANCELLED
        if tid in self.decision_events:
            self.decision_events[tid].set()
        return True

    def pause_task(self, tid):
        t = self.tasks.get(tid)
        if not t or t.status != St.SCRAPING:
            return False
        t.is_paused = True
        t.status = St.PAUSED
        return True

    def resume_task(self, tid):
        t = self.tasks.get(tid)
        if not t or not t.is_paused:
            return False
        t.is_paused = False
        t.status = St.SCRAPING
        return True

    def stop_and_export(self, tid):
        t = self.tasks.get(tid)
        if not t:
            return False
        if tid in self.decision_events:
            self.decision_events[tid].set()
        return True

    def list_incomplete_tasks(self, client_id=None):
        return [{"task_id": "old0001", "platform": "csdn", "author_name": "旧博主"}]

    def resume_incomplete_task(self, tid, client_id=None):
        if tid != "old0001":
            return None, "快照不存在"
        req = FakeRequest(platform="csdn", target="https://blog.csdn.net/old")
        return self.create_task(req), None

    def discard_incomplete_task(self, tid, client_id=None):
        return tid == "old0001"


@pytest.fixture
def export_env(settings):
    loader = EngineLoader(settings)
    loader.modules = {"models": types.SimpleNamespace(TaskCreateRequest=FakeRequest)}
    loader._loaded = True
    tm = FakeTaskManager(settings)
    ctx = types.SimpleNamespace(catalog_store=None)
    runner = ExportRunner(settings, loader, ctx, task_manager=tm)
    return types.SimpleNamespace(settings=settings, loader=loader, tm=tm, ctx=ctx, runner=runner)


async def _wait_terminal(runner, tid, timeout=3.0):
    """3 秒内必须流转至终态（验收硬指标：绝不死锁）。"""
    return await asyncio.wait_for(runner.status(tid, wait_seconds=0), timeout=timeout)


# ---------------------------------------------------------------- 解死锁
async def test_skip_and_export_auto_resolves_deadlock(export_env):
    res = await export_env.runner.start(target="https://blog.csdn.net/foo", platform="csdn", export_formats=["md"])
    tid = res["task_id"]
    # 3 秒内自动流转至 completed
    async with asyncio.timeout(3.0):
        while True:
            st = await export_env.runner.status(tid)
            if st["status"] in ("completed", "failed", "cancelled"):
                break
            await asyncio.sleep(0.05)
    assert st["status"] == "completed"
    assert ("skip_and_export" in [a for _, a in export_env.tm.decisions_seen])
    assert st["succeeded_count"] == 2
    assert st["failed_count"] == 1
    assert st["failed_samples"][0]["error_reason"] == "HTTP 521"


async def test_retry_once_then_fallback_skip(export_env):
    res = await export_env.runner.start(
        target="https://blog.csdn.net/foo", platform="csdn",
        export_formats=["md"], on_partial_failure="retry_once",
    )
    tid = res["task_id"]
    async with asyncio.timeout(3.0):
        while True:
            st = await export_env.runner.status(tid)
            if st["status"] in ("completed", "failed", "cancelled"):
                break
            await asyncio.sleep(0.05)
    assert st["status"] == "completed"
    actions = [a for t, a in export_env.tm.decisions_seen if t == tid]
    assert actions[0] == "retry_failed"
    assert "skip_and_export" in actions[1:], "重试仍失败必须兜底跳过，绝不死锁"


async def test_fail_policy_cancels(export_env):
    res = await export_env.runner.start(
        target="https://blog.csdn.net/foo", platform="csdn",
        export_formats=["md"], on_partial_failure="fail",
    )
    tid = res["task_id"]
    async with asyncio.timeout(3.0):
        while True:
            st = await export_env.runner.status(tid)
            if st["status"] in ("completed", "failed", "cancelled"):
                break
            await asyncio.sleep(0.05)
    assert st["status"] == "cancelled"


# ---------------------------------------------------------------- 路径映射
async def test_files_mapped_to_real_paths(export_env):
    res = await export_env.runner.start(target="https://blog.csdn.net/foo", platform="csdn", export_formats=["md"])
    st = await export_env.runner.status(res["task_id"], wait_seconds=5)
    assert st["status"] == "completed"
    assert len(st["files"]) == 2
    for f in st["files"]:
        p = Path(f["file_path"])
        assert p.is_absolute() and p.is_file()
        assert f["size_bytes"] == p.stat().st_size > 0
        assert "/api/download/" not in f["file_path"]
    keys = {f["format_key"] for f in st["files"]}
    assert keys == {"md", "zip"}


async def test_custom_output_dir_atomic_copy(export_env, tmp_path):
    custom = export_env.settings.output_dir / "custom_sub"
    res = await export_env.runner.start(
        target="https://blog.csdn.net/foo", platform="csdn",
        export_formats=["md"], output_dir=str(custom),
    )
    st = await export_env.runner.status(res["task_id"], wait_seconds=5)
    assert st["status"] == "completed"
    for f in st["files"]:
        assert Path(f["file_path"]).parent == custom.resolve()
        assert Path(f["file_path"]).is_file()


async def test_output_dir_outside_whitelist_rejected(export_env, tmp_path):
    with pytest.raises(ToolError, match="白名单"):
        await export_env.runner.start(
            target="https://blog.csdn.net/foo", platform="csdn",
            export_formats=["md"], output_dir=str(tmp_path / "outside"),
        )


# ---------------------------------------------------------------- 防二次切片
async def test_articles_meta_prevents_double_slicing(export_env):
    urls = [f"https://blog.csdn.net/foo/article/details/{i}" for i in range(1, 11)]
    res = await export_env.runner.start(
        target=None, platform="csdn", article_urls=urls,
        export_formats=["md"], start_index=3, end_index=7,
    )
    tid = res["task_id"]
    req = export_env.tm.requests[tid]
    assert req.articles_meta is not None
    assert len(req.articles_meta) == 5, "MCP 必须预先完成切片"
    assert req.articles_meta[0]["url"] == urls[2]
    # 上游切片参数必须固定为全量，防止二次切片错位
    assert req.start_index == 1
    assert req.end_index is None
    assert req.max_articles is None


async def test_catalog_id_export_keeps_meta(export_env):
    store = CatalogStore()
    articles = [
        {"id": str(i), "title": f"文章{i}", "url": f"https://zhuanlan.zhihu.com/p/{i}",
         "publish_time": f"2026-01-{i:02d}", "content_type": "article", "column_title": "专栏A"}
        for i in range(1, 6)
    ]
    rec = CatalogRecord(
        catalog_id="cat_abcd1234", platform="zhihu", target="https://www.zhihu.com/people/x",
        author="知乎博主", category_name=None, declared_count=None,
        truncated=False, explanation=None, articles=articles,
    )
    store.put(rec)
    export_env.ctx.catalog_store = types.SimpleNamespace(get_record=lambda cid: store.get(cid))
    res = await export_env.runner.start(
        target=None, platform="auto", catalog_id="cat_abcd1234",
        article_urls=[articles[1]["url"], articles[3]["url"]],
        export_formats=["md"],
    )
    req = export_env.tm.requests[res["task_id"]]
    assert req.platform == "zhihu"
    assert len(req.articles_meta) == 2
    assert req.articles_meta[0]["column_title"] == "专栏A", "必须完整保留上游关键字段"
    assert req.author_name_override == "知乎博主"


async def test_catalog_missing_url_raises(export_env):
    store = CatalogStore()
    rec = CatalogRecord(
        catalog_id="cat_abcd1234", platform="csdn", target="https://blog.csdn.net/x",
        author="a", category_name=None, declared_count=None, truncated=False,
        explanation=None, articles=[{"id": "1", "title": "t", "url": "https://blog.csdn.net/x/article/1"}],
    )
    store.put(rec)
    export_env.ctx.catalog_store = types.SimpleNamespace(get_record=lambda cid: store.get(cid))
    with pytest.raises(ToolError, match="不在目录"):
        await export_env.runner.start(
            target=None, platform="auto", catalog_id="cat_abcd1234",
            article_urls=["https://blog.csdn.net/x/article/999"], export_formats=["md"],
        )


# ---------------------------------------------------------------- 并发与冲突
async def test_same_target_conflict_returns_existing(export_env):
    export_env.tm.ok_count = 0  # 无部分失败分支 -> 直接完成？改为让任务停留
    # 让任务保持运行：ok=0 fail=0 时会立即完成，这里用 SCRAPING 挂起版本
    async def slow_run(tid, request):
        task = export_env.tm.tasks[tid]
        task.status = St.SCRAPING
        await asyncio.sleep(30)

    export_env.tm._run = slow_run
    res1 = await export_env.runner.start(target="https://blog.csdn.net/foo", platform="csdn", export_formats=["md"])
    res2 = await export_env.runner.start(target="https://blog.csdn.net/foo", platform="csdn", export_formats=["md"])
    assert res1["task_id"] == res2["task_id"]
    assert "已有运行中" in res2["message"]
    export_env.tm.cancel_task(res1["task_id"])
    await export_env.runner.shutdown()


async def test_concurrency_limit(export_env):
    async def slow_run(tid, request):
        export_env.tm.tasks[tid].status = St.SCRAPING
        await asyncio.sleep(30)

    export_env.tm._run = slow_run
    ids = []
    for i in range(export_env.settings.max_export_jobs):
        r = await export_env.runner.start(target=f"https://blog.csdn.net/u{i}", platform="csdn", export_formats=["md"])
        ids.append(r["task_id"])
    with pytest.raises(ToolError, match="上限"):
        await export_env.runner.start(target="https://blog.csdn.net/overflow", platform="csdn", export_formats=["md"])
    await export_env.runner.shutdown()


# ---------------------------------------------------------------- 控制与恢复
async def test_control_actions(export_env):
    async def slow_run(tid, request):
        export_env.tm.tasks[tid].status = St.SCRAPING
        await asyncio.sleep(30)

    export_env.tm._run = slow_run
    res = await export_env.runner.start(target="https://blog.csdn.net/foo", platform="csdn", export_formats=["md"])
    tid = res["task_id"]
    await asyncio.sleep(0.05)

    r = await export_env.runner.control("pause", tid)
    assert r["ok"] and export_env.tm.tasks[tid].status == St.PAUSED
    r = await export_env.runner.control("resume", tid)
    assert r["ok"] and export_env.tm.tasks[tid].status == St.SCRAPING
    r = await export_env.runner.control("list_active", None)
    assert any(t["task_id"] == tid for t in r["tasks"])
    r = await export_env.runner.control("cancel", tid)
    assert r["ok"] and export_env.tm.tasks[tid].status == St.CANCELLED
    await export_env.runner.shutdown()


async def test_control_requires_task_id(export_env):
    with pytest.raises(ToolError, match="task_id"):
        await export_env.runner.control("pause", None)


async def test_unknown_task_raises(export_env):
    with pytest.raises(ToolError, match="不存在"):
        await export_env.runner.status("nope")


async def test_incomplete_list_resume_discard(export_env):
    r = await export_env.runner.control("list_incomplete", None)
    assert r["tasks"][0]["task_id"] == "old0001"
    r = await export_env.runner.control("resume_incomplete", "old0001")
    assert r["ok"] and r["task_id"] != "old0001"
    r = await export_env.runner.control("discard_incomplete", "old0001")
    assert r["ok"]
    await export_env.runner.shutdown()


# ---------------------------------------------------------------- wait_seconds 与清理
async def test_wait_seconds_returns_early_on_completion(export_env):
    res = await export_env.runner.start(target="https://blog.csdn.net/foo", platform="csdn", export_formats=["md"])
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    st = await export_env.runner.status(res["task_id"], wait_seconds=10)
    elapsed = loop.time() - t0
    assert st["status"] == "completed"
    assert elapsed < 5, "完成后必须立即返回，不空等满 wait_seconds"


async def test_shutdown_cancels_running(export_env):
    async def slow_run(tid, request):
        export_env.tm.tasks[tid].status = St.SCRAPING
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            raise

    export_env.tm._run = slow_run
    res = await export_env.runner.start(target="https://blog.csdn.net/foo", platform="csdn", export_formats=["md"])
    await asyncio.sleep(0.05)
    await export_env.runner.shutdown()
    assert export_env.tm.tasks[res["task_id"]].status == St.CANCELLED
    assert export_env.runner._monitors == {}


async def test_article_urls_ssrf_rejected(export_env):
    """article_urls 路径必须执行 SSRF 校验，拒绝私网/回环地址（铁律 10）。"""
    with pytest.raises(ToolError, match="内网|安全"):
        await export_env.runner.start(
            target=None,
            platform="custom_urls",
            article_urls=["http://127.0.0.1/secret"],
            export_formats=["md"],
        )


async def test_export_keyword_filter_on_catalog_and_target(export_env):
    """start_export_task 的 keyword 参数在 catalog_id 与 target 两条路径均生效。"""
    store = CatalogStore()
    articles = [
        {"id": "1", "title": "RAG 架构实战", "url": "https://zhuanlan.zhihu.com/p/1", "publish_time": "2026-01-01"},
        {"id": "2", "title": "散文随笔", "url": "https://zhuanlan.zhihu.com/p/2", "publish_time": "2026-01-02"},
        {"id": "3", "title": "深入理解 rag 检索", "url": "https://zhuanlan.zhihu.com/p/3", "publish_time": "2026-01-03"},
    ]
    rec = CatalogRecord(
        catalog_id="cat_kw1234", platform="zhihu", target="https://www.zhihu.com/people/demo",
        author="演示博主", category_name=None, declared_count=3, truncated=False,
        explanation=None, articles=articles,
    )
    store.put(rec)

    async def fake_discover(*a, **kw):
        return rec

    export_env.ctx.catalog_store = types.SimpleNamespace(
        get_record=lambda cid: store.get(cid),
        discover=fake_discover,
    )
    r1 = await export_env.runner.start(
        target=None, platform="auto", catalog_id="cat_kw1234",
        export_formats=["md"], keyword="RAG",
    )
    req1 = export_env.tm.requests[r1["task_id"]]
    assert [a["id"] for a in req1.articles_meta] == ["1", "3"]
    await export_env.runner.status(r1["task_id"], wait_seconds=3)

    r2 = await export_env.runner.start(
        target="https://www.zhihu.com/people/demo", platform="zhihu",
        export_formats=["md"], keyword="rag",
    )
    req2 = export_env.tm.requests[r2["task_id"]]
    assert [a["id"] for a in req2.articles_meta] == ["1", "3"]
    await export_env.runner.shutdown()


async def test_retry_once_survives_decision_event_race(export_env):
    """复现上游先 broadcast 再建 decision_events 的竞态：首次 handle_decision 返回 False 时，
    retry_once 不得提前消耗重试额度而退化成 skip_and_export。"""
    export_env.tm.fail_on_retry = False
    orig_handle = export_env.tm.handle_decision
    calls = 0

    async def racy_handle(task_id, action):
        nonlocal calls
        calls += 1
        if calls == 1:
            export_env.tm.decisions_seen.append((task_id, f"missed:{action}"))
            return False
        return await orig_handle(task_id, action)

    export_env.tm.handle_decision = racy_handle
    res = await export_env.runner.start(
        target="https://blog.csdn.net/foo", platform="csdn",
        export_formats=["md"], on_partial_failure="retry_once",
    )
    st = await export_env.runner.status(res["task_id"], wait_seconds=5)
    assert st["status"] == "completed"
    actions = [a for t, a in export_env.tm.decisions_seen if t == res["task_id"]]
    assert "missed:retry_failed" in actions
    assert "retry_failed" in actions
    assert "skip_and_export" not in actions, "首次未送达时应重发 retry_failed，而不是退化为 skip_and_export"


async def test_resume_incomplete_respects_concurrency_limit(export_env):
    """并发已满时 resume_incomplete 必须先拒绝，不得先启动上游任务再卡死信号量。"""
    async def slow_run(tid, request):
        export_env.tm.tasks[tid].status = St.SCRAPING
        await asyncio.sleep(30)

    export_env.tm._run = slow_run
    resumed_called = []
    orig_resume = export_env.tm.resume_incomplete_task

    def spy_resume(tid, client_id=None):
        resumed_called.append(tid)
        return orig_resume(tid, client_id=client_id)

    export_env.tm.resume_incomplete_task = spy_resume
    for i in range(export_env.settings.max_export_jobs):
        await export_env.runner.start(target=f"https://blog.csdn.net/u{i}", platform="csdn", export_formats=["md"])

    with pytest.raises(ToolError, match="上限"):
        await export_env.runner.control("resume_incomplete", "old0001")
    assert resumed_called == [], "并发满时绝不能调用上游 resume_incomplete_task"
    await export_env.runner.shutdown()


async def test_article_urls_extracts_juejin_and_jianshu_real_ids(export_env):
    """直传 article_urls 时必须提取掘金数字 ID 与简书文章 slug，不能用假 mcp_1 导致 API 失败。"""
    r1 = await export_env.runner.start(
        target=None, platform="auto",
        article_urls=["https://juejin.cn/post/7300000000000000001"],
        export_formats=["md"],
    )
    req1 = export_env.tm.requests[r1["task_id"]]
    assert req1.platform == "juejin"
    assert req1.articles_meta[0]["id"] == "7300000000000000001"
    await export_env.runner.status(r1["task_id"], wait_seconds=3)

    r2 = await export_env.runner.start(
        target=None, platform="auto",
        article_urls=["https://www.jianshu.com/p/abcdef123456"],
        export_formats=["md"],
    )
    req2 = export_env.tm.requests[r2["task_id"]]
    assert req2.platform == "jianshu"
    assert req2.articles_meta[0]["id"] == "abcdef123456"
    await export_env.runner.shutdown()


async def test_multi_url_target_platform_detection(export_env):
    """多行 URL 除微信多合集外一律归 custom_urls，与上游 TaskManager._detect_platform 一致。"""
    from blogdistiller_mcp.engine.export_runner import _detect_target_platform

    assert _detect_target_platform(
        "https://blog.csdn.net/a/article/details/1\nhttps://blog.csdn.net/b/article/details/2"
    ) == "custom_urls"
    assert _detect_target_platform(
        "https://mp.weixin.qq.com/mp/appmsgalbum?album_id=1\nhttps://mp.weixin.qq.com/mp/appmsgalbum?album_id=2"
    ) == "wechat"
    assert _detect_target_platform("https://www.zhihu.com/people/yibeigen") == "zhihu"


async def test_export_sort_by_newest_takes_latest_articles(export_env):
    """sort_by='newest' + max_articles=2 必须先按时间倒序再切片，准确抓到最新篇目。"""
    store = CatalogStore()
    articles = [
        {"id": "old", "title": "最早文章", "url": "https://zhuanlan.zhihu.com/p/1", "publish_time": "2024-01-01"},
        {"id": "mid", "title": "中间文章", "url": "https://zhuanlan.zhihu.com/p/2", "publish_time": "2025-06-01"},
        {"id": "new", "title": "最新文章", "url": "https://zhuanlan.zhihu.com/p/3", "publish_time": "2026-12-05"},
    ]
    rec = CatalogRecord(
        catalog_id="cat_sort12", platform="zhihu", target="https://www.zhihu.com/people/demo",
        author="博主", category_name=None, declared_count=3, truncated=False,
        explanation=None, articles=articles,
    )
    store.put(rec)
    export_env.ctx.catalog_store = types.SimpleNamespace(get_record=lambda cid: store.get(cid))
    res = await export_env.runner.start(
        target=None, platform="auto", catalog_id="cat_sort12",
        export_formats=["md"], sort_by="newest", max_articles=2,
    )
    req = export_env.tm.requests[res["task_id"]]
    assert [a["id"] for a in req.articles_meta] == ["new", "mid"]
    await export_env.runner.shutdown()