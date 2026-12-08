"""Environment: GetWeatherPresets, SetEnvironment (0x010D0001-2).

Rules from the Environment messages in simulator.proto and AutomationApi.md 5.15 (MSVM-3052). The changes
are made in SCENARIO_MODE_PLAY (this run only: the next start restores the scenario's environment), except
the editing-scope test, which sets the fixture scenario's time back.
"""

from __future__ import annotations

import pytest

from common.helpers import expect_error

# Synced to the public SimControl repository (tools/sync_to_simcontrol.py).
pytestmark = pytest.mark.public


def presets(client) -> list:
    return client.call("GetWeatherPresets").get("presets", [])


def other_preset(client) -> str:
    names = [p["name"] for p in presets(client)]
    return next(n for n in names if n != "SUNNY")


def test_presets(client, suite):
    """GetWeatherPresets 는 SetEnvironment 가 받는 프리셋 이름과 표시 이름, 지금 환경을 알려 준다."""
    answer = client.call("GetWeatherPresets")
    listed = answer.get("presets", [])
    assert len(listed) >= 10
    assert "SUNNY" in [p["name"] for p in listed]
    assert all(p.get("display_name") for p in listed)
    current = answer.get("current", {})
    assert current.get("preset") in [p["name"] for p in listed]
    assert 0 <= current.get("hour", 0) <= 23
    # The test bed (the fixture suite's map) has no sky: the values change but are not drawn
    if client.call("GetSimulatorSummary").get("map_name") == "testbed_01":
        assert answer.get("rendered", False) is False


def test_preset_and_time(client, play_mode):
    """프리셋과 시간을 바꾸면 적용된 값과 범위(이번 실행)를 돌려주고, 조회에도 그대로 보인다."""
    name = other_preset(client)
    answer = client.call("SetEnvironment", preset=name, hour=18, minute=45)
    applied = answer.get("applied", {})
    assert applied.get("preset") == name
    assert applied.get("hour") == 18 and applied.get("minute") == 45
    assert answer.get("scope") == "ENVIRONMENT_SCOPE_RUN"
    current = client.call("GetWeatherPresets").get("current", {})
    assert current.get("preset") == name and current.get("hour") == 18


def test_single_values(client, play_mode):
    """구름·안개·강수·바람·노면·마찰을 하나씩 주면 그 값이 적용된다. 시간만 주지 않은 값은 그대로다."""
    before = client.call("GetWeatherPresets").get("current", {})
    applied = client.call("SetEnvironment", cloud_cover_oktas=6, fog_visual_range_m=300.0,
                          precipitation_type="PRECIPITATION_TYPE_RAIN", precipitation_intensity_mmh=20.0,
                          wind_speed_mps=5.0, wind_direction_deg=90.0,
                          road_wetness="ROAD_WETNESS_WET_WITH_PUDDLES", friction_scale=0.6).get("applied", {})
    assert applied.get("cloud_cover_oktas") == 6
    assert applied.get("fog_visual_range_m") == pytest.approx(300.0)
    assert applied.get("precipitation_type") == "PRECIPITATION_TYPE_RAIN"
    assert applied.get("precipitation_intensity_mmh") == pytest.approx(20.0)
    assert applied.get("wind_speed_mps") == pytest.approx(5.0)
    assert applied.get("wind_direction_deg") == pytest.approx(90.0)
    assert applied.get("road_wetness") == "ROAD_WETNESS_WET_WITH_PUDDLES"
    assert applied.get("friction_scale") == pytest.approx(0.6)
    assert applied.get("hour", 0) == before.get("hour", 0) and applied.get("minute", 0) == before.get("minute", 0)


def test_brought_into_range(client, play_mode):
    """범위 밖 값은 범위 안으로 맞춰서 적용하고, 맞춘 값을 돌려준다 (안개 50~1000 m, 바람 0~70 m/s)."""
    applied = client.call("SetEnvironment", fog_visual_range_m=10.0, wind_speed_mps=100.0).get("applied", {})
    assert applied.get("fog_visual_range_m") == pytest.approx(50.0)
    assert applied.get("wind_speed_mps") == pytest.approx(70.0)


def test_refusals(client, play_mode):
    """없는 프리셋, 범위 밖 시간·구름량, 음수 강수는 아무것도 바꾸지 않고 OUT_OF_RANGE."""
    before = client.call("GetWeatherPresets").get("current", {})
    expect_error(lambda: client.call("SetEnvironment", preset="NO_SUCH_WEATHER"), "OUT_OF_RANGE")
    expect_error(lambda: client.call("SetEnvironment", hour=24), "OUT_OF_RANGE")
    expect_error(lambda: client.call("SetEnvironment", preset=other_preset(client), cloud_cover_oktas=10), "OUT_OF_RANGE")
    expect_error(lambda: client.call("SetEnvironment", precipitation_intensity_mmh=-1.0), "OUT_OF_RANGE")
    assert client.call("GetWeatherPresets").get("current", {}).get("preset") == before.get("preset")


def test_editing_scope(client, edit_mode):
    """편집 중에 바꾸면 시나리오의 환경이 된다 (scope SCENARIO). 시간은 원래대로 돌려놓는다."""
    before = client.call("GetWeatherPresets").get("current", {})
    answer = client.call("SetEnvironment", hour=9, minute=0)
    assert answer.get("scope") == "ENVIRONMENT_SCOPE_SCENARIO"
    assert answer.get("applied", {}).get("hour") == 9
    client.call("SetEnvironment", hour=before.get("hour", 0), minute=before.get("minute", 0))


def test_preset_resets_single_values(client, play_mode):
    """프리셋을 주면 그 프리셋 값으로 돌아간다. 지금과 같은 프리셋이어도 전에 넣은 개별 값(안개·눈)은 남지 않는다."""
    client.call("SetEnvironment", preset="SUNNY")
    sunny = client.call("GetWeatherPresets").get("current", {})
    client.call("SetEnvironment", fog_visual_range_m=60.0, precipitation_type="PRECIPITATION_TYPE_SNOW",
                precipitation_intensity_mmh=5.0)
    applied = client.call("SetEnvironment", preset="SUNNY").get("applied", {})
    assert applied.get("fog_visual_range_m") == pytest.approx(sunny.get("fog_visual_range_m", 0))
    assert applied.get("precipitation_type", "") == sunny.get("precipitation_type", "")
    assert applied.get("precipitation_intensity_mmh", 0) == pytest.approx(sunny.get("precipitation_intensity_mmh", 0))
