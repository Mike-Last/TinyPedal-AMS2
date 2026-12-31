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
from math import dist, pi
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from ams2_replay import SESSION_FILE, RecordedSession, Replay

from tinypedal.adapter import ams2_cars, ams2_reader, ams2_track_maps, ams2_tracks, ams2_tyres
from tinypedal.adapter.ams2_data import GameState, SessionState
from tinypedal.adapter.ams2_sharedmemory import AMS2Info
from tinypedal.calculation import rotate_coordinate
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
        identifier=read.session.identifier(),
        qualification=[read.vehicle.qualification(index) for index in range(read.vehicle.total_vehicles())],
        elapsed=read.timing.elapsed(),
        session_elapsed=read.session.elapsed(),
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
    assert at(history, 100).resets == 1  # start of qualifying


def test_session_identifier(history):
    """Same session keeps its number, with elapsed time and completed laps going up"""
    quali, race = at(history, 100).identifier, at(history, 500).identifier
    assert quali[0] != race[0]
    assert {step.identifier[0] for step in between(history, 5, QUALI_END + 5)} == {quali[0]}
    assert {step.identifier[0] for step in between(history, RACE_LOAD + 1, MAIN_MENU - 1)} == {race[0]}
    for step in between(history, RACE_LOAD + 1, RACE_FINISH - 1):
        assert step.elapsed == pytest.approx(step.now - RACE_LOAD, abs=0.5)
        assert step.elapsed == step.session_elapsed
        assert step.identifier[1] == int(step.elapsed)
    assert [at(history, seconds).identifier[2] for seconds in (500, 600, 700, 800)] == [0, 1, 2, 3]


def test_grid(history, session):
    """Grid position is the order at the end of qualifying, and stays the same during the race"""
    quali = session.frame(session.index_at(QUALI_END - 0.1))  # game changes positions after this
    result = [quali.mParticipantInfo[index].mRacePosition for index in range(48)]
    assert result[0] == 1 and sorted(result) == list(range(1, 49))
    for seconds in GREEN_FLAG, 600, RACE_FINISH + 1:
        assert at(history, seconds).qualification == result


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


def path_length(points):
    """Length of closed path"""
    return sum(dist(start, end) for start, end in zip(points, points[1:] + points[:1]))


def test_track_map(history):
    """Map from game files is saved while there is no recorded map"""
    assert tuple(history.track_map) == ams2_track_maps.track_map("Istanbul", "Istanbul_GP", 5339).coords
    assert "Istanbul Istanbul_GP.svg" in history.files


def mapping_replay(session, folder, monkeypatch, enabled, map_file=None):
    """Replay with mapping module only"""
    for name in "settings_path", "track_map_path":
        (folder / name).mkdir()
    preset = {"module_mapping": {"enable_track_map_from_game_files": enabled}}
    (folder / "settings_path" / "default.json").write_text(json.dumps(preset), encoding="utf-8")
    if map_file:
        (folder / "track_map_path" / "Istanbul Istanbul_GP.svg").write_text(map_file, encoding="utf-8")
    return Replay(monkeypatch, session, folder, ("module_mapping",))


@pytest.fixture(scope="module")
def recorded_map(session, tmp_path_factory):
    """Map file that TinyPedal records itself, during first valid lap"""
    folder = tmp_path_factory.mktemp("map")
    path = folder / "track_map_path" / "Istanbul Istanbul_GP.svg"
    with pytest.MonkeyPatch.context() as monkeypatch:
        replay = mapping_replay(session, folder, monkeypatch, enabled=False)
        try:
            for _ in replay.run(60):
                pass
            assert not path.exists()
            for _ in replay.run(OUTLAP_END + QUALI_LAPS[0] + 5):
                pass
            coords = replay.minfo.mapping.coordinates
        finally:
            replay.close()
    return path.read_text(encoding="utf-8"), coords


def test_recorded_track_map(recorded_map):
    """Recorded map is closed, as long as the track, and on the road of the map from game files"""
    _, coords = recorded_map
    assert len(coords) > 200
    assert path_length(coords) == pytest.approx(5338.6, rel=0.02)
    road = ams2_track_maps.track_map("Istanbul", "Istanbul_GP", 5339).coords
    assert max(min(dist(point, node) for node in road) for point in coords[::5]) < 15


