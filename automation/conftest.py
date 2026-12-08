"""Shared fixtures. Every test talks to one running simulator given by --host / --port."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest

from common import sweep
from common.helpers import stop_scenario, transform
from morai_client import ApiError, SimulatorNotAnswering
from morai_client import ApiClient

pytest_plugins = ["common.report_plugin"]

# A copy of a simulator workspace: the suite refers to projects/ and scenarios/ beside suites/.
FIXTURE_WORKSPACE = Path(__file__).resolve().parent / "fixtures" / "workspace"
DEFAULT_SUITE = FIXTURE_WORKSPACE / "suites" / "AutomationTest" / "AutomationTest.msuite"
DEFAULT_PROJECT = "AutomationTest Project"
DEFAULT_SCENARIO = "AutomationTest Scenario"
# The checked-in originals. pytest_configure points FIXTURE_WORKSPACE / DEFAULT_SUITE at a copy in the
# run folder, so a save or a crash in the simulator never touches the repository files.
SOURCE_WORKSPACE = FIXTURE_WORKSPACE
SOURCE_SUITE = DEFAULT_SUITE
RESULTS_ROOT = Path(__file__).resolve().parent / "results"


def pytest_addoption(parser):
    parser.addoption("--host", default="127.0.0.1", help="simulator address")
    parser.addoption("--port", type=int, default=20000, help="Automation API TCP port")
    parser.addoption("--api-timeout", type=float, default=310.0,
                     help="seconds to wait for a map or suite load (OpenMap, OpenSuite, SetScenarioMode, ...)")
    parser.addoption("--call-timeout", type=float, default=30.0,
                     help="seconds to wait for any other answer; none in time stops the whole run")
    parser.addoption("--suite", default=str(DEFAULT_SUITE),
                     help=".msuite path on the simulator PC (default: the test suite in fixtures/)")
    parser.addoption("--run-dir", default="",
                     help="folder for this run's files (run_all.py passes its results folder; "
                          "default: results/<date-time>_pytest)")
    parser.addoption("--keep-open", action="store_true",
                     help="use the suite that is already open instead of opening --suite")
    parser.addoption("--vehicle", default="",
                     help="vehicle model for tests that create one (default: the first in GetObjectCatalog)")
    parser.addoption("--spot", default="",
                     help="free place on the map as x,y (default: where the main camera looks)")
    parser.addoption("--only", default="",
                     help="sweeps: only items whose name matches these patterns (comma separated, * ? allowed)")
    parser.addoption("--limit", type=int, default=0, help="sweeps: at most this many items per sweep")
    parser.addoption("--mrf", default="",
                     help="Data Gen: an mrf on the simulator PC (default: record one from the fixture scenario)")
    parser.addoption("--signal-map", default="dt_su_kcity",
                     help="traffic signals: a GetMapCatalog map with signal intersections (the fixture map has none)")
    parser.addoption("--logs-dir", action="append", default=[],
                     help="Data Gen: where the simulator writes its recordings (SimulationLogs), to find the one recorded")


def pytest_configure(config):
    """Copies the fixture workspace into the run folder and opens the copy (only for the default --suite).
    Test modules import FIXTURE_WORKSPACE / DEFAULT_SUITE after this, so they all get the copy."""
    global FIXTURE_WORKSPACE, DEFAULT_SUITE
    opts = config.option
    if getattr(opts, "keep_open", False) or Path(opts.suite).resolve() != SOURCE_SUITE:
        return  # another suite, or a simulator on another PC: give it with --suite
    run_dir = Path(opts.run_dir) if opts.run_dir else RESULTS_ROOT / f"{time.strftime('%Y%m%d-%H%M%S')}_pytest"
    workspace = run_dir.resolve() / "workspace"
    if workspace.exists():
        shutil.rmtree(workspace)
    shutil.copytree(SOURCE_WORKSPACE, workspace)
    FIXTURE_WORKSPACE = workspace
    DEFAULT_SUITE = workspace / SOURCE_SUITE.relative_to(SOURCE_WORKSPACE)
    opts.suite = str(DEFAULT_SUITE)


def pytest_generate_tests(metafunc):
    """One test per map / model / template for the sweep suites (common/sweep.py)."""
    for fixture, marker in sweep.SWEEP_FIXTURES.items():
        if fixture in metafunc.fixturenames:
            items = sweep.items_for(metafunc.config, marker) if sweep.selected(metafunc.config, marker) else []
            metafunc.parametrize(fixture, items, ids=[i["_id"] for i in items])


@pytest.fixture(scope="session")
def client(request):
    """One connection with the schema loaded, shared by the whole run."""
    opts = request.config.option
    try:
        api = ApiClient(opts.host, opts.port, timeout=opts.api_timeout, call_timeout=opts.call_timeout).connect()
    except OSError as e:
        pytest.exit(f"cannot connect to the simulator at {opts.host}:{opts.port}: {e}", returncode=2)
    api.load_schema()
    report = request.config.pluginmanager.get_plugin("common.report_plugin")
    report.CLIENT = api
    yield api
    report.CLIENT = None
    api.close()


@pytest.fixture(scope="session")
def suite(client, request):
    """Opens the test suite once and selects its scenario (or keeps the open one with --keep-open).
    Tests that need a scenario take this fixture; tests that do not, leave it out."""
    opts = request.config.option
    if not opts.keep_open:
        client.call("OpenSuite", path=Path(opts.suite).as_posix())
        if Path(opts.suite).resolve() == DEFAULT_SUITE:
            client.call("SelectScenario", project_name=DEFAULT_PROJECT, scenario_name=DEFAULT_SCENARIO)
    status = client.call("GetScenarioStatus")
    if not status.get("suite"):
        pytest.exit("no suite is open", returncode=3)
    return status


@pytest.fixture
def scenario_stopped(client):
    """Makes sure no scenario is running before and after the test."""
    stop_scenario(client)
    yield
    stop_scenario(client)


def set_mode(client, mode: str) -> None:
    """SetScenarioMode EDIT or PLAY (stops a running scenario first)."""
    stop_scenario(client)
    client.call("SetScenarioMode", mode=f"SCENARIO_MODE_{mode}")


@pytest.fixture
def edit_mode(client, suite, scenario_stopped):
    """The scenario in SCENARIO_MODE_EDIT. Edits stay in memory only; the next run reopens the suite."""
    set_mode(client, "EDIT")


@pytest.fixture
def play_mode(client, suite, scenario_stopped):
    """The scenario in SCENARIO_MODE_PLAY, stopped."""
    set_mode(client, "PLAY")


@pytest.fixture(scope="session")
def vehicle_model(client, request) -> str:
    """A vehicle model name: --vehicle, or the first vehicle in GetObjectCatalog."""
    chosen = request.config.option.vehicle
    if chosen:
        return chosen
    objects = client.call("GetObjectCatalog", types=["ENTITY_TYPE_VEHICLE"]).get("objects", [])
    if not objects:
        pytest.skip("no vehicle model in GetObjectCatalog")
    return objects[0]["name"]


@pytest.fixture(scope="session")
def spot(client, suite, request):
    """A free place on the map (x, y, z): --spot, or where the main camera looks (ScreenToWorld)."""
    given = request.config.option.spot
    if given:
        x, y = (float(v) for v in given.split(","))
        return x, y, 0.0
    hit = client.call("ScreenToWorld", u=0.5, v=0.5).get("hit", {})
    if not hit.get("hit"):
        pytest.skip("the main camera looks at nothing; pass --spot x,y")
    loc = hit.get("location", {})
    return float(loc.get("x", 0)), float(loc.get("y", 0)), float(loc.get("z", 0))


@pytest.fixture
def make_vehicle(client, vehicle_model, spot):
    """Factory: make_vehicle("name", dx=0, dy=0, **CreateEntity fields) creates a vehicle near spot in the
    current mode and returns the answer. Every vehicle made is deleted after the test; one made in
    SCENARIO_MODE_EDIT is deleted in EDIT again, since a delete while playing lasts only for that run."""
    made = []

    def make(entity_id: str, dx: float = 0.0, dy: float = 0.0, yaw: float = 0.0, **fields):
        x, y, z = spot
        answer = client.call("CreateEntity", entity_id=entity_id, model_name=fields.pop("model_name", vehicle_model),
                             initial_transform=transform(x + dx, y + dy, z, yaw), **fields)
        mode = client.call("GetScenarioStatus").get("mode", "")
        made.append((answer.get("entity_id", entity_id), mode == "SCENARIO_MODE_EDIT"))
        return answer

    yield make
    if any(in_edit for _, in_edit in made):
        set_mode(client, "EDIT")
    for entity_id, _ in reversed(made):
        try:
            client.call("DeleteEntity", entity_id=entity_id)
        except ApiError as e:
            if e.reason_name != "ENTITY_NOT_FOUND":
                raise


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """A simulator that stopped answering stops the run: every later test would only wait and fail."""
    yield
    if call.excinfo is not None and call.excinfo.errisinstance(SimulatorNotAnswering):
        item.session.shouldstop = f"the simulator stopped answering: {call.excinfo.value}"
