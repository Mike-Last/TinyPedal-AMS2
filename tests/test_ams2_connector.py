"""
Test AMS2 sharedmemory API connector
"""

import ctypes
import inspect
import logging
import os
import re
import sys
from time import sleep
from types import SimpleNamespace

import pytest

sys.path.append(".")
sys.path.append("thirdparty")

from tinypedal.adapter import _reader, ams2_reader
from tinypedal.calculation import rotate_coordinate
from tinypedal.constant import DATA
from tinypedal.adapter.ams2_connector import SimAMS2
from tinypedal.adapter.ams2_data import (
    AMS2ParticipantInfo,
    AMS2SharedMemory,
    GameState,
    PitMode,
    PitSchedule,
    RaceState,
    SessionState,
)
from tinypedal.adapter.ams2_sharedmemory import (
    AMS2Info,
    DamageTracker,
    ParticipantTracker,
    SessionCheck,
    spread_damage,
)

# Game header, override with AMS2_SHARED_MEMORY_H environment variable
AMS2_HEADER = os.environ.get(
    "AMS2_SHARED_MEMORY_H",
    "C:/Program Files (x86)/Steam/steamapps/common/Automobilista 2/"
    "Support/SharedMemory/AMS2_SharedMemoryExampleApp/SharedMemory.h",
)
HEADER_TYPES = {
    "bool": ctypes.c_bool,
    "char": ctypes.c_char,
    "float": ctypes.c_float,
    "int": ctypes.c_int,
    "unsigned int": ctypes.c_uint,
    "ParticipantInfo": AMS2ParticipantInfo,
}


def test_struct():
    """Struct size must match AMS2 SharedMemory.h (version 14)"""
    assert ctypes.sizeof(AMS2SharedMemory) == 20700
    assert AMS2SharedMemory.mSequenceNumber.offset == 7320
    assert AMS2SharedMemory.mSessionDuration.offset == 20576
    assert AMS2SharedMemory.mLaunchStage.offset == 20696


def header_fields(header: str, struct_name: str) -> list:
    """Parse struct field (name, offset, size) list from SharedMemory.h"""
    header = re.sub(r"//[^\n]*", "", header)
    constants = {}
    for enum_body in re.findall(r"enum\s*\w*\s*\{(.*?)\}", header, re.S):
        value = -1
        for item in enum_body.split(","):
            name, _, assigned = item.partition("=")
            if not name.strip():
                continue
            try:
                value = int(assigned.strip(), 0) if assigned.strip() else value + 1
            except ValueError:  # expression, not used as array size
                continue
            constants[name.strip()] = value
    body = re.search(r"typedef struct\s*\{((?:(?!typedef struct).)*?)\}\s*" + struct_name + ";", header, re.S).group(1)
    fields = []
    for line in body.splitlines():
        code = line.split("//")[0].replace("volatile", "").strip()
        matched = re.fullmatch(r"(unsigned int|\w+)\s+(\w+)((?:\[\w+\])*);", code)
        if matched:
            ctype = HEADER_TYPES[matched.group(1)]
            for dim in reversed(re.findall(r"\[(\w+)\]", matched.group(3))):
                ctype = ctype * (int(dim) if dim.isdigit() else constants[dim])
            fields.append((matched.group(2), ctype))
    struct = type(struct_name, (ctypes.Structure,), {"_fields_": fields})
    return [(name, getattr(struct, name).offset, getattr(struct, name).size) for name, _ in fields]


@pytest.mark.skipif(not os.path.exists(AMS2_HEADER), reason="AMS2 SharedMemory.h not found")
def test_struct_matches_game_header():
    """Every field name, offset & size must match the installed game's SharedMemory.h"""
    with open(AMS2_HEADER, encoding="utf-8", errors="replace") as file:
        header = file.read()
    for struct, struct_name in (
        (AMS2ParticipantInfo, "ParticipantInfo"),
        (AMS2SharedMemory, "SharedMemory"),
    ):
        expected = header_fields(header, struct_name)
        assert expected, f"no fields parsed for {struct_name}"
        actual = [
            (name, getattr(struct, name).offset, getattr(struct, name).size)
            for name, *_ in struct._fields_
        ]
        assert actual == expected


def set_participants(data: AMS2SharedMemory, *names: str) -> None:
    """Set participant names"""
    data.mNumParticipants = len(names)
    for index, name in enumerate(names):
        data.mParticipantInfo[index].mName = name.encode()


def test_session_check():
    """Session resets are detected, viewing another vehicle is not a reset"""
    data = AMS2SharedMemory()
    data.mGameState = GameState.INGAME_PLAYING
    data.mSessionState = SessionState.RACE
    data.mParticipantInfo[0].mLapsCompleted = 5
    data.mParticipantInfo[1].mLapsCompleted = 3
    check = SessionCheck()
    assert check.is_reset(data, 0)  # first check
    assert not check.is_reset(data, 0)
    # View another vehicle with fewer laps, then back
    assert not check.is_reset(data, 1)
    assert not check.is_reset(data, 0)
    # Player lap count goes back
    data.mParticipantInfo[0].mLapsCompleted = 0
    assert check.is_reset(data, 0)
    # Session changed
    data.mSessionState = SessionState.QUALIFY
    assert check.is_reset(data, 0)
    assert not check.is_reset(data, 0)
    # Session restarted
    data.mGameState = GameState.INGAME_RESTARTING
    assert check.is_reset(data, 0)


