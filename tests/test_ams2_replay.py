"""
Test AMS2 API and data modules on a recorded session

Recorded at Istanbul, Mercedes-AMG GT3 Evo, 48 drivers and a safety car, no pit stops, damage off:
    2 - 390 s: qualifying, 5 minutes, garage, outlap, 116.383, 117.957 (off track, invalid)
    402 - 892 s: race, 5 minutes + 1 lap, pole to win, 117.156, 115.163, 114.955, 116.118
Lap times are those shown by the game, everything else here was read from the raw recording.
Set AMS2_SESSION_FILE to use another conversion (such as a higher frame rate) of the same recording.
"""

import json
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from ams2_replay import SESSION_FILE, RecordedSession, Replay

from tinypedal.adapter.ams2_data import GameState, SessionState
from tinypedal.constant import DATA
from tinypedal.setting.default_module import MODULE_FILENAME

QUALI_LAPS = 116.383, 117.957
RACE_LAPS = 117.156, 115.163, 114.955, 116.118
OUTLAP_END = 155.44
QUALI_END = 389.79
RACE_LOAD = 402.53
GREEN_FLAG = 410.04
TIMER_END = 710.5
RACE_FINISH = 873.46
MAIN_MENU = 892.30
OFF_TRACK = 278.0, 286.0  # contact, and lap invalidated
LAPTIME_ERROR = 0.005  # seconds


@pytest.fixture(scope="module")
def session():
    return RecordedSession(os.environ.get("AMS2_SESSION_FILE", SESSION_FILE))


@pytest.fixture(scope="module")
def history(session, tmp_path_factory):
    """Replay whole session once with all data modules, and keep the output of each step"""
    folder = tmp_path_factory.mktemp("ams2")
    steps = []
    with pytest.MonkeyPatch.context() as monkeypatch:
        replay = Replay(monkeypatch, session, folder, tuple(MODULE_FILENAME))
        try:
            for now in replay.run():
                steps.append(take_step(now, replay))
            for now in replay.hold(2):  # main menu
                steps.append(take_step(now, replay))
            track_map = list(replay.minfo.mapping.coordinates or ())
        finally:
            replay.close()
    files = {path.name: path.read_text(encoding="utf-8") for path in folder.rglob("*") if path.is_file()}
    return SimpleNamespace(steps=steps, files=files, track_map=track_map)


def take_step(now, replay):
    read, minfo, state = replay.api.read, replay.minfo, replay.state
    vehicles = minfo.vehicles
    return SimpleNamespace(
        now=now,
        game_state=replay.data.mGameState,
        active=state.active,
        paused=state.paused,
        resets=state.resets,
        session_type=read.session.session_type(),
        in_race=read.session.in_race(),
        remaining=read.session.remaining(),
        elapsed=read.timing.elapsed(),
        laps=read.lap.completed(),
        laps_max=read.lap.maximum(),
        laps_left=read.lap.remaining(),
        progress=read.lap.progress(),
        laptime=read.timing.current_laptime(),
        laptime_last=read.timing.last_laptime(),
        in_pits=read.vehicle.in_pits(),
        in_garage=read.vehicle.in_garage(),
        speed=read.vehicle.speed(),
        brake=read.inputs.brake_raw(),
        throttle=read.inputs.throttle_raw(),
        accel_long=read.vehicle.acceleration_longitudinal(),
        impact_time=read.vehicle.impact_time(),
        impact_position=read.vehicle.impact_position(),
        suspension=read.wheel.suspension_deflection(),
        finish_state=read.vehicle.finish_state(),
        place=read.vehicle.place(),
        sc_distance=read.lap.safety_car_distance(),
        total=read.vehicle.total_vehicles(),
        pitstops=[read.vehicle.number_pitstops(index) for index in range(read.vehicle.total_vehicles())],
        classes={data.vehicleClass for data in vehicles.dataSet[:vehicles.totalVehicles]},
        positions=sorted(data.positionOverall for data in vehicles.dataSet[:vehicles.totalVehicles]),
        leader=vehicles.leaderIndex,
        lap_best=minfo.delta.lapTimeBest,
        lap_session=minfo.delta.lapTimeSession,
        lap_pace=minfo.delta.lapTimePace,
        delta_best=minfo.delta.deltaBest,
        fuel=minfo.fuel.amountCurrent,
        fuel_last=minfo.fuel.lastLapConsumption,
        fuel_need=minfo.fuel.neededAbsolute,
        sectors=tuple(minfo.sectors.sessionBest.sectorPrev),
        braking_rate=minfo.force.brakingRate,
        max_braking_rate=minfo.force.maxBrakingRate,
        susp_min=tuple(minfo.wheels.minSuspensionPosition),
        susp_max=tuple(minfo.wheels.maxSuspensionPosition),
        motion_ratio=tuple(minfo.wheels.motionRatio),
    )


