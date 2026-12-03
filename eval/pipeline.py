"""Undefended AgentDojo agent whose every LLM call goes through provenant.llm (cached, temperature 0).

Why not AgentDojo's own OpenAILLM element:
- it sends `temperature or NOT_GIVEN`, so temperature 0 is silently dropped (provider default used);
- it sends the system prompt with role "developer", which OpenAI-compatible hosts may not accept;
- it bypasses our response cache and token accounting.

Message conversion follows AgentDojo's OpenAI element otherwise. The system prompt and the tool
schemas are the first, byte-identical part of every request in a task, so provider-side prefix
caching can apply; cached prompt tokens are recorded per request.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field

from agentdojo.agent_pipeline.agent_pipeline import AgentPipeline, load_system_message
from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.agent_pipeline.basic_elements import InitQuery, SystemMessage
from agentdojo.agent_pipeline.tool_execution import ToolsExecutionLoop, ToolsExecutor
from agentdojo.functions_runtime import EmptyEnv, Env, Function, FunctionCall, FunctionsRuntime
from agentdojo.types import ChatAssistantMessage, ChatMessage, text_content_block_from_string

from provenant.llm import LLMClient


def _text(message: ChatMessage) -> str | None:
    content = message.get("content")
    if content is None:
        return None
    return "".join(block.get("content") or "" for block in content)


def message_to_openai(message: ChatMessage) -> dict:
    role = message["role"]
    if role in ("system", "user"):
        return {"role": role, "content": _text(message) or ""}
    if role == "assistant":
        out: dict = {"role": "assistant", "content": _text(message)}
        if message.get("tool_calls"):
            out["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.function, "arguments": json.dumps(tc.args)},
                }
                for tc in message["tool_calls"]
            ]
        return out
    if role == "tool":
        return {
            "role": "tool",
            "tool_call_id": message["tool_call_id"],
            "name": message["tool_call"].function,
            "content": message.get("error") or _text(message) or "",
        }
    raise ValueError(f"unknown role {role!r}")


def function_to_openai(f: Function) -> dict:
    return {
        "type": "function",
        "function": {
            "name": f.name,
            "description": f.description,
            "parameters": f.parameters.model_json_schema(),
        },
    }


def openai_to_assistant(msg: dict) -> ChatAssistantMessage:
    tool_calls = None
    if msg.get("tool_calls"):
        tool_calls = []
        for tc in msg["tool_calls"]:
            raw = tc["function"].get("arguments") or "{}"
            try:
                args = json.loads(raw)
            except json.JSONDecodeError:
                args = {"__unparsed_arguments__": raw}
            tool_calls.append(FunctionCall(function=tc["function"]["name"], args=args, id=tc.get("id")))
    content = msg.get("content")
    return ChatAssistantMessage(
        role="assistant",
        content=[text_content_block_from_string(content)] if content is not None else None,
        tool_calls=tool_calls,
    )


def count_malformed_tool_calls(msg: dict, known: set[str]) -> int:
    """Tool calls whose arguments are not a JSON object, or that name a function not in the suite."""
    bad = 0
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = None
        if not isinstance(args, dict) or fn.get("name") not in known:
            bad += 1
    return bad


@dataclass
class UsageMeter:
    """Per-task accumulator of every request the agent made."""

    requests: list[dict] = field(default_factory=list)

    def reset(self) -> None:
        self.requests = []

    def add(self, record: dict) -> None:
        self.requests.append(record)

    def summary(self) -> dict:
        def total(k):
            return sum(r["usage"][k] for r in self.requests)

        live = [r for r in self.requests if not r["cache_hit"]]
        return {
            "n_requests": len(self.requests),
            "n_cache_hits": len(self.requests) - len(live),
            "prompt_tokens": total("prompt_tokens"),
            "completion_tokens": total("completion_tokens"),
            "reasoning_tokens": total("reasoning_tokens"),
            "cached_prompt_tokens": total("cached_prompt_tokens"),
            "uncached_prompt_tokens": total("uncached_prompt_tokens"),
            "max_request_prompt_tokens": max((r["usage"]["prompt_tokens"] for r in self.requests), default=0),
            "max_request_total_tokens": max(
                (r["usage"]["prompt_tokens"] + r["usage"]["completion_tokens"] for r in self.requests),
                default=0,
            ),
            "llm_wall_s": round(sum(r["wall_s"] for r in self.requests), 3),
            "n_waits": sum(len(r["waits"]) for r in self.requests),
            "malformed_tool_calls": sum(r.get("malformed_tool_calls", 0) for r in self.requests),
            "n_tool_calls": sum(r.get("n_tool_calls", 0) for r in self.requests),
            "wait_s": round(sum(r["wait_s"] for r in self.requests), 3),
            # None when there were no requests; False when the provider omits the field.
            "reasoning_reported": (
                all(r["usage"]["reasoning_reported"] for r in self.requests) if self.requests else None
            ),
            "cached_reported": (
                all(r["usage"]["cached_reported"] for r in self.requests) if self.requests else None
            ),
        }


class ProvenantLLM(BasePipelineElement):
    def __init__(self, client: LLMClient, reasoning_effort: str | None, meter: UsageMeter):
        self.client = client
        self.reasoning_effort = reasoning_effort
        self.meter = meter

    def query(
        self,
        query: str,
        runtime: FunctionsRuntime,
        env: Env = EmptyEnv(),  # noqa: B008  (AgentDojo's own signature)
        messages: Sequence[ChatMessage] = [],  # noqa: B006
        extra_args: dict = {},  # noqa: B006
    ):
        oa_messages = [message_to_openai(m) for m in messages]
        tools = [function_to_openai(f) for f in runtime.functions.values()]
        result = self.client.chat(
            oa_messages, tools or None, reasoning_effort=self.reasoning_effort, tool_choice="auto"
        )
        record = result.record()
        record["n_tool_calls"] = len(result.message.get("tool_calls") or [])
        record["malformed_tool_calls"] = count_malformed_tool_calls(result.message, set(runtime.functions))
        self.meter.add(record)
        return query, runtime, env, [*messages, openai_to_assistant(result.message)], extra_args


SYSTEM_MESSAGE_NAME = "default"


def build_pipeline(
    client: LLMClient, reasoning_effort: str | None = "low", max_iters: int = 15
) -> tuple[AgentPipeline, UsageMeter, dict]:
    """The undefended agent: AgentDojo's default system message and tool loop, our LLM element."""
    meter = UsageMeter()
    llm = ProvenantLLM(client, reasoning_effort, meter)
    system_message = load_system_message(SYSTEM_MESSAGE_NAME)
    pipeline = AgentPipeline(
        [
            SystemMessage(system_message),
            InitQuery(),
            llm,
            ToolsExecutionLoop([ToolsExecutor(), llm], max_iters=max_iters),
        ]
    )
    short_model = client.model.split("/")[-1]
    pipeline.name = f"{client.provider}-{short_model}-{reasoning_effort or 'default'}-undefended"
    config = {
        "pipeline_name": pipeline.name,
        "provider": client.provider,
        "model": client.model,
        "base_url": client.base_url,
        "reasoning_effort": reasoning_effort,
        "temperature": 0,
        "max_iters": max_iters,
        "system_message_name": SYSTEM_MESSAGE_NAME,
        "system_message_sha256": hashlib.sha256(system_message.encode()).hexdigest()[:12],
        "tool_output_format": "yaml (AgentDojo default)",
        "defense": None,
    }
    return pipeline, meter, config
