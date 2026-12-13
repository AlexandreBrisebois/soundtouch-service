# Technical debt ledger

Measured 2026-12-13 at `8b7f6a2`. Ranked by saving per change × how often it is
hit ÷ effort. Remove an entry when it is cleared.

## Zero tolerance

| Rule | Count | Entry |
| --- | --- | --- |
| Unrequested comments | 235 in 45 files (`code-comments` baseline) | TD-6 |
| Skipped tests | 4 skip sites in 4 files; 1 test runs nowhere | TD-7 |
| Flaky tests | 0 confirmed; no repeat-run hunt was made | none |
| Dead code | 9 functions, 3 CSS classes, 1 script | TD-8, TD-9, TD-10 |

## Ranked findings

### TD-1: CI on main is red and the production image does not build

- Evidence: `gh run list --workflow tests.yml --branch main -L 10` → the last 3 runs (2026-12-07 to 12-13) fail in `container-smoke`; `gh run view 49120246011 --log-failed` → `unable to select packages: ffmpeg-8.1.4-r0 breaks: world[ffmpeg=8.1.3-r0]`; `Dockerfile:4`
- Cause: an exact Alpine package pin. The package index offers 8.1.4-r0 and no longer satisfies 8.1.3-r0. The pin was already moved once, in `2742542`.
- Fix: move the pin to `ffmpeg=8.1.4-r0` and correct `docs/ici-radio.md:31`, which still says 8.1.2-r0. Whether to keep an exact pin at all is the owner's decision; keeping it means this recurs.
- Owned files: `Dockerfile`, `docs/ici-radio.md`
- Done when: the `container-smoke` job passes, and verify passes
- Risk: a new FFmpeg build reaches the HLS radio adapter, whose real-pipe test never runs (TD-7). The release workflow builds the same `Dockerfile`, so releases are likely blocked too (not tried).

### TD-2: The mutation gate is blocked unless the virtualenv is activated

- Evidence: `python3 scripts/harness/mutate.py app/core/status.py` → `blocked: its direct tests fail (or time out) before mutation`, exit 1; the same command with `PATH=.venv/bin:$PATH` runs 40 mutants. `python3 -c "import pytest"` → `ModuleNotFoundError`
- Cause: `.agents/mutation.json` runs `python3 -m pytest`, while every other check finds `.venv/bin` itself. The message does not name the fix.
- Fix: set `python.test` to `python3 scripts/harness/tool.py pytest -x -q {tests}`.
- Owned files: `.agents/mutation.json`
- Done when: the first command above, with no activated virtualenv, reports a mutant count, and verify passes
- Risk: low; `tool.py` falls back to `PATH` where there is no `.venv`.

### TD-3: The mutation gate fails on unedited hotspot files

- Evidence: `PATH=.venv/bin:$PATH python3 scripts/harness/mutate.py <file>` on a clean copy → surviving mutants: `app/api/routes.py` 7, `app/core/favorites.py` 6, `app/scheduler/jobs.py` 5, `app/core/status.py` 2, `app/core/playback.py` 1; all exit 1, 45–81 s each (the full pytest suite takes 5.5 s)
- Cause: existing behavior that the direct tests do not assert, with `fail_on_survivors: true`. An agent that edits one of these files inherits failures it did not cause.
- Fix: one file at a time, delete the code a survivor shows to be unused (see TD-8) or add an assertion at the public seam. Do not turn the gate off.
- Owned files: the source file and its direct tests; one writer per file
- Done when: the command above → exit 0 for that file, and verify passes
- Risk: the gate samples 40 mutants, so an edit can change which ones run and reveal more.

### TD-4: The type gate checks 22 of 33 app files

- Evidence: `.venv/bin/mypy` → `no issues found in 22 source files`; `.venv/bin/mypy --no-incremental app` → `no issues found in 33 source files`; `pyproject.toml` `[tool.mypy] files`
- Cause: a hand-kept file list; new modules are unchecked until someone adds them.
- Fix: `files = ["app"]`, deleting the list.
- Owned files: `pyproject.toml`
- Done when: `.venv/bin/mypy` → 33 source files, no issues, and verify passes
- Risk: low; all files pass today.

### TD-5: The most-edited file holds about 2,000 lines of inline script

- Evidence: regex count of `<script>` blocks in `app/templates/index.html` → 6 blocks, 1,972 lines, 86,102 bytes (file: 130,397 bytes); `git log --since='60 days ago' --name-only` → 13 commits, the most of any file
- Cause: page behavior lives in the template, so reading or editing it loads markup and script together, and writers collide.
- Fix: move one cohesive script block at a time into `app/static/`.
- Owned files: `app/templates/index.html`, new files under `app/static/`, `tests/test_playback_ui.py`, `app/static/sw.js`
- Done when: the same count shows each moved block gone from the template, and verify passes
- Risk: `tests/test_playback_ui.py` extracts the last inline `<script>` by regex; script order and service worker caching can change behavior.

