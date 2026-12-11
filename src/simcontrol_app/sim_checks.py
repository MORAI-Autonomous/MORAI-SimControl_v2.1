"""Small checks run before SimControl starts driving something."""
from __future__ import annotations

from typing import Any, Callable, Dict

from simcontrol_app import log_store

CLIENT_STEPPING_NOTE = ("시간 설정이 Fixed + client stepping 이라 시뮬레이터가 StepSimulation 없이는 진행하지 "
                        "않습니다 (위치 이동 · 상태 갱신이 멈춰 시간 초과). 상단 [설정] 에서 client stepping 을 "
                        "끄고 다시 재생하세요.")


def client_stepping(call: Callable[..., Dict[str, Any]]) -> bool:
    try:
        return bool(call("GetTimeMode").get("config", {}).get("client_stepping", False))
    except Exception:
        return False


def refuse_if_client_stepping(call: Callable[..., Dict[str, Any]], source: str, what: str) -> bool:
    """True (and a log line) when the run waits for StepSimulation, so `what` cannot run on its own."""
    if client_stepping(call):
        log_store.warn(source, f"{what}: {CLIENT_STEPPING_NOTE}")
        return True
    return False
