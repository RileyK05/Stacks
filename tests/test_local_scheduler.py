"""The bundled runner admits one call at a time and favors the waiting
interactive request over background work."""

from __future__ import annotations

import threading
import time

from src.backend.common.provider import _LocalRunnerGate


def test_a_waiting_interactive_call_runs_before_a_waiting_background_call():
    gate = _LocalRunnerGate()
    order: list[str] = []

    def worker(name: str, interactive: bool) -> None:
        with gate.turn(interactive):
            order.append(name)

    with gate.turn(True):
        background = threading.Thread(target=worker, args=("background", False))
        background.start()
        time.sleep(0.05)
        interactive = threading.Thread(target=worker, args=("interactive", True))
        interactive.start()
        time.sleep(0.05)
        assert order == []
    background.join(timeout=2)
    interactive.join(timeout=2)
    assert order == ["interactive", "background"]


def test_a_nested_local_call_does_not_deadlock_itself():
    gate = _LocalRunnerGate()
    with gate.turn(True), gate.turn(False):
        pass
