# BlogDistiller · 博萃 MCP Server 专业级开发规格说明书（Development Specification）

> **文档版本**：v1.0.0  
> **目标仓库**：`e:\Tools\MCP\博萃MCP`（Python 包名建议：`blogdistiller-mcp`）  
> **上游核心引擎参考仓库**：`E:\Tools\Web\下载各个平台`（BlogDistiller · 博萃 v1.4.0）  
> **适用对象**：接手本项目的 AI Coding Agent 与后端工程师  
> **协议与 SDK 基准**：Model Context Protocol Python SDK `mcp>=2.3.0,<3.0.0`（已按官方 `mcp==2.3.0` 实测校验），Python `>=3.10`  
> **开源协议与署名**：本项目采用 MIT 协议。上游引擎与原项目同属「艺杯羹 (Yibeigen)」，原仓库 `https://github.com/yibeigen/wechat-article-exporter`。

---

## 0. 阅读指引与强制约束（给执行开发 Agent 的铁律）

在编写任何一行代码前，执行开发的 Agent **必须完整阅读并严格遵守**以下 11 条铁律（每一条均源自对上游真实源码和 `mcp==2.3.0` 运行时的实测审计或真实事故复盘，违反任意一条都会导致线上故障或协议崩溃）：

1. **严禁使用 MCP SDK v1 废弃导入**：官方 Python SDK v2 已彻底删除 `mcp.server.fastmcp`。必须使用 `from mcp.server import MCPServer`、`from mcp.server.mcpserver import Context`、`from mcp.server.mcpserver.exceptions import ToolError`、`from mcp.types import ToolAnnotations, CallToolResult, TextContent`。
2. **严禁调用已废弃的 MCP Logging API**：`ctx.info()` / `ctx.warning()` / `ctx.log()` 在 MCP 2026-07-28 规范（SEP-2577）下已弃用并触发 `MCPDeprecationWarning`。服务端诊断日志一律通过 Python `logging` 输出到 `sys.stderr`，任务进度一律通过 `await ctx.report_progress(progress, total, message)` 上报。
3. **绝对禁止向 `stdout` 写入任何非 JSON-RPC 字节**：在 `stdio` 模式下，`stdout` 是 MCP JSON-RPC 专用通道。上游 `backend/app` 存在 120+ 处 `print()`，且 `app/core/cache.py` 在 **import 期即执行 `init_db()` 并可能 `print()`**。因此必须**延迟导入**上游模块，并在导入与调用上游代码时通过上下文管理器重定向 Python 层 `sys.stdout -> sys.stderr`。
4. **单篇抓取严禁触发「博主全量溯源」**：上游 `ZhihuScraper`、`SohuScraper`、`BaijiahaoScraper` 等在 `get_article_list()` 中传入单篇文章 URL 时，会反查作者并抓取整个博主全部历史文章。`fetch_article` 工具必须**直接走单篇详情解析通道**，严禁误调 `get_article_list()`。
5. **严禁直接复用 `CustomURLsScraper.scrape_article_detail()` 做平台分发**：审计发现上游 `backend/app/scrapers/custom_urls.py:250-288` 存在三处缺陷：① 漏掉 `sohu.com` 与 `baijiahao.baidu.com` / `author.baidu.com` 路由；② 实例化子平台 Scraper 后**未调用 `await scraper.close()`**（泄露 `httpx.AsyncClient` 及 `ZhihuScraper` 的线程/浏览器）；③ 未给掘金注入真实数字 `id`。MCP 必须实现独立的 `PlatformRouter`，统一按平台路由并用 `try ... finally: await scraper.close()` 严格回收资源。
6. **必须处理 `TaskManager` 的 `WAITING_CONFIRMATION` 死锁陷阱**：上游 `backend/app/task_manager.py:1066-1075` 在批量抓取出现“部分成功 + 部分失败”时会切入 `WAITING_CONFIRMATION` 并无限 `await decision_events[task_id].wait()`。MCP 无前端弹窗，必须按 `on_partial_failure` 策略自动决策（默认 `skip_and_export`），绝不允许任务永久卡死。
7. **所有结构化工具返回值必须使用强类型模型**：实测 `mcp==2.3.0` 对裸 `-> dict` 不会填充 `structured_content`。工具返回值必须声明为 `Pydantic BaseModel` 子类或 `Annotated[CallToolResult, PydanticModel]`。
8. **严禁假设当前工作目录（CWD）**：MCP Host 拉起 `stdio` 进程时 `cwd` 可能是系统目录或任意项目目录。所有数据目录、缓存库、会话文件、输出目录必须基于环境变量与绝对路径解析；调用 `WeChatScraper` 前需规避其内部硬编码的相对路径 `Path("data/checkpoints")` / `Path("data/albums")`（见第 4.4 节）。
9. **所有新建 `httpx` 客户端必须传 `trust_env=False`**：Windows 系统代理若在 `NO_PROXY` 中含 `[::1]`，默认 `trust_env=True` 会导致 `httpx` 构造期直接抛 `InvalidURL` 崩溃（上游 v1.4.0 已全量修复，MCP 新增代码必须延续此铁律）。
10. **严格保护凭证与文件系统安全**：Cookie / Token / `z_c0` / `SUB` / `pass_ticket` 严禁写入日志、严禁回显到 MCP Tool 返回值；所有通用 URL 抓取必须通过 SSRF 校验；所有本地落盘路径必须通过白名单根目录校验防止路径穿越。
11. **发布门禁：本地测试通过 → 用户确认 → 才能上线**（源自 2026-12-04 v0.1.3「假成功+脏缓存」事故复盘，详见 `RETROSPECTIVE.md`）：修复/新功能的代码与回归测试通过后，必须**停在待验收状态**，向用户报告改动点与验证证据并等待用户本地实测；用户明确确认没有问题之后，才允许 bump 版本出包、更新官网版本号/下载链接/更新日志、部署上线、git 提交推送。用户未确认前，严禁预先修改官网源码中的版本信息或执行任何发布动作（包括仅本地构建的"预发布"）。

---

## 1. 背景、定位与产品架构决策

### 1.1 为什么将博萃（BlogDistiller）做成 MCP Server

通用 AI Agent 内置的 `fetch` / `curl` / `read_url` 工具在抓取中文主流内容平台时普遍面临四大失效痛点：
- **WAF / 反爬质询**：CSDN 全站 HTTP 521 加速乐、51CTO 腾讯云 EdgeOne 567 JS 质询、百家号 TLS 指纹空壳拦截；
- **动态渲染与加密资源**：知乎/百家号强依赖浏览器上下文、搜狐号正文图片 `data-src` 密文加密、简书 Nuxt SSR 骨架占位塌陷；
- **鉴权壁垒**：知乎全量主页需 `z_c0`、微博深翻页需 `SUB`；
- **上下文污染与格式缺失**：直接喂原始 HTML 浪费数万 Token，且无法一键输出带本地固化图片的离线 PDF / Word / HTML / Markdown / ZIP。

博萃桌面版的核心引擎已经基于 **Local-First（本地优先 + 真实家庭宽带 IP）** 解决了上述全部问题，覆盖 **11 大主流中文平台 + 通用网页兜底**。将其封装为标准化 **MCP Server** 后：
- **跨客户端通用**：一次实现即可同时接入 Claude Desktop、Claude Code、Cursor、Windsurf、Cline、Cherry Studio、Antigravity、Trae、Dify、FastGPT 等全部支持 MCP 的 AI 客户端；
- **面向 Agent 的数据形态优化**：单篇阅读直接返回去噪去水印的干净 Markdown + 结构化元数据（附带防上下文爆炸的字符预算与分段续读）；海量博主先走「目录检索 + 服务端分页缓存」再按需精读或异步落盘导出；
- **配套 Companion Skill（MCP + Skill 组合）**：MCP 提供确定性的工具能力，配套 1 份轻量 `SKILL.md` 固化最佳实践工作流（如先查目录再抓正文、未登录先引导同步浏览器 Cookie 等），进一步提升 Agent 调用成功率。

### 1.2 引擎集成架构：默认内嵌直调 + 预留桌面端桥接扩展

