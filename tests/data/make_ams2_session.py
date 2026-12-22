"""
Make a small AMS2 test session (.ams2ses) from an ams2rec recording (.ams2rec)

Run by hand, only needed to make new test data. Needs Python 3.14 (zstd) and numpy, from repo root:
    python tests/data/make_ams2_session.py <recording.ams2rec> <output.ams2ses>

The recording holds every graphics frame, which is far too large for this repo. The test session keeps:
    - frames at a low rate over the whole recording
    - every frame around each change of game, session, race, pit, lap, sector or validity state,
      and around each opponent collision
Floats are cut to 15 mantissa bits (relative error below 0.004 %) so that they compress well, and
drivers are renamed, as names of real people do not belong in a public repo. Nothing else is changed.

File layout, all in one xz stream (read by tests/ams2_replay.py):
    u32 frame count, u32 words per frame, f64 time (seconds) of each frame, then for each word of
    the struct, its difference from the previous frame, as 4 byte planes of one byte per frame.
"""

import argparse
import ctypes
import io
import lzma
import struct
import sys
from compression import zstd  # Python 3.14
from pathlib import Path

import numpy as np

# Direct import, the tinypedal package needs PySide2 (no Python 3.14 version)
sys.path.append(str(Path(__file__).parents[2] / "tinypedal" / "adapter"))
from ams2_data import AMS2ParticipantInfo, AMS2SharedMemory  # noqa: E402

SIZE = ctypes.sizeof(AMS2SharedMemory)
WORDS = SIZE // 4
MANTISSA_BITS = 15
NAME = AMS2ParticipantInfo.mName
STATE_FIELDS = (
    "mGameState", "mSessionState", "mRaceState", "mPitMode", "mLapInvalidated",
    "mLastOpponentCollisionMagnitude",
)


def read_recording(path: str):
    """Yield (seconds, frame bytes) of an ams2rec format 2 recording"""
    with open(path, "rb") as file:
        header = file.read(40)
        version, _, _, size = struct.unpack_from("<HHII", header, 8)
        if header[:8] != b"AMS2REC\0" or version != 2 or size != SIZE:
            raise ValueError("not a supported ams2rec recording")
        stream = io.BufferedReader(zstd.ZstdFile(file), 1 << 20)
        words = np.zeros(WORDS, "<u4")
        while stream.read(1) == b"\x01":
            nanoseconds, _ = struct.unpack("<QI", stream.read(12))
            planes = np.frombuffer(stream.read(SIZE), "u1").reshape(4, WORDS)
            words += planes.T.copy().view("<u4").reshape(WORDS)
            yield nanoseconds / 1e9, words.tobytes()


def float_words(struct_type, base: int = 0):
    """Yield word index of every float in struct"""
    for name, field_type in struct_type._fields_:
        offset = base + getattr(struct_type, name).offset
        count = 1
        while hasattr(field_type, "_length_"):
            count *= field_type._length_
            field_type = field_type._type_
        for index in range(count):
            position = offset + index * ctypes.sizeof(field_type)
            if field_type is ctypes.c_float:
                yield position // 4
            elif hasattr(field_type, "_fields_"):
                yield from float_words(field_type, position)


def state_of(data: AMS2SharedMemory) -> tuple:
    """State that needs every frame around its changes"""
    player = data.mParticipantInfo[max(data.mViewedParticipantIndex, 0)]
    return (
        *(getattr(data, name) for name in STATE_FIELDS),
        player.mLapsCompleted,
        player.mCurrentSector,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("recording")
    parser.add_argument("output")
    parser.add_argument("--rate", type=float, default=2, help="frames per second away from events")
    parser.add_argument("--window", type=float, default=0.05, help="seconds of full rate around events")
    args = parser.parse_args()

    # First pass, select frames
    times, events, last_state = [], [], None
    for seconds, frame in read_recording(args.recording):
        state = state_of(AMS2SharedMemory.from_buffer_copy(frame))
        if state != last_state:
            events.append(seconds)
            last_state = state
        times.append(seconds)
    all_times = np.array(times)
    selected = np.zeros(len(times), bool)
    selected[-1] = True
    next_time = 0.0
    for index, seconds in enumerate(times):
        if seconds >= next_time:
            selected[index] = True
            next_time = seconds + 1 / args.rate - 0.005
    for seconds in events:
        selected |= abs(all_times - seconds) <= args.window
        index = times.index(seconds)
        selected[max(index - 2, 0):index + 3] = True

    # Second pass, collect
    frames = np.empty((selected.sum(), WORDS), "<u4")
    row = 0
    for keep, (_, frame) in zip(selected, read_recording(args.recording)):
        if keep:
            data = AMS2SharedMemory.from_buffer_copy(frame)
            for index in range(data.mNumParticipants):
                info = data.mParticipantInfo[index]
                if data.mCarClassNames[index].value == b"SafetyCar":
                    name = info.mName
                elif index == data.mViewedParticipantIndex:
                    name = b"Player"
                else:  # keep non-ASCII letters covered
                    name = f"Dr\u00edver {index:02}".encode()
                ctypes.memset(ctypes.addressof(info) + NAME.offset, 0, NAME.size)
                info.mName = name
            frames[row] = np.frombuffer(data, "<u4")
            row += 1
    floats = np.array(sorted(set(float_words(AMS2SharedMemory))))
    frames[:, floats] &= np.uint32(0xFFFFFFFF << (23 - MANTISSA_BITS) & 0xFFFFFFFF)

    delta = frames.copy()
    delta[1:] -= frames[:-1]
    planes = delta.view("u1").reshape(len(frames), WORDS, 4).transpose(1, 2, 0)
    output = struct.pack("<II", len(frames), WORDS) + all_times[selected].tobytes() + planes.tobytes()
    Path(args.output).write_bytes(lzma.compress(output, preset=9 | lzma.PRESET_EXTREME))
    print(f"{len(frames)} of {len(times)} frames, {Path(args.output).stat().st_size / 1e6:.2f} MB")


if __name__ == "__main__":
    main()
