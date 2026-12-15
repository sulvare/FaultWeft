"""Optional tool-call capture and replay adapters for LangChain Core."""

from __future__ import annotations

from collections.abc import Sequence
from threading import RLock
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool, ToolException

from faultweft.models import EventKind
from faultweft.replay import TraceReplay
from faultweft.sdk import TraceRecorder


class LangChainAdapterError(ValueError):
    """Raised when a LangChain tool cannot be represented by this adapter."""


class LangChainTraceHandler(BaseCallbackHandler):
    """Capture LangChain lifecycle and supported tool callbacks as they arrive.

    When ``tools`` is omitted, structured JSON-compatible tool calls are
    discovered from callbacks. Supplying tools keeps the earlier allowlist
    behavior. Raw structured callback inputs are recorded without running the
    tool's validators. Prompts, model messages, chain inputs/outputs, tags,
    metadata, and exception text are not captured. Callback errors fail open:
    the agent may continue while the trace is incomplete; inspect
    ``capture_warnings``.
    """

    def __init__(
        self,
        recorder: TraceRecorder,
        tools: Sequence[StructuredTool] | None = None,
    ) -> None:
        super().__init__()
        if not isinstance(recorder, TraceRecorder):
            raise LangChainAdapterError("recorder must be a TraceRecorder")
        if isinstance(tools, (str, bytes)):
            raise LangChainAdapterError("tools must be a sequence of StructuredTool objects")

        selected_tools: dict[str, StructuredTool] | None = None
        if tools is not None:
            selected_tools = {}
            for tool in tools:
                if not isinstance(tool, StructuredTool) or tool.args_schema is None:
                    raise LangChainAdapterError(
                        "each registered tool must be a StructuredTool with an argument schema"
                    )
                if not tool.name.strip() or tool.name in selected_tools:
                    raise LangChainAdapterError(
                        "registered tool names must be non-empty and unique"
                    )
                selected_tools[tool.name] = tool
        if selected_tools == {}:
            raise LangChainAdapterError("at least one StructuredTool must be registered")

        self._recorder = recorder
        self._tools = selected_tools
        self._pending: dict[UUID, str] = {}
        self._capture_warnings: set[str] = set()
        self._lock = RLock()
        self._root_run_id: UUID | None = None
        self.raise_error = False

    @property
    def capture_warnings(self) -> frozenset[str]:
        """Return fixed, non-sensitive warnings about incomplete capture."""
        with self._lock:
            return frozenset(self._capture_warnings)

    def on_chain_start(
        self,
        serialized: dict[str, Any],
        inputs: dict[str, Any],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        """Record only the start marker for the root chain, never its inputs."""
        del serialized, inputs, kwargs
        if parent_run_id is not None:
            return
        with self._lock:
            if self._root_run_id is not None:
                return
            self._root_run_id = run_id
            self._record_lifecycle(
                EventKind.RUN_STARTED,
                {},
                run_id,
                "agent start could not be recorded",
            )

    def on_chain_end(
        self,
        outputs: dict[str, Any],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        """Record root completion without copying model or agent outputs."""
        del outputs, kwargs
        if parent_run_id is None and run_id == self._root_run_id:
            self._record_lifecycle(
                EventKind.STATE_TRANSITION,
                {"component": "agent", "state": "completed"},
                run_id,
                "agent completion could not be recorded",
            )

    def on_chain_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        """Record a root failure by exception type only."""
        del kwargs
        if parent_run_id is None and run_id == self._root_run_id:
            self._record_lifecycle(
                EventKind.ERROR,
                {"error_type": type(error).__name__},
                run_id,
                "agent failure could not be recorded",
            )

    def on_agent_action(
        self,
        action: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        """Record the requested tool name, omitting tool arguments and logs."""
        del parent_run_id, kwargs
        tool_name = getattr(action, "tool", None)
        payload: dict[str, Any] = {"component": "agent", "state": "tool_requested"}
        if isinstance(tool_name, str) and tool_name.strip():
            payload["tool_name"] = tool_name
        self._record_lifecycle(
            EventKind.STATE_TRANSITION,
            payload,
            run_id,
            "agent action could not be recorded",
        )

    def on_agent_finish(
        self,
        finish: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        """Record agent completion without copying returned values or logs."""
        del finish, parent_run_id, kwargs
        self._record_lifecycle(
            EventKind.STATE_TRANSITION,
            {"component": "agent", "state": "finished"},
            run_id,
            "agent completion could not be recorded",
        )

    def on_tool_start(
        self,
        serialized: dict[str, Any],
        input_str: str,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        inputs: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        del input_str, parent_run_id, tags, metadata, kwargs
        correlation_id = str(run_id)
        tool_name = serialized.get("name") if isinstance(serialized, dict) else None

        with self._lock:
            if not isinstance(tool_name, str) or not tool_name.strip():
                self._capture_warnings.add(
                    "tool name was unavailable; its call and result were not captured"
                )
                return
            if self._tools is not None and tool_name not in self._tools:
                self._capture_warnings.add(
                    "tool was not registered; its call and result were not captured"
                )
                return
            if not isinstance(inputs, dict):
                self._capture_warnings.add(
                    "structured tool inputs were unavailable; its call and result were not captured"
                )
                return

            try:
                self._recorder.record(
                    EventKind.TOOL_CALL,
                    {"name": tool_name, "arguments": dict(inputs)},
                    correlation_id=correlation_id,
                    source="langchain",
                )
            except Exception:
                self._capture_warnings.add(
                    "tool call could not be recorded; its result will not be captured"
                )
                return
            self._pending[run_id] = tool_name

    def on_tool_end(
        self,
        output: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        del parent_run_id, kwargs
        with self._lock:
            tool_name = self._pending.pop(run_id, None)
            if tool_name is None:
                return

            if isinstance(output, ToolMessage):
                if output.status != "success":
                    result_payload: dict[str, Any] = {
                        "status": "failed",
                        "error_type": "ToolMessage",
                    }
                else:
                    result_payload = {"status": "ok", "output": output.content}
            else:
                result_payload = {"status": "ok", "output": output}

            try:
                self._recorder.record(
                    EventKind.TOOL_RESULT,
                    result_payload,
                    correlation_id=str(run_id),
                    source="langchain",
                )
                return
            except Exception:
                self._capture_warnings.add(
                    "tool output was not trace-compatible; a replay marker was recorded"
                )

            marker = {
                "status": "not_replayable",
                "output_type": type(output).__name__,
            }
            try:
                self._recorder.record(
                    EventKind.TOOL_RESULT,
                    marker,
                    correlation_id=str(run_id),
                )
            except Exception:
                self._capture_warnings.add("trace limits prevented recording the tool result")

    def on_tool_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        del parent_run_id, kwargs
        with self._lock:
            tool_name = self._pending.pop(run_id, None)
            if tool_name is None:
                return
            try:
                self._recorder.record(
                    EventKind.TOOL_RESULT,
                    {"status": "failed", "error_type": type(error).__name__},
                    correlation_id=str(run_id),
                    source="langchain",
                )
            except Exception:
                self._capture_warnings.add(
                    "tool failure could not be recorded; the trace may be incomplete"
                )

    def _record_lifecycle(
        self,
        kind: EventKind,
        payload: dict[str, Any],
        run_id: UUID,
        warning: str,
    ) -> None:
        with self._lock:
            try:
                self._recorder.record(
                    kind,
                    payload,
                    correlation_id=str(run_id),
                    source="langchain",
                )
            except Exception:
                self._capture_warnings.add(warning)


def make_replay_tool(
    replay: TraceReplay,
    source_tool: StructuredTool,
) -> StructuredTool:
    """Create a StructuredTool that returns the next saved tool output.

    The returned tool preserves the source tool's public JSON argument schema,
    but does not run its Pydantic validators or original function. Only
    ``response_format='content'`` tools can be replayed; artifacts are not
    captured or reconstructed.
    """
    if not isinstance(replay, TraceReplay):
        raise LangChainAdapterError("replay must be a TraceReplay")
    if not isinstance(source_tool, StructuredTool) or source_tool.args_schema is None:
        raise LangChainAdapterError("source_tool must be a StructuredTool with an argument schema")
    if source_tool.response_format != "content":
        raise LangChainAdapterError("only StructuredTool response_format='content' can be replayed")

    recorded_handler = replay.tool_handler(source_tool.name)
    replay_lock = RLock()
    public_schema = _public_tool_json_schema(source_tool)

    def replay_recorded_output(**arguments: Any) -> Any:
        with replay_lock:
            result = recorded_handler(arguments)
        if result.get("status") == "failed":
            raise ToolException("The recorded LangChain tool call failed.")
        if result.get("status") != "ok" or "output" not in result:
            raise LangChainAdapterError("the recorded LangChain tool result is not replayable")
        return result["output"]

    return StructuredTool.from_function(
        func=replay_recorded_output,
        name=source_tool.name,
        description=source_tool.description or "Replays a locally recorded tool result.",
        args_schema=public_schema,
        infer_schema=False,
        return_direct=source_tool.return_direct,
        response_format="content",
        handle_tool_error=source_tool.handle_tool_error,
        handle_validation_error=False,
    )


def _public_tool_json_schema(source_tool: StructuredTool) -> dict[str, Any]:
    """Return LangChain's advertised schema without executing validators."""
    try:
        schema = source_tool.tool_call_schema
        if isinstance(schema, dict):
            return dict(schema)
        to_json_schema = getattr(schema, "model_json_schema", None)
        if callable(to_json_schema):
            public_schema = to_json_schema()
        else:
            legacy_schema = getattr(schema, "schema", None)
            if not callable(legacy_schema):
                raise TypeError
            public_schema = legacy_schema()
    except Exception:
        raise LangChainAdapterError("source tool's public argument schema is unavailable") from None

    if not isinstance(public_schema, dict):
        raise LangChainAdapterError("source tool's public argument schema is unavailable")
    return public_schema