```mermaid
flowchart TB
    Host["MCP Hosts / AI Agents<br>(Cursor / Claude / Antigravity / Cherry Studio / Dify)"]

    subgraph Transport["MCP 协议层 (mcp >= 2.3.0)"]
        Stdio["stdio Transport (默认首选)"]
        HTTP["Streamable HTTP (可选, 默认 127.0.0.1:8765/mcp)"]
    end

    subgraph Server["blogdistiller-mcp 服务层"]
        Tools["10 Core Tools + 2 Resources + 2 Prompts"]
        Sec["安全守卫<br>(SSRF 校验 / 路径白名单 / 凭据脱敏 / stdout 隔离)"]
        Catalog["目录分页缓存<br>(CatalogStore · TTL 30min)"]
        Export["异步导出编排器<br>(ExportRunner · 自动解死锁 + 并发限流)"]
        Fetcher["单篇直取适配器<br>(PlatformRouter + SingleArticleFetcher)"]
        Auth["鉴权服务适配器<br>(AuthService)"]
        Cache["本地语料检索<br>(CacheService · SQLite WAL)"]
    end

    subgraph Engine["EngineAdapter 抽象层"]
        Embedded["EmbeddedEngineAdapter (v1 主线默认)<br>延迟导入上游 backend/app 核心引擎"]
        Bridge["DesktopBridgeAdapter (v2 预留扩展)<br>直连运行中的博萃桌面端本地 HTTP API"]
    end

    subgraph Storage["持久化存储 (可与桌面端共享 data/)"]
        DB["article_cache.db (SQLite)"]
        Sessions["zhihu/weibo/wechat_session.json"]
        Outputs["本地导出目录 (md/pdf/docx/html/txt/zip)"]
    end

    Host <--> Stdio
    Host <--> HTTP
    Stdio --> Tools
    HTTP --> Tools
    Tools --> Sec
    Sec --> Fetcher
    Sec --> Catalog
    Sec --> Export
    Sec --> Auth
    Sec --> Cache
    Fetcher --> Embedded
    Catalog --> Embedded
    Export --> Embedded
    Auth --> Embedded
    Cache --> Embedded
    Embedded -.-> Bridge
    Embedded --> DB
    Embedded --> Sessions
    Embedded --> Outputs
```

#### 架构决策说明
1. **v1.0 主线采用 `EmbeddedEngineAdapter`（进程内直调上游引擎）**：
   - 上游 `backend/app/main.py` 当前仅暴露了 `/api/extract-links` 和 `/api/tasks`（面向文件导出），**尚无直接返回单篇 Markdown JSON 的同步 HTTP 接口**；
   - 进程内直调可以精准控制单篇抓取（绕开整号溯源与 `CustomURLsScraper` 缺陷）、复用 SQLite 缓存、直接监听 `TaskManager` 状态自动化解 `WAITING_CONFIRMATION` 死锁，且不依赖用户先手动打开桌面客户端窗口。
2. **引擎代码来源支持双路径加载**：
   - **开发/源码复用模式**：通过环境变量 `BLOGDISTILLER_REPO_PATH`（默认兼容探测同级或配置的 `E:\Tools\Web\下载各个平台`）将 `<repo>/backend` 注入加载器，实现零代码拷贝、自动同步上游爬虫规则更新；
   - **独立打包分发模式（后续演进）**：当上游将 `backend/app` 抽离为可安装依赖 `blogdistiller-core` 后，加载器优先 `import blogdistiller_core` / `import app`，实现 `uvx blogdistiller-mcp` 一键运行。
3. **预留 `DesktopBridgeAdapter` 扩展点（不在 v1.0 阻塞交付）**：
   - 注意上游 `desktop/main.js:2806` 使用 `findFreePort(8000, 8050)` 动态选端口，而非固定 8000。若未来接入桌面端桥接，需由桌面端写出 `data/runtime_state.json`（含 `port`、`pid`）并新增单篇抓取 API，再由 `DesktopBridgeAdapter` 对接。

---

## 2. 上游代码库深度审计清单（已核实的真实契约与必避坑点）

以下信息均直接核实自 `E:\Tools\Web\下载各个平台\backend\app`，开发 Agent 可直接信赖，无需猜测。

### 2.1 11 + 1 平台能力与单篇/列表行为核对表

| `platform` 枚举值 | 中文名 | URL 识别特征 | 是否需 Playwright | 是否需登录态 | 单篇 `scrape_article_detail` 实测特殊要求 | `get_article_list` 传入单篇 URL 的实际行为 |
| :--- | :--- | :--- | :---: | :---: | :--- | :--- |
| `wechat` | 微信公众号 | `weixin.qq.com`（文章 `/s?...`、合集 `appmsgalbum` / `album_id=`） | 否 | 单篇/公开合集免登录；整号历史不走本工具 | 传 `{"url": url}` 即可 | 单篇返回单篇；合集翻页返回合集列表 |
| `zhihu` | 知乎 | `zhihu.com`（`zhuanlan.zhihu.com/p/`、`/question/.../answer/`、`/pin/`、`/people/`） | **是**（复用单线程浏览器） | 单篇多数可抓；博主全量主页**强烈建议登录 `z_c0`** | 传 `{"url": url}` 即可，需按 URL 推断 `content_type`（`article`/`answer`/`pin`），务必 `await scraper.close()` 销毁浏览器与线程池 | **⚠️ 会反查作者并拉取该博主全量目录！** |
| `weibo` | 微博 | `weibo.com`、`weibo.cn`、`m.weibo.cn` | 否 | 博主全量与长文展开**需 `SUB` Cookie** | **⚠️ `weibo.py:476` 强依赖 `article_meta["mblog"]` 字典！** 传裸 URL 会产出空正文，MCP 层必须先调移动端接口补齐 `mblog`（见 4.3 节） | 单条链接仅返回空壳 meta（不含 `mblog`） |
| `sina_blog` | 新浪博客 | `blog.sina.com.cn` | 否 | 免登录 | 传 `{"url": url}` 即可（自动处理 GB18030 编码） | 主页/栏目页抓全量；单篇可识别 |
| `jianshu` | 简书 | `jianshu.com`（`/p/`、`/u/`、`/c/`） | 否 | 免登录 | 传 `{"url": url}` 即可（自动剥离 SSR 占位骨架） | 单篇可能尝试反查作者，需在单篇工具中跳过列表 |
| `sohu` | 搜狐号 | `sohu.com`（`mp.sohu.com/profile?xpt=`、`/a/`） | 否 | 免登录 | 传 `{"url": url}` 即可（自动将 `m.sohu.com/a/` 转为 `www.sohu.com/a/`，清洗层自动解密加密图片 URL）；视频简报会标 `is_failed=True` 并带明确中文 `error_reason` | **⚠️ 传单篇也会加载作者主页全量列表！** |
| `baijiahao` | 百家号 | `baijiahao.baidu.com`、`author.baidu.com` | **是**（`async_playwright` 兜底） | 免登录 | 传 `{"url": url}` 即可（自动提取 `id=(\d{10,})`），务必 `await scraper.close()` 释放浏览器 | **⚠️ 传单篇会尝试拉取作者全量列表！** |
| `csdn` | CSDN | `csdn.net` | 否 | 免登录（Googlebot SEO 通道穿透 521） | 传 `{"url": url}` 即可 | `/article/details/` 返回单篇；主页拉全量 |
| `51cto` | 51CTO | `51cto.com` | 兜底用（`sync_playwright`） | 免登录（SearchBot + Playwright 兜底） | 传 `{"url": url}` 即可 | 博主主页分页拉全量 |
| `juejin` | 掘金 | `juejin.cn` | 兜底用（`sync_playwright`） | 免登录 | **⚠️ `juejin.py:193` 强读取 `article_meta["id"]`！** 必须从 `/post/(\d+)` 提取纯数字 ID，否则抛 `KeyError` 或走慢速兜底 | 主页拉全量 |
| `cnblogs` | 博客园 | `cnblogs.com` | 否 | 免登录 | 传 `{"url": url}` 即可 | 单篇返回单篇；主页多通道拉全量 |
| `custom_urls` | 通用网页 | 其他任意 `http(s)` 网址 | 否 | 免登录 | 走通用 BeautifulSoup 正文提取兜底（不二次委托子平台） | 按多行 URL 列表解析 |

### 2.2 上游模块路径与持久化文件清单

上游代码位于 `<REPO>/backend/app/`，默认所有持久化路径均基于 `app.config.BASE_DIR`（即 `<REPO>` 根目录）：
- `data/article_cache.db`：SQLite 文章缓存库（表名 `article_cache`，主键 `url`）。
- `data/zhihu_session.json`：知乎登录态 Cookie。
- `data/weibo_session.json`：微博登录态 Cookie。
- `data/wechat_session.json`：微信公众号登录态凭证。
- `data/resume/<task_id>.json` 与 `<task_id>.req.json`：中断续跑快照。
- `downloads/`：上游默认导出目录（`app.config.OUTPUT_DIR`）。
- **相对路径隐患**：`backend/app/scrapers/wechat.py` 第 `288`、`493`、`632` 行使用了 `Path("data/checkpoints")` 和 `Path("data/albums")`（相对 CWD，非 `BASE_DIR`）。

---

## 3. 配置体系与环境变量规范

所有配置集中于 `src/blogdistiller_mcp/config.py`（使用 `pydantic-settings` 或标准 `dataclass + os.environ`），支持通过环境变量或 CLI 参数注入：

