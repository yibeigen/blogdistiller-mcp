"""新体验与性能回归：选项确认硬门禁（上次选择置顶）、保存目录持久化、深度图片压缩与内存上限、
弹性失败诊断、超轻量本机可视化进度看板（127.0.0.1 + Token 鉴权）。
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import types
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image

from blogdistiller_mcp.config import Settings
from blogdistiller_mcp.engine.export_runner import ExportRunner
from blogdistiller_mcp.engine.loader import (
    EngineLoader,
    _install_image_compression_guard,
    compress_image_bytes_smart,
)
from blogdistiller_mcp.engine.preferences import (
    PreferenceStore,
    validate_user_chosen_output_dir,
)
from blogdistiller_mcp.engine.progress_ui import (
    GITHUB_REPO_URL,
    compute_smooth_progress,
    diagnose_failures,
    render_text_progress_bar,
)
from tests.test_export_runner import FakeRequest, FakeTaskManager


def _make_runner(settings: Settings, *, allow_user_dirs: bool = True):
    settings.allow_user_chosen_output_dir = allow_user_dirs
    loader = EngineLoader(settings)
    loader.modules = {"models": types.SimpleNamespace(TaskCreateRequest=FakeRequest)}
    loader._loaded = True
    tm = FakeTaskManager(settings)
    ctx = types.SimpleNamespace(catalog_store=None)
    return ExportRunner(settings, loader, ctx, task_manager=tm), tm


# ---------------------------------------------------------------- 1. 选项确认门禁 & 上次选择置顶
async def test_confirmation_gate_puts_last_choice_first_and_remembers_fixed_dir(settings, tmp_path):
    # 预先写入桌面端激活键，确保偏好写入绝不破坏桌面端数据
    (settings.data_dir / "client_settings.json").write_text(
        json.dumps({"ybg_license_code": "1588"}), encoding="utf-8"
    )
    runner, tm = _make_runner(settings)
    workspace = tmp_path / "my_workspace"
    workspace.mkdir()
    fixed = tmp_path / "my_fixed_archive"

    # 第一次未确认 -> 不启动任务，返回确认单，推荐当前工作区文件夹
    c1 = await runner.start(
        target="https://blog.csdn.net/foo",
        platform="csdn",
        export_formats=["md"],
        confirmed_by_user=False,
        workspace_dir=workspace,
    )
    assert c1["status"] == "needs_confirmation"
    assert c1["task_id"] == ""
    assert tm.tasks == {}, "未确认绝不能启动下载"
    opts1 = c1["confirmation_options"]
    assert opts1["quick_reuse_last"] is None
    assert opts1["recommended_output_dir"] == str(workspace)
    assert any(str(workspace) == d["value"] for d in opts1["output_dir_choices"])

    # 用户确认：选 PDF+MD、不配图、保存到 fixed 并记住为固定目录
    started = await runner.start(
        target="https://blog.csdn.net/foo",
        platform="csdn",
        export_formats=["pdf", "md"],
        image_mode="none",
        output_dir=str(fixed),
        save_as_fixed_dir=True,
        confirmed_by_user=True,
        workspace_dir=workspace,
    )
    assert started["status"] == "pending" and started["task_id"]
    assert started["output_dir"] == str(fixed.resolve())
    assert started["progress_url"] and "127.0.0.1" in started["progress_url"]
    await runner.status(started["task_id"], wait_seconds=5)

    # 桌面端激活码必须完整保留
    raw_cfg = json.loads((settings.data_dir / "client_settings.json").read_text(encoding="utf-8"))
    assert raw_cfg["ybg_license_code"] == "1588"

    # 第二次发起下载（未确认）-> 「使用上一次配置」放最前，格式/图片/固定目录均排首位！
    c2 = await runner.start(
        target="https://blog.csdn.net/bar",
        platform="csdn",
        export_formats=["md"],
        confirmed_by_user=False,
        workspace_dir=workspace,
    )
    opts2 = c2["confirmation_options"]
    assert opts2["quick_reuse_last"] is not None
    assert "使用上一次" in opts2["quick_reuse_last"]["label"]
    assert opts2["format_choices"][0]["value"] == "pdf"
    assert "上次选择" in opts2["format_choices"][0]["label"]
    assert opts2["image_mode_choices"][0]["value"] == "none"
    assert "上次选择" in opts2["image_mode_choices"][0]["label"]
    assert opts2["output_dir_choices"][0]["value"] == str(fixed.resolve())
    assert "固定保存位置" in opts2["output_dir_choices"][0]["label"]

    # 用户说改回默认当前文件夹（reset_fixed_dir=True）
    s2 = await runner.start(
        target="https://blog.csdn.net/bar",
        platform="csdn",
        export_formats=["md"],
        image_mode="compressed",
        reset_fixed_dir=True,
        confirmed_by_user=True,
        workspace_dir=workspace,
    )
    assert s2["output_dir"] == str(workspace.resolve())
    assert PreferenceStore(settings.data_dir).load().fixed_output_dir is None
    await runner.shutdown()


def test_user_output_dir_blocks_sensitive_system_paths(tmp_path):
    good = tmp_path / "notes"
    assert validate_user_chosen_output_dir(str(good)) == good.resolve()
    with pytest.raises(ToolError, match="密钥|凭据"):
        validate_user_chosen_output_dir(str(tmp_path / ".ssh" / "out"))
    if os.name == "nt":
        with pytest.raises(ToolError, match="系统目录"):
            validate_user_chosen_output_dir(r"C:\Windows\Temp\bd_test")
        with pytest.raises(ToolError, match="根目录"):
            validate_user_chosen_output_dir("C:\\")


# ---------------------------------------------------------------- 2. 图片深度压缩与内存上限
def test_smart_image_compression_shrinks_1080p_fake_rgba_screenshot():
    # 模拟知乎/公众号常见 1080x2200 假透明 RGBA PNG 截图（带彩色条纹模拟复杂内容）
    im = Image.new("RGBA", (1080, 2200), (245, 247, 250, 255))
    px = im.load()
    for y in range(0, 2200, 4):
        for x in range(0, 1080, 4):
            px[x, y] = ((x * 7) % 255, (y * 3) % 255, ((x + y) * 5) % 255, 255)
    raw_bio = io.BytesIO()
    im.save(raw_bio, format="PNG")
    raw_bytes = raw_bio.getvalue()

    comp_bytes, ext, mime = compress_image_bytes_smart(raw_bytes)
    assert ext == ".jpg" and mime == "image/jpeg", "应输出优化 JPEG，防止 Word/PDF 把 WebP 膨胀为 10 倍无损 PNG"
    assert len(comp_bytes) < len(raw_bytes)
    with Image.open(io.BytesIO(comp_bytes)) as out_im:
        assert out_im.size[0] <= 860 and out_im.size[1] <= 1800
        assert out_im.mode == "RGB"

    # WebP 输入也必须转为 JPEG，避免 python-docx 二次转成巨大 PNG
    webp_bio = io.BytesIO()
    im.convert("RGB").save(webp_bio, format="WEBP", quality=75)
    comp2, ext2, mime2 = compress_image_bytes_smart(webp_bio.getvalue())
    assert ext2 == ".jpg" and mime2 == "image/jpeg" and len(comp2) > 0


async def test_image_cache_guard_bounds_memory():
    from collections import OrderedDict

    cache_dict: OrderedDict = OrderedDict()

    async def fake_dl(client, url):
        # 每张图 512KB，连续下载 100 张本会占用 50MB
        blob = b"x" * (512 * 1024)
        cache_dict[url] = (blob, "image/png")
        return blob, "image/png"

    mod = types.SimpleNamespace(
        _MAX_IMAGE_CACHE_ENTRIES=600,
        _GLOBAL_IMAGE_BYTES_CACHE=cache_dict,
        compress_image_bytes=lambda b, max_width=1200, quality=75: (b, ".jpg", "image/jpeg"),
        download_image_bytes=fake_dl,
    )
    _install_image_compression_guard(mod)
    assert mod._MAX_IMAGE_CACHE_ENTRIES == 80
    for i in range(100):
        await mod.download_image_bytes(None, f"https://img.example.com/{i}.png")
    total_bytes = sum(len(v[0]) for v in cache_dict.values())
    assert len(cache_dict) <= 80
    assert total_bytes <= 20 * 1024 * 1024, "图片缓存运行内存必须严格控制在 20MB 以内"


# ---------------------------------------------------------------- 3. 轻量进度看板 & 弹性诊断
def test_diagnose_failures_and_progress_bar():
    bar = render_text_progress_bar(70.0, current=49, total=70, succeeded=48, failed=1, status="scraping")
    assert "70.0%" in bar and "49/70" in bar and "✅48 ❌1" in bar

    diag = diagnose_failures(
        [
            {"title": "盐选文", "url": "https://zhuanlan.zhihu.com/p/1", "error_reason": "盐选会员专享"},
            {"title": "风控文", "url": "https://zhuanlan.zhihu.com/p/2", "error_reason": "内容提取失败或需要登录知乎账号"},
            {"title": "超时文", "url": "https://blog.csdn.net/p/3", "error_reason": "HTTP 521 timeout"},
        ],
        platform="zhihu",
        retried=True,
    )
    assert diag["total_failed"] == 3
    assert diag["categories"]["paywall_or_deleted"] == 1
    assert diag["categories"]["auth_required"] == 1
    assert diag["categories"]["rate_limited_or_timeout"] == 1
    assert "check_auth_status" in (diag["recommended_action"] or "")
    assert "自动重试" in diag["summary"]


async def test_local_progress_dashboard_security_and_endpoints(settings):
    runner, tm = _make_runner(settings)
    res = await runner.start(
        target="https://blog.csdn.net/foo",
        platform="csdn",
        export_formats=["md"],
        confirmed_by_user=True,
        open_progress_ui=False,
    )
    tid = res["task_id"]
    url = res["progress_url"]
    assert url and url.startswith("http://127.0.0.1:")

    # 等待任务完成并检查进度条与诊断字段
    st = await runner.status(tid, wait_seconds=5)
    assert st["status"] == "completed"
    assert st["progress_bar"] and "100.0%" in st["progress_bar"]
    assert st["progress_url"] == url
    assert st["diagnostics"]["total_failed"] == 1

    # 无 Token 访问必须被 403 拒绝
    no_token_url = url.split("?", 1)[0]
    with pytest.raises(urllib.error.HTTPError) as ei:
        await asyncio.to_thread(urllib.request.urlopen, no_token_url, timeout=3)
    assert ei.value.code == 403

    # 带 Token 访问 HTML 页面（含 GitHub 链接与官网 logo-icon.svg）与 JSON 接口
    html_text = await asyncio.to_thread(lambda: urllib.request.urlopen(url, timeout=3).read().decode("utf-8"))
    assert "博萃 BlogDistiller" in html_text
    assert GITHUB_REPO_URL in html_text
    assert "/assets/logo-icon.svg" in html_text

    # 官网同款 SVG 图标与 favicon-32.png 必须正常可访问
    base_url = url.split("/task/", 1)[0]
    logo_svg = await asyncio.to_thread(lambda: urllib.request.urlopen(base_url + "/assets/logo-icon.svg", timeout=3).read().decode("utf-8"))
    assert "<svg" in logo_svg and "drop-grad" in logo_svg
    fav_png = await asyncio.to_thread(lambda: urllib.request.urlopen(base_url + "/favicon-32.png", timeout=3).read())
    assert fav_png[:8] == b"\x89PNG\r\n\x1a\n"

    api_url = url.replace(f"/task/{tid}", f"/api/task/{tid}")
    api_data = json.loads(
        await asyncio.to_thread(lambda: urllib.request.urlopen(api_url, timeout=3).read().decode("utf-8"))
    )
    assert api_data["task_id"] == tid
    assert api_data["status"] == "completed"
    assert len(api_data["files"]) == 2
    assert api_data["diagnostics"]["total_failed"] == 1
    await runner.shutdown()


def test_compute_smooth_progress_interpolates_substages():
    """子阶段进度解析：抓第一篇与导出配图/打包期间不能卡在 0% 或 82%。"""
    p_start = compute_smooth_progress(status="scraping_articles", raw_percent=0.0, current_index=1, total_articles=5)
    assert 5.0 <= p_start <= 20.0
    p_img = compute_smooth_progress(
        status="exporting", raw_percent=82.0, message="正在智能归档文章配图 (60/120 张)..."
    )
    assert 84.0 <= p_img <= 89.0
    p_pdf = compute_smooth_progress(
        status="exporting", raw_percent=82.0, message="正在生成单篇独立 PDF (4/5)..."
    )
    assert 94.0 <= p_pdf <= 99.0
    assert compute_smooth_progress(status="completed", raw_percent=82.0) == 100.0
