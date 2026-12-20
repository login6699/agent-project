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
    def search(*, query, max_results, timeout):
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
        self.assertEqual(first["research_decision"], "continue_search")
        self.assertEqual(first["knowledge_gap"], "gap")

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
        self.assertEqual(second["research_decision"], "round_limit")
        self.assertEqual(second["web_research_result"][0].split()[0], "beta")
        self.assertEqual(len(second["web_research_result"]), 1)
        self.assertEqual(
            [source["value"] for source in second["sources_gathered"]],
            ["https://example.test/beta"],
        )
        self.assertEqual(second["sources_used"], second["sources_gathered"])
        self.assertTrue(second["messages"][-1].content.startswith("[beta](https://example.test/beta)"))
        self.assertIn("核对提示", second["messages"][-1].content)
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
        self.assertTrue(result["messages"][-1].content.startswith("[question](https://example.test/question)"))
        self.assertEqual([call.args[0] for call in self.create_model.call_args_list], ["deepseek-chat"] * 3)

    def test_stream_exposes_trace_fields(self):
        self.planner.invoke.return_value = SearchQueryList(query=["solar"], rationale="plan")
        self.reflector.invoke.return_value = Reflection(
            is_sufficient=False, knowledge_gap="missing data", follow_up_queries=["more"],
        )
        events = list(self.graph.stream(
            {"messages": [HumanMessage(content="solar")], "max_research_loops": 1},
            self.config,
            stream_mode="updates",
        ))
        updates = {key: value for event in events for key, value in event.items()}
        self.assertEqual(updates["generate_query"]["planned_queries"], ["solar"])
        self.assertEqual(updates["web_research"]["search_query"], ["solar"])
        self.assertEqual(updates["reflection"]["research_decision"], "round_limit")
        self.assertEqual(updates["reflection"]["knowledge_gap"], "missing data")
        self.assertIn("messages", updates["finalize_answer"])

    def test_search_skips_unsafe_empty_and_duplicate_results(self):
        self.tavily.return_value.search.side_effect = None
        self.tavily.return_value.search.return_value = {"results": [
            {"title": "valid [source]", "url": "https://example.test/a", "content": "Evidence"},
            {"title": "duplicate", "url": "https://example.test/a", "content": "Evidence"},
            {"title": "local", "url": "http://127.0.0.1/private", "content": "Private"},
            {"title": "script", "url": "javascript:alert(1)", "content": "Bad"},
            {"title": "empty", "url": "https://example.test/b", "content": ""},
            {"title": "bb电子官网优惠活动", "url": "https://example.test/spam", "content": "推广"},
        ]}
        result = agent_graph.web_research({"search_query": "solar", "id": 0}, {})
        self.assertEqual(len(result["sources_gathered"]), 1)
        self.assertEqual(result["sources_gathered"][0]["value"], "https://example.test/a")
        self.assertNotIn("[", result["sources_gathered"][0]["label"])

    def test_unavailable_search_does_not_generate_unsupported_report(self):
        self.planner.invoke.return_value = SearchQueryList(query=["solar"], rationale="plan")
        self.tavily.return_value.search.side_effect = ConnectionError("network")
        result = self.graph.invoke(
            {"messages": [HumanMessage(content="solar")], "max_research_loops": 1},
            self.config,
        )
        self.assertIn("没有获取到可用来源", result["messages"][-1].content)
        self.assertEqual(result["sources_used"], [])
        self.model.invoke.assert_not_called()
