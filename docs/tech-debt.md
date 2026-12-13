# Technical debt ledger

Measured 2026-12-13 at `8b7f6a2`. Ranked by saving per change × how often it is
hit ÷ effort. Remove an entry when it is cleared.

## Zero tolerance

| Rule | Count | Entry |
| --- | --- | --- |
| Unrequested comments | 111 in 23 files (`code-comments` baseline) | TD-6 |
| Skipped tests | 1 skip site | TD-7 |
| Flaky tests | 0 confirmed; no repeat-run hunt was made | none |
| Dead code | 1 function | TD-8 |

## Ranked findings

### TD-1: CI on main is red and the production image does not build

- Evidence: `gh run list --workflow tests.yml --branch main -L 10` → the last 3 runs (2026-12-07 to 12-13) fail in `container-smoke`; `gh run view 49120246011 --log-failed` → `unable to select packages: ffmpeg-8.1.4-r0 breaks: world[ffmpeg=8.1.3-r0]`; `Dockerfile:4`
- Status: pin moved to 8.1.4-r0 in `39626a4`; the local arm64 build, both smoke commands and `tests/test_radio_hls.py` in the image passed. Left open because `container-smoke` (amd64, in CI) has not run. The owner keeps the exact pin, so this will recur.
- Cause: an exact Alpine package pin. The package index offers 8.1.4-r0 and no longer satisfies 8.1.3-r0. The pin was already moved once, in `2742542`.
- Fix: move the pin to `ffmpeg=8.1.4-r0` and correct `docs/ici-radio.md:31`, which still says 8.1.2-r0. Whether to keep an exact pin at all is the owner's decision; keeping it means this recurs.
- Owned files: `Dockerfile`, `docs/ici-radio.md`
- Done when: the `container-smoke` job passes, and verify passes
- Risk: a new FFmpeg build reaches the HLS radio adapter, whose real-pipe test never runs (TD-7). The release workflow builds the same `Dockerfile`, so releases are likely blocked too (not tried).

### TD-5: The most-edited file holds about 2,000 lines of inline script

- Evidence: regex count of `<script>` blocks in `app/templates/index.html` → 6 blocks, 1,972 lines, 86,102 bytes (file: 130,397 bytes); `git log --since='60 days ago' --name-only` → 13 commits, the most of any file
- Cause: page behavior lives in the template, so reading or editing it loads markup and script together, and writers collide.
- Fix: move one cohesive script block at a time into `app/static/`.
- Owned files: `app/templates/index.html`, new files under `app/static/`, `tests/test_playback_ui.py`, `app/static/sw.js`
- Done when: the same count shows each moved block gone from the template, and verify passes
- Risk: `tests/test_playback_ui.py` extracts the last inline `<script>` by regex; script order and service worker caching can change behavior.

## Zero-tolerance entries

### TD-6: 111 unrequested comments remain

- Evidence: `python3 scripts/harness/ratchet.py` with `.agents/ratchets/code-comments.json` → 111 in 23 files (was 235 in 45)
- Blocked by surviving mutants (measured at `2446b10`; editing the file fails the gate): `app/main.py` 8, `app/core/relay_playback.py` 12, `control.py` 8, `api/favorites.py` 7, `discovery.py` 6, `http_client.py` 5, `music_libraries.py` 5, `collections.py` 4, `radio_relay.py` 4, `station_drafts.py` 4, `library.py` 3, `radio_stream.py` 3, `radio_upstream.py` 3, `direct_radio.py` 2, `speaker_cache.py` 2
- Blocked by no JavaScript mutation tool: `app/static/{music,presets,stations,sw}.js`, 12 comments
- Blocked otherwise: `app/core/radio_hls.py` 1 (the `py-except-pass` ratchet counts the handler without it; needs a code change), `tests/test_radio_hls.py` 1 (inside the test TD-7 holds)
- Not checked: `.github/scripts/docker_release.py` 1, `scripts/container_dev.py` 3
- Not counted by the ratchet at all: comments in `app/templates/index.html`, CSS, YAML, and trailing JavaScript comments
- Fix: kill a file's survivors, then delete its comments; move any quirk into a test name
- Done when: the baseline is empty after `ratchet.py --tighten`, and verify passes

### TD-7: one conditional skip remains

- Evidence: `tests/test_radio_hls.py` skips its real-pipe FFmpeg test off Linux or without FFmpeg; macOS → `1 skipped`
- Status: the three Node skips are now failures, and the `pytest` CI job installs Node 22 and FFmpeg. The unchanged test passed in an Ubuntu 24.04 arm64 container with FFmpeg 6.1.1. CI itself has not run.
- Cause: macOS rejects the child's `RLIMIT_AS`, so the real transcoder cannot start there.
- Fix (awaiting the owner): remove the skip, and on macOS only, start the child with a shim that ignores `RLIMIT_AS`. Trialled in a throwaway clone: the file passed with 0 skipped.
- Done when: the `skipped-tests` baseline is empty and CI reports 0 skipped

### TD-8: three off tests still exercise a function the app never calls

- Evidence: `git grep -nw begin_radio_off -- app` → only the definition in `app/core/playback.py`; 3 call sites in `tests/test_radio_relay.py`
- Status: `begin_nonradio_schedule_off`, `auto_on_job` and `auto_off_job` are deleted and their tests moved.
- Cause: on the live path a scheduled OFF sends POWER after Stop, and does not compare the station. These tests expect no power toggle, and no OFF for a different station.
- Fix (awaiting the owner): decide both behaviors, update the tests, delete the function
- Done when: `git grep -nwE "begin_radio_off|begin_nonradio_schedule_off|auto_on_job|auto_off_job" -- app tests` → 0, and verify passes

## Not measured

- Retries: only 3 local sessions for this project (8 failed tool calls, none a repeat test failure). Other hosts' transcripts were not read.
- Flakes: the suite was not run repeatedly. Scheduled CI runs failed on 2026-11-09 and 11-16; their logs were not read.
- Output noise and startup context: a passing pytest run prints about 2 KB; other checks were not sized.
- Dead code: only Python functions and classes in `app/`, named JS functions, CSS classes and some files were searched. No unused-code tool was run.
- Surviving mutants in `app/api/collections.py`, `music_libraries.py` and `station_drafts.py` (measured at `2446b10`); they hold no counted comments.
- The gate samples 40 mutants per file, so most mutants in large files have never run.
