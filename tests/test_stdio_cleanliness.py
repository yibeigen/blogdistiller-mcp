"""Milestone 4 验收：真实 stdio 子进程冒烟测试（stdout 零杂音，铁律 3）。

1) 官方 Client(StdioServerParameters(...)) 端到端 list_tools + call_tool；
2) 直接捕获原始子进程 stdout，断言每一非空行均为严格合法 JSON-RPC。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC = PROJECT_ROOT / "src"


def _env(tmp_path: Path | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    # 禁用微信 CWD 守卫，避免子进程 chdir 影响；数据目录隔离到临时目录
    env["BLOGDISTILLER_DISABLE_WECHAT_CWD_GUARD"] = "1"
    env["BLOGDISTILLER_LOG_LEVEL"] = "WARNING"
    if tmp_path is not None:
        env["BLOGDISTILLER_DATA_DIR"] = str(tmp_path / "data")
        env["BLOGDISTILLER_OUTPUT_DIR"] = str(tmp_path / "out")
    return env


# ---------------------------------------------------------------- 官方 Client 端到端
async def test_stdio_client_end_to_end(tmp_path):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "blogdistiller_mcp"],
        env=_env(tmp_path),
        cwd=str(PROJECT_ROOT),
    )
    async with Client(params) as client:
        tools = await client.list_tools()
        names = {t.name for t in tools.tools}
        assert len(names) == 11
        assert "fetch_article" in names and "start_export_task" in names

        res = await client.call_tool("list_platforms", {})
        assert not res.is_error
        sc = res.structured_content
        assert sc and len(sc["platforms"]) == 12
        assert sc["environment"]["data_dir"] == str(tmp_path / "data")

        # ToolError 通道同样经真实 stdio 验证
        err = await client.call_tool("fetch_article", {"url": "file:///etc/passwd"})
        assert err.is_error


# ---------------------------------------------------------------- 原始 stdout 洁净度
def test_raw_stdout_every_line_is_jsonrpc(tmp_path):
    """手动发起 initialize -> initialized -> tools/list -> tools/call -> 关闭，
    逐行断言 stdout 是严格 JSON-RPC；任何 print/GBK 乱码/警告都会立即失败。"""
    proc = subprocess.Popen(
        [sys.executable, "-m", "blogdistiller_mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_env(tmp_path),
        cwd=str(PROJECT_ROOT),
    )

    def send(obj: dict) -> None:
        proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
        proc.stdin.flush()

    def read_response(expect_id: int) -> dict:
        while True:
            raw = proc.stdout.readline()
            assert raw, "子进程 stdout 意外关闭"
            line = raw.decode("utf-8").strip()  # 非 UTF-8 直接抛异常 = 杂音
            if not line:
                continue
            msg = json.loads(line)  # 非 JSON 直接抛异常 = 杂音
            assert msg.get("jsonrpc") == "2.0", f"非 JSON-RPC 行: {line[:120]}"
            if msg.get("id") == expect_id:
                return msg

    try:
        send({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "raw-probe", "version": "0.0.1"},
            },
        })
        init = read_response(1)
        assert "result" in init and init["result"]["serverInfo"]["name"] == "blogdistiller-mcp"

        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools = read_response(2)
        assert len(tools["result"]["tools"]) == 11

        send({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "list_platforms", "arguments": {}},
        })
        call = read_response(3)
        result = call["result"]
        assert result.get("isError") is not True
        assert result.get("structuredContent", {}).get("platforms")
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        stderr_text = proc.stderr.read().decode("utf-8", errors="replace")
        proc.stderr.close()
    # 收尾后再次全量断言：残余 stdout 必须为空或全部合法 JSON-RPC
    leftover = proc.stdout.read().decode("utf-8", errors="strict")
    proc.stdout.close()
    for line in leftover.splitlines():
        if line.strip():
            msg = json.loads(line)
            assert msg.get("jsonrpc") == "2.0", f"退出阶段杂音: {line[:120]}"


def test_import_phase_no_stdout_noise(tmp_path):
    """启动前（stdio_server 接管 fd 1 之前）import 阶段零输出：
    python -c 'import blogdistiller_mcp.cli' 的 stdout 必须完全为空。"""
    proc = subprocess.run(
        [sys.executable, "-c", "import blogdistiller_mcp.cli; import blogdistiller_mcp.server"],
        capture_output=True,
        env=_env(tmp_path),
        cwd=str(PROJECT_ROOT),
        timeout=60,
    )
    assert proc.returncode == 0
    assert proc.stdout == b"", f"import 期 stdout 污染: {proc.stdout[:200]!r}"