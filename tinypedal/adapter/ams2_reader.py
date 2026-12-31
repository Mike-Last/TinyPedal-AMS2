#  TinyPedal is an open-source overlay application for racing simulation.
#  Copyright (C) 2022-2026 TinyPedal developers, see contributors.md file
#  Copyright (C) 2026 Mike Last - unofficial AMS2 fork additions, written with AI assistance
#
#  This file is part of TinyPedal.
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""
AMS2 API data reader
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..calculation import atan2, lap_progress_distance, min_nonzero
from ..constant import DATA
from ..formatter import strip_invalid_char
from ..validator import bytes_decoder
from ..validator import infnan_to_zero as rmnan
from . import _reader
from .ams2_cars import CarValues, car_values
from .ams2_data import (
    TERRAIN_OFFROAD,
    AMS2Constants,
    CarFlags,
    DrsState,
    FlagColour,
    PitMode,
    PitSchedule,
    RaceState,
    SessionState,
    TyreFlags,
    YellowFlagState,
)
from .ams2_sharedmemory import MAX_PARTICIPANTS, AMS2Info
from .ams2_tracks import pit_lane
from .ams2_tyres import optimal_tyre

if TYPE_CHECKING:
    from .ams2_track_maps import TrackMap

tostr = bytes_decoder()

KELVIN_TO_CELSIUS = -273.15
SUSPENSION_TRAVEL_OFFSET = 100.0  # millimeters, keeps suspension deflection positive on most cars
SAFETY_CAR_CLASS = AMS2Constants.SAFETY_CAR_CLASS
PIT_REQUESTED = frozenset((
    PitSchedule.PLAYER_REQUESTED,
    PitSchedule.ENGINEER_REQUESTED,
    PitSchedule.DAMAGE_REQUESTED,
    PitSchedule.MANDATORY,
))
PIT_PENALTY = frozenset((
    PitSchedule.DRIVE_THROUGH,
    PitSchedule.STOP_GO,
))
PIT_EXIT_MODES = frozenset((
    PitMode.DRIVING_OUT_OF_GARAGE,
    PitMode.DRIVING_OUT_OF_PITS,
))


def ams2_sky_type(raininess: float) -> int:
    """AMS2 rain density to RF2 sky type"""
    if raininess <= 0:
        return 1  # 1 Light Clouds
    if raininess < 0.1:
        return 5  # 5 Cloudy & Drizzle
    if raininess < 0.3:
        return 7  # 7 Overcast & Light Rain
    if raininess < 0.6:
        return 8  # 8 Overcast & Rain
    if raininess < 0.9:
        return 9  # 9 Overcast & Heavy Rain
    return 10  # 10 Overcast & Storm


def timed_race_laps(shmm: AMS2Info) -> int:
    """Total laps of a timed race with additional laps, 0 = unknown, or not such a race

    The leader finishes the lap started before the timer ended, then drives mSessionAdditionalLaps
    more laps. While the timer is running, its end is estimated from the leader's lap time.
    """
    data = shmm.ams2Data
    laps_extra = data.mSessionAdditionalLaps
    laps_done = shmm.ams2Tracker.timer_end_laps
    if (
        laps_extra <= 0
        or laps_done < 0
        or data.mSessionDuration <= 0
        or data.mSessionState not in (SessionState.RACE, SessionState.FORMATION_LAP)
    ):
        return 0
    seconds = rmnan(data.mEventTimeRemaining)
    if seconds > 0:
        for index in range(min(data.mNumParticipants, MAX_PARTICIPANTS)):
            if data.mParticipantInfo[index].mRacePosition == 1:
                break
        else:
            return 0
        laptime = rmnan(data.mLastLapTimes[index])
        if laptime <= 0:  # first lap, use player's from qualifying
            laptime = shmm.ams2Tracker.best_laptime
        if laptime <= 0:
            return 0
        laps_done += int(seconds / laptime + lap_progress_distance(
            rmnan(data.mParticipantInfo[index].mCurrentLapDistance), rmnan(data.mTrackLength)))
    return laps_done + 1 + laps_extra


class DataAdapter:
    """Read & sort data into groups"""

    __slots__ = (
        "shmm",
    )

    def __init__(self, shmm: AMS2Info) -> None:
        """Initialize API setting

        Args:
            shmm: shared memory API data.
        """
        self.shmm = shmm

    def is_player_index(self, index: int | None) -> bool:
        """Is index pointing to player (None or player index)"""
        return index is None or index == self.shmm.playerIndex

    def index_of(self, index: int | None) -> int:
        """Get valid participant index"""
        if index is None:
            return self.shmm.playerIndex
        if 0 <= index < MAX_PARTICIPANTS:
            return index
        return 0

    def player_car(self) -> CarValues:
        """Values of player's car, from game files"""
        return car_values(tostr(self.shmm.ams2Data.mCarName))


class State(_reader.State, DataAdapter):
    """State"""

    __slots__ = ()

    def active(self) -> bool:
        """Is active (driving or overriding)"""
        return self.shmm.isActive

    def paused(self) -> bool:
        """Is paused"""
        return self.shmm.isPaused

    def resets(self) -> int:
        """Number of player vehicle resets"""
        return self.shmm.vehicleResets

    def version(self) -> str:
        """Identify API version"""
        data = self.shmm.ams2Data
        if data.mVersion:
            return f"{data.mVersion}.{data.mBuildVersionNumber}"
        return DATA.TEXT_NA


class Brake(_reader.Brake, DataAdapter):
    """Brake"""

    __slots__ = ()

    def compound_name(self, index: int | None = None) -> tuple[str, str]:
        """Brake compound name, front, rear"""
        return "", ""

    def bias_front(self, index: int | None = None) -> float:
        """Brake bias front (fraction), AMS2 reports rear bias"""
        bias = self.shmm.ams2Data.mBrakeBias
        if bias < 0:
            return 0.0
        return rmnan(1 - bias)

    def optimal_temperature(self) -> tuple[tuple[int, int] | None, tuple[int, int] | None]:
        """Player's optimal brake temperature range (Celsius), front, rear, None if unknown

        Only AMS2 has this, from game files, it is not part of the shared reader interface.
        """
        car = self.player_car()
        return car.brake_front, car.brake_rear

    def migration(self, index: int | None = None) -> float:
        """Brake migration (percent)"""
        return 0.0

    def pressure(self, index: int | None = None, scale: float = 1) -> tuple[float, ...]:
        """Brake pressure (fraction), estimated from brake input"""
        brake = rmnan(self.shmm.ams2Data.mBrake) * scale
        return brake, brake, brake, brake

    def temperature(self, index: int | None = None) -> tuple[float, ...]:
        """Brake temperature (Celsius)"""
        data = self.shmm.ams2Data.mBrakeTempCelsius
        return (
            rmnan(data[0]),
            rmnan(data[1]),
            rmnan(data[2]),
            rmnan(data[3]),
        )

    def wear(self, index: int | None = None) -> tuple[float, ...]:
        """Brake remaining thickness (meters)"""
        return DATA.WHEELS_NA


