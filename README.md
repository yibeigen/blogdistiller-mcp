# BlogDistiller · 博萃 MCP

> **让 AI 帮你抓取、整理并导出全网博文**：支持微信公众号、知乎、微博、新浪博客、简书、搜狐号、百家号、CSDN、51CTO、掘金、博客园及常见网页。去广告去水印，可导出 Markdown、PDF、Word、离线单页 HTML 或 ZIP 归档，数据与登录态全部保存在本地电脑。

- **官网文档**：<https://doc.yibeigen.cn>（一键装机提示词 / 工具手册 / 安装包下载）
- **上游引擎**：[wechat-article-exporter](https://github.com/yibeigen/wechat-article-exporter)（博萃桌面端核心，同为本人作品）
- **作者 / 公众号**：艺杯羹 (Yibeigen) · 协议：MIT · 环境要求：Python `>=3.10`

---

## 能做什么

- **读单篇**：发一篇文章链接给 AI，直接返回干净正文，让 AI 帮你总结、翻译或写笔记。
- **导链接清单**：一键把某位博主或公众号合集的全部文章标题与链接保存为 TXT。
- **批量备份博主**：批量导出为 Markdown、PDF、Word、离线 HTML 或按专栏打包的 ZIP。
- **本地知识库与语料检索**：支持无图纯文本模式，去引流广告，本地缓存随时零网络检索。

---

## 支持平台

| 平台 | 单篇抓取 | 博主 / 合集目录 | 登录说明 |
| :--- | :---: | :---: | :--- |
| 微信公众号 | 支持 | 支持（公开合集） | 单篇与公开合集免登录 |
| 知乎 | 支持（文章/回答/想法） | 支持 | 抓全量目录建议扫码登录 |
| 微博 | 支持（自动补齐长文） | 支持 | 全量与长文需扫码登录 |
| 新浪博客 | 支持 | 支持 | 免登录 |
| 简书 | 支持 | 支持 | 免登录 |
| 搜狐号 | 支持 | 支持 | 免登录 |
| 百家号 | 支持 | 支持 | 免登录 |
| CSDN | 支持 | 支持 | 免登录 |
| 51CTO | 支持 | 支持 | 免登录 |
| 掘金 | 支持 | 支持 | 免登录 |
| 博客园 | 支持 | 支持 | 免登录 |
| 通用网页 | 支持（兜底解析） | — | 免登录 |

---

## 怎么用（3 步）

1. **接进你的 AI 客户端**：支持 WorkBuddy、Trae、Qoder、Cherry Studio、Claude、Cursor 等全部 MCP 客户端（切换到 Agent / 智能体模式使用）。
2. **直接发需求给 AI**：
   - 读单篇：`帮我抓取并总结这篇文章：<文章链接>`
   - 只导链接：`把这位博主的文章链接导出成 TXT：<主页链接>`
   - 批量下载：`帮我批量下载这个博主的全部文章：<主页链接>`
   - 若需要知乎/微博完整目录权限，AI 会自动拉起本机扫码登录（优先复用你电脑上的 Edge/Chrome）；开始批量下载前，AI 会先让你确认 **导出格式**、**配图方式** 和 **保存目录**（上次选择排在最前，默认当前工作区文件夹）。
3. **在进度页查看结果**：启动批量任务后，浏览器会自动打开本机实时进度页（仅监听 `127.0.0.1` 随机端口），可随时暂停、恢复、截断导出或一键打开保存目录。

---

## 安装与配置

### 方式一：交给 AI 自动装好（推荐）

把下面整段话发给你的 AI 客户端，**不用手动创建目录或改路径**：

```text
请帮我在本机装好「博萃 BlogDistiller」MCP，并接进你所在的客户端（不要问我装到哪个目录）：

1. 检查环境：确认 Python 3.10+ 和 uv（uv --version）。缺少则按官网方式装好 uv 或 `uv python install 3.12`。
2. 安装 MCP 本体：
   uv tool install --reinstall --refresh --from "https://doc.yibeigen.cn/downloads/blogdistiller_mcp-0.1.5-py3-none-any.whl" blogdistiller-mcp
   （若提示文件被占用，先在客户端里暂时关闭 blogdistiller 再重跑；也可改用 GitHub 源码地址）
3. 下载上游抓取引擎（必须，否则无法抓文章）：
   git clone https://github.com/yibeigen/wechat-article-exporter.git ~/.blogdistiller/upstream
4. 把下面配置写入客户端 MCP 设置：
   {
     "mcpServers": {
       "blogdistiller": {
         "command": "uv",
         "args": ["tool", "run", "blogdistiller-mcp"]
       }
     }
   }
5. 运行 `uv tool run blogdistiller-mcp doctor --json` 自检，确认 `engine_loaded` 为 `true`，再调 `fetch_article({"url": "https://www.cnblogs.com/"})` 验证能返回正文，最后告诉我结果。
```

### 方式二：自己命令行安装

```bash
# 1. 安装 MCP 本体（带 --reinstall --refresh 避免命中旧缓存）
uv tool install --reinstall --refresh --from "https://doc.yibeigen.cn/downloads/blogdistiller_mcp-0.1.5-py3-none-any.whl" blogdistiller-mcp

# 2. 克隆上游抓取引擎到默认目录
git clone https://github.com/yibeigen/wechat-article-exporter.git ~/.blogdistiller/upstream

# 3. 环境自检（确认引擎已就绪）
uv tool run blogdistiller-mcp doctor
```

然后把通用配置写进你的客户端 MCP 设置即可（跨平台通用，无需改路径）：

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

| 客户端 | 配置入口 |
| :--- | :--- |
| **WorkBuddy** | 设置 -> MCP / 技能管理（本仓库 `skills/blogdistiller/SKILL.md` 可一并导入） |
| **Trae** | 头像 -> 设置 -> MCP -> 手动添加（或项目根目录 `.trae/mcp.json`） |
| **Qoder** | 设置 -> MCP 面板 -> 添加服务器 |
| **Cherry Studio / Cursor / Claude** | 各自 MCP 设置 -> 粘贴上方 JSON（类型选 `stdio`） |
| **Dify / FastGPT（HTTP）** | 先运行 `blogdistiller-mcp --transport streamable-http`，接入 `http://127.0.0.1:8765/mcp` |

<details>
<summary>安装常见报错处理与常用环境变量（点击展开）</summary>

1. **客户端连不上 / 报 `not found in the package registry`**：不同终端或账户的 `uv` 工具目录可能不一致。运行 `blogdistiller-mcp doctor --json`（或在 Windows 直接执行 `%USERPROFILE%\.local\bin\blogdistiller-mcp.exe doctor --json`），把输出里 `suggested_mcp_config` 的绝对路径配置粘进客户端，完全退出客户端后重开即可。
2. **报 `invalid choice: 'doctor'` 或功能仍是旧版**：安装时必须带 `--reinstall --refresh`；若 Windows 提示 `os error 32` 文件被占用，先在客户端设置里禁用 `blogdistiller` 再装。
3. **常用环境变量**（如需在 `mcpServers.blogdistiller.env` 中自定义）：
   - `BLOGDISTILLER_REPO_PATH`：上游仓库路径（默认自动探测 `~/.blogdistiller/upstream`）
   - `BLOGDISTILLER_DATA_DIR`：缓存与登录态目录（指向博萃桌面端 `data` 目录即可与桌面端共享数据）
   - `BLOGDISTILLER_OUTPUT_DIR`：默认导出目录（默认 `~/Downloads/BlogDistiller-MCP`，或由每次确认时选择的目录决定）
   - `BLOGDISTILLER_MAX_CONCURRENCY`：批量抓取并发数（默认 `3`，范围 `1..8`）

</details>

---

## 免费激活与作者公众号

- **免费额度**：单篇抓取、对话内阅读、本地缓存检索 **无需激活**。
- **批量激活**：检索博主目录与批量导出需一次性免费激活（**与博萃桌面端共享，桌面端激活过这里自动免输**）。
- 微信扫码或搜索关注下方公众号 **【艺杯羹】**，回复「**文章**」领取 4 位激活口令，对 AI 说「帮我激活博萃 MCP，口令是 xxxx」即可永久使用。

<p align="left">
  <img src="src/blogdistiller_mcp/assets/wechat_qr.png" width="420" alt="微信搜一搜公众号：艺杯羹" />
</p>

---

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

---

## 安全与版权说明

- **本地安全**：拒绝内网/回环 SSRF、严格校验落盘目录、Cookie 等凭据全链路脱敏、进度网页仅绑定本机随机端口与一次性 Token。
- **开发测试**：离线测试 `uv run pytest`（194 项）；联网冒烟测试 `uv run pytest -m live`；配套 Agent 技能规范见 [skills/blogdistiller/SKILL.md](skills/blogdistiller/SKILL.md)。
- **版权说明**：本软件采用 MIT 协议开源；抓取的文章版权归原平台与原作者所有，请遵守相关服务协议并仅用于个人备份与学习研究。
