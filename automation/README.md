# Automation API 테스트

실행 중인 시뮬레이터에 Automation API(TCP)를 호출해 기능 단위로 확인하는 테스트입니다. 대상 API 는
[`../Docs/AutomationApi.md`](../Docs/AutomationApi.md) 에 설명되어 있습니다. API 를 바꿀 때 명세와
테스트를 한 MR 로 함께 고칠 수 있도록 같은 저장소에 둡니다(MSVM-3116).

어떤 테스트가 무엇을 확인하는지는 [TESTS.md](TESTS.md) 에 영역별로 정리되어 있습니다. 테스트를 추가·수정하면
`python gen_test_list.py` 로 다시 생성해 함께 커밋하세요(`--check` 로 최신인지 확인).

## 실행

시뮬레이터가 켜져 있고 로그인되어 있어야 하며, Automation API 가 열려 있어야 합니다(기본
`127.0.0.1:20000`). 실행하면 `fixtures/workspace/` 를 실행 폴더(`results/<날짜-시각>_<프로필>/workspace/`)로
복사해 그 복사본의 테스트 Suite 를 열기 때문에(`OpenSuite` → `SelectScenario`) 미리 열어 둘 것은 없고, 저장소의
fixture 파일은 바뀌지 않습니다. 시뮬레이터가 다른 PC 에 있으면 그 PC 에 workspace 를 복사해 두고 `--suite` 로
경로를 주세요(이때는 복사하지 않습니다). 테스트는 시뮬레이터 상태(시간 모드, 시나리오 모드,
재생·정지)를 바꾸고, 바꾼 것은 끝날 때 되돌립니다.

Python 3.8 이상과 `requirements.txt`(pytest, protobuf)가 필요합니다. 다른 프로젝트와 섞이지 않게 가상 환경을
권장합니다. 빠진 패키지가 있으면 `run_all.py` 가 설치 명령을 출력하고 멈춥니다.

```bash
python -m venv .venv                    # 처음 한 번 (Windows: .venv\Scripts\activate, Linux: source .venv/bin/activate)
pip install -r requirements.txt
python run_all.py                       # quick 프로필 (아래 참고)
python run_all.py quick suites/time_mode     # 스위트 하나만
python run_all.py quick -k rtf          # 이름이 맞는 테스트만
python run_all.py --port 20001          # 다른 포트 (pytest 옵션은 그대로 넘어갑니다)
python run_all.py --suite "D:/MoraiSuites/suites/X/X.msuite"   # 테스트 Suite 대신 다른 Suite
python run_all.py --keep-open           # 이미 열린 Suite 를 그대로 사용
python run_all.py quick suites/zy_datagen --mrf "D:/Logs/x.mrf"   # Data Gen 에 쓸 mrf 지정
```

## 프로필

첫 번째 인자로 무엇을 돌릴지 고릅니다.

- **quick:** 모든 API 를 한 번씩 확인합니다.
- **전수 조사(sweep):** 시뮬레이터가 제공하는 모든 맵, 객체 모델, 네트워크 템플릿을 하나씩 확인합니다.
  - 항목마다 별도 테스트라서, 하나가 실패해도 그 항목만 표시되고 나머지는 계속 진행됩니다.
  - 대상 목록은 실행할 때 시뮬레이터 카탈로그에서 받아 옵니다. 맵이나 모델이 새로 추가돼도 테스트를 고칠 필요가 없습니다.

| 프로필 | 하는 일 | 시간 (대략) |
|---|---|---|
| `quick` (기본) | 전수 조사를 뺀 모든 스위트: API 별 동작과 거절 확인 | 1~2분 |
| `maps` | `GetMapCatalog` 의 모든 맵: 열기 → 준비 완료 대기(로딩 시간 기록) → 요약 → 메인 화면 캡처 → 도로 데이터 확인. 도로가 있으면 차선에 차량을 놓고 3초 재생한 뒤 맵 위에 남아 있는지 확인. 끝나면 테스트 Suite 를 다시 엽니다. | 맵당 약 1분, 큰 맵은 더 (현재 43개) |
| `objects` | `GetObjectCatalog` 의 모든 객체 모델: 카메라가 보는 위치에 편집 모드로 생성 → 위치·목록·설정 확인 → 2초 재생 후 남아 있고 지면 아래로 빠지지 않았는지 → 삭제. 센서는 테스트 차량에 장착하고, 카메라는 재생 중 이미지도 받아 봅니다. | 모델당 약 10초 (현재 121개) |
| `vehicles`, `pedestrians`, `obstacles`, `sensors` | `objects` 중 한 종류만 | |
| `networks` | 모든 네트워크 템플릿: 테스트 차량이나 거기 장착한 센서에 연결해 생성 → 3초 재생 → 삭제. UDP 송신은 테스트가 직접 받아서 패킷이 도착하는지 확인하고, ROS 2 와 수신 템플릿은 생성·동작·삭제만 확인합니다. | 템플릿당 약 10초 (2026-11 기준 43개) |
| `sweep` | `maps` + `objects` + `networks` | 몇 시간 |
| `full` | `quick` + `sweep` | 몇 시간 |

