<div align="center">

<img src="static/auto-chaoxing-logo.svg" alt="Auto Chaoxing 图标" width="92">

# Auto Chaoxing

### 让学习通的签到、提醒、作业和课堂练习，变成一个清爽的本地控制台

在自己的电脑上运行。自动发现课程动态，及时弹窗提醒，读取小测题目，整理 AI 草稿，并把每一步交给你控制。

<p>
  <a href="https://github.com/strawberry-little-bear/auto-chaoxing/stargazers"><img src="https://img.shields.io/github/stars/strawberry-little-bear/auto-chaoxing?style=flat-square&color=f5a524" alt="GitHub stars"></a>
  <a href="https://github.com/strawberry-little-bear/auto-chaoxing/network/members"><img src="https://img.shields.io/github/forks/strawberry-little-bear/auto-chaoxing?style=flat-square&color=6c8cff" alt="GitHub forks"></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776ab?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/FastAPI-local%20server-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI">
</p>

<p>
  <a href="#-windows-一键启动">马上启动</a> ·
  <a href="#-你能用它做什么">功能概览</a> ·
  <a href="#-ai-配置">配置 AI</a> ·
  <a href="#-开发与贡献">参与改进</a>
</p>

</div>

<p align="center">
  <img src="docs/dashboard-preview.svg" alt="Auto Chaoxing 控制台预览" width="920">
</p>

> **适合谁？** 想在自己的电脑上集中管理学习通课程、签到提醒、作业清单和课堂小测的人。账号、日志和草稿都保存在本机，打开浏览器就能看到完整状态。

> **设计思路**：保留学习通红色星标的识别感，加入一条代表自动监控的蓝绿色轨迹，形成 Auto Chaoxing 的专属图标。它是仓库内的品牌变体，不替代学习通官方应用图标。

<p align="center">
  <img src="docs/feature-overview.svg" alt="Auto Chaoxing 自动发现、人工安全确认和本地隐私功能总览" width="920">
</p>

## ✨ 你能用它做什么

| 能力 | 体验 |
| --- | --- |
| **自动发现** | 定时扫描已选课程，发现新签到、作业和课堂练习。 |
| **及时提醒** | 新内容出现时弹窗提醒，不必一直刷新学习通。 |
| **签到辅助** | 识别普通、二维码、位置、签到码和手势签到，按活动类型处理。 |
| **作业整理** | 读取作业题干、选项和题型；新版作业没有标准链接时也会尝试补出详情地址。 |
| **小测整理** | 获取题干、选项和题型，每道题都有独立回答框。 |
| **AI 草稿** | 可接入 OpenAI 兼容接口、CC Switch、本地代理或 Anthropic。 |
| **提交控制** | 小测提交单独开关；可以手动确认，也可以选择自动提交完整草稿。 |
| **本地优先** | FastAPI + SQLite，无需云端部署，界面只监听本机地址。 |

二维码签到优先使用浏览器摄像头实时识别，视频帧只在当前设备内处理，不上传或保存。桌面浏览器需要允许摄像头权限；不能使用摄像头时仍可粘贴二维码内容或选择图片识别。

## 🧑‍💻 更像一个靠谱的学习助理

Auto Chaoxing 按“发现 → 提醒 → 整理 → 确认 → 提交”的顺序工作。每一步都有独立开关：你可以只开提醒，也可以让它自动生成 AI 草稿；需要提交时再单独打开提交权限。这样日常使用不必在“全手动”和“全自动”之间二选一。

- **先提醒再处理**：新签到、作业和小测进入队列后，弹窗告诉你课程、标题和类型。
- **答案按题目整理**：能识别题目的作业和小测会显示逐题回答框，草稿可以直接修改。
- **操作有记录**：扫描、登录、草稿生成、提交和失败原因都会写入本机日志。
- **遇到限流会收敛**：平台提示频繁操作时自动冷却，减少无意义请求。

## 🧭 工作方式

<p align="center">
  <img src="docs/workflow.svg" alt="Auto Chaoxing 工作流程" width="920">
</p>

1. 保存自己的学习通账号，选择需要监控的课程。
2. 启动监控，程序按设定间隔检查课程活动。
3. 新签到、作业或小测出现时，控制台弹窗提醒并记录日志。
4. 打开课堂小测，逐题查看题目，手动填写或生成 AI 草稿。
5. 根据偏好保存草稿、手动确认提交，或开启自动提交。

## 🚀 Windows 一键启动

<p align="center">
  <img src="docs/startup-flow.svg" alt="start.bat 自动检测 Python、安装环境、检查依赖并启动服务" width="920">
</p>

不需要提前配置 Python。直接双击仓库里的 [`start.bat`](start.bat) 即可。脚本会自动准备运行环境，然后启动本地控制台。

### `start.bat` 会自动做什么