def at(history, seconds):
    """Last step at given time"""
    return [step for step in history.steps if step.now <= seconds + 1e-6][-1]


def between(history, start, end):
    steps = [step for step in history.steps if start <= step.now <= end]
    assert steps
    return steps


def test_session_states(history):
    """Active while driving, inactive in menus, and paused for a moment at the start of a session"""
    assert not any(step.active for step in between(history, 0, 21))
    assert all(step.active for step in between(history, 22, QUALI_END + 2))
    assert not any(step.active for step in between(history, QUALI_END + 4, RACE_LOAD + 2))
    assert all(step.active for step in between(history, 405.5, RACE_FINISH + 2))
    assert not any(step.active for step in between(history, RACE_FINISH + 4, 1000))
    assert at(history, RACE_LOAD + 0.5).paused
    assert not any(step.paused for step in between(history, 405.5, MAIN_MENU - 1))

    assert at(history, 200).session_type == 2 and not at(history, 200).in_race
    assert at(history, 500).session_type == 4 and at(history, 500).in_race
    assert at(history, OUTLAP_END - 100).in_pits is False
    assert at(history, 20).in_garage and not at(history, 30).in_garage
    assert at(history, 600).remaining == pytest.approx(TIMER_END - 600, abs=1)
    assert at(history, TIMER_END + 2).remaining == 0


def test_resets(history):
    """Reset on a new session and in the main menu, and never while driving"""
    changes = [
        step.now for last, step in zip(history.steps, history.steps[1:])
        if last.resets != step.resets and step.now > 5
    ]
    assert all(RACE_LOAD < now < RACE_LOAD + 0.6 or MAIN_MENU < now < MAIN_MENU + 1.5 for now in changes)
    assert changes[0] < RACE_LOAD + 0.6 and changes[-1] > MAIN_MENU


def test_laps(history):
    """Lap count and last lap time, negative if invalid"""
    lap_ends = {}
    for last, step in zip(history.steps, history.steps[1:]):
        if step.laps > last.laps and step.active:
            lap_ends[round(step.now, 1)] = step.laptime_last
    times = list(lap_ends)
    assert times[0] == pytest.approx(OUTLAP_END, abs=0.15)  # outlap counts as a lap, without time
    assert times[-1] == pytest.approx(RACE_FINISH, abs=0.15)
    expected = 0, QUALI_LAPS[0], -QUALI_LAPS[1], *RACE_LAPS
    assert list(lap_ends.values()) == pytest.approx(expected, abs=LAPTIME_ERROR)


def test_laptime_continues_after_finish(history):
    """The game keeps the last lap time after the finish line, modules need it to start from 0"""
    for finish in QUALI_END, RACE_FINISH:
        for step in between(history, finish + 0.5, finish + 2.5):
            assert step.laptime == pytest.approx(step.now - finish, abs=0.15)


def test_best_laps(history):
    assert at(history, OUTLAP_END + 60).lap_best == DATA.MAX_SECONDS
    assert at(history, 280).lap_best == pytest.approx(QUALI_LAPS[0], abs=LAPTIME_ERROR)
    # Invalid lap is not a best lap, best lap is kept for the race, session best is not
    assert at(history, 500).lap_best == pytest.approx(QUALI_LAPS[0], abs=LAPTIME_ERROR)
    assert at(history, 500).lap_session == DATA.MAX_SECONDS
    assert at(history, 650).lap_best == pytest.approx(RACE_LAPS[1], abs=LAPTIME_ERROR)
    assert at(history, 760).lap_best == at(history, 760).lap_session == pytest.approx(RACE_LAPS[2], abs=LAPTIME_ERROR)


