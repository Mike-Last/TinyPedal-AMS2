"""
Replay a recorded AMS2 session through the real AMS2 API and data modules, in simulated time

Nothing between the shared memory and the module output is mocked: frames are written to a shared
memory of its own name, and read back by the AMS2 API thread. Only time is simulated. Every thread
(API, overlay control, modules) waits on a SimEvent, which hands control back to the replay instead
of sleeping, so threads run one at a time, in fixed order, and a 15 minute session takes seconds.
"""

from __future__ import annotations

import ctypes
import json
import lzma
import os
import struct
import sys
import threading
import time
from array import array
from bisect import bisect_right
from itertools import accumulate
from pathlib import Path

import tinypedal
from tinypedal.adapter import ams2_sharedmemory
from tinypedal.adapter.ams2_data import AMS2Constants, AMS2SharedMemory
from tinypedal.constant import API

SESSION_FILE = Path(__file__).parent / "data" / "ams2_istanbul.ams2ses"
TICK = 0.1  # longest time step, session time does not advance more than this per update
MAX_WAIT = 30  # real seconds, a thread that takes longer is stuck


class RecordedSession:
    """Recorded session, see data/make_ams2_session.py for file format"""

    def __init__(self, path: str | Path):
        data = lzma.decompress(Path(path).read_bytes())
        self.total, words = struct.unpack_from("<II", data)
        assert words * 4 == ctypes.sizeof(AMS2SharedMemory)
        self.times = array("d", data[8:8 + self.total * 8])
        planes = memoryview(data)[8 + self.total * 8:]
        frames = array("I", bytes(self.total * words * 4))
        blank = bytes(self.total * 4)
        column = bytearray(self.total * 4)
        for word in range(words):
            start = word * self.total * 4
            source = planes[start:start + self.total * 4]
            if source == blank:
                continue
            for plane in range(4):
                column[plane::4] = source[plane * self.total:(plane + 1) * self.total]
            values = accumulate(array("I", bytes(column)), lambda last, diff: (last + diff) & 0xFFFFFFFF)
            frames[word::words] = array("I", values)
        self._frames = memoryview(frames).cast("B")
        self._size = words * 4

    def raw(self, index: int) -> memoryview:
        """Frame bytes"""
        return self._frames[index * self._size:(index + 1) * self._size]

    def frame(self, index: int) -> AMS2SharedMemory:
        """Frame data copy"""
        return AMS2SharedMemory.from_buffer_copy(self.raw(index))

    def index_at(self, seconds: float) -> int:
        """Index of the latest frame at given time"""
        return max(bisect_right(self.times, seconds + 1e-9) - 1, 0)


class SimEvent:
    """Replaces threading.Event of an update loop, waits in simulated time"""

    def __init__(self, replay: Replay):
        self._replay = replay
        self._flag = False
        self._resume = threading.Semaphore(0)
        self._parked = threading.Semaphore(0)
        self._thread = None
        self.due = 0.0

    def wait(self, timeout: float) -> bool:
        """Called by update loop"""
        if not self._flag:
            self._thread = threading.current_thread()
            self.due = self._replay.now + timeout
            self._parked.release()
            self._resume.acquire()
        return self._flag

    def set(self):
        self._flag = True
        self._resume.release()

    def clear(self):
        self._flag = False

    def join_until_parked(self):
        """Called by replay, wait for update loop to finish its turn"""
        if not self._parked.acquire(timeout=MAX_WAIT):
            alive = self._thread is not None and self._thread.is_alive()
            raise RuntimeError(f"update loop {'is stuck' if alive else 'crashed'}: {self._thread}")

    def run_turn(self):
        """Called by replay, run update loop once"""
        self._resume.release()
        while not self._parked.acquire(timeout=0.5):
            if not self._thread.is_alive():
                raise RuntimeError(f"update loop crashed: {self._thread}")


def set_global(monkeypatch, name: str, value) -> None:
    """Set package global, and its references in all modules that already imported it"""
    monkeypatch.setattr(tinypedal, name, value, raising=False)
    for module_name, module in list(sys.modules.items()):
        if module_name.startswith("tinypedal.") and name in vars(module):
            monkeypatch.setattr(module, name, value)


