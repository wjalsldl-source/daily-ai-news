# 每日资讯 · Daily AI News（方案 D 自动内容引擎）

一套**零前端维护、全自动每日运行**的 AI 与硬核科技资讯内容引擎，严格聚焦三大高信噪比板块：
1. **AI 大模型与应用**（新模型、工具、Agent、大厂关键进展）
2. **开源与技术前沿**（GitHub 热门项目、开发框架更新、Hugging Face 热门论文通俗解读）
3. **硬件与前沿科技**（芯片算力、消费电子、具身智能/机器人、自动驾驶）

每天早上准点产出 **4 件套标准产物**（天然解耦，后续随时可升级接入 Web/PWA、小程序或桌面软件）：
- **结构化 JSON 早报归档**（`data/daily/YYYY-MM-DD.json`）
- **3～5 分钟双人一问一答科技早茶 MP3 播客**（Edge-TTS 免费合成，免 `ffmpeg` 纯 Python 帧拼接）
- **视网膜级高清早报长图 PNG**（Playwright 渲染，直接保存转发微信群/朋友圈）
- **标准播客 RSS Feed + 静态预览页**（`site/podcast/feed.xml` + `site/index.html`）+ **企业微信推送（同步个人微信）**

---

## 一、快速上手（本地 3 分钟跑通）