## Zero-tolerance entries

### TD-6: 235 unrequested comments

- Evidence: `python3 scripts/harness/ratchet.py` with `.agents/ratchets/code-comments.json` → 235 in 45 files
- Cause: written before the rule.
- Fix: delete, one owned file or folder at a time; rename where a comment carried intent.
- Owned files: those listed in the baseline
- Done when: the baseline is empty after `ratchet.py --tighten`, and verify passes
- Risk: a comment may record a speaker quirk; move that into a test name. Editing a TD-3 file triggers its mutation failures.

### TD-7: 4 conditional skips, one test that never runs

- Evidence: `git grep -nE "pytest\.(skip|mark\.skip)" -- tests` → `test_playback_ui.py`, `test_presets_ui.py`, `test_stations_ui.py` (no Node), `test_radio_hls.py:166` (not Linux, or no FFmpeg); CI run of 2026-11-30 → `1037 passed, 1 skipped`, the same count as on macOS
- Cause: tests depend on tools that no gate guarantees. By the matching counts (inferred, not read from a test report), the FFmpeg test runs neither in CI nor on macOS.
- Fix: install FFmpeg in the `pytest` CI job, set up Node there explicitly, and remove the skips so a missing tool fails; run the FFmpeg test where Linux is available, or delete it.
- Owned files: the four test files, `.github/workflows/tests.yml`
- Done when: the `skipped-tests` baseline is empty and CI reports 0 skipped
- Risk: macOS runs need another way to run the Linux-only test. Deleting it leaves real-pipe transcoding and session cancel isolation uncovered.

### TD-8: Off and schedule tests exercise functions the app never calls

- Evidence: `git grep -nw <name> -- app` → only the definition for `begin_radio_off`, `begin_nonradio_schedule_off` (`app/core/playback.py:383,420`), `auto_on_job`, `auto_off_job` (`app/scheduler/jobs.py:620,631`); `git grep -c begin_radio_off -- tests` → 21 matches in 5 files. The app calls `begin_schedule_off` (`jobs.py:701`).
- Cause: replaced entry points were kept, and their tests still pass against them.
- Fix: move each test to the path the app uses, then delete the four functions. Treat a test that then fails as a possible real defect and report it.
- Owned files: `app/core/playback.py`, `app/scheduler/jobs.py`, `tests/test_playback_operations.py`, `tests/test_radio_recovery.py`, `tests/test_radio_relay.py`, `tests/test_scheduled_relay_shutdown.py`, `tests/test_volume_convergence.py`, `tests/test_scheduler_jobs.py`, `tests/test_routes_validation.py`
- Done when: `git grep -nwE "begin_radio_off|begin_nonradio_schedule_off|auto_on_job|auto_off_job"` → 0, and verify passes
- Risk: high value and high care. The guard at `tests/test_routes_validation.py:328` patches `auto_on_job`, so it cannot fail today.

### TD-9: Other unused code

- Evidence: `git grep -nw <name> -- app` → only the definition for `add_zone_slave`, `remove_zone_slave` (`app/core/zones.py:55,68`), `_normalize_status` (`jobs.py:205`), `supports_exact_url` (`radio_hls.py:356`), `parse_now_playing_xml` (`status.py:117`); classes `divider`, `form-label-optional`, `room-control-label` appear only in `app/static/styles.css`
- Cause: leftovers.
- Fix: delete them. `supports_exact_url` and `parse_now_playing_xml` have tests: repoint the parser tests at the function the app uses, and state any behavior left uncovered.
- Owned files: the five source files, `tests/test_radio_hls.py`, `tests/test_status_parsing.py`
- Done when: the same searches → 0, and verify passes
- Risk: low to medium. `zones.py` has no direct test, so editing it fails the mutation gate until one is added.

### TD-10: A manual speaker script is cited as a contract test

- Evidence: `.venv/bin/pytest --collect-only -q tests/test_api.py` → no tests collected; `openspec/specs/device-discovery-and-status/spec.md` lists it under "Contract tests"
- Cause: a script for a live speaker was named like a test. Run directly, it changes volume, plays a preset, powers the speaker off and edits schedules.
- Fix: delete it and remove the citation.
- Owned files: `tests/test_api.py`, `openspec/specs/device-discovery-and-status/spec.md`
- Done when: `git grep -n "test_api\.py" -- tests openspec/specs` → 0, and verify passes
- Risk: the owner may use it by hand; ask first. No automated coverage is lost.

## Not measured

- Retries: only 3 local sessions for this project (8 failed tool calls, none a repeat test failure). Other hosts' transcripts were not read.
- Flakes: the suite was not run repeatedly. Scheduled CI runs failed on 2026-11-09 and 11-16; their logs were not read.
- Output noise and startup context: a passing pytest run prints about 2 KB; other checks were not sized.
- Dead code: only Python functions and classes in `app/`, named JS functions, CSS classes and some files were searched. No unused-code tool was run.
- `app/core/zones.py` has no direct test (lead).
