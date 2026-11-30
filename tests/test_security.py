"""Milestone 0 验收：SSRF、路径穿越、凭据脱敏、stdout 隔离（规格书 9 节）。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from blogdistiller_mcp.security import (
    redact_secrets,
    validate_external_url,
    validate_output_path,
)
from blogdistiller_mcp.logging_setup import suppress_stdout_to_stderr


# ---------------------------------------------------------------- SSRF：协议
@pytest.mark.parametrize(
    "url",
    [
        "file:///C:/Windows/win.ini",
        "ftp://example.com/a",
        "javascript:alert(1)",
        "data:text/html,hello",
        "gopher://127.0.0.1:6379/_INFO",
    ],
)
async def test_reject_non_http_scheme(url):
    with pytest.raises(ToolError):
        await validate_external_url(url)


async def test_reject_empty_and_malformed():
    for bad in ("", "   ", "not a url", "http://", "http://@host/a", "http://user@evil.com/x"):
        with pytest.raises(ToolError):
            await validate_external_url(bad)


# ---------------------------------------------------------------- SSRF：私网
@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/x",
        "http://127.8.9.10:8080/admin",
        "http://169.254.169.254/latest/meta-data/",  # 云元数据
        "http://[::1]/x",
        "http://[::ffff:127.0.0.1]/x",
        "http://10.0.0.5/a",
        "http://192.168.1.1/a",
        "http://172.16.0.1/a",
        "http://0.0.0.0/a",
        "http://localhost:8000/a",
        "http://foo.localhost/a",
        "http://printer.local/a",
        "http://db.internal/a",
    ],
)
async def test_reject_private_and_loopback(url):
    with pytest.raises(ToolError, match="内网|本机|安全"):
        await validate_external_url(url)


async def test_allow_private_when_explicitly_enabled():
    # 显式开启（本地测试场景）时回环地址允许通过
    assert await validate_external_url("http://127.0.0.1:9/x", allow_private=True)


async def test_dns_resolved_private_rejected(monkeypatch):
    # 域名解析到私网 IP 同样必须拦截（DNS rebinding 防线）
    import blogdistiller_mcp.security as sec

    def fake_getaddrinfo(host, port, *a, **kw):
        return [(2, 1, 6, "", ("10.1.2.3", 0))]

    monkeypatch.setattr(sec.socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ToolError):
        await validate_external_url("https://sneaky.example.com/article")


async def test_fake_ip_proxy_dns_allowed(monkeypatch):
    # Clash 等代理 fake-IP 模式：公网域名解析到 198.18.0.0/15 基准段，
    # 实际连接由代理隧道转发到真实公网，应放行（否则代理环境下全部域名被误杀）
    import blogdistiller_mcp.security as sec

    def fake_getaddrinfo(host, port, *a, **kw):
        return [(2, 1, 6, "", ("198.18.0.62", 0))]

    monkeypatch.setattr(sec.socket, "getaddrinfo", fake_getaddrinfo)
    assert await validate_external_url("https://www.cnblogs.com/foo/p/1.html")


async def test_fake_ip_mixed_with_real_private_rejected(monkeypatch):
    # fake-IP 与真实私网混合解析：不认定为纯代理模式，仍拦截
    import blogdistiller_mcp.security as sec

    def fake_getaddrinfo(host, port, *a, **kw):
        return [(2, 1, 6, "", ("198.18.0.62", 0)), (2, 1, 6, "", ("192.168.1.1", 0))]

    monkeypatch.setattr(sec.socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ToolError):
        await validate_external_url("https://mixed.example.com/x")


async def test_public_literal_ip_passes():
    # 字面量公网 IP 不触发 DNS，直接放行
    assert await validate_external_url("https://93.184.216.34/a") == "https://93.184.216.34/a"


# ---------------------------------------------------------------- 路径白名单
def test_output_path_inside_root(tmp_path):
    root = tmp_path / "downloads"
    root.mkdir()
    p = validate_output_path(str(root / "sub" / "a.md"), [root])
    assert p == (root / "sub" / "a.md").resolve()
    assert p.parent.is_dir()


def test_output_path_traversal_rejected(tmp_path):
    root = tmp_path / "downloads"
    root.mkdir()
    with pytest.raises(ToolError, match="白名单"):
        validate_output_path(str(root / ".." / ".." / "evil.md"), [root])
    with pytest.raises(ToolError, match="白名单"):
        validate_output_path(str(tmp_path / "outside.md"), [root])


def test_output_path_null_byte_rejected(tmp_path):
    with pytest.raises(ToolError):
        validate_output_path(str(tmp_path) + "/a\x00.md", [tmp_path])


def test_output_path_root_itself_as_dir(tmp_path):
    p = validate_output_path(str(tmp_path), [tmp_path], is_dir=True)
    assert p == tmp_path.resolve()


# ---------------------------------------------------------------- 凭据脱敏
def test_redact_cookie_kv():
    raw = "请求失败 z_c0=2|1:0|10:abcdefSECRET; SUB=_2AkMRsecretValue; pass_ticket=AbCdEf123"
    out = redact_secrets(raw)
    assert "abcdefSECRET" not in out
    assert "secretValue" not in out
    assert "AbCdEf123" not in out
    assert "[REDACTED]" in out


def test_redact_cookie_header_and_appmsg_token():
    raw = "Cookie: wxuin=123456; pass_ticket=SECRET_TICKET\nappmsg_token=1043_SECRETTOKEN&x=1"
    out = redact_secrets(raw)
    assert "SECRET_TICKET" not in out
    assert "SECRETTOKEN" not in out
    assert "wxuin=123456" not in out


def test_redact_keeps_normal_text():
    raw = "抓取失败：HTTP 521，请检查 https://blog.csdn.net/foo/article/details/123"
    assert redact_secrets(raw) == raw


# ---------------------------------------------------------------- stdout 隔离
def test_suppress_stdout_redirects_print(capsys):
    with suppress_stdout_to_stderr():
        print("上游杂音必须去 stderr")
        assert sys.stdout is sys.stderr
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "上游杂音必须去 stderr" in captured.err
    assert sys.stdout is not sys.stderr


def test_suppress_stdout_restores_on_exception():
    original = sys.stdout
    with pytest.raises(RuntimeError):
        with suppress_stdout_to_stderr():
            raise RuntimeError("boom")
    assert sys.stdout is original