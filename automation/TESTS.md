# Automation API 테스트 목록

`suites/` 의 모든 테스트와 각 테스트가 확인하는 내용입니다. 실행 방법·프로필은 [README](README.md) 를 보세요.

이 파일은 `python gen_test_list.py` 가 테스트 docstring 으로 만듭니다. 직접 고치지 말고, 테스트를
추가·수정한 뒤 다시 생성해 함께 커밋하세요.

- **경우:** `parametrize` 로 한 테스트가 여러 번 도는 경우 그 목록(또는 개수)
- **전수 조사:** `suites/sweep/` 은 대상(맵·모델·템플릿)을 실행할 때 카탈로그에서 받아 오므로,
  표의 한 줄이 실제로는 대상 개수만큼 돕니다. 기본 `quick` 프로필에는 포함되지 않습니다.

| 영역 | 폴더 | 테스트 수 |
|---|---|---|
| [카탈로그 (GetObjectCatalog)](#area-catalog) | `suites/catalog/` | 5 |
| [엔티티 생성·이동·조회·삭제, 차량 설정](#area-entity) | `suites/entity/` | 31 |
| [센서 장착·설정](#area-sensor) | `suites/sensor/` | 12 |
| [주행 제어 (ManualControl, 넘겨주기, SetRoute)](#area-driving) | `suites/driving/` | 25 |
| [시나리오 운용 (Suite·Project·Scenario, 편집·재생)](#area-scenario) | `suites/scenario/` | 33 |
| [시간 모드 (GetTimeMode·SetTimeMode·StepSimulation)](#area-time_mode) | `suites/time_mode/` | 9 |
| [관측 (시점·화면 좌표·캡처·카메라 이미지)](#area-observation) | `suites/observation/` | 14 |
| [도로 조회·배치 위치 (GetRoadsNearby·GetLinkConnections·FindPlacement)](#area-map) | `suites/map/` | 25 |
| [네트워크 (템플릿·생성·수정·삭제)](#area-network) | `suites/network/` | 11 |
| [Fidelity 설정](#area-fidelity) | `suites/fidelity/` | 6 |
| [Data Gen (보드 전환·Config·Item·생성, 테스트 Suite 다음에 실행)](#area-zy_datagen) | `suites/zy_datagen/` | 16 |
| [맵 열기 (OpenMap, 마지막에 실행)](#area-zz_map) | `suites/zz_map/` | 4 |
| [전수 조사 (maps · objects · networks 프로필)](#area-sweep) | `suites/sweep/` | 7 |
| [environment](#area-environment) | `suites/environment/` | 7 |
| [zw_traffic_signal](#area-zw_traffic_signal) | `suites/zw_traffic_signal/` | 8 |
| [zx_continuous](#area-zx_continuous) | `suites/zx_continuous/` | 16 |
| **합계** | | **229** |

<a id="area-catalog"></a>

## 카탈로그 (GetObjectCatalog)

### [test_object_catalog.py](suites/catalog/test_object_catalog.py)

Object catalog: GetObjectCatalog (0x01070002).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_lists_models` | 타입 필터 없이 조회하면 모델이 하나 이상 나온다. |  |
| `test_items_have_name` | 모든 항목에 이름(name)이 있다. |  |
| `test_items_have_known_type` | 모든 항목의 type 이 알려진 EntityType 이다. |  |
| `test_details_match_type` | 항목의 details 가 그 type 에 맞는 것이다 (값이 모두 기본값이면 생략될 수 있음). |  |
| `test_filter_vehicles` | types=[VEHICLE] 로 조회하면 차량만, 전체 목록의 차량 수와 같은 개수로 나온다. |  |

<a id="area-entity"></a>

## 엔티티 생성·이동·조회·삭제, 차량 설정

### [test_entity.py](suites/entity/test_entity.py)

Entity API: CreateEntity, SetEntityTransform, ListEntities, GetEntityState, DeleteEntity, ClearEntities (0x0104xxxx) in the editing and the playing mode.

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_create_in_edit` | 편집 모드에서 이름을 준 차량을 만들면 그 이름으로 시나리오에 속하는(persistent) 엔티티가 된다. |  |
| `test_create_same_name_refused` | 이미 쓰는 이름으로 CreateEntity 하면 NAME_IN_USE 로 거절한다. |  |
| `test_create_unknown_model_refused` | 카탈로그에 없는 모델로 CreateEntity 하면 MODEL_NOT_FOUND 로 거절한다. |  |
| `test_create_incomplete_model_refused` | 목록에 있어도 Dynamics 테이블 행이 없는 차량은 MODEL_NOT_FOUND 로 거절하고 아무것도 만들지 않는다 (목록에는 남는다). |  |
| `test_create_obstacle_auto_name` | 편집 모드에서 이름 없이 장애물을 만들면 시뮬레이터가 이름을 붙여 준다. |  |
| `test_move_and_read_state` | SetEntityTransform 로 5 m 옮기고 yaw 90 으로 돌리면 GetEntityState 에 그 위치와 yaw 가 나온다. |  |
| `test_state_of_unknown_entity` | 없는 엔티티의 GetEntityState 는 ENTITY_NOT_FOUND 로 거절한다. |  |
| `test_delete_twice` | DeleteEntity 로 지운 엔티티는 목록에서 사라지고, 다시 지우면 ENTITY_NOT_FOUND 로 거절한다. |  |
| `test_deleted_in_edit_stays_deleted_in_play` | 편집 모드에서 지운 차량은 PLAY 로 바꿔도 다시 나타나지 않는다. |  |
| `test_temporary_vehicle_in_play` | PLAY 에서 만든 차량은 이번 실행에만 있는 임시 엔티티(persistent false)다. |  |
| `test_clear_refused_in_play` | PLAY 에서 ClearEntities 는 WRONG_MODE 로 거절한다. |  |
| `test_temporary_obstacle_in_play` | PLAY 에서는 장애물도 이번 실행에만 있는 임시 엔티티(persistent false)로 만든다 (MSVM-3225). |  |
| `test_clear_entities` | 편집 모드에서 ClearEntities 는 시나리오의 엔티티를 모두 지우고 지운 개수를 돌려준다 (열린 시나리오의 엔티티도 메모리에서 지워진다). |  |

### [test_vehicle_settings.py](suites/entity/test_vehicle_settings.py)

Vehicle settings: CreateEntity / SetEntitySettings / GetEntitySettings with vehicle_config (role, driving mode, control source, settings_json, initial speed).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_new_vehicle_defaults` | 설정 없이 만든 차량은 NPC 이고 제어 주체(control_source)는 NONE 이다. |  |
| `test_create_with_dynamics_settings` | DYNAMICS + settings_json(mass 1800)로 만들면 응답과 조회 모두 그 값이 적용된 전체 설정을 돌려준다. |  |
| `test_create_refused_settings` | CreateEntity 의 잘못된 settings_json(`<config>`)은 MALFORMED_REQUEST 로 거절하고, 아무것도 만들지 않는다. | settings_json with KINEMATICS, unknown key |
| `test_set_value_merges` | SetEntitySettings 로 axle1.trackWidth 만 바꾸면 그 값이 적용되고 나머지 값(mass)은 그대로다. |  |
| `test_set_refused_settings` | SetEntitySettings 의 잘못된 settings_json `<settings_json>` 은 MALFORMED_REQUEST 로 거절한다. | unknown key, wrong type, not JSON |
| `test_set_settings_json_on_kinematics_refused` | KINEMATICS 차량에 settings_json 을 주면 MALFORMED_REQUEST 로 거절한다. |  |
| `test_set_unknown_entity` | 없는 엔티티의 SetEntitySettings 는 ENTITY_NOT_FOUND 로 거절한다. |  |
| `test_role_ego_sets_defaults` | 역할을 EGO 로 바꾸면 주행 모드가 DYNAMICS, 제어 주체가 EXTERNAL_AD 로 함께 바뀐다. |  |
| `test_role_npc_sets_defaults` | 역할을 NPC 로 바꾸면 주행 모드가 KINEMATICS, 제어 주체가 INTERNAL_AI 로 함께 바뀐다. |  |
| `test_fields_in_same_request_win` | 역할과 함께 준 주행 모드·settings_json 은 역할 기본값 뒤에 적용되어 이긴다 (NPC + DYNAMICS + mass 1500). |  |
| `test_second_ego_demotes_first` | EGO 한도(기본 1대)를 넘겨 EGO 를 하나 더 만들면 먼저 있던 EGO 가 NPC 로 바뀐다. |  |
| `test_settings_kept_across_play` | 편집 모드에서 바꾼 설정은 PLAY 로 전환했다 다시 편집 모드로 돌아와도 유지되고, PLAY 중 차량 설정 변경은 WRONG_MODE 로 거절한다. |  |
| `test_create_with_role_refused_in_play` | PLAY 에서 역할(role)을 주고 CreateEntity 하면 WRONG_MODE 로 거절한다. |  |
| `test_create_with_settings_in_play` | PLAY 에서도 주행 모드와 settings_json(mass 1200)을 주고 임시 차량을 만들 수 있다. |  |
| `test_initial_speed_set_and_read` | 편집 모드에서 CreateEntity 로 준 초기 속도(10 m/s)를 GetEntitySettings 로 읽고, SetEntitySettings 로 바꾼다(MSVM-3139). |  |
| `test_initial_speed_out_of_range` | 범위(0-100 m/s)를 벗어난 초기 속도 `<speed>` 는 CreateEntity·SetEntitySettings 모두 OUT_OF_RANGE 로 거절한다. | negative, over 100 |
| `test_initial_speed_starts_play` | 편집 모드에서 초기 속도 10 m/s 를 준 차량(제어 주체 NONE)은 플레이 시작 직후 움직이고, PLAY 중 변경은 WRONG_MODE 로 거절한다. |  |
| `test_create_with_initial_speed_while_running` | 실행 중에 CreateEntity 로 초기 속도 8 m/s 를 주고 만든 임시 차량은 그 속도로 출발한다. |  |

<a id="area-sensor"></a>

## 센서 장착·설정

### [test_sensor_mount.py](suites/sensor/test_sensor_mount.py)

Sensors: mounting with CreateEntity (sensor_config), moving the mount with SetEntityTransform, and Set/GetEntitySettings with sensor_config, in the editing and the playing mode.

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_catalog_defaults` | 카탈로그의 카메라 모델은 default_settings_json(장착 직후 기본 설정)을 갖고 있다. |  |
| `test_mount_on_vehicle` | DYNAMICS 차량에 카메라를 (1.5, 0, 1.6) 위치, resolutionX 1280 으로 장착하면 부모·장착 위치·설정이 그대로 조회된다. |  |
| `test_mount_on_kinematics_vehicle` | KINEMATICS 차량에도 카메라를 장착할 수 있다. |  |
| `test_mount_lidar` | 라이다를 차량 (0, 0, 2) 에 장착하면 설정을 조회할 수 있다. |  |
| `test_mount_refused` | 장착 요청이 잘못되면(`<parent>`, `<settings>`) `<reason>` 으로 거절하고, 아무것도 장착하지 않는다. | unknown parent, unknown key |
| `test_infrastructure_sensor` | 부모 없이 만든 카메라는 월드에 서는 인프라 센서이고, mount_transform 에 월드 위치가 나온다. |  |
| `test_infrastructure_sensor_socket_refused` | 부모 없는 인프라 센서에 socket_name 을 주면 MALFORMED_REQUEST 로 거절한다. |  |
| `test_move_mount` | SetEntityTransform 로 장착 위치를 (1.0, 0.2, 2.0), yaw 10 으로 옮기면 부모 기준 mount_transform 에 그대로 나온다. |  |
| `test_set_settings_merges` | SetEntitySettings 로 resolutionY 720 만 바꾸면 그 값이 적용되고 resolutionX 1280 은 그대로다. |  |
| `test_set_settings_refused` | 센서의 SetEntitySettings 에 잘못된 값·장착 위치·차량 설정을 주면 MALFORMED_REQUEST 로 거절한다. | wrong type, mount_transform, vehicle_config on a sensor |
| `test_play_changes_dropped_on_stop` | 편집 모드 장착은 PLAY 에서도 유지되고, PLAY 중 장착·설정 변경은 이번 실행에만 적용되어 STOP 하면 사라진다. |  |
| `test_sensor_deleted_with_vehicle` | 차량을 지우면 장착된 센서도 함께 지워진다. |  |

<a id="area-driving"></a>

## 주행 제어 (ManualControl, 넘겨주기, SetRoute)

### [test_gear.py](suites/driving/test_gear.py)

Gears: SetGear (0x0104000B), MSVM-3210.

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_refused_while_stopped` | 시나리오가 실행 중이 아니면 SetGear 는 NOT_RUNNING 으로 거절한다. |  |
| `test_refused_while_running` | 실행 중 SetGear(`<entity_id>`, `<gear>`)는 `<reason>` 으로 거절한다. | no entity_id, gear -2, gear 2 (manual, kept for later), unknown entity, kinematic vehicle, no control source |
| `test_gears_taken_at_stop` | 멈춘 EXTERNAL_AD DYNAMICS 차량은 후진·중립·주행을 모두 받는다. |  |
| `test_reverse_refused_when_fast` | 앞으로 5 km/h 보다 빠르면 후진은 WRONG_MODE 로 거절하고, 멈춘 뒤에는 받는다. |  |

### [test_handover.py](suites/driving/test_handover.py)

Handing driving over while playing: SetEntitySettings with control_source alone, MANUAL <-> EXTERNAL_AD, on a running DYNAMICS vehicle (MSVM-3083).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_handover_keeps_speed` | 주행 중 EXTERNAL_AD → MANUAL 로 넘기면 속도가 유지되고 ManualControl 은 WRONG_MODE, 다시 EXTERNAL_AD 로 넘기면 첫 명령(제동)부터 따른다. |  |
| `test_refused_while_playing` | 실행 중에는 MANUAL ↔ EXTERNAL_AD 전환만 되고, `<config>` 는 WRONG_MODE 로 거절한다. | NONE, INTERNAL_AI, role with control source |
| `test_npc_handover` | DYNAMICS 차량이면 NPC 도 실행 중에 EXTERNAL_AD → MANUAL 로 넘길 수 있다. |  |
| `test_stop_restores_saved_source` | 실행 중 MANUAL 로 넘긴 제어 주체는 이번 실행에만 적용되어, STOP 하면 저장된 EXTERNAL_AD 로 돌아온다. |  |

### [test_manual_control.py](suites/driving/test_manual_control.py)

Driving by hand: ManualControl (0x01040009) and the control source it needs.

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_refused_while_stopped` | 시나리오가 실행 중이 아니면 ManualControl 은 NOT_RUNNING 으로 거절한다. |  |
| `test_manual_needs_dynamics` | KINEMATICS 차량에 제어 주체 MANUAL 을 주고 만들면 OUT_OF_RANGE 로 거절한다. |  |
| `test_manual_allowed_for_npc` | DYNAMICS 차량이면 NPC 에도 제어 주체 MANUAL 을 줄 수 있다. |  |
| `test_control_source_as_created` | 만들 때 준 제어 주체는 EXTERNAL_AD, 주지 않으면 NONE 으로 조회된다. |  |
| `test_control_source_change_refused_in_play` | 실행 중 NONE → EXTERNAL_AD 로 제어 주체를 바꾸면 WRONG_MODE 로 거절한다 (실행 중에는 MANUAL ↔ EXTERNAL_AD 만 가능). |  |
| `test_refused_while_running` | 실행 중 ManualControl(`<entity_id>`, `<inputs>`)은 `<reason>` 으로 거절한다. | no entity_id, throttle 1.5, brake -0.1, steering -2, unknown entity, kinematic vehicle, no control source |
| `test_drive` | EXTERNAL_AD DYNAMICS 차량을 ManualControl 로 가속하면 움직이고, 왼쪽으로 조향하면 yaw 가 커지고, 제동하면 멈춘다. |  |

### [test_route.py](suites/driving/test_route.py)

Routes and trajectories: SetRoute (0x0104000A) and the legacy opcode 0x1304 (MSVM-3120).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_refused_while_stopped` | 플레이 모드에서 정지 중이면 SetRoute 는 NOT_RUNNING 으로 거절한다 (START 때 사라질 경로). |  |
| `test_refused` | 실행 중 잘못된 SetRoute(`<fields>`)는 `<reason>` 으로 거절한다. | no routing_type, no waypoints, absolute time going back, relative time 0, time and speed, target_speed on trajectory, time on route, route off the road, distance without target, distance unknown target, duration 0 |
| `test_refused_for_other_drivers` | 제어 주체가 INTERNAL_AI 가 아닌 차량, 없는 차량은 거절한다. |  |
| `test_trajectory_absolute` | TRAJECTORY ABSOLUTE: 4 초에 첫 점, 8 초에 둘째 점에 도착해 멈춘다 (도로 없이도). |  |
| `test_trajectory_relative_and_speed` | TRAJECTORY RELATIVE: 구간 시간 4 초와 구간 속도 3.75 m/s(15 m → 4 초)로 ABSOLUTE 4·8 초와 같이 달린다. |  |
| `test_duration_trigger` | DURATION 트리거: 첫 점에서 3 초 서 있다가 다음 점으로 간다. |  |
| `test_closed_loop_and_replace` | closed_loop: 마지막 점 뒤 시작점으로 돌아온다. 새 SetRoute 는 진행 중인 경로를 대체한다. |  |
| `test_route_on_lane` | ROUTE: 차선 위 점을 target_speed 로 따라가 마지막 점에서 멈춘다. |  |
| `test_legacy_opcode` | 0x1304 는 같은 요청을 바이트 배치로 받아 SetRoute 와 같이 동작하고, 레거시 응답(결과 코드)을 준다. |  |
| `test_edit_mode_keeps_route` | 편집 모드의 SetRoute 는 차량의 경로(에디터 경로)로 들어가고, 플레이를 시작하면 그 경로로 달린다. |  |

<a id="area-scenario"></a>

## 시나리오 운용 (Suite·Project·Scenario, 편집·재생)

### [test_open_suite.py](suites/scenario/test_open_suite.py)

Suite loading: OpenSuite and SelectScenario (0x01050002-3) with the test suite in fixtures/.

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_open_suite_selects_scenario` | 테스트 Suite 를 열고 시나리오를 선택하면, 상태 조회에 그 Suite·프로젝트·시나리오가 나오고 준비 완료(ready)다. |  |
| `test_open_missing_suite` | 없는 Suite 파일을 열면 FILE_NOT_FOUND 로 거절한다. |  |

### [test_rename.py](suites/scenario/test_rename.py)

Names: Rename (0x01050007) of the open suite, a project and a scenario (MSVM-3138).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_rename_suite` | Suite 이름을 바꾸면 응답과 GetScenarioStatus 에 새 이름이 나오고, 같은 이름으로 다시 바꾸면 그대로 성공한다. |  |
| `test_rename_project` | 현재 Project 를 이름 없이 지정해 바꾸면 Suite 의 Project 목록에 새 이름이 나온다. |  |
| `test_rename_scenario` | 현재 Scenario 를 이름 없이 지정해 바꾸면 선택된 Scenario 이름과 Project 의 목록이 바뀐다. |  |
| `test_rename_case_only` | 대소문자만 다른 이름으로 바꾸는 것은 자기 자신과의 중복이 아니므로 허용한다. |  |
| `test_rename_scenario_in_use` | 같은 Project 의 다른 Scenario 이름(대소문자 무시)으로 바꾸면 NAME_IN_USE 로 거절한다. |  |
| `test_rename_invalid_name` | 이름 규칙(80자·확장자 포함, 허용 문자, 앞뒤 공백)을 어긴 이름 ``<new_name>`` 은 `<reason>` 으로 거절한다. | empty, slash, edge space, too long with extension |
| `test_rename_unknown` | 없는 Project / Scenario 를 바꾸려 하면 ENTITY_NOT_FOUND 로 거절한다. |  |
| `test_rename_no_target` | target 을 주지 않으면 MISSING_FIELD 로 거절한다. |  |
| `test_rename_while_running` | 시나리오 실행 중 Rename 은 BUSY 로 거절한다. |  |

### [test_rename_projects.py](suites/scenario/test_rename_projects.py)

Names with several projects: Rename (0x01050007) in a suite of two projects (MSVM-3138).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_two_projects_opened` | 복사본 Suite 에 두 Project 가 같은 이름의 Scenario 를 들고 열린다. |  |
| `test_rename_other_project` | 선택되지 않은 Project 를 이름으로 지정해 바꾸면 그 Project 만 바뀌고 선택은 그대로다. |  |
| `test_rename_project_in_use` | 다른 Project 의 이름(대소문자 무시)으로 바꾸면 NAME_IN_USE 로 거절한다. |  |
| `test_rename_scenario_of_other_project` | 다른 Project 의 같은 이름 Scenario 를 바꾸면 그 Project 의 것만 바뀌고 선택된 Scenario 는 그대로다. |  |
| `test_scenario_name_of_other_project_allowed` | Scenario 이름 중복은 같은 Project 안에서만 본다: 다른 Project 에 있는 이름으로는 바꿀 수 있다. |  |
| `test_current_scenario_of_other_project` | 선택되지 않은 Project 에 scenario_name 없이 요청하면 대상이 없으므로 ENTITY_NOT_FOUND 로 거절한다. |  |
| `test_select_after_rename` | 이름을 바꾼 Project 의 Scenario 를 새 이름으로 선택할 수 있다. |  |

### [test_scenario_operation.py](suites/scenario/test_scenario_operation.py)

Scenario operation: SelectScenario, SetScenarioMode, ControlScenario, SaveSuite (0x0105xxxx).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_select_first_scenario` | 시나리오 이름 없이 프로젝트만 주면 그 프로젝트의 첫 시나리오를 선택한다. |  |
| `test_select_unknown` | 없는 프로젝트/시나리오 `<fields>` 를 선택하면 ENTITY_NOT_FOUND 로 거절한다. | unknown project, unknown scenario |
| `test_pause_while_stopped` | 실행 중이 아닐 때 PAUSE 는 NOT_RUNNING 으로 거절한다. |  |
| `test_run_controls` | START 후 PLAYING, 다시 START 는 BUSY, PAUSE 후 PAUSED, RESUME 후 PLAYING, STOP 후 STOPPED. |  |
| `test_start_in_edit_mode` | 편집 모드에서 START 는 WRONG_MODE 로 거절한다. |  |
| `test_switch_edit_to_play` | 편집 모드에서 편집을 유지한 채 플레이 모드로 전환하면 모드가 PLAY 가 되고 준비 완료다. |  |
| `test_save_while_running` | 시나리오 실행 중 SaveSuite 는 BUSY 로 거절한다. |  |
| `test_save_relative_path` | 상대 경로로 SaveSuite 를 요청하면 MALFORMED_REQUEST 로 거절한다. |  |
| `test_save_as` | 다른 이름으로 저장은 File > Save As 와 같다: 경로를 작업 폴더로 보고 <경로>/suites/<이름>/<이름>.msuite 에 쓰며, 같은 이름이 있으면 '<이름>(1)' 로 새로 만든다. |  |

### [test_states.py](suites/scenario/test_states.py)

Run states and mode switches (AutomationApi.md chapter 3).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_completed_state` | 스스로 끝난 시나리오는 GetScenarioStatus 와 GetSimulatorSummary 모두 COMPLETED 다. |  |
| `test_completed_is_not_running` | 끝난(COMPLETED) 시나리오는 실행 중이 아니므로 `<action>` 은 NOT_RUNNING 으로 거절한다. | action 2가지 |
| `test_completed_becomes_ready` | 끝난(COMPLETED) 시나리오는 객체를 잠시 다시 만들 수 있지만 곧 ready 가 true 가 되고, 상태는 COMPLETED 로 남는다. |  |
| `test_start_again_after_completed` | 끝난 시나리오는 ready 가 된 뒤 다시 START 할 수 있고, 그 뒤 STOP 하면 STOPPED 다 (COMPLETED 가 아님). |  |
| `test_state_right_after_controls` | START·STOP 은 작업이 끝난 뒤 응답하므로, 응답 직후 상태가 각각 PLAYING·STOPPED 다. |  |
| `test_mode_switch_answers_when_ready` | `<start>` 에서 `<target>` 로 전환하면 객체가 다시 만들어진 뒤 응답하므로, 응답 직후 모드가 바뀌어 있고 ready 이며 엔티티 조회가 된다. | PLAY to EDIT, EDIT to PLAY |

<a id="area-time_mode"></a>

## 시간 모드 (GetTimeMode·SetTimeMode·StepSimulation)

### [test_time_mode.py](suites/time_mode/test_time_mode.py)

Time mode API: GetTimeMode, SetTimeMode, StepSimulation (0x01020001-3).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_read` | 현재 시간 모드 설정을 읽을 수 있다 (GetTimeMode). |  |
| `test_set_same_setting` | 읽은 설정을 그대로 다시 저장하면 받아들인다. |  |
| `test_set_refuses_out_of_range` | 범위를 벗어난 값 `<change>` 은 OUT_OF_RANGE 로 거절한다. | target_fps 5, physics_delta_time_ms 0, mode UNSPECIFIED |
| `test_target_rtf_in_range` | 고정 스텝에서 범위(0.1~8, 0 은 최대 속도) 안의 배속 `<rtf>` 을 설정하면 그 값 그대로 저장된다. | rtf 7가지 |
| `test_target_rtf_refuses_out_of_range` | 범위(0.1~8, 0)를 벗어난 배속 `<rtf>` 은 OUT_OF_RANGE 로 거절한다. | rtf 4가지 |
| `test_target_rtf_ignored_with_client_stepping` | 클라이언트 스텝 진행에서는 배속을 쓰지 않으므로, 범위를 벗어난 배속을 줘도 거절하지 않는다. |  |
| `test_step_while_stopped` | 시나리오가 실행 중이 아닐 때 StepSimulation 은 NOT_RUNNING 으로 거절한다. |  |
| `test_fixed_client_stepping` | 고정 스텝 + 클라이언트 스텝 진행: 실행 중 설정 변경은 BUSY, 10 스텝 요청 시 step_index 와 시뮬레이션 시간이 정확히 10 스텝(10/50 초)만큼 진행, 0 스텝은 OUT_OF_RANGE. |  |
| `test_step_refused_in_variable` | 가변 스텝(VARIABLE)으로 실행 중일 때 StepSimulation 은 WRONG_MODE 로 거절한다. |  |

<a id="area-observation"></a>

## 관측 (시점·화면 좌표·캡처·카메라 이미지)

### [test_observation.py](suites/observation/test_observation.py)

Observation API: GetViewpoint, ScreenToWorld, SetViewpoint, CaptureMainView, GetCameraImage (0x01080001-5).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_get_viewpoint` | 현재 시점의 화각·창 크기·모드를 읽을 수 있다. |  |
| `test_screen_to_world_center` | 화면 가운데 (0.5, 0.5) 의 ScreenToWorld 결과가 GetViewpoint 의 center 와 같은 지점이다 (0.5 m 이내). |  |
| `test_screen_to_world_out_of_range` | 화면 밖 좌표 (u `<u>`, v `<v>`) 는 OUT_OF_RANGE 로 거절한다. | u 1.5, v -0.1 |
| `test_top_down` | top_down 으로 지점을 내려다보면 카메라가 그 지점보다 30 m 넘게 위에 있고 모드는 FREE 다. |  |
| `test_look_at` | look_at (30 m, yaw 90, pitch 30) 후 카메라 방향이 그 값이고, 지점이 화면 가운데 광선 위에 있다. |  |
| `test_look_at_distance_zero` | look_at 거리 0 (0 보다 커야 함) 은 OUT_OF_RANGE 로 거절한다. |  |
| `test_set_viewpoint_empty` | 시점 종류 없이 SetViewpoint 를 요청하면 MISSING_FIELD 로 거절한다. |  |
| `test_follow_while_editing` | 편집 모드에서 차량 따라가기(follow)는 WRONG_MODE 로 거절한다. |  |
| `test_follow_while_playing` | 재생 중에는 차량을 따라갈 수 있고, GetViewpoint 가 그 차량을 대상으로 보고한다. |  |
| `test_follow_mode_free` | 따라가기 모드로 FREE 를 주면 OUT_OF_RANGE 로 거절한다. |  |
| `test_capture_main_view` | 메인 화면을 `<fields>` 로 캡처하면 그 형식의 이미지와 요청한 크기를 돌려준다. | JPEG, PNG 320x180 |
| `test_capture_width_out_of_range` | 캡처 너비 8 (허용 16~3840) 은 OUT_OF_RANGE 로 거절한다. |  |
| `test_camera_image_unknown_entity` | 없는 엔티티의 카메라 이미지를 요청하면 ENTITY_NOT_FOUND 로 거절한다. |  |
| `test_camera_sensor_image` | 재생 중 차량에 단 카메라 센서의 이미지를 받을 수 있다 (JPEG 또는 PNG, 크기와 시뮬레이션 시간 포함). |  |

<a id="area-map"></a>

## 도로 조회·배치 위치 (GetRoadsNearby·GetLinkConnections·FindPlacement)

### [test_placement.py](suites/map/test_placement.py)

FindPlacement (0x01090003) in every mode: near a point, in view, latitude / longitude, random, near a junction and relative to a vehicle. Each place must lie on the lane it names, facing its way.

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_near_point` | near_point 로 찾은 자리는 그 차선 중심선 위에서 차선 방향을 향한다. |  |
| `test_in_view_point_by_default` | in_view 는 기본(POINT)으로 화면 가운데 지점을 그대로 주고, 차선 필드는 없다 (MSVM-3051). |  |
| `test_in_view_lane_matches_near_point` | in_view 를 LANE 으로 주면 화면 가운데 지점의 near_point 와 같은 차선을 준다. |  |
| `test_in_view_lane_number_needs_lane_target` | in_view 의 lane_number 는 LANE 에서만 쓸 수 있어, POINT(기본) 와 함께 주면 MALFORMED_REQUEST 로 거절한다. |  |
| `test_in_view_lane_1` | in_view 를 LANE·차선 번호 1 로 주면 교차로 밖의 1 차선 위 자리를 준다. |  |
| `test_latitude_longitude` | 맵 원점의 위경도로 찾은 자리와 맵 좌표 (0, 0) 으로 찾은 자리가 같다 (1 m 이내). |  |
| `test_random_same_seed` | random 은 같은 seed 면 같은 자리를 주고, 교차로 밖 차선 위, 화면 가운데에서 100 m 이내다. |  |
| `test_near_junction` | near_junction 은 가장 가까운 교차로 가운데(5 m 이내)의 그 교차로 차선 위 자리를 준다. |  |
| `test_relative_own_lane` | relative (ahead 0) 는 차량이 있는 차선 위 자리를 준다. |  |
| `test_relative_ahead` | relative ahead_m `<ahead>` 는 차선을 따라 약 10 m 떨어진 차선 위 자리이고, 차량 자신은 가장 가까운 엔티티로 치지 않는다. | ahead 10, behind 10 |
| `test_relative_beside` | relative lane_offset `<side>` 는 차선 번호가 하나 다른 옆 차선을 주고, 옆 차선이 없으면 PLACEMENT_NOT_FOUND 로 거절한다. | left, right |
| `test_refused` | 잘못된 요청 `<mode>` 은 `<reason>` 으로 거절한다. | no mode, near_point without a point, random radius 301, lane_offset 4, unknown entity |
| `test_lane_99` | 없는 차선 번호(99)를 요청하면 PLACEMENT_NOT_FOUND 로 거절한다. |  |

### [test_road_info.py](suites/map/test_road_info.py)

Road data API: GetRoadsNearby, GetLinkConnections (0x01090001-2).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_lanes_nearest_first` | 주변 차선은 가까운 순서로 정렬되어 있다. |  |
| `test_lanes_within_radius` | 돌려받은 차선은 모두 요청 반경 안에 있다. |  |
| `test_lane_shape` | 모든 차선의 중심선은 2 점 이상이고 차선 번호는 1 부터 시작한다. |  |
| `test_max_lanes_truncates` | max_lanes 1 을 주면 차선 하나만 돌려주고 truncated 가 켜진다. |  |
| `test_link_connections_match` | GetLinkConnections 로 읽은 차선은 GetRoadsNearby 의 같은 차선과 도로·앞뒤 연결이 같다. |  |
| `test_finer_tolerance_keeps_points` | 단순화 허용 오차를 줄이면(0.01 m) 중심선 점 수가 같거나 늘어난다. |  |
| `test_successors_name_it_back` | 차선의 다음 차선(successor)은 그 차선을 이전 차선(predecessor)으로 가리킨다. |  |
| `test_left_lane_number` | 같은 도로의 왼쪽 차선(차로 변경)은 차선 번호가 하나 작다 (중앙선 쪽). |  |
| `test_junction_entries_lead_in` | 교차로의 진입 차선은 다음 차선을 통해 그 교차로 안으로 이어진다. |  |
| `test_roads_nearby_out_of_range` | 범위를 벗어난 값 `<fields>` 은 OUT_OF_RANGE 로 거절한다. | radius_m 301, max_lanes 201, simplify_tolerance_m -1 |
| `test_unknown_link` | 없는 차선 id 는 LINK_NOT_FOUND 로 거절한다. |  |
| `test_empty_link` | 차선 id 없이 요청하면 MISSING_FIELD 로 거절한다. |  |

<a id="area-network"></a>

## 네트워크 (템플릿·생성·수정·삭제)

### [test_network.py](suites/network/test_network.py)

Networks API: GetNetworkTemplates, CreateNetwork, ListNetworks, UpdateNetwork, RemoveNetwork (0x010A0001-5).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_templates` | 메시지 템플릿 목록을 읽을 수 있고, 각 템플릿에 이름·프로토콜·방향이 있다. |  |
| `test_create_send` | `<protocol>` 송신 템플릿으로 네트워크를 만들면 프로토콜은 템플릿을 따르고 주소(9000 번대 포트)나 토픽(/morai/...)과 60 Hz 가 정해진다. | UDP, ROS2 |
| `test_create_without_entity_warns` | 엔티티 데이터를 보내는 템플릿을 엔티티 없이 만들면 받아들이되 경고를 준다. |  |
| `test_receive_warns_without_external_ad` | 수신(제어) 네트워크 `<template_name>` 을 control_source 가 EXTERNAL_AD 가 아닌 차량에 연결하면 받아들이되 경고를 준다. | template_name 3가지 |
| `test_list_and_update` | 만든 네트워크가 목록에 나오고, 끄고 30 Hz 로 바꾸면 그대로 반영된다. |  |
| `test_remove` | 네트워크를 지우면 목록에서 사라진다. |  |
| `test_create_refused` | 잘못된 생성 요청(`<network>`)은 `<reason>` 으로 거절한다. | no name, name with space, unknown template |
| `test_create_same_name` | 이미 있는 이름으로 다시 만들면 NAME_IN_USE 로 거절한다. |  |
| `test_update_hz_out_of_range` | 전송 주기 101 Hz(허용 1~100)는 OUT_OF_RANGE 로 거절한다. |  |
| `test_unknown_network` | 없는 네트워크를 `<op>` 하면 NETWORK_NOT_FOUND 로 거절한다. | update, remove |
| `test_create_refused_in_play` | 재생 모드(SCENARIO_MODE_PLAY)에서 네트워크를 만들면 WRONG_MODE 로 거절한다. |  |

<a id="area-fidelity"></a>

## Fidelity 설정

### [test_fidelity.py](suites/fidelity/test_fidelity.py)

Precision/flow regions: GetFidelityConfig, SetFidelityConfig, GetFidelityState, GetOverlapStats (0x01010005-8).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_read_config` | 현재 정밀/흐름 영역 설정을 읽을 수 있다 (GetFidelityConfig). |  |
| `test_read_state` | 판정 상태를 읽을 수 있고, 엔티티마다 entity_id 가 있다 (GetFidelityState). |  |
| `test_read_overlap_stats` | 겹침 통계를 읽을 수 있다 (GetOverlapStats). |  |
| `test_set_same_setting` | 읽은 설정을 그대로 다시 저장하면 받아들인다. |  |
| `test_set_refuses_out_of_range` | 범위를 벗어난 값 `<change>` 은 OUT_OF_RANGE 로 거절하고 설정은 바뀌지 않는다. | release < precision, precision 0, hold_time -1, max_precision_vehicles 0, overlap_resolve_time 0, stuck_time 0 |
| `test_set_while_running` | 시나리오 실행 중 SetFidelityConfig 는 BUSY 로 거절한다. |  |

<a id="area-zy_datagen"></a>

## Data Gen (보드 전환·Config·Item·생성, 테스트 Suite 다음에 실행)

### [test_datagen.py](suites/zy_datagen/test_datagen.py)

Data Gen: SetSimulatorMode(SIMULATOR_MODE_DATAGEN), LoadDataGenConfig, SaveDataGenConfig, AddDataGenItem, SelectDataGenItem, StartDataGen, StopDataGen, GetDataGenStatus (0x010B0001-7), StartDataGenBatch, CancelDataGenBatch, GetDataGenBatchStatus (0x010B0008-A, MSVM-3155).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_status_answers_anywhere` | GetDataGenStatus 는 Data Gen 보드가 아니어도 응답한다. |  |
| `test_refused_off_board` | Data Gen 보드가 아니면 생성 시작·선택·불러오기를 WRONG_MODE 로 거절한다. |  |
| `test_mode_is_datagen` | SetSimulatorMode(SIMULATOR_MODE_DATAGEN) 로 Data Gen 보드가 열리고, GetSimulatorSummary.mode 가 DATAGEN 이다. |  |
| `test_missing_fields` | 빈 경로는 MISSING_FIELD 로 거절한다 (LoadDataGenConfig·SaveDataGenConfig·AddDataGenItem). |  |
| `test_file_not_found` | 없는 Config·mrf 파일은 FILE_NOT_FOUND 로 거절한다. |  |
| `test_stop_without_run` | 생성 중이 아닐 때 StopDataGen 은 NOT_RUNNING 으로 거절한다. |  |
| `test_add_item` | mrf 를 추가하면 맵 이름이 있는 Item 으로 응답하고, 선택되어 준비가 끝난다. 같은 mrf 를 다시 추가하면 already_listed 이다. |  |
| `test_select_out_of_range` | 목록에 없는 Item 번호는 OUT_OF_RANGE 로 거절한다. |  |
| `test_save_and_load_config` | Config 를 저장하고 다시 불러오면 같은 Item 목록으로 응답하고, config_path 가 그 파일이다. |  |
| `test_item_that_cannot_open` | 열 수 없는 mrf 가 든 Config 를 불러오면 그 Item 에 error 가 있고, 선택은 NOTHING_LOADED 로 거절한다. |  |
| `test_generate_to_end` | 선택한 Item 을 끝까지 생성하면 DONE 이 되고 job_summary.json 경로와 저장 프레임 수가 있으며, Item 상태도 DONE 이다. |  |
| `test_stop_run` | 생성 중에는 불러오기·추가·선택·시작을 BUSY 로 거절하고, StopDataGen 하면 STOPPED 로 끝난다. |  |
| `test_replay_with_objects_appearing_later` | 객체가 모두 재생 중에 등장하는 리플레이(시작 시점에 객체 없음)도 준비 완료되고, 끝까지 생성된다 (MSVM-3203). |  |
| `test_batch_refusals` | 배치는 없는 Item 번호·중복 번호를 OUT_OF_RANGE 로, 배치가 없을 때 취소를 NOT_RUNNING 으로 거절한다. |  |
| `test_batch_runs_items` | 두 Item 을 배치로 돌리면 차례로 DONE 이 되고, 각 job_NN 폴더와 batch_summary.json 이 생긴다. |  |
| `test_batch_cancel` | 배치를 취소하면 생성 중인 Item 은 STOPPED, 남은 Item 은 SKIPPED 이고 배치는 CANCELED 로 끝난다. |  |

<a id="area-zz_map"></a>

## 맵 열기 (OpenMap, 마지막에 실행)

### [test_open_map.py](suites/zz_map/test_open_map.py)

Map loading: OpenMap (0x01010003).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_open_map` | GetMapCatalog 의 맵을 열면 그 맵 이름으로 응답하고, 같은 맵을 다시 열면 바로(10초 이내) 응답한다. |  |
| `test_open_map_named` | 이름을 주면 그 이름으로 새 Suite·Project·Scenario 를 만들고(열린 맵이어도), 같은 이름으로 다시 열면 그대로 둔다. |  |
| `test_open_map_bad_name` | 이름 규칙을 어긴 `<field>` 는 맵을 열기 전에 MALFORMED_REQUEST 로 거절한다. | field 3가지 |
| `test_open_unknown_map` | GetMapCatalog 에 없는 맵을 열면 MAP_NOT_FOUND 로 거절한다. |  |

<a id="area-sweep"></a>

## 전수 조사 (maps · objects · networks 프로필)

### [test_maps.py](suites/sweep/test_maps.py)

Sweep: every map in GetMapCatalog (marker `maps`; run with `run_all.py maps`).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_map` | 맵 `<map>` 을 열면 준비 완료가 되고, 화면이 렌더링되며, 도로가 있으면 차량을 차선에 놓고 재생해도 맵 위에 남는다. |  |

### [test_networks.py](suites/sweep/test_networks.py)

Sweep: every network template in GetNetworkTemplates (marker `networks`; run with `run_all.py networks`).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_network_template` | 템플릿 `<template>` 으로 네트워크를 만들어 재생하면 동작하고(UDP 송신은 패킷 수신까지 확인), 삭제할 수 있다. |  |

### [test_objects.py](suites/sweep/test_objects.py)

Sweep: every object model in GetObjectCatalog (markers `objects` and `vehicles` / `pedestrians` / `obstacles` / `sensors`; run with `run_all.py objects` or one of those).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_vehicle` | 차량 모델 `<vehicle>` 을 생성·조회·재생·삭제할 수 있다. |  |
| `test_pedestrian` | 보행자 모델 `<pedestrian>` 을 명세대로 지면 + 허리 높이에 생성·조회·재생·삭제할 수 있다. |  |
| `test_pedestrian_at_ground` | 보행자 모델 `<pedestrian>` 을 지면 높이(허리까지 묻힘)로 만들어도 재생 중 바닥을 뚫고 떨어지지 않는다 (MSVM-3127). |  |
| `test_obstacle` | 장애물 모델 `<obstacle>` 을 생성·조회·재생·삭제할 수 있다. |  |
| `test_sensor` | 센서 모델 `<sensor>` 을 차량에 장착·조회하고, 재생 중 데이터(카메라는 이미지)를 받을 수 있으며 삭제된다. |  |

<a id="area-environment"></a>

## environment

### [test_environment.py](suites/environment/test_environment.py)

Environment: GetWeatherPresets, SetEnvironment (0x010D0001-2).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_presets` | GetWeatherPresets 는 SetEnvironment 가 받는 프리셋 이름과 표시 이름, 지금 환경을 알려 준다. |  |
| `test_preset_and_time` | 프리셋과 시간을 바꾸면 적용된 값과 범위(이번 실행)를 돌려주고, 조회에도 그대로 보인다. |  |
| `test_single_values` | 구름·안개·강수·바람·노면·마찰을 하나씩 주면 그 값이 적용된다. 시간만 주지 않은 값은 그대로다. |  |
| `test_brought_into_range` | 범위 밖 값은 범위 안으로 맞춰서 적용하고, 맞춘 값을 돌려준다 (안개 50~1000 m, 바람 0~70 m/s). |  |
| `test_refusals` | 없는 프리셋, 범위 밖 시간·구름량, 음수 강수는 아무것도 바꾸지 않고 OUT_OF_RANGE. |  |
| `test_editing_scope` | 편집 중에 바꾸면 시나리오의 환경이 된다 (scope SCENARIO). 시간은 원래대로 돌려놓는다. |  |
| `test_preset_resets_single_values` | 프리셋을 주면 그 프리셋 값으로 돌아간다. 지금과 같은 프리셋이어도 전에 넣은 개별 값(안개·눈)은 남지 않는다. |  |

<a id="area-zw_traffic_signal"></a>

## zw_traffic_signal

### [test_traffic_signal.py](suites/zw_traffic_signal/test_traffic_signal.py)

Traffic signals: GetTrafficSignals, SetIntersectionPhase, FixTrafficLight, ReleaseTrafficLight (0x010E0001-4).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_fixture_map_has_none` | 신호 교차로가 없는 맵(테스트베드)에서는 빈 목록이고, 없는 교차로 id 는 SIGNAL_NOT_FOUND. |  |
| `test_changes_refused_while_editing` | 편집 중에는 바꾸는 세 명령 모두 WRONG_MODE (시작할 때 맵의 신호 계획으로 돌아가므로). |  |
| `test_missing_fields` | 빠진 id·전구는 MISSING_FIELD, 없는 id 는 SIGNAL_NOT_FOUND. |  |
| `test_list_and_table` | 교차로마다 현재 phase·경과/남은 시간·전구를 알려 주고, include_phase_table 이면 phase 표도 준다. |  |
| `test_set_phase` | 다른 phase 로 옮기면 그 phase 의 시작(경과 거의 0)이 되고, 조회에도 같은 phase 로 보인다. |  |
| `test_fix_and_release` | 고정하면 모든 phase 에서 그 상태가 되고(표 버전 바뀜, fixed_light_ids), 해제하면 원래 표로 돌아간다. |  |
| `test_fix_refusals` | 전구 수가 다르거나 종류·색을 바꾸거나 상태를 비우면 OUT_OF_RANGE, 없는 신호등은 SIGNAL_NOT_FOUND. |  |
| `test_kept_until_stop` | 시작 전에 고정한 신호등은 실행 내내 유지되고, 정지하면 맵의 신호 계획으로 돌아간다. |  |

<a id="area-zx_continuous"></a>

## zx_continuous

### [test_continuous.py](suites/zx_continuous/test_continuous.py)

Continuous: StartContinuousSession, StopContinuousSession, GetContinuousSessionState, GetContinuousEgoProfiles, LoadContinuousScenarios, CompleteContinuousHandles, ReleaseContinuousHandles, SetContinuousEgo, RemoveContinuousEgos (0x010C0001-9) and the notifications ContinuousHandleCompleted (0x010C8001) and ContinuousSessionEnded (0x010C8002).

| 테스트 | 확인 내용 | 경우 |
|---|---|---|
| `test_state_without_session` | GetContinuousSessionState 는 세션 없이도 응답하고, 열린 Suite·Project·시나리오를 알려 준다. |  |
| `test_refused_off_board` | Continuous 보드가 아니면 세션 명령은 WRONG_MODE 로 거절된다. |  |
| `test_missing_fields` | 필수 필드가 비면 MISSING_FIELD. |  |
| `test_start_session` | StartContinuousSession 은 세션이 돌기 시작하면 응답하고, 시작 시나리오가 h1 이 된다. |  |
| `test_start_again_refused` | 세션이 도는 중에 다시 시작하면 BUSY. |  |
| `test_wrong_session_id` | 다른 session_id 를 주면 NOT_RUNNING 으로 거절되고 아무것도 바뀌지 않는다. |  |
| `test_load_and_release` | 같은 시나리오를 두 번 로드하면 서로 다른 핸들이 되고, 해제한 핸들은 RELEASED 로 남는다. |  |
| `test_load_unknown_scenario` | Project 에 없는 시나리오가 하나라도 있으면 아무것도 로드하지 않는다. |  |
| `test_complete_notifies` | CompleteContinuousHandles 는 핸들을 COMPLETED 로 바꾸고 ContinuousHandleCompleted(reason user) 를 보낸다. |  |
| `test_stop_trigger_completes` | StopTrigger 가 발동한 핸들은 COMPLETED(stop_trigger) 가 되고 알림이 온다. 세션은 계속 돈다. |  |
| `test_ego_refusals` | Ego 가 없는 세션: 프로파일 조회는 되고, 없는 프로파일·없는 Ego·매핑 밖 이름은 거절된다. |  |
| `test_stop_session_notifies` | StopContinuousSession 은 종료 정보로 응답하고 ContinuousSessionEnded 를 보낸다. 상태 조회에도 남는다. |  |
| `test_release_base_ends_session` | h1 을 해제하면 세션이 끝나고 ContinuousSessionEnded(base_released) 가 온다. |  |
| `test_flow_with_scenarios` | 시나리오를 Ego 위치에 맞춰 불러오고 끝내는 세션 한 번: 끼어들기·보행자가 실제로 발현되고, 완료·해제·Ego 명령이 이어진다. |  |
| `test_objects_in_session` | 세션 중 CreateEntity·DeleteEntity (MSVM-3205): 보행자·장애물도 세션 객체로 추가되고, 겹치는 차량은 빠지며, 시나리오(핸들) 객체는 지울 수 없다. |  |
| `test_environment_in_session` | 세션 중 SetEnvironment (MSVM-3052): 세션 동안만 적용되고 세션 로그에 출처 api 로 남는다. |  |