### 1. 复制环境变量并填入密钥
```powershell
Copy-Item .env.example .env
```
打开 `.env`，最核心只需要先填 1 行：
- `GEMINI_API_KEY`：前往 [Google AI Studio](https://aistudio.google.com/apikey) 创建（配合你的 **Google AI Pro 会员每月 \$10 Google Cloud 额度**，日常月开销约 \$1～\$3，基本零额外花费）。

> 还没填 `GEMINI_API_KEY` 也能先试跑！程序会自动切换为 **演示模式**，照常实时采集全球信源并生成真实的双人 MP3 播客、高清早报长图和 RSS XML。

### 2. 常用命令
```powershell
# 1) 检查本地配置与环境
.\.venv\Scripts\python.exe -m daily_news check

# 2) 仅测试实时采集与事件级去重效果
.\.venv\Scripts\python.exe -m daily_news test-fetch

# 3) 运行每日早报完整流水线（本地先不推企微）
.\.venv\Scripts\python.exe -m daily_news run --no-push

# 4) 演示模式试跑（不消耗 Gemini API 额度）
.\.venv\Scripts\python.exe -m daily_news run --demo --no-push

# 5) 汇总最近 7 天早报，生成每周深度周报与周末播客
.\.venv\Scripts\python.exe -m daily_news weekly --no-push

# 6) 单独测试企业微信推送（推送最新一期早报 + 长图）
.\.venv\Scripts\python.exe -m daily_news test-push
```

运行完成后，双击打开 `site/index.html` 即可在浏览器里试听今日双人播客、查看高清长图和点击每条原文链接！

---

## 二、如何配置「个人微信 / 企业微信」自动推送

### 方式 1（零门槛推荐）：PushPlus 直推个人微信
无需注册企业、无需备案域名、无需固定公网 IP（GitHub Actions 也能直接推）：
1. 打开 [PushPlus 官网](https://www.pushplus.plus/) 用个人微信扫码登录并关注公众号。
2. 复制你的 `Token` 填入 `.env` 的 `PUSHPLUS_TOKEN`（如推到 GitHub Actions，同步添加 Secret `PUSHPLUS_TOKEN`）。
3. 运行 `.\.venv\Scripts\python.exe -m daily_news test-push`，个人微信立刻收到高颜值 HTML 图文早报卡片！

### 方式 2：企业微信自建应用 / 群机器人
推荐用 **企业微信自建应用**（注：自建应用需在后台配置可信域名/企业可信 IP；如果只是企微群接收，用无需可信 IP 的 `WECOM_WEBHOOK_URL` 更简单）：
1. 登录 [企业微信管理后台](https://work.weixin.qq.com/) → **应用管理 → 自建 → 创建应用**（如命名「AI 科技早报」），记录：
   - **企业 ID** → 填入 `.env` 的 `WECOM_CORP_ID`（在「我的企业」底部查看）
   - **AgentId** → 填入 `WECOM_AGENT_ID`
   - **Secret** → 填入 `WECOM_SECRET`
2. 在企业微信管理后台 → **我的企业 → 微信插件**，用你的**个人微信**扫码关注，并开启“允许成员在微信插件中接收消息”。
3. 在自建应用页面配置**企业可信 IP**（本地运行填本机公网 IP；如果用 Cloud Run / 固定出口或群机器人可按需设置）。
4. 运行 `.\.venv\Scripts\python.exe -m daily_news test-push`，你的个人微信立刻就能收到带可点击原文链接的早报 + 可一键转发朋友圈的高清早报长图！

> 注：因为个人微信「微信插件」不支持展示企微 `markdown` 消息，本引擎已专门为自建应用适配了**带 `<a href>` 超链接的纯文本 + 原生长图消息**，避开了“暂不支持查看”的常见坑；如果你同时配了 `WECOM_WEBHOOK_URL`，也会同步以 Markdown + 图片推送到企业微信群。

---

## 三、如何让手机播客 App 自动订阅你的专属早报

本引擎每天自动更新标准 Apple Podcasts / 小宇宙 兼容的 RSS 文件：`site/podcast/feed.xml`（含 1400×1400 封面 `site/podcast/cover.png`）。

### 推荐托管方式（二选一，均 0 成本）
- **方式 1（最省心）：GitHub Actions + GitHub Pages（全免费）**
  1. 将本项目推送到你的 GitHub 仓库（公开仓库可免费启用 GitHub Pages）。
  2. 在 GitHub 仓库 → **Settings → Pages**，将 Source 选为 **GitHub Actions**。
  3. 在 **Settings → Secrets and variables → Actions** 中添加 Secrets：`GEMINI_API_KEY`（以及可选的 `WECOM_CORP_ID` / `WECOM_AGENT_ID` / `WECOM_SECRET`）。
  4. 已内置 [.github/workflows/daily.yml](.github/workflows/daily.yml) 与 [.github/workflows/weekly.yml](.github/workflows/weekly.yml)（支持 `workflow_dispatch`，推荐配合 Google Cloud Scheduler 每天北京时间 `07:30` 与每周日晚 `20:00` 准点触发，彻底告别 GitHub 内置 cron 排队延迟）。
  5. 你的播客订阅地址就是：
     `https://<你的GitHub用户名>.github.io/<仓库名>/podcast/feed.xml`
- **方式 2：Google Cloud Run Jobs + Cloud Scheduler（吃满每月 \$10 额度）**
  - 项目已内置 [Dockerfile](Dockerfile) 与一键部署脚本 [deploy/cloudrun_setup.ps1](deploy/cloudrun_setup.ps1)，配合 Cloudflare R2（10GB 免费且出站免流量费）即可在 GCP 稳定定时运行。

### 手机端订阅操作（只需设置 1 次）
- **Apple 播客（iOS）**：资料库 → 右上角 `…` → **通过 URL 关注节目** → 粘贴你的 `feed.xml` 地址。
- **小宇宙 / Pocket Casts / AntennaPod**：搜索框直接粘贴 `feed.xml` 地址即可订阅。

---

## 四、目录结构与后续演进

```text
├── config/sources.yaml           # 随时增删中英文 RSS / API 信息源与权重
├── src/daily_news/
│   ├── collectors/               # RSS、Hacker News、Hugging Face Papers、GitHub Trending
│   ├── processing/               # 事件级去重聚类、Gemini Flash/Pro 加工、深度周报
│   ├── media/                    # Edge-TTS 双人播客合成（免 ffmpeg）、Playwright 长图与封面模板
│   └── delivery/                 # 播客 RSS XML、企业微信推送、R2 同步存储
├── data/                         # 每日/每周结构化 JSON 归档（阶段 2 Web/PWA 直接复用）
└── site/                         # 自动产出的播客 RSS、MP3、长图与轻量静态预览页
```
