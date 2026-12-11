"""SimControl advancing a client-stepping run itself.

With the time mode FIXED + client_stepping the simulator moves only on StepSimulation. When a SimControl
function that needs the run to move starts in that mode (Path Follow, Chaser, replay, recording), the
stepper takes over: on its own connection it sends StepSimulation at target_fps x target_rtf steps per
second while the scenario plays. Its own connection, so a call that answers only after the next step
(SetEntityTransform) on the main connection does not block the steps.

The user can turn it off in the top bar when another client does the stepping. A function that steps
by itself (control replay, one row per step) holds the stepper while it runs.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, Optional

from simcontrol_app import log_store
from transport import proto_client
from utils import ui_queue


class Stepper:
    def __init__(self, address: Callable[[], tuple]) -> None:
        self._address = address
        self.enabled = False            # the user's switch (turned on by ensure())
        self.client_stepping = False    # from GetTimeMode
        self.playing = False            # scenario state
        self.steps_per_sec = 50.0
        self._holds = 0
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._quit = threading.Event()
        self.steps = 0
        self.error = ""

    # ---- inputs ---------------------------------------------------------------------------

    def on_status(self, status: Dict[str, Any], tm: Dict[str, Any]) -> None:
        cfg = tm.get("config") or {}
        self.client_stepping = cfg.get("mode") == "TIME_MODE_FIXED" and bool(cfg.get("client_stepping"))
        fps = float(cfg.get("target_fps") or 50)
        rtf = float(cfg.get("target_rtf") or 1.0)
        self.steps_per_sec = max(1.0, fps * rtf)
        self.playing = status.get("state") == "SCENARIO_STATE_PLAYING"
        self._kick()

    def set_enabled(self, on: bool) -> None:
        self.enabled = on
        log_store.info("스텝", "SimControl 이 스텝을 진행합니다" if on else "SimControl 스텝 진행을 껐습니다 (외부 클라이언트가 진행)")
        self._kick()

    def ensure(self, call: Callable[..., Dict[str, Any]], what: str) -> None:
        """Called when `what` starts: in a client-stepping run, take over the stepping."""
        try:
            cfg = call("GetTimeMode").get("config", {})
        except Exception:
            return
        self.client_stepping = cfg.get("mode") == "TIME_MODE_FIXED" and bool(cfg.get("client_stepping"))
        if self.client_stepping and not self.enabled:
            self.enabled = True
            log_store.warn("스텝", f"{what}: 시뮬레이터가 client stepping 이라 SimControl 이 스텝을 진행합니다 "
                                  "(외부 클라이언트가 스텝을 보내고 있다면 상단 스텝 버튼으로 끄세요)")
        self._kick()

    def hold(self) -> None:
        with self._lock:
            self._holds += 1

    def release(self) -> None:
        with self._lock:
            self._holds = max(0, self._holds - 1)

    @property
    def active(self) -> bool:
        return self.enabled and self.client_stepping and self.playing and self._holds == 0

    def shutdown(self) -> None:
        self._quit.set()

    # ---- loop -----------------------------------------------------------------------------

    def _kick(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._quit.clear()
            self._thread = threading.Thread(target=self._run, daemon=True, name="stepper")
            self._thread.start()

    def _run(self) -> None:
        client: Optional[proto_client.ProtoClient] = None
        deadline = 0.0
        try:
            while not self._quit.is_set():
                if not self.active:
                    if not (self.enabled and self.client_stepping):
                        return  # nothing to do; started again by the next _kick
                    time.sleep(0.05)
                    deadline = 0.0
                    continue
                if client is None:
                    host, port = self._address()
                    client = proto_client.ProtoClient(host, port, timeout=10.0)
                    client.connect()
                    client.load_schema()
                try:
                    client.call("StepSimulation", step_count=1, save_mode="SAVE_MODE_SKIP")
                    self.steps += 1
                    self.error = ""
                except proto_client.ProtoCallError as exc:
                    # Not running / not stepping any more: wait for the next status
                    self.error = str(exc)
                    time.sleep(0.2)
                    continue
                # Pace on a running deadline: sleep() is coarse on Windows (~15 ms), the average stays right
                now = time.perf_counter()
                deadline = max(deadline + 1.0 / self.steps_per_sec, now - 0.1) if deadline else now
                left = deadline - time.perf_counter()
                if left > 0:
                    time.sleep(left)
        except Exception as exc:
            self.error = str(exc)
            ui_queue.post(lambda m=str(exc): log_store.error("스텝", f"스텝 진행 실패: {m}"))
        finally:
            if client is not None:
                client.close()


STEPPER: Optional[Stepper] = None  # set by the app; used by the areas
