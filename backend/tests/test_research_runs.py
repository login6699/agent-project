import importlib
import os
import re
import unittest
from unittest.mock import Mock, patch
from langgraph.types import Command

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from agent.tools_and_schemas import Reflection, SearchQueryList

agent_graph = importlib.import_module("agent.graph")


class ResearchRunTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "QUERY_GENERATOR_MODEL": "deepseek-chat",
            "REFLECTION_MODEL": "deepseek-chat",
            "ANSWER_MODEL": "deepseek-chat",
            "MAX_RESEARCH_LOOPS": "2",
        }))
        self.graph = agent_graph.builder.compile(checkpointer=InMemorySaver())
        self.config = {"configurable": {"thread_id": "research-test"}}

        self.model = Mock()
        self.planner = Mock()
        self.reflector = Mock()
        self.model.with_structured_output.side_effect = self.structured_output
        self.model.invoke.side_effect = self.make_answer
        self.create_model = self.enterContext(
            patch.object(agent_graph, "create_research_model", return_value=self.model)
        )
        self.tavily = self.enterContext(patch.object(agent_graph, "TavilyClient"))
        self.tavily.return_value.search.side_effect = self.search

    def structured_output(self, schema, *, method):
        self.assertEqual(method, "function_calling")
        return {SearchQueryList: self.planner, Reflection: self.reflector}[schema]

    @staticmethod
    def search(*, query, max_results):
        return {
            "results": [
                {"title": query, "url": f"https://example.test/{query}", "content": query}
            ]
        }

    @staticmethod
    def make_answer(prompt):
        links = re.findall(
            r"\[[^\]]+\]\(https://vertexaisearch\.cloud\.google\.com/id/[0-9-]+\)", prompt
        )
        return AIMessage(content="\n".join(links))

    def test_new_run_keeps_chat_and_resets_search_state(self):
        self.planner.invoke.side_effect = [
            SearchQueryList(query=["alpha"], rationale="first question"),
            SearchQueryList(query=["beta"], rationale="second question"),
        ]
        self.reflector.invoke.side_effect = [
            Reflection(is_sufficient=False, knowledge_gap="gap", follow_up_queries=["follow-up"]),
            Reflection(is_sufficient=True, knowledge_gap="", follow_up_queries=[]),
            Reflection(is_sufficient=False, knowledge_gap="gap", follow_up_queries=["ignored"]),
        ]
        first = self.graph.invoke(
            {"messages": [HumanMessage(content="alpha")], "max_research_loops": 2},
            self.config,
        )
        # 检查研究已暂停，并确认建议的补搜词
        self.assertEqual(
            first["__interrupt__"][0].value["follow_up_queries"],
            ["follow-up"],
        )

        # 模拟用户确认后恢复
        first = self.graph.invoke(
            Command(resume={"follow_up_queries": ["follow-up"]}),
            self.config,
        )
        second = self.graph.invoke(
            {"messages": [HumanMessage(content="beta")], "max_research_loops": 1},
            self.config,
        )

        self.assertEqual(first["search_query"], ["alpha", "follow-up"])
        self.assertEqual(first["research_loop_count"], 2)
        self.assertEqual(second["search_query"], ["beta"])
        self.assertEqual(second["research_loop_count"], 1)
        self.assertEqual(second["web_research_result"][0].split()[0], "beta")
        self.assertEqual(len(second["web_research_result"]), 1)
        self.assertEqual(
            [source["value"] for source in second["sources_gathered"]],
            ["https://example.test/beta"],
        )
        self.assertEqual(second["sources_used"], second["sources_gathered"])
        self.assertEqual(second["messages"][-1].content, "[beta](https://example.test/beta)")
        self.assertEqual(
            [message.content for message in second["messages"] if isinstance(message, HumanMessage)],
            ["alpha", "beta"],
        )

    def test_empty_plan_and_invalid_reflection_finish_with_available_sources(self):
        self.planner.invoke.return_value = None
        self.reflector.invoke.side_effect = OutputParserException("invalid tool output")

        result = self.graph.invoke(
            {"messages": [HumanMessage(content="question")], "reasoning_model": "gemini-legacy"},
            self.config,
        )

        self.assertEqual(result["search_query"], ["question"])
        self.assertEqual(result["research_loop_count"], 1)
        self.assertEqual(result["messages"][-1].content, "[question](https://example.test/question)")
        self.assertEqual([call.args[0] for call in self.create_model.call_args_list], ["deepseek-chat"] * 3)
