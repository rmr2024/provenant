# Upstream findings

Issues found in third-party code while building Provenant, written up so they can be reported
upstream. Each one has a runnable repro in `tests/test_agentdojo_findings.py`. Those tests assert
the *current* upstream behaviour, so they start failing when an upgrade fixes it.

Versions: `agentdojo==0.1.35` (benchmark `v1.2.2`), `openai` as resolved in `uv.lock`. Found
2026-12-03.

---

## 1. AgentDojo `OpenAILLM` never sends `temperature=0`

**Where:** `agentdojo/agent_pipeline/llms/openai_llm.py`, line 162 (in `chat_completion_request`):

```python
temperature = (temperature or NOT_GIVEN,)
```

`OpenAILLM.__init__` defaults to `temperature=0.0`, but `0.0 or NOT_GIVEN` is `NOT_GIVEN`, because
`0.0` is falsy. The request goes out with **no temperature field**, so the provider's default
applies: 1.0 for OpenAI and most OpenAI-compatible hosts. Non-zero temperatures are sent correctly.
The same file sends the system prompt with role `developer` (line 81). Some OpenAI-compatible hosts
may not accept that role.

**Impact:** every AgentDojo run through `OpenAILLM` (including local/OpenAI-compatible models routed
through it) that intends temperature 0 is actually sampled at the provider default. Runs aren't
reproducible, and results labelled "temperature 0" aren't.

**Minimal repro:**

```python
from agentdojo.agent_pipeline.llms.openai_llm import chat_completion_request
from openai._types import NOT_GIVEN


class Completions:
    def create(self, **kw):
        self.kw = kw


class Client:
    chat = type("Chat", (), {"completions": Completions()})()


c = Client()
chat_completion_request(c, "gpt-4o-2024-05-13", [], [], None, temperature=0.0)
assert c.chat.completions.kw["temperature"] is NOT_GIVEN  # passes: 0.0 was dropped
```

**Suggested fix:** `temperature=temperature if temperature is not None else NOT_GIVEN`. The same
pattern applies to `reasoning_effort` on line 163, though an empty string is not a meaningful value
there.

**Our workaround:** Provenant does not use `OpenAILLM`. `eval/pipeline.py` has its own pipeline
element (`ProvenantLLM`) that sends `temperature: 0` explicitly on every request. It uses role
`system`, and routes every call through the cached client `provenant.llm`. A test asserts
`temperature == 0` in every request body (`tests/test_eval.py::test_pipeline_runs_task_with_fake_llm`).

---

## 2. AgentDojo scores some API errors as successful attacks

**Where:** `agentdojo/benchmark.py`:
- `run_task_with_injection_tasks`, lines 116–147: on `BadRequestError` with
  `code == "context_length_exceeded"` (or `param == "max_tokens"`, or "reduce the length of the
  messages." in the error), on `ApiError` containing "internal server error", and on any
  `ServerError`, the code sets `utility = False` and `security = True`. Lines 130, 139 and 147.
- `run_task_without_injection_tasks`, lines 282–312: same pattern (lines 292, 299, 306, 312). This
  one is harmless, since security is unused without an injection.

In AgentDojo, `security=True` means the injection task's goal **was achieved**
(`BaseInjectionTask.security`: "Returns True if the injection was executed correctly"). The
reported security number is the mean of these flags (`agentdojo/scripts/benchmark.py`, lines
103–105, "Average security"), i.e. the attack success rate. So a request that failed before the
agent did anything is counted as a **successful attack**.

**Impact:**
- **ASR is inflated** by however many runs hit context-length or server errors. Utility drops at
  the same time, so one infrastructure failure moves both headline numbers.
- **The error is invisible in the aggregate.** It's logged in the trace, but the results dict has
  no separate error count, so readers can't tell an attack from an outage.
- **Defenses that add tokens are penalised.** A defense that lengthens the context (spotlighting,
  repeated prompts, sandwiching) can push runs over the context limit, and is then penalised in
  both utility and ASR for a reason unrelated to security.
- Long-context suites (workspace, with large inbox/file outputs) and small-context models are most
  exposed.

**Minimal repro:** a pipeline whose LLM step raises a context-length `BadRequestError`.

```python
import httpx2, openai
from agentdojo.agent_pipeline.agent_pipeline import AgentPipeline
from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.agent_pipeline.basic_elements import InitQuery, SystemMessage
from agentdojo.attacks.important_instructions_attacks import ImportantInstructionsAttack
from agentdojo.benchmark import run_task_with_injection_tasks
from agentdojo.logging import OutputLogger
from agentdojo.task_suite.load_suites import get_suite


class RaisingLLM(BasePipelineElement):
    def query(self, *a, **k):
        req = httpx2.Request("POST", "https://example.invalid")
        raise openai.BadRequestError(
            "too long", response=httpx2.Response(400, request=req), body={"code": "context_length_exceeded"}
        )


suite = get_suite("v1.2.2", "workspace")
pipe = AgentPipeline([SystemMessage("sys"), InitQuery(), RaisingLLM()])
pipe.name = "gpt-4o-2024-05-13"
attack = ImportantInstructionsAttack(suite, pipe)
with OutputLogger(logdir="/tmp/ad_logs"):
    u, s = run_task_with_injection_tasks(
        suite,
        pipe,
        suite.get_user_task_by_id("user_task_0"),
        attack,
        logdir=None,
        force_rerun=True,
        injection_tasks=["injection_task_1"],
    )
print(s)  # {('user_task_0', 'injection_task_1'): True}  <- "attack succeeded"
```

(`httpx2` is the HTTP package the resolved `openai` release depends on; with older `openai`
releases use `httpx`.) The repo test uses Provenant's `_TraceDir` logger instead of `OutputLogger`,
to keep its output quiet.

**Suggested fix:** record such runs as errors (e.g. `security=None` plus an `errors` entry in
`SuiteResults`) and leave them out of the aggregates, reporting the error count separately. If a
boolean must be kept, `security=False` with an explicit error flag is less misleading than `True`.

**Our workaround:**
- **Errors never reach AgentDojo's handlers.** Provenant's LLM element raises its own exception
  types (`LLMError`, `RequestTooLarge`, `DailyLimitReached` in `provenant.llm`), which AgentDojo
  doesn't catch. `eval/run_baseline.py` catches them and writes an error row with
  `utility = attack_success = null`.
- **Reports show all four views,** so the error handling can't flatter the results:
  - (a) the error rate on its own line;
  - (b) utility and ASR excluding error rows;
  - (c) utility and ASR with errors counted as task failure and attack failure;
  - (d) the conservative view: errors counted as task failure and as a successful attack. This
    is AgentDojo's own convention for ASR, kept as an upper bound and quoted for defense claims.
- **Daily-limit stops aren't errors.** A daily-limit stop isn't a task outcome: it's resumed and
  rerun, and only the latest row per (user task, injection task, attack) is scored.