@pytest.mark.parametrize("corners", [False, True])
def test_track_map_of_user(session, tmp_path, monkeypatch, recorded_map, corners):
    """Recorded map file is never changed, and only used if user has added corner numbers"""
    map_file, coords = recorded_map
    if corners:
        map_file = map_file.replace("</svg>", '\t<polyline id="corner" points="450,1 900,0"/>\n</svg>')
    replay = mapping_replay(session, tmp_path, monkeypatch, True, map_file)
    try:
        for _ in replay.run(30):
            pass
        used = replay.minfo.mapping.coordinates
        assert replay.minfo.mapping.corners == (((450, 1), (900, 0)) if corners else ())
    finally:
        replay.close()
    road = ams2_track_maps.track_map("Istanbul", "Istanbul_GP", 5339).coords
    assert used == (coords if corners else road)
    path = tmp_path / "track_map_path" / "Istanbul Istanbul_GP.svg"
    assert path.read_text(encoding="utf-8") == map_file


def test_all_track_maps(monkeypatch):
    """Every map is closed, as long as the track, and in order"""
    data = ams2_track_maps.zlib.decompress(ams2_track_maps.b85decode("".join(ams2_track_maps.DATA.split())))
    monkeypatch.setattr(ams2_track_maps, "b85decode", lambda text: b"")
    monkeypatch.setattr(ams2_track_maps, "zlib", SimpleNamespace(decompress=lambda text: data))
    assert ams2_track_maps.LAYOUTS.keys() == ams2_tracks.TRACKS.keys()
    for name, layouts in ams2_track_maps.LAYOUTS.items():
        for length, nodes, *_ in layouts:
            track = ams2_track_maps.track_map(*name.split(" ", 1), length)
            assert len(track.coords) == len(track.dists) == nodes
            assert path_length(track.coords) == pytest.approx(length, rel=0.02)
            distances = [distance for distance, _ in track.dists]
            assert distances == sorted(distances) and 0 <= distances[0] and distances[-1] <= length + 1
            assert 0 < track.sectors[0] < track.sectors[1] < nodes - 2
    assert ams2_track_maps.track_map("Unknown", "GP", 5000) is None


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


class Reading:
    """Reader of a single recorded frame, for values that need no history"""

    def __init__(self, session, index):
        info = AMS2Info()
        self.now = session.times[index]
        self.data = info._sync.player_data = session.frame(index)
        info._sync.player_index = 0
        for name in "State Brake Engine Inputs Lap Session Switch Timing Tyre Vehicle Wheel".split():
            setattr(self, name.lower(), getattr(ams2_reader, name)(info))


@pytest.fixture(scope="module")
def garage(session):
    return Reading(session, session.index_at(15))


@pytest.fixture(scope="module")
def driving(session):
    """About 2 frames a second of the race, from the first corners to the finish line"""
    indexes = []
    seconds = GREEN_FLAG + 10
    while seconds < RACE_FINISH - 0.5:
        indexes.append(session.index_at(seconds))
        seconds += 0.5
    return [Reading(session, index) for index in sorted(set(indexes))]


def average(values):
    values = list(values)
    assert values
    return sum(values) / len(values)


def line_fit(pairs):
    """Slope & offset of the best line through x, y pairs"""
    pairs = list(pairs)
    mean_x, mean_y = average(x for x, _ in pairs), average(y for _, y in pairs)
    slope = sum((x - mean_x) * (y - mean_y) for x, y in pairs) / sum((x - mean_x) ** 2 for x, _ in pairs)
    return slope, mean_y - slope * mean_x


def test_names(garage):
    assert garage.vehicle.driver_name() == "Player"
    assert garage.vehicle.driver_name(1) == "Dr\u00edver 01"  # not an ASCII name
    assert garage.vehicle.vehicle_model() == "Mercedes-AMG GT3 Evo"
    assert garage.tyre.compound_name() == ("Soft Slick",) * 4
    assert garage.tyre.compound_class() == ("GT3_Gen2 - Soft Slick",) * 4
    assert garage.state.version() == "14.3541"  # shared memory version, game build


def test_player(garage):
    assert garage.vehicle.player_index() == 0
    assert garage.vehicle.is_player(0) and not garage.vehicle.is_player(1)
    assert garage.vehicle.slot_id() == 0 and garage.vehicle.slot_id(7) == 7
    assert garage.vehicle.is_driving()
    assert garage.vehicle.same_class(1) and not garage.vehicle.same_class(48)  # safety car


