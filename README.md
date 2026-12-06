# BlogDistiller · 博萃 MCP Server

> **让 AI 智能体帮你抓取、下载、备份、导出全网中文博文**：微信公众号历史文章批量下载、知乎博主全部文章/回答导出、微博内容备份、CSDN 免登录下载、掘金文章转 PDF、简书/新浪博客/搜狐号/百家号/51CTO/博客园一键归档——穿透反爬、去噪去水印、直出 Markdown/PDF/Word/HTML/ZIP，构建 Obsidian 知识库与 RAG 语料库。
>
> 本地优先（Local-First）架构，数据与登录态全部留在你自己电脑。一次接入，即可在 **WorkBuddy、Trae、Qoder**、Cherry Studio、Claude、Cursor、Dify、FastGPT 等全部支持 MCP 的 AI 客户端中使用。

- **官网文档**：[doc.yibeigen.cn](https://doc.yibeigen.cn)（一键装机 Prompt / 工具手册 / 安装包下载）
- **上游核心引擎**：[wechat-article-exporter](https://github.com/yibeigen/wechat-article-exporter)（BlogDistiller · 博萃）
- **原作者 / 公众号**：艺杯羹 (Yibeigen) · 微信搜索【艺杯羹】
- **协议**：[MIT](LICENSE)
- **SDK 基准**：`mcp>=2.3.0,<3.0.0` · Python `>=3.10`
- **开发规格**：见 [DEVELOPMENT_SPEC.md](DEVELOPMENT_SPEC.md)

## 能做什么（典型场景）

- 📥 **批量下载公众号历史文章 / 合集全部推文**，转 Markdown 或离线 PDF
- 📚 **导出知乎博主全部文章、回答、想法**（含专栏分组打包）
- 💾 **微博博主内容备份**（长文自动展开全文）
- ⚡ **CSDN / 51CTO / 百家号免登录抓取**，自动穿透 521 加速乐 / JS 质询 / TLS 指纹拦截
- 🗂 **千篇级博主全量归档**：自动分批、断点续跑、按专栏/栏目分组 ZIP
- 🧠 **RAG 语料清洗**：纯文本模式（无图）、去广告引流语、本地 SQLite 语料检索

## 支持平台

| 平台 | 单篇抓取 | 博主/合集目录 | 登录态 |
| :--- | :---: | :---: | :--- |
| 微信公众号 | ✅ | ✅（公开合集） | 单篇免登录 |
| 知乎 | ✅（文章/回答/想法） | ✅ | 全量目录建议 `z_c0` |
| 微博 | ✅（单条自动补齐 mblog） | ✅ | 全量/长文需 `SUB` |
| 新浪博客 | ✅ | ✅ | 免登录 |
| 简书 | ✅ | ✅ | 免登录 |
| 搜狐号 | ✅（自动解密图片） | ✅ | 免登录 |
| 百家号 | ✅（Playwright 兜底） | ✅ | 免登录 |
| CSDN | ✅（穿透 521） | ✅ | 免登录 |
| 51CTO | ✅（穿透 JS 质询） | ✅ | 免登录 |
| 掘金 | ✅（官方 API 优先） | ✅ | 免登录 |
| 博客园 | ✅ | ✅ | 免登录 |
| 通用网页 | ✅（兜底解析） | — | 免登录 |

## 3 步快速上手（真实使用流程）

### 第 1 步：把装机指令复制给你的 AI 客户端

打开官网 [doc.yibeigen.cn/agent](https://doc.yibeigen.cn/agent/)（或直接复制下文「方式一」提示词），粘贴给 **Trae / WorkBuddy / Qoder / Cherry Studio / Cursor / Claude**，Agent 会自动完成环境检查、安装包拉取、上游引擎部署与 `doctor` 自检：

![官网一句话装好界面（doc.yibeigen.cn/agent）](docs/images/01-agent-setup.png)

### 第 2 步：用自然语言下达抓取需求，确认选项后再开始

接好 MCP 后，在客户端的 **Agent / 智能体模式**下直接发链接即可：

- **单篇阅读**：`帮我抓取这篇文章总结重点：<文章链接>`
- **仅导链接清单**：`帮我导出这个博主所有文章链接存成 TXT：<主页链接>`（零正文抓取，秒级完成）
- **批量下载归档**：`用博萃 MCP 批量下载 https://www.zhihu.com/people/yibeigen 全部文章`

> **安全防误触流程**：
> 1. 若目标需要完整目录权限（如知乎全量 / 微博长文），系统会优先调起本机扫码登录（复用系统 Edge/Chrome，无需额外下载 Chromium）；
> 2. 检索到博主文章目录后，MCP 会先弹出/列出 **「选项确认单」**（自动把你上一次用过的 **导出格式** `PDF / MD / HTML / DOCX / TXT`、**配图模式** `压缩图 / 原图 / 无图` 和 **保存位置** `默认当前工作区目录` 置顶），由你确认后再启动下载。

### 第 3 步：打开本机实时进度看板，完成导出并查看诊断

任务启动后，MCP 会自动在浏览器打开纯本机轻量进度页（`127.0.0.1` 随机端口 + 一次性 Token 鉴权，不传公网）。可实时看到当前阶段、60fps 平滑进度条、单篇实时流水，也可随时点击 **暂停 / 恢复 / 截断并立即导出 / 打开保存文件夹**：

![实机批量下载知乎博主时的本机实时进度看板（抓取正文中）](docs/images/02-progress-running.png)

导出结束后，看板自动汇总成功篇数与已落盘文件（支持 `.md` / `.pdf` / `.html` / `.docx` / `.txt` 与归档 `.zip`）；若遇个别文章受防盗链或风控限制导致自动重试一次后仍失败，看板与返回结果会给出明确的 **自愈诊断与补救建议**：

![实机导出完成后的进度看板、自愈诊断与真实落盘文件列表](docs/images/03-progress-completed.png)

## 安装

### 方式一：交给 Agent 一句话装好（推荐）

把下面这段整段复制给 WorkBuddy、Trae、Qoder、Cherry Studio 等支持 MCP 的客户端。
**不需要填任何路径**，安装位置由 Agent 和 uv 自己决定：

```text
请帮我在本机装好「博萃 BlogDistiller」MCP，并接进你所在的客户端。

我不懂技术细节，也不要问我项目该装到哪个目录——
你自己选一个合适的位置装好就行。

1. 检查环境：Python 3.10+ 和 uv（uv --version）。
   缺什么就自动装什么，装完自行验证后继续，不要停下来问我：
   - 缺 uv（Windows）：powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
     官方脚本下载失败就用：py -3 -m pip install uv
   - 缺 uv（macOS/Linux）：curl -LsSf https://astral.sh/uv/install.sh | sh
   - 缺 Python 3.10+：uv python install 3.12（uv 会自行管理，无需系统安装）
   装完 uv 后新开终端或刷新 PATH 再验证 uv --version。
   只有两种方式都失败时，才把完整报错贴给我。
2. 装 MCP 本体（它只是外壳，真正抓取靠第 3 步的上游引擎）：
   uv tool install --reinstall --refresh --from "https://github.com/yibeigen/blogdistiller-mcp.git" blogdistiller-mcp
   （--reinstall --refresh 必须带：装过旧版的机器不加会命中缓存旧包。
   报 os error 32 文件被占用时，先在客户端 MCP 设置里禁用 blogdistiller 再装）
   如果 git 拉取失败，改成：git clone 后 uv tool install --reinstall --refresh --from . blogdistiller-mcp
3. 装上游引擎（必须，否则只能空转、抓不到任何文章）：
   git clone https://github.com/yibeigen/wechat-article-exporter.git ~/.blogdistiller/upstream
   装到上面这个固定位置就不用配任何环境变量，MCP 会自动探测到。
   如果你想放到别处，就在第 4 步的配置里加
   "env": { "BLOGDISTILLER_REPO_PATH": "<你放上游仓库的绝对路径>" }
4. 把这段配置写进我的客户端（路径无需修改）：
   {
     "mcpServers": {
       "blogdistiller": {
         "command": "uv",
         "args": ["tool", "run", "blogdistiller-mcp"]
       }
     }
   }
5. 跑一条自检命令，把输出原样贴给我：
   uv tool run blogdistiller-mcp doctor --json
   （uv tool run 报错就改用已安装 exe 的绝对路径：
   Windows 默认 %USERPROFILE%\.local\bin\blogdistiller-mcp.exe doctor --json）
   看输出里的 engine.engine_loaded：
   - 必须是 true（false 说明第 3 步没装对，把 engine.engine_error 原文贴给我，照着修）
   - 输出里的 suggested_mcp_config 就是兜底配置：客户端连不上时直接粘它
   只看平台数量不算安装成功——平台清单是静态表，引擎没装也会返回 12 个。
6. 再真实抓一篇验证：
   fetch_article {"url": "https://www.cnblogs.com/"}
   能返回正文才算真的装好。

注意：不要用 --host 0.0.0.0；不要把 Cookie / 口令贴进对话。
```

装好之后直接下达任务即可：

```text
用博萃 MCP 把知乎博主「xxx」的全部文章导出成 Markdown，
先告诉我一共多少篇，我确认后再开始。
```

完整的客户端入口、排错 Prompt 与边界说明见网站「交给 Agent」页（路径 `/agent`）。

### 方式二：手动安装

```bash
# 1) MCP 本体（--reinstall --refresh 确保覆盖旧安装、不吃缓存旧包）
uv tool install --reinstall --refresh --from "https://github.com/yibeigen/blogdistiller-mcp.git" blogdistiller-mcp

# 2) 上游引擎（必须：MCP 只是封装，抓取能力来自这里）
git clone https://github.com/yibeigen/wechat-article-exporter.git ~/.blogdistiller/upstream

# 验证：能打印 help 只说明外壳装好了，真实可用性看下面「自检」
uv tool run blogdistiller-mcp --help

# 可选：优先复用本机 Edge/Chrome；仅当本机两者皆无时才需安装 Chromium
# uv tool run --from blogdistiller-mcp playwright install chromium
```

从源码目录安装（开发用）：

```bash
git clone https://github.com/yibeigen/blogdistiller-mcp.git
cd blogdistiller-mcp
uv sync
uv run blogdistiller-mcp --help
```

**为什么配置里没有路径**：`uv tool run` 按工具名查找已安装的包，不依赖 PATH，
所以 Windows / macOS / Linux 用同一段 `mcp.json`。

**上游引擎**：本 MCP 通过延迟导入复用博萃源码仓库（零代码拷贝）。默认按顺序探测：
`~/.blogdistiller/upstream` → `~/blogdistiller-upstream` / `~/wechat-article-exporter`
等常见目录 → 作者本机历史路径。放到约定位置即可零配置；
要与桌面端共享登录态与缓存时，再加环境变量 `BLOGDISTILLER_REPO_PATH`。

### 安装自检（必做）

一条命令输出全部安装状态（外壳 / uv 可见性 / 引擎 / 兜底配置）：

```bash
uv tool run blogdistiller-mcp doctor          # 人类可读
uv tool run blogdistiller-mcp doctor --json   # 给 Agent 判定；退出码 0=就绪 1=引擎未就绪
```

`uv tool run` 报错（如 "not found in the package registry"）时，改用已安装 exe 的绝对路径：
`%USERPROFILE%\.local\bin\blogdistiller-mcp.exe doctor --json`。

`list_platforms` 返回的平台清单是**静态能力表**，引擎没装也会返回 12 个平台。
判断是否真装好，看返回里的 `environment`：

| 字段 | 期望 | 不达标说明 |
| :--- | :--- | :--- |
| `engine_loaded` | `true` | `false` 表示上游引擎未就绪，照 `engine_error` 修复 |
| `engine_modules` | 约 `10` | `0` 表示未加载任何引擎模块 |
| `repo_path` | 实际上游目录 | 空字符串表示没探测到上游仓库 |
| `engine_error` | `null` | 非空即为具体失败原因 |

最后用真实抓取收尾：`fetch_article {"url": "https://www.cnblogs.com/"}` 返回正文才算通过。

**项目仓库**：<https://github.com/yibeigen/blogdistiller-mcp>
**上游引擎**：<https://github.com/yibeigen/wechat-article-exporter>

## 配置（环境变量）

| 变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `BLOGDISTILLER_REPO_PATH` | 自动探测（优先 `~/.blogdistiller/upstream`） | 博萃源码仓库根目录（含 `backend/app`） |
| `BLOGDISTILLER_DATA_DIR` | `<REPO>/data` 或 `~/.blogdistiller/data` | 缓存库与登录态；与桌面端指向同一目录即可共享 |
| `BLOGDISTILLER_OUTPUT_DIR` | `~/Downloads/BlogDistiller-MCP` | 导出默认落盘目录 |
| `BLOGDISTILLER_ALLOWED_OUTPUT_ROOTS` | 输出目录 + `~/Downloads` | 文件写入白名单（系统路径分隔符分隔） |
| `BLOGDISTILLER_MAX_CONCURRENCY` | `3`（1..8） | 批量抓取并发上限 |
| `BLOGDISTILLER_MAX_EXPORT_JOBS` | `2`（1..4） | 同时运行的导出任务上限 |
| `BLOGDISTILLER_DEFAULT_MAX_CHARS` | `30000` | 单篇默认返回字符数 |
| `BLOGDISTILLER_BATCH_TOTAL_CHAR_BUDGET` | `60000` | 批量响应总字符预算 |
| `BLOGDISTILLER_CATALOG_TTL_SECONDS` | `1800` | 目录缓存 TTL（30 分钟） |
| `BLOGDISTILLER_ALLOW_PRIVATE_NETWORK` | `false` | 仅本地测试时显式开启私网抓取 |
| `BLOGDISTILLER_LOG_LEVEL` | `INFO` | stderr 日志级别 |

## 启动

```bash
# 1. 默认 stdio（供 WorkBuddy / Trae / Qoder / Cherry Studio / Claude / Cursor 等拉起）
blogdistiller-mcp

# 2. 指定上游仓库与共享数据目录（换成你的实际路径）
blogdistiller-mcp --repo-path "<博萃源码目录>" --data-dir "<博萃源码目录>/data"

# 3. Streamable HTTP（供 Dify / FastGPT 接入；默认仅绑定 127.0.0.1:8765）
blogdistiller-mcp --transport streamable-http --host 127.0.0.1 --port 8765
```

> ⚠️ **安全警示**：`--host 0.0.0.0` 会把本地缓存与文件写入能力暴露到网络，CLI 会输出警告；默认严禁监听公网地址。

## 国内 AI 客户端接入（WorkBuddy / Trae / Qoder 等）

所有客户端的 MCP 配置都是同一段 `mcpServers` JSON，只是入口不同：

### 通用配置（复制这段）

```json
{
  "mcpServers": {
    "blogdistiller": {
      "command": "uv",
      "args": ["tool", "run", "blogdistiller-mcp"]
    }
  }
}
```

> 不用改任何路径。`uv tool run` 按工具名查找已安装的包，跨平台通用。若要与博萃桌面端共享登录态与缓存，再加 `"env": { "BLOGDISTILLER_REPO_PATH": "<博萃源码目录>" }`。

### 各客户端配置入口

| 客户端 | 入口 | 说明 |
| :--- | :--- | :--- |
| **WorkBuddy**（腾讯） | 设置 → MCP / 技能管理 | 支持 MCP + Skills；本仓库 `skills/blogdistiller/SKILL.md` 可直接导入为技能（兼容 OpenClaw Skill 生态），MCP + Skill 组合调用成功率更高 |
| **Trae**（字节） | 头像 → 设置 → MCP → 手动添加 | 粘贴上面 JSON；项目级配置放 `.trae/mcp.json`，需在设置中启用项目级 MCP |
| **Qoder**（阿里） | 设置 → MCP 面板 → 添加服务器 | 粘贴 JSON；CLI 用户：`qoder mcp add blogdistiller -- uv tool run blogdistiller-mcp` |
| **Cherry Studio** | 设置 → MCP 服务器 → 添加 | 粘贴 JSON，类型选 stdio |
| **Claude Desktop / Cursor / Windsurf / Cline** | 各自 mcp.json / MCP 设置 | 同一段 JSON 通用 |
| **Claude Code** | 命令行一键注册 | `claude mcp add blogdistiller -- uv tool run blogdistiller-mcp` |

> 提示：MCP 工具调用需处于智能体 / Agent 模式（纯问答模式不会调用工具）。

### Streamable HTTP 客户端（Dify / FastGPT / 自定义 Client）

- Endpoint：`http://127.0.0.1:8765/mcp`

### 连不上 / 报 "not found in the package registry" 怎么办

这个报错的含义是：**执行命令的那个 uv 进程在自己的工具目录里找不到已安装的工具**，
于是退回 PyPI 查询（本包只发布在 GitHub，不在 PyPI）。常见原因是安装和运行发生在
不同 Windows 账户 / 提权上下文（uv 工具目录按用户隔离），或 `UV_TOOL_DIR` 被改过。
**这不是 uv 的设计缺陷**：官方文档明确 "If a tool is already installed, uv tool run
will use the installed version"。

按此顺序处理，不要反复重试同一条命令：

1. 在**报错的同一个终端**跑 `uv --version && uv tool list && uv tool dir`，确认当前上下文能否看见安装；
   `tool list` 里没有就用当前账户重装一次。
2. 跑 `blogdistiller-mcp doctor --json`（用 exe 绝对路径），它直接输出
   `suggested_mcp_config`——**exe 绝对路径配置**，绕开 uv 进程的一切环境差异：
   ```json
   {
     "mcpServers": {
       "blogdistiller": {
         "command": "C:\\Users\\<你的用户名>\\.local\\bin\\blogdistiller-mcp.exe",
         "args": []
       }
     }
   }
   ```
3. 完全退出客户端再重新打开（不是刷新窗口），然后按「安装自检」验收。

### 报 invalid choice: 'doctor' 怎么办（装了旧缓存包）

含义：**uv 命中了同 URL / 同版本的缓存旧包**——版本号没变时 uv 不会重新下载，
装过 0.1.0 早期构建的机器直接 `uv tool install` 会原样复用缓存，出现
「安装成功但没有 doctor」的假象。这不是安装包本身的问题。

```bash
uv tool install --reinstall --refresh --from "https://doc.yibeigen.cn/downloads/blogdistiller_mcp-0.1.5-py3-none-any.whl" blogdistiller-mcp
```

- `--refresh` 强制重新下载并刷新缓存，`--reinstall` 覆盖旧安装；
- 若报 `os error 32`（文件被占用）：客户端正拉着旧进程，先在客户端 MCP 设置里
  暂时禁用 blogdistiller（或完全退出客户端），装完再启用/重开；
- 装完跑 `blogdistiller-mcp doctor` 确认自检可用。

## 12 个核心工具

| 工具 | 用途 |
| :--- | :--- |
| `list_platforms` | 平台能力矩阵与本机环境状态 |
| `fetch_article` | 单篇正文直取（去噪 Markdown + 元数据；分片续读 / 完整落盘） |
| `fetch_articles_batch` | 1~20 篇对话内精读总结（字符预算防爆，不代替导出落盘） |
| `list_author_articles` | 博主/合集目录检索（服务端分页缓存 catalog_id） |
| `export_article_links` | 目录链接清单导出 TXT（支持 catalog_id 或直传 target，零网络/秒级） |
| `start_export_task` | 异步批量下载导出（选项确认硬门禁 + 5 格式/ZIP + 本机进度看板） |
| `get_export_task` | 查询实时进度条、可视化看板链接、自愈诊断与产物真实路径 |
| `control_export_task` | 暂停/恢复/取消/截断导出/中断续跑管理 |
| `check_auth_status` | 检查知乎/微博/微信登录态（严格脱敏） |
| `sync_platform_auth` | 知乎/微博官方扫码登录（推荐，复用系统 Edge/Chrome）/ 注销 |
| `search_cached_articles` | 本地历史文章零网络检索（自动排除占位脏缓存） |
| `activate_software` | 一次性激活批量检索/导出（口令与桌面客户端互通，永久有效） |

**激活说明**：批量检索与导出需一次性激活（防滥用门槛，与桌面客户端同款口令）。
免费获取：微信公众号【艺杯羹】发送「文章」领 4 位口令。**桌面客户端激活过的用户 MCP 自动共享激活状态，零重复验证**；
单篇抓取、批量阅读、缓存检索无需激活。作者/CI 可设 `BLOGDISTILLER_DISABLE_ACTIVATION=1` 关闭门槛。

**Resources**：`blogdistiller://platforms`、`blogdistiller://cache/stats`、`blogdistiller://activation/qrcode`（公众号二维码，激活引导用）
**Prompts**：`research_blogger`（研究博主）、`archive_to_knowledge_base`（归档知识库）

配套最佳实践工作流见 [skills/blogdistiller/SKILL.md](skills/blogdistiller/SKILL.md)。

## 安全设计

- **SSRF 防护**：仅 http/https；拒绝内网/回环/链路本地/云元数据地址（含 DNS 解析校验与超时保护）
- **路径白名单**：所有落盘路径必须在 `BLOGDISTILLER_ALLOWED_OUTPUT_ROOTS` 内，防路径穿越
- **凭据脱敏**：Cookie / `z_c0` / `SUB` / `pass_ticket` 等绝不写入日志或工具返回值
- **stdout 零污染**：stdio 模式下 stdout 仅承载 JSON-RPC；上游 120+ 处 `print()` 全部重定向 stderr
- **死锁化解**：批量导出遇部分失败自动按策略决策，绝不无限等待人工确认

## 测试

```bash
uv run pytest                     # 全量离线测试（194 项）
uv run pytest -m live             # 真实联网冒烟（CSDN/掘金/博客园，需上游引擎）
```

## 许可与署名

本项目采用 **MIT** 协议，允许自由使用、修改、分发与商业集成。

Copyright (c) 2026 艺杯羹 (Yibeigen) · 微信公众号【艺杯羹】
上游引擎 <https://github.com/yibeigen/wechat-article-exporter> 同为本人作品。

> **关于抓取内容**：软件本身是 MIT，但抓取到的文章著作权仍归原平台与原作者。
> 请遵守各平台服务协议、合理控制抓取频率，不要用本工具做侵权分发。