def test_session_check_main_menu():
    """Returning from the main menu is a new session, a replay during the session is not"""
    data = AMS2SharedMemory()
    data.mGameState = GameState.INGAME_PLAYING
    data.mSessionState = SessionState.PRACTICE
    check = SessionCheck()
    check.check_game_state(data.mGameState)
    assert check.is_reset(data, 0)  # first check
    # Instant replay or pause during the session
    for state in (GameState.INGAME_REPLAY, GameState.INGAME_PAUSED, GameState.INGAME_PLAYING):
        check.check_game_state(state)
    assert not check.is_reset(data, 0)
    # Main menu, then same session type with the same (zero) lap count
    for state in (GameState.FRONT_END, GameState.INGAME_PLAYING):
        check.check_game_state(state)
    assert check.is_reset(data, 0)
    assert not check.is_reset(data, 0)  # only once
    # Replay watched from the main menu, session restart, or game closed and started again
    for left_state in (GameState.FRONT_END_REPLAY, GameState.INGAME_RESTARTING, GameState.EXITED):
        check.check_game_state(left_state)
        check.check_game_state(GameState.INGAME_PLAYING)
        assert check.is_reset(data, 0)


def test_active_state():
    """Active (widgets shown) only while driving, not paused or in the in-session menu"""
    info = AMS2Info()
    data = AMS2SharedMemory()
    info._sync.player_data = data
    info._sync.synced = True
    info._sync.paused = False
    data.mMaxRPM = 8000
    data.mGameState = GameState.INGAME_PLAYING
    assert info.isActive
    for state in (GameState.INGAME_PAUSED, GameState.INGAME_INMENU_TIME_TICKING):
        data.mGameState = state
        assert not info.isActive


def test_participant_tracker():
    """Grid position, lap start time, last lap valid state & pit stops"""
    data = AMS2SharedMemory()
    set_participants(data, "Alice", "Bob")
    tracker = ParticipantTracker()

    # Grid recorded before race start only
    data.mSessionState = SessionState.RACE
    data.mRaceState = RaceState.NOT_STARTED
    data.mParticipantInfo[0].mRacePosition = 2
    data.mParticipantInfo[1].mRacePosition = 1
    tracker.update(data, 0.0)
    data.mRaceState = RaceState.RACING
    data.mParticipantInfo[0].mRacePosition = 1
    data.mParticipantInfo[1].mRacePosition = 2
    tracker.update(data, 1.0)
    assert tracker.grid[:2] == [2, 1]

    # Lap start time & validity of the lap just completed
    data.mLapsInvalidated[1] = True
    tracker.update(data, 50.0)
    data.mParticipantInfo[0].mLapsCompleted = 1
    data.mParticipantInfo[1].mLapsCompleted = 1
    data.mLapsInvalidated[1] = False  # game clears flag on new lap
    tracker.update(data, 90.0)
    assert tracker.lap_start[:2] == [90.0, 90.0]
    assert tracker.last_valid[:2] == [True, False]

    # Pit stop counted once per stop
    data.mPitModes[0] = PitMode.DRIVING_INTO_PITS
    tracker.update(data, 100.0)
    data.mPitModes[0] = PitMode.IN_PIT
    tracker.update(data, 101.0)
    tracker.update(data, 102.0)
    data.mPitModes[0] = PitMode.DRIVING_OUT_OF_PITS
    tracker.update(data, 103.0)
    assert tracker.pitstops[:2] == [1, 0]
    data.mPitModes[0] = PitMode.IN_PIT
    tracker.update(data, 200.0)
    assert tracker.pitstops[:2] == [2, 0]

    tracker.reset()
    assert tracker.pitstops[:2] == [0, 0]
    assert tracker.grid[:2] == [0, 0]


def test_participant_tracker_follows_drivers():
    """Tracked data stays with drivers when participant indexes change"""
    data = AMS2SharedMemory()
    set_participants(data, "Alice", "Bob", "Carol")
    tracker = ParticipantTracker()
    tracker.update(data, 0.0)
    for index in range(3):
        data.mPitModes[index] = PitMode.IN_PIT
    tracker.update(data, 1.0)
    data.mPitModes[2] = PitMode.NONE
    tracker.update(data, 2.0)
    data.mPitModes[2] = PitMode.IN_PIT
    tracker.update(data, 3.0)
    assert tracker.pitstops[:3] == [1, 1, 2]  # Carol stopped twice
    for index in range(3):
        data.mPitModes[index] = PitMode.NONE

    # Alice & Carol swap indexes
    set_participants(data, "Carol", "Bob", "Alice")
    tracker.update(data, 4.0)
    assert tracker.pitstops[:3] == [2, 1, 1]

    # Bob leaves, Alice moves up, then Bob rejoins at the end
    set_participants(data, "Carol", "Alice")
    tracker.update(data, 5.0)
    assert tracker.pitstops[:2] == [2, 1]
    set_participants(data, "Carol", "Alice", "Bob")
    tracker.update(data, 6.0)
    assert tracker.pitstops[:3] == [2, 1, 1]

    # New driver takes an index, starts with no data
    set_participants(data, "Carol", "Alice", "Dave")
    tracker.update(data, 7.0)
    assert tracker.pitstops[:3] == [2, 1, 0]


