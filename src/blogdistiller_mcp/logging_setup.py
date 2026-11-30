"""stderr 日志配置 + stdout 隔离守卫（规格书 4.2 节，铁律 2/3）。

- stdio 模式下 stdout 是 JSON-RPC 专用通道，任何 print() 都是协议污染；
- 诊断日志一律走 logging -> sys.stderr；
- 上游引擎调用外层必须包 suppress_stdout_to_stderr()。
"""

from __future__ import annotations

import contextlib
import logging
import sys
from typing import Iterator

_NOISY_LOGGERS = ("httpx", "httpcore", "uvicorn", "uvicorn.access", "uvicorn.error", "asyncio", "playwright")


def configure_stderr_logging(level: str = "INFO") -> None:
    """在导入任何业务模块之前调用：stderr UTF-8 化 + logging 绑定 stderr。"""
    # Windows GBK 控制台下打印中文/Emoji 会 UnicodeEncodeError，必须 UTF-8 化
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass
    logging.basicConfig(
        stream=sys.stderr,
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        force=True,
    )
    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


@contextlib.contextmanager
def suppress_stdout_to_stderr() -> Iterator[None]:
    """把 Python 层 sys.stdout 重定向到 sys.stderr（不触碰底层 fd）。

    仅重定向 Python 对象层，绝不 os.dup2 —— mcp 2.3.0 的 stdio_server()
    已用 os.dup(1) 接管原始 fd 1 发送 JSON-RPC，替换 fd 会破坏协议通道。
    """
    old_stdout = sys.stdout
    sys.stdout = sys.stderr
    try:
        yield
    finally:
        sys.stdout = old_stdout