def test_car_setup(garage, driving):
    """Values that can be seen on the setup screen of the game"""
    assert garage.brake.bias_front() == pytest.approx(0.58, abs=0.001)  # 58.0 / 42.0
    assert garage.engine.gear_max() == 6
    assert garage.engine.rpm_max() == pytest.approx(7500, abs=1)
    assert garage.engine.tank_capacity() == pytest.approx(107, abs=0.1)
    # Setup is 50 / 59 mm, lower with fuel and driver
    front_left, front_right, rear_left, rear_right = garage.wheel.ride_height()
    assert front_left == pytest.approx(45, abs=2) and front_right == pytest.approx(45, abs=2)
    assert rear_left == pytest.approx(51, abs=2) and rear_right == pytest.approx(51, abs=2)
    # TC and ABS level are not available while the game drives the car out of the pits
    assert {reading.switch.tc_level() for reading in driving} == {8}
    assert {reading.switch.abs_level() for reading in driving} == {8}


def test_fuel_fraction(driving):
    for reading in driving[::50]:
        fuel = reading.engine.fuel()
        assert 5 < fuel < 18
        assert reading.engine.fuel_fraction() * 107 == pytest.approx(fuel, abs=0.01)


def test_track(driving):
    assert driving[0].lap.track_length() == pytest.approx(5338, abs=2)  # official length
    heights = [reading.vehicle.position_vertical() for reading in driving]
    assert 40 < max(heights) - min(heights) < 50  # elevation change of the track


def test_weather(driving):
    """Dry session with constant weather"""
    for reading in driving[::50]:
        assert reading.session.ambient_temperature() == pytest.approx(16.0, abs=0.1)
        assert reading.session.track_temperature() == pytest.approx(22.5, abs=0.1)
        assert reading.session.wind_speed() == pytest.approx(0.63, abs=0.01)
        assert reading.session.wind_direction() == pytest.approx(54.5, abs=0.1)
        assert reading.session.raininess() == 0
        assert reading.session.cloud_coverage() == 1


