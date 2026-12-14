"""Record and replay a synthetic LangChain Core tool call locally."""

from pydantic import BaseModel
from langchain_core.tools import StructuredTool

from faultweft.integrations.langchain import LangChainTraceHandler, make_replay_tool
from faultweft.replay import TraceReplay
from faultweft.sdk import TraceRecorder


class SearchArgs(BaseModel):
    query: str
    limit: int = 2


def main() -> None:
    original_calls = 0

    def search(query: str, limit: int = 2) -> dict[str, object]:
        nonlocal original_calls
        original_calls += 1
        return {"query": query, "limit": limit, "items": ["synthetic result"]}

    source_tool = StructuredTool.from_function(
        func=search,
        name="search",
        description="Search a local synthetic fixture.",
        args_schema=SearchArgs,
    )
    recorder = TraceRecorder("langchain-example")
    handler = LangChainTraceHandler(recorder, [source_tool])

    captured = source_tool.invoke(
        {"query": "FaultWeft demo"},
        config={"callbacks": [handler]},
    )
    trace = recorder.finish()

    replay_tool = make_replay_tool(TraceReplay(trace), source_tool)
    replayed = replay_tool.invoke({"query": "FaultWeft demo"})

    print(f"Captured result: {captured}")
    print(f"Replayed result: {replayed}")
    print(f"Original tool calls: {original_calls}")
    print(f"Capture warnings: {sorted(handler.capture_warnings)}")

    assert captured == replayed
    assert original_calls == 1


if __name__ == "__main__":
    main()