def init_globals(monkeypatch, folder: Path) -> None:
    """Set package globals as tinypedal.start(), with all user files in given folder"""
    from tinypedal.configuration import Configuration
    from tinypedal.setting.default_global import GLOBAL_DEFAULT

    folder = f"{folder.as_posix()}/"
    user_path = {key: f"{folder}{key}/" for key in GLOBAL_DEFAULT["user_path"]}
    with open(f"{folder}config.json", "w", encoding="utf-8") as file:
        json.dump({"user_path": user_path}, file)

    cfg = Configuration()
    cfg.path.config = folder
    cfg.load_global()
    assert os.path.normpath(cfg.path.delta_best) == os.path.normpath(user_path["delta_best_path"])
    cfg.set_next_to_load("default.json")
    cfg.load_user()
    cfg.selected_api = API.NAME_AMS2
    set_global(monkeypatch, "cfg", cfg)

    from tinypedal.state import ApplicationSignal, OverlaySignal, RealtimeState
    state = RealtimeState()
    state.singleton = True
    set_global(monkeypatch, "realtime_state", state)
    set_global(monkeypatch, "overlay_signal", OverlaySignal())
    set_global(monkeypatch, "app_signal", ApplicationSignal())

    from tinypedal.api_control import APIControl
    set_global(monkeypatch, "api", APIControl())
    from tinypedal.module_info import ModuleInfo
    set_global(monkeypatch, "minfo", ModuleInfo())


class Replay:
    """Replay recorded session

    Args:
        monkeypatch: undone after closing the replay.
        folder: folder for user files.
        modules: names of the data modules to run.
    """

    def __init__(self, monkeypatch, session: RecordedSession, folder: Path, modules: tuple[str, ...] = ()):
        self.now = 0.0
        self.session = session
        self._frame_index = -1
        self._events: list[SimEvent] = []

        # Own shared memory, never the one of a running game
        monkeypatch.setattr(AMS2Constants, "MM_FILE_NAME", f"tinypedal-test-{os.getpid()}")
        monkeypatch.setattr(ams2_sharedmemory, "monotonic", lambda: self.now)
        self._memory = ams2_sharedmemory.platform_mmap(
            AMS2Constants.MM_FILE_NAME, ams2_sharedmemory.MMAP_SIZE)
        self._publish(0)

        init_globals(monkeypatch, folder)
        self.api = tinypedal.api
        self.minfo = tinypedal.minfo
        self.state = tinypedal.realtime_state
        self.cfg = tinypedal.cfg

        # Same start order as the app
        self.api.connect()
        self.info = self.api._api._shmmapi
        self.info._sync._event = self._add_event()
        self.api.start()
        self._events[-1].join_until_parked()

        from tinypedal import module
        set_global(monkeypatch, "api", self.api)  # modules imported just now
        self._modules = []
        for name in modules:
            data_module = getattr(module, name).Realtime(self.cfg, name)
            self._modules.append(data_module)

        from tinypedal.overlay_control import OverlayControl
        self.control = OverlayControl()
        self.control._event = self._add_event()
        self.control.enable()
        self._events[-1].join_until_parked()
        for data_module in self._modules:
            data_module._event = self._add_event()
            data_module.start()
            self._events[-1].join_until_parked()

    @property
    def data(self) -> AMS2SharedMemory:
        """Data as seen by API"""
        return self.info.ams2Data

    def _add_event(self) -> SimEvent:
        event = SimEvent(self)
        self._events.append(event)
        return event

    def _publish(self, index: int) -> None:
        """Write frame to shared memory"""
        if self._frame_index != index:
            self._frame_index = index
            self._memory[:] = self.session.raw(index)

    def run(self, until: float | None = None):
        """Run replay until given recording time, yield time after each step"""
        times = self.session.times
        end = times[-1] if until is None else until
        while self.now < end:
            index = self.session.index_at(self.now)
            step_end = min(self.now + TICK, end)
            if index + 1 < len(times):
                step_end = min(step_end, times[index + 1])
            self.now = step_end
            self._publish(self.session.index_at(self.now))
            for event in self._events:
                if event.due <= self.now + 1e-9:
                    event.run_turn()
            yield self.now

    def hold(self, seconds: float):
        """Keep last frame for more time"""
        end = self.now + seconds
        while self.now < end:
            self.now += TICK
            for event in self._events:
                if event.due <= self.now + 1e-9:
                    event.run_turn()
            yield self.now

    def close(self) -> None:
        """Stop all threads"""
        for data_module in self._modules:
            data_module.stop()
        self.control._event.set()
        for event in self._events[1:]:
            event._thread.join(MAX_WAIT)
        self.api.stop()
        self._memory.close()
        while self.cfg.is_saving:  # saves in its own thread
            time.sleep(0.01)
