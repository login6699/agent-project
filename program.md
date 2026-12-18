# Codex 交接提示词：研究型 Agent 工作台实习项目

你是我的编程助手 Codex。请基于以下交接信息继续推进项目，不要重新讨论已确定的技术选型。我的目标是做一个用于 Agent 岗位实习的实战项目，并最终部署、写进简历。

## 1. 项目定位

项目名称：可溯源的研究型 Agent 工作台。

一句话描述：用户输入复杂问题，Agent 自动拆解搜索计划、调用外部工具、迭代检索、反思知识盲区，最终输出带引用来源的结构化研究报告；全程可流式展示、可中断、可人工干预、可回溯运行轨迹。

核心差异化：不是 ChatGPT 套壳，而是体现 Agent 的规划、工具调用、循环反思、状态管理、人类反馈和可观测性。

## 2. 已确定技术栈

- 前端：React + TypeScript + Vite + Tailwind
- Agent 编排：LangGraph
- 后端：FastAPI + SSE/WebSocket 流式输出
- 模型：国内网络环境下使用 DeepSeek，通过 OpenAI 兼容接口调用
- 搜索：Tavily，国内网络友好，有免费额度；备选 open-websearch，无需 API Key，支持 Bing/百度/搜狗等国内引擎
- 向量检索：FAISS 或 Chroma
- 记忆：SQLite 会话记忆，可选向量长期记忆
- 部署：前端 Vercel，后端 Render/Railway + Docker

## 3. 我的背景和约束

- 我学过 LangGraph 和 Gemini，但没有学过 React。
- 我在国内网络环境，不能依赖 Google Search 和 Gemini API。
- 当前阶段不要要求我手写 React。先用 LangGraph Studio 验证后端 Agent 全链路，React 前端暂时当作“显示器”，后续只需读懂事件如何渲染。
- 不要一开始重写 Agent 图逻辑。先跑通脚手架，再逐步替换模型、搜索工具和前端能力。
- API Key 不要硬编码，必须通过环境变量读取。

## 4. 当前采用路线

整体路线分阶段：

- 阶段 0：跑通 `gemini-fullstack-langgraph-quickstart` 脚手架，本地能看到研究型 Agent 工作。
- 阶段 1：锁定前后端流式事件契约，例如 `text-delta`、`tool-call-start`、`tool-result`、`citation`、`done` 等事件类型，前端按 type 分发渲染。
- 阶段 2：替换工具层，把 Google Search 换成 Tavily，并增加 RAG 文档检索工具。
- 阶段 3：增加前端运行轨迹面板和人类干预能力，展示 `plan → search → reflect → refine → synthesize` 节点状态，并允许用户在反思节点改写下一轮查询。
- 阶段 4：部署，前端 Vercel，后端 Render Docker；注意 FastAPI CORS 中间件要作为第一个中间件添加，Origin 精确匹配 Vercel 域名。

当前实际进度：方案已确定，尚未开始改代码。现在优先执行“国内网络改造 + 后端跑通”。

## 5. 当前具体任务：从脚手架开始，替换为 DeepSeek + Tavily，并用 LangGraph Studio 跑通后端

请按以下顺序帮我执行，并在每一步先检查仓库实际结构，不要假设文件路径：

1. 克隆并检查项目：
   `git clone https://github.com/google-gemini/gemini-fullstack-langgraph-quickstart`
   进入 `backend/`，检查 `pyproject.toml`、`.env.example`、`src/agent/` 下的实际文件结构。

2. 配置环境变量：
   在 `backend/.env` 中配置：
   - `DEEPSEEK_API_KEY=...`
   - `TAVILY_API_KEY=...`
   不要把这些 key 写进代码。

3. 替换模型：
   搜索项目中 `ChatGoogleGenerativeAI`、`langchain_google_genai`、Gemini 模型初始化位置。
   改为使用 `ChatOpenAI`：
   ```python
   from langchain_openai import ChatOpenAI
   import os

   llm = ChatOpenAI(
       model="deepseek-chat",  # 或 deepseek-reasoner，视任务复杂度
       api_key=os.getenv("DEEPSEEK_API_KEY"),
       base_url="https://api.deepseek.com/v1",
       temperature=0,
   )