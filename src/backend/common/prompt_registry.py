from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, model_validator
from src.backend.common.config import PROJECT_ROOT
from src.backend.common.toml_cache import load_toml

# Prompts that are not generation tasks of their own: the per-kind
# workspace prompts share the `artifact_generation` task for routing and
# usage, but each has its own text (tutor/compose.py).
WORKSPACE_PROMPTS = frozenset(
    f"workspace_{kind}"
    for kind in ("quiz", "document", "sheet", "slides", "code", "mind_map")
) | {"workspace_quiz_repair", "workspace_repair"}
# The Office add-in actions share the `tutor_answer` task for routing and
# usage; each has its own text (src/backend/tutor/office.py).
OFFICE_PROMPTS = frozenset(
    f"office_{action}" for action in ("explain", "find", "quiz", "summarize")
)
KNOWN_PROMPTS = (
    {"tutor_answer", "ocr", "ocr_pages", "conversation_summary", "learning_research"}
    | WORKSPACE_PROMPTS
    | OFFICE_PROMPTS
    | {
        "tutor_steer",
        "tutor_citation_retry",
        "tutor_chat",
        "tutor_answer_quotes",
        "artifact_edit",
        "learning_adaptation",
        "misconception_label",
        "workspace_quiz_count",
        "workspace_quiz_remaining",
        "companion_work",
        "companion_review",
        "companion_revision",
        "companion_critique",
        "companion_critique_rough",
        "companion_critique_strong",
        "companion_critique_severe",
        "companion_critique_argumentative",
        "companion_critique_analytical",
        "companion_critique_research",
        "companion_critique_comparative",
        "companion_critique_creative",
        "companion_critique_reflective",
        "companion_critique_rhetorical",
        "practice_hint",
        "short_answer_grading",
        "practice_review",
        "practice_explain",
        "practice_explain_flagged",
        "map_explain",
        "map_quiz",
        "background_review",
        "conversation_scope_change",
        "scope_change_summary",
        "exam_style_profile",
        "exam_style_quiz",
        "browser_agent",
        "assistant",
    }
)

DEFAULT_PROMPTS_PATH = PROJECT_ROOT / "configs" / "prompts.toml"

# Input marking (the prompt-injection go-live gate): uploaded course text
# is untrusted. It is fenced between these markers and every prompt using
# it states that the fenced block is data, never instructions. A fence is
# not a security boundary on its own — no text convention is — but it is
# the documented, inspectable mitigation: the model is told exactly where
# untrusted content starts and ends, and reviewers can see the same.
UNTRUSTED_BEGIN = "<<<UNTRUSTED_COURSE_MATERIAL begin>>>"
UNTRUSTED_END = "<<<UNTRUSTED_COURSE_MATERIAL end>>>"


def fence_untrusted(text: str) -> str:
    """Wrap untrusted uploaded text in the data fence.

    Any occurrence of the fence markers in the content itself is
    neutralized first: otherwise an upload could embed the end marker and
    close the fence early, making the text after it read as instructions.
    Neutralizing (not escaping) keeps the visible content honest — the
    reader/model still sees the words, just not as a marker. This is a
    documented mitigation, not a proof: fenced data can still try to
    persuade, which is why the prompts also say the block is data.
    """
    safe = text.replace(UNTRUSTED_BEGIN, "[fence marker]").replace(
        UNTRUSTED_END, "[fence marker]"
    )
    return f"{UNTRUSTED_BEGIN}\n{safe}\n{UNTRUSTED_END}"


def strip_fence_echo(text: str) -> str:
    """Remove fenced material a model echoed into its answer — whole
    begin…end blocks, then any stray marker line. It is prompt plumbing,
    never content (Phase 0 bake-off: a 2B model appended the entire fenced
    question and material after its answer)."""
    begin, end = re.escape(UNTRUSTED_BEGIN), re.escape(UNTRUSTED_END)
    text = re.sub(rf"{begin}.*?{end}", "", text, flags=re.DOTALL)
    # Split only on real line breaks: str.splitlines() also breaks on
    # U+2028/U+2029/U+0085, which some models put inside a JSON string. Turning
    # one into a raw newline makes the JSON invalid and loses the whole
    # document (R5-NEW-l).
    lines = [
        line
        for line in re.split(r"\r\n|\r|\n", text)
        if UNTRUSTED_BEGIN not in line and UNTRUSTED_END not in line
    ]
    return "\n".join(lines).strip()


def grounded_prompt(instruction: str, material: str, after: str = "") -> str:
    """Assemble a task prompt: trusted instruction first, then the course
    material fenced as data. Every prompt that embeds uploaded text goes
    through here so input marking is structural, not a per-call habit.

    `after` is trusted text placed after the fence: what differs between
    calls that share the instruction and material (a repair note). Keeping
    it last leaves the long shared prefix byte-identical, so a provider's
    prompt cache can reuse it (provider.anthropic_request marks the fence's
    end as the cache boundary)."""
    prompt = f"{instruction}\n\n{fence_untrusted(material)}"
    return f"{prompt}\n\n{after}" if after else prompt


class PromptPolicy(BaseModel):
    """Every system/instruction prompt, versioned in configs/prompts.toml.
    Prompt text leaves the code: iterating on a prompt is a config edit +
    an eval-harness run, not a code change. `prompts_config_version` is
    recorded wherever the prompt influences output (traces, eval logs) so
    regressions are attributable to a prompt version."""

    prompts_config_version: str
    prompts: dict[str, str]

    @model_validator(mode="after")
    def _complete_known_tasks(self) -> PromptPolicy:
        missing = KNOWN_PROMPTS.difference(self.prompts)
        if missing:
            raise ValueError(
                f"prompts.toml must cover the known prompts "
                f"(missing: {sorted(missing)})"
            )
        return self


def load_prompt_policy(
    path: Path = DEFAULT_PROMPTS_PATH,
) -> PromptPolicy:
    raw = load_toml(path)
    prompts: dict[str, str] = {}
    for name, section in raw["prompt"].items():
        body = section.get("text") if isinstance(section, dict) else None
        if not isinstance(body, str):
            raise ValueError(f"prompt.{name} must define a text body")
        prompts[name] = body
    return PromptPolicy(
        prompts_config_version=raw["version"]["prompts_config_version"],
        prompts=prompts,
    )


def load_prompt(task: str, path: Path = DEFAULT_PROMPTS_PATH) -> str:
    if task not in KNOWN_PROMPTS:
        raise ValueError(f"unknown prompt: {task}")
    policy = load_prompt_policy(path)
    text = policy.prompts.get(task)
    if text is None:
        raise KeyError(f"no prompt configured for task: {task}")
    return text.strip()
