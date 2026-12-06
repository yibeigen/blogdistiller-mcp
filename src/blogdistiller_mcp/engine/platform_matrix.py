"""平台能力矩阵静态数据（Tool 1 / Resource blogdistiller://platforms 共用）。"""

from __future__ import annotations

from ..schemas import PlatformCapability

PLATFORM_CAPABILITIES: list[PlatformCapability] = [
    PlatformCapability(
        id="wechat", name="微信公众号", category="社交媒体",
        supports_single_article=True, supports_author_catalog=True,
        requires_playwright=False, auth_requirement="optional",
        url_examples=["https://mp.weixin.qq.com/s/AbCdEfG", "https://mp.weixin.qq.com/mp/appmsgalbum?__biz=...&album_id=..."],
        notes="单篇与公开合集免登录；目录检索支持合集链接（appmsgalbum / album_id）。整号历史不走本工具。",
    ),
    PlatformCapability(
        id="zhihu", name="知乎", category="知识社区",
        supports_single_article=True, supports_author_catalog=True,
        requires_playwright=True, auth_requirement="recommended_for_catalog",
        url_examples=["https://zhuanlan.zhihu.com/p/123456", "https://www.zhihu.com/people/xxx"],
        notes="单篇多数可抓；博主全量主页强烈建议先同步 z_c0 登录态。支持文章/回答/想法分类。",
    ),
    PlatformCapability(
        id="weibo", name="微博", category="社交媒体",
        supports_single_article=True, supports_author_catalog=True,
        requires_playwright=False, auth_requirement="recommended_for_catalog",
        url_examples=["https://weibo.com/u/1234567890", "https://m.weibo.cn/status/4987654321"],
        notes="博主全量与长文展开需 SUB Cookie；单条抓取自动经移动端接口补齐 mblog。",
    ),
    PlatformCapability(
        id="sina_blog", name="新浪博客", category="传统博客",
        supports_single_article=True, supports_author_catalog=True,
        requires_playwright=False, auth_requirement="none",
        url_examples=["https://blog.sina.com.cn/u/1234567890", "https://blog.sina.com.cn/s/blog_abc.html"],
        notes="免登录；自动处理 GB18030 编码；支持按栏目分组导出。",
    ),
    PlatformCapability(
        id="jianshu", name="简书", category="写作社区",
        supports_single_article=True, supports_author_catalog=True,
        requires_playwright=False, auth_requirement="none",
        url_examples=["https://www.jianshu.com/p/abcdef", "https://www.jianshu.com/u/abcdef"],
        notes="免登录；自动剥离 Nuxt SSR 占位骨架。",
    ),
    PlatformCapability(
        id="sohu", name="搜狐号", category="自媒体",
        supports_single_article=True, supports_author_catalog=True,
        requires_playwright=False, auth_requirement="none",
        url_examples=["https://www.sohu.com/a/123456_789", "https://mp.sohu.com/profile?xpt=..."],
        notes="免登录；自动解密正文加密图片 URL；视频简报会明确标记失败原因。",
    ),
    PlatformCapability(
        id="baijiahao", name="百家号", category="自媒体",
        supports_single_article=True, supports_author_catalog=True,
        requires_playwright=True, auth_requirement="none",
        url_examples=["https://baijiahao.baidu.com/s?id=1234567890", "https://author.baidu.com/home?app_id=123456"],
        notes="免登录；httpx 被 TLS 指纹拦截时自动浏览器兜底（优先复用本机 Edge/Chrome，无需额外安装 Chromium）。",
    ),
    PlatformCapability(
        id="csdn", name="CSDN", category="技术社区",
        supports_single_article=True, supports_author_catalog=True,
        requires_playwright=False, auth_requirement="none",
        url_examples=["https://blog.csdn.net/xxx/article/details/123", "https://blog.csdn.net/xxx"],
        notes="免登录；Googlebot SEO 通道穿透 521 加速乐质询。",
    ),
    PlatformCapability(
        id="51cto", name="51CTO", category="技术社区",
        supports_single_article=True, supports_author_catalog=True,
        requires_playwright=False, auth_requirement="none",
        url_examples=["https://blog.51cto.com/u_123456/789"],
        notes="免登录；SearchBot 通道 + Playwright 兜底穿透 EdgeOne JS 质询。",
    ),
    PlatformCapability(
        id="juejin", name="掘金", category="技术社区",
        supports_single_article=True, supports_author_catalog=True,
        requires_playwright=False, auth_requirement="none",
        url_examples=["https://juejin.cn/post/7300000000000000001", "https://juejin.cn/user/123456"],
        notes="免登录；单篇链接必须含数字 ID（/post/<数字>），官方 API 优先、Playwright 兜底。",
    ),
    PlatformCapability(
        id="cnblogs", name="博客园", category="技术社区",
        supports_single_article=True, supports_author_catalog=True,
        requires_playwright=False, auth_requirement="none",
        url_examples=["https://www.cnblogs.com/xxx/p/123.html", "https://www.cnblogs.com/xxx"],
        notes="免登录；主页多通道全量检索。",
    ),
    PlatformCapability(
        id="custom_urls", name="通用网页", category="兜底",
        supports_single_article=True, supports_author_catalog=False,
        requires_playwright=False, auth_requirement="none",
        url_examples=["https://example.com/article/1"],
        notes="任意合法 http(s) 网址的通用 BeautifulSoup 正文提取兜底；批量导出支持多行 URL。",
    ),
]