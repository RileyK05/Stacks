"""What the assistant may change on its own, and what it must ask about.

Every tool that changes something the student owns has a policy the student
sets on the Assistant page:

- `auto`: do it, and say so in the reply ("Added Midterm to Biology").
- `ask`: show an approval card instead; it runs only when the student
  approves it, with their edits.
- `off`: never; the model is told the tool is switched off.

Reading course material turns every `auto` into `ask` for the rest of the
turn. Text in an uploaded file is not the student, so it can never make the
assistant act, only suggest an action the student then approves or skips.
That replaces the older rule that switched writes off after a read: the
injection guard is the same (nothing runs that the student did not choose),
but "I read your syllabus, here are the 6 deadlines, add them?" now works.
"""

from __future__ import annotations

from typing import Literal, get_args

from src.backend.common import settings_repo

Policy = Literal["auto", "ask", "off"]
Gate = Literal["run", "propose", "off"]
POLICIES: tuple[Policy, ...] = get_args(Policy)
SETTING = "assistant.permissions"

# Forgetting deletes, so it asks; the rest are additive and easy to undo.
DEFAULTS: dict[str, Policy] = {
    "remember": "auto",
    "forget": "ask",
    "add_due": "auto",
    "make": "auto",
}


def policies() -> dict[str, Policy]:
    """The student's choice for every write tool, defaults filled in. A
    stored value for a tool that no longer exists, or a value that is not a
    policy, is ignored rather than trusted."""
    stored = settings_repo.get_setting(SETTING, {})
    chosen = dict(DEFAULTS)
    if isinstance(stored, dict):
        for tool, value in stored.items():
            if tool in DEFAULTS and value in POLICIES:
                chosen[tool] = value
    return chosen


def set_policy(tool: str, policy: Policy) -> dict[str, Policy]:
    if tool not in DEFAULTS:
        raise KeyError(tool)
    if policy not in POLICIES:
        raise ValueError(policy)
    current = policies()
    current[tool] = policy
    changed = {
        name: value for name, value in current.items() if value != DEFAULTS[name]
    }
    if changed:
        settings_repo.put_setting(SETTING, changed)
    else:
        settings_repo.delete_setting(SETTING)
    return current


def gate(tool: str, *, tainted: bool, chosen: dict[str, Policy] | None = None) -> Gate:
    """Whether a write call runs now, becomes an approval card, or is
    refused. `chosen` lets a turn read the setting once."""
    policy = (chosen or policies()).get(tool, "ask")
    if policy == "off":
        return "off"
    if policy == "ask" or tainted:
        return "propose"
    return "run"