def set_world(vector, yaw: float, car_x: float, car_y: float) -> None:
    """Set world vector from vehicle frame (+x right, +y behind), inverse of the radar's rotation"""
    world_x, world_y = rotate_coordinate(3.14159265 - yaw, car_x, car_y)
    vector[0] = world_x
    vector[2] = -world_y  # lateral axis is -Z, as reader position_lateral


def damage_data(yaw: float = 0.7) -> AMS2SharedMemory:
    """Player at index 0 driving ahead at 50 m/s"""
    data = AMS2SharedMemory()
    set_participants(data, "Alice", "Bob")
    data.mOrientations[0][1] = -yaw  # as reader orientation_yaw
    set_world(data.mWorldVelocity, yaw, 0.0, -50.0)
    return data


def assert_direction(position, expected_x: float, expected_y: float) -> None:
    """Impact direction matches within rounding"""
    assert abs(position[0] - expected_x) < 1e-3 and abs(position[1] - expected_y) < 1e-3, position


def test_spread_damage():
    """Damage spreads over parts facing impact, capped per part, total kept"""
    # Front: front 50%, front corners 25% each
    parts = spread_damage((0.0,) * 8, 1.6, (0.0, -1.0))
    assert [round(part, 6) for part in parts] == [0.4, 0.8, 0.4, 0, 0, 0, 0, 0]
    # Right side
    parts = spread_damage((0.0,) * 8, 1.0, (1.0, 0.0))
    assert parts[4] > parts[2] > 0 and abs(parts[2] - parts[7]) < 1e-9 and parts[3] == 0
    # Unknown direction
    assert spread_damage((0.0,) * 8, 0.8, None) == (0.1,) * 8
    # Full parts spill over to the rest, never over max severity
    parts = spread_damage((0.0,) * 8, 10.0, (0.0, -1.0))
    assert max(parts) == 2.0 and abs(sum(parts) - 10.0) < 1e-9
    parts = spread_damage((2.0,) * 7 + (1.5,), 3.0, (0.0, -1.0))
    assert parts == (2.0,) * 8


def test_damage_tracker_wall_impact():
    """Sudden stop with damage is a front impact, damage goes to the front"""
    data = damage_data()
    tracker = DamageTracker()
    tracker.update(data, 0, 1.0)
    tracker.update(data, 0, 1.01)
    assert tracker.timestamp == 0

    # Hard braking alone (4 g at 100 Hz) does not count as an impact direction
    set_world(data.mWorldVelocity, 0.7, 0.0, -49.6)
    tracker.update(data, 0, 1.02)
    assert tracker._direction_strength == 0

    # Hit the wall ahead, damage registers a frame later
    set_world(data.mWorldVelocity, 0.7, 0.0, -20.0)
    tracker.update(data, 0, 1.03)
    data.mAeroDamage = 0.1
    tracker.update(data, 0, 1.04)
    assert tracker.timestamp == 1.04
    assert_direction(tracker.position, 0.0, -1.0)
    front_left, front, front_right, left, right, rear_left, rear, rear_right = tracker.severity
    assert front > front_left > 0 and abs(front_left - front_right) < 1e-6
    assert left == right == rear_left == rear == rear_right == 0
    assert abs(sum(tracker.severity) - 1.6) < 1e-6  # aero damage x 16

    # Pushed to the left by a hit on the right
    set_world(data.mWorldVelocity, 0.7, -8.0, -20.0)
    tracker.update(data, 0, 2.0)
    data.mAeroDamage = 0.2
    tracker.update(data, 0, 2.05)
    assert_direction(tracker.position, 1.0, 0.0)
    assert tracker.severity[4] > 0 and tracker.severity[3] == 0

    # Damage rise long after any velocity change has no direction, spreads evenly
    position = tracker.position
    before = tracker.severity
    data.mAeroDamage = 0.25
    tracker.update(data, 0, 5.0)
    assert tracker.timestamp == 5.0 and tracker.position == position
    assert all(abs(after - part - 0.1) < 1e-6 for part, after in zip(before, tracker.severity))

    # Repair scales all parts, keeping their share, and is not an impact
    before = tracker.severity
    data.mAeroDamage = 0.125
    tracker.update(data, 0, 6.0)
    assert all(abs(after - part * 0.5) < 1e-6 for part, after in zip(before, tracker.severity))
    assert tracker.timestamp == 5.0


def test_damage_tracker_engine():
    """Slowly rising engine damage is not an impact, a sudden rise is"""
    data = damage_data()
    tracker = DamageTracker()
    for step in range(1, 1000):
        data.mEngineDamage = step * 1e-6
        tracker.update(data, 0, step * 0.01)
    assert tracker.timestamp == 0
    data.mEngineDamage += 0.05
    tracker.update(data, 0, 10.0)
    assert tracker.timestamp == 10.0


def timed_race(laps: int, distance: float, remaining: float, last_laptime: float) -> AMS2SharedMemory:
    """Timed race with 2 additional laps, 2nd participant is leading"""
    data = AMS2SharedMemory()
    set_participants(data, "Alice", "Bob")
    data.mSessionState = SessionState.RACE
    data.mRaceState = RaceState.RACING
    data.mSessionDuration = 600
    data.mSessionAdditionalLaps = 2
    data.mTrackLength = 5000
    data.mParticipantInfo[0].mRacePosition = 2
    data.mParticipantInfo[1].mRacePosition = 1
    data.mParticipantInfo[1].mLapsCompleted = laps
    data.mParticipantInfo[1].mCurrentLapDistance = distance
    data.mLastLapTimes[1] = last_laptime
    data.mEventTimeRemaining = remaining
    return data