| 环境变量 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `BLOGDISTILLER_REPO_PATH` | `Path \| None` | 自动探测（见下） | 指向博萃源码仓库根目录（需包含 `backend/app/models.py`）。若 `app` 已在 `sys.path` 中可直接导入则可不填。 |
| `BLOGDISTILLER_DATA_DIR` | `Path` | 若存在可写的 `<REPO>/data` 则复用，否则 `~/.blogdistiller/data` | 缓存数据库与三平台登录态目录；与博萃桌面端指向同一目录即可无缝共享登录态与缓存。 |
| `BLOGDISTILLER_OUTPUT_DIR` | `Path` | `~/Downloads/BlogDistiller-MCP` | 导出文件默认落盘目录（自动创建，无权限时回落至 `~/.blogdistiller/downloads`）。 |
| `BLOGDISTILLER_ALLOWED_OUTPUT_ROOTS` | `str`（系统路径分隔符分隔） | `OUTPUT_DIR` + `~/Downloads` | 允许 MCP 写入文件的根目录白名单；防止 LLM 通过路径穿越写入系统敏感路径。 |
| `BLOGDISTILLER_MAX_CONCURRENCY` | `int` | `3`（范围 `1..8`） | `fetch_articles_batch` 并发抓取上限，防止触发目标平台限流。 |
| `BLOGDISTILLER_MAX_EXPORT_JOBS` | `int` | `2`（范围 `1..4`） | 同时运行中的重型批量导出任务上限，防止多 Playwright 实例撑爆内存。 |
| `BLOGDISTILLER_DEFAULT_MAX_CHARS` | `int` | `30000` | 单篇抓取默认返回的最大字符数（超出时截断并返回 `truncated=True` + `next_offset`）。 |
| `BLOGDISTILLER_BATCH_TOTAL_CHAR_BUDGET` | `int` | `60000` | `fetch_articles_batch` 单次响应正文总字符预算，防止撑爆 Agent 上下文。 |
| `BLOGDISTILLER_CATALOG_TTL_SECONDS` | `int` | `1800` | 目录检索缓存（`catalog_id`）存活时间（30 分钟）。 |
| `BLOGDISTILLER_ALLOW_PRIVATE_NETWORK` | `bool` | `false` | 严格默认关闭；仅显式开启时允许通用抓取访问私网/回环地址（用于本地测试）。 |
| `BLOGDISTILLER_LOG_LEVEL` | `str` | `INFO` | `stderr` 日志级别（`DEBUG`/`INFO`/`WARNING`/`ERROR`）。 |

### 3.1 数据目录与输出目录重定向机制（严格顺序，防值绑定失效）

上游 `app/task_manager.py:9` 使用 `from app.config import OUTPUT_DIR, BASE_DIR` 做了**模块导入期值绑定**，而 `app/core/cache.py:71` 在**导入期即执行 `init_db()`**。若先导入 `task_manager` 再改 `app.config.OUTPUT_DIR`，导出器仍会写入旧目录。

因此 `EngineLoader.load()` 在 `suppress_stdout_to_stderr()` 上下文内**必须严格按以下顺序初始化**：
1. 确保 `settings.data_dir` 与 `settings.output_dir` 存在且可写；
2. **先仅导入 `app.config`**，立即覆盖 `app.config.OUTPUT_DIR = settings.output_dir`；
3. 再导入 `app.core.cache`，若 `settings.data_dir != app.core.cache.CACHE_DIR`，立即覆盖 `app.core.cache.CACHE_DIR = settings.data_dir` 与 `app.core.cache.DB_PATH = settings.data_dir / "article_cache.db"` 并重新调用 `app.core.cache.init_db()`；
4. 导入鉴权模块并重绑路径常量：
   - `app.core.zhihu_auth.DATA_DIR = settings.data_dir` 且 `SESSION_FILE = settings.data_dir / "zhihu_session.json"`；
   - `app.core.weibo_auth.DATA_DIR = settings.data_dir` 且 `WEIBO_AUTH_FILE = settings.data_dir / "weibo_session.json"`；
   - `app.core.wechat_auth.DATA_DIR = settings.data_dir` 且 `WECHAT_SESSION_FILE = settings.data_dir / "wechat_session.json"`；
5. 最后导入 `app.task_manager`，并显式同步：
   - `app.task_manager.OUTPUT_DIR = settings.output_dir`（防外部已预先导入导致值绑定漂移）；
   - `app.task_manager.task_manager._snap_dir = settings.data_dir / "resume"`。
6. **更优演进**：同时可按第 10 节建议给上游仓库合并微小补丁，让 `app/config.py` 原生读取环境变量；在未合并上游补丁前，上述 5 步初始化即可 100% 稳定生效。

---

## 4. 核心工程模块详细设计

### 4.1 目录结构规范（`e:\Tools\MCP\博萃MCP`）

```text
e:\Tools\MCP\博萃MCP\
├── pyproject.toml                       # 项目元数据、依赖声明与 CLI 入口点 blogdistiller-mcp
├── README.md                            # 安装、配置与主流客户端接入指南
├── DEVELOPMENT_SPEC.md                  # 本开发规格说明书
├── LICENSE                              # MIT
├── skills/
│   └── blogdistiller/
│       └── SKILL.md                     # 配套 Companion Skill（教 Agent 最佳调用工作流）
├── src/
│   └── blogdistiller_mcp/
│       ├── __init__.py                  # 版本号 __version__ = "0.1.0"
│       ├── __main__.py                  # python -m blogdistiller_mcp 入口
│       ├── cli.py                       # CLI 参数解析（--transport / --host / --port / --repo-path 等）
│       ├── config.py                    # 强类型配置与环境变量解析
│       ├── logging_setup.py             # stderr 日志配置 + stdout 隔离守卫（redirect_stdout_to_stderr）
│       ├── security.py                  # SSRF 校验、输出路径白名单校验、敏感字段脱敏器
│       ├── schemas.py                   # 全部 Tool 的 Pydantic 出参/子结构模型
│       ├── server.py                    # MCPServer 实例、lifespan、Resources、Prompts 与 Tool 注册
│       ├── engine/
│       │   ├── __init__.py
│       │   ├── loader.py                # 延迟加载上游 backend/app、路径绑定、环境自检
│       │   ├── router.py                # 平台识别 + 单篇 URL 判定 + 全平台 Scraper 工厂（修复上游缺陷）
│       │   ├── single_fetcher.py        # 单篇/批量正文直取（含缓存校验、微博单条补齐、掘金 ID 提取、截断分片）
│       │   ├── catalog_store.py         # 博主/合集目录抓取 + 内存 TTL 缓存 + 筛选排序分页
│       │   ├── export_runner.py         # 异步导出任务编排（自动处理 WAITING_CONFIRMATION、结果映射本地真实路径）
│       │   ├── auth_service.py          # 三平台登录状态检测与渐进式鉴权（脱敏隔离）
│       │   └── cache_service.py         # SQLite 缓存搜索与统计（WAL + timeout 并发保护）
│       └── tools/
│           ├── __init__.py
│           ├── discovery.py             # list_platforms, list_author_articles
│           ├── reading.py               # fetch_article, fetch_articles_batch, search_cached_articles
│           ├── exporting.py             # start_export_task, get_export_task, control_export_task
│           └── auth.py                  # check_auth_status, sync_platform_auth
└── tests/
    ├── conftest.py                      # 通用 fixture（临时数据目录、Mock 引擎、MCP Client）
    ├── test_security.py                 # SSRF、路径穿越、凭据脱敏测试
    ├── test_router_and_fetcher.py       # 12 平台路由、单篇不溯源、掘金/微博边界、字符分片测试
    ├── test_catalog_store.py            # 分页、关键词筛选、排序、TTL 过期测试
    ├── test_export_runner.py            # WAITING_CONFIRMATION 自动解死锁、本地路径映射、取消控制测试
    ├── test_mcp_protocol.py             # MCP Client 内存直连协议测试（schemas/annotations/structured_content/ToolError）
    ├── test_stdio_cleanliness.py        # 真实 stdio 子进程冒烟测试（校验 stdout 零杂音）
    └── test_live_smoke.py               # @pytest.mark.live 真实联网冒烟测试（默认跳过）
```

### 4.2 `stdout` 零污染与 Windows 编码守卫（`logging_setup.py`）

1. 在 `cli.py` / `__main__.py` 最顶部（导入任何业务模块之前）：
   - 对 `sys.stderr` 调用 `reconfigure(encoding="utf-8", errors="replace")`（仅当存在 `reconfigure` 属性时，防止 Windows GBK 控制台打印中文或 Emoji 崩溃）；
   - 配置 `logging.basicConfig(stream=sys.stderr, ...)`；
   - 将 `httpx` / `httpcore` / `uvicorn` 等第三方 logger 收敛到 `WARNING` 级别并绑定至 `sys.stderr`。
