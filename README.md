# MORAI SimControl

![Python](https://img.shields.io/badge/Python-3.8%2B-3776AB?logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux-lightgrey)
[![License](https://img.shields.io/badge/License-Apache%202.0-blue)](LICENSE)

MORAI SimControl is a Python GUI application for controlling and checking a
running MORAI Simulator: open a scenario, switch between editing and playing,
turn interfaces and sensor outputs on and off, watch the sensor streams, send
control messages, replay recordings and run driving examples. It is intended for
both MORAI developers and customers.

The repository also includes:

- **An Automation API client** that calls the simulator's Automation API by name,
  without generated code, and the tests in `automation/` that check each API
  against a running simulator.
- **Two legacy GUIs** (Interface Console, Simulation Control), kept until
  SimControl covers what they do.

## Applications

| Application | Purpose | Run |
|---|---|---|
| **MORAI SimControl** (default) | Simulator and scenario control, sensor stream views, interface on/off, driving examples, Automation API tests | `python morai_simcontrol.py` |
| MORAI Interface Console (legacy) | Previous full GUI; kept for existing users, no new features | `python morai_interface_console.py` |
| MORAI Simulation Control (legacy) | Previous lightweight GUI; kept for existing users, no new features | `python simulation_control.py` |

New work goes into MORAI SimControl. The legacy applications print a notice at
start and will be removed once SimControl covers what they do.

## Requirements

- Windows 10/11 or Linux
- Python 3.8+
- A running MORAI Simulator for anything that talks to it (TCP port 20000 by default)

```bash
pip install -r requirements.txt
```

`protobuf` is needed by the Automation API client only; the message definitions
come from the simulator.

## Automation API

The Automation API is the simulator's TCP API for programs and LLM agents: open a
map, place and configure entities, mount sensors, run scenarios, read what the
camera sees and the road structure. Its opcodes are `0x01xxxxxx`, and every one
answers with a `Reply` carrying a result code, a reason and the response message.

`ProtoClient` ([`src/transport/proto_client.py`](src/transport/proto_client.py))
calls them by name with plain fields. It needs no `.proto` files: `load_schema()`
asks the simulator for its message definitions (`GetApiSchema`) and opcode list
(`GetApiInfo`).

```python
import sys
sys.path.insert(0, "src")
from transport.proto_client import ProtoClient, ProtoCallError

with ProtoClient("127.0.0.1", 20000) as client:
    client.load_schema()
    print(client.call("GetSimulatorSummary"))          # state, map, mode, scenario
    view = client.call("GetViewpoint")                  # what the main camera looks at
    roads = client.call("GetRoadsNearby", location=view["center"]["location"], radius_m=50)
    lane = roads["lanes"][0]
    try:
        client.call("CreateEntity", model_name="gv_car_hdioniq5_2023",
                    initial_transform={"location": lane["center_line"][0]})
    except ProtoCallError as e:
        print(e.reason_name, e.message)                 # e.g. WRONG_MODE, NAME_IN_USE
```

Responses come back as dicts with the protobuf JSON field names; enums as their
names, `bytes` fields (images) as base64.

| Group | Opcodes | APIs |
|---|---|---|
| Simulator | `0x0101xxxx` | `GetApiInfo`, `GetApiSchema`, `GetSimulatorSummary`, `OpenMap`, `GetFidelityConfig`, `SetFidelityConfig`, `GetFidelityState`, `GetOverlapStats` |
| Time | `0x0102xxxx` | `GetTimeMode`, `SetTimeMode`, `StepSimulation` |
| Entities | `0x0104xxxx` | `CreateEntity`, `SetEntityTransform`, `ListEntities`, `GetEntityState`, `DeleteEntity`, `ClearEntities`, `GetEntitySettings`, `SetEntitySettings`, `ManualControl`, `SetGear`, `SetRoute` |
| Suites and scenarios | `0x0105xxxx` | `GetScenarioStatus`, `OpenSuite`, `SelectScenario`, `SetScenarioMode`, `ControlScenario`, `SaveSuite`, `Rename` |
| Catalogs | `0x0107xxxx` | `GetMapCatalog`, `GetObjectCatalog` |
| Observation | `0x0108xxxx` | `GetViewpoint`, `ScreenToWorld`, `SetViewpoint`, `CaptureMainView`, `GetCameraImage` |
| Map | `0x0109xxxx` | `GetRoadsNearby`, `GetLinkConnections`, `FindPlacement` |
| Networks | `0x010Axxxx` | `GetNetworkTemplates`, `ListNetworks`, `CreateNetwork`, `UpdateNetwork`, `RemoveNetwork` |
| Data Gen | `0x010Bxxxx` | `LoadDataGenConfig`, `SaveDataGenConfig`, `AddDataGenItem`, `SelectDataGenItem`, `StartDataGen`, `StopDataGen`, `GetDataGenStatus`, `StartDataGenBatch`, `CancelDataGenBatch`, `GetDataGenBatchStatus` |
| Continuous | `0x010Cxxxx` | `LoadContinuousScenarios`, `GetContinuousEgoProfiles`, `SetContinuousEgo`, `RemoveContinuousEgos`, `StartContinuousSession`, `StopContinuousSession`, `GetContinuousSessionState`, `CompleteContinuousHandles`, `ReleaseContinuousHandles` |
| Environment | `0x010Dxxxx` | `GetWeatherPresets`, `SetEnvironment` |
| Traffic signals | `0x010Exxxx` | `GetTrafficSignals`, `FixTrafficLight`, `ReleaseTrafficLight`, `SetIntersectionPhase` |

`GetApiInfo` lists what the running simulator build supports; do not hard-code the
list above.

The specification lives in the simulator's network plugin repository (morai-network-plugin). These
links are for MORAI developers; customers can ask their MORAI contact for the
specification.

- `Docs/AutomationApi.md`:
  transport, states and modes, units and coordinate frames, entities, settings,
  task sequences, errors (Korean: `Docs/AutomationApi.ko.md`)
- `Docs/AutomationApiReference.md`:
  every request and response message, field by field

## Automated Tests

`automation/` is a pytest suite that checks the Automation API end to end against a running
simulator: every API in a few minutes, or sweeps over every map, object model and network
template. It needs Python 3.8+ with `pytest` and `protobuf` only, not the console's other packages.

```bash
cd automation
pip install -r requirements.txt
python run_all.py                 # quick: every API (default)
python run_all.py maps            # sweep: every map in the catalog
python run_all.py full            # quick + all sweeps (can take hours)
```

Each run writes `results/<date-time>_<profile>/report.html` and `junit.xml`. The test suite it
opens is copied from `automation/fixtures/` into that folder first. If the simulator runs on
another PC, copy `fixtures/workspace/` there and pass `--suite <path to AutomationTest.msuite>`
with `--host`. Profiles, options and the list of tests: [automation/README.md](automation/README.md)
and [automation/TESTS.md](automation/TESTS.md).

For an example workspace (suite, project and scenarios) in the current format, see
[`automation/fixtures/workspace/`](automation/fixtures/workspace/).

`automation/` is a copy of the simulator's own test suite and is replaced as a whole on each
update: change the tests there, not here.

## Tools

API checks are pytest tests in [`automation/`](#automated-tests). The scripts under `tools/` are the
rest, grouped by what they are for. The ones that talk to the simulator take `--ip` / `--port`
(default `127.0.0.1:20000`); the top of each script says what it needs (logged in, a map open, ...).

```text
tools/
  measure/      rtf_check, determinism_check, h264_check     measure; the numbers depend on the PC
  regression/   legacy_regression                           legacy TCP responses, byte for byte
  debug/        entity_pose_check, verify_bbox_ids, udp_debug/
  mocks/        rdop_mock/
  examples/     place_on_lane
  gen/          gen_tcp_docs, export_sensor_defaults        generated docs and data
```

### Measure

| Script | Measures | Example |
|---|---|---|
| `rtf_check.py` | Real-time factor reached per target FPS and factor | `python tools/measure/rtf_check.py --fps 20 25 --rtf 1 2 0 --out <name>.md` |
| `determinism_check.py` | Repeated runs compared bit for bit (statelogs); `--capture-record` / `--compare-record` compare a stepped run's interface record between two builds | `python tools/measure/determinism_check.py --vehicles Car_1 Car_2 --repeat 2 --out <name>.md` |
| `h264_check.py` | H.264 camera output (Camera H264 template over UDP), decoded with PyAV | `python tools/measure/h264_check.py --port <port> --show` |

Given a bare file name, `--out` writes to `measurements/rtf/` or `measurements/determinism/`, which
git ignores. `--capture-record <label>` keeps its copy under `measurements/record/<label>/`.
`determinism_check.py` finds the simulator's logs through `--log-root` or the `MORAI_SIM_LOG_ROOT`
environment variable (several folders separated by `;` on Windows, `:` elsewhere): `SimulationLogs`
under the folder the simulator was started from.

### Regression

| Script | Checks | Example |
|---|---|---|
| `legacy_regression.py` | The 21 legacy TCP opcodes, parsed with SimControl's own parsers so any change in a response's layout fails | `python tools/regression/legacy_regression.py` |

### Debugging and mocks

| Path | Purpose |
|---|---|
| `debug/entity_pose_check.py` | Prints how the simulator applies a given pose (`SEEN` lines, no verdict), for the specification: `--vehicle <model> --x <x> --y <y>` |
| `debug/verify_bbox_ids.py` | Checks bbox class/instance ids against the semantic/instance image colors |
| `debug/udp_debug/` | UDP payload parsing and debugging scripts ([README](tools/debug/udp_debug/README.md)) |
| `mocks/rdop_mock/` | Mock RDOP REST server and target for traffic integration tests ([README](tools/mocks/rdop_mock/README.md)) |

`<model>` is a name from `GetObjectCatalog`; `<x> <y>` a free spot on the map, in the map frame (metres).

### Examples

| Script | Does |
|---|---|
| `examples/place_on_lane.py` | Places a vehicle on the lane nearest to what the camera looks at, facing along it; `--lane N` for a road's Nth lane, `--ahead` to move along the lane |

### Generators

| Script | Writes |
|---|---|
| `gen/gen_tcp_docs.py` | [`docs/tcp-api.md`](docs/tcp-api.md) for the legacy TCP API (`--check` in CI) |
| `gen/export_sensor_defaults.py` | Every sensor model's default settings, for the simulator repository |

## SimControl Features

The start screen shows the simulator status and opens a suite and scenario. The workspace has a
status / playback bar (editing and playing modes, play, pause, stop, record, simulation settings),
work areas on the left and a log drawer at the bottom.

- `보기` (View): every sensor stream of the scenario in one list, with the interface on/off (editing
  mode) and the sensor output on/off as separate columns; camera, LiDAR, radar and Vehicle Info views
  side by side, resizable and reordered by dragging the title. A view without data says why
  (interface off, output off, editing mode, stopped) and what to do.
- `보내기` (Send): control a vehicle through the simulator's UDP receive networks with a form built
  from the `.tmpl` template, once, at a fixed rate or from the keyboard; object placement with
  `FindPlacement` and `CreateEntity`.
- `재현` (Replay): play recorded CSV files: pedals and steering over time (`ManualControl`, or one
  row per step in client stepping) or poses for several vehicles (`SetEntityTransform`).
- `예제` (Examples): Path Follow (Pure Pursuit along the lane or a CSV path, slows for curves and
  keeps a gap to the vehicle ahead) and Chaser (one vehicle drives at another).
- `Automation API`: call any API by name with a JSON request built from the simulator's schema, and
  copy the call as Python; run the `automation/` tests.
- Recording (top bar `●`): pose and speed of chosen entities to `recordings/`, in the format the
  replay area plays.
- With the FIXED time mode and client stepping, SimControl steps the simulation itself while a
  function that needs it runs.
- Diagnostics: `logs/simcontrol_trace.log` (slow loop steps and callbacks) and
  `logs/simcontrol_crash.log` (native crash stacks).

## Interface Console Features (legacy)

- `UDP Monitor`: Receive and inspect UDP payloads from `.tmpl` files.
- `UDP Control`: Build and send UDP control payloads.
- `Commands`: Exercise simulator, map, time, Suite, scenario, and fixed-step APIs.
- `Object Control`: Create, delete, control, transform, and assign trajectories to objects.
- `Traffic Scenario`: Load `.anmroutes` files and trigger traffic generation.
- `Camera Sensor`: Visualize RGB, Depth, Semantic, Instance, and BBox streams.
- `Lane Control`: Run camera-based lane following.
- `Path Follow`: Run path-follow autonomous driving.
- `File Playback`: Replay manual-control CSV data: `Time [sec]`, `Acc [0~1]`, `Brk [0~1]`, `SWA [deg]` per row (example: `examples/file_playback_sample.csv`, where the file dialog opens).
- `Transform Playback`: Replay transform-control CSV data.

## Simulation Control Features (legacy)

- Account login and remembered authentication (needs the login server's address:
  `api_base_url` in `config/simulation_control.json` or the `MORAI_API_BASE_URL`
  environment variable; it is not built in)
- Rendering and Headless simulator launch
- TCP connection and simulator status
- Suite loading
- Variable/Fixed simulation-time configuration
- Scenario control and status monitoring

## Legacy TCP API

The legacy opcodes (`0x1001` ... `0x1602`) are frozen and kept for existing
clients; new work uses the Automation API. Their packets are hand-packed bytes
defined in [`src/transport/message_schema.py`](src/transport/message_schema.py);
the generated reference is [`docs/tcp-api.md`](docs/tcp-api.md).
`tools/regression/legacy_regression.py` checks them against a running simulator.

UDP payload parsing and generation use `templates/**/*.tmpl`. Templates are
resolved by file name so panels do not need to know their exact subfolder.

## Project Structure

```text
morai_simcontrol.py              SimControl entry point (default)
src/simcontrol_app/              SimControl application
morai_interface_console.py       Legacy full GUI entry point
simulation_control.py            Legacy lightweight GUI entry point
src/morai_interface_console_main.py
src/simulation_control_gui_main.py
src/transport/                   TCP protocol and transport
src/transport/proto_client.py    Automation API client (schema from the simulator)
src/receivers/                   UDP receivers
src/panels/                      DearPyGUI panels
src/runners/                     Long-running control features
automation/                      Automated API tests (pytest), synced from the simulator
tools/                           Measurement, regression, debugging, examples, generators
examples/                        Input file examples for the console panels
config/                          Local runtime state
```

## Documentation

- [`docs/architecture.md`](docs/architecture.md): Application structure and integration patterns
- [`docs/code-review-graph.md`](docs/code-review-graph.md): Module boundaries and runtime data flow, for reviews
- [`docs/camera-sensor.md`](docs/camera-sensor.md): Camera and depth rendering notes
- [`docs/dearpygui.md`](docs/dearpygui.md): DearPyGUI rules (tabs, textures, dynamic UI)
- [`docs/lockstep-network-latency.md`](docs/lockstep-network-latency.md): FixedStep timing and save-mode protocol notes
- [`docs/tcp-interface-checklist.md`](docs/tcp-interface-checklist.md): TCP API change checklist
- [`docs/workflow.md`](docs/workflow.md): Development workflow and recurring rules

## Validation

Offline, no simulator needed:

```bash
python tools/gen/gen_tcp_docs.py --check
python -m pytest tests
python -m compileall -q morai_simcontrol.py morai_interface_console.py simulation_control.py sitecustomize.py src tools tests
```

Against a running simulator: the [automated tests](#automated-tests)
(`python automation/run_all.py`).

Runtime state under `config/`, debug captures, editor settings, and local
AI/MCP tool files are intentionally ignored by Git.
