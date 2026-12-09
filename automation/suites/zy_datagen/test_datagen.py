"""Data Gen: SetSimulatorMode(SIMULATOR_MODE_DATAGEN), LoadDataGenConfig, SaveDataGenConfig,
AddDataGenItem, SelectDataGenItem, StartDataGen, StopDataGen, GetDataGenStatus (0x010B0001-7),
StartDataGenBatch, CancelDataGenBatch, GetDataGenBatchStatus (0x010B0008-A, MSVM-3155).

The calls move the simulator to the Data Gen board, so this module lives in suites/zy_datagen/ to
be collected after the scenario suites (and before zz_map); its teardown goes back to the scenario
board and reopens the fixture suite.

The tests need an mrf on the simulator PC: --mrf, or else one recorded here by playing the fixture
scenario for a few seconds and looked up in --logs-dir (and the usual SimulationLogs folders) when
the simulator runs on this PC. Without one, the tests that generate are skipped.
Rules from the Data Gen messages in simulator.proto and AutomationApi.md 5.13 (MSVM-3176).
"""

from __future__ import annotations

import glob
import json
import os
import struct
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from conftest import DEFAULT_PROJECT, DEFAULT_SCENARIO, DEFAULT_SUITE, set_mode
from common import sim_log
from common.helpers import expect_error, play_for, stop_scenario, transform

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public

SET_SIMULATOR_MODE = 0x00001003
MODE_SCENARIO = 1
MODE_DATAGEN = 6
RECORD_SECONDS = 4.0
READY_TIMEOUT = 120.0
RUN_TIMEOUT = 600.0
# selected_issue values that waiting does not clear.
LASTING_ISSUES = ("no item selected", "cannot open")

# Set when the mrf never got ready, so the tests after it skip instead of waiting again.
_never_ready: Optional[str] = None


def set_simulator_mode(client, mode: int) -> None:
    """SetSimulatorMode is a legacy opcode (hand-packed uint32 mode); waits until the mode shows."""
    result_code, _detail, _body = client.request_legacy(SET_SIMULATOR_MODE, struct.pack("<I", mode))
    assert result_code == 0, f"SetSimulatorMode({mode}) answered result_code {result_code}"
    wanted = "SIMULATOR_MODE_DATAGEN" if mode == MODE_DATAGEN else "SIMULATOR_MODE_SCENARIO"
    deadline = time.monotonic() + 60.0
    while client.call("GetSimulatorSummary").get("mode") != wanted:
        assert time.monotonic() < deadline, f"the mode did not become {wanted}"
        time.sleep(0.5)


def wait_selected_ready(client) -> Dict[str, Any]:
    """Polls until the selection is ready; fails at once on an issue waiting does not clear."""
    deadline = time.monotonic() + READY_TIMEOUT
    while True:
        status = client.call("GetDataGenStatus")
        if status.get("selected_ready"):
            return status
        issue = status.get("selected_issue", "")
        if issue.startswith(LASTING_ISSUES):
            pytest.fail(f"the selected item cannot get ready: {issue}")
        if time.monotonic() >= deadline:
            pytest.fail(f"the selected item was not ready after {READY_TIMEOUT:.0f} s: {issue or 'no reason given'}")
        time.sleep(1.0)


def wait_run_end(client) -> Dict[str, Any]:
    deadline = time.monotonic() + RUN_TIMEOUT
    while True:
        job = client.call("GetDataGenStatus").get("job", {})
        if job.get("state") != "DATA_GEN_JOB_STATE_RUNNING":
            return job
        assert time.monotonic() < deadline, f"the run did not end in {RUN_TIMEOUT:.0f} s"
        time.sleep(1.0)


def wait_batch_end(client) -> Dict[str, Any]:
    deadline = time.monotonic() + RUN_TIMEOUT
    while True:
        batch = client.call("GetDataGenBatchStatus")
        if batch.get("state") != "DATA_GEN_BATCH_STATE_RUNNING":
            return batch
        assert time.monotonic() < deadline, f"the batch did not end in {RUN_TIMEOUT:.0f} s"
        time.sleep(1.0)


