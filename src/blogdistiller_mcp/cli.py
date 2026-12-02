"""CLI 参数解析与启动入口（规格书 7.2）。

顶部先做 stderr UTF-8 化与日志配置，再导入业务模块（铁律 3：启动前零上游导入）。
"""

from __future__ import annotations

import argparse
import os
import sys

from .logging_setup import configure_stderr_logging


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="blogdistiller-mcp",
        description="BlogDistiller · 博萃多平台文章抓取与知识归档 MCP Server",
    )
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1", help="streamable-http 监听地址（默认仅本机）")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--repo-path", default=None, help="博萃上游源码仓库根目录")
    parser.add_argument("--data-dir", default=None, help="缓存与登录态数据目录（可与桌面端共享）")
    parser.add_argument("--output-dir", default=None, help="导出文件默认落盘目录")
    parser.add_argument("--log-level", default=None, choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    raw = list(sys.argv[1:] if argv is None else argv)
    # doctor 子命令：不启动 server，体检后按退出码返回（0=就绪 1=引擎未就绪 2=异常）
    if raw and raw[0] == "doctor":
        from .doctor import run_doctor

        sys.exit(run_doctor(raw[1:]))
    args = _parse_args(raw)

    # CLI 参数注入环境变量（Settings.from_env 统一解析）
    if args.repo_path:
        os.environ["BLOGDISTILLER_REPO_PATH"] = args.repo_path
    if args.data_dir:
        os.environ["BLOGDISTILLER_DATA_DIR"] = args.data_dir
    if args.output_dir:
        os.environ["BLOGDISTILLER_OUTPUT_DIR"] = args.output_dir
    if args.log_level:
        os.environ["BLOGDISTILLER_LOG_LEVEL"] = args.log_level

    configure_stderr_logging(os.environ.get("BLOGDISTILLER_LOG_LEVEL", "INFO"))

    import logging

    if args.transport == "streamable-http" and args.host not in ("127.0.0.1", "localhost", "::1"):
        logging.getLogger("blogdistiller.cli").warning(
            "⚠️ 安全警示：正在监听非本机地址 %s！MCP 端口暴露公网会泄露本地缓存与文件写入能力，"
            "强烈建议仅绑定 127.0.0.1 并置于鉴权网关之后。", args.host
        )

    # 延迟导入业务模块：此刻尚未有任何上游 app.* 导入（铁律 3）
    from .config import Settings
    from .server import build_server

    settings = Settings.from_env()
    mcp = build_server(settings)

    if args.transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.run(
            transport="streamable-http",
            host=args.host,
            port=args.port,
            streamable_http_path="/mcp",
        )


if __name__ == "__main__":
    main()