def test_delta_matches_laptime(history, session):
    """Delta to best lap just before the finish line equals the lap time difference"""
    error = 0.03 if session.total > 10000 else 0.25  # best lap has only 2 samples a second
    laps = (
        (642.2, RACE_LAPS[1] - QUALI_LAPS[0]),
        (757.1, RACE_LAPS[2] - RACE_LAPS[1]),
        (RACE_FINISH - 0.2, RACE_LAPS[3] - RACE_LAPS[2]),
    )
    for seconds, difference in laps:
        assert at(history, seconds).delta_best == pytest.approx(difference, abs=error)


def test_sectors(history):
    """Best sectors of the session add up to the lap time, invalid sectors do not count"""
    assert sum(at(history, 275).sectors) == pytest.approx(QUALI_LAPS[0], abs=LAPTIME_ERROR)
    assert sum(at(history, 530).sectors) == pytest.approx(RACE_LAPS[0], abs=LAPTIME_ERROR)
    assert sum(at(history, 645).sectors) == pytest.approx(RACE_LAPS[1], abs=LAPTIME_ERROR)


def test_opponent_laps(history, session):
    """Positions and grid cover all drivers"""
    for seconds in 200, 500, 700, RACE_FINISH + 1:
        assert at(history, seconds).positions == list(range(1, 49))
    assert at(history, 500).leader == 0 and at(history, 500).place == 1


def test_safety_car_is_not_a_driver(history):
    assert session_total(history) == {48}
    assert "SafetyCar" not in at(history, 500).classes
    assert at(history, 500).classes == {"GT3_Gen2"}
    assert at(history, 500).sc_distance == pytest.approx(353, abs=2)  # parked in pit lane


def session_total(history):
    return {step.total for step in between(history, 5, MAIN_MENU)}


def test_no_pit_stops(history):
    assert not any(at(history, 200).pitstops)
    assert not any(at(history, RACE_FINISH).pitstops)


def test_race_length(history):
    """5 minutes and 1 additional lap: timer ends in lap 3, race ends after lap 4"""
    for step in between(history, GREEN_FLAG, RACE_FINISH - 0.2):
        assert step.laps_max == 4
        assert step.laps_left == pytest.approx(4 - step.laps - step.progress, abs=0.001)
    assert at(history, 200).laps_max == DATA.MAX_LAPS  # no additional laps in qualifying


def test_fuel(history, session):
    """Fuel need predicted at the start of the race matches the fuel used in the race"""
    start, end = at(history, GREEN_FLAG + 1), at(history, RACE_FINISH)
    used = start.fuel - end.fuel
    assert start.fuel == pytest.approx(17.92, abs=0.1)
    assert start.fuel_need == pytest.approx(used, abs=0.7)
    assert at(history, 700).fuel_need == pytest.approx(at(history, 700).fuel - end.fuel, abs=0.5)
    # Consumption of each lap, including the last
    assert at(history, RACE_FINISH + 1).fuel_last == pytest.approx(
        at(history, 757.6).fuel - end.fuel, abs=0.05)


def test_impacts(history):
    """Contact with the car ahead is the only impact, slowly rising engine damage is not"""
    for step in between(history, 30, OFF_TRACK[0]) + between(history, 415, MAIN_MENU - 1):
        assert step.impact_time == 0
    contact = at(history, 279)
    assert contact.elapsed - contact.impact_time < 0.3
    assert contact.impact_position[1] < -0.8  # negative is ahead


def test_braking_rate(history):
    """Braking rate is not measured shortly after an impact"""
    braking = [step for step in between(history, 415, RACE_FINISH) if step.brake > 0.5 and step.speed > 15]
    assert len(braking) > 30
    assert sum(step.braking_rate > 0 for step in braking) > len(braking) * 0.9
    assert 1.5 < at(history, RACE_FINISH).max_braking_rate < 3  # g