def is_local(request) -> bool:
    return request.config.option.host in ("127.0.0.1", "localhost", "::1")


def log_dirs(request) -> List[str]:
    """Where the simulator may write its recordings: --logs-dir, then the usual places (the launch
    folder of an editor or a packaged build)."""
    dirs = list(request.config.option.logs_dir or [])
    project = sim_log.project_root()
    if project:
        dirs += [str(project / "SimulationLogs"), str(project.parent / "SimulationLogs")]
    dirs += glob.glob("C:/Program Files/Epic Games/UE_*/SimulationLogs")
    return [d for d in dirs if os.path.isdir(d)]


def newest_mrf(dirs: List[str], since: float) -> Optional[str]:
    found = []
    for folder in dirs:
        for path in glob.glob(os.path.join(folder, "**", "*.mrf"), recursive=True):
            if os.path.getmtime(path) >= since:
                found.append(path)
    return Path(max(found, key=os.path.getmtime)).as_posix() if found else None


def record_mrf(client, request, in_edit: bool) -> Optional[str]:
    """Records the fixture scenario with a vehicle made for the run; the newest mrf after it.
    in_edit: the vehicle is made in EDIT before the run, so it is in the replay from its start.
    Otherwise it is made while playing and recorded as appearing mid-run. Deleted after either
    way; the board's teardown reopens the suite from its file anyway."""
    vehicle_model = request.getfixturevalue("vehicle_model")
    x, y, z = request.getfixturevalue("spot")
    start = time.time() - 1.0
    if in_edit:
        set_mode(client, "EDIT")
        client.call("CreateEntity", entity_id="dg_car", model_name=vehicle_model, initial_transform=transform(x, y, z))
        try:
            play_for(client, RECORD_SECONDS)
            stop_scenario(client)
        finally:
            set_mode(client, "EDIT")
            client.call("DeleteEntity", entity_id="dg_car")
    else:
        # Made while playing: lasts for this run only.
        play_for(client, 0.0)
        client.call("CreateEntity", entity_id="dg_car", model_name=vehicle_model, initial_transform=transform(x, y, z))
        time.sleep(RECORD_SECONDS)
        stop_scenario(client)
    # The recording is written when the run stops.
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        path = newest_mrf(log_dirs(request), start)
        if path:
            return path
        time.sleep(1.0)
    return None


@pytest.fixture(scope="module")
def recorded_mrf(client, suite, request) -> Optional[str]:
    """--mrf, or an mrf recorded from the fixture scenario (no entities of its own) with a vehicle
    there from the start. None when there is none to use."""
    given = request.config.option.mrf
    if given:
        return Path(given).as_posix()
    if not is_local(request):
        return None
    return record_mrf(client, request, in_edit=True)


@pytest.fixture(scope="module")
def midrun_mrf(client, suite, request, recorded_mrf) -> Optional[str]:
    """An mrf whose only vehicle appears mid-run (made while playing). Recorded on the scenario
    board, before the module switches to Data Gen. None off the simulator's PC."""
    if not is_local(request):
        return None
    return record_mrf(client, request, in_edit=False)


@pytest.fixture(scope="module")
def board(client, suite, recorded_mrf, midrun_mrf):
    """The Data Gen board for the module; the scenario board and the fixture suite again after it."""
    stop_scenario(client)
    set_simulator_mode(client, MODE_DATAGEN)
    yield
    if client.call("GetDataGenStatus").get("job", {}).get("state") == "DATA_GEN_JOB_STATE_RUNNING":
        client.call("StopDataGen")
        wait_run_end(client)
    set_simulator_mode(client, MODE_SCENARIO)
    client.call("OpenSuite", path=DEFAULT_SUITE.as_posix())
    client.call("SelectScenario", project_name=DEFAULT_PROJECT, scenario_name=DEFAULT_SCENARIO)


@pytest.fixture
def mrf(recorded_mrf) -> str:
    if not recorded_mrf:
        pytest.skip("no mrf to generate from: pass --mrf (a path on the simulator PC) or --logs-dir")
    return recorded_mrf


