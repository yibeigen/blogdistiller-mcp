---
name: blogdistiller
description: 博萃（BlogDistiller）多平台博文抓取与归档最佳工作流。当用户要求抓取、阅读、总结、分析或批量备份微信公众号、知乎、微博、简书、新浪博客、搜狐号、百家号、CSDN、掘金、博客园、51CTO 博文或博主主页时触发。
---

# BlogDistiller · 博萃调用工作流

配合 `blogdistiller-mcp` 的 12 个工具使用。核心原则：**先目录后正文、先缓存后网络、长任务走异步、凭据零回显**。

## 前置检查（每次会话开始先做一次）

调 `list_platforms`，**只看 `environment.engine_loaded`**，不要看平台数量：

- `engine_loaded=true` → 直接开工。
- `engine_loaded=false` → 抓取功能不可用，按 `environment.engine_error` 修复后再继续：
  - 报「未找到博萃上游引擎」或「缺少 backend/app/models.py」：上游引擎没装或路径不对。
    装到默认位置即可零配置识别：
    `git clone https://github.com/yibeigen/wechat-article-exporter.git ~/.blogdistiller/upstream`
    装在别处则在客户端配置里设 `BLOGDISTILLER_REPO_PATH` 指向该仓库根目录。
  - 修完重新调 `list_platforms` 确认 `engine_loaded=true`，再执行用户任务。
- 注意：`platforms` 列表是静态能力表，引擎没装也会返回 12 个平台，
  用平台数量判断可用性会误判成「装好了」。

## 决策规则

1. **单篇文章** → 直接 `fetch_article(url)`。
   - 返回 `truncated=true` 时按 `next_offset` 续读：`fetch_article(url, offset=next_offset)`；
   - 需要完整原文时传 `save_to_path`（须在默认导出目录或白名单内）一次落盘。
   - 纯文本分析传 `include_images=false` 省 Token。
2. **2~20 篇** → `fetch_articles_batch(urls)`。默认不含图；单篇 4000 字符、总预算 40000。
   - `budget_exhausted=true` 时对关键篇目用 `fetch_article` 单篇续读。
3. **博主全量 / 微信合集** → 先 `list_author_articles(target)` 看目录规模与时间分布，
   **绝不盲目全量读取正文进对话**。
   - 拿到 `catalog_id` 后翻页/筛选/排序零重复请求：`list_author_articles(catalog_id=..., keyword=..., sort_by="newest", page=2)`。
   - 微信 `appmsgalbum`/`album_id=` 链接是合集页，`fetch_article` 会拒绝——改走目录检索。
4. **生成 PDF / Word / HTML / Obsidian Markdown 归档包** →
   `start_export_task(target 或 catalog_id, export_formats=[...])`，
   然后 `get_export_task(task_id, wait_seconds=15)` 轮询直到 `completed`，
   向用户汇报 `files` 中的本地真实绝对路径与文件大小。
   - RAG 语料库：`image_mode="none"`（纯文本，速度最快）；
   - 阅读归档：`image_mode="compressed"`；高清收藏：`"original"`。
   - 千篇级大博主：加 `batch_size=500` 或 `group_by_column=true`（知乎按专栏分组）。
   - 部分失败默认自动 `skip_and_export`，不会挂起；需要重试传 `on_partial_failure="retry_once"`。
5. **知乎全量或微博被拦截** → 先 `check_auth_status(platform)`。未登录时按以下优先级引导（均需先征求用户同意）：
   - ① **扫码登录**（推荐，一步到位）：`sync_platform_auth(platform, method="qr_login")` 弹本机浏览器窗口扫码。
     优先复用系统 Edge/Chrome，**通常无需安装 Chromium**；仅本机两者皆无时才提示装 Edge 或 Chromium。
     最长等 120 秒，可能超过客户端 Tool Call 超时（30~60s），调用前提醒用户尽快扫码；
     成功后 `check_auth_status` 复测确认再抓取。
   - ② **直接同步**（仅限用户明确说"我浏览器已登录，直接同步"时）：`sync_platform_auth(platform, method="sync_browser")`。
     已知大概率失败：浏览器运行中锁 Cookie 库 + 新版 Chrome/Edge v20 App-Bound 加密无法解密。
     **失败一次立即转 ① 扫码，绝不重试、绝不引导用户去浏览器手动登录后再同步**。
   - **禁止的弯路（2026-12-04 实测教训）**：不得为绕开登录/激活去走"公开接口/匿名浏览/滚动枚举"通道——
     知乎公开 API 需 x-zse-96 签名（403），网页匿名滚动会撞 Unhuman 人机验证；
     这些弯路还会诱发不必要的 Chromium 下载。正路永远是：激活口令 + 扫码登录 + 目录检索。
   - **已知坑（2026-11-30 实测）**：
     * 微博 qr_login 已由 MCP 内置修复：自动走移动端 SSO 通道并现场验证 `login=true` 才保存（上游桌面页签发的 SUB 会被 m.weibo.cn 判未登录）。直接调 `sync_platform_auth("weibo", "qr_login")` 即可，无需手工绕过；
     * z_c0 / SUB 均为长效凭证，扫码一次长期复用；check_auth_status 为 true 时绝不引导用户重新登录。
   - **凭证生命周期（本地优先，绝不上云）**：
     * 生效凭证唯一保存于 `data/zhihu_session.json` / `data/weibo_session.json`，重新登录时新凭证覆盖旧凭证；
     * 覆盖/注销前自动把旧凭证的脱敏元数据（时间、账号名，无凭证本体）追加到 `data/auth_history.md` 供用户查历史；
     * 标准流程：用户说要抓知乎/微博 → `check_auth_status` 真实探测本地凭证（知乎 api/v4/me、微博 m.weibo.cn/api/config，与抓取同通道）→ 有效直接抓；无凭证或失效 → 提示扫码 → 保存新凭证 → 复测 → 抓取。
   - **严禁要求用户把 Cookie 粘贴到对话窗口！**