def test_timed_race_laps():
    """Total laps of a timed race with additional laps"""
    tracker = ParticipantTracker()
    shmm = SimpleNamespace(ams2Data=timed_race(3, 2500, 120, 100), ams2Tracker=tracker, elapsed=0.0, playerIndex=0)
    session, lap = ams2_reader.Session(shmm), ams2_reader.Lap(shmm)

    def update(data):
        shmm.ams2Data = data
        tracker.update(data, 0.0, 0)
        return lap.maximum()

    # Started after timer ended, unknown when it did, so time only
    assert update(timed_race(4, 2500, -1, 100)) == DATA.MAX_LAPS
    assert session.finish_type(True) == 0 and lap.remaining() == 0
    # Timer ends 1.7 laps after the last crossing: leader finishes lap 5, then 2 more
    assert update(timed_race(3, 2500, 120, 100)) == 7
    assert session.finish_type(True) == 1 and session.finish_type() == 0 and lap.remaining() == 7
    assert update(timed_race(4, 4000, 1, 100)) == 7
    # Leader passes the line after the timer ended
    assert update(timed_race(5, 100, -1, 100)) == 7
    # No lap time yet, unless known from an earlier session
    tracker.reset()
    assert update(timed_race(0, 0, 600, -123)) == DATA.MAX_LAPS
    tracker.best_laptime = 110
    assert update(timed_race(0, 0, 600, -123)) == 8
    # Not a race, or no additional laps
    data = timed_race(3, 2500, 120, 100)
    data.mSessionAdditionalLaps = 0
    assert update(data) == DATA.MAX_LAPS and session.finish_type(True) == 0
    data.mSessionAdditionalLaps = 2
    data.mSessionState = SessionState.QUALIFY
    assert update(data) == DATA.MAX_LAPS and session.finish_type(True) == 0


def test_active_after_finish():
    """Stay active for 3 seconds after the finish line, though the game shows the menu"""
    info = AMS2Info()
    sync = info._sync
    data = sync.player_data
    sync.synced, sync.paused, sync.player_index = True, False, 0
    data.mMaxRPM = 8000
    data.mGameState = GameState.INGAME_INMENU_TIME_TICKING
    data.mRaceStates[0] = RaceState.FINISHED
    sync.tracker.lap_start[0] = 100.0
    sync.elapsed_time = 102.0
    assert info.isActive
    sync.elapsed_time = 104.0
    assert not info.isActive
    sync.elapsed_time = 102.0
    data.mRaceStates[0] = RaceState.RACING  # opened menu just after the line
    assert not info.isActive


def test_damage_tracker_collision():
    """Opponent collision gives direction of the opponent, over velocity change"""
    yaw = 2.0
    data = damage_data(yaw)
    tracker = DamageTracker()
    tracker.update(data, 0, 1.0)

    # Opponent hits the rear right while the car is pushed ahead
    set_world(data.mParticipantInfo[1].mWorldPosition, yaw, 1.0, 4.0)
    set_world(data.mWorldVelocity, yaw, 0.0, -55.0)
    data.mLastOpponentCollisionIndex = 1
    data.mLastOpponentCollisionMagnitude = 3.0
    tracker.update(data, 0, 2.0)
    assert tracker.timestamp == 2.0
    expected = 1 / 17 ** 0.5
    assert_direction(tracker.position, expected, 4 * expected)
    data.mAeroDamage = 0.05
    tracker.update(data, 0, 2.01)
    assert tracker.severity[6] > 0 and tracker.severity[7] > 0
    assert tracker.severity[0] == tracker.severity[1] == tracker.severity[2] == 0

    # Collision with an invalid index is ignored
    data.mLastOpponentCollisionIndex = -1
    tracker.update(data, 0, 3.0)
    assert tracker.timestamp == 2.01  # damage rise


def test_damage_tracker_resets():
    """Viewing another vehicle or a session reset starts from its current damage"""
    data = damage_data()
    tracker = DamageTracker()
    data.mAeroDamage = 0.5
    tracker.update(data, 0, 1.0)  # existing damage, not an impact
    assert tracker.timestamp == 0 and tracker.severity == (1.0,) * 8
    data.mAeroDamage = 0.25
    tracker.update(data, 1, 2.0)  # another vehicle with less damage
    assert tracker.timestamp == 0 and tracker.severity == (0.5,) * 8
    tracker.update(data, -1, 3.0)  # not synced, unchanged
    assert tracker.severity == (0.5,) * 8
    data.mLastOpponentCollisionIndex = 0
    data.mLastOpponentCollisionMagnitude = 1.0
    tracker.update(data, 1, 3.0)
    assert tracker.timestamp == 3.0
    tracker.reset()
    assert tracker.timestamp == 0 and tracker.position == (0.0, 0.0)
    data.mAeroDamage = 0.0
    tracker.update(data, 1, 0.5)
    assert tracker.severity == (0.0,) * 8