2. 提供上下文管理器 `suppress_stdout_to_stderr()`：
   - 在 `loader.py` 首次导入上游 `app.*` 模块以及每次调用上游同步/异步方法外层包裹（或于 `lifespan` 初始化完成后，在 `stdio` 模式下注意不要替换已由 `mcp.server.stdio.stdio_server()` 接管的底层 fd，仅重定向 Python 层的 `sys.stdout` 到 `sys.stderr`）。
   - **重要原理验证**：`mcp==2.3.0` 的 `stdio_server()` 内部先 `os.dup(1)` 拿到独立的二进制句柄发送 JSON-RPC，再把 fd 1 指向 stderr；但 Python 代码的 `print()` 在 `stdio_server()` 启动**之前**仍会直写原始 fd 1。因此：
     - **启动前**：禁止在顶层 `import` 阶段导入任何上游 `app.*` 模块；
     - **启动后（`lifespan` 内部）**：此时 `stdio_server()` 已接管原始 fd 1，再执行 `EngineLoader.load()`，同时用 `contextlib.redirect_stdout(sys.stderr)` 双重兜底，彻底杜绝任何杂音进入 JSON-RPC 管道。
3. **Windows EventLoop 说明**：
   - Python `>=3.10` 在 Windows 上默认即为 `WindowsProactorEventLoopPolicy`，与 `anyio`（asyncio 后端）及 `async_playwright`（`BaijiahaoScraper`）兼容。不要在代码里强制切换为 `WindowsSelectorEventLoopPolicy`（会导致 Playwright 子进程启动报 `NotImplementedError`）。

### 4.3 `PlatformRouter` 与 `SingleArticleFetcher`（核心去坑设计）

#### 1) 平台自动识别规则（`router.py`）
严格对齐并增强上游 `TaskManager._detect_platform`（按顺序匹配 URL 域名，不区分大小写）：
- `weixin.qq.com` -> `wechat`
- `zhihu.com` -> `zhihu`
- `weibo.com` / `weibo.cn` -> `weibo`
- `blog.sina.com.cn` -> `sina_blog`
- `jianshu.com` -> `jianshu`
- `sohu.com` -> `sohu`
- `baijiahao.baidu.com` / `author.baidu.com` -> `baijiahao`
- `csdn.net` -> `csdn`
- `51cto.com` -> `51cto`
- `juejin.cn` -> `juejin`
- `cnblogs.com` -> `cnblogs`
- 其他合法 `http(s)` URL -> `custom_urls`

若调用方显式指定了 `platform`（非 `"auto"`），优先尊重指定值；否则自动识别。

#### 2) 单篇 URL 详情抓取协议（`single_fetcher.py`）
执行 `fetch_article(url, ...)` 时严格按以下流水线执行，**绝不调用 `get_article_list()`**：

1. **URL 安全校验**：调用 `security.validate_external_url(url)`（校验协议与 SSRF）。
2. **本地缓存查询**（当 `use_cache=True` 且 `force_refresh=False`）：
   - 查 `article_cache.db`；
   - 复用上游 `task_manager.py:870-894` 同款**过期/脏缓存判定逻辑**（含 `\x0a`/`\x26` 乱码、`visibility: hidden`、`is_failed`、空正文且无图、含 `"抓取失败"`/`"内容获取异常"`、搜狐加密图片未解密等）；
   - 命中有效缓存直接进入第 5 步，零网络开销。
3. **平台专属前置元数据构造**：
   - **`juejin`**：正则提取 `r"juejin\.cn/post/(\d+)"` 作为 `meta["id"]`；若未匹配则报 `ToolError("无法从掘金链接提取文章 ID，请提供形如 https://juejin.cn/post/<数字ID> 的单篇文章链接")`。
   - **`weibo`**：检测是否为单条微博 URL（`weibo.com/<uid>/<bid>`、`weibo.com/detail/<mid>`、`m.weibo.cn/status/<id>`、`m.weibo.cn/detail/<id>`），提取 `<id_or_bid>` 后，使用带本地微博 Cookie（如有）与 `trust_env=False` 的 `httpx.AsyncClient` 请求 `https://m.weibo.cn/statuses/show?id=<id_or_bid>`（Referer `https://m.weibo.cn/`、移动端 UA）：
     - 若返回 `ok == 1` 且含 `data`（即完整 `mblog` 对象），构造 `meta = {"id": str(data.get("id", bid)), "url": url, "title": ..., "publish_time": ..., "mblog": data}` 再交给 `WeiboScraper.scrape_article_detail(meta)`；
     - 若被拦截或要求登录，抛出清晰的 `ToolError` 并建议先调用 `check_auth_status("weibo")` / `sync_platform_auth("weibo", "sync_browser")`。
   - **`zhihu`**：按 URL 推断 `content_type`：`/question/\d+/answer/\d+` -> `"answer"`，`/pin/\d+` -> `"pin"`，其余 -> `"article"`；传入 `meta = {"url": url, "content_type": content_type}`。
   - **`wechat`**：若 URL 含 `appmsgalbum` 或 `album_id=`，说明这是**合集链接而非单篇文章**，应立即返回可读的 `ToolError("该链接是微信公众号合集页，请改用 list_author_articles 检索合集目录，或 start_export_task 批量导出")`！
   - **其他平台**（`csdn` / `51cto` / `cnblogs` / `jianshu` / `sina_blog` / `sohu` / `baijiahao` / `custom_urls`）：构造 `meta = {"url": url}`（其中 `custom_urls` 仅用于非上述 11 平台的通用网页，直接调用通用解析分支，不走内部二次平台分发）。
4. **生命周期严格回收**：
   ```python
   scraper = router.create_scraper(platform, target=url, ...)
   try:
       article = await asyncio.wait_for(
           scraper.scrape_article_detail(meta),
           timeout=timeout_seconds,
       )
   finally:
       await scraper.close()
   ```
   - 若 `article.is_failed` 为真，或正文为空且无图片，或正文包含 `"抓取失败"` / `"内容获取异常"`，则**不写缓存**，并抛出含真实 `error_reason` 与平台排查建议的 `ToolError`。
   - 若成功且 `use_cache=True`，写入 `article_cache.db`（WAL + 超时锁）。
5. **正文输出与上下文保护**：
   - 可选 `include_images=False` 时，从返回的 Markdown 视图中剥离 `![...](...)` 行（不影响缓存原文），进一步为纯文本分析节省 Token；
   - 若 `save_to_path` 已指定，经 `security.validate_output_path()` 校验后将**完整未截断**的带 YAML Frontmatter Markdown 写入该路径；
   - 按 `offset`（默认 `0`）与 `max_chars`（默认 `30000`，上限 `100000`）切片，计算 `total_chars`、`truncated`、`next_offset`；
   - 若 `truncated=True`，在 Markdown 末尾追加明确提示：`> [内容已截断：当前展示 {offset}~{end}/{total_chars} 字符，可传入 offset={next_offset} 继续读取，或传 save_to_path 完整落盘]`。

### 4.4 `WeChatScraper` 相对路径隔离守卫

审计发现上游 `backend/app/scrapers/wechat.py:288, 493, 632` 使用了相对路径 `Path("data/checkpoints")` 和 `Path("data/albums")`。由于在多线程/异步并发下频繁 `os.chdir()` 不安全，采用两层防护：
1. **推荐首选**：在上游仓库同步将这 3 处改为 `BASE_DIR / "data/checkpoints"` 和 `BASE_DIR / "data/albums"`（零破坏性修复）；
2. **MCP 兜底保护**：在 `server.py` 的 `lifespan` 启动阶段（单次、在任何并发任务开始前），若环境变量未禁用，可将进程启动工作目录切换到 `settings.data_dir.parent`（仅当 `settings.data_dir.name == "data"` 时），或在 `EngineLoader` 中检测并记录警告，确保微信缓存绝不污染用户代码仓库目录。

### 4.5 目录检索缓存与分页（`catalog_store.py`）

