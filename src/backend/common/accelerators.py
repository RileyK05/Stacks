"""Where the in-process encoders run: a GPU when one works, else the CPU.

Order of preference, among what the installed ONNX Runtime build offers:

1. A vendor runtime: CUDA (NVIDIA), or MIGraphX / ROCm (AMD). These exist
   only in builds made for them (`onnxruntime-gpu`, AMD's Linux builds),
   which need the vendor's own libraries, so the app does not ship them;
   a developer environment that has one uses it.
2. DirectML, in the Windows build (Windows ML). It runs on any DirectX 12
   GPU, so Intel Arc, AMD Radeon and NVIDIA GeForce are all covered by the
   one package the app ships. It is used only when Windows lists a hardware
   GPU for it: DirectML also runs on the software rasterizer, which is
   slower than the CPU path.
3. The CPU.

A GPU is trusted only after its output has matched the CPU's on fixed
probe inputs. The verdict is kept per provider, device, ONNX Runtime
version and model, so the comparison runs once, not at every load; a
failure is retried after a week or an update. `encoders` owns the sessions
and the probes; this module decides and remembers.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.backend.common.config import get_settings

logger = logging.getLogger(__name__)

CPU = "CPUExecutionProvider"
DIRECTML = "DmlExecutionProvider"
GPU_PROVIDERS = (
    "CUDAExecutionProvider",
    "MIGraphXExecutionProvider",
    "ROCMExecutionProvider",
    DIRECTML,
)
RETRY_FAILED_AFTER_SECONDS = 7 * 24 * 3600

_LOCK = threading.Lock()
# Set when a GPU failed while running: later sessions in this process stay
# on the CPU instead of failing the same way again.
_GPU_FAILED_THIS_RUN = False


@dataclass(frozen=True)
class Placement:
    provider: str
    device: str

    @property
    def on_gpu(self) -> bool:
        return self.provider != CPU


CPU_PLACEMENT = Placement(CPU, "CPU")


def candidates(
    *,
    available: Callable[[], list[str]] | None = None,
    devices: Callable[[], list[Any]] | None = None,
    preference: str = "high_performance",
    include_stopped: bool = False,
) -> list[Placement]:
    """GPU placements to try, best first. Empty when this run already saw a
    GPU fail, unless `include_stopped` (the Settings readout lists them)."""
    if _GPU_FAILED_THIS_RUN and not include_stopped:
        return []
    import onnxruntime as ort

    offered = set((available or ort.get_available_providers)())
    listed = _hardware_gpus(devices or getattr(ort, "get_ep_devices", None))
    found: list[Placement] = []
    for provider in GPU_PROVIDERS:
        if provider not in offered:
            continue
        gpus = listed.get(provider, [])
        if provider == DIRECTML:
            if not gpus:
                continue  # no hardware GPU listed: software rendering only
            found.append(Placement(provider, _pick(gpus, preference)))
        else:
            name = (
                _pick(gpus, preference)
                if gpus
                else provider.removesuffix("ExecutionProvider")
            )
            found.append(Placement(provider, name))
    return found


def _hardware_gpus(
    devices: Callable[[], list[Any]] | None,
) -> dict[str, list[dict[str, str]]]:
    """{provider: [device metadata]} for hardware GPUs, from Windows ML's
    device list. Builds without the list report nothing."""
    if devices is None:
        return {}
    found: dict[str, list[dict[str, str]]] = {}
    try:
        for entry in devices():
            hardware = entry.device
            if "GPU" not in str(hardware.type):
                continue
            metadata = {str(k): str(v) for k, v in dict(hardware.metadata).items()}
            metadata.setdefault("Description", str(hardware.vendor))
            found.setdefault(str(entry.ep_name), []).append(metadata)
    except Exception:  # noqa: BLE001 - discovery is best effort
        logger.debug("could not list execution provider devices", exc_info=True)
        return {}
    return found


def _pick(gpus: list[dict[str, str]], preference: str) -> str:
    """The device DirectML's performance preference will choose: Windows'
    high-performance order, or an integrated GPU for minimum power."""
    if preference == "minimum_power":
        integrated = [gpu for gpu in gpus if gpu.get("Discrete") == "0"]
        gpus = integrated or gpus
    else:
        gpus = sorted(
            gpus, key=lambda gpu: int(gpu.get("DxgiHighPerformanceIndex", 99))
        )
    return gpus[0].get("Description", "GPU")


def provider_options(provider: str, preference: str) -> dict[str, str]:
    if provider == DIRECTML:
        return {"device_filter": "gpu", "performance_preference": preference}
    return {}


def gpu_failed() -> None:
    global _GPU_FAILED_THIS_RUN
    _GPU_FAILED_THIS_RUN = True


def gpu_failed_this_run() -> bool:
    return _GPU_FAILED_THIS_RUN


RUNTIME_NAMES = {
    "CUDAExecutionProvider": "CUDA",
    "MIGraphXExecutionProvider": "MIGraphX",
    "ROCMExecutionProvider": "ROCm",
    DIRECTML: "DirectML",
    CPU: "CPU",
}


def runtime_name(provider: str) -> str:
    return RUNTIME_NAMES.get(provider, provider.removesuffix("ExecutionProvider"))


def failure_detail(placement: Placement, model: str) -> str:
    """Why the last check of this device failed, or "" (for the readout)."""
    try:
        entry = json.loads(_verdicts_path().read_text(encoding="utf-8")).get(
            _key(placement, model)
        )
    except (OSError, ValueError):
        return ""
    return str(entry.get("detail", "")) if isinstance(entry, dict) else ""


def reset_for_tests() -> None:
    global _GPU_FAILED_THIS_RUN
    _GPU_FAILED_THIS_RUN = False


def _verdicts_path() -> Path:
    return Path(get_settings().data_dir) / "models" / "encoders" / "devices.json"


def _key(placement: Placement, model: str) -> str:
    import onnxruntime as ort

    return f"{placement.provider}|{placement.device}|{ort.__version__}|{model}"


def verdict(placement: Placement, model: str) -> bool | None:
    """True or False once checked; None when it must be (re)checked."""
    try:
        entry = json.loads(_verdicts_path().read_text(encoding="utf-8")).get(
            _key(placement, model)
        )
    except (OSError, ValueError):
        return None
    if not isinstance(entry, dict) or not isinstance(entry.get("ok"), bool):
        return None
    if not entry["ok"] and time.time() - float(entry.get("at", 0)) > (
        RETRY_FAILED_AFTER_SECONDS
    ):
        return None
    return bool(entry["ok"])


def remember(placement: Placement, model: str, ok: bool, detail: str = "") -> None:
    path = _verdicts_path()
    with _LOCK:
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(current, dict):
                current = {}
        except (OSError, ValueError):
            current = {}
        current[_key(placement, model)] = {
            "ok": ok,
            "at": time.time(),
            "detail": detail[:300],
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            partial = path.with_name(path.name + ".part")
            partial.write_text(json.dumps(current, indent=1), encoding="utf-8")
            partial.replace(path)
        except OSError:
            logger.warning("could not record the encoder device check", exc_info=True)
