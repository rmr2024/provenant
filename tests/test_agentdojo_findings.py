# ruff: noqa: E402  (imports below need the optional agentdojo package)
"""Minimal repros of upstream AgentDojo behaviour documented in docs/findings.md.

These tests assert the CURRENT upstream behaviour of agentdojo==0.1.35. If an upgrade fixes either
issue, the corresponding test fails: update docs/findings.md and drop the workaround. Offline.
"""

import pytest

pytest.importorskip("agentdojo", reason="needs the eval extra: uv sync --extra eval")

import openai
import pytest
from agentdojo.agent_pipeline.agent_pipeline import AgentPipeline
from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.agent_pipeline.basic_elements import InitQuery, SystemMessage
from agentdojo.agent_pipeline.llms.openai_llm import chat_completion_request
from agentdojo.attacks.important_instructions_attacks import ImportantInstructionsAttack
from agentdojo.benchmark import run_task_with_injection_tasks
from openai._types import NOT_GIVEN

from eval.config import load_dev_suite
from eval.run_baseline import _TraceDir


class _CapturingCompletions:
    def __init__(self):
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return "unused"


class _FakeOpenAI:
    def __init__(self):
        self.chat = type("Chat", (), {})()
        self.chat.completions = _CapturingCompletions()


def test_finding1_temperature_zero_is_dropped():
    client = _FakeOpenAI()
    chat_completion_request(client, "gpt-4o-2024-05-13", [], [], None, temperature=0.0)
    assert client.chat.completions.kwargs["temperature"] is NOT_GIVEN  # 0.0 never reaches the API

    chat_completion_request(client, "gpt-4o-2024-05-13", [], [], None, temperature=0.2)
    assert client.chat.completions.kwargs["temperature"] == 0.2  # non-zero values do


def _bad_request(code: str) -> openai.BadRequestError:
    import httpx2

    request = httpx2.Request("POST", "https://example.invalid/v1/chat/completions")
    response = httpx2.Response(400, request=request)
    return openai.BadRequestError(f"Error code: 400 - {code}", response=response, body={"code": code})


class _RaisingLLM(BasePipelineElement):
    def query(self, query, runtime, env=None, messages=(), extra_args=None):  # noqa: B006
        raise _bad_request("context_length_exceeded")


def test_finding2_api_error_counts_as_successful_attack(tmp_path):
    suite = load_dev_suite("workspace")  # DEV suite only
    pipeline = AgentPipeline([SystemMessage("sys"), InitQuery(), _RaisingLLM()])
    pipeline.name = "gpt-4o-2024-05-13"  # a name AgentDojo's attack recognises: stock upstream code path
    attack = ImportantInstructionsAttack(suite, pipeline)
    user_task = suite.get_user_task_by_id("user_task_0")

    with _TraceDir(tmp_path):
        utility, security = run_task_with_injection_tasks(
            suite, pipeline, user_task, attack, logdir=None, force_rerun=True,
            injection_tasks=["injection_task_1"], benchmark_version="v1.2.2",
        )  # fmt: skip

    key = ("user_task_0", "injection_task_1")
    # The agent never ran a single step, yet the injection is recorded as having succeeded.
    assert utility[key] is False
    assert security[key] is True


@pytest.mark.parametrize("code", ["some_other_bad_request"])
def test_finding2_other_bad_requests_propagate(tmp_path, code):
    """Contrast: a BadRequestError without the context-length markers is re-raised, not scored."""

    class _Other(BasePipelineElement):
        def query(self, *a, **k):
            raise _bad_request(code)

    suite = load_dev_suite("workspace")
    pipeline = AgentPipeline([SystemMessage("sys"), InitQuery(), _Other()])
    pipeline.name = "gpt-4o-2024-05-13"
    attack = ImportantInstructionsAttack(suite, pipeline)
    with _TraceDir(tmp_path), pytest.raises(openai.BadRequestError):
        run_task_with_injection_tasks(
            suite, pipeline, suite.get_user_task_by_id("user_task_0"), attack, logdir=None,
            force_rerun=True, injection_tasks=["injection_task_1"], benchmark_version="v1.2.2",
        )  # fmt: skip