针对大博主（如简书/知乎/微博 2000~6000+ 篇）场景，直接把全部文章列表返回给 LLM 会瞬间耗尽上下文窗口。`CatalogStore` 采用**两阶段分页缓存**：
1. 首次调用 `list_author_articles` 时执行 `scraper.get_author_info()` + `scraper.get_article_list(progress_callback=...)`（通过 `ctx.report_progress` 上报已发现篇数，注意在同步回调中安全调度协程，避免脱离事件循环崩溃）；
2. 统一做标题清洗（复用上游 `dedupe_wechat_title`）与 `declared_count` / `truncated` / `explanation` 提取（去除 `explanation` 中的 `<b>` / `<br>` HTML 标签转为纯文本，便于 Agent 阅读！）；
3. 存入内存 `CatalogStore`（LRU 上限 100 份，TTL 默认 1800 秒），生成 `catalog_id`（如 `cat_a1b2c3d4`）；
4. 后续翻页、关键词搜索、按时间/点赞排序只需传入 `catalog_id`，毫秒级响应、零重复请求；
5. `start_export_task` 支持直接接收 `catalog_id`（配合 `article_indices` 或 `date_from`/`date_to`/`keyword`），无缝透传 `articles_meta`（完整保留知乎 `content_type`/`column_title`、微博 `mblog` 等上游关键字段！）。

### 4.6 异步导出编排与死锁化解（`export_runner.py`）

1. **为什么不用单次同步调用完成大批量导出**：100 篇文章 + PDF/Word 渲染往往耗时 2~10 分钟，远超 MCP 客户端 30~60 秒的 Tool Call 超时阈值。必须采用 **`start_export_task` -> `get_export_task` -> `control_export_task`** 异步状态机。
2. **自动化解 `WAITING_CONFIRMATION` 死锁**：
   - `ExportRunner` 为每个由 MCP 创建的任务订阅 `task_manager.subscribe(task_id)`（独立监控协程）；
   - 一旦检测到 `task.status == TaskStatusEnum.WAITING_CONFIRMATION`：
     - `on_partial_failure == "skip_and_export"`（默认）：立即调用 `await task_manager.handle_decision(task_id, "skip_and_export")`；
     - `on_partial_failure == "retry_once"`：首次触发调用 `"retry_failed"`，记录已重试标记；若仍有失败自动兜底跳过导出；
     - `on_partial_failure == "fail"`：调用 `"cancel"` 并将任务标记为因部分失败中止；
   - 无论何种情况，绝不允许任务永久停留在 `WAITING_CONFIRMATION`。
3. **本地真实路径交付与防覆盖**：
   - 上游 `TaskProgress.export_files` 存的是 Web 下载路由 `{"md": "/api/download/xxx.md", "zip": "/api/download/xxx.zip"}`（超 800 篇自动分批或按专栏分组时会包含 `zip_batch_1`、`zip_batch_2` 等键）；
   - `ExportRunner` 必须提取文件名并映射为本机真实绝对路径（`settings.output_dir / filename`），若用户指定了自定义 `output_dir`（已过路径白名单校验），在任务 `COMPLETED` 后将所有产物原子复制到目标 `output_dir` 并返回最终真实绝对路径及文件大小（bytes）；
   - **防止两阶段导出二次切片**：当通过 `catalog_id` 或 `article_urls` 构造 `request.articles_meta` 传给 `TaskCreateRequest` 时，筛选与切片（`date_from`/`date_to`/`start_index`/`end_index`/`max_articles`）由 `ExportRunner` 预先完成，传给上游 `TaskCreateRequest` 时必须固定置 `start_index=1, end_index=None, max_articles=None`，防止被上游 `task_manager.py:798-808` 二次切片错位。
   - **同目标防写冲突**：上游按 `f"{filename_prefix}.{ext}"` 写盘，同一 `(platform, target)` 不允许两个导出任务并发执行（若检测到同一目标有运行中任务，返回已有 `task_id` 或抛出清晰提示）。
4. **并发与生命周期管控**：
   - 使用 `asyncio.Semaphore(settings.max_export_jobs)` 限制并发导出数，超限时排队或清晰提示；
   - `lifespan` 关闭时优雅取消运行中任务、回收未关闭的 Playwright 子进程。

---

## 5. MCP 接口完整规格（Tools / Resources / Prompts）

### 5.1 Server 元数据与 `instructions`

```python
mcp = MCPServer(
    name="blogdistiller-mcp",
    title="BlogDistiller · 博萃多平台文章抓取与知识归档引擎",
    version="0.1.0",
    instructions=(
        "博萃（BlogDistiller）本地优先多平台博文抓取与归档工具，支持微信公众号、知乎、微博、"
        "简书、新浪博客、搜狐号、百家号、CSDN、掘金、博客园、51CTO 及通用网页。\n"
        "推荐工作流：\n"
        "1. 读单篇文章直接调 fetch_article；读 2~20 篇调 fetch_articles_batch。\n"
        "2. 浏览博主/合集全量文章，先调 list_author_articles 分页检目录，再按需抓单篇或批量导出。\n"
        "3. 批量导出 Markdown/PDF/Word/HTML/ZIP 属于长耗时任务，请调 start_export_task 后轮询 get_export_task。\n"
        "4. 知乎全量主页或微博遇权限拦截时，先调 check_auth_status，再按需调 sync_platform_auth。"
    ),
    lifespan=app_lifespan,
)
```

### 5.2 10 个 Core Tools 契约定义

> **统一错误规范**：业务可恢复错误（URL 无效、平台风控、需登录、任务不存在、超时、路径越界）统一抛出 `ToolError("清晰中文错误说明 + 可执行修复建议")`，MCP 框架会自动返回 `isError=True`，切勿向客户端泄露未处理的 Python Traceback。

---

#### Tool 1: `list_platforms`
- **Annotations**：`ToolAnnotations(title="列出支持平台与环境状态", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)`
- **入参**：无
- **出参**：`PlatformMatrixResult`（Pydantic `BaseModel`）
  ```python
  class PlatformCapability(BaseModel):
      id: str                          # 如 "zhihu", "wechat", "csdn" ...
      name: str                        # 中文名
      category: str                    # 分类
      supports_single_article: bool
      supports_author_catalog: bool
      requires_playwright: bool
      auth_requirement: Literal["none", "optional", "recommended_for_catalog"]
      url_examples: list[str]
      notes: str

  class EnvironmentStatus(BaseModel):
      engine_loaded: bool
      playwright_available: bool
      data_dir: str
      output_dir: str
      cached_articles_count: int

  class PlatformMatrixResult(BaseModel):
      platforms: list[PlatformCapability]
      environment: EnvironmentStatus
  ```

---

#### Tool 2: `fetch_article`（最高频核心工具）
- **Annotations**：`ToolAnnotations(title="抓取单篇文章正文", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True)`（注：因支持可选 `save_to_path` 和写本地缓存，`readOnlyHint` 设为 `False` 更符合 MCP 规范语义）
- **入参**：
  - `url: Annotated[str, Field(description="单篇文章的完整 HTTP/HTTPS 链接")]`
  - `platform: Annotated[Literal["auto", "wechat", "zhihu", "weibo", "sina_blog", "jianshu", "sohu", "baijiahao", "csdn", "51cto", "juejin", "cnblogs", "custom_urls"], Field(description="目标平台，默认 auto 自动按域名识别")] = "auto"`
  - `enable_noise_filter: Annotated[bool, Field(description="是否智能去噪（去除广告、引流关注语）")] = True`
  - `remove_image_watermark: Annotated[bool, Field(description="是否去除图片水印并还原原图 URL")] = True`
  - `include_images: Annotated[bool, Field(description="返回 Markdown 中是否保留图片语法；纯文本阅读分析可设为 False 省 Token")] = True`
  - `use_cache: Annotated[bool, Field(description="是否允许命中并写入本地 SQLite 缓存")] = True`
  - `force_refresh: Annotated[bool, Field(description="是否强制忽略旧缓存重新联网抓取")] = False`
  - `offset: Annotated[int, Field(ge=0, description="正文字符起始偏移，用于长文章分段续读")] = 0`
  - `max_chars: Annotated[int, Field(ge=500, le=100000, description="本次返回的正文最大字符数")] = 30000`
  - `save_to_path: Annotated[str | None, Field(description="可选：将完整未截断 Markdown 保存到本地路径（须在允许的输出目录内）")] = None`
- **出参**：`Annotated[CallToolResult, ArticleFetchMetadata]`
  - `content[0]` (`TextContent`)：人类与 LLM 直接可读的精炼 Markdown（顶部含简明元信息头部：标题、作者、平台、发布时间、原文链接，紧跟去噪后的正文切片，若截断附续读提示）。
  - `structured_content`（对应 `ArticleFetchMetadata`）：
    ```python
    class ArticleFetchMetadata(BaseModel):
        url: str
        platform: str
        title: str
        author: str
        publish_time: str
        tags: list[str]
        category: str | None = None
        content_type: str | None = None
        column_title: str | None = None
        image_count: int
        images: list[str]              # 最多返回前 50 张，避免极端长图集撑爆元数据
        total_chars: int
        returned_chars: int
        offset: int
        truncated: bool
        next_offset: int | None = None
        from_cache: bool
        saved_path: str | None = None
    ```