6. **检索历史抓过的文章** → 先 `search_cached_articles(query)`，零网络直出；
   看全文时把结果 `url` 传给 `fetch_article(url, use_cache=true)` 毫秒级获取。
7. **用户只要链接清单不要正文**（"把链接导出下来""先存个书单"）→
   直接调 `export_article_links(target=..., mode=...)` 或基于已有目录调 `export_article_links(catalog_id=..., mode=...)`：
   `titles_and_urls`=序号+标题+链接（默认推荐）；`urls_only`=纯链接每行一条。
   落盘 TXT，支持日期/关键词筛选；向用户汇报文件真实路径与条数。
8. **批量下载/导出前确认选项，确认后必须启动导出任务**（对齐桌面客户端勾选面板）：
   - `list_author_articles` **只查目录，不会下载正文**！绝不能用户说「批量下载」却只给目录就停下。
   - 用户说"导出/下载/爬取博主"但没指定选项时，先用一句话列出默认方案并给可选项，等用户确认或改选后再调 `start_export_task`：
     - 格式 `export_formats`：md（默认）/ pdf / docx / html / original_html / txt，可多选，自动附 ZIP；
     - 配图 `image_mode`：compressed 压缩图（默认）/ original 高清原图 / none 纯文本（RAG 语料推荐）；
     - 范围：全部或按日期（`date_from`/`date_to`）/ 标题关键词（`keyword`）/ 篇数筛选；知乎可限定 articles/answers/pins；
     - 只要链接不要正文 → 走第 7 条 `export_article_links`，不必启动正文导出任务。
   - 用户已在需求里写明选项或明确要求立即批量下载时，直接调 `start_export_task` 并用 `get_export_task` 轮询至 `completed`。
9. **提示需激活**（list_author_articles / export_article_links / start_export_task 返回激活提示）→
   先读资源 `blogdistiller://activation/qrcode` 向用户展示公众号二维码（客户端支持图片渲染时直接扫码；
   不支持时告知用户微信搜索公众号【艺杯羹】）→ 引导用户在公众号后台发送「文章」免费领 4 位口令 →
   用户把口令告诉 Agent → 调 `activate_software(code)` 一次激活永久有效。
   **严禁绕开激活**：不得改用单篇免费通道、匿名浏览、公开接口等方式规避激活门槛——
   激活是设计内的免费步骤（公众号领口令），绕路只会撞签名校验/人机验证并浪费时间。
   已在博萃桌面客户端激活过的用户自动共享，无需重复输入；
   若用户说已激活但 MCP 仍提示未激活，检查 BLOGDISTILLER_DATA_DIR 是否指向桌面端同一 data 目录
   （激活状态存于 data/client_settings.json，目录不同则不共享）。
   单篇抓取 / 批量阅读 / 缓存检索不需要激活，不要误导用户去激活。

## 平台速查

- 免登录单篇：微信 / 简书 / 新浪博客 / 搜狐 / 百家号 / CSDN / 51CTO / 掘金 / 博客园
- 掘金单篇必须是 `https://juejin.cn/post/<数字ID>` 形式
- 微博单条支持 `weibo.com/<uid>/<bid>`、`weibo.com/detail/<mid>`、`m.weibo.cn/status/<id>`
- 知乎单篇自动识别 文章/回答/想法；博主全量建议先扫码登录
- 百家号/知乎浏览器通道优先复用系统 Edge/Chrome，仅本机两者皆无时才需 `playwright install chromium`

## 错误处理

- **MCP 本身连不上 / 工具列表为空 / 报 "not found in the package registry"**（此时调不到任何工具）：
  引导用户在终端跑 `blogdistiller-mcp doctor --json`（uv tool run 报错就用 exe 绝对路径
  `%USERPROFILE%\.local\bin\blogdistiller-mcp.exe doctor --json`），把输出贴回对话；
  按输出里的 `suggested_mcp_config`（exe 绝对路径）改客户端配置，完全退出客户端重开。
  该报错通常是安装/运行分属不同账户上下文导致 uv 看不见已安装工具，**不是 uv 设计缺陷**，
  不要让用户反复重试 `uv tool run`。
- 工具返回 `isError=true` 时读取中文错误说明与修复建议，按建议行动（同步登录态/换链接/稍后重试）。
- CSDN 521 / 知乎风控：提示稍后重试或同步登录态；不要高频重试轰炸平台。
- 导出任务卡住：`control_export_task(action="list_active")` 查看；异常中断后
  `list_incomplete` → `resume_incomplete` 续跑（已抓文章命中缓存秒过）。

## 输出规范

- 引用正文观点时附原文链接；批量总结按篇分节。
- 汇报导出产物时给出完整本地路径 + 格式 + 大小，不虚构未落盘的文件。