def test_gears(driving):
    """Engine speed follows road speed, with a lower ratio in each higher gear"""
    ratios = {}
    for reading in driving:
        if reading.inputs.throttle() > 0.9 and reading.inputs.clutch() == 0:
            ratios.setdefault(reading.engine.gear(), []).append(reading.engine.rpm() / reading.vehicle.speed())
    typical = {gear: sorted(values)[len(values) // 2] for gear, values in ratios.items() if len(values) > 5}
    assert sorted(typical) == [2, 3, 4, 5, 6]
    assert sorted(typical.values(), reverse=True) == [typical[gear] for gear in sorted(typical)]
    for reading in driving:
        assert 1000 < reading.engine.rpm() < 7900
    # Top speed in 6th gear is near the rev limit
    fastest = max(driving, key=lambda reading: reading.vehicle.speed())
    assert fastest.engine.gear() == 6 and 6500 < fastest.engine.rpm() < 7600


def test_torque(driving):
    """Engine pushes on throttle, and brakes off throttle"""
    full = [reading.engine.torque() for reading in driving if reading.inputs.throttle() == 1]
    closed = [reading.engine.torque() for reading in driving if reading.inputs.brake() > 0.5]
    assert 600 < max(full) < 720  # Nm, about 685 for this car
    assert -120 < average(closed) < -40


def test_engine_temperature(session, garage):
    """Radiator was closed, so temperatures keep going up"""
    end = Reading(session, session.index_at(870))
    assert garage.engine.water_temperature() == pytest.approx(garage.session.ambient_temperature(), abs=0.1)
    assert garage.engine.oil_temperature() == pytest.approx(63, abs=0.5)
    assert end.engine.water_temperature() == pytest.approx(115.5, abs=1)
    assert end.engine.oil_temperature() == pytest.approx(136, abs=4)


def test_inputs(driving, session):
    """Filtered inputs follow raw inputs, all within range"""
    # Game changes throttle for traction control and gear shifts
    same = [reading for reading in driving if abs(reading.inputs.throttle() - reading.inputs.throttle_raw()) < 0.05]
    assert len(same) > len(driving) * 0.7
    for reading in driving:
        inputs = reading.inputs
        assert 0 <= inputs.throttle() <= 1
        assert inputs.brake() == inputs.brake_raw()
        assert reading.brake.pressure() == (inputs.brake(),) * 4
        assert reading.brake.pressure(scale=2) == (inputs.brake() * 2,) * 4
        assert -0.5 < inputs.steering() < 0.5
    # Clutch is pressed on the grid, and not used while driving
    grid = Reading(session, session.index_at(GREEN_FLAG - 2)).inputs
    assert (grid.clutch(), grid.clutch_raw()) == (1, 1)
    assert average(reading.inputs.clutch() for reading in driving) < 0.1
    assert average(reading.inputs.clutch_raw() for reading in driving) < 0.1


def test_steering_direction(driving):
    """Steering right is positive, and pushes the car to the right (negative) at speed"""
    turning = [reading for reading in driving if abs(reading.inputs.steering()) > 0.05]
    assert len(turning) > 100
    opposite = [r for r in turning if r.inputs.steering() * r.vehicle.acceleration_lateral() < 0]
    assert len(opposite) > len(turning) * 0.9  # the rest is counter-steering


def test_heading_and_velocity(driving):
    """World velocity rotated by heading as in radar widget: ahead is -y, right is +x"""
    for reading in driving:
        world = reading.data.mWorldVelocity
        right, behind = rotate_coordinate(reading.vehicle.orientation_yaw() - pi, world[0], -world[2])
        # Heading is in the horizontal plane, local velocity is in the plane of the car
        assert reading.vehicle.velocity_longitudinal() == pytest.approx(behind, abs=0.6)
        assert reading.vehicle.velocity_lateral() == pytest.approx(-right, abs=0.6)
        assert dist((0, 0, 0), (
            reading.vehicle.velocity_longitudinal(),
            reading.vehicle.velocity_lateral(),
            reading.vehicle.velocity_vertical(),
        )) == pytest.approx(reading.vehicle.speed(), abs=0.15)
    # Car stays on the ground
    assert average(reading.vehicle.velocity_vertical() for reading in driving) == pytest.approx(0, abs=0.3)


def test_velocity_from_position(driving):
    """Position change between frames matches speed and heading"""
    for last, reading in zip(driving, driving[1:]):
        time = reading.now - last.now
        if not 0.4 < time < 0.6:
            continue
        moved = [b - a for a, b in zip(last.vehicle.position_xyz(), reading.vehicle.position_xyz())]
        speed = (last.vehicle.speed() + reading.vehicle.speed()) / 2
        assert dist((0, 0, 0), moved) / time == pytest.approx(speed, abs=2.5)
        assert reading.vehicle.position_vertical() == reading.vehicle.position_xyz()[1]


def test_acceleration(driving):
    """Acceleration matches the change in speed, and in direction"""
    long, lateral = [], []
    for last, reading in zip(driving, driving[1:]):
        time = reading.now - last.now
        if not 0.4 < time < 0.6:
            continue
        speed = (last.vehicle.speed() + reading.vehicle.speed()) / 2
        turned = reading.vehicle.orientation_yaw() - last.vehicle.orientation_yaw()
        turned = (turned + pi) % (2 * pi) - pi
        long.append((
            -(reading.vehicle.speed() - last.vehicle.speed()) / time,  # behind is positive
            (last.vehicle.acceleration_longitudinal() + reading.vehicle.acceleration_longitudinal()) / 2,
        ))
        lateral.append((
            turned / time * speed,  # left is positive
            (last.vehicle.acceleration_lateral() + reading.vehicle.acceleration_lateral()) / 2,
        ))
    for pairs in long, lateral:
        slope, offset = line_fit(pairs)
        assert slope == pytest.approx(1, abs=0.12)
        assert offset == pytest.approx(0, abs=0.5)
    assert average(r.vehicle.acceleration_vertical() for r in driving) == pytest.approx(0, abs=0.5)


def test_switches(session, garage, driving):
    pit_exit = Reading(session, session.index_at(30))
    assert garage.switch.ignition() == 1 and pit_exit.switch.ignition() == 2
    assert pit_exit.switch.speed_limiter() and not any(reading.switch.speed_limiter() for reading in driving)
    assert not any(reading.switch.headlights() for reading in driving)
    assert [reading.vehicle.in_paddock() for reading in (garage, pit_exit, driving[0])] == [2, 1, 0]
    # ABS works while braking, TC on throttle
    abs_active = [reading for reading in driving if reading.switch.abs_active()]
    tc_active = [reading for reading in driving if reading.switch.tc_active()]
    assert 5 < len(abs_active) < len(driving) / 4 and 5 < len(tc_active) < len(driving) / 2
    assert average(reading.inputs.brake_raw() for reading in abs_active) > 0.7
    assert average(reading.inputs.throttle_raw() for reading in tc_active) > 0.5


def test_tyre_temperature(garage, driving):
    """Tyres start cold, right side is hotter as the track is driven anticlockwise"""
    names = "surface_temperature_avg", "inner_temperature_avg", "carcass_temperature"
    for name in names:
        assert getattr(garage.tyre, name)() == pytest.approx((28,) * 4, abs=2.5)
        temps = [getattr(reading.tyre, name)() for reading in driving[len(driving) // 2:]]
        front_left, front_right, rear_left, rear_right = (average(row[idx] for row in temps) for idx in range(4))
        assert 55 < front_left < front_right < 125
        assert 55 < rear_left < rear_right < 125


def test_optimal_tyre_temperature(garage):
    assert garage.tyre.optimal_surface_temperature() == ((70, 110),) * 4  # GT3_Gen2 - Soft Slick


@pytest.mark.parametrize("class_name, vehicle_name, compound_name, expected", [
    ("GT3_Gen2", "Mercedes-AMG GT3 Evo", "Wet", (25, 65)),
    ("F-Classic_Gen2_LD", "", "Slick D (Soft)", (60, 95)),
    ("GT4", "", "Slick", (70, 110)),  # single dry tyre, without its kind
    ("GT4", "", "Wet", (15, 55)),
    ("F-Junior", "", "Track", (60, 100)),
    ("F-V10_Gen2", "Formula V10 Gen2 (M)", "Intermediate", (60, 100)),
    ("F-V10_Gen2", "Formula V10 Gen2 (M)", "Extreme Wet", (25, 65)),
    ("Supercars", "Maserati GT2 Stradale", "Medium Slick", (65, 95)),  # not as the rest of its class
    ("Supercars", "Chevrolet Corvette C8 Z06", "Medium Slick", None),  # no tyres in game files
    ("GT4", "", "Soft Slick", None),  # class has no such tyre
    ("GT4", "", "", None),
    ("Unknown", "", "Soft Slick", None),
])
def test_optimal_tyre_temperature_names(class_name, vehicle_name, compound_name, expected):
    tyre = ams2_tyres.optimal_tyre(class_name, vehicle_name, compound_name)
    assert (tyre and tyre[:2]) == expected


def test_game_file_tables():
    for tyres in (*ams2_tyres.CLASS_TYRES.values(), *ams2_tyres.CAR_TYRES.values()):
        for lowest, highest, front, rear in tyres.values():
            assert 0 < lowest < highest < 150 and 90 < front < 650 and 90 < rear < 650
        assert set(tyres) <= {kind for _, kind in ams2_tyres.COMPOUND_WORDS} | {"default"}
    assert all(class_name in ams2_tyres.CLASS_TYRES for class_name, _ in ams2_tyres.CAR_TYRES)
    for name in ams2_cars.CARS:
        car = ams2_cars.car_values(name)
        assert 180 <= car.steering_range <= 1080
        assert 1000 < car.wheelbase < 4000 and 900 < car.track_front < 2200 and 900 < car.track_rear < 2200
        assert all(0 < lowest < highest <= 1000 for lowest, highest in (car.brake_front, car.brake_rear))
        assert 90 < car.oil_limit < 140 and (car.water_limit == 0 or 60 < car.water_limit < 120)
    for layouts in ams2_tracks.TRACKS.values():
        for length, limit, pit_entry, pit_exit in layouts:
            assert limit in (0, 60, 72, 100)
            assert pit_entry == pit_exit == 0 or 50 < (pit_exit - pit_entry) % length < 1000


def test_pit_lane_layouts():
    limit = pytest.approx(60 / 3.6)
    assert ams2_tracks.pit_lane("Hockenheim", "GP", 4574) == (limit, 4482, 250)
    assert ams2_tracks.pit_lane("Hockenheim", "GP", 1240) == (limit, 900, 976)
    assert ams2_tracks.pit_lane("Silverstone", "Silverstone_1975", 4759)[0] == 0  # not in game files
    assert ams2_tracks.pit_lane("Unknown", "GP", 5000) is None


def test_values_from_game_files(garage, driving):
    """Mercedes-AMG GT3 Evo at Istanbul"""
    assert garage.inputs.steering_range() == 640
    assert (garage.wheel.wheelbase(), garage.wheel.track_front(), garage.wheel.track_rear()) == (2636, 1714, 1694)
    assert garage.brake.optimal_temperature() == ((400, 650), (400, 650))
    assert garage.engine.temperature_limit() == (130, 115)
    assert garage.tyre.optimal_pressure() == (200,) * 4
    assert garage.session.pit_lane() == (pytest.approx(60 / 3.6), 5322, 368)
    # Warm tyres are close to optimal pressure
    for reading in driving[len(driving) // 2:]:
        assert reading.tyre.pressure() == pytest.approx((200,) * 4, abs=12)


def test_unknown_car(session):
    unknown = Reading(session, session.index_at(15))
    unknown.data.mCarName = b"Unknown"
    unknown.data.mCarClassName = b"Unknown"
    unknown.data.mTrackLocation = b"Unknown"
    assert unknown.inputs.steering_range() == unknown.wheel.wheelbase() == unknown.wheel.track_front() == 0
    assert unknown.brake.optimal_temperature() == (None, None)
    assert unknown.engine.temperature_limit() == (0, 0)
    assert unknown.tyre.optimal_pressure() == (0,) * 4
    assert unknown.tyre.optimal_surface_temperature() == (None,) * 4
    assert unknown.session.pit_lane() is None


def test_tyre_temperature_colors(session, tmp_path, monkeypatch):
    """Tyre temperature widget colors tyres from their optimal range, unless user selected a heatmap"""
    from PySide2.QtWidgets import QApplication

    import tinypedal

    app = QApplication.instance() or QApplication([])  # noqa: F841
    monkeypatch.setattr(tinypedal, "container", SimpleNamespace(overlay=None), raising=False)
    replay = Replay(monkeypatch, session, tmp_path)
    name = "tyre_temperature"

    def colors(temperature):
        """Colors of all 12 temperatures"""
        monkeypatch.setattr(ams2_reader.Tyre, "surface_temperature_ico", lambda self: (temperature,) * 12)
        test_widget.timerEvent(None)
        return {bar.fg for bar in test_widget.bars_stemp}

    try:
        from tinypedal import widget
        for _ in replay.run(25):
            pass
        test_widget = getattr(widget, name).Realtime(replay.cfg, name)
        expected = {
            20: "#44F", 50: "#48F", 60: "#4FF", 69.4: "#4FF", 70: "#4F4", 90: "#4F4", 110: "#4F4",
            111: "#FF4", 120: "#F84", 130: "#F44",
        }
        assert {temp: colors(temp) for temp in expected} == {temp: {color} for temp, color in expected.items()}

        # Another car with same class and compound name, after leaving the track
        monkeypatch.setitem(ams2_tyres.CAR_TYRES, ("GT3_Gen2", "Mercedes-AMG GT3 Evo"), {"soft": (30, 40, 200, 200)})
        test_widget.post_update()
        assert colors(35) == {"#4F4"} and colors(70) == {"#F44"}

        # Heatmap selected by user
        compound = replay.cfg.user.compounds["GT3_Gen2 - Soft Slick"]
        assert compound["heatmap"] == "tyre_optimal_80"  # new compound, as saved by all earlier versions
        compound["heatmap"] = "tyre_optimal_100"
        test_widget.post_update()
        assert colors(35) == {"#44F"} and colors(100) == {"#4F4"}
        compound["heatmap"] = "tyre_optimal_80"
        test_widget.close()

        # Turned off
        replay.cfg.user.setting[name]["enable_optimal_temperature_range"] = False
        test_widget = getattr(widget, name).Realtime(replay.cfg, name)
        assert colors(35) == {"#44F"} and colors(80) == {"#4F4"}
        test_widget.close()
    finally:
        replay.close()


def test_widget_limits(session, tmp_path, monkeypatch):
    """Brake, engine & tyre pressure widgets use values of the car, unless user has changed the setting"""
    from PySide2.QtWidgets import QApplication

    import tinypedal

    app = QApplication.instance() or QApplication([])  # noqa: F841
    monkeypatch.setattr(tinypedal, "container", SimpleNamespace(overlay=None), raising=False)
    replay = Replay(monkeypatch, session, tmp_path, ("module_mapping",))

    def create(name, **options):
        from tinypedal import widget
        replay.cfg.user.setting[name].update(options)
        return getattr(widget, name).Realtime(replay.cfg, name)

    def reading(group, name, value):
        monkeypatch.setattr(getattr(ams2_reader, group), name, lambda self, index=None: value)

    def brake_colors(temperature):
        reading("Brake", "temperature", temperature)
        brakes.timerEvent(None)
        return [bar.bg for bar in brakes.bars_btemp]

    def engine_warnings(oil, water):
        reading("Engine", "oil_temperature", oil)
        reading("Engine", "water_temperature", water)
        engine.timerEvent(None)
        warning = replay.cfg.user.setting["engine_temperature"]["warning_color_overheat"]
        return engine.bar_oil_temp.bg == warning, engine.bar_water_temp.bg == warning

    def pressure_colors(*pressure):
        reading("Tyre", "pressure", pressure)
        pressures.timerEvent(None)
        return [bar.fg for bar in pressures.bars_tpres]

    try:
        for _ in replay.run(25):
            pass
        # Pit lane from game files, both before and after driving out of the pits
        assert replay.minfo.mapping.pitSpeedLimit == pytest.approx(60 / 3.6)
        for _ in replay.run(60):
            pass
        mapping = replay.minfo.mapping
        assert (mapping.pitEntryPosition, mapping.pitExitPosition) == (5322, 368)
        assert mapping.pitSpeedLimit == pytest.approx(60 / 3.6)
        assert mapping.pitPassTime == pytest.approx((5339 - 5322 + 368) / (60 / 3.6), abs=0.5)

        brakes = create("brake_temperature")
        assert brake_colors((150, 350, 400, 650)) == ["#44F", "#4FF", "#4F4", "#4F4"]
        assert brake_colors((250, 660, 760, 860)) == ["#48F", "#FF4", "#F84", "#F44"]
        replay.cfg.user.brakes["GT3_Gen2 - Mercedes-AMG Rear Brake"]["heatmap"] = "brake_optimal_300"
        brakes = create("brake_temperature")
        assert brake_colors((610, 610, 610, 610)) == ["#4F4", "#4F4", "#F44", "#F44"]
        brakes = create("brake_temperature", enable_optimal_temperature_range=False)
        assert brake_colors((640, 640, 640, 640)) == ["#FF4", "#FF4", "#F44", "#F44"]

        engine = create("engine_temperature")
        assert engine_warnings(129, 114) == (False, False)
        assert engine_warnings(130, 115) == (True, True)
        engine = create("engine_temperature", overheat_threshold_oil=120)  # changed by user
        assert engine_warnings(121, 114) == (True, False)
        engine = create("engine_temperature", overheat_threshold_oil=110, enable_vehicle_overheat_threshold=False)
        assert engine_warnings(111, 111) == (True, True)

        pressures = create("tyre_pressure")
        assert pressure_colors(192, 193, 207, 208) == ["#66CCFF", "#44FF44", "#44FF44", "#FF6600"]
        pressures = create("tyre_pressure", enable_optimal_pressure_color=False)
        assert pressure_colors(192, 193, 207, 208) == ["#66CCFF"] * 4  # tyres are still cold
    finally:
        replay.close()


def test_tyre_temperature_not_available(session):
    """Game has no left, center, right temperature during pit exit and after the finish"""
    for seconds, lowest, highest in (30, 29, 31), (RACE_FINISH + 5, 70, 83):
        reading = Reading(session, session.index_at(seconds))
        assert reading.data.mTyreTempCenter[0] == 0
        for temps in reading.tyre.surface_temperature_avg(), reading.tyre.surface_temperature_ico():
            assert all(lowest < temp < highest for temp in temps)
    # Game not running
    empty = Reading(session, 0)
    empty.data.mTyreTreadTemp[:] = (0,) * 4
    empty.data.mTyreTempLeft[:] = empty.data.mTyreTempCenter[:] = empty.data.mTyreTempRight[:] = (0,) * 4
    assert empty.tyre.surface_temperature_avg() == (0,) * 4
    assert empty.tyre.surface_temperature_ico() == (0,) * 12


def test_tyre_temperature_across(driving):
    """Left, center, right of each tyre: inner edge of the car is hotter from camber"""
    rows = [reading.tyre.surface_temperature_ico() for reading in driving[len(driving) // 2:]]
    mean = [average(row[idx] for row in rows) for idx in range(12)]
    assert mean[2] > mean[0] + 3 and mean[8] > mean[6] + 3  # left tyres, right edge
    assert mean[3] > mean[5] + 3 and mean[9] > mean[11] + 3  # right tyres, left edge
    for reading in driving[::20]:
        across, inner = reading.tyre.surface_temperature_ico(), reading.tyre.inner_temperature_ico()
        for idx in range(4):
            part = slice(idx * 3, idx * 3 + 3)
            assert average(across[part]) == pytest.approx(reading.tyre.surface_temperature_avg()[idx], abs=0.1)
            assert inner[part] == (reading.tyre.inner_temperature_avg()[idx],) * 3


def test_tyre_wear(garage, driving):
    """Remaining tread starts at 100%, goes down, and faster on the loaded right side"""
    assert garage.tyre.wear() == pytest.approx((1,) * 4, abs=0.001)
    for last, reading in zip(driving, driving[1:]):
        assert all(new <= old for old, new in zip(last.tyre.wear(), reading.tyre.wear()))
    front_left, front_right, rear_left, rear_right = driving[-1].tyre.wear()
    assert 0.98 < front_right < front_left < 0.995
    assert 0.98 < rear_right < rear_left < 0.995


def test_brake_temperature(garage, driving):
    """Brakes start at air temperature, front brakes are hotter"""
    assert garage.brake.temperature() == pytest.approx((garage.session.ambient_temperature(),) * 4, abs=0.5)
    braking = [reading.brake.temperature() for reading in driving if reading.inputs.brake() > 0.5]
    front = average(row[idx] for row in braking for idx in (0, 1))
    rear = average(row[idx] for row in braking for idx in (2, 3))
    assert 550 < front < 750 and 350 < rear < front - 100
    assert max(max(row) for row in braking) < 850


def test_third_spring(driving):
    """No third spring data, average of left and right suspension instead"""
    for reading in driving[::20]:
        front_left, front_right, rear_left, rear_right = reading.wheel.suspension_deflection()
        front, rear = (front_left + front_right) / 2, (rear_left + rear_right) / 2
        assert reading.wheel.third_spring_deflection() == pytest.approx((front, front, rear, rear), abs=0.01)


def test_estimated_time(session, driving):
    """Reference lap time is the best lap, time into lap goes up from 0 to a whole lap"""
    after_quali_lap = Reading(session, session.index_at(300))
    assert after_quali_lap.timing.reference_laptime() == pytest.approx(QUALI_LAPS[0], abs=LAPTIME_ERROR)
    assert driving[-1].timing.reference_laptime() == pytest.approx(RACE_LAPS[2], abs=LAPTIME_ERROR)
    assert driving[-1].timing.reference_laptime(laptime=99) == 99
    for reading in driving:
        time_into = reading.timing.estimated_time_into()
        assert time_into / reading.timing.estimated_laptime() == pytest.approx(reading.lap.progress(), abs=0.001)


def test_nothing_happened(driving):
    """What did not happen in this recording (damage was off), only shows there is no false alarm"""
    for reading in driving:
        vehicle, wheel, switch, race = reading.vehicle, reading.wheel, reading.switch, reading.session
        assert vehicle.damage_severity() == (0,) * 8 and vehicle.aero_damage() == 0
        assert vehicle.integrity() == pytest.approx(1, abs=0.002)
        assert not vehicle.is_detached() and not vehicle.pit_request()
        assert wheel.suspension_damage() == (0,) * 4 and not any(wheel.is_detached())
        assert not any(reading.tyre.puncture())
        assert not race.blue_flag() and not race.yellow_flag() and not reading.lap.safety_car_active()
        assert race.pit_open() and not race.private_qualifying()
        assert switch.drs_status() == 0 and switch.motor_map_level() == -1  # not on this car