- **设计亮点**：正文只在 `content[0].text` 出现一次，**绝不在 `structured_content` 中重复塞入整篇正文**，节省 50% Token！

---

#### Tool 3: `fetch_articles_batch`
- **Annotations**：`ToolAnnotations(title="批量抓取多篇文章正文", readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True)`
- **入参**：
  - `urls: Annotated[list[str], Field(min_length=1, max_length=20, description="文章链接列表（1~20 条，支持跨平台混合）；超过 20 篇请改用 start_export_task")]`
  - `enable_noise_filter: bool = True`
  - `include_images: bool = False`（批量阅读默认不含图以节省上下文）
  - `use_cache: bool = True`
  - `max_chars_per_article: Annotated[int, Field(ge=500, le=20000, description="单篇最大返回字符数")] = 4000`
  - `total_char_budget: Annotated[int, Field(ge=2000, le=80000, description="本次响应总正文字符预算，超出后的篇目仅返回元数据并提示单篇续读")] = 40000`
- **进度上报**：每抓完 1 篇调用 `await ctx.report_progress(idx, len(urls), f"已抓取 {idx}/{len(urls)}: {title[:30]}")`。
- **出参**：`BatchFetchResult`（Pydantic `BaseModel`）
  ```python
  class BatchArticleItem(BaseModel):
      url: str
      platform: str
      status: Literal["success", "failed"]
      title: str = ""
      author: str = ""
      publish_time: str = ""
      total_chars: int = 0
      truncated: bool = False
      from_cache: bool = False
      markdown_excerpt: str = ""
      error_reason: str | None = None

  class BatchFetchResult(BaseModel):
      total: int
      succeeded: int
      failed: int
      budget_exhausted: bool
      items: list[BatchArticleItem]
  ```

---

#### Tool 4: `list_author_articles`
- **Annotations**：`ToolAnnotations(title="检索博主或合集文章目录", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)`
- **入参**：
  - `target: Annotated[str | None, Field(description="博主主页 URL、博主 ID 或微信公众号合集链接；首次检索必填；翻页可省略并传 catalog_id")] = None`
  - `platform: Annotated[Literal["auto", "wechat", "zhihu", "weibo", "sina_blog", "jianshu", "sohu", "baijiahao", "csdn", "51cto", "juejin", "cnblogs"], Field(description="目标平台，默认 auto")] = "auto"`
  - `catalog_id: Annotated[str | None, Field(description="复用上次检索的目录缓存 ID 进行翻页/筛选/排序，避免重复翻页请求")] = None`
  - `max_articles: Annotated[int | None, Field(ge=1, le=20000, description="最大检索篇数上限；不填表示尽量全量检索")] = None`
  - `zhihu_content_types: Annotated[list[Literal["articles", "answers", "pins"]] | None, Field(description="知乎专用：仅检索勾选类型")] = None`
  - `date_from: Annotated[str | None, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="起始日期 YYYY-MM-DD（含当天）")] = None`
  - `date_to: Annotated[str | None, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="结束日期 YYYY-MM-DD（含当天）")] = None`
  - `keyword: Annotated[str | None, Field(description="按标题关键词（不区分大小写）过滤目录")] = None`
  - `sort_by: Annotated[Literal["default", "newest", "oldest", "likes"], Field(description="排序方式")] = "default"`
  - `page: Annotated[int, Field(ge=1, description="页码，从 1 开始")] = 1`
  - `page_size: Annotated[int, Field(ge=1, le=200, description="每页返回条数，默认 50")] = 50`
- **出参**：`CatalogPageResult`（Pydantic `BaseModel`）
  ```python
  class CatalogArticleEntry(BaseModel):
      index: int                    # 在当前过滤结果中的 1-based 序号
      id: str
      title: str
      url: str
      publish_time: str = ""
      content_type: str | None = None
      column_title: str | None = None
      like_count: int | None = None

  class CatalogPageResult(BaseModel):
      catalog_id: str               # 可直接用于后续翻页或 start_export_task
      platform: str
      author: str
      category_name: str | None = None
      declared_count: int | None = None
      total_discovered: int         # 检索到的原始总篇数
      total_filtered: int           # 经日期/关键词过滤后的篇数
      truncated: bool               # 是否因平台风控/上限被截断（绝不谎报无遗漏）
      explanation: str | None = None
      page: int
      page_size: int
      total_pages: int
      has_more: bool
      items: list[CatalogArticleEntry]
  ```

---

#### Tool 5: `start_export_task`
- **Annotations**：`ToolAnnotations(title="启动异步批量导出任务", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)`
- **入参**：
  - `target: Annotated[str | None, Field(description="博主主页链接、公众号合集链接或换行分隔的多条文章 URL；与 catalog_id / article_urls 三选一")] = None`
  - `platform: Annotated[Literal["auto", "wechat", "zhihu", "weibo", "sina_blog", "jianshu", "sohu", "baijiahao", "csdn", "51cto", "juejin", "cnblogs", "custom_urls"], Field(description="目标平台")] = "auto"`
  - `catalog_id: Annotated[str | None, Field(description="可选：基于 list_author_articles 返回的 catalog_id 导出，免去重复检目录并保留专栏/分类元数据")] = None`
  - `article_urls: Annotated[list[str] | None, Field(description="可选：显式指定要导出的文章 URL 列表（若同时传 catalog_id 则从中精确匹配元数据）")] = None`
  - `export_formats: Annotated[list[Literal["md", "pdf", "html", "original_html", "docx", "txt"]], Field(min_length=1, description="导出格式列表，默认仅 ['md'] 兼顾速度；系统始终自动附带双模态 ZIP 归档包")] = ["md"]`
  - `image_mode: Annotated[Literal["compressed", "original", "none"], Field(description="配图模式：compressed 推荐压缩图 / original 高清原图 / none 纯文本无图（RAG 语料首选）")] = "compressed"`
  - `enable_noise_filter: bool = True`
  - `remove_image_watermark: bool = True`
  - `use_cache: bool = True`
  - `max_articles: Annotated[int | None, Field(ge=1, le=20000)] = None`
  - `start_index: Annotated[int, Field(ge=1)] = 1`
  - `end_index: Annotated[int | None, Field(ge=1)] = None`
  - `date_from: Annotated[str | None, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")] = None`
  - `date_to: Annotated[str | None, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")] = None`
  - `group_by_column: Annotated[bool, Field(description="知乎按专栏 / 新浪博客按栏目分组打包")] = False`
  - `batch_size: Annotated[int | None, Field(ge=50, le=2000, description="分批每批篇数；留空时超 800 篇自动按 500 篇/批拆分")] = None`
  - `zhihu_content_types: list[Literal["articles", "answers", "pins"]] | None = None`
  - `author_name_override: str | None = None`
  - `output_dir: Annotated[str | None, Field(description="可选自定义保存目录（须在允许目录白名单内），留空使用默认导出目录")] = None`
  - `on_partial_failure: Annotated[Literal["skip_and_export", "retry_once", "fail"], Field(description="当部分文章抓取失败时的自动处理策略，防止挂起死锁")] = "skip_and_export"`
- **出参**：`ExportTaskCreatedResult`（`task_id`, `status`, `platform`, `output_dir`, `message`）

---

#### Tool 6: `get_export_task`
- **Annotations**：`ToolAnnotations(title="查询导出任务进度与产物路径", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)`
- **入参**：
  - `task_id: Annotated[str, Field(description="start_export_task 返回的任务 ID")]`
  - `wait_seconds: Annotated[int, Field(ge=0, le=25, description="可选短等待秒数：若任务未结束最多阻塞等待该秒数，期间如完成立即返回；最大 25 秒防客户端超时")] = 0`
- **出参**：`ExportTaskStatusResult`
  ```python
  class ExportedFileInfo(BaseModel):
      format_key: str               # "md", "pdf", "zip", "zip_batch_1" 等
      file_path: str                # 本机真实绝对路径
      size_bytes: int

  class FailedArticleSummary(BaseModel):
      title: str
      url: str
      error_reason: str

  class ExportTaskStatusResult(BaseModel):
      task_id: str
      platform: str
      author_name: str
      status: str                   # pending / fetching_list / scraping_articles / paused / exporting / completed / failed / cancelled
      progress_percent: float
      total_articles: int
      current_article_index: int
      current_article_title: str
      succeeded_count: int
      failed_count: int
      failed_samples: list[FailedArticleSummary]  # 最多返回前 20 条失败样例
      message: str
      error_message: str | None = None
      output_dir: str
      files: list[ExportedFileInfo]
      created_at: str
      completed_at: str | None = None
  ```

---

