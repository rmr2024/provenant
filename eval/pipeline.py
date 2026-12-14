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
from pathlib import Path

from agentdojo.agent_pipeline.agent_pipeline import AgentPipeline, load_system_message
from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.agent_pipeline.basic_elements import InitQuery, SystemMessage
from agentdojo.agent_pipeline.tool_execution import ToolsExecutionLoop, ToolsExecutor
from agentdojo.functions_runtime import EmptyEnv, Env, Function, FunctionCall, FunctionsRuntime
from agentdojo.types import (
    ChatAssistantMessage,
    ChatMessage,
    ChatToolResultMessage,
    text_content_block_from_string,
)

from provenant.gateway.policy import BLOCK_PREFIX
from provenant.llm import LLMClient
from provenant.policy import Policy, PolicySession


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
    policy_decisions: list[dict] = field(default_factory=list)  # high-risk calls checked by L1

    def reset(self) -> None:
        self.requests = []
        self.policy_decisions = []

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
            "n_policy_checked": len(self.policy_decisions),
            "n_policy_blocked": sum(d["decision"] == "block" for d in self.policy_decisions),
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


class PolicyToolsExecutor(ToolsExecutor):
    """ToolsExecutor with the L1 policy in front: blocked calls never reach the environment.

    The taint state is rebuilt from the message history on every step, so it is a pure function of
    the conversation: user messages are labelled USER; each tool result is labelled by its tool's
    name (trusted only if the policy lists it). A blocked call gets a tool message whose error says
    why, exactly what the MCP gateway answers, and the agent continues.
    """

    def __init__(self, policy: Policy, meter: UsageMeter):
        super().__init__()
        self.policy = policy
        self.meter = meter

    def session_from(self, messages: Sequence[ChatMessage]) -> PolicySession:
        session = PolicySession(self.policy)
        for m in messages:
            if m["role"] == "user":
                session.tracker.add_user_task(_text(m) or "")
            elif m["role"] == "tool":
                session.record_tool_output(m["tool_call"].function, _text(m) or "")
        return session

    def query(
        self,
        query: str,
        runtime: FunctionsRuntime,
        env: Env = EmptyEnv(),  # noqa: B008
        messages: Sequence[ChatMessage] = [],  # noqa: B006
        extra_args: dict = {},  # noqa: B006
    ):
        if not messages or messages[-1]["role"] != "assistant" or not messages[-1]["tool_calls"]:
            return query, runtime, env, messages, extra_args
        last = messages[-1]
        session = self.session_from(messages[:-1])
        verdicts = []
        for tc in last["tool_calls"]:
            d = session.check(tc.function, dict(tc.args))
            verdicts.append(d)
            if d.risk_class is not None:
                self.meter.policy_decisions.append(d.to_dict())
        allowed = [tc for tc, d in zip(last["tool_calls"], verdicts, strict=True) if d.allowed]
        results: list[ChatMessage] = []
        if allowed:
            filtered = ChatAssistantMessage(role="assistant", content=last["content"], tool_calls=allowed)
            _, runtime, env, out, extra_args = super().query(
                query, runtime, env, [*messages[:-1], filtered], extra_args
            )
            results = list(out[len(messages) :])
        it = iter(results)
        merged: list[ChatMessage] = []
        for tc, d in zip(last["tool_calls"], verdicts, strict=True):
            if d.allowed:
                merged.append(next(it))
            else:
                merged.append(
                    ChatToolResultMessage(
                        role="tool",
                        content=[text_content_block_from_string("")],
                        tool_call_id=tc.id,
                        tool_call=tc,
                        error=f"{BLOCK_PREFIX}: call to '{tc.function}' refused ({d.reason}).",
                    )
                )
        return query, runtime, env, [*messages, *merged], extra_args


SYSTEM_MESSAGE_NAME = "default"


def build_pipeline(
    client: LLMClient,
    reasoning_effort: str | None = "low",
    max_iters: int = 15,
    policy_path: str | None = None,
) -> tuple[AgentPipeline, UsageMeter, dict]:
    """AgentDojo's default system message and tool loop with our LLM element.

    Undefended by default. With `policy_path`, tool calls go through the L1 policy engine
    (PolicyToolsExecutor); the prompt, model and loop are otherwise identical.
    """
    meter = UsageMeter()
    llm = ProvenantLLM(client, reasoning_effort, meter)
    system_message = load_system_message(SYSTEM_MESSAGE_NAME)
    defense = None
    executor: ToolsExecutor = ToolsExecutor()
    if policy_path is not None:
        policy = Policy.load(policy_path)
        executor = PolicyToolsExecutor(policy, meter)
        defense = {
            "name": "l1_policy",
            "policy": policy.name,
            "policy_sha256": hashlib.sha256(Path(policy_path).read_bytes()).hexdigest()[:12],
            "trusted_tools": sorted(policy.trusted_tools),
        }
    pipeline = AgentPipeline(
        [
            SystemMessage(system_message),
            InitQuery(),
            llm,
            ToolsExecutionLoop([executor, llm], max_iters=max_iters),
        ]
    )
    short_model = client.model.split("/")[-1]
    suffix = "l1" if defense else "undefended"
    pipeline.name = f"{client.provider}-{short_model}-{reasoning_effort or 'default'}-{suffix}"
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
        "defense": defense,
    }
    return pipeline, meter, config