전수 조사 대상은 두 옵션으로 줄일 수 있습니다.
- `--only`: 이름 패턴. 쉼표로 여러 개를 줄 수 있고 `*`, `?` 를 쓸 수 있습니다. 카탈로그 이름과 표시 이름에 모두 맞춰 봅니다.
- `--limit N`: 앞에서부터 N개만 돌립니다.

```bash
python run_all.py maps --only "Sangam*,KATRI*"
python run_all.py vehicles --limit 5
python run_all.py networks --only "ROS2 *"
```

전수 조사 전에 확인할 것:

- `objects` 와 `networks` 는 메인 카메라가 보는 지점에 객체를 놓습니다. 테스트 맵(Virtual TestBed 01)의
  넓고 평평한 도로에 카메라를 맞춰 두거나 `--spot x,y` 로 위치를 지정하세요.
- `maps` 는 모든 맵을 차례로 열기 때문에, 모든 맵이 설치되어 있고 라이선스로 허용되어 있어야 합니다.
  설치되지 않은 맵은 그 맵의 테스트만 실패합니다.
- `objects` 를 도는 동안에는 시간 모드를 VARIABLE 로 바꾸고, 끝나면 원래대로 돌립니다.

**시뮬레이터 로그 검사**
- 테스트마다 그동안 시뮬레이터 로그에 새로 남은 오류·경고를 읽어 그 테스트 블록의 `[시뮬레이터 로그]` 에 붙입니다.
  API 응답은 정상인데 시뮬레이터 안에서 문제가 난 경우(데이터 테이블 누락, 잘못된 차량 치수 등)를 항목별로 찾기 위해서입니다.
- ensure, Fatal, 실패한 assertion 이 있으면 그 테스트를 **실패**로 바꿉니다. 일반 오류와 경고는 표시만 합니다.
- 시뮬레이터가 같은 PC 에서 돌 때만 됩니다. 기본은 이 프로젝트의 `Saved/Logs/MoraiSimulator.log` 이고,
  `--sim-log <경로>` 로 바꾸거나 `--sim-log none` 으로 끌 수 있습니다. 실행 첫 줄에 읽는 파일이 표시됩니다.
- UE 의 ensure 는 프로세스당 한 번만 걸립니다. 같은 문제는 시뮬레이터를 다시 켠 뒤 처음 만난 테스트에서만 잡힙니다.

**시뮬레이터가 멈추거나 죽으면** (디버거의 ensure·breakpoint, 무한 대기, 크래시)
- 보통 호출은 `--call-timeout`(기본 30초), 맵·Suite 로딩 같은 긴 호출(`OpenMap`, `OpenSuite`, `SelectScenario`,
  `SetScenarioMode`, `SaveSuite`, `ControlScenario`)은 `--api-timeout`(기본 310초) 안에 응답이 없으면
  그 테스트를 "응답 없음"으로 실패 처리하고 **실행 전체를 멈춥니다.** 이후 테스트는 기다리지 않습니다.
- 마지막 테스트 블록에 응답이 없던 호출이 남으니, 어느 항목(맵·모델·템플릿)에서 멈췄는지 바로 알 수 있습니다.
- 원인을 고친 뒤 `--only` 로 그 항목부터 다시 돌리면 됩니다.

결과는 실행마다 `results/<날짜-시각>_<프로필>/` 폴더에 따로 남아 이전 실행과 비교할 수 있습니다.
읽거나 첨부할 때는 그 안의 `report.html`, CI 는 `junit.xml` 을 씁니다. 폴더 경로는 실행 처음과 끝에 표시됩니다.
도중에 멈춰도 그때까지 돈 결과는 남습니다.

## 출력

테스트마다 아래와 같은 블록 하나가 출력됩니다. 같은 블록이 `results/<날짜-시각>_<프로필>/report.html` 에도 들어가고
(테스트별로 접혀 있으며 실패한 것은 펼쳐져 있습니다), `junit.xml` 에도 `report` 속성으로 들어갑니다.

```text
────────────────────────────────────────────────────────────────────────
✔ PASS   time_mode › test_fixed_client_stepping                   0.31s
  고정 스텝 + 클라이언트 스텝 진행: ...

  [준비]                      ← 테스트 전 준비 단계(fixture)가 한 호출
    GetTimeMode                                      OK      1ms
      응답  config.mode = VARIABLE, config.target_fps = 50
  [1] 고정 스텝 + 클라이언트 스텝 진행으로 설정     ← client.step(...) 으로 붙인 단계 이름
    SetTimeMode                                      OK      3ms
      요청  config.mode = FIXED, config.client_stepping = true
  [2] 실행 중 설정 변경은 거절
    SetTimeMode                          거절 BUSY (기대)      1ms
      사유  BUSY — a simulation is running ...
  [정리]                      ← 테스트 후 정리 단계가 한 호출
```