def test_reader():
    """Every reader method returns without error while game not running"""
    api = SimAMS2()
    api.setup({
        "access_mode": 0,
        "memory_map_prefix": "",
        "character_encoding": "UTF-8",
        "enable_active_state_override": False,
        "active_state": True,
        "enable_player_index_override": False,
        "player_index": -1,
    })
    api.start()
    try:
        for group in api.reader():
            for name, _ in inspect.getmembers(type(group).__mro__[1], inspect.isfunction):
                getattr(group, name)()
    finally:
        api.stop()
    assert isinstance(group, _reader.Wheel)


def test_reader_values():
    """Reader converts AMS2 values (as observed from game) to TinyPedal units"""
    info = AMS2Info()
    data = AMS2SharedMemory()
    info._sync.player_data = data
    engine = ams2_reader.Engine(info)
    emotor = ams2_reader.ElectricMotor(info)
    vehicle = ams2_reader.Vehicle(info)
    wheel = ams2_reader.Wheel(info)

    # Turbo pressure, unset = -1
    data.mTurboBoostPressure = -1
    assert engine.turbo() == 0
    data.mTurboBoostPressure = 31767.4
    assert round(engine.turbo()) == 31767

    # Boost as electric motor
    assert emotor.state() == 0
    data.mBoostAmount = 40
    assert emotor.state() == 1
    assert abs(emotor.battery_charge() - 0.4) < 1e-6
    data.mBoostActive = True
    assert emotor.state() == 2

    # Impact from opponent collision, reported even with damage disabled
    damage = info._sync.damage
    data.mNumParticipants = 4
    data.mLastOpponentCollisionIndex = -1
    damage.update(data, 0, 5.0)
    assert vehicle.impact_time() == 0
    data.mLastOpponentCollisionIndex = 3
    data.mLastOpponentCollisionMagnitude = 2.5
    damage.update(data, 0, 10.0)
    assert vehicle.impact_time() == 10.0
    damage.update(data, 0, 20.0)
    assert vehicle.impact_time() == 10.0  # unchanged collision
    data.mLastOpponentCollisionMagnitude = 4.0
    damage.update(data, 0, 20.0)
    assert vehicle.impact_time() == 20.0
    assert vehicle.impact_time(1) == 0.0  # player only
    assert vehicle.impact_position(1) == (0.0, 0.0)  # player only

    # Finished state only counts in race, AMS2 also reports it in qualifying
    data.mRaceStates[1] = RaceState.FINISHED
    data.mSessionState = SessionState.QUALIFY
    assert vehicle.finish_state(1) == 0
    data.mSessionState = SessionState.RACE
    assert vehicle.finish_state(1) == 1
    data.mRaceStates[1] = RaceState.DNF
    data.mSessionState = SessionState.QUALIFY
    assert vehicle.finish_state(1) == 2

    # Penalty type from pit schedule: 0 = none, 1 = drive through, 2 = stop go
    assert vehicle.penalty_type(1) == 0
    data.mPitSchedules[1] = PitSchedule.PLAYER_REQUESTED
    assert vehicle.penalty_type(1) == 0
    data.mPitSchedules[1] = PitSchedule.DRIVE_THROUGH
    assert vehicle.penalty_type(1) == 1
    assert vehicle.number_penalties(1) == 1
    data.mPitSchedules[1] = PitSchedule.STOP_GO
    assert vehicle.penalty_type(1) == 2

    # Snow counts as precipitation
    session = ams2_reader.Session(info)
    data.mRainDensity = 0.2
    data.mSnowDensity = 0.5
    assert session.raininess() == 0.5

    # Track limits surfaces count as off road
    data.mTerrain[:] = (0, 47, 49, 46)
    assert wheel.offroad() == 3

    # Session remaining time does not divide by 1000 when mSessionDuration is unset (0)
    data.mSessionDuration = 0.0
    data.mEventTimeRemaining = 600.0
    assert session.remaining() == 600.0
    data.mSessionDuration = 900.0  # 15 min in seconds
    data.mEventTimeRemaining = 323.5
    assert session.remaining() == 323.5
    data.mEventTimeRemaining = 600000.0
    assert abs(session.remaining() - 600.0) < 1e-6

    # Finish type: unlimited session (duration=0, laps=0) is time-based, not laps-only
    data.mSessionDuration = 0.0
    data.mLapsInEvent = 0
    assert session.finish_type() == 0
    data.mLapsInEvent = 15
    assert session.finish_type() == 1
    data.mSessionDuration = 30.0
    assert session.finish_type() == 0

    # Formation lap counts as pre_race even if mRaceState is RACING
    data.mSessionState = SessionState.FORMATION_LAP
    data.mRaceState = RaceState.RACING
    assert session.pre_race()
    assert not session.green_flag()
    data.mSessionState = SessionState.RACE
    assert not session.pre_race()
    assert session.green_flag()

    # Estimated laptime defaults to 120.0 when track length is 0
    timing = ams2_reader.Timing(info)
    data.mTrackLength = 0.0
    assert timing.estimated_laptime() == 120.0

    # Tyre pressure stays in kPa even for low-pressure or flat tyres
    tyre = ams2_reader.Tyre(info)
    data.mAirPressure[:] = (65.0, 5.0, 170.0, 0.0)
    assert tyre.pressure() == (65.0, 5.0, 170.0, 0.0)

    # Wheel rotation is already in rad/s with rF2 sign convention (negative forward, positive reverse)
    data.mTyreRPS[:] = (-126.0, -126.0, -122.0, -122.0)
    assert wheel.rotation() == (-126.0, -126.0, -122.0, -122.0)
    data.mTyreRPS[:] = (15.0, 15.0, 15.0, 15.0)
    assert wheel.rotation() == (15.0, 15.0, 15.0, 15.0)

    # Opponent current laptime sums live sector timers, falling back to tracker if unset
    info._sync.player_index = 0
    info._sync.elapsed_time = 200.0
    info._sync.tracker.lap_start[1] = 150.0
    data.mParticipantInfo[1].mCurrentSector = 0
    data.mCurrentSector1Times[1] = 12.5
    assert timing.current_laptime(1) == 12.5
    data.mParticipantInfo[1].mCurrentSector = 1
    data.mCurrentSector1Times[1] = 39.5
    data.mCurrentSector2Times[1] = 20.5
    assert timing.current_laptime(1) == 60.0
    data.mParticipantInfo[1].mCurrentSector = 2
    data.mCurrentSector3Times[1] = 15.0
    assert timing.current_laptime(1) == 75.0
    data.mCurrentSector3Times[1] = -1.0  # unset falls back to tracker
    assert timing.current_laptime(1) == 50.0


