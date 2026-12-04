"""三平台登录状态检测与渐进式鉴权（规格书 5.2 Tool 8/9；铁律 10 严格脱敏）。

返回模型只含 authenticated / username / message / next_step_hint，
绝不携带 cookie / token / z_c0 / SUB / pass_ticket 等凭据明文。
"""

from __future__ import annotations

import logging
import sys
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from ..logging_setup import suppress_stdout_to_stderr
from ..schemas import PlatformAuthStatus
from ..security import redact_secrets
from .loader import EngineLoader

logger = logging.getLogger("blogdistiller.engine.auth")


def _sanitize_message(msg: Any) -> str:
    return redact_secrets(str(msg or "")).strip()


class AuthService:
    def __init__(self, loader: EngineLoader):
        self.loader = loader

    # ------------------------------------------------------------------
    def _audit_rotation(self, platform: str, reason: str) -> None:
        """凭证轮换审计：新凭证覆盖旧凭证前，把旧凭证的脱敏元数据追加到本地
        Markdown 审计文档（data/auth_history.md）。只记时间与账号名，
        绝不写入任何凭证本体——磁盘上不残留失效凭证明文。
        """
        import datetime
        import json

        try:
            if platform == "zhihu":
                session_file = self.loader.module("zhihu_auth").SESSION_FILE
                key = "z_c0"
            else:
                session_file = self.loader.module("weibo_auth").WEIBO_AUTH_FILE
                key = "SUB"
            if not session_file.exists():
                return  # 首次登录，无旧凭证可审计
            old = json.loads(session_file.read_text(encoding="utf-8"))
            if not isinstance(old, dict) or key not in old:
                return
            username = old.get("_username") or old.get("username") or "（未记录账号名）"
            saved_at = old.get("_saved_at") or "（旧版格式，无保存时间）"
            now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            audit_file = session_file.parent / "auth_history.md"
            header = "" if audit_file.exists() else (
                "# 博萃登录凭证轮换记录\n\n"
                "> 生效凭证保存在同目录 zhihu_session.json / weibo_session.json（新凭证覆盖旧凭证）。\n"
                "> 本文档仅记录轮换历史与脱敏元数据，不含任何凭证明文。\n\n"
                "| 时间 | 平台 | 事件 | 账号 | 原凭证保存于 |\n"
                "| :--- | :--- | :--- | :--- | :--- |\n"
            )
            line = f"| {now} | {platform} | {reason}，旧凭证已被覆盖 | {username} | {saved_at} |\n"
            with open(audit_file, "a", encoding="utf-8") as f:
                if header:
                    f.write(header)
                f.write(line)
        except Exception as exc:
            # 审计失败绝不阻塞登录主流程
            logger.debug("凭证轮换审计写入失败（忽略）：%s", exc)

    def _stamp_session(self, platform: str, username: str | None) -> None:
        """给刚保存的 session 文件补记脱敏元数据（保存时间/账号名），
        供下次轮换审计引用；不改动任何凭证字段。"""
        import datetime
        import json

        try:
            if platform == "zhihu":
                session_file = self.loader.module("zhihu_auth").SESSION_FILE
            else:
                session_file = self.loader.module("weibo_auth").WEIBO_AUTH_FILE
            if not session_file.exists():
                return
            data = json.loads(session_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data["_saved_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                if username:
                    data["_username"] = username
                session_file.write_text(
                    json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        except Exception as exc:
            logger.debug("session 元数据补记失败（忽略）：%s", exc)

    # ------------------------------------------------------------------
    async def check(self, platform: str) -> PlatformAuthStatus:
        self.loader.load()
        if platform == "zhihu":
            mod = self.loader.module("zhihu_auth")
            with suppress_stdout_to_stderr():
                res = await mod.check_zhihu_auth_status()
            authenticated = bool(res.get("is_logged_in") or res.get("authenticated"))
            return PlatformAuthStatus(
                platform="zhihu",
                authenticated=authenticated,
                username=res.get("username") or res.get("user_name") if authenticated else None,
                message=_sanitize_message(res.get("message")) or ("知乎登录态有效" if authenticated else "知乎未登录"),
                next_step_hint=None if authenticated else (
                    "推荐：调用 sync_platform_auth(platform=\"zhihu\", method=\"qr_login\") 弹窗扫码"
                    "（优先用本机 Edge/Chrome，无需安装 Chromium；最长等 120 秒，提醒用户尽快扫码）。"
                    "sync_browser 仅当用户明确要求同步已登录浏览器时使用，新版浏览器加密大概率失败，失败一次立即转扫码。"
                    "不要走匿名浏览/公开接口绕路（会撞签名校验与人机验证）"
                ),
            )
        if platform == "weibo":
            mod = self.loader.module("weibo_auth")
            with suppress_stdout_to_stderr():
                res = await mod.check_weibo_auth_status()
            authenticated = bool(res.get("authenticated"))
            return PlatformAuthStatus(
                platform="weibo",
                authenticated=authenticated,
                username=res.get("username") if authenticated else None,
                message=_sanitize_message(res.get("message")) or ("微博登录态有效" if authenticated else "微博未登录"),
                next_step_hint=None if authenticated else (
                    "推荐：调用 sync_platform_auth(platform=\"weibo\", method=\"qr_login\") 弹窗扫码"
                    "（内置移动端 SSO 通道，现场验证登录态；优先用本机 Edge/Chrome，无需安装 Chromium；"
                    "最长等 120 秒，提醒用户尽快扫码）。sync_browser 仅当用户明确要求时使用，失败一次立即转扫码"
                ),
            )
        if platform == "wechat":
            mod = self.loader.module("wechat_auth")
            with suppress_stdout_to_stderr():
                res = await mod.check_wechat_auth_status()
            authenticated = bool(res.get("authenticated"))
            return PlatformAuthStatus(
                platform="wechat",
                authenticated=authenticated,
                username=(res.get("account") or None) if authenticated else None,
                message=_sanitize_message(res.get("message")) or (
                    "微信公众平台凭证有效" if authenticated else "未配置微信公众平台凭证"
                ),
                next_step_hint=None if authenticated else (
                    "单篇文章与公开合集免登录可直接抓取；整号能力需在本机浏览器登录 mp.weixin.qq.com 后台"
                ),
            )
        raise ToolError(f"不支持的平台：{platform}（仅支持 zhihu/weibo/wechat/all）")

    async def check_all(self) -> list[PlatformAuthStatus]:
        return [await self.check(p) for p in ("zhihu", "weibo", "wechat")]

    # ------------------------------------------------------------------
    async def sync(self, platform: str, method: str) -> PlatformAuthStatus:
        if platform not in ("zhihu", "weibo"):
            raise ToolError("sync_platform_auth 目前仅支持 zhihu 与 weibo")
        if method not in ("sync_browser", "qr_login", "logout"):
            raise ToolError(f"不支持的鉴权方式：{method}")
        self.loader.load()

        if method == "logout":
            return self._logout(platform)

        if method == "qr_login" and sys.platform not in ("win32", "darwin"):
            raise ToolError(
                "扫码登录需要在带图形界面的本机运行（会弹出浏览器窗口），无头服务器不可用；"
                "请改用 method=\"sync_browser\" 或在有桌面的机器上操作"
            )

        if platform == "zhihu":
            mod = self.loader.module("zhihu_auth")
            fn = mod.sync_local_browser_cookies if method == "sync_browser" else mod.launch_zhihu_qr_login
        else:
            mod = self.loader.module("weibo_auth")
            if method == "qr_login":
                # 2026-11-30 实测：上游桌面登录页签发的 SUB 会被 m.weibo.cn 判未登录
                # （扫码"成功"但 check 为 false）。MCP 层改走移动端 SSO 通道并在
                # 同一浏览器上下文现场验证 login=true 后才保存，确保凭证确凿有效。
                fn = self._weibo_mobile_qr_login
            else:
                fn = mod.sync_local_weibo_cookies

        try:
            with suppress_stdout_to_stderr():
                # 轮换审计：若本次将覆盖已有凭证，先记录旧凭证脱敏元数据
                self._audit_rotation(platform, f"{method} 重新登录")
                res = await fn()
        except Exception as exc:
            raise ToolError(f"同步 {platform} 登录态失败：{redact_secrets(str(exc))}") from exc

        success = bool(res.get("success"))
        user_info = res.get("user_info") or {}
        username = user_info.get("username") or user_info.get("user_name")
        message = _sanitize_message(res.get("message"))
        if success:
            self._stamp_session(platform, username)
            return PlatformAuthStatus(
                platform=platform, authenticated=True, username=username,
                message=message or f"{platform} 登录态同步成功",
            )
        # 同步失败：如实转达原因 + 下一步建议（不回显任何凭据）
        return PlatformAuthStatus(
            platform=platform, authenticated=False, username=None,
            message=message or "同步失败：未在本机浏览器中找到有效登录态",
            next_step_hint=(
                "请先在本机 Edge/Chrome 登录该平台后重试 sync_browser，"
                "或改用 method=\"qr_login\" 扫码登录"
            ),
        )

    async def _weibo_mobile_qr_login(self) -> dict[str, Any]:
        """微博移动端 SSO 扫码登录（修复上游桌面页 SUB 无效缺陷）。

        与上游同款：Playwright 有头窗口 + 专属线程运行 sync API；
        差异：登录页走 passport.weibo.com/sso/signin?entry=wapsso（移动端通道），
        拿到 SUB 后在同一上下文用 m.weibo.cn/api/config 现场验证 login=true
        才保存 —— 绝不保存"假有效"凭证。
        """
        import asyncio

        mod = self.loader.module("weibo_auth")

        def _run() -> dict[str, Any]:
            import time

            from playwright.sync_api import sync_playwright

            try:
                with sync_playwright() as p:
                    browser = None
                    for ch in ("msedge", "chrome", None):
                        try:
                            browser = (
                                p.chromium.launch(
                                    channel=ch, headless=False,
                                    args=["--window-size=920,760", "--disable-blink-features=AutomationControlled"],
                                ) if ch else p.chromium.launch(headless=False)
                            )
                            break
                        except Exception:
                            continue
                    if browser is None:
                        return {"success": False, "message": "本机未检测到 Edge/Chrome/Chromium，无法弹出扫码窗口"}
                    cctx = browser.new_context(
                        user_agent=(
                            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                        ),
                        viewport={"width": 880, "height": 700},
                    )
                    page = cctx.new_page()
                    page.add_init_script(
                        "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"
                    )
                    page.goto(
                        "https://passport.weibo.com/sso/signin?entry=wapsso&source=wapssowb"
                        "&url=https%3A%2F%2Fm.weibo.cn%2F",
                        wait_until="domcontentloaded", timeout=45000,
                    )
                    try:
                        page.bring_to_front()
                    except Exception:
                        pass
                    result: dict[str, Any] = {"success": False, "message": "登录超时或用户取消了登录窗口"}
                    # 最多等 180 秒（比上游多 60 秒，覆盖跳转确认时间）
                    for _ in range(180):
                        time.sleep(1)
                        try:
                            all_cookies = cctx.cookies()
                            url = page.url
                        except Exception:
                            break  # 用户关闭了窗口
                        cd = {
                            c["name"]: c["value"] for c in all_cookies
                            if ".weibo.cn" in c.get("domain", "") or ".weibo.com" in c.get("domain", "")
                        }
                        if "SUB" not in cd or "passport.weibo.com" in url:
                            continue
                        try:
                            resp = cctx.request.get(
                                "https://m.weibo.cn/api/config",
                                headers={"Referer": "https://m.weibo.cn/", "X-Requested-With": "XMLHttpRequest"},
                            )
                            data = resp.json().get("data", {}) or {}
                        except Exception:
                            data = {}
                        if data.get("login"):
                            mod.save_weibo_cookies(cd)
                            result = {"success": True, "message": "微博扫码登录成功（移动端通道验证有效），凭证已保存！"}
                            break
                    try:
                        browser.close()
                    except Exception:
                        pass
                    return result
            except Exception as exc:
                return {"success": False, "message": f"启动微博扫码登录失败: {exc}"}

        with suppress_stdout_to_stderr():
            res = await asyncio.to_thread(_run)
        if res.get("success"):
            with suppress_stdout_to_stderr():
                res["user_info"] = await mod.check_weibo_auth_status()
        return res

    def _logout(self, platform: str) -> PlatformAuthStatus:
        if platform == "zhihu":
            session_file = self.loader.module("zhihu_auth").SESSION_FILE
        else:
            session_file = self.loader.module("weibo_auth").WEIBO_AUTH_FILE
        try:
            self._audit_rotation(platform, "用户主动注销")
            if session_file.exists():
                session_file.unlink()
            return PlatformAuthStatus(
                platform=platform, authenticated=False,
                message=f"{platform} 本地登录凭证已清除",
            )
        except OSError as exc:
            raise ToolError(f"清除 {platform} 凭证文件失败：{exc}") from exc