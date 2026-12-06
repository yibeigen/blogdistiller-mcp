"""三平台登录状态检测与渐进式鉴权（规格书 5.2 Tool 8/9；铁律 10 严格脱敏）。

返回模型只含 authenticated / username / message / next_step_hint，
绝不携带 cookie / token / z_c0 / SUB / pass_ticket 等凭据明文。
"""

from __future__ import annotations

import asyncio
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
    def __init__(self, loader: EngineLoader, qr_wait_seconds: float = 45.0):
        self.loader = loader
        #: 扫码单次工具调用最多同步等待秒数（低于客户端 60s 超时）；超时不关窗口，后台继续等待完成
        self._qr_wait_seconds = qr_wait_seconds
        self._qr_tasks: dict[str, asyncio.Task] = {}

    # ------------------------------------------------------------------
    def _meta_file(self, session_file) -> Any:
        return session_file.parent / "auth_meta.json"

    def _snapshot_rotation(self, platform: str) -> dict[str, Any] | None:
        """登录覆盖前先在内存拍一份旧凭证脱敏快照；仅当新登录确认成功时才落盘审计。"""
        import json

        try:
            if platform == "zhihu":
                session_file = self.loader.module("zhihu_auth").SESSION_FILE
                key = "z_c0"
            else:
                session_file = self.loader.module("weibo_auth").WEIBO_AUTH_FILE
                key = "SUB"
            if not session_file.exists():
                return None
            old = json.loads(session_file.read_text(encoding="utf-8"))
            if not isinstance(old, dict) or key not in old:
                return None
            meta_entry: dict[str, Any] = {}
            meta_path = self._meta_file(session_file)
            if meta_path.is_file():
                try:
                    loaded_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    if isinstance(loaded_meta, dict) and isinstance(loaded_meta.get(platform), dict):
                        meta_entry = loaded_meta[platform]
                except (OSError, ValueError):
                    pass
            username = (
                meta_entry.get("username")
                or old.get("_username")
                or old.get("username")
                or "（未记录账号名）"
            )
            saved_at = meta_entry.get("saved_at") or old.get("_saved_at") or "（旧版格式，无保存时间）"
            return {
                "audit_file": session_file.parent / "auth_history.md",
                "username": username,
                "saved_at": saved_at,
            }
        except Exception as exc:
            logger.debug("读取旧凭证审计快照失败（忽略）：%s", exc)
            return None

    def _write_rotation_audit(self, snapshot: dict[str, Any] | None, platform: str, reason: str) -> None:
        """把已确认被覆盖/注销的旧凭证脱敏元数据追加到本地 data/auth_history.md。"""
        if not snapshot:
            return
        import datetime

        try:
            now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            audit_file = snapshot["audit_file"]
            header = "" if audit_file.exists() else (
                "# 博萃登录凭证轮换记录\n\n"
                "> 生效凭证保存在同目录 zhihu_session.json / weibo_session.json（新凭证覆盖旧凭证）。\n"
                "> 本文档仅记录轮换历史与脱敏元数据，不含任何凭证明文。\n\n"
                "| 时间 | 平台 | 事件 | 账号 | 原凭证保存于 |\n"
                "| :--- | :--- | :--- | :--- | :--- |\n"
            )
            line = (
                f"| {now} | {platform} | {reason}，旧凭证已被覆盖 | "
                f"{snapshot['username']} | {snapshot['saved_at']} |\n"
            )
            with open(audit_file, "a", encoding="utf-8") as f:
                if header:
                    f.write(header)
                f.write(line)
        except Exception as exc:
            logger.debug("凭证轮换审计写入失败（忽略）：%s", exc)

    def _audit_rotation(self, platform: str, reason: str) -> None:
        """兼容入口：立即拍快照并落盘（供注销等已确定生效的动作使用）。"""
        self._write_rotation_audit(self._snapshot_rotation(platform), platform, reason)

    def _stamp_session(self, platform: str, username: str | None) -> None:
        """把脱敏元数据（保存时间/账号名）独立保存到 data/auth_meta.json，
        绝不往 zhihu_session.json / weibo_session.json 写入中文等非 ASCII 字段，
        防止上游 httpx 把整个 session 字典当 Cookie 塞进请求头时抛 UnicodeEncodeError。
        若旧版 session 文件里残留了 _ 开头字段，顺手清理干净。"""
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
                from .loader import INTERNAL_SESSION_META_KEYS

                cleaned = {k: v for k, v in data.items() if str(k) not in INTERNAL_SESSION_META_KEYS}
                if len(cleaned) != len(data):
                    session_file.write_text(
                        json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
            meta_path = self._meta_file(session_file)
            all_meta: dict[str, Any] = {}
            if meta_path.is_file():
                try:
                    loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        all_meta = loaded
                except (OSError, ValueError):
                    all_meta = {}
            entry: dict[str, Any] = {"saved_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
            if username:
                entry["username"] = username
            all_meta[platform] = entry
            meta_path.write_text(json.dumps(all_meta, ensure_ascii=False, indent=2), encoding="utf-8")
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
    def _finalize_sync_result(
        self,
        platform: str,
        method: str,
        res: dict[str, Any],
        old_snapshot: dict[str, Any] | None,
    ) -> PlatformAuthStatus:
        user_info = res.get("user_info") or {}
        # 防假成功：上游读到游客 Cookie 或知乎跳离 signin 但未签发 z_c0 时可能返回 success=True，
        # 只要 user_info 明确标注未登录，一律判失败，绝不谎报 authenticated=True。
        explicit_false = (
            user_info.get("is_logged_in") is False
            or user_info.get("authenticated") is False
        )
        success = bool(res.get("success")) and not explicit_false
        username = user_info.get("username") or user_info.get("user_name")
        message = _sanitize_message(res.get("message"))
        if success:
            self._write_rotation_audit(old_snapshot, platform, f"{method} 重新登录")
            self._stamp_session(platform, username)
            return PlatformAuthStatus(
                platform=platform, authenticated=True, username=username,
                message=message or f"{platform} 登录态同步成功",
            )
        if explicit_false and res.get("success"):
            message = message or f"{platform} 仅获取到游客态或未验证通过的凭证，尚未真正登录"
        # 同步失败：扫码优先，绝不引导重试 sync_browser
        return PlatformAuthStatus(
            platform=platform, authenticated=False, username=None,
            message=message or f"{platform} 登录未完成或未检测到有效登录态",
            next_step_hint=(
                f"推荐直接调用 sync_platform_auth(platform=\"{platform}\", method=\"qr_login\") 弹窗扫码登录"
                "（优先复用本机 Edge/Chrome，无需安装 Chromium）；"
                "新版浏览器加密与文件锁会导致 sync_browser 大概率失败，不要重复尝试 sync_browser"
            ),
        )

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
                "请在有桌面的机器上扫码登录"
            )

        if platform == "zhihu":
            mod = self.loader.module("zhihu_auth")
            fn = mod.sync_local_browser_cookies if method == "sync_browser" else self._zhihu_qr_login
        else:
            mod = self.loader.module("weibo_auth")
            if method == "qr_login":
                # 2026-11-30 实测：上游桌面登录页签发的 SUB 会被 m.weibo.cn 判未登录
                # （扫码"成功"但 check 为 false）。MCP 层改走移动端 SSO 通道并在
                # 同一浏览器上下文现场验证 login=true 后才保存，确保凭证确凿有效。
                fn = self._weibo_mobile_qr_login
            else:
                fn = mod.sync_local_weibo_cookies

        if method == "qr_login":
            return await self._sync_qr_timeout_safe(platform, fn)

        old_snapshot = self._snapshot_rotation(platform)
        try:
            with suppress_stdout_to_stderr():
                res = await fn()
        except Exception as exc:
            raise ToolError(f"同步 {platform} 登录态失败：{redact_secrets(str(exc))}") from exc
        return self._finalize_sync_result(platform, method, res, old_snapshot)

    async def _sync_qr_timeout_safe(self, platform: str, fn) -> PlatformAuthStatus:
        """防 MCP 客户端 30~60s 工具调用超时：后台执行扫码，单次同步最多等 _qr_wait_seconds。

        用户在窗口内快速扫码完成 -> 一次返回 authenticated=True；
        超过等待阈值仍未扫完 -> 不报错、不关浏览器窗口，后台继续等待（最长 180s）并在扫完后自动落盘，
        提示用户扫完后调用 check_auth_status 复核。
        """
        existing = self._qr_tasks.get(platform)
        if existing is None or existing.done():
            old_snapshot = self._snapshot_rotation(platform)

            async def _runner() -> PlatformAuthStatus:
                try:
                    with suppress_stdout_to_stderr():
                        res = await fn()
                except Exception as exc:
                    raise ToolError(f"同步 {platform} 登录态失败：{redact_secrets(str(exc))}") from exc
                return self._finalize_sync_result(platform, "qr_login", res, old_snapshot)

            existing = asyncio.create_task(_runner())
            self._qr_tasks[platform] = existing

        try:
            status = await asyncio.wait_for(asyncio.shield(existing), timeout=self._qr_wait_seconds)
            self._qr_tasks.pop(platform, None)
            return status
        except asyncio.TimeoutError:
            return PlatformAuthStatus(
                platform=platform,
                authenticated=False,
                username=None,
                message=(
                    f"{platform} 扫码窗口已在桌面打开，仍在等待扫码（窗口会继续保持打开最长 3 分钟，"
                    "扫完后凭证会自动保存，无需重新弹窗）。"
                ),
                next_step_hint=(
                    f"请等待用户在桌面浏览器完成扫码并确认后，调用 check_auth_status(platform=\"{platform}\") "
                    "核验登录态，再继续抓取"
                ),
            )

    async def shutdown(self) -> None:
        """lifespan 关闭：清理尚未结束的后台扫码任务。"""
        for task in list(self._qr_tasks.values()):
            if not task.done():
                task.cancel()
        for task in list(self._qr_tasks.values()):
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._qr_tasks.clear()

    async def _zhihu_qr_login(self) -> dict[str, Any]:
        """知乎扫码登录（修复上游跳离 signin 无 z_c0 仍判成功的假成功缺陷）。

        优先复用系统 Edge/Chrome（无需安装 Chromium），必须检测到 z_c0 才保存，
        并调用 check_zhihu_auth_status 现场验证真实登录态。
        """
        mod = self.loader.module("zhihu_auth")

        def _run() -> dict[str, Any]:
            import time

            from playwright.sync_api import sync_playwright

            try:
                with sync_playwright() as p:
                    launch_args = [
                        "--window-size=920,720",
                        "--window-position=200,100",
                        "--disable-blink-features=AutomationControlled",
                    ]
                    browser = None
                    for ch in ("msedge", "chrome", None):
                        try:
                            browser = (
                                p.chromium.launch(channel=ch, headless=False, args=launch_args)
                                if ch else p.chromium.launch(headless=False, args=launch_args)
                            )
                            break
                        except Exception:
                            continue
                    if browser is None:
                        return {
                            "success": False,
                            "message": "本机未检测到 Edge / Chrome / Chromium 浏览器，无法弹出知乎扫码窗口",
                        }
                    cctx = browser.new_context(
                        user_agent=(
                            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 Edg/124.0.0.0"
                        ),
                        viewport={"width": 880, "height": 680},
                    )
                    page = cctx.new_page()
                    page.add_init_script(
                        "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"
                    )
                    page.goto("https://www.zhihu.com/signin", wait_until="domcontentloaded", timeout=45000)
                    try:
                        page.bring_to_front()
                    except Exception:
                        pass
                    result: dict[str, Any] = {"success": False, "message": "登录超时或用户取消了登录窗口"}
                    for _ in range(180):
                        time.sleep(1)
                        try:
                            all_cookies = cctx.cookies()
                        except Exception:
                            break  # 用户关闭了窗口
                        cd = {
                            c["name"]: c["value"]
                            for c in all_cookies
                            if ".zhihu.com" in c.get("domain", "")
                        }
                        # 严格要求拿到 z_c0 才算登录成功，避免跳安全验证页触发假成功
                        if "z_c0" in cd:
                            mod.save_zhihu_cookies(cd)
                            result = {"success": True, "message": "知乎扫码登录成功，凭证已保存！"}
                            break
                    try:
                        browser.close()
                    except Exception:
                        pass
                    return result
            except Exception as exc:
                return {"success": False, "message": f"启动知乎扫码登录失败: {exc}"}

        with suppress_stdout_to_stderr():
            res = await asyncio.to_thread(_run)
        if res.get("success"):
            with suppress_stdout_to_stderr():
                res["user_info"] = await mod.check_zhihu_auth_status()
        return res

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