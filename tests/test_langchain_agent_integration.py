"""Offline end-to-end coverage for a real LangChain agent loop."""

from __future__ import annotations

import pytest

pytest.importorskip("langchain")
pytest.importorskip("langchain_core")

from langchain.agents import create_agent  # noqa: E402
from langchain_core.language_models import BaseChatModel  # noqa: E402
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage  # noqa: E402
from langchain_core.outputs import ChatGeneration, ChatResult  # noqa: E402
from langchain_core.tools import StructuredTool  # noqa: E402

from faultweft.analysis import KnownToolsInvariant, analyze_trace  # noqa: E402
from faultweft.comparison import ComparisonStatus, compare_traces  # noqa: E402
from faultweft.integrations.langchain import (  # noqa: E402
    LangChainTraceHandler,
    make_replay_tool,
)
from faultweft.models import EventKind  # noqa: E402
from faultweft.regression import preview_regression_test  # noqa: E402
from faultweft.replay import TraceReplay  # noqa: E402
from faultweft.sdk import TraceRecorder  # noqa: E402


class DeterministicAgentModel(BaseChatModel):
    """Return one scripted tool call, then a fixed final message."""

    tool_name: str

    @property
    def _llm_type(self) -> str:
        return "faultweft-deterministic-test"

    def bind_tools(self, tools: object, **kwargs: object) -> DeterministicAgentModel:
        del tools, kwargs
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: object | None = None,
        **kwargs: object,
    ) -> ChatResult:
        del stop, run_manager, kwargs
        used_tool = any(isinstance(message, ToolMessage) for message in messages)
        if used_tool:
            message = AIMessage(content="synthetic answer")
        else:
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": self.tool_name,
                        "args": {"query": "synthetic query"},
                        "id": "faultweft-call-1",
                        "type": "tool_call",
                    }
                ],
            )
        return ChatResult(generations=[ChatGeneration(message=message)])


def _tool(name: str, calls: list[str]) -> StructuredTool:
    def search(query: str) -> dict[str, str]:
        calls.append(query)
        return {"result": "synthetic result"}

    return StructuredTool.from_function(
        func=search,
        name=name,
        description="Search a synthetic local fixture.",
    )


def _run_agent(tool: StructuredTool, tool_name: str, run_id: str):
    agent = create_agent(DeterministicAgentModel(tool_name=tool_name), tools=[tool])
    recorder = TraceRecorder(run_id)
    handler = LangChainTraceHandler(recorder)
    updates = list(
        agent.stream(
            {"messages": [HumanMessage(content="Run the synthetic search.")]},
            config={"callbacks": [handler]},
            stream_mode="updates",
        )
    )
    assert updates
    return recorder.finish(), handler


def test_real_agent_record_find_regression_replay_and_comparison() -> None:
    original_calls: list[str] = []
    faulty_tool = _tool("legacy_search", original_calls)
    baseline, handler = _run_agent(faulty_tool, "legacy_search", "langchain-baseline")

    assert handler.capture_warnings == frozenset()
    assert baseline.events[0].kind == EventKind.RUN_STARTED
    assert baseline.events[-1].kind == EventKind.RUN_FINISHED
    assert any(
        event.kind == EventKind.STATE_TRANSITION and event.payload.get("state") == "completed"
        for event in baseline.events
    )
    tool_calls = [event for event in baseline.events if event.kind == EventKind.TOOL_CALL]
    tool_results = [event for event in baseline.events if event.kind == EventKind.TOOL_RESULT]
    assert len(tool_calls) == len(tool_results) == 1
    assert tool_calls[0].payload["name"] == "legacy_search"
    assert original_calls == ["synthetic query"]

    invariant = KnownToolsInvariant("approved-tools", frozenset({"search"}))
    finding = next(
        finding
        for finding in analyze_trace(baseline, invariants=(invariant,))
        if finding.rule_id == "unknown-tool"
    )
    preview = preview_regression_test(baseline, finding, invariant)
    assert "KnownToolsInvariant" in preview.source
    assert "synthetic query" not in preview.source
    compile(preview.source, "generated_langchain_regression.py", "exec")
    preview_namespace: dict[str, object] = {}
    exec(preview.source, preview_namespace)
    generated_test = preview_namespace[preview.test_name]
    assert callable(generated_test)
    with pytest.raises(AssertionError):
        generated_test(baseline)  # type: ignore[operator]

    replay = TraceReplay(baseline)
    replay_tool = make_replay_tool(replay, faulty_tool)
    replayed, _ = _run_agent(replay_tool, "legacy_search", "langchain-replayed")
    replay.assert_complete()
    assert original_calls == ["synthetic query"]
    assert compare_traces(baseline, replayed).status == ComparisonStatus.UNCHANGED

    fixed_calls: list[str] = []
    fixed_tool = _tool("search", fixed_calls)
    fixed, _ = _run_agent(fixed_tool, "search", "langchain-fixed")
    assert analyze_trace(fixed, invariants=(invariant,)) == ()
    generated_test(fixed)  # type: ignore[operator]
    comparison = compare_traces(baseline, fixed)
    assert comparison.status == ComparisonStatus.CHANGED
    assert fixed_calls == ["synthetic query"]