@pytest.fixture
def ready_item(client, board, mrf) -> Dict[str, Any]:
    """The mrf listed and selected, its replay open. Once it has failed to get ready, the next tests
    that need it skip rather than wait again."""
    global _never_ready
    if _never_ready:
        pytest.skip(f"the mrf did not get ready earlier: {_never_ready}")
    item = client.call("AddDataGenItem", mrf_path=mrf).get("item", {})
    client.call("SelectDataGenItem", index=item.get("index", 0))
    try:
        wait_selected_ready(client)
    except pytest.fail.Exception as error:
        _never_ready = str(error)
        raise
    return item


@pytest.fixture
def local_dir(request):
    """A folder both this test and the simulator can use (same PC only)."""
    if not is_local(request):
        pytest.skip("needs the simulator on this PC (a file path both sides can read)")
    with tempfile.TemporaryDirectory(prefix="datagen_api_") as folder:
        yield Path(folder)


# ---- Off the board ----

def test_status_answers_anywhere(client, suite):
    """GetDataGenStatus 는 Data Gen 보드가 아니어도 응답한다."""
    status = client.call("GetDataGenStatus")
    assert "job" in status


def test_refused_off_board(client, suite):
    """Data Gen 보드가 아니면 생성 시작·선택·불러오기를 WRONG_MODE 로 거절한다."""
    stop_scenario(client)
    expect_error(lambda: client.call("StartDataGen"), "WRONG_MODE")
    expect_error(lambda: client.call("SelectDataGenItem", index=0), "WRONG_MODE")
    expect_error(lambda: client.call("LoadDataGenConfig", path="C:/none.json"), "WRONG_MODE")


# ---- On the board ----

def test_mode_is_datagen(client, board):
    """SetSimulatorMode(SIMULATOR_MODE_DATAGEN) 로 Data Gen 보드가 열리고, GetSimulatorSummary.mode 가 DATAGEN 이다."""
    assert client.call("GetSimulatorSummary").get("mode") == "SIMULATOR_MODE_DATAGEN"


def test_missing_fields(client, board):
    """빈 경로는 MISSING_FIELD 로 거절한다 (LoadDataGenConfig·SaveDataGenConfig·AddDataGenItem)."""
    expect_error(lambda: client.call("LoadDataGenConfig", path=""), "MISSING_FIELD")
    expect_error(lambda: client.call("SaveDataGenConfig", path=""), "MISSING_FIELD")
    expect_error(lambda: client.call("AddDataGenItem", mrf_path=""), "MISSING_FIELD")


def test_file_not_found(client, board):
    """없는 Config·mrf 파일은 FILE_NOT_FOUND 로 거절한다."""
    expect_error(lambda: client.call("LoadDataGenConfig", path="C:/__no_such_dir__/config.json"), "FILE_NOT_FOUND")
    expect_error(lambda: client.call("AddDataGenItem", mrf_path="C:/__no_such_dir__/none.mrf"), "FILE_NOT_FOUND")


def test_stop_without_run(client, board):
    """생성 중이 아닐 때 StopDataGen 은 NOT_RUNNING 으로 거절한다."""
    expect_error(lambda: client.call("StopDataGen"), "NOT_RUNNING")


def test_add_item(client, board, ready_item, mrf):
    """mrf 를 추가하면 맵 이름이 있는 Item 으로 응답하고, 선택되어 준비가 끝난다. 같은 mrf 를 다시 추가하면 already_listed 이다."""
    assert ready_item.get("map"), "the item has no map name"
    assert not ready_item.get("error")
    status = client.call("GetDataGenStatus")
    assert status.get("selected_ready")
    assert not status.get("selected_issue"), "selected_issue is set on a ready item"
    assert status.get("selected_index", 0) == ready_item.get("index", 0)
    again = client.call("AddDataGenItem", mrf_path=mrf)
    assert again.get("already_listed")
    assert again.get("item", {}).get("index", 0) == ready_item.get("index", 0)