| 步骤 | 自动处理 |
| --- | --- |
| **检测 Python** | 依次检查 `py -3`、`python` 和常见本地安装路径，要求 Python 3.10 或更高版本。 |
| **安装 Python** | 没有兼容版本时，优先使用 Windows 自带的 `winget` 安装 Python 3.12。 |
| **备用安装** | `winget` 不可用或安装失败时，从 Python 官网下载 3.12.10 并静默安装，同时配置 PATH 和启动器。 |
| **创建环境** | 自动创建 `.venv`；已有环境版本过旧时自动清理并重建。 |
| **检查依赖** | 验证 FastAPI、HTTP 客户端、数据库、AI 和 WebSocket 等模块；缺失时自动运行 `pip install -r requirements.txt`。 |
| **启动服务** | 打开 `http://127.0.0.1:8765` 并启动本地 FastAPI 服务。 |

首次运行可能需要几分钟，并需要联网下载 Python 和项目依赖。如果 Windows 弹出安装或权限确认，请允许继续。启动期间不要关闭命令提示符窗口，关闭窗口会停止服务。

### 首次运行的前提

- Windows 10 或 Windows 11。
- Microsoft Edge，用于打开固定尺寸的签到验证窗口。
- 第一次安装 Python 或依赖时需要网络连接。
- 如果系统提示 Python 安装失败，可按窗口中的提示手动安装 Python 3.12，并勾选 **Add python.exe to PATH**，然后重新双击 `start.bat`。

### 手动启动

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run.py
```

然后打开：<http://127.0.0.1:8765>

macOS / Linux 将 `.venv\Scripts\python.exe` 换成 `.venv/bin/python`，将 `py -3` 换成 `python3`。

### 第一次使用

1. 点击 **连接学习通**，保存账号并登录。
2. 进入 **我的课程**，同步课程，只打开需要监控的课程。
3. 进入 **偏好设置**，确认扫描间隔和位置信息。
4. 点击 **启动自动监控**。

## 🖥️ 控制台页面

- **总览**：账号、监控状态、待处理数量和最近日志一屏查看。
- **签到记录**：查看活动类型、课程、结果和重试入口。
- **作业管理**：集中查看作业、截止时间、题目详情和本机草稿；能识别题目时按题目逐项填写。
- **课堂练习**：读取小测题目，按题型显示独立答案框。
- **偏好设置**：控制自动签到、AI 草稿、提交权限和自动化程度。
- **运行日志**：定位登录失败、接口限流和平台返回的错误。

## 🤖 AI 配置

AI 功能默认关闭。打开后，程序会把题目内容发送给你选择的服务商，并把生成结果保存为本机草稿。

### OpenAI 兼容接口

适合 CC Switch、本地模型代理以及其他兼容 `/chat/completions` 的服务：

| 设置 | 示例 |
| --- | --- |
| AI 服务商 | `OpenAI 兼容接口（CC Switch / 本地代理）` |
| AI Base URL | `http://127.0.0.1:8317/v1` |
| AI 模型 | `qwen4-35b-a3b`、`gpt-4o-mini` 等 |
| AI API Key | 本地代理没有 Key 时可以留空 |

### Anthropic

在设置页选择 `Anthropic`，填写对应 API Key 和模型即可。也可以使用环境变量：

```powershell
$env:OPENAI_API_KEY = "你的 OpenAI 兼容接口 Key"
$env:ANTHROPIC_API_KEY = "你的 Anthropic Key"
```

设置页填写的 Key 优先于环境变量。

## ⚙️ 自动化开关

所有自动化都可以单独控制，适合先观察、再逐步开启：

设置页还提供两个预设：**推荐模式**会自动汇总内容并生成草稿，但保留签到确认和提交确认；**省心模式**会打开已实现的自动处理和小测自动提交。预设只会填充开关，保存前仍可以逐项调整。

| 开关 | 默认 | 作用 |
| --- | --- | --- |
| 自动签到 | 开启 | 发现可直接处理的签到后自动提交。 |
| 签到前需要我确认 | 关闭 | 开启后，发现签到只提醒，不直接提交。 |
| 自动汇总作业 | 开启 | 扫描并保存作业清单。 |
| 自动汇总课堂练习 | 开启 | 扫描并保存小测、随堂练习。 |
| 自动整理答案草稿 | 关闭 | 使用已配置的 AI 自动生成本机草稿。 |
| 允许提交小测到学习通 | 关闭 | 打开小测详情页的提交按钮。手动提交前会再次确认。 |
| 自动提交 AI 草稿 | 关闭 | 需要同时打开上一个提交开关；只提交题目完整且答案齐全的草稿。 |

> 建议第一次使用时先打开“签到前需要我确认”和“自动整理答案草稿”，确认日志和题目内容正常后，再决定是否开启自动提交。

## 📝 小测题型

小测详情会读取题干、选项和题型，当前页面支持：

