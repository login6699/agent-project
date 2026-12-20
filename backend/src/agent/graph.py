import os
import ipaddress
import re
from pathlib import Path
from typing import TypeVar
from urllib.parse import urlsplit

from dotenv import load_dotenv
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph
from langgraph.types import Overwrite, Send, interrupt
from pydantic import BaseModel, ValidationError
from tavily import TavilyClient

from agent.configuration import Configuration
from agent.prompts import (
    answer_instructions,
    get_current_date,
    query_writer_instructions,
    reflection_instructions,
)
from agent.state import (
    OverallState,
    QueryGenerationState,
    ReflectionState,
    ResearchDecision,
    Source,
    WebResearchUpdate,
    WebSearchState,
)
from agent.tools_and_schemas import Reflection, SearchQueryList
from agent.utils import get_research_topic
from agent.rag import get_document, search_document

load_dotenv(Path(__file__).resolve().parents[2] / ".env")


StructuredResult = TypeVar("StructuredResult", bound=BaseModel)

_SPAM_TITLE = re.compile(r"(?:\bbb\s*电子|博彩|真人视讯|线上赌场|casino|sportsbook|betting\s+site)", re.IGNORECASE)

def create_research_model(model: str, *, temperature: float) -> ChatOpenAI:
    """根据后端环境配置创建 DeepSeek 客户端。"""
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        raise ValueError("请在后端配置 DEEPSEEK_API_KEY 后重试。")
    return ChatOpenAI(
        model=model,
        temperature=temperature,
        max_retries=2,
        timeout=60,
        api_key=api_key,
        base_url=os.getenv("DEEPSEEK_API_BASE") or "https://api.deepseek.com/v1",
    )


def invoke_structured(
    llm: ChatOpenAI, schema: type[StructuredResult], prompt: str
) -> StructuredResult | None:
    """返回通过校验的模型结果，供节点处理空响应或解析失败。"""
    structured_llm = llm.with_structured_output(schema, method="function_calling")
    try:
        result = structured_llm.invoke(prompt)
    except (OutputParserException, ValidationError):
        return None
    return result if isinstance(result, schema) else None


def select_model(preferred: str | None, default: str = "deepseek-chat") -> str:
    """兼容旧会话中保存的 Gemini 模型名。"""
    for name in (preferred, default):
        if name and not name.lower().startswith("gemini-"):
            return name
    return "deepseek-chat"


def reset_research(state: OverallState) -> dict[str, object]:
    """开启新的研究，清除上一次的资料和轮数。"""
    return {
        "planned_queries": [],
        "search_query": Overwrite(value=[]),
        "web_research_result": Overwrite(value=[]),
        "sources_gathered": Overwrite(value=[]),
        "sources_used": [],
        "search_errors": Overwrite(value=[]),
        "research_loop_count": 0,
        "is_sufficient": False,
        "knowledge_gap": "",
        "follow_up_queries": [],
        "number_of_ran_queries": 0,
        "research_decision": "continue_search",
    }


def retrieve_document(state: OverallState) -> dict[str, object]:
    """检索用户选择的文档，并将原文片段纳入研究资料。"""
    document_id = state.get("document_id")
    if not document_id:
        return {}
    last_user_message = next(
        (message for message in reversed(state["messages"]) if isinstance(message, HumanMessage)),
        None,
    )
    query = last_user_message.text.strip() if last_user_message is not None else ""
    if not query:
        raise ValueError("请先输入研究问题。")
    matches = search_document(document_id, query)
    document = get_document(document_id)
    sources: list[Source] = []
    excerpts = []
    for chunk_id, content in matches:
        page = document.pages[chunk_id]
        label = f"上传文档 · 第 {page} 页 · 片段 {chunk_id + 1}" if page else f"上传文档 · 片段 {chunk_id + 1}"
        short_url = f"https://vertexaisearch.cloud.google.com/id/doc-{chunk_id}"
        sources.append({
            "label": label,
            "short_url": short_url,
            "value": f"/api/documents/{document_id}/chunks/{chunk_id}",
        })
        excerpts.append(f"{content}\n[{label}]({short_url})")
    return {"sources_gathered": sources, "web_research_result": ["\n\n".join(excerpts)]}


# 图节点
def generate_query(state: OverallState, config: RunnableConfig) -> QueryGenerationState:
    """根据用户问题生成搜索计划。"""
    configurable = Configuration.from_runnable_config(config)
    number_of_queries = state.get("initial_search_query_count")
    if number_of_queries is None:
        number_of_queries = configurable.number_of_initial_queries
    number_of_queries = max(1, number_of_queries)

    # 初始化用于生成查询的模型
    llm = create_research_model(
        select_model(configurable.query_generator_model),
        temperature=1.0,
    )
    # 格式化提示词
    current_date = get_current_date()
    formatted_prompt = query_writer_instructions.format(
        current_date=current_date,
        research_topic=get_research_topic(state["messages"]),
        number_queries=number_of_queries,
    )
    # 生成搜索查询
    result = invoke_structured(llm, SearchQueryList, formatted_prompt)
    if result is not None:
        queries = list(dict.fromkeys(query.strip() for query in result.query if query.strip()))
        if queries:
            return {"planned_queries": queries[:number_of_queries]}

    # 模型没有生成可用的搜索词时，用最后一条用户消息搜索。
    last_user_message = next(
        (message for message in reversed(state["messages"]) if isinstance(message, HumanMessage)),
        None,
    )
    query = last_user_message.text.strip() if last_user_message is not None else ""
    if not query:
        raise ValueError("无法生成搜索词，请输入一个具体的研究问题后重试。")
    return {"planned_queries": [query]}