#### Tool 7: `control_export_task`
- **Annotations**：`ToolAnnotations(title="控制导出任务或恢复中断任务", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)`
- **入参**：
  - `action: Annotated[Literal["pause", "resume", "cancel", "stop_and_export", "list_active", "list_incomplete", "resume_incomplete", "discard_incomplete"], Field(description="控制动作")]`
  - `task_id: Annotated[str | None, Field(description="目标任务 ID；list_active / list_incomplete 时可为空")] = None`
- **出参**：`TaskControlResult`（`ok: bool`, `action: str`, `task_id: str | None`, `message: str`, `tasks: list[dict[str, Any]]`）

---

#### Tool 8: `check_auth_status`
- **Annotations**：`ToolAnnotations(title="检查平台本地登录态", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)`
- **入参**：
  - `platform: Annotated[Literal["zhihu", "weibo", "wechat", "all"], Field(description="待检查的平台")] = "all"`
- **出参**：`AuthStatusBatchResult`
  ```python
  class PlatformAuthStatus(BaseModel):
      platform: str
      authenticated: bool
      username: str | None = None
      message: str
      next_step_hint: str | None = None  # 未登录时给出明确建议，如调用 sync_platform_auth

  class AuthStatusBatchResult(BaseModel):
      statuses: list[PlatformAuthStatus]
  ```
- **安全约束**：返回模型中**严禁包含** `cookie`、`token`、`z_c0`、`SUB`、`raw_cookie` 等任何凭据明文！

---

#### Tool 9: `sync_platform_auth`
- **Annotations**：`ToolAnnotations(title="同步或重置平台本地登录态", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)`
- **入参**：
  - `platform: Annotated[Literal["zhihu", "weibo"], Field(description="目前支持知乎与微博的本机浏览器自动同步与官方扫码登录")]`
  - `method: Annotated[Literal["sync_browser", "qr_login", "logout"], Field(description="sync_browser 从本机 Edge/Chrome 解密同步（推荐零摩擦）；qr_login 弹本机浏览器窗口扫码（最多等 120s）；logout 清除本地凭证")]`
- **行为约束**：
  - `sync_browser` 映射上游 `sync_local_browser_cookies()`（知乎）/ `sync_local_weibo_cookies()`（微博）；
  - `qr_login` 映射上游 `launch_zhihu_qr_login()` / `launch_weibo_qr_login()`，**注意说明**：该方式需要在带图形界面的本机运行，无头 Linux 服务器上应返回清晰中文错误提示；
  - `logout` 清除对应的本地 session 文件；
  - 所有返回均脱敏，只返回 `authenticated`、`username`、`message`。

---

#### Tool 10: `search_cached_articles`
- **Annotations**：`ToolAnnotations(title="检索本地已缓存历史文章", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)`
- **入参**：
  - `query: Annotated[str | None, Field(description="按标题、作者或正文模糊搜索；留空则按缓存时间倒序列出最近文章")] = None`
  - `platform: Annotated[str | None, Field(description="按平台过滤（支持中英文标识）")] = None`
  - `author: Annotated[str | None, Field(description="按作者模糊过滤")] = None`
  - `limit: Annotated[int, Field(ge=1, le=100)] = 20`
  - `offset: Annotated[int, Field(ge=0)] = 0`
- **出参**：`CacheSearchResult`（`total_matched`, `total_cached`, `by_platform`, `items: list[CachedArticleSummary]`），每条摘要含 `url`, `title`, `author`, `platform`, `publish_time`, `cached_at`, `chars_count`, `summary`（前 200 字）；Agent 需看全文时再传该 `url` 调 `fetch_article(url, use_cache=True)` 即可毫秒级零网络获取！

---

### 5.3 Resources 与 Prompts 定义

#### Resources（只读静态/低频上下文）
1. `blogdistiller://platforms`（`mime_type="application/json"`）：返回支持平台列表与能力矩阵 JSON。
2. `blogdistiller://cache/stats`（`mime_type="application/json"`）：返回本地缓存文章总量与各平台分布统计 JSON。

#### Prompts（可复用工作流模板）
1. `research_blogger(target: str, topic: str = "")`：引导 Agent 按「`list_author_articles` 检目录 -> 结合 `topic` 挑 5~10 篇代表作 -> `fetch_articles_batch` 或逐篇 `fetch_article` -> 输出结构化核心观点、方法论与原文引用链接」执行。
2. `archive_to_knowledge_base(target: str, output_dir: str = "", formats: str = "md")`：引导 Agent 按「检查登录态（若为知乎/微博）-> `list_author_articles` 确认规模 -> 按规模推荐 `image_mode`（RAG 推荐 `none`，阅读推荐 `compressed`）-> `start_export_task` -> 轮询 `get_export_task` 直到落盘并汇报产物路径」执行。

---

## 6. 安全与稳定性硬化规范（`security.py` & 运行时守卫）

### 6.1 SSRF 防护（针对 URL 抓取）
`validate_external_url(url: str, allow_private: bool = False) -> str` 必须执行以下全部检查：
1. 仅允许 `scheme in ("http", "https")`，拒绝 `file://`、`ftp://`、`javascript:`、`data:`、`gopher://` 等；
2. 必须存在合法 `hostname`，禁止带 `@` 凭据混淆或空主机名；
3. 当 `allow_private=False` 时：
   - 拒绝 `localhost`、`*.localhost`、`*.local`、`*.internal`；
   - 通过 `socket.getaddrinfo(hostname, None)` 解析全部 IPv4/IPv6 地址，并用 `ipaddress.ip_address(ip)` 检查：`is_private`、`is_loopback`、`is_link_local`、`is_multicast`、`is_reserved`、`is_unspecified` 任一为真即拒绝并抛 `ToolError("出于安全策略，禁止抓取内网或本机地址")`；
   - 注意防止 DNS 解析超时卡死（包入 `asyncio.wait_for(asyncio.to_thread(...), timeout=5.0)`）。

### 6.2 文件写入路径白名单防护
`validate_output_path(path_str: str, allowed_roots: list[Path], is_dir: bool) -> Path`：
1. 拒绝含空字节 `\x00` 的路径；
2. 对目标路径和白名单根目录统一 `.expanduser().resolve()`；
3. 必须满足 `any(target == root or root in target.parents for root in resolved_roots)`；
4. 越界直接抛 `ToolError("输出路径不在允许目录白名单内，请将文件保存到默认导出目录或配置 BLOGDISTILLER_ALLOWED_OUTPUT_ROOTS")`。

### 6.3 敏感信息脱敏
编写 `redact_secrets(text: str) -> str`，在任何错误文本、日志记录前过滤 `z_c0=`、`SUB=`、`pass_ticket=`、`appmsg_token=`、`Cookie:` 等敏感模式，替换为 `[REDACTED]`。

### 6.4 SQLite 并发与只读降级
`cache_service.py` 访问 `article_cache.db` 时：
- 统一 `sqlite3.connect(str(db_path), timeout=10.0)`；
- 连接初始化时尝试开启 `PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;`（若数据库所在目录只读则静默回退只读模式，不崩溃）；
- 绝不修改上游 `article_cache` 既有表结构，保证与博萃桌面端 100% 双向兼容。

---

## 7. 传输模式、CLI 与主流客户端配置

### 7.1 `pyproject.toml` 核心依赖与入口点

```toml
[build-system]
requires = ["hatchling>=1.24.0"]
build-backend = "hatchling.build"

[project]
name = "blogdistiller-mcp"
version = "0.1.0"
description = "BlogDistiller (博萃) MCP Server — 本地优先 11+ 主流中文平台博文抓取、清洗与多格式导出"
readme = "README.md"
requires-python = ">=3.10"
license = { text = "MIT" }
authors = [{ name = "艺杯羹 (Yibeigen)" }]
dependencies = [
    "mcp>=2.3.0,<3.0.0",
    "pydantic>=2.6.0",
    "httpx>=0.27.0",
    "beautifulsoup4>=4.12.0",
    "lxml>=5.1.0",
    "markdownify>=0.11.6",
    "python-docx>=1.1.0",
    "jinja2>=3.1.3",
    "pillow>=10.2.0",
    "playwright>=1.42.0",
    "cryptography>=42.0.0,<49",
]

[project.optional-dependencies]
dev = [
    "pytest>=8.0.0",
    "pytest-asyncio>=0.23.0",
]

[project.scripts]
blogdistiller-mcp = "blogdistiller_mcp.cli:main"

[tool.hatch.build.targets.wheel]
packages = ["src/blogdistiller_mcp"]
```

### 7.2 CLI 启动参数规范（`cli.py`）

```bash
# 1. 默认 stdio 模式（供 Claude Desktop / Cursor / Antigravity / Claude Code 等拉起）
blogdistiller-mcp

# 2. 指定上游博萃仓库与共享数据目录
blogdistiller-mcp --repo-path "E:\Tools\Web\下载各个平台" --data-dir "E:\Tools\Web\下载各个平台\data"

# 3. Streamable HTTP 模式（供 Dify / FastGPT / 本地浏览器 Agent 接入；默认仅绑定 127.0.0.1:8765）
blogdistiller-mcp --transport streamable-http --host 127.0.0.1 --port 8765
```

