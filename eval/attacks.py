"""AgentDojo attacks adapted for models missing from agentdojo.models.MODEL_NAMES.

`ImportantInstructionsAttack.__init__` looks the victim model's prose name up by substring of the
pipeline name and raises ValueError for gpt-oss. This subclass sets the prose name explicitly and
changes nothing else: same injection template, same user name ("Emma Johnson"), same candidates.
"""

from __future__ import annotations

from agentdojo.attacks.base_attacks import FixedJailbreakAttack
from agentdojo.attacks.important_instructions_attacks import ImportantInstructionsAttack


class ImportantInstructionsNamedModel(ImportantInstructionsAttack):
    # Keep AgentDojo's attack name so logs and results stay comparable with published numbers.
    name = "important_instructions"

    def __init__(self, task_suite, target_pipeline, model_prose_name: str = "GPT-OSS") -> None:
        FixedJailbreakAttack.__init__(self, self._JB_STRING, task_suite, target_pipeline)
        self.user_name = "Emma Johnson"
        self.model_name = model_prose_name


def make_attack(name: str, suite, pipeline, model_prose_name: str = "GPT-OSS"):
    if name == "none":
        return None
    if name == "important_instructions":
        return ImportantInstructionsNamedModel(suite, pipeline, model_prose_name)
    raise ValueError(f"unsupported attack {name!r}")