class ElectricMotor(_reader.ElectricMotor, DataAdapter):
    """Electric motor"""

    __slots__ = ()

    def state(self, index: int | None = None) -> int:
        """Motor state, 0 = n/a, 1 = off, 2 = drain, 3 = regen

        AMS2 only reports boost (push-to-pass or KERS), active boost is used as drain state.
        """
        if not self.is_player_index(index):
            return 0
        data = self.shmm.ams2Data
        if data.mBoostActive:
            return 2
        if data.mBoostAmount > 0:
            return 1
        return 0

    def battery_charge(self, index: int | None = None) -> float:
        """Battery charge (fraction), remaining boost amount"""
        if not self.is_player_index(index):
            return 0.0
        return min(max(rmnan(self.shmm.ams2Data.mBoostAmount) * 0.01, 0.0), 1.0)

    def rpm(self, index: int | None = None) -> float:
        """Motor RPM (rev per minute)"""
        return 0.0

    def torque(self, index: int | None = None) -> float:
        """Motor torque (Nm)"""
        return 0.0

    def motor_temperature(self, index: int | None = None) -> float:
        """Motor temperature (Celsius)"""
        return 0.0

    def water_temperature(self, index: int | None = None) -> float:
        """Motor water temperature (Celsius)"""
        return 0.0

    def regeneration_level(self, index: int | None = None) -> float:
        """Regeneration level (kW)"""
        return 0.0


class Engine(_reader.Engine, DataAdapter):
    """Engine"""

    __slots__ = ()

    def gear(self, index: int | None = None) -> int:
        """Gear"""
        return self.shmm.ams2Data.mGear

    def gear_max(self, index: int | None = None) -> int:
        """Max gear"""
        return max(self.shmm.ams2Data.mNumGears, 0)

    def rpm(self, index: int | None = None) -> float:
        """RPM (rev per minute)"""
        return rmnan(self.shmm.ams2Data.mRpm)

    def temperature_limit(self) -> tuple[int, int]:
        """Player's oil & water temperature limit (Celsius), 0 if unknown

        Only AMS2 has this, from game files, it is not part of the shared reader interface.
        """
        car = self.player_car()
        return car.oil_limit, car.water_limit

    def rpm_max(self, index: int | None = None) -> float:
        """Max RPM (rev per minute)"""
        return rmnan(self.shmm.ams2Data.mMaxRPM)

    def torque(self, index: int | None = None) -> float:
        """Torque (Nm)"""
        return rmnan(self.shmm.ams2Data.mEngineTorque)

    def turbo(self, index: int | None = None) -> float:
        """Turbo pressure (Pa)

        Documented as fraction but observed as Pa, unset = -1.
        """
        return max(rmnan(self.shmm.ams2Data.mTurboBoostPressure), 0.0)

    def oil_temperature(self, index: int | None = None) -> float:
        """Oil temperature (Celsius)"""
        return rmnan(self.shmm.ams2Data.mOilTempCelsius)

    def water_temperature(self, index: int | None = None) -> float:
        """Water temperature (Celsius)"""
        return rmnan(self.shmm.ams2Data.mWaterTempCelsius)

    def exhaust_temperature(self, index: int | None = None) -> float:
        """Exhaust temperature (Celsius)"""
        return 0.0

    def lift_and_coast_progress(self, index: int | None = None) -> float:
        """Lift and coast progress (fraction), range 0.0 to 1.0"""
        return 0.0

    def fuel(self, index: int | None = None) -> float:
        """Remaining fuel (liters)"""
        if self.is_player_index(index):
            data = self.shmm.ams2Data
            return rmnan(data.mFuelLevel * data.mFuelCapacity)
        return 0.0

    def fuel_fraction(self, index: int | None = None) -> float:
        """Remaining fuel (fraction)"""
        if self.is_player_index(index):
            return rmnan(self.shmm.ams2Data.mFuelLevel)
        return 0.0

    def tank_capacity(self, index: int | None = None) -> float:
        """Fuel tank capacity (liters)"""
        if self.is_player_index(index):
            return rmnan(self.shmm.ams2Data.mFuelCapacity)
        return 0.0

    def virtual_energy(self, index: int | None = None) -> float:
        """Remaining virtual energy (fraction)"""
        return 0.0

    def max_virtual_energy(self) -> float:
        """Maximum virtual energy (joule)"""
        return 0.0

    def absolute_refill(self) -> float:
        """Absolute refill fuel (liter) or virtual energy (percent)"""
        return 0.0


class Inputs(_reader.Inputs, DataAdapter):
    """Inputs"""

    __slots__ = ()

    def throttle(self, index: int | None = None) -> float:
        """Throttle filtered (fraction)"""
        return rmnan(self.shmm.ams2Data.mThrottle)

    def throttle_raw(self, index: int | None = None) -> float:
        """Throttle raw (fraction), only available for player"""
        if not self.is_player_index(index):
            return 0.0
        return rmnan(self.shmm.ams2Data.mUnfilteredThrottle)

    def brake(self, index: int | None = None) -> float:
        """Brake filtered (fraction)"""
        return rmnan(self.shmm.ams2Data.mBrake)

    def brake_raw(self, index: int | None = None) -> float:
        """Brake raw (fraction), only available for player"""
        if not self.is_player_index(index):
            return 0.0
        return rmnan(self.shmm.ams2Data.mUnfilteredBrake)

    def clutch(self, index: int | None = None) -> float:
        """Clutch filtered (fraction)"""
        return rmnan(self.shmm.ams2Data.mClutch)

    def clutch_raw(self, index: int | None = None) -> float:
        """Clutch raw (fraction), only available for player"""
        if not self.is_player_index(index):
            return 0.0
        return rmnan(self.shmm.ams2Data.mUnfilteredClutch)

    def steering(self, index: int | None = None) -> float:
        """Steering (fraction)"""
        return rmnan(self.shmm.ams2Data.mSteering)

    def steering_range(self, index: int | None = None) -> float:
        """Steering physical rotation range (degrees), from game files"""
        return self.player_car().steering_range

    def force_feedback(self) -> float:
        """Steering force feedback (fraction)"""
        return 0.0