def test_select_out_of_range(client, board, ready_item):
    """목록에 없는 Item 번호는 OUT_OF_RANGE 로 거절한다."""
    count = len(client.call("GetDataGenStatus").get("items", []))
    expect_error(lambda: client.call("SelectDataGenItem", index=count), "OUT_OF_RANGE")
    expect_error(lambda: client.call("SelectDataGenItem", index=-1), "OUT_OF_RANGE")


def test_save_and_load_config(client, board, ready_item, local_dir):
    """Config 를 저장하고 다시 불러오면 같은 Item 목록으로 응답하고, config_path 가 그 파일이다."""
    path = (local_dir / "DatagenConfig.json").as_posix()
    saved = client.call("SaveDataGenConfig", path=path)
    count = saved.get("item_count", 0)
    assert count >= 1
    loaded = client.call("LoadDataGenConfig", path=path).get("items", [])
    assert len(loaded) == count
    assert any(i.get("mrf_path") == ready_item.get("mrf_path") for i in loaded)
    assert client.call("GetDataGenStatus").get("config_path") == path


def test_item_that_cannot_open(client, board, ready_item, local_dir):
    """열 수 없는 mrf 가 든 Config 를 불러오면 그 Item 에 error 가 있고, 선택은 NOTHING_LOADED 로 거절한다."""
    good = (local_dir / "good.json").as_posix()
    client.call("SaveDataGenConfig", path=good)
    config = json.loads(Path(good).read_text(encoding="utf-8"))
    broken = dict(config["items"][0], mrf="C:/__no_such_dir__/missing.mrf")
    config["items"].append(broken)
    bad = local_dir / "bad.json"
    bad.write_text(json.dumps(config), encoding="utf-8")
    items = client.call("LoadDataGenConfig", path=bad.as_posix()).get("items", [])
    assert items[-1].get("error"), "the item of a missing mrf has no error"
    expect_error(lambda: client.call("SelectDataGenItem", index=len(items) - 1), "NOTHING_LOADED")


def test_generate_to_end(client, board, ready_item):
    """선택한 Item 을 끝까지 생성하면 DONE 이 되고 job_summary.json 경로와 저장 프레임 수가 있으며, Item 상태도 DONE 이다."""
    with client.step("생성 시작"):
        started = client.call("StartDataGen")
        assert started.get("output_folder")
    with client.step("끝날 때까지 대기"):
        job = wait_run_end(client)
    assert job.get("state") == "DATA_GEN_JOB_STATE_DONE", job.get("finish_reason")
    assert job.get("saved_frames", 0) > 0
    assert job.get("summary_path", "").endswith("job_summary.json")
    item = client.call("GetDataGenStatus").get("items", [])[job.get("item_index", 0)]
    assert item.get("state") == "DATA_GEN_ITEM_STATE_DONE"


def test_stop_run(client, board, ready_item):
    """생성 중에는 불러오기·추가·선택·시작을 BUSY 로 거절하고, StopDataGen 하면 STOPPED 로 끝난다."""
    client.call("StartDataGen")
    try:
        expect_error(lambda: client.call("LoadDataGenConfig", path="C:/none.json"), "BUSY")
        expect_error(lambda: client.call("AddDataGenItem", mrf_path=ready_item.get("mrf_path")), "BUSY")
        expect_error(lambda: client.call("SelectDataGenItem", index=0), "BUSY")
        expect_error(lambda: client.call("StartDataGen"), "BUSY")
    finally:
        client.call("StopDataGen")
    job = wait_run_end(client)
    assert job.get("state") == "DATA_GEN_JOB_STATE_STOPPED"
    assert job.get("finish_reason")


