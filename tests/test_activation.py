"""激活守卫验收：一次激活永久有效、桌面端状态共享、拦截范围对齐、口令零回显。"""

from __future__ import annotations

import json
import types

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from blogdistiller_mcp.engine.activation import ActivationGate, ACTIVATION_HINT


@pytest.fixture
def gate(settings, monkeypatch):
    monkeypatch.delenv("BLOGDISTILLER_DISABLE_ACTIVATION", raising=False)
    return ActivationGate(settings)


def _write_desktop_settings(settings, code):
    (settings.data_dir / "client_settings.json").write_text(
        json.dumps({"ybg_license_code": code, "blogdistiller_default_save_dir": "D:\\x"}),
        encoding="utf-8",
    )


# ---------------------------------------------------------------- 基本门槛
def test_not_activated_by_default(gate):
    assert gate.is_activated() is False
    with pytest.raises(ToolError, match="艺杯羹"):
        gate.require()


def test_wrong_code_rejected_without_echo(gate):
    with pytest.raises(ToolError) as ei:
        gate.activate("9999")
    assert "9999" not in str(ei.value), "错误信息不得回显用户输入"
    assert gate.is_activated() is False


def test_empty_code_rejected(gate):
    with pytest.raises(ToolError):
        gate.activate("  ")


def test_activate_once_permanent(settings, gate, monkeypatch):
    gate.activate("1588")
    assert gate.is_activated() is True
    gate.require()  # 不抛
    # 新进程（新实例）读同一文件仍激活 —— 一次验证永久有效
    gate2 = ActivationGate(settings)
    assert gate2.is_activated() is True


def test_activation_preserves_desktop_keys(settings, gate):
    _write_desktop_settings(settings, "0000")
    gate.activate("1588")
    data = json.loads((settings.data_dir / "client_settings.json").read_text(encoding="utf-8"))
    assert data["blogdistiller_default_save_dir"] == "D:\\x", "不得破坏桌面端其他设置键"
    assert data["ybg_license_code"] == "1588"


# ---------------------------------------------------------------- 桌面端共享
def test_desktop_activated_means_mcp_activated(settings, gate):
    _write_desktop_settings(settings, "1588")
    assert gate.is_activated() is True, "桌面端已激活，MCP 必须零验证直通"
    gate.require()


def test_desktop_wrong_code_not_activated(settings, gate):
    _write_desktop_settings(settings, "1234")
    assert gate.is_activated() is False


# ---------------------------------------------------------------- 开关
def test_disable_env(settings, monkeypatch):
    monkeypatch.setenv("BLOGDISTILLER_DISABLE_ACTIVATION", "1")
    g = ActivationGate(settings)
    assert g.is_activated() is True
    g.require()


# ---------------------------------------------------------------- 拦截范围（工具层）
@pytest.fixture
def gated_ctx(settings, monkeypatch):
    from blogdistiller_mcp.context import AppContext
    monkeypatch.delenv("BLOGDISTILLER_DISABLE_ACTIVATION", raising=False)
    ctx = AppContext.create(settings)
    ctx.activation_gate = ActivationGate(settings)
    ctx.loader.modules = {
        "cache": types.SimpleNamespace(
            get_cached_article=lambda url: None, save_cached_article=lambda a: None
        ),
        "sohu_img_crypto": types.SimpleNamespace(has_encrypted_image_urls=lambda *a, **k: False),
    }
    ctx.loader._loaded = True
    return ctx


async def test_gate_blocks_catalog_and_export_but_not_fetch(gated_ctx):
    from mcp import Client
    from blogdistiller_mcp.server import build_server

    server = build_server(ctx=gated_ctx)
    async with Client(server) as c:
        # 目录检索被拦截，错误信息含获取口令指引
        r = await c.call_tool("list_author_articles", {"target": "https://blog.csdn.net/foo"})
        assert r.is_error and "艺杯羹" in r.content[0].text
        # 导出被拦截
        r = await c.call_tool("start_export_task", {"target": "https://blog.csdn.net/foo"})
        assert r.is_error and "activate_software" in r.content[0].text
        # 缓存检索不受影响
        r = await c.call_tool("search_cached_articles", {})
        assert not r.is_error
        # 激活工具存在且错误口令不回显
        r = await c.call_tool("activate_software", {"code": "0000"})
        assert r.is_error and "0000" not in r.content[0].text
        # 正确口令激活成功，返回值不含口令
        r = await c.call_tool("activate_software", {"code": "1588"})
        assert not r.is_error
        sc = r.structured_content
        assert sc["activated"] is True
        assert "1588" not in json.dumps(sc, ensure_ascii=False)
        # 激活后目录检索不再被激活门槛拦截（会因 Mock 引擎缺目录服务报别的错，但不再是激活提示）
        r = await c.call_tool("list_author_articles", {"target": "https://blog.csdn.net/foo"})
        if r.is_error:
            assert "activate_software" not in r.content[0].text