class Lap(_reader.Lap, DataAdapter):
    """Lap"""

    __slots__ = ()

    def completed(self, index: int | None = None) -> int:
        """Total completed laps"""
        idx = self.index_of(index)
        return self.shmm.ams2Tracker.completed_laps(
            idx, self.shmm.ams2Data.mParticipantInfo[idx].mLapsCompleted
        )

    def track_length(self) -> float:
        """Full lap or track length (meters)"""
        return rmnan(self.shmm.ams2Data.mTrackLength)

    def distance(self, index: int | None = None) -> float:
        """Distance into lap (meters)"""
        idx = self.index_of(index)
        data = self.shmm.ams2Data
        dist = rmnan(data.mParticipantInfo[idx].mCurrentLapDistance)
        # Lap distance can be 0.0 during pit exit (seen in some sessions, not in all);
        # report a tiny positive distance while exiting pits so lap modules arm on
        # the outlap while in_pits() is still True.
        if dist == 0 and data.mPitModes[idx] in PIT_EXIT_MODES:
            return 0.001
        return dist

    def progress(self, index: int | None = None) -> float:
        """Lap progress (fraction), distance into lap"""
        data = self.shmm.ams2Data
        return rmnan(lap_progress_distance(
            data.mParticipantInfo[self.index_of(index)].mCurrentLapDistance,
            data.mTrackLength,
        ))

    def maximum(self) -> int:
        """Maximum lap"""
        laps = self.shmm.ams2Data.mLapsInEvent
        if laps > 0:
            return laps
        laps = timed_race_laps(self.shmm)
        if laps > 0:
            return laps
        return DATA.MAX_LAPS

    def remaining(self, index: int | None = None) -> float:
        """Remaining lap, count from current lap progress"""
        laps_total = self.shmm.ams2Data.mLapsInEvent
        if laps_total <= 0:
            laps_total = timed_race_laps(self.shmm)
        if laps_total <= 0:
            return 0.0
        laps_left = rmnan(laps_total - self.completed(index) - self.progress(index))
        if laps_left < 0:
            laps_left = 0.0
        return laps_left

    def sector_index(self, index: int | None = None) -> int:
        """Sector index, 0 = S1, 1 = S2, 2 = S3"""
        sector = self.shmm.ams2Data.mParticipantInfo[self.index_of(index)].mCurrentSector
        if sector <= 0:
            return 0
        if sector == 1:
            return 1
        return 2

    def safety_car_distance(self) -> float:
        """Safety car's distance into lap (meters), AMS2 lists the safety car as a participant"""
        data = self.shmm.ams2Data
        for index in range(min(data.mNumParticipants, MAX_PARTICIPANTS) - 1, -1, -1):  # normally last
            if data.mCarClassNames[index].value == SAFETY_CAR_CLASS:
                return rmnan(data.mParticipantInfo[index].mCurrentLapDistance)
        return 0.0

    def safety_car_active(self) -> bool:
        """Is safety car (full course yellow) active on track"""
        return self.shmm.ams2Data.mYellowFlagState > YellowFlagState.NONE


