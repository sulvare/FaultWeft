"""Tests for the optional LangChain Core integration."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest

pytest.importorskip("langchain_core")

from langchain_core.messages import ToolMessage  # noqa: E402
from langchain_core.tools import StructuredTool, ToolException  # noqa: E402
from pydantic import BaseModel, Field, field_validator  # noqa: E402

from faultweft.integrations.langchain import (  # noqa: E402
    LangChainAdapterError,
    LangChainTraceHandler,
    make_replay_tool,
)
from faultweft.models import EventKind, Trace  # noqa: E402
from faultweft.replay import TraceReplay  # noqa: E402
from faultweft.sdk import TraceRecorder  # noqa: E402
from faultweft.serialization import trace_to_dict  # noqa: E402


class SearchArgs(BaseModel):
    query: str
    limit: int = Field(default=2)


def test_registered_structured_tool_is_captured_and_replayed() -> None:
    calls: list[dict[str, object]] = []

    def search(query: str, limit: int = 2) -> dict[str, object]:
        result = {"query": query, "limit": limit, "items": ["synthetic item"]}
        calls.append(result)
        return result

    source_tool = StructuredTool.from_function(
        func=search,
        name="search",
        description="Search the synthetic local fixture.",
        args_schema=SearchArgs,
    )
    recorder = TraceRecorder("langchain-capture")
    handler = LangChainTraceHandler(recorder, [source_tool])

    captured_output = source_tool.invoke(
        {"query": "synthetic"},
        config={"callbacks": [handler]},
    )
    trace = recorder.finish()

    assert captured_output == {"query": "synthetic", "limit": 2, "items": ["synthetic item"]}
    assert len(calls) == 1
    assert [event.kind for event in trace.events] == [
        EventKind.TOOL_CALL,
        EventKind.TOOL_RESULT,
        EventKind.RUN_FINISHED,
    ]
    tool_call, tool_result = trace.events[:2]
    assert tool_call.payload["arguments"] == {"query": "synthetic"}
    assert tool_call.correlation_id == tool_result.correlation_id
    assert tool_result.payload == {
        "status": "ok",
        "output": {"query": "synthetic", "limit": 2, "items": ["synthetic item"]},
    }

    replay = TraceReplay(trace)
    replay_tool = make_replay_tool(replay, source_tool)
    source_schema = source_tool.tool_call_schema
    assert replay_tool.args == source_tool.args
    assert replay_tool.tool_call_schema == source_schema.model_json_schema()
    replayed_output = replay_tool.invoke({"query": "synthetic"})

    assert replayed_output == captured_output
    assert len(calls) == 1
    replay.assert_complete()


def test_failed_tool_is_replayed_as_generic_failure_without_error_text() -> None:
    def fail(query: str) -> str:
        raise RuntimeError(f"private fixture value: {query}")

    class FailArgs(BaseModel):
        query: str

    source_tool = StructuredTool.from_function(
        func=fail,
        name="fail",
        description="Raises a synthetic error.",
        args_schema=FailArgs,
    )
    recorder = TraceRecorder("langchain-failure")
    handler = LangChainTraceHandler(recorder, [source_tool])

    with pytest.raises(RuntimeError, match="private fixture value"):
        source_tool.invoke({"query": "never persist this"}, config={"callbacks": [handler]})
    trace = recorder.finish()

    assert trace.events[1].payload == {"status": "failed", "error_type": "RuntimeError"}
    assert "private fixture value" not in json.dumps(trace_to_dict(trace))
    assert "never persist this" in json.dumps(trace_to_dict(trace))

    replay = TraceReplay(trace)
    replay_tool = make_replay_tool(replay, source_tool)
    with pytest.raises(ToolException, match="recorded LangChain tool call failed"):
        replay_tool.invoke({"query": "never persist this"})
    replay.assert_complete()


def test_non_json_output_is_marked_and_not_returned_during_replay() -> None:
    source_tool = StructuredTool.from_function(
        func=lambda query, limit=2: object(),
        name="opaque",
        description="Returns a non-JSON object.",
        args_schema=SearchArgs,
    )
    recorder = TraceRecorder("langchain-opaque")
    handler = LangChainTraceHandler(recorder, [source_tool])
    run_id = uuid4()
    handler.on_tool_start(
        {"name": "opaque"},
        "ignored free-form input",
        run_id=run_id,
        inputs={"query": "synthetic"},
    )
    handler.on_tool_end(object(), run_id=run_id)
    trace = recorder.finish()

    assert trace.events[1].payload == {
        "status": "not_replayable",
        "output_type": "object",
    }
    assert "ignored free-form input" not in json.dumps(trace_to_dict(trace))

    replay_tool = make_replay_tool(TraceReplay(trace), source_tool)
    with pytest.raises(LangChainAdapterError, match="result is not replayable"):
        replay_tool.invoke({"query": "synthetic"})


def test_artifact_return_format_is_not_replayable() -> None:
    source_tool = StructuredTool.from_function(
        func=lambda query, limit=2: (query, {"private": "artifact"}),
        name="artifact",
        description="Returns content plus an artifact.",
        args_schema=SearchArgs,
        response_format="content_and_artifact",
    )
    with pytest.raises(LangChainAdapterError, match="response_format='content'"):
        make_replay_tool(TraceReplay(_minimal_trace()), source_tool)


def test_capture_failure_does_not_block_the_original_tool() -> None:
    source_tool = StructuredTool.from_function(
        func=lambda query, limit=2: query,
        name="echo",
        description="Returns the input.",
        args_schema=SearchArgs,
    )
    recorder = TraceRecorder("empty-helper")
    recorder.record(EventKind.AGENT_MESSAGE, {"text": "placeholder"})
    recorder.finish()
    handler = LangChainTraceHandler(recorder, [source_tool])

    output = source_tool.invoke({"query": "synthetic"}, config={"callbacks": [handler]})

    assert output == "synthetic"
    assert handler.capture_warnings == frozenset(
        {"tool call could not be recorded; its result will not be captured"}
    )


def test_capture_and_replay_do_not_rerun_pydantic_validators() -> None:
    validator_calls: list[str] = []

    class ValidatedArgs(BaseModel):
        query: str

        @field_validator("query")
        @classmethod
        def count_validation(cls, value: str) -> str:
            validator_calls.append(value)
            return value

    source_tool = StructuredTool.from_function(
        func=lambda query: {"query": query},
        name="validated-search",
        description="Runs a deterministic schema validator.",
        args_schema=ValidatedArgs,
    )
    recorder = TraceRecorder("langchain-validator")
    handler = LangChainTraceHandler(recorder, [source_tool])

    source_tool.invoke({"query": "synthetic"}, config={"callbacks": [handler]})
    trace = recorder.finish()

    assert validator_calls == ["synthetic"]
    replay_tool = make_replay_tool(TraceReplay(trace), source_tool)
    replay_tool.invoke({"query": "synthetic"})
    assert validator_calls == ["synthetic"]


def test_error_tool_message_does_not_capture_its_content() -> None:
    source_tool = StructuredTool.from_function(
        func=lambda query, limit=2: query,
        name="failed-message",
        description="Synthetic tool for failed message handling.",
        args_schema=SearchArgs,
    )
    recorder = TraceRecorder("langchain-tool-message-error")
    handler = LangChainTraceHandler(recorder, [source_tool])
    run_id = uuid4()
    handler.on_tool_start(
        {"name": "failed-message"},
        "ignored input text",
        run_id=run_id,
        inputs={"query": "synthetic"},
    )
    handler.on_tool_end(
        ToolMessage(
            content="private error message",
            tool_call_id="tool-call-1",
            name="failed-message",
            status="error",
        ),
        run_id=run_id,
    )
    trace = recorder.finish()

    assert trace.events[1].payload == {"status": "failed", "error_type": "ToolMessage"}
    assert "private error message" not in json.dumps(trace_to_dict(trace))
    assert "ignored input text" not in json.dumps(trace_to_dict(trace))


def _minimal_trace() -> Trace:
    recorder = TraceRecorder("minimal-replay")
    recorder.record(EventKind.AGENT_MESSAGE, {"text": "synthetic"})
    return recorder.finish()