- 单选题：输入选项字母，例如 `C`
- 多选题：输入选项字母组合，例如 `ABC`
- 判断题：输入 `正确` 或 `错误`
- 填空题：输入答案；多空可用 `|` 分隔
- 简答、名词解释、论述、计算和口语题：使用多行回答框

保存草稿后，可以在小测详情中逐题修改。开启提交功能后，程序会重新读取学习通完整题目结构，再按平台的答题格式提交。

## 🔐 隐私与安全

- 账号密码使用本机密钥加密，保存于 `data/credentials.enc`。
- 数据库、加密凭据、日志和答案草稿都留在本机的 `data/` 目录。
- 服务默认只监听 `127.0.0.1`，不会主动暴露到局域网。
- 二维码图片在浏览器本地解码，不上传图片文件。
- AI 题目内容只会发送到你主动配置的 AI 服务商。
- `data/` 已加入 `.gitignore`，请不要把它分享或提交到仓库。

## ⏱️ 平台限流

学习通可能返回“请勿频繁操作”。程序收到后会自动进入 15 分钟冷却期，期间减少请求并在运行日志中记录原因。若频繁触发，请把扫描间隔调大到 60 秒或更长。

## 🧩 签到类型

| 类型 | 支持方式 |
| --- | --- |
| 普通签到 | 自动处理 |
| 二维码签到 | 识别二维码图片、二维码链接或 `enc` 参数 |
| 位置签到 | 使用活动定位信息或设置页中的经纬度和地址 |
| 签到码签到 | 在控制台填写老师公布的签到码 |
| 手势签到 | 在控制台确认后处理，避免后台误触发验证 |
| 人脸签到 | 使用账号已采集的人脸照片自动换取凭据（无需摄像头） |

<p align="center">
  <img src="docs/sign-verification.svg" alt="滑块和位置签到进入固定 Edge 窗口，人脸签到自动完成" width="920">
</p>

“二维码＋位置”“签到码＋位置”“手势＋位置”会在对应流程中附加位置参数。

检测到滑块或安全校验时，程序会打开固定尺寸的独立 Edge 窗口，自动带入设置页保存的地址和经纬度，再由本人完成滑块。

### 人脸签到工作原理

人脸签到不需要打开摄像头。实现参考了开源项目 ChaoxingSignFaker 的思路：

1. 程序以学习通 App 的身份（App User-Agent + RSA 加密的设备信息）在 `sso` 换取 `clientId`；
2. 用内置公钥解出设备签名密钥 `cxcid` 和 `sc`；
3. 拿账号里已存的人脸照片 ID（`currentFaceId`，来自 `collectionfilephotoEnc` 接口）调用 `check-face-result`，提交 `LiveDetectionStatus=1`（活体检测通过）、`collectStatus=1`（采集完成）和设备签名 `signToken`（cxcid + sc + MD5），换回 `faceEnc`；
4. 把 `currentFaceId`、`faceEnc`、`faceCode` 一起带进签到请求提交。

前提：账号此前在学习通 App 里完成过一次人脸采集（老师发起人脸签到并用手机通过一次即可，之后基线照片会保存在账号中）。若从未采集过，接口会返回“账号中还没有采集人脸照片”，需要先用手机完成一次。

## 📁 项目结构

```text
auto-chaoxing/
├── app/
│   ├── main.py          FastAPI 接口与页面入口
│   ├── service.py       扫描调度、签到策略、业务编排
│   ├── chaoxing.py      学习通接口适配与题目提交
│   ├── face.py          学习通 App 设备签名与人脸签到凭据
│   ├── answer_assist.py 可配置 AI 答案草稿
│   ├── database.py      SQLite 存储与设置
│   ├── mobile_window.py 固定尺寸签到窗口与位置注入
│   ├── vault.py         本地凭据加密
│   └── schemas.py       请求数据校验
├── static/              控制台页面
├── docs/                README 预览图
├── tests/               测试代码
├── run.py               启动入口
├── start.bat            Windows 一键启动
└── requirements.txt     Python 依赖
```

## 🛠️ 开发与贡献

修改 `app/` 后重启服务，修改 `static/` 后刷新浏览器即可看到效果。

```powershell
git clone https://github.com/strawberry-little-bear/auto-chaoxing.git
cd auto-chaoxing
```

欢迎提交 Issue 或 Pull Request。请不要在 Issue、截图或提交记录中放入真实账号、密码、Cookie、API Key 或 `data/` 目录内容。

## ⚠️ 使用说明

本项目只建议用于你自己的账号和课程，并请遵守学校与学习通平台规则。平台接口、验证码和课程配置可能变化，自动化结果可能受平台策略影响。使用前请确认自己理解自动签到、AI 草稿和小测提交的影响。

## 📄 许可

当前仓库未附带开源许可证，内容默认保留所有权利。如需转载或复用，请先联系作者。