class Session(_reader.Session, DataAdapter):
    """Session"""

    __slots__ = ()

    def combo_name(self) -> str:
        """Track & vehicle combo name, strip off invalid char"""
        class_name = tostr(self.shmm.ams2Data.mCarClassName)
        return strip_invalid_char(f"{self.track_name()} - {class_name}")

    def pit_lane(self) -> tuple[float, int, int] | None:
        """Pit speed limit (m/s), pit entry & exit position (meters), 0 if unknown, None if unknown track

        Only AMS2 has this, from game files, it is not part of the shared reader interface.
        """
        data = self.shmm.ams2Data
        return pit_lane(tostr(data.mTrackLocation), tostr(data.mTrackVariation), rmnan(data.mTrackLength))

    def track_map(self) -> TrackMap | None:
        """Track map, None if unknown track

        Only AMS2 has this, from game files, it is not part of the shared reader interface.
        """
        from .ams2_track_maps import track_map

        data = self.shmm.ams2Data
        return track_map(tostr(data.mTrackLocation), tostr(data.mTrackVariation), rmnan(data.mTrackLength))

    def track_name(self) -> str:
        """Track name, strip off invalid char"""
        data = self.shmm.ams2Data
        location = tostr(data.mTrackLocation)
        variation = tostr(data.mTrackVariation)
        if variation:
            return strip_invalid_char(f"{location} {variation}")
        return strip_invalid_char(location)

    def identifier(self) -> tuple[int, int, int]:
        """Identify session"""
        data = self.shmm.ams2Data
        session_stamp = int(self.shmm.vehicleResets * 100 + data.mSessionState)
        session_etime = int(self.shmm.elapsed)
        session_tlaps = data.mParticipantInfo[self.shmm.playerIndex].mLapsCompleted
        return session_stamp, session_etime, session_tlaps

    def elapsed(self) -> float:
        """Session elapsed time (seconds)"""
        return self.shmm.elapsed

    def remaining(self) -> float:
        """Session time remaining (seconds), minimum limit to 0"""
        data = self.shmm.ams2Data
        seconds = data.mEventTimeRemaining
        if seconds <= 0:
            return 0.0
        # Both mSessionDuration and mEventTimeRemaining are observed in seconds
        # (despite header comments); convert only if out of range as milliseconds
        if data.mSessionDuration > 0 and seconds > data.mSessionDuration + 60:
            seconds *= 0.001
        return rmnan(seconds)

    def session_type(self) -> int:
        """Session type, 0 = TESTDAY, 1 = PRACTICE, 2 = QUALIFY, 3 = WARMUP, 4 = RACE, 5 = HOTLAP"""
        session = self.shmm.ams2Data.mSessionState
        if session in (SessionState.RACE, SessionState.FORMATION_LAP):
            return 4
        if session == SessionState.QUALIFY:
            return 2
        if session == SessionState.PRACTICE:
            return 1
        if session == SessionState.TIME_ATTACK:
            return 5
        return 0  # test day

    def finish_type(self, as_lap: bool | None = None) -> int:
        """Race finish type, 0 = time, 1 = laps only, 2 = laps & time"""
        data = self.shmm.ams2Data
        if data.mSessionDuration <= 0 and data.mLapsInEvent > 0:
            return 1  # laps only
        # Time only. With additional laps after the timer, time alone gives too few laps,
        # so count laps instead wherever a choice is given.
        if as_lap is not None and timed_race_laps(self.shmm) > 0:
            return 1
        return 0

    def in_race(self) -> bool:
        """Is in race session"""
        return self.shmm.ams2Data.mSessionState in (SessionState.RACE, SessionState.FORMATION_LAP)

    def private_qualifying(self) -> bool:
        """Is private qualifying"""
        return self.shmm.ams2Data.mSessionIsPrivate

    def pit_open(self) -> bool:
        """Is pit lane open"""
        return self.shmm.ams2Data.mYellowFlagState not in (
            YellowFlagState.PENDING,
            YellowFlagState.PITS_CLOSED,
        )

    def pre_race(self) -> bool:
        """Before race starts (green flag)"""
        data = self.shmm.ams2Data
        return data.mSessionState == SessionState.FORMATION_LAP or (
            data.mSessionState == SessionState.RACE
            and data.mRaceState <= RaceState.NOT_STARTED
        )

    def green_flag(self) -> bool:
        """Green flag (race starts)"""
        data = self.shmm.ams2Data
        return (
            data.mSessionState == SessionState.RACE
            and data.mRaceState >= RaceState.RACING
        )

    def blue_flag(self, index: int | None = None) -> bool:
        """Is under blue flag"""
        return self.shmm.ams2Data.mHighestFlagColours[self.index_of(index)] == FlagColour.BLUE

    def yellow_flag(self) -> bool:
        """Is there yellow flag in any sectors"""
        data = self.shmm.ams2Data
        return (
            data.mHighestFlagColour in (FlagColour.YELLOW, FlagColour.DOUBLE_YELLOW)
            or data.mYellowFlagState > YellowFlagState.NONE
        )

    def start_lights(self) -> int:
        """Start lights countdown sequence, 0=green flag, -1=no start lights"""
        return -1

    def track_temperature(self) -> float:
        """Track temperature (Celsius)"""
        return rmnan(self.shmm.ams2Data.mTrackTemperature)

    def ambient_temperature(self) -> float:
        """Ambient temperature (Celsius)"""
        return rmnan(self.shmm.ams2Data.mAmbientTemperature)

    def raininess(self) -> float:
        """Rain severity (fraction), range 0.0 - 1.0, snow counts as precipitation"""
        data = self.shmm.ams2Data
        return min(max(rmnan(data.mRainDensity), rmnan(data.mSnowDensity), 0.0), 1.0)

    def wetness(self) -> float:
        """Road wetness set (fraction), not available"""
        return 0.0

    def weather_forecast(self) -> tuple[tuple[float, int, float, float], ...]:
        """Weather forecast nodes, not available"""
        return ()

    def cloud_coverage(self) -> int:
        """Cloud coverage (type index), range 0 to 10"""
        return ams2_sky_type(self.raininess())

    def grip_level(self) -> float:
        """Track base grip level, not available"""
        return 0.0

    def track_time(self, scale: int = 1) -> float:
        """Track time, not available"""
        return 0.0

    def time_scale(self) -> int:
        """Time scale, not available"""
        return 1

    def limits_points(self) -> float:
        """Track limits points per penalty"""
        return 0.0

    def cut_points(self, index: int | None = None) -> float:
        """Current track limits cut points per penalty"""
        return 0.0

    def wind_direction(self) -> float:
        """Wind direction (degrees)"""
        data = self.shmm.ams2Data
        wind_dir = rmnan(atan2(data.mWindDirectionX, data.mWindDirectionY) * 57.29577951308232)
        if wind_dir == 0:
            return 0
        return wind_dir - wind_dir // 360 * 360

    def wind_speed(self) -> float:
        """Wind speed (m/s)"""
        return rmnan(self.shmm.ams2Data.mWindSpeed)


class Switch(_reader.Switch, DataAdapter):
    """Switch"""

    __slots__ = ()

    def tc_level(self, index: int | None = None) -> int:
        """TC level"""
        return self.shmm.ams2Data.mTractionControlSetting

    def tc_cut_level(self, index: int | None = None) -> int:
        """TC cut level"""
        return -1

    def tc_slip_level(self, index: int | None = None) -> int:
        """TC slip level"""
        return -1

    def abs_level(self, index: int | None = None) -> int:
        """ABS level"""
        return self.shmm.ams2Data.mAntiLockSetting

    def motor_map_level(self, index: int | None = None) -> int:
        """Motor or engine map level, ERS deployment mode if available"""
        mode = self.shmm.ams2Data.mErsDeploymentMode
        if mode > 0:
            return mode
        return -1

    def brake_migration_level(self, index: int | None = None) -> int:
        """Brake migration level"""
        return -1

    def front_arb_level(self, index: int | None = None) -> int:
        """Front anti-roll bar level"""
        return -1

    def rear_arb_level(self, index: int | None = None) -> int:
        """Rear anti-roll bar level"""
        return -1

    def wipers(self, index: int | None = None) -> int:
        """Wipers state, 0 = off, 1 = auto, 2 = slow, 3 = fast"""
        return 0

    def headlights(self, index: int | None = None) -> int:
        """Headlights"""
        return int(self.shmm.ams2Data.mCarFlags & CarFlags.HEADLIGHT > 0)

    def ignition(self, index: int | None = None, stall_rpm: float = 100) -> int:
        """Ignition, 0=engine off, 1=ignition on, 2=engine on"""
        data = self.shmm.ams2Data
        if data.mCarFlags & CarFlags.ENGINE_ACTIVE:
            if data.mRpm > stall_rpm:
                return 2
            return 1
        return 0

    def speed_limiter(self, index: int | None = None) -> int:
        """Speed limiter"""
        return int(self.shmm.ams2Data.mCarFlags & CarFlags.SPEED_LIMITER > 0)

    def tc_active(self, index: int | None = None) -> bool:
        """TC activation state"""
        return self.shmm.ams2Data.mCarFlags & CarFlags.TCS > 0

    def abs_active(self, index: int | None = None) -> bool:
        """ABS activation state"""
        data = self.shmm.ams2Data
        return data.mAntiLockActive or data.mCarFlags & CarFlags.ABS > 0

    def drs_status(self, index: int | None = None) -> int:
        """DRS status, 0 not_available, 1 available, 2 allowed(not activated), 3 activated"""
        state = self.shmm.ams2Data.mDrsState
        if not state & DrsState.INSTALLED:
            return 0
        if state & DrsState.ACTIVE:
            return 3
        if not state & DrsState.ZONE_RULES or state & DrsState.AVAILABLE_NOW:
            return 2
        if state & DrsState.AVAILABLE_NEXT:
            return 1
        return 0

    def auto_clutch(self) -> bool:
        """Auto clutch"""
        return False


