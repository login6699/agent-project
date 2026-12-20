from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, NotRequired, TypedDict

from langgraph.graph import add_messages
from typing_extensions import Annotated


import operator


class Source(TypedDict):
    label: str
    short_url: str
    value: str


class OverallState(TypedDict):
    messages: Annotated[list, add_messages]
    planned_queries: list[str]
    search_query: Annotated[list[str], operator.add]
    web_research_result: Annotated[list[str], operator.add]
    sources_gathered: Annotated[list[Source], operator.add]
    sources_used: list[Source]
    search_errors: Annotated[list[str], operator.add]
    initial_search_query_count: NotRequired[int]
    max_research_loops: NotRequired[int]
    research_loop_count: int
    is_sufficient: NotRequired[bool]
    knowledge_gap: NotRequired[str]
    follow_up_queries: NotRequired[list[str]]
    number_of_ran_queries: NotRequired[int]
    research_decision: NotRequired[ResearchDecision]
    reasoning_model: NotRequired[str]
    document_id: NotRequired[str | None]


ResearchDecision = Literal[
    "continue_search", "enough_evidence", "round_limit", "no_follow_up"
]


class ReflectionState(TypedDict):
    is_sufficient: bool
    knowledge_gap: str
    follow_up_queries: list[str]
    research_loop_count: int
    max_research_loops: NotRequired[int]
    number_of_ran_queries: int
    research_decision: NotRequired[ResearchDecision]


class QueryGenerationState(TypedDict):
    planned_queries: list[str]


class WebSearchState(TypedDict):
    search_query: str
    id: int


class WebResearchUpdate(TypedDict):
    search_query: list[str]
    sources_gathered: list[Source]
    web_research_result: list[str]
    search_errors: NotRequired[list[str]]


@dataclass(kw_only=True)
class SearchStateOutput:
    running_summary: str | None = field(default=None)  # 最终报告
