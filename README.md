# 可溯源的研究型 Agent 工作台

输入研究问题后，工作台使用 LangGraph 规划搜索、调用 Tavily、检查知识缺口，并在需要时请用户修改补充查询，最后由 DeepSeek 根据资料生成带来源的报告。用户也可以上传文档，结合本地向量检索开展研究。

项目基于 [Gemini Fullstack LangGraph Quickstart](https://github.com/google-gemini/gemini-fullstack-langgraph-quickstart) 改造。当前主要面向本地学习和开发。

## 主要功能

- 自动生成搜索计划、并行搜索、反思资料是否充分，并在轮数允许时继续检索。
- 实时展示节点更新和逐步生成的报告，研究轨迹包括搜索词、来源数量、知识缺口和结束原因。最终报告附有来源链接。
- 补充搜索前暂停，允许人工修改或删除搜索词；SQLite 检查点支持后端重启后恢复暂停的研究。
- 支持上传 Markdown、文本和可提取文字的 PDF，使用阿里云百炼 `text-embedding-v4` 向量化、FAISS 检索，并提供原文片段链接和 PDF 页码。
- 将文档索引与已完成或等待确认的研究记录保存在本地 SQLite；可切换、新建和删除研究记录。
- 自动为浏览器分配匿名访客身份，后端按身份隔离会话、研究运行、事件与上传文档。

搜索结果、模型回答和引用可能不准确，也可能遇到无法访问的网页。请核对来源是否支持报告中的具体结论。
系统会过滤无效网址、重复结果、空摘要和部分明显推广标题；这不是完整的来源质量评估，也可能误判。

## 本地运行

需要 Python 3.11 或更高版本、Node.js 和 npm。以下命令在 Windows PowerShell 中运行。

1. 在 `backend` 中安装依赖：

   ```powershell
   cd backend
   python -m pip install -e .
   ```

2. 复制 `backend/.env.example` 为 `backend/.env`，填写：

   ```text
   DEEPSEEK_API_KEY=你的密钥
   DEEPSEEK_API_BASE=https://api.deepseek.com
   TAVILY_API_KEY=你的密钥
   DASHSCOPE_API_KEY=你的百炼密钥
   ```

   文档检索需要百炼密钥。密钥仅放在本地环境变量文件中，不要提交到仓库。

3. 在 `backend` 目录启动后端：

   ```powershell
   langgraph dev --no-reload
   ```

4. 打开另一个终端，在 `frontend` 目录安装依赖并启动前端：

   ```powershell
   
   npm run dev
   ```

   访问 Vite 终端显示的地址，通常为 [http://localhost:5173/app/](http://localhost:5173/app/)；默认后端地址为 `http://localhost:2024`。如后端运行在其他地址，可在启动前端前设置 `VITE_API_URL`。

## 使用与数据

在页面输入研究问题并选择研究深度。研究中可以展开轨迹；出现「确认下一轮搜索」时，可调整查询后继续。结果完成后可在顶部选择历史会话并继续提问。

文档支持 UTF-8 的 `.md`、`.txt` 和可复制文字的 PDF，最多 100,000 个字符；PDF 限制 5 MB、100 页，不支持扫描件 OCR。上传时文档文字会发送至阿里云百炼，相关片段会发送给 DeepSeek。

文档片段、页码、向量和会话快照默认保存在 `backend/data/workbench.sqlite3`；图检查点和运行事件分别保存在同目录的 `checkpoints.sqlite3` 与 `runs.sqlite3`。可使用 `WORKBENCH_DATA_DIR` 环境变量指定数据目录。该目录默认已被 Git 忽略。升级前仅保存在内存中的文档需要重新上传。删除研究记录不会删除已上传文档。

研究启动时保存会话，执行中的图状态按节点写入 SQLite。刷新页面或后端重启后，再打开对应会话可读取检查点与事件并继续；执行中的节点如果还没保存检查点，可能需要重新执行，因此可能再次调用模型或搜索服务。等待人工确认的状态可在重启后恢复。旧版本仅由 LangGraph 开发服务内存管理的暂停线程无法自动迁移，已保存的会话记录仍可查看。

工作台也会在当前浏览器标签中暂存最近提交的问题；标签关闭或浏览器存储不可用时不保证保留。使用 `--no-reload` 可避免修改代码时自动重启后端，修改后端代码后需要手动重启服务。本地开发服务不提供多用户隔离，请勿直接暴露到公网。

## 代码导览

循序渐进的代码讲解、验收样例和简历描述参考见 [项目学习与验收](docs/项目学习与验收.md)。

- `backend/src/agent/graph.py`：研究节点、路由和人工确认。
- `backend/src/agent/state.py`：图状态定义。
- `backend/src/agent/rag.py`：文档分段、向量化和检索。
- `backend/src/agent/storage.py`：SQLite 存储。
- `backend/src/agent/runtime.py`：持久化检查点、后台运行和事件记录。
- `frontend/src/lib/useResearchStream.ts`：订阅、重连和还原研究事件。
- `frontend/src/lib/research-trace.ts`：将 LangGraph 节点更新整理为研究轨迹。
- `frontend/src/App.tsx`：连接后端、管理会话及暂停恢复。

### 前后端流式约定

工作台将 LangGraph 内部更新转换为自己的 SSE 事件，每条消息包含 `type`，SSE 的 `id` 是可重放的序号：

| 类型 | 主要字段 | 用途 |
| --- | --- | --- |
| `status` | `status` | 标记运行或重新执行 |
| `node-update` | `node`、`data` | 更新计划、文档检索和反思轨迹 |
| `tool-call-start` | `tool`、`query` | 记录即将执行的搜索 |
| `tool-result` | `tool`、`data` | 记录搜索结果和异常提示 |
| `text-delta` | `text` | 逐段生成报告 |
| `citation` | `source` | 提供最终使用的来源 |
| `interrupt` | `value` | 请求用户确认后续搜索 |
| `done` | `status`、`messages` | 完成或停止运行 |
| `error` | `message` | 显示安全的错误提示 |

接口为 `GET /api/research/runs/{run_id}/events?after={id}`。前端可从指定序号继续读取；临时引用标识在报告完成后才替换为可访问的来源链接。报告的网页内容来自搜索摘要，系统不主动探测每个网站的可用性，也不自动验证来源是否支持某个结论。

运行检查：

```powershell
cd backend
python -m unittest discover -s tests -v
```

```powershell
cd frontend
npm run lint
npm run build
```

## 已知边界

访客身份保存在浏览器的 HttpOnly Cookie 中。不同浏览器访客的数据互相隔离；同一浏览器共享身份，清除 Cookie、换浏览器或 Cookie 到期后不能自动找回记录。已有的旧版无归属数据不会自动向匿名访客开放，原有数据库文件不会因此删除。若 Cookie 被盗用，持有者可以访问相同数据，因此公网使用必须通过可信 HTTPS；反向代理需正确转发协议和 Host，并将后端限制在本机。

默认体验额度为每个访客首次启动研究起 15 分钟内最多发起 3 次新研究；到期后可查看已有结果，已启动的研究仍可确认补充搜索直至结束。全站每日最多启动 15 次研究，每日按 UTC 00:00 重置。单次研究最多 3 轮，每轮最多 5 条查询；每位访客最多上传 3 次文档，全站每日最多上传 30 次。上传计为尝试次数，即使外部向量服务失败也会消耗次数。新研究、继续搜索和上传共用每个 IP 每分钟 8 次的频率限制，查看记录不计入。设置项见 `backend/.env.example`；设置为正整数，修改后需重启后端。

IP 频率限制使用 ASGI 客户端地址。通过 Nginx 反向代理时，后端必须只监听本机，并且代理必须覆盖而不是追加客户端传来的 `X-Forwarded-For`，Uvicorn 只信任本机代理；上线前须通过不同来源地址验证。匿名 Cookie 和 IP 都可能变化或被共享，这些限制不能准确识别每个人，也不构成可靠的账户、费用或防滥用体系。研究次数不等于 API 调用次数或金额，补充搜索、模型重试、文档向量化和恢复中节点重跑也会产生调用；应在供应商后台设置额度和监控。HTTPS 与外层访问控制仍需配置。

这是单进程开发版本：没有用户注册、访问密码、备份管理或生产环境服务。SQLite 检查点不是多进程任务队列；异常中断后未完成节点可能重复执行。不要将含敏感内容的数据目录分享给他人。部署部分尚未完成。

## 许可证

见 [LICENSE](LICENSE)。
npm install
