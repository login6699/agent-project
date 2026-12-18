from typing import Any, Dict, List
from langchain_core.messages import AnyMessage, AIMessage, HumanMessage


def get_research_topic(messages: List[AnyMessage]) -> str:
    """从消息中获取研究主题；有对话历史时将消息合并为字符串。"""
    # 如果存在对话历史，将消息合并为一个字符串
    if len(messages) == 1:
        research_topic = messages[-1].content
    else:
        research_topic = ""
        for message in messages:
            if isinstance(message, HumanMessage):
                research_topic += f"User: {message.content}\n"
            elif isinstance(message, AIMessage):
                research_topic += f"Assistant: {message.content}\n"
    return research_topic


def resolve_urls(urls_to_resolve: List[Any], id: int) -> Dict[str, str]:
    """将较长的 Vertex AI 搜索网址映射为短链接，相同网址使用相同短链接。"""
    prefix = f"https://vertexaisearch.cloud.google.com/id/"
    urls = [site.web.uri for site in urls_to_resolve]

    # 将每个不同网址映射到首次出现时生成的短链接
    resolved_map = {}
    for idx, url in enumerate(urls):
        if url not in resolved_map:
            resolved_map[url] = f"{prefix}{id}-{idx}"

    return resolved_map


def insert_citation_markers(text, citations_list):
    """根据引用的位置在原文中插入引用标记。

        text 为原文，citations_list 包含引用位置和来源片段。"""
    # 按 end_index 降序排列引用。
    # end_index 相同时，再按 start_index 降序排列。
    # 先在靠后的位置插入，避免影响
    # 尚未处理的前面部分的索引。
    sorted_citations = sorted(
        citations_list, key=lambda c: (c["end_index"], c["start_index"]), reverse=True
    )

    modified_text = text
    for citation_info in sorted_citations:
        # 这些索引对应原始文本中的位置；
        # 由于从后向前处理，它们仍可用于插入，
        # 不受已处理部分的影响。
        end_idx = citation_info["end_index"]
        marker_to_insert = ""
        for segment in citation_info["segments"]:
            marker_to_insert += f" [{segment['label']}]({segment['short_url']})"
        # 在原始 end_idx 位置插入引用标记
        modified_text = (
            modified_text[:end_idx] + marker_to_insert + modified_text[end_idx:]
        )

    return modified_text


def get_citations(response, resolved_urls_map):
    """从 Gemini 响应的来源元数据中提取引用位置和链接；缺少有效数据时返回空列表。"""
    citations = []

    # 确认响应和必要的嵌套结构存在
    if not response or not response.candidates:
        return citations

    candidate = response.candidates[0]
    if (
        not hasattr(candidate, "grounding_metadata")
        or not candidate.grounding_metadata
        or not hasattr(candidate.grounding_metadata, "grounding_supports")
    ):
        return citations

    for support in candidate.grounding_metadata.grounding_supports:
        citation = {}

        # 确认片段信息存在
        if not hasattr(support, "segment") or support.segment is None:
            continue  # 缺少片段信息时跳过

        start_index = (
            support.segment.start_index
            if support.segment.start_index is not None
            else 0
        )

        # 确认存在 end_index，以构成有效片段
        if support.segment.end_index is None:
            continue  # 缺少必要的 end_index 时跳过

        # 记录引用片段的起止索引
        # 此处直接使用 API 返回的 end_index
        citation["start_index"] = start_index
        citation["end_index"] = support.segment.end_index

        citation["segments"] = []
        if (
            hasattr(support, "grounding_chunk_indices")
            and support.grounding_chunk_indices
        ):
            for ind in support.grounding_chunk_indices:
                try:
                    chunk = candidate.grounding_metadata.grounding_chunks[ind]
                    resolved_url = resolved_urls_map.get(chunk.web.uri, None)
                    citation["segments"].append(
                        {
                            "label": chunk.web.title.split(".")[:-1][0],
                            "short_url": resolved_url,
                            "value": chunk.web.uri,
                        }
                    )
                except (IndexError, AttributeError, NameError):
                    # 处理来源数据或网址映射异常
                    # 此处简单跳过该来源链接
                    # 生产环境中可以考虑记录日志。
                    pass
        citations.append(citation)
    return citations
