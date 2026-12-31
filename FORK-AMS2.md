# Unofficial TinyPedal fork: Automobilista 2

**This is an unofficial, personal fork** of [TinyPedal/TinyPedal](https://github.com/TinyPedal/TinyPedal).
It is not made, endorsed or supported by the TinyPedal developers, so please do not take problems with it to them.

I made it to get Automobilista 2 support and a few features I want on my own rig. The fork's
changes were **written with AI (Claude, by Anthropic)** at my direction, and tested by me on my own
setup only. It is shared as-is, in case it is useful to someone else.

## License

TinyPedal is licensed under the GNU GPL version 3 or later, and so is this fork: see [LICENSE.txt](./LICENSE.txt).
The TinyPedal icon and the files in `images` stay under CC BY-SA 4.0, and third-party notices are in
`docs/licenses`. As GPLv3 section 5 asks, this file records what the fork modified; the changes date from 2026
and every change is in this repository's git history, on top of the upstream release tags it merges.

## What the fork changes

The fork adds:

- **Automobilista 2 API** (`tinypedal/adapter/ams2_*.py`): reads AMS2's built-in shared memory. In game,
  set `Options -> System -> Shared Memory` to `Project CARS 2`, then pick `API -> Automobilista 2`.
- **Watchlist widget** (`tinypedal/widget/watchlist.py`): a Relative widget that only shows the drivers
  named in its `watched_driver_names` option (friends or other notable drivers) plus the player (`show_player`),
  with every Relative option. It has one row per watched name plus the player, filled in track order with
  empty rows last, so `additional_players_front/behind` do not apply. It hides itself while none of the
  watched drivers are in the session (`enable_auto_hide_without_watched_driver`). It subclasses the Relative widget
  through small `row_count()` and `relative_list()` hooks in `relative.py`, and its defaults are copied from Relative's, so new upstream Relative options carry over.
- **AMS2 values from game files** (V1.7.1.0), which the game does not send:
  - `ams2_tyres.py`: optimal temperature and pressure of each compound, for colors of the Tyre temperature and
    Tyre pressure widgets. The carcass and inner layer widgets do not use it, as it is for the tread. Special oval
    tyres are not in the table.
  - `ams2_cars.py`: optimal brake temperature for colors of the Brake temperature widget, oil and water limits for
    the Engine temperature widget, steering wheel range, wheelbase and wheel track. The steering range has not
    been compared with the wheel shown in game.
  - `ams2_tracks.py`: pit speed limit, pit entry and exit. TinyPedal guesses the speed limit from driving, which was
    often far too low in AMS2. A few layouts without usable values are still recorded as before.
  - `ams2_track_maps.py`: track map of every layout (middle of the road), so that there is a map from the first lap
    (`enable_track_map_from_game_files`). Recorded maps are not changed, and are used if they have corner numbers.

  Each color option can be turned off, and a heatmap or overheat threshold that you changed is used instead. After a
  game update, make the tables again from the ams2-engineer databases with
  `python tests/data/make_ams2_tables.py <cars.json> <tracks.json.zst>`.
- **Auto hide for window capture** (`tinypedal/widget/_base.py`): auto hide (the overlay visibility
  hotkey, and a widget's own `set_widget_hidden()`) leaves widget windows shown but draws nothing, instead of hiding them. OpenKneeboard and other
  window capture tools keep showing the last frame of a hidden window. With translucent background
  turned off, widgets are hidden as before.
- **Build fix**: `Qt5Qml.dll` is bundled by `build_win.py`, without it the py2exe build fails at startup.

See the README and `docs/customization.md` for what the AMS2 API supports and what the game does not provide.

## Releases

`.github/workflows/upstream-sync.yml` checks upstream every 6 hours. When upstream publishes a new release
it merges the release tag into `main`, runs the fork's tests, builds the exe with py2exe (Python 3.10,
PySide2 5.15), checks that the exe starts, and publishes a release here tagged `ams2-<version>-<run>` with
`TinyPedal-ams2-<version>.zip` attached. Merged upstream tags are marked `upstream-merged/<tag>`.
A merge conflict or a failed build opens an issue and leaves `main` untouched. Every push to `main` (except
Markdown only changes) and every manual run of the workflow also builds `main` and publishes a release.

Before building, `.github/scripts/check_upstream_licence.py` checks whether the upstream release changes
licence terms: `LICENSE.txt`, `images/CC-BY-SA-4.0.txt`, `docs/licenses/`, the README `License` section
(ignoring copyright years), licence lines in Python file headers, and licence files of moved `thirdparty`
submodules. It only looks at what upstream changed, not at the fork's own edits. If anything changed, the
release is not merged, built or released, and an issue shows the changes. Upstream adds a library licence
a few times a year, which also stops the sync for review. To accept a release after reviewing it, merge it
by hand, push, and tag the merge `upstream-merged/<tag>`.

## Install

SimRig Manager installs and updates it (`tinypedalFork` block, `Update-TinyPedalFork.ps1` pre-launch) into
`%LOCALAPPDATA%\Programs\TinyPedal-ams2`. That folder is **deleted and replaced on every update**, so keep
user data elsewhere: in TinyPedal's `config.json` (`%APPDATA%\TinyPedal`), point every `user_path` entry at
a folder outside the install folder, e.g. `Documents\TinyPedal\settings\`.

## Build locally

```
uv venv --python 3.10 .venv
uv pip install --python .venv PySide2==5.15.2.1 psutil==6.1.1 py2exe==0.14.2.0
git submodule update --init
.venv/Scripts/python build_win.py -c
```

The build lands in `dist\TinyPedal` and `-c` wipes that folder first, so do not run TinyPedal from it.

## Tests

```
uv pip install --python .venv pytest
.venv/Scripts/python -m pytest tests/test_ams2_connector.py tests/test_ams2_replay.py tests/test_watchlist.py tests/test_widget_auto_hide.py
```

`test_ams2_connector.py` covers the AMS2 data structure, unit conversions, session reset detection, and the
pit stop, grid and lap validity tracking that TinyPedal does itself, and the impact direction and damage
location it estimates. With AMS2 installed in the default Steam
folder it also checks every field against the game's own `Support/SharedMemory/.../SharedMemory.h` (set
`AMS2_SHARED_MEMORY_H` to use another path), otherwise that test is skipped.

`test_ams2_replay.py` plays a recorded qualifying and race (`tests/data/ams2_istanbul.ams2ses`) through the
real API, all data modules and all widgets in simulated time, and compares laps, sectors, delta, fuel,
stats, saved files and more with what the game showed. The recording has no pit stop, safety car period,
rain, or race with a fixed number of laps, and damage was turned off. `tests/data/make_ams2_session.py` makes such a file from
an ams2-engineer `.ams2rec` recording, with driver names replaced; set `AMS2_SESSION_FILE` to test with
another conversion of the same recording, such as one with more frames.

`test_watchlist.py` covers the
Watchlist name matching and row selection. `test_widget_auto_hide.py` covers the blanked auto hide.