def test_last_sector_times():
    """Sector times work across multiple laps, invalid laps, opponents & tracker lag"""
    info = AMS2Info()
    data = AMS2SharedMemory()
    info._sync.player_data = data
    info._sync.player_index = 0
    set_participants(data, "Alice", "Bob")
    tracker = info._sync.tracker
    timing = ams2_reader.Timing(info)

    # Start Lap 1 (S1)
    data.mParticipantInfo[0].mLapsCompleted = 0
    data.mParticipantInfo[0].mCurrentSector = 0
    data.mParticipantInfo[1].mCurrentSector = 1
    data.mCurrentSector1Times[1] = 31.25
    tracker.update(data, 0.0)
    assert timing.last_sector(0) == 0.0
    assert abs(timing.last_sector(1) - 31.25) < 1e-5  # opponent S1

    # Lap 1: S1 -> S2 -> S3
    data.mParticipantInfo[0].mCurrentSector = 1
    data.mCurrentSector1Times[0] = 30.0
    tracker.update(data, 30.0)
    assert abs(timing.last_sector() - 30.0) < 1e-5

    data.mParticipantInfo[0].mCurrentSector = 2
    data.mCurrentSector2Times[0] = 35.0
    tracker.update(data, 65.0)
    assert abs(timing.last_sector() - 35.0) < 1e-5

    # Cross finish into Lap 2 (S1), as logged live from AMS2: S1 restarts as a running timer,
    # S2 & S3 keep the completed lap's times until those sectors restart
    data.mParticipantInfo[0].mLapsCompleted = 1
    data.mParticipantInfo[0].mCurrentSector = 0
    data.mCurrentSector1Times[0] = 0.02
    data.mCurrentSector3Times[0] = 30.0
    data.mLastLapTimes[0] = 95.0
    tracker.update(data, 95.0)
    assert abs(timing.last_sector() - 30.0) < 1e-5

    # Lap 2: S1 must still be reported (not zeroed by previous lap total)
    data.mParticipantInfo[0].mCurrentSector = 1
    data.mCurrentSector1Times[0] = 29.5
    tracker.update(data, 124.5)
    assert abs(timing.last_sector() - 29.5) < 1e-5

    data.mParticipantInfo[0].mCurrentSector = 2
    data.mCurrentSector2Times[0] = 34.5
    tracker.update(data, 159.0)
    assert abs(timing.last_sector() - 34.5) < 1e-5

    # Cross finish into Lap 3 with explicit mCurrentSector3Times
    data.mParticipantInfo[0].mLapsCompleted = 2
    data.mParticipantInfo[0].mCurrentSector = 0
    data.mCurrentSector3Times[0] = 29.0
    data.mLastLapTimes[0] = 93.0
    tracker.update(data, 188.0)
    assert abs(timing.last_sector() - 29.0) < 1e-5

    # Lap 3 invalidated: S2 and S3 must return 0.0 even after new lap clears mLapsInvalidated
    data.mLapsInvalidated[0] = True
    data.mParticipantInfo[0].mCurrentSector = 1
    data.mCurrentSector1Times[0] = 28.0
    tracker.update(data, 216.0)
    assert timing.last_sector() == 0.0
    data.mParticipantInfo[0].mLapsCompleted = 3
    data.mParticipantInfo[0].mCurrentSector = 0
    data.mLapsInvalidated[0] = False  # cleared on new lap
    data.mCurrentSector3Times[0] = 29.5
    data.mLastLapTimes[0] = 90.0
    tracker.update(data, 278.0)
    assert timing.last_sector() == 0.0

    # Readers run in other threads, and can see a new lap before tracker.update() does.
    # Valid Lap 4 after invalid Lap 3 keeps its S3, while the tracker is still on Lap 3
    data.mParticipantInfo[0].mCurrentSector = 2
    data.mCurrentSector3Times[0] = 0.5
    tracker.update(data, 340.0)
    data.mParticipantInfo[0].mLapsCompleted = 4
    data.mParticipantInfo[0].mCurrentSector = 0
    data.mCurrentSector3Times[0] = 31.0
    data.mLastLapTimes[0] = 92.0
    assert abs(timing.last_sector() - 31.0) < 1e-5
    assert timing.last_laptime() == 92.0
    tracker.update(data, 370.0)
    assert abs(timing.last_sector() - 31.0) < 1e-5
    assert timing.last_laptime() == 92.0

    # Invalid Lap 5 after valid Lap 4 never reports S3, before or after the tracker sees it
    data.mParticipantInfo[0].mCurrentSector = 2
    data.mLapsInvalidated[0] = True
    data.mCurrentSector3Times[0] = 0.5
    tracker.update(data, 430.0)
    data.mParticipantInfo[0].mLapsCompleted = 5
    data.mParticipantInfo[0].mCurrentSector = 0
    data.mLapsInvalidated[0] = False  # cleared on new lap
    data.mCurrentSector3Times[0] = 25.0
    data.mLastLapTimes[0] = 88.0
    assert timing.last_sector() == 0.0
    assert not timing.is_last_valid()
    assert timing.last_laptime() == -88.0
    tracker.update(data, 458.0)
    assert timing.last_sector() == 0.0
    assert timing.last_laptime() == -88.0