def continue_to_web_research(state: QueryGenerationState) -> list[Send]:
    """将各条搜索查询分发给 web_research 节点并行处理。"""
    return [
        Send("web_research", {"search_query": search_query, "id": idx})
        for idx, search_query in enumerate(state["planned_queries"])
    ]


def web_research(state: WebSearchState, config: RunnableConfig) -> WebResearchUpdate:
    """使用 Tavily 搜索，整理研究结果与引用来源。"""
    try:
        client = TavilyClient(api_key=os.getenv("TAVILY_API_KEY"))
        search_result = client.search(query=state["search_query"], max_results=3, timeout=30)
        results = search_result.get("results", [])
        if not isinstance(results, list):
            raise ValueError("搜索结果格式不正确")
    except Exception:
        return {
            "sources_gathered": [], "search_query": [state["search_query"]],
            "web_research_result": [], "search_errors": ["部分网络搜索失败，请检查 Tavily 配置或网络。"],
        }
    # 整理搜索结果和来源
    sources: list[Source] = []
    research_parts = []

    seen = set()
    for index, item in enumerate(results):
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        content = item.get("content")
        if not isinstance(url, str) or not isinstance(content, str) or not content.strip():
            continue
        url = url.strip()
        try:
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
                continue
            host = parsed.hostname.lower()
            if host == "localhost" or host.endswith(".localhost"):
                continue
            try:
                if not ipaddress.ip_address(host).is_global:
                    continue
            except ValueError:
                pass
            if re.search(r"[\x00-\x20\x7f]", url) or url in seen:
                continue
        except ValueError:
            continue
        # 转义可能破坏 Markdown 链接的标题字符。
        title = str(item.get("title") or parsed.hostname)
        title = re.sub(r"[\r\n\[\]]", " ", title).strip()[:300] or parsed.hostname
        if _SPAM_TITLE.search(title):
            continue
        seen.add(url)
        source: Source = {
            "label": title,
            "short_url": (
                f"https://vertexaisearch.cloud.google.com/id/"
                f"{state['id']}-{index}"
            ),
            "value": url.replace("(", "%28").replace(")", "%29"),
        }

        text = f'{content.strip()} [{source["label"]}]({source["short_url"]})'

        sources.append(source)
        research_parts.append(text)

    research_text = "\n\n".join(research_parts)

    return {
        "sources_gathered": sources,
        "search_query": [state["search_query"]],
        "web_research_result": [research_text],
        "search_errors": [] if sources else ["一次搜索没有返回可用来源。"],
    }


def reflection(state: OverallState, config: RunnableConfig) -> ReflectionState:
    """评估研究摘要是否充分，识别知识缺口并生成后续查询。"""
    configurable = Configuration.from_runnable_config(config)
    # 增加研究循环次数，并获取推理模型名称
    research_loop_count = state.get("research_loop_count", 0) + 1
    reasoning_model = select_model(state.get("reasoning_model"), configurable.reflection_model)

    # 格式化提示词
    current_date = get_current_date()
    formatted_prompt = reflection_instructions.format(
        current_date=current_date,
        research_topic=get_research_topic(state["messages"]),
        summaries="\n\n---\n\n".join(state["web_research_result"]),
    )
    # 初始化推理模型
    llm = create_research_model(reasoning_model, temperature=1.0)
    result = invoke_structured(llm, Reflection, formatted_prompt) if state.get("sources_gathered") else None

    update: ReflectionState = {
        "is_sufficient": result.is_sufficient if result is not None else False,
        "knowledge_gap": (
            result.knowledge_gap if result is not None
            else "模型没有返回可用的反思结果，报告将基于已收集的资料。"
        ),
        "follow_up_queries": [
            query.strip()
            for query in (result.follow_up_queries if result is not None else [])
            if query.strip()
        ],
        "research_loop_count": research_loop_count,
        "number_of_ran_queries": len(state["search_query"]),
    }
    if state.get("max_research_loops") is not None:
        update["max_research_loops"] = state["max_research_loops"]
    update["research_decision"] = get_research_decision(update, configurable)
    return update