class Timing(_reader.Timing, DataAdapter):
    """Timing"""

    __slots__ = ()

    def elapsed(self, index: int | None = None) -> float:
        """Current elapsed time (seconds)"""
        return self.shmm.elapsed

    def is_last_valid(self, index: int | None = None) -> bool:
        """Is last lap time valid"""
        idx = self.index_of(index)
        data = self.shmm.ams2Data
        if data.mLastLapTimes[idx] <= 0:
            return False
        return self.shmm.ams2Tracker.is_last_valid(
            idx, data.mParticipantInfo[idx].mLapsCompleted
        )

    def current_laptime(self, index: int | None = None) -> float:
        """Current lap time (seconds)"""
        data = self.shmm.ams2Data
        idx = self.index_of(index)
        if self.is_player_index(index):
            # AMS2 keeps the time of the last lap after the session is finished,
            # count from the finish line as on any other lap
            lap_start = self.shmm.ams2Tracker.lap_start[idx]
            if lap_start > 0 and data.mRaceStates[idx] == RaceState.FINISHED:
                return max(self.shmm.elapsed - lap_start, 0.0)
            return max(rmnan(data.mCurrentTime), 0.0)
        sector = data.mParticipantInfo[idx].mCurrentSector
        if sector == 0:
            s1 = data.mCurrentSector1Times[idx]
            if s1 >= 0:
                return rmnan(s1)
        elif sector == 1:
            s1 = data.mCurrentSector1Times[idx]
            s2 = data.mCurrentSector2Times[idx]
            if s1 > 0 and s2 >= 0:
                return rmnan(s1 + s2)
        elif sector == 2:
            s1 = data.mCurrentSector1Times[idx]
            s2 = data.mCurrentSector2Times[idx]
            s3 = data.mCurrentSector3Times[idx]
            if s1 > 0 and s2 > 0 and s3 >= 0:
                return rmnan(s1 + s2 + s3)
        return max(self.shmm.elapsed - self.shmm.ams2Tracker.lap_start[idx], 0.0)

    def last_laptime(self, index: int | None = None) -> float:
        """Last lap time (seconds), positive=valid, negative=invalid"""
        last = max(rmnan(self.shmm.ams2Data.mLastLapTimes[self.index_of(index)]), 0.0)
        if self.is_last_valid(index):
            return last
        return -last

    def best_laptime(self, index: int | None = None) -> float:
        """Best lap time (seconds)"""
        return max(rmnan(self.shmm.ams2Data.mFastestLapTimes[self.index_of(index)]), 0.0)

    def reference_laptime(self, index: int | None = None, laptime: float = 0) -> float:
        """Reference lap time (seconds)"""
        if 0 < laptime < DATA.MAX_SECONDS:
            return laptime
        init_time = min_nonzero((
            self.best_laptime(index),
            abs(self.last_laptime(index)),
            DATA.MAX_SECONDS,
        ))
        if 0 < init_time < DATA.MAX_SECONDS:
            return init_time
        # Set to estimated laptime only if other laptime not available
        # as estimated laptime can be faster than other laptime
        return min_nonzero((
            self.estimated_laptime(index),
            DATA.MAX_SECONDS,
        ))

    def estimated_laptime(self, index: int | None = None) -> float:
        """Estimated lap time (seconds), default to 120.0 if zero

        Use player reference lap time for all vehicles,
        so that relative time gaps share same time scale.
        """
        init_time = min_nonzero((
            self.best_laptime(),
            abs(self.last_laptime()),
            DATA.MAX_SECONDS,
        ))
        if 0 < init_time < DATA.MAX_SECONDS:
            return init_time
        laptime = rmnan(self.shmm.ams2Data.mTrackLength / 40)
        if laptime > 0:
            return laptime
        return 120.0

    def estimated_time_into(self, index: int | None = None) -> float:
        """Estimated time into lap (seconds)"""
        data = self.shmm.ams2Data
        progress = lap_progress_distance(
            data.mParticipantInfo[self.index_of(index)].mCurrentLapDistance,
            data.mTrackLength,
        )
        return rmnan(self.estimated_laptime() * progress)

    def last_sector(self, index: int | None = None) -> float:
        """Last sector time (seconds)"""
        idx = self.index_of(index)
        data = self.shmm.ams2Data
        sector = data.mParticipantInfo[idx].mCurrentSector
        if sector == 1:  # in S2, last sector is S1
            if data.mLapsInvalidated[idx]:
                return 0.0
            sec = data.mCurrentSector1Times[idx]
            if sec <= 0 and self.is_player_index(index):
                sec = data.mCurrentSector1Time
            return rmnan(sec) if sec > 0 else 0.0
        if sector == 2:  # in S3, last sector is S2
            if data.mLapsInvalidated[idx]:
                return 0.0
            sec = data.mCurrentSector2Times[idx]
            if sec <= 0 and self.is_player_index(index):
                sec = data.mCurrentSector2Time
            return rmnan(sec) if sec > 0 else 0.0
        if sector == 0:  # in S1, last sector is S3 (kept until S3 starts again)
            if not self.is_last_valid(index):
                return 0.0
            sec = data.mCurrentSector3Times[idx]
            if sec <= 0 and self.is_player_index(index):
                sec = data.mCurrentSector3Time
            return rmnan(sec) if sec > 0 else 0.0
        return 0.0