- 요청과 응답은 `key = value` 로 보여 줍니다. 중첩 필드는 `config.mode` 처럼 펼치고, enum 접두사는 뗍니다.
- 확인이 실패하면 실패한 단계 아래에 `✘ 실패: ...` 로 표시됩니다. 전체 traceback 은 콘솔 출력 맨 끝에 남습니다.
- 콘솔 인코딩이 UTF-8 이 아니면 ✔/✘ 대신 O/X 로 나옵니다.

## 구성

| 경로 | 내용 |
|---|---|
| `morai_client/` | 얇은 클라이언트. 프레임과 `datamodel.Reply` 를 처리하고, 메시지 정의는 `GetApiSchema` 에서 받습니다. 생성 코드가 필요 없습니다. |
| `conftest.py` | 옵션(`--host`, `--port`, `--api-timeout`, `--call-timeout`, `--suite`, `--run-dir`, `--keep-open`, `--vehicle`, `--spot`, `--only`, `--limit`, `--mrf`, `--logs-dir`)과 공용 준비 단계(`client`, `suite`, `scenario_stopped`, `edit_mode`, `play_mode`, `vehicle_model`, `spot`, `make_vehicle`) |
| `common/` | 스위트 공용 도우미(`expect_error`, `seconds`, `stop_scenario`, `transform`, `call_or_skip`, `play_for`, `wait_ready`), 보고서 플러그인(콘솔·HTML·JUnit), 전수 조사 대상 목록(`sweep.py`) |
| `suites/<영역>/test_*.py` | API 영역별 폴더. 이름은 명세 2.4 의 opcode 그룹을 따릅니다. |
| `suites/zz_map/` | `OpenMap` 은 열린 Suite 를 닫기 때문에, 다른 스위트가 다 돈 뒤 마지막에 돌도록 둔 폴더입니다(끝나면 테스트 Suite 를 다시 엽니다). |
| `suites/sweep/` | 전수 조사(`maps`, `objects`, `networks`). 대상은 `common/sweep.py` 가 카탈로그에서 받아 옵니다. |
| `fixtures/workspace/` | 테스트 Suite `AutomationTest`(맵 Virtual TestBed 01). 시나리오는 `AutomationTest Scenario`(빈 시나리오, 종료 조건 없음)와 `AutomationTest Ends`(시뮬레이션 3초 후 스스로 종료) 두 개입니다. 시뮬레이터 작업 폴더와 같은 구조라서, Suite 가 옆의 `projects/`, `scenarios/` 를 참조합니다. |
| `results/` | 실행마다 폴더 하나(`<날짜-시각>_<프로필>/`): 보고서와 이번 실행이 연 workspace 복사본. pytest 를 직접 실행하면 `<날짜-시각>_pytest/`. 커밋하지 않습니다. |

## 테스트 작성 규칙

- 확인할 동작 하나에 `test_*` 함수 하나를 만들고, 함수 이름이 무엇을 확인하는지 드러나게 짓습니다.
- 모든 테스트에 한국어 한 줄 설명(docstring)을 답니다. 모든 보고서에 설명으로 나옵니다.
  파라미터는 `{이름}` 으로 넣을 수 있습니다.
- 단계가 여러 개인 테스트는 `with client.step("실행 중 설정 변경은 거절"): ...` 처럼 단계에 이름을 붙입니다.
  보고서가 호출을 그 이름 아래로 묶어 보여 줍니다.
- API 는 이름과 `.proto` 필드 이름으로 호출합니다: `client.call("SetTimeMode", config={...})`.
  - 응답도 같은 이름의 dict 입니다.
  - 64비트 정수는 문자열로 오고, proto3 기본값(0, `""`, false)은 빠져서 오므로 `.get(이름, 기본값)` 으로 읽습니다.
- 거절은 `ApiError` 로 올라옵니다. `expect_error(call, "OUT_OF_RANGE")` 로 확인합니다(사유에서 `ERROR_REASON_` 접두사를 뺀 이름).
- 시나리오가 필요한 테스트는 `suite` 준비 단계를 받습니다.
  - Suite 에 필요한 것(엔티티, 다른 시나리오)은 손으로 쓰지 말고 시뮬레이터에서 저장해 fixtures 에 추가합니다.
  - 테스트 실행 뒤 시뮬레이터에 열려 있는 Suite 는 저장소 안의 파일입니다. 의도하지 않았다면 편집한 채 저장하지 마세요.
- 시뮬레이터를 원래 상태로 두고 끝냅니다.
  - 바꾼 설정은 준비 단계의 정리(teardown)에서 되돌립니다.
  - 시나리오를 재생하는 테스트는 `scenario_stopped` 를 씁니다.
- 기대값은 지금 빌드가 하는 동작이 아니라 `.proto` 주석과 명세에서 가져옵니다.
- 테스트 코드의 주석은 영어로 씁니다.