def test_outlap_transition_and_delta():
    """Uncounted outlaps outside races increment completed() and arm pit-lap detection"""
    from tinypedal.calculation import delta_telemetry
    from tinypedal.constant import DATA

    info = AMS2Info()
    data = AMS2SharedMemory()
    info._sync.player_data = data
    info._sync.player_index = 0
    set_participants(data, "Alice", "Bob")
    data.mSessionState = SessionState.PRACTICE
    data.mTrackLength = 4555.0
    data.mLastLapTimes[0] = -1.0
    data.mCurrentSector1Times[0] = -1.0
    data.mCurrentSector1Times[1] = -1.0
    tracker = info._sync.tracker
    lap = ams2_reader.Lap(info)
    timing = ams2_reader.Timing(info)
    vehicle = ams2_reader.Vehicle(info)

    # Mirror module_delta.py state machine
    recording = False
    is_pit_lap = 0
    last_lap_number = DATA.MAX_LAPS
    delta_array_raw = [DATA.DELTA_ZERO]
    delta_array_last = DATA.DELTA_DEFAULT
    pos_recorded = 0.0
    pos_last = 0.0

    def step_delta():
        nonlocal recording, is_pit_lap, last_lap_number, delta_array_last, pos_recorded, pos_last
        lap_number = lap.completed()
        laptime_curr = timing.current_laptime()
        pos_curr = lap.distance()
        is_pit_lap |= vehicle.in_pits()
        if last_lap_number != lap_number and 0 < pos_curr < 200:
            if not is_pit_lap and last_lap_number < lap_number and len(delta_array_raw) >= 10:
                delta_array_last = tuple(delta_array_raw)
            delta_array_raw[:] = DATA.DELTA_DEFAULT
            pos_last = pos_recorded = pos_curr
            recording = True
            is_pit_lap = 0
            last_lap_number = lap_number
        if 0 <= pos_curr != pos_last:
            if recording:
                delta_pos = pos_curr - pos_recorded
                if delta_pos > 100:
                    recording = False
                    delta_array_raw[:] = DATA.DELTA_DEFAULT
                elif delta_pos >= 5:
                    delta_array_raw.append((pos_curr, laptime_curr))
                    pos_recorded = pos_curr
            pos_last = pos_curr

    # In garage -> driving out of garage -> driving out of pits (distance held at 0.0)
    data.mPitModes[0] = PitMode.IN_GARAGE
    data.mParticipantInfo[0].mCurrentLapDistance = 4549.4
    data.mCurrentTime = -1.0
    data.mLapsInvalidated[0] = True
    tracker.update(data, 1.0, 0)
    step_delta()
    assert not timing.is_last_valid()

    data.mPitModes[0] = PitMode.DRIVING_OUT_OF_GARAGE
    data.mParticipantInfo[0].mCurrentLapDistance = 0.0
    tracker.update(data, 2.0, 0)
    assert lap.distance() == 0.001
    assert lap.completed() == 0  # garage distance wrap must not increment lap_offset
    step_delta()  # arms on lap 0 while in_pits() is True

    data.mPitModes[0] = PitMode.DRIVING_OUT_OF_PITS
    tracker.update(data, 2.5, 0)
    step_delta()  # sets is_pit_lap = 1 before pit mode clears
    assert is_pit_lap == 1

    # Exit pits onto outlap: mCurrentTime stays -1.0 all lap
    data.mPitModes[0] = PitMode.NONE
    for d_pos in range(10, 4551, 50):
        data.mParticipantInfo[0].mCurrentLapDistance = float(d_pos)
        tracker.update(data, 3.0 + d_pos * 0.02, 0)
        step_delta()
    assert lap.completed() == 0
    assert is_pit_lap == 1

    # Cross S/F into Hotlap 1: mLapsCompleted stays 0, mCurrentTime starts >= 0
    data.mParticipantInfo[0].mCurrentLapDistance = 0.8
    data.mCurrentTime = 0.033
    data.mCurrentSector1Times[0] = 0.033
    data.mLapsInvalidated[0] = False
    tracker.update(data, 120.0, 0)
    assert lap.completed() == 1
    assert tracker.lap_start[0] == 120.0
    step_delta()
    assert delta_array_last == DATA.DELTA_DEFAULT  # outlap discarded, not saved as deltaLast
    assert is_pit_lap == 0

    # Drive Hotlap 1 at 50 m/s (real timestamps recorded)
    for d_pos in range(10, 4551, 50):
        data.mParticipantInfo[0].mCurrentLapDistance = float(d_pos)
        data.mCurrentTime = d_pos / 50.0
        tracker.update(data, 120.0 + d_pos / 50.0, 0)
        step_delta()

    # Cross S/F into Hotlap 2: mLapsCompleted increments 0 -> 1
    data.mParticipantInfo[0].mLapsCompleted = 1
    data.mParticipantInfo[0].mCurrentLapDistance = 0.8
    data.mCurrentTime = 0.02
    data.mLastLapTimes[0] = 91.1
    tracker.update(data, 211.1, 0)
    assert lap.completed() == 2
    assert timing.is_last_valid()
    step_delta()
    assert len(delta_array_last) > 50
    # On Hotlap 2 at same 50 m/s pace, delta is ~0.0 (not +current_laptime)
    assert abs(delta_telemetry(delta_array_last, 2000.0, 40.0)) < 0.01

    # Mid-session return to pits -> outlap -> Hotlap 2b (mLapsCompleted stays 1)
    data.mPitModes[0] = PitMode.IN_GARAGE
    data.mParticipantInfo[0].mCurrentLapDistance = 4549.4
    data.mCurrentTime = -1.0
    data.mCurrentSector1Times[0] = -1.0
    data.mLapsInvalidated[0] = True
    tracker.update(data, 250.0, 0)
    step_delta()

    data.mPitModes[0] = PitMode.DRIVING_OUT_OF_GARAGE
    data.mParticipantInfo[0].mCurrentLapDistance = 0.0
    tracker.update(data, 255.0, 0)
    assert lap.completed() == 2  # still 2 during pit exit

    data.mPitModes[0] = PitMode.NONE
    data.mParticipantInfo[0].mCurrentLapDistance = 4550.8
    tracker.update(data, 360.0, 0)
    assert lap.completed() == 2

    data.mParticipantInfo[0].mCurrentLapDistance = 0.8
    data.mCurrentTime = 0.033
    data.mCurrentSector1Times[0] = 0.033
    data.mLapsInvalidated[0] = False
    tracker.update(data, 360.1, 0)
    assert lap.completed() == 3  # mid-session outlap crossing increments completed()

    # Driver index swap preserves lap_offset
    set_participants(data, "Bob", "Alice")
    tracker.update(data, 361.0, 1)
    assert tracker.lap_offset[0] == 0 and tracker.lap_offset[1] == 2