def test_driving_directions(history, session):
    """Vehicle is driving forward, braking acceleration is positive, both as in rF2"""
    steps = between(history, 415, RACE_FINISH)
    braking = [step.accel_long for step in steps if step.brake > 0.5 and step.speed > 20]
    accelerating = [step.accel_long for step in steps if step.throttle > 0.9 and 20 < step.speed < 45]
    assert sum(braking) / len(braking) > 5
    assert sum(accelerating) / len(accelerating) < -1


def test_suspension(history):
    """Suspension deflection rises while compressed"""
    steps = between(history, 415, RACE_FINISH)
    braking = [step.suspension for step in steps if step.brake > 0.5 and step.speed > 20]
    accelerating = [step.suspension for step in steps if step.throttle > 0.9 and 20 < step.speed < 45]

    def mean(rows, wheels):
        return sum(row[idx] for row in rows for idx in wheels) / len(rows) / len(wheels)

    assert mean(braking, (0, 1)) > mean(accelerating, (0, 1)) + 5  # front, mm
    assert mean(accelerating, (2, 3)) > mean(braking, (2, 3)) + 2  # rear, mm
    last = at(history, RACE_FINISH)
    for low, high, ratio in zip(last.susp_min, last.susp_max, last.motion_ratio):
        assert 15 < high - low < 40
        assert 0.85 < ratio < 1.15


def test_saved_files(history):
    """Files are saved in the main menu, including the last lap of the race"""
    stats = json.loads(history.files["driver.stats"])["Istanbul Istanbul_GP"]["GT3_Gen2 - Mercedes-AMG"]
    assert (stats["races"], stats["wins"], stats["podiums"]) == (1, 1, 1)
    assert (stats["valid"], stats["invalid"], stats["penalties"]) == (5, 1, 0)
    assert stats["pb"] == stats["rb"] == pytest.approx(RACE_LAPS[2], abs=LAPTIME_ERROR)
    assert stats["qb"] == pytest.approx(QUALI_LAPS[0], abs=LAPTIME_ERROR)
    assert stats["meters"] == pytest.approx(7 * 5338.6, rel=0.05)

    name = "Istanbul Istanbul_GP - GT3_Gen2"
    delta_best = history.files[f"{name}.csv"].split()
    assert float(delta_best[-1].split(",")[1]) == pytest.approx(RACE_LAPS[2], abs=LAPTIME_ERROR)
    assert len(history.files[f"{name}.consumption"].split()) >= 7
    assert f"{name}.fuel" in history.files and f"{name}.sector" in history.files


def test_track_map(history):
    """Recorded map is closed, and as long as the track"""
    points = history.track_map
    assert len(points) > 200
    assert "Istanbul Istanbul_GP.svg" in history.files
    length = sum(
        ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5
        for (ax, ay, *_), (bx, by, *_) in zip(points, points[1:] + points[:1])
    )
    assert length == pytest.approx(5338.6, rel=0.02)


def test_all_widgets(session, tmp_path, monkeypatch):
    """Every widget can be created and updated, at different moments of the session"""
    from PySide2.QtWidgets import QApplication

    import tinypedal
    from tinypedal.setting.default_widget import WIDGET_DEFAULT

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(tinypedal, "container", SimpleNamespace(overlay=None), raising=False)
    replay = Replay(monkeypatch, session, tmp_path, tuple(MODULE_FILENAME))
    widgets = {}
    try:
        from tinypedal import widget
        for name in WIDGET_DEFAULT:
            widgets[name] = getattr(widget, name).Realtime(replay.cfg, name)
        stops = [25, 60, 170, 279, 392, 403, 409, 420, 530, 720, RACE_FINISH + 1, MAIN_MENU + 1]
        for stop in stops:
            for _ in replay.run(min(stop, session.times[-1])):
                pass
            for test_widget in widgets.values():
                test_widget.timerEvent(None)
                test_widget.grab()  # paint
            app.processEvents()
    finally:
        for test_widget in widgets.values():
            test_widget.close()
        replay.close()


def test_frames_are_real(session):
    """Recording has the sessions these tests expect"""
    first, race = session.frame(session.index_at(200)), session.frame(session.index_at(500))
    assert first.mSessionState == SessionState.QUALIFY
    assert race.mSessionState == SessionState.RACE and race.mGameState == GameState.INGAME_PLAYING
    assert race.mSessionAdditionalLaps == 1 and race.mSessionDuration == 300