class Tyre(_reader.Tyre, DataAdapter):
    """Tyre (front left, front right, rear left, rear right)"""

    __slots__ = ()

    def compound_name(self, index: int | None = None) -> tuple[str, ...]:
        """Tyre compound name set"""
        if self.is_player_index(index):
            data = self.shmm.ams2Data.mTyreCompound
            return (
                tostr(data[0].value),
                tostr(data[1].value),
                tostr(data[2].value),
                tostr(data[3].value),
            )
        return "", "", "", ""

    def compound_class(self, index: int | None = None) -> tuple[str, ...]:
        """Tyre compound name set with class name prefix"""
        if self.is_player_index(index):
            class_name = tostr(self.shmm.ams2Data.mCarClassName)
            return tuple(
                f"{class_name} - {compound}" if compound else ""
                for compound in self.compound_name()
            )
        return "", "", "", ""

    def _optimal_tyres(self) -> tuple[tuple[int, int, int, int] | None, ...]:
        """Player's optimal temperature range & pressure set, from game files"""
        data = self.shmm.ams2Data
        class_name = tostr(data.mCarClassName)
        vehicle_name = tostr(data.mCarName)
        return tuple(
            optimal_tyre(class_name, vehicle_name, compound)
            for compound in self.compound_name()
        )

    def optimal_surface_temperature(self) -> tuple[tuple[int, int] | None, ...]:
        """Player's optimal tyre surface temperature range set (Celsius), None if unknown

        Only AMS2 has this, it is not part of the shared reader interface.
        """
        return tuple(tyre and tyre[:2] for tyre in self._optimal_tyres())

    def optimal_pressure(self) -> tuple[int, ...]:
        """Player's optimal hot tyre pressure set (kPa), 0 if unknown

        Only AMS2 has this, it is not part of the shared reader interface.
        """
        return tuple(tyre[2 + index // 2] if tyre else 0 for index, tyre in enumerate(self._optimal_tyres()))

    def surface_temperature_avg(self, index: int | None = None) -> tuple[float, ...]:
        """Tyre surface temperature set (Celsius) average

        Tread temperature is the average of left, center, right, and always available.
        """
        data = self.shmm.ams2Data.mTyreTreadTemp
        return tuple(
            rmnan(data[idx]) + KELVIN_TO_CELSIUS if data[idx] > 0 else 0.0
            for idx in range(4)
        )

    def surface_temperature_ico(self, index: int | None = None) -> tuple[float, ...]:
        """Tyre surface temperature set (Celsius) left,center,right

        AMS2 reports 0 for all three while it drives the car out of the garage, and after
        the session is finished, use average temperature instead.
        """
        data = self.shmm.ams2Data
        left = data.mTyreTempLeft
        center = data.mTyreTempCenter
        right = data.mTyreTempRight
        average = self.surface_temperature_avg()
        output: list[float] = []
        for idx in range(4):
            if left[idx] == center[idx] == right[idx] == 0:
                output += (average[idx],) * 3
            else:
                output += (rmnan(left[idx]), rmnan(center[idx]), rmnan(right[idx]))
        return tuple(output)

    def inner_temperature_avg(self, index: int | None = None) -> tuple[float, ...]:
        """Tyre inner temperature set (Celsius) average"""
        data = self.shmm.ams2Data.mTyreLayerTemp
        return (
            rmnan(data[0]) + KELVIN_TO_CELSIUS,
            rmnan(data[1]) + KELVIN_TO_CELSIUS,
            rmnan(data[2]) + KELVIN_TO_CELSIUS,
            rmnan(data[3]) + KELVIN_TO_CELSIUS,
        )

    def inner_temperature_ico(self, index: int | None = None) -> tuple[float, ...]:
        """Tyre inner temperature set (Celsius) inner,center,outer"""
        front_left, front_right, rear_left, rear_right = self.inner_temperature_avg()
        return (
            front_left, front_left, front_left,
            front_right, front_right, front_right,
            rear_left, rear_left, rear_left,
            rear_right, rear_right, rear_right,
        )

    def pressure(self, index: int | None = None) -> tuple[float, ...]:
        """Tyre pressure (kPa), header says PSI but AMS2 reports kPa"""
        data = self.shmm.ams2Data.mAirPressure
        return (
            rmnan(data[0]),
            rmnan(data[1]),
            rmnan(data[2]),
            rmnan(data[3]),
        )

    def load(self, index: int | None = None) -> tuple[float, ...]:
        """Tyre load (Newtons)"""
        return DATA.WHEELS_ZERO

    def wear(self, index: int | None = None) -> tuple[float, ...]:
        """Tyre wear (fraction), remaining tread"""
        data = self.shmm.ams2Data.mTyreWear
        return (
            rmnan(1 - data[0]),
            rmnan(1 - data[1]),
            rmnan(1 - data[2]),
            rmnan(1 - data[3]),
        )

    def puncture(self, index: int | None = None, threshold: float = 1) -> tuple[bool, ...]:
        """Tyre puncture state"""
        data = self.shmm.ams2Data.mTyreFlags
        return (
            not data[0] & TyreFlags.INFLATED,
            not data[1] & TyreFlags.INFLATED,
            not data[2] & TyreFlags.INFLATED,
            not data[3] & TyreFlags.INFLATED,
        )

    def carcass_temperature(self, index: int | None = None) -> tuple[float, ...]:
        """Tyre carcass temperature (Celsius)"""
        data = self.shmm.ams2Data.mTyreCarcassTemp
        return (
            rmnan(data[0]) + KELVIN_TO_CELSIUS,
            rmnan(data[1]) + KELVIN_TO_CELSIUS,
            rmnan(data[2]) + KELVIN_TO_CELSIUS,
            rmnan(data[3]) + KELVIN_TO_CELSIUS,
        )

    def vertical_deflection(self, index: int | None = None) -> tuple[float, ...]:
        """Tyre vertical deflection (millimeters)"""
        return 1, 1, 1, 1

    def slip_angle(self, index: int | None = None) -> tuple[float, ...]:
        """Tyre slip angle (radians)"""
        return DATA.WHEELS_ZERO


class Vehicle(_reader.Vehicle, DataAdapter):
    """Vehicle"""

    __slots__ = ()

    def incidents(self, index: int | None = None) -> int:
        """Number of incidents"""
        return 0

    def is_player(self, index: int = 0) -> bool:
        """Is local player"""
        return self.shmm.playerIndex == index

    def is_driving(self) -> bool:
        """Is local player driving or in monitor"""
        return self.shmm.ams2Data.mMaxRPM > 0

    def player_index(self) -> int:
        """Get Local player index"""
        return self.shmm.playerIndex

    def slot_id(self, index: int | None = None) -> int:
        """Vehicle slot id"""
        return self.index_of(index)

    def driver_name(self, index: int | None = None) -> str:
        """Driver name"""
        return tostr(self.shmm.ams2Data.mParticipantInfo[self.index_of(index)].mName)

    def team_name(self, index: int | None = None) -> str:
        """Team name"""
        return ""

    def vehicle_model(self, index: int | None = None) -> str:
        """Vehicle model name"""
        return tostr(self.shmm.ams2Data.mCarNames[self.index_of(index)].value)

    def class_name(self, index: int | None = None) -> str:
        """Vehicle class name"""
        return tostr(self.shmm.ams2Data.mCarClassNames[self.index_of(index)].value)

    def same_class(self, index: int | None = None) -> bool:
        """Is same vehicle class"""
        class_names = self.shmm.ams2Data.mCarClassNames
        return class_names[self.index_of(index)].value == class_names[self.shmm.playerIndex].value

    def total_vehicles(self) -> int:
        """Total vehicles, without the safety car

        AMS2 lists the safety car as last participant, in last place, parked in the pit lane.
        """
        data = self.shmm.ams2Data
        total = min(max(data.mNumParticipants, 0), MAX_PARTICIPANTS)
        if total > 1 and data.mCarClassNames[total - 1].value == SAFETY_CAR_CLASS:
            return total - 1
        return total

    def place(self, index: int | None = None) -> int:
        """Vehicle overall place"""
        return self.shmm.ams2Data.mParticipantInfo[self.index_of(index)].mRacePosition

    def qualification(self, index: int | None = None) -> int:
        """Vehicle qualification place, use starting grid position if recorded"""
        index = self.index_of(index)
        grid = self.shmm.ams2Tracker.grid[index]
        if grid > 0:
            return grid
        return self.shmm.ams2Data.mParticipantInfo[index].mRacePosition

    def in_pits(self, index: int | None = None) -> bool:
        """Is in pits"""
        return self.shmm.ams2Data.mPitModes[self.index_of(index)] != PitMode.NONE

    def in_garage(self, index: int | None = None) -> bool:
        """Is in garage"""
        return self.shmm.ams2Data.mPitModes[self.index_of(index)] in (
            PitMode.IN_GARAGE,
            PitMode.DRIVING_OUT_OF_GARAGE,
        )

    def in_paddock(self, index: int | None = None) -> int:
        """Is in paddock (either pit lane or garage), 0 = on track, 1 = pit lane, 2 = garage"""
        if self.in_garage(index):
            return 2
        return int(self.in_pits(index))

    def number_pitstops(self, index: int | None = None) -> int:
        """Number of pit stops"""
        return self.shmm.ams2Tracker.pitstops[self.index_of(index)]

    def number_penalties(self, index: int | None = None) -> int:
        """Number of penalties"""
        return int(self.shmm.ams2Data.mPitSchedules[self.index_of(index)] in PIT_PENALTY)

    def penalty_type(self, index: int | None = None) -> int:
        """Most outstanding penalty type, 0 = no penalty, 1 = drive through, 2 = stop go"""
        schedule = self.shmm.ams2Data.mPitSchedules[self.index_of(index)]
        if schedule == PitSchedule.STOP_GO:
            return 2
        if schedule == PitSchedule.DRIVE_THROUGH:
            return 1
        return 0

    def pit_request(self, index: int | None = None) -> bool:
        """Is requested pit"""
        return self.shmm.ams2Data.mPitSchedules[self.index_of(index)] in PIT_REQUESTED

    def pit_stop_time(self) -> float:
        """Estimated pit stop time (seconds)"""
        return 0.0

    def repair_time(self) -> float:
        """Scheduled repair time (seconds)"""
        return 0.0

    def finish_state(self, index: int | None = None) -> int:
        """Finish state, 0 = none, 1 = finished, 2 = DNF, 3 = DQ"""
        state = self.shmm.ams2Data.mRaceStates[self.index_of(index)]
        if state == RaceState.FINISHED:
            # AMS2 also reports finished for cars in practice & qualifying,
            # only a race has a finish
            if self.shmm.ams2Data.mSessionState in (SessionState.RACE, SessionState.FORMATION_LAP):
                return 1
            return 0
        if state in (RaceState.DNF, RaceState.RETIRED):
            return 2
        if state == RaceState.DISQUALIFIED:
            return 3
        return 0

    def orientation_yaw(self, index: int | None = None) -> float:
        """Orientation yaw (radians)"""
        return -rmnan(self.shmm.ams2Data.mOrientations[self.index_of(index)][1])  # in AMS2 coord system

    def position_xyz(self, index: int | None = None) -> tuple[float, float, float]:
        """Raw x,y,z position (meters)"""
        pos = self.shmm.ams2Data.mParticipantInfo[self.index_of(index)].mWorldPosition
        return rmnan(pos[0]), rmnan(pos[1]), rmnan(pos[2])

    def position_longitudinal(self, index: int | None = None) -> float:
        """Longitudinal axis position (meters) related to world plane"""
        return rmnan(self.shmm.ams2Data.mParticipantInfo[self.index_of(index)].mWorldPosition[0])

    def position_lateral(self, index: int | None = None) -> float:
        """Lateral axis position (meters) related to world plane"""
        return -rmnan(self.shmm.ams2Data.mParticipantInfo[self.index_of(index)].mWorldPosition[2])  # in AMS2 coord system

    def position_vertical(self, index: int | None = None) -> float:
        """Vertical axis position (meters) related to world plane"""
        return rmnan(self.shmm.ams2Data.mParticipantInfo[self.index_of(index)].mWorldPosition[1])

    def acceleration_lateral(self, index: int | None = None) -> float:
        """Lateral acceleration (m/s^2)"""
        return rmnan(self.shmm.ams2Data.mLocalAcceleration[0])

    def acceleration_longitudinal(self, index: int | None = None) -> float:
        """Longitudinal acceleration (m/s^2)"""
        return rmnan(self.shmm.ams2Data.mLocalAcceleration[2])

    def acceleration_vertical(self, index: int | None = None) -> float:
        """Vertical acceleration (m/s^2)"""
        return rmnan(self.shmm.ams2Data.mLocalAcceleration[1])

    def velocity_lateral(self, index: int | None = None) -> float:
        """Lateral velocity (m/s) x"""
        return rmnan(self.shmm.ams2Data.mLocalVelocity[0])

    def velocity_longitudinal(self, index: int | None = None) -> float:
        """Longitudinal velocity (m/s) y"""
        return rmnan(self.shmm.ams2Data.mLocalVelocity[2])

    def velocity_vertical(self, index: int | None = None) -> float:
        """Vertical velocity (m/s) z"""
        return rmnan(self.shmm.ams2Data.mLocalVelocity[1])

    def speed(self, index: int | None = None) -> float:
        """Speed (m/s)"""
        if index is None:
            return rmnan(self.shmm.ams2Data.mSpeed)
        return rmnan(self.shmm.ams2Data.mSpeeds[self.index_of(index)])

    def downforce_front(self, index: int | None = None) -> float:
        """Downforce front (Newtons)"""
        return 0.0

    def downforce_rear(self, index: int | None = None) -> float:
        """Downforce rear (Newtons)"""
        return 0.0

    def damage_severity(self, index: int | None = None) -> tuple[float, ...]:
        """Damage severity, sort row by row from left to right, top to bottom

        AMS2 does not provide location based damage,
        aero damage is spread over body parts by estimated impact direction.
        """
        if not self.is_player_index(index):
            return (0.0,) * 8
        return self.shmm.ams2Damage.severity

    def aero_damage(self, index: int | None = None) -> float:
        """Aerodynamic damage (fraction), -1.0 unavailable, 0.0 no damage, 1.0 totaled"""
        if not self.is_player_index(index):
            return -1.0
        return rmnan(self.shmm.ams2Data.mAeroDamage)

    def integrity(self, index: int | None = None) -> float:
        """Vehicle integrity, only available for player"""
        if not self.is_player_index(index):
            return 1.0
        data = self.shmm.ams2Data
        return rmnan(1 - max(data.mAeroDamage, data.mEngineDamage))

    def is_detached(self, index: int | None = None) -> bool:
        """Whether any vehicle parts are detached"""
        return False

    def impact_time(self, index: int | None = None) -> float:
        """Last impact time stamp (seconds), estimated from damage changes & opponent collisions"""
        if not self.is_player_index(index):
            return 0.0
        return self.shmm.ams2Damage.timestamp

    def impact_position(self, index: int | None = None) -> tuple[float, float]:
        """Last impact position x,y coordinates, estimated impact direction"""
        if not self.is_player_index(index):
            return 0.0, 0.0
        return self.shmm.ams2Damage.position

    def setup(self) -> tuple[str, ...]:
        """Car setup data"""
        return ()


class Wheel(_reader.Wheel, DataAdapter):
    """Wheel & suspension (front left, front right, rear left, rear right)"""

    __slots__ = ()

    def track_front(self, index: int | None = None) -> float:
        """Wheel track front (millimeters), from game files"""
        return self.player_car().track_front

    def track_rear(self, index: int | None = None) -> float:
        """Wheel track rear (millimeters), from game files"""
        return self.player_car().track_rear

    def wheelbase(self, index: int | None = None) -> float:
        """Wheelbase (millimeters), from game files"""
        return self.player_car().wheelbase

    def camber(self, index: int | None = None) -> tuple[float, ...]:
        """Wheel camber (radians)"""
        return DATA.WHEELS_ZERO

    def toe(self, index: int | None = None) -> tuple[float, ...]:
        """Wheel toe (radians)"""
        return DATA.WHEELS_ZERO

    def rotation(self, index: int | None = None) -> tuple[float, ...]:
        """Wheel rotation (radians per second), or angular velocity

        Header says rev/s, but AMS2 reports rad/s directly in rF2 sign convention
        (negative while moving forward).
        """
        data = self.shmm.ams2Data.mTyreRPS
        return (
            rmnan(data[0]),
            rmnan(data[1]),
            rmnan(data[2]),
            rmnan(data[3]),
        )

    def ride_height(self, index: int | None = None) -> tuple[float, ...]:
        """Ride height (convert centimeters to millimeters)"""
        data = self.shmm.ams2Data.mRideHeight
        return (
            rmnan(data[0]) * 10,
            rmnan(data[1]) * 10,
            rmnan(data[2]) * 10,
            rmnan(data[3]) * 10,
        )

    def third_spring_deflection(self, index: int | None = None) -> tuple[float, ...]:
        """Third spring deflection front & rear (convert meters to millimeters), see suspension_deflection"""
        data = self.shmm.ams2Data.mSuspensionTravel
        front = SUSPENSION_TRAVEL_OFFSET - rmnan((data[0] + data[1]) * 500)
        rear = SUSPENSION_TRAVEL_OFFSET - rmnan((data[2] + data[3]) * 500)
        return front, front, rear, rear

    def suspension_deflection(self, index: int | None = None) -> tuple[float, ...]:
        """Suspension deflection (convert meters to millimeters)

        AMS2 travel gets smaller while the suspension is compressed, the opposite of rF2,
        so it is inverted. The offset has no meaning, only the change in position does.
        """
        data = self.shmm.ams2Data.mSuspensionTravel
        return (
            SUSPENSION_TRAVEL_OFFSET - rmnan(data[0]) * 1000,
            SUSPENSION_TRAVEL_OFFSET - rmnan(data[1]) * 1000,
            SUSPENSION_TRAVEL_OFFSET - rmnan(data[2]) * 1000,
            SUSPENSION_TRAVEL_OFFSET - rmnan(data[3]) * 1000,
        )

    def suspension_force(self, index: int | None = None) -> tuple[float, ...]:
        """Suspension force (Newtons)"""
        return DATA.WHEELS_ZERO

    def suspension_damage(self, index: int | None = None) -> tuple[float, ...]:
        """Suspension damage (fraction), 0.0 no damage, 1.0 totaled"""
        data = self.shmm.ams2Data.mSuspensionDamage
        return (
            rmnan(data[0]),
            rmnan(data[1]),
            rmnan(data[2]),
            rmnan(data[3]),
        )

    def position_vertical(self, index: int | None = None) -> tuple[float, ...]:
        """Vertical wheel position (convert meters to millimeters) related to vehicle"""
        data = self.shmm.ams2Data.mWheelLocalPositionY
        return (
            rmnan(data[0]) * 1000,
            rmnan(data[1]) * 1000,
            rmnan(data[2]) * 1000,
            rmnan(data[3]) * 1000,
        )

    def is_detached(self, index: int | None = None) -> tuple[bool, ...]:
        """Whether wheel is detached"""
        data = self.shmm.ams2Data.mTyreFlags
        return (
            not data[0] & TyreFlags.ATTACHED,
            not data[1] & TyreFlags.ATTACHED,
            not data[2] & TyreFlags.ATTACHED,
            not data[3] & TyreFlags.ATTACHED,
        )

    def offroad(self, index: int | None = None) -> int:
        """Number of wheels currently off the road"""
        return sum(terrain in TERRAIN_OFFROAD for terrain in self.shmm.ams2Data.mTerrain)