def get_research_decision(
    state: ReflectionState, configurable: Configuration
) -> ResearchDecision:
    """用同一套条件决定图的走向和前端显示的原因。"""
    if state["is_sufficient"]:
        return "enough_evidence"
    max_research_loops = state.get("max_research_loops")
    if max_research_loops is None:
        max_research_loops = configurable.max_research_loops
    if state["research_loop_count"] >= max_research_loops:
        return "round_limit"
    if not state["follow_up_queries"]:
        return "no_follow_up"
    return "continue_search"

def confirm_follow_up_queries(state: ReflectionState) -> dict:
    """暂停研究，等待用户确认或修改后续搜索词。"""
    user_input = interrupt({
        "knowledge_gap": state["knowledge_gap"],
        "follow_up_queries": state["follow_up_queries"],
    })

    queries = user_input["follow_up_queries"]

    if (
        not isinstance(queries, list)
        or not queries
        or any(not isinstance(query, str) or not query.strip() for query in queries)
    ):
        raise ValueError("请至少提供一条非空搜索词。")

    return {
        "follow_up_queries": [query.strip() for query in queries],
    }

def evaluate_research(
    state: ReflectionState,
    config: RunnableConfig,
) -> str:
    """决定进入确认节点还是生成最终回答。"""
    configurable = Configuration.from_runnable_config(config)

    if get_research_decision(state, configurable) == "continue_search":
        return "confirm_follow_up_queries"

    return "finalize_answer"

def dispatch_confirmed_queries(state: ReflectionState) -> list[Send]:
    """将用户确认后的搜索词发送给搜索节点。"""
    return [
        Send(
            "web_research",
            {
                "search_query": query,
                "id": state["number_of_ran_queries"] + index,
            },
        )
        for index, query in enumerate(state["follow_up_queries"])
    ]

def finalize_answer(state: OverallState, config: RunnableConfig):
    """根据研究摘要生成最终回答，并将引用中的短链接替换为原始链接。"""
    if not state.get("sources_gathered"):
        return {
            "messages": [AIMessage(content="本次没有获取到可用来源，暂时无法生成有依据的报告。请检查搜索服务和网络，或上传文档后重试。")],
            "sources_used": [],
        }
    configurable = Configuration.from_runnable_config(config)
    reasoning_model = select_model(state.get("reasoning_model"), configurable.answer_model)

    # 格式化提示词
    current_date = get_current_date()
    formatted_prompt = answer_instructions.format(
        current_date=current_date,
        research_topic=get_research_topic(state["messages"]),
        summaries="\n---\n\n".join(state["web_research_result"]),
    )

    # 初始化最终回答使用的模型
    llm = create_research_model(reasoning_model, temperature=0)
    result = llm.invoke(formatted_prompt)

    # 将短链接换回原网址，并收集最终回答使用的来源
    answer = result.text
    sources_by_url: dict[str, Source] = {}
    document_references = []
    for source in state["sources_gathered"]:
        if source["short_url"] in answer:
            answer = answer.replace(source["short_url"], source["value"])
            sources_by_url.setdefault(source["value"], source)
        elif source["value"].startswith("/api/documents/"):
            document_references.append(source)

    if document_references:
        answer += "\n\n**本次检索到的其他文档片段（供核对）：**\n\n"
        answer += "\n".join(
            f'- [{source["label"]}]({source["value"]})'
            for source in document_references
        )

    if state.get("search_errors"):
        answer += "\n\n**搜索提示：**部分查询失败或没有可用来源，报告可能不完整。"
    if not sources_by_url:
        answer += "\n\n**引用提示：**报告中没有检测到可对应的来源链接，请谨慎使用。"
    answer += "\n\n**核对提示：**请打开原始来源，核实其是否支持相关结论；网页可能已变更或无法访问。"

    return {
        "messages": [AIMessage(content=answer)],
        "sources_used": list(sources_by_url.values()),
    }


# 创建 Agent 图
builder = StateGraph(OverallState, config_schema=Configuration)

# 定义图中使用的节点
builder.add_node("reset_research", reset_research)
builder.add_node("retrieve_document", retrieve_document)
builder.add_node("generate_query", generate_query)
builder.add_node("web_research", web_research)
builder.add_node("reflection", reflection)
builder.add_node("confirm_follow_up_queries", confirm_follow_up_queries)
builder.add_node("finalize_answer", finalize_answer)

# 每次用户发起研究，先清除上一轮研究的临时数据。
builder.add_edge(START, "reset_research")
builder.add_edge("reset_research", "retrieve_document")
builder.add_edge("retrieve_document", "generate_query")
# 添加条件边，将查询分发到并行搜索分支
builder.add_conditional_edges(
    "generate_query", continue_to_web_research, ["web_research"]
)
# 对网络研究结果进行反思
builder.add_edge("web_research", "reflection")
# 根据反思结果决定下一步
builder.add_conditional_edges(
    "reflection",
    evaluate_research,
    ["confirm_follow_up_queries", "finalize_answer"],
)

builder.add_conditional_edges(
    "confirm_follow_up_queries",
    dispatch_confirmed_queries,
    ["web_research"],
)
# 生成最终回答
builder.add_edge("finalize_answer", END)

graph = builder.compile(name="pro-search-agent")