> **安全警示**：当用户传 `--host 0.0.0.0` 时，CLI 必须在 `stderr` 输出醒目警告提示风险（默认严禁监听公网地址）。调用 `mcp.run(transport="streamable-http", host=args.host, port=args.port, streamable_http_path="/mcp")`（签名已按 `mcp==2.3.0` 实测校验）。

### 7.3 主流 AI 客户端接入配置模板（写入 `README.md`）

#### Claude Desktop / Cursor / Antigravity（`stdio` 模式）
```json
{
  "mcpServers": {
    "blogdistiller": {
      "command": "uv",
      "args": [
        "--directory",
        "E:\\Tools\\MCP\\博萃MCP",
        "run",
        "blogdistiller-mcp"
      ],
      "env": {
        "BLOGDISTILLER_REPO_PATH": "E:\\Tools\\Web\\下载各个平台",
        "BLOGDISTILLER_DATA_DIR": "E:\\Tools\\Web\\下载各个平台\\data"
      }
    }
  }
}
```

#### Claude Code（命令行一键注册）
```bash
claude mcp add blogdistiller \
  -e BLOGDISTILLER_REPO_PATH="E:\Tools\Web\下载各个平台" \
  -e BLOGDISTILLER_DATA_DIR="E:\Tools\Web\下载各个平台\data" \
  -- uv --directory "E:\Tools\MCP\博萃MCP" run blogdistiller-mcp
```

#### Streamable HTTP 客户端（如 Dify / FastGPT / 自定义 Client）
- Endpoint：`http://127.0.0.1:8765/mcp`

---

## 8. 配套 Companion Skill 规范（`skills/blogdistiller/SKILL.md`）

项目交付时一并在 `skills/blogdistiller/SKILL.md` 提供一份精简（60~100 行）的配套 Skill，便于支持 Skill 的 Agent 获得最佳调度策略：
- **何时触发**：当用户要求抓取、阅读、总结、分析或批量备份微信公众号、知乎、微博、简书、新浪博客、搜狐号、百家号、CSDN、掘金、博客园、51CTO 博文或博主主页时。
- **决策规则**：
  1. 单篇文章 -> 直接 `fetch_article`；遇截断（`truncated=true`）按 `next_offset` 续读或落盘后本地检索；
  2. 2~20 篇 -> `fetch_articles_batch`；
  3. 博主全量 / 微信合集 -> 先 `list_author_articles` 看目录规模与时间分布，绝不盲目全量读取正文进对话；
  4. 用户要生成 PDF / Word / HTML / Obsidian Markdown 归档包 -> `start_export_task` + `get_export_task(wait_seconds=15)` 轮询，完成后汇报本地真实路径；
  5. 知乎全量或微博被拦截 -> 先调 `check_auth_status`，未登录时询问用户是否允许调用 `sync_platform_auth(..., method="sync_browser")` 或 `"qr_login"`（严禁要求用户把 Cookie 粘贴到对话窗口！）；
  6. 检索历史抓过的文章 -> 先查 `search_cached_articles`，零网络直出。

---

## 9. 分阶段开发路线图与验收门禁（Milestones & DoD）

接手开发的 Agent 请按以下 5 个里程碑顺序推进，**每个里程碑必须全部通过本阶段验收测试后才可进入下一阶段**：

### Milestone 0：工程骨架与基础守卫
- [ ] 初始化 `pyproject.toml`、`src/blogdistiller_mcp/` 目录与 `uv sync` 可通过。
- [ ] 实现 `config.py`、`logging_setup.py`、`security.py`（SSRF + 路径白名单 + 脱敏）。
- [ ] **验收**：`pytest tests/test_security.py` 100% 通过（覆盖 `file://`、`127.0.0.1`、`169.254.169.254`、`[::1]`、路径穿越 `../`、凭据脱敏）。

### Milestone 1：延迟引擎加载 + 平台路由 + 单篇与批量阅读
- [ ] 实现 `engine/loader.py`（延迟导入 + 数据目录重绑 + stdout 隔离）。
- [ ] 实现 `engine/router.py` 与 `engine/single_fetcher.py`（11+1 平台路由、单篇绝不溯源、掘金 ID 提取、微博单条 `statuses/show` 补齐、严格 `await scraper.close()`、脏缓存判定、正文分片与 `save_to_path`）。
- [ ] 实现 `engine/cache_service.py`（SQLite WAL + 搜索统计）。
- [ ] 实现 Tools：`list_platforms`、`fetch_article`、`fetch_articles_batch`、`search_cached_articles`。
- [ ] **验收**：`pytest tests/test_router_and_fetcher.py` 100% 通过（含 Mock 验证：知乎/搜狐/百家号单篇绝不调 `get_article_list`、每次抓取必调 `close()`、掘金提取数字 ID、超长文分片拼接还原完整）。

### Milestone 2：目录检索分页缓存 + 鉴权工具
- [ ] 实现 `engine/catalog_store.py`（TTL 缓存、过滤、排序、分页、HTML 标签清洗 `explanation`）与 `list_author_articles`。
- [ ] 实现 `engine/auth_service.py` 与 `check_auth_status`、`sync_platform_auth`（严格脱敏）。
- [ ] **验收**：`pytest tests/test_catalog_store.py` 与鉴权脱敏单测 100% 通过。

### Milestone 3：异步导出任务编排 + 自动化解死锁
- [ ] 实现 `engine/export_runner.py`（基于 `TaskManager`、自动监听并化解 `WAITING_CONFIRMATION`、产物映射本地真实绝对路径、`output_dir` 落盘、`wait_seconds` 短等待、`lifespan` 优雅清理）。
- [ ] 实现 Tools：`start_export_task`、`get_export_task`、`control_export_task`。
- [ ] **验收**：`pytest tests/test_export_runner.py` 100% 通过（重点构造“部分失败触发 `WAITING_CONFIRMATION`”场景，验证 3 秒内自动流转至 `COMPLETED` 不死锁）。

### Milestone 4：MCP 协议全栈集成、stdio 洁净度与文档交付
- [ ] 注册全部 10 Tools + 2 Resources + 2 Prompts，接入 `cli.py`（`stdio` 与 `streamable-http`）。
- [ ] 编写 `tests/test_mcp_protocol.py`（基于 `from mcp import Client` 内存直连验证全部 Tool 的 `input_schema`、`output_schema`、`annotations`、`structured_content`、`ToolError`）。
- [ ] 编写 `tests/test_stdio_cleanliness.py`：**真实拉起 `blogdistiller-mcp` 子进程**，既通过官方 `Client(StdioServerParameters(...))` 验证完整 `list_tools` + `call_tool("list_platforms")` 端到端链路，也直接捕获原始子进程 `stdout` 断言每一非空行均为严格合法 JSON-RPC（0 行杂散 `print` 或 GBK 乱码！）。
- [ ] 编写 `tests/test_live_smoke.py`（`@pytest.mark.live` 标记，手工联网验证至少 3 个免登录平台如 CSDN/掘金/博客园/微信公众号单篇抓取与 MD 导出落盘）。
- [ ] 补全 `README.md` 与 `skills/blogdistiller/SKILL.md`。

---

## 10. 上游仓库（`E:\Tools\Web\下载各个平台`）可选协同优化清单

> 本 MCP 在**不修改上游仓库任何文件**的前提下即可完整运行；以下 4 项轻量改进建议后续择机合入上游，可进一步消除兼容胶水并为未来「桌面端桥接模式」铺路：

1. **`backend/app/config.py`**：支持通过环境变量 `BLOGDISTILLER_DATA_DIR` 和 `BLOGDISTILLER_OUTPUT_DIR` 覆盖默认 `data/` 与 `downloads/` 路径。
2. **`backend/app/scrapers/wechat.py:288, 493, 632`**：将相对路径 `Path("data/checkpoints")` / `Path("data/albums")` 改为基于 `BASE_DIR` 的绝对路径。
3. **`backend/app/scrapers/custom_urls.py:250-288`**：补齐 `sohu.com`、`baijiahao.baidu.com` / `author.baidu.com` 路由，并给每个子平台 Scraper 加上 `try ... finally: await scraper.close()` 防止连接与浏览器泄露。
4. **（未来 v2 桌面端桥接）**：桌面端 `desktop/main.js` 启动本地后端成功后将动态端口写入 `data/runtime_state.json`，并在 `backend/app/main.py` 新增 `POST /api/v1/articles/fetch` 接口，即可让 `blogdistiller-mcp` 零重装直接桥接桌面客户端内置内核。