def test_replay_with_objects_appearing_later(client, board, midrun_mrf):
    """객체가 모두 재생 중에 등장하는 리플레이(시작 시점에 객체 없음)도 준비 완료되고, 끝까지 생성된다 (MSVM-3203)."""
    if not midrun_mrf:
        pytest.skip("needs the simulator on this PC to record the mrf")
    item = client.call("AddDataGenItem", mrf_path=midrun_mrf).get("item", {})
    client.call("SelectDataGenItem", index=item.get("index", 0))
    status = wait_selected_ready(client)
    assert not status.get("selected_issue")
    client.call("StartDataGen")
    job = wait_run_end(client)
    assert job.get("state") == "DATA_GEN_JOB_STATE_DONE", job.get("finish_reason")
    assert job.get("summary_path", "").endswith("job_summary.json")


# ---- Batch (MSVM-3155) ----

def test_batch_refusals(client, board, ready_item):
    """배치는 없는 Item 번호·중복 번호를 OUT_OF_RANGE 로, 배치가 없을 때 취소를 NOT_RUNNING 으로 거절한다."""
    count = len(client.call("GetDataGenStatus").get("items", []))
    expect_error(lambda: client.call("StartDataGenBatch", item_indices=[count]), "OUT_OF_RANGE")
    expect_error(lambda: client.call("StartDataGenBatch", item_indices=[0, 0]), "OUT_OF_RANGE")
    expect_error(lambda: client.call("CancelDataGenBatch"), "NOT_RUNNING")


def test_batch_runs_items(client, board, ready_item, midrun_mrf):
    """두 Item 을 배치로 돌리면 차례로 DONE 이 되고, 각 job_NN 폴더와 batch_summary.json 이 생긴다."""
    indices = [ready_item.get("index", 0)]
    if midrun_mrf:
        indices.append(client.call("AddDataGenItem", mrf_path=midrun_mrf).get("item", {}).get("index", 0))
    with client.step("배치 시작"):
        started = client.call("StartDataGenBatch", item_indices=indices)
        assert started.get("item_count") == len(indices)
        assert "batch_" in started.get("batch_folder", "")
    with client.step("배치 중 단일 조작 거절"):
        expect_error(lambda: client.call("StartDataGenBatch"), "BUSY")
        expect_error(lambda: client.call("SelectDataGenItem", index=0), "BUSY")
        expect_error(lambda: client.call("StartDataGen"), "BUSY")
    with client.step("끝날 때까지 대기"):
        batch = wait_batch_end(client)
    assert batch.get("state") == "DATA_GEN_BATCH_STATE_DONE"
    items = batch.get("items", [])
    assert [i.get("index", 0) for i in items] == indices
    for position, item in enumerate(items, start=1):
        assert item.get("state") == "DATA_GEN_BATCH_ITEM_STATE_DONE", item.get("error")
        assert item.get("output_folder", "").endswith(f"job_{position:02d}")
        assert item.get("summary_path", "").endswith("job_summary.json")
        assert item.get("saved_frames", 0) > 0
    assert batch.get("done_count") == len(indices)
    assert batch.get("summary_path", "").endswith("batch_summary.json")


def test_batch_cancel(client, board, ready_item):
    """배치를 취소하면 생성 중인 Item 은 STOPPED, 남은 Item 은 SKIPPED 이고 배치는 CANCELED 로 끝난다."""
    index = ready_item.get("index", 0)
    client.call("StartDataGenBatch", item_indices=[index] + [i for i in range(len(
        client.call("GetDataGenStatus").get("items", []))) if i != index][:1])
    deadline = time.monotonic() + READY_TIMEOUT
    while client.call("GetDataGenStatus").get("job", {}).get("state") != "DATA_GEN_JOB_STATE_RUNNING":
        assert time.monotonic() < deadline, "the first item did not start"
        time.sleep(0.5)
    client.call("CancelDataGenBatch")
    batch = wait_batch_end(client)
    assert batch.get("state") == "DATA_GEN_BATCH_STATE_CANCELED"
    states = [i.get("state") for i in batch.get("items", [])]
    assert states[0] == "DATA_GEN_BATCH_ITEM_STATE_STOPPED"
    assert all(s == "DATA_GEN_BATCH_ITEM_STATE_SKIPPED" for s in states[1:])
    assert batch.get("summary_path", "").endswith("batch_summary.json")