def test_race_start_does_not_add_outlap_offset():
    """Race start crossing S/F with mLapsCompleted=0 must not add an outlap offset"""
    info = AMS2Info()
    data = AMS2SharedMemory()
    info._sync.player_data = data
    info._sync.player_index = 0
    set_participants(data, "Alice")
    data.mSessionState = SessionState.RACE
    data.mRaceState = RaceState.NOT_STARTED
    data.mTrackLength = 4555.0
    data.mCurrentTime = -1.0
    data.mParticipantInfo[0].mCurrentLapDistance = 4450.0
    tracker = info._sync.tracker
    lap = ams2_reader.Lap(info)

    tracker.update(data, 0.0, 0)
    data.mRaceState = RaceState.RACING
    data.mParticipantInfo[0].mCurrentLapDistance = 5.0
    data.mCurrentTime = 2.0
    tracker.update(data, 2.0, 0)
    assert lap.completed() == 0


def test_direct_access_close_no_buffer_error(caplog):
    """Closing direct-access mmap must not leave exported buffer references"""
    info = AMS2Info()
    info.setMode(1)
    with caplog.at_level(logging.ERROR, logger="tinypedal.adapter.ams2_sharedmemory"):
        info.start()
        sleep(0.05)
        info.stop()
    assert not caplog.records


def test_api():
    """API test run"""
    # Add logger
    test_handler = logging.StreamHandler()
    logger = logging.getLogger(__name__)
    logger.setLevel(logging.INFO)
    logger.addHandler(test_handler)
    logger.info(__doc__)

    # Test run
    SEPARATOR = "=" * 50
    logger.info("Test API - Start")
    info = AMS2Info()
    info.setMode(1)  # set direct access
    info.setPlayerOverride(True)  # enable player override
    info.setPlayerIndex(0)  # set player index to 0
    info.start()
    sleep(0.2)

    logger.info(SEPARATOR)
    logger.info("Test API - Restart")
    info.stop()
    info.setMode()  # set copy access
    info.setPlayerOverride()  # disable player override
    info.start()

    logger.info(SEPARATOR)
    logger.info("Test API - Read")
    data = info.ams2Data
    version = data.mVersion
    driver = data.mParticipantInfo[info.playerIndex].mName
    track = data.mTrackLocation
    logger.info("version: %s", version if version else "not running")
    logger.info("driver : %s", driver if version else "not running")
    logger.info("track  : %s", track if version else "not running")

    logger.info(SEPARATOR)
    logger.info("Test API - Close")
    info.stop()


if __name__ == "__main__":
    test_struct()
    test_session_check()
    test_participant_tracker()
    test_participant_tracker_follows_drivers()
    test_reader()
    test_reader_values()
    test_api()
