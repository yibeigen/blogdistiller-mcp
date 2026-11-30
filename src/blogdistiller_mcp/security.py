"""安全守卫：SSRF 校验、输出路径白名单、敏感凭据脱敏（规格书第 6 节，铁律 10）。"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import socket
from pathlib import Path
from urllib.parse import urlsplit

from mcp.server.mcpserver.exceptions import ToolError

logger = logging.getLogger("blogdistiller.security")

_PRIVATE_HOST_SUFFIXES = (".localhost", ".local", ".internal")

#: 敏感凭据键值模式：z_c0=xxx / SUB=xxx / pass_ticket=xxx / appmsg_token=xxx 等
_SECRET_KV_PATTERN = re.compile(
    r"(?i)\b(z_c0|SUB|SUBP|pass_ticket|appmsg_token|appmsgTicket|token|key|uin|cookie|authorization|access_token|api[_-]?key|secret|password)\b"
    r"(\s*[=:]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^;\s,}&\]]+)"
)
#: Cookie: 整行头（值可能含空格分号）
_COOKIE_HEADER_PATTERN = re.compile(r"(?im)(cookie\s*:\s*)[^\r\n]+")


def redact_secrets(text: str) -> str:
    """过滤日志与错误文本中的凭据明文，替换为 [REDACTED]。"""
    if not text:
        return text
    text = _COOKIE_HEADER_PATTERN.sub(r"\1[REDACTED]", text)
    text = _SECRET_KV_PATTERN.sub(r"\1\2[REDACTED]", text)
    return text


def _check_ip_blocked(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    # IPv4-mapped IPv6（如 ::ffff:127.0.0.1）需按映射后的 IPv4 再判一次
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _resolve_and_check_host(hostname: str) -> None:
    """同步 DNS 解析并检查全部地址（供 to_thread 包裹调用）。"""
    try:
        infos = socket.getaddrinfo(hostname, None)
    except socket.gaierror as exc:
        raise ToolError(f"无法解析主机名 {hostname}，请检查链接是否正确：{exc}") from exc
    for info in infos:
        ip_str = info[4][0]
        # 去掉 IPv6 scope id（fe80::1%eth0）
        ip_str = ip_str.split("%", 1)[0]
        if _check_ip_blocked(ip_str):
            raise ToolError("出于安全策略，禁止抓取内网或本机地址")


def _is_fake_ip_dns(infos: list) -> bool:
    """检测代理工具 fake-IP DNS 模式（Clash 等把公网域名解析到 198.18.0.0/15 基准段）。

    该段是 RFC2544 基准测试保留地址，正常公网 DNS 不会返回；代理接管时
    连接实际由代理隧道转发到真实公网目标，不构成本机/内网穿透，放行是安全的。
    仅当全部解析地址都落在该段时才认定 fake-IP（混合结果仍按真实解析拦截）。
    """
    try:
        addrs = []
        for info in infos:
            ip = ipaddress.ip_address(info[4][0].split("%", 1)[0])
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
                ip = ip.ipv4_mapped
            addrs.append(ip)
        return bool(addrs) and all(
            isinstance(ip, ipaddress.IPv4Address) and ip in _FAKE_IP_RANGE for ip in addrs
        )
    except ValueError:
        return False


#: RFC2544 基准段（Clash fake-IP 默认 198.18.0.1/16 落于其中）
_FAKE_IP_RANGE = ipaddress.ip_network("198.18.0.0/15")


async def _resolve_checked(hostname: str) -> None:
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, hostname, None)
    except socket.gaierror as exc:
        raise ToolError(f"无法解析主机名 {hostname}，请检查链接是否正确：{exc}") from exc
    if _is_fake_ip_dns(infos):
        logger.debug("主机 %s 解析到代理 fake-IP 段（198.18.0.0/15），按代理隧道放行", hostname)
        return
    for info in infos:
        ip_str = info[4][0].split("%", 1)[0]
        if _check_ip_blocked(ip_str):
            raise ToolError("出于安全策略，禁止抓取内网或本机地址")


async def validate_external_url(url: str, allow_private: bool = False) -> str:
    """SSRF 校验：协议、主机名合法性与私网/回环地址拦截。返回规范化 URL。"""
    if not isinstance(url, str) or not url.strip():
        raise ToolError("URL 不能为空，请提供完整的 http/https 文章链接")
    url = url.strip()
    if "\x00" in url:
        raise ToolError("URL 含有非法空字节，已拒绝")
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise ToolError(f"URL 格式非法，无法解析：{redact_secrets(str(exc))}") from exc

    if parts.scheme.lower() not in ("http", "https"):
        raise ToolError("仅支持 http/https 链接，已拒绝其他协议（file/ftp/javascript/data 等）")
    if "@" in parts.netloc:
        raise ToolError("URL 不允许携带 @ 凭据混淆（如 http://user@host），已拒绝")
    try:
        hostname = parts.hostname
    except ValueError as exc:
        raise ToolError(f"URL 主机名非法：{redact_secrets(str(exc))}") from exc
    if not hostname:
        raise ToolError("URL 缺少合法主机名，已拒绝")

    if not allow_private:
        host_lower = hostname.lower().rstrip(".")
        if host_lower == "localhost" or host_lower.endswith(_PRIVATE_HOST_SUFFIXES):
            raise ToolError("出于安全策略，禁止抓取内网或本机地址")
        # 字面量 IP 直接判
        try:
            literal_ip = ipaddress.ip_address(host_lower.strip("[]"))
        except ValueError:
            literal_ip = None
        if literal_ip is not None:
            if _check_ip_blocked(str(literal_ip)):
                raise ToolError("出于安全策略，禁止抓取内网或本机地址")
        else:
            # DNS 解析包超时防卡死（规格书 6.1）；fake-IP 代理模式安全放行
            try:
                await asyncio.wait_for(_resolve_checked(hostname), timeout=5.0)
            except asyncio.TimeoutError as exc:
                raise ToolError(f"DNS 解析 {hostname} 超时（>5 秒），出于安全策略已拒绝抓取") from exc
    return url


def validate_output_path(path_str: str, allowed_roots: list[Path], is_dir: bool = False) -> Path:
    """文件写入路径白名单校验，防路径穿越（规格书 6.2）。"""
    if not isinstance(path_str, str) or not path_str.strip():
        raise ToolError("输出路径不能为空")
    if "\x00" in path_str:
        raise ToolError("输出路径含有非法空字节，已拒绝")
    target = Path(path_str).expanduser().resolve()
    roots = [Path(r).expanduser().resolve() for r in allowed_roots]
    if not any(target == root or root in target.parents for root in roots):
        raise ToolError(
            "输出路径不在允许目录白名单内，请将文件保存到默认导出目录或配置 BLOGDISTILLER_ALLOWED_OUTPUT_ROOTS"
        )
    if not is_dir:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ToolError(f"无法创建输出目录 {target.parent}：{exc}") from exc
    else:
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ToolError(f"无法创建输出目录 {target}：{exc}") from exc
    return target