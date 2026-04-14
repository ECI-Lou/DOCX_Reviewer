# AI Reviewer Portal

<div align="center">
  <h3 align="center">面向 DOCX 翻译审校的 AI 门户，输出可在 Microsoft Word 中逐条确认的修订文档</h3>
  <p align="center">
    上传 source 和 target Word 文档，调用你指定的 LLM provider 进行翻译审校，并下载带有 Word 原生修订痕迹的 revised target DOCX。
    <br />
    <br />
    <a href="./README.md"><strong>English</strong></a>
    ·
    <a href="./README.zh-CN.md"><strong>简体中文</strong></a>
  </p>
</div>

## 目录

- [关于项目](#关于项目)
- [技术栈](#技术栈)
- [快速开始](#快速开始)
- [使用方式](#使用方式)
- [API 概览](#api-概览)
- [架构说明](#架构说明)
- [常见问题](#常见问题)
- [后续规划](#后续规划)
- [参与贡献](#参与贡献)
- [许可证](#许可证)
- [致谢](#致谢)

## 关于项目

AI Reviewer Portal 是一个本地运行的翻译审校 Web 应用。它接收 source `.docx` 和 target `.docx`，将审校提示词发送给指定模型，然后生成一个 revised target `.docx`，其中保留了 Microsoft Word 可识别的原生修订痕迹。

这个项目的核心目标是支持人机协同审校流程：

- AI 根据 source 对 target 做翻译审校
- 后端把修改结果直接写回 target DOCX
- 用户在 Microsoft Word 中打开结果文件
- 用户可以逐条 accept 或 reject 每一处修订

当前已实现的重点能力：

- 支持多种 provider：Local、Gemini、OpenRouter、DeepSeek
- 支持自定义 `Role Prompt` 和 `Format Prompt`
- 浏览器端自动记忆 provider 配置和提示词
- 支持按设备选择是否保存 API key
- 异步任务执行，前端显示进度、token、耗时、取消状态和最近任务
- 页面刷新后可恢复当前进行中的任务状态
- 生成 Word 原生插入/删除修订
- 混合 diff 粒度，让修订痕迹更易读
- 内置最小对齐策略，改善简单的段落拆分场景

<p align="right">(<a href="#ai-reviewer-portal">返回顶部</a>)</p>

## 技术栈

- Python
- FastAPI
- Uvicorn
- Requests
- Tailwind CSS
- 直接操作 DOCX / OpenXML

<p align="right">(<a href="#ai-reviewer-portal">返回顶部</a>)</p>

## 快速开始

### 环境要求

- 建议使用 Python 3.10+
- 当前本地运行流程更推荐 Windows 环境
- 最终审阅建议使用 Microsoft Word

### 安装

1. 克隆仓库
2. 安装依赖：

```bash
python -m pip install -r requirements.txt
```

3. 在项目根目录启动后端：

```bash
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

4. 浏览器打开：

- [http://127.0.0.1:8000](http://127.0.0.1:8000)

说明：

- 在 Windows 下，手工测试时通常不带 `--reload` 会更稳定。
- 如果你切换了 git branch，建议重启后端，确保当前运行的是对应分支的代码。
- 如果要给局域网其他同事访问，请绑定 `0.0.0.0` 并放通对应端口，例如：

```bash
python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

<p align="right">(<a href="#ai-reviewer-portal">返回顶部</a>)</p>

## 使用方式

1. 在左侧选择 provider
2. 配置 model、base URL 和 API key
3. 按需修改 `Role Prompt` 和 `Format Prompt`
4. 浏览器会自动恢复上一次保存的非敏感配置；只有勾选 `Remember API keys on this device` 时才会保存 API key
5. 上传 source 和 target `.docx`
6. 点击 `Start Review`
7. 在页面中查看：
   - progress
   - token usage
   - elapsed time
   - cancellation state
   - recent tasks
8. 如有需要，可点击 `Cancel Review`。取消是协作式的，会在当前 provider 请求完成后生效
9. 如果任务执行中刷新页面，前端会恢复该任务并继续轮询状态
10. 下载 revised target document
11. 在 Microsoft Word 中逐条确认修订

Provider 说明：

- Local / Ollama：通常使用 `http://localhost:11434/api/generate`
- Local / Jan：通常填写 Jan 的 base URL，例如 `http://127.0.0.1:1927`
- `Test Jan Connection` 只会在 `Local Model` + `Jan API Server` 组合下显示
- DeepSeek：推荐使用类似 `https://api.deepseek.com/v1` 的 base URL
- OpenRouter：支持 `Auto Best` 或自定义 model ID

审校行为说明：

- 当前主流程仍然是逐段审校
- 在调用 LLM 前会先做一层最小对齐
- 当前对齐重点支持 `1:1` 和 `1:2`
- 最终修订痕迹是相对于 target 文档生成的，不会直接修改 source

<p align="right">(<a href="#ai-reviewer-portal">返回顶部</a>)</p>

## API 概览

### `GET /`

返回前端门户页面。

### `GET /api/health`

返回基础健康检查：

```json
{
  "status": "ok"
}
```

### `POST /api/review`

创建异步审校任务。

表单字段包括：

- `source_file`
- `target_file`
- `provider`
- `model_id`
- `api_url`
- `api_key`
- `local_mode`
- `openrouter_mode`
- `role_prompt`
- `format_prompt`

### `GET /api/review/{job_id}`

返回任务状态、进度、token、耗时、取消状态、结果元数据，以及失败时的错误信息。

### `POST /api/review/{job_id}/cancel`

请求取消一个进行中的审校任务。取消采用协作式处理：后端会等待当前正在执行的 provider 调用结束后再停止任务。

### `GET /api/history`

返回前端最近任务列表所需的内存态任务记录。

### `GET /api/download/{job_id}`

在任务完成后下载 revised target DOCX。

### `POST /api/debug/jan`

用于诊断 Jan 连接问题，返回：

- chat endpoint 测试结果
- models endpoint 测试结果
- 状态码和响应摘要
- 诊断建议

<p align="right">(<a href="#ai-reviewer-portal">返回顶部</a>)</p>

## 架构说明

主要文件：

- [`Portal.html`](./Portal.html)：单页前端 UI
- [`backend/main.py`](./backend/main.py)：FastAPI 路由和任务生命周期
- [`backend/providers.py`](./backend/providers.py)：provider 适配层和 Jan 调试逻辑
- [`backend/docx_review.py`](./backend/docx_review.py)：DOCX 解析、对齐、审校编排和修订写入

主处理流程：

1. 将上传文件保存到 `runs/<job_id>/`
2. 从 source 和 target DOCX 中提取段落
3. 构建最小 source-target 段落映射
4. 调用指定 provider 执行审校
5. 收集 revised target 段落文本
6. 对比原始 target 和 revised target
7. 将 `<w:ins>` 与 `<w:del>` 写入 DOCX
8. 输出可下载的 revised 文件

实现细节：

- 输出文件名格式为 `<target_stem>_<YYYYMMDDHHMMSS>.docx`
- 历史记录当前只保存在内存中，重启后端会丢失
- 生成文件会保留在 `runs/` 目录下
- diff 采用混合粒度，尽量提升 Word 中修订显示的可读性
- 前端配置和提示词保存在 `localStorage`
- 页面刷新后的进行中任务恢复使用 `sessionStorage`
- 取消采用协作式而不是强制中断，以降低 provider/session 状态损坏风险

<p align="right">(<a href="#ai-reviewer-portal">返回顶部</a>)</p>

## 常见问题

### Jan 返回 502

通常表示 Jan 收到了请求，但它转发到内部模型服务时失败了。

优先检查：

- Jan URL 是否填写为服务根地址，例如 `http://127.0.0.1:1927`
- `GET /models` 能通，不代表 `POST /chat/completions` 一定能通；Jan 的内部 model session 仍可能异常
- portal 内置的 `Test Jan Connection` 会区分 host header、鉴权、endpoint 路径和 Jan 内部 502 等问题
- 是否使用了 portal 内置的 `Test Jan Connection`

### Jan 返回 `Invalid host header`

这通常是 Jan 的 `Trusted Hosts` 配置问题，不是 API key 问题。

检查：

- 把客户端实际访问时使用的 LAN IP 或主机名，例如 `192.168.17.188`，加入 Jan 的 `Trusted Hosts`
- 修改后重启 Jan API Server

### DeepSeek 或其他 OpenAI-compatible provider 调用失败

检查：

- API key 是否正确
- model ID 是否正确
- base URL 是否写成了错误的 chat endpoint 路径
- provider 期望的是根地址还是 `/v1`

### 浏览器无法访问 `127.0.0.1:8000`

检查：

- 后端是否在运行
- 是否有残留 `python` 进程占用了端口
- 切换 branch 后是否已经重启服务

### 局域网其他设备无法访问 portal

检查：

- Uvicorn 是否绑定到了 `0.0.0.0` 或实际 LAN IP，而不是 `127.0.0.1`
- Windows 防火墙是否放通了对应端口
- 客户端访问时是否使用了本机 LAN IP，而不是 `127.0.0.1`

<p align="right">(<a href="#ai-reviewer-portal">返回顶部</a>)</p>

## 后续规划

- 扩展对齐能力，例如 `2:1` 或更大块级映射
- 提升对表格、页眉页脚、固定模板段落等内容的处理能力
- 持久化任务历史
- 对多段审校单元增加更强的输出约束
- 增加认证和多用户支持

<p align="right">(<a href="#ai-reviewer-portal">返回顶部</a>)</p>

## 参与贡献

如果你的改动能提升审校质量、provider 兼容性、DOCX 保真度或开发体验，欢迎提交贡献。

建议流程：

1. Fork 项目
2. 新建功能分支
3. 开发并验证改动
4. 提交一个目标明确的 Pull Request

<p align="right">(<a href="#ai-reviewer-portal">返回顶部</a>)</p>

## 许可证

当前仓库还没有包含许可证文件。如果你准备公开发布或对外分发，建议先补充 license。

<p align="right">(<a href="#ai-reviewer-portal">返回顶部</a>)</p>

## 致谢

- [Best README Template](https://github.com/othneildrew/Best-README-Template)
- Microsoft Word OpenXML 修订模型
- Ollama
- Jan
- Google Gemini
- OpenRouter
- DeepSeek

<p align="right">(<a href="#ai-reviewer-portal">返回顶部</a>)</p>
