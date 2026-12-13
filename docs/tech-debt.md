# Technical debt ledger

Measured 2026-12-13 at `8b7f6a2`. Ranked by saving per change × how often it is
hit ÷ effort. Remove an entry when it is cleared.

## Zero tolerance

| Rule | Count | Entry |
| --- | --- | --- |
| Unrequested comments | 109 in 22 files (`code-comments` baseline) | TD-6 |
| Skipped tests | 0 | none |
| Flaky tests | 0 confirmed; no repeat-run hunt was made | none |
| Dead code | 0 confirmed | none |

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
- Blocker: each new file under `app/static/` must kill every Stryker mutant, which the current UI tests are far from doing (see TD-6)
- Risk: `tests/test_playback_ui.py` extracts the last inline `<script>` by regex; script order and service worker caching can change behavior.

## Zero-tolerance entries

### TD-6: 109 unrequested comments remain

- Evidence: `python3 scripts/harness/ratchet.py` with `.agents/ratchets/code-comments.json` → 109 in 22 files (was 235 in 45)
- Blocked by surviving mutants (measured at `2446b10`; editing the file fails the gate): `app/main.py` 8, `app/core/relay_playback.py` 12, `control.py` 8, `api/favorites.py` 7, `discovery.py` 6, `http_client.py` 5, `music_libraries.py` 5, `collections.py` 4, `radio_relay.py` 4, `station_drafts.py` 4, `library.py` 3, `radio_stream.py` 3, `radio_upstream.py` 3, `direct_radio.py` 2, `speaker_cache.py` 2
- Blocked by surviving JavaScript mutants: `app/static/{music,presets,stations,sw}.js`, 12 comments. Stryker runs every mutant: `presets.js` 481 of 780 survive, `sw.js` 11 of 11; the other two were not measured
- Blocked otherwise: `app/core/radio_hls.py` 1 (the `py-except-pass` ratchet counts the handler without it; needs a code change)
- Not checked: `.github/scripts/docker_release.py` 1, `scripts/container_dev.py` 3
- Not counted by the ratchet at all: comments in `app/templates/index.html`, CSS, YAML, and trailing JavaScript comments
- Fix: kill a file's survivors, then delete its comments; move any quirk into a test name
- Done when: the baseline is empty after `ratchet.py --tighten`, and verify passes

## Not measured

- Retries: only 3 local sessions for this project (8 failed tool calls, none a repeat test failure). Other hosts' transcripts were not read.
- Flakes: the suite was not run repeatedly. Scheduled CI runs failed on 2026-11-09 and 11-16; their logs were not read.
- Output noise and startup context: a passing pytest run prints about 2 KB; other checks were not sized.
- Dead code: only Python functions and classes in `app/`, named JS functions, CSS classes and some files were searched. No unused-code tool was run.
- Surviving mutants in `app/api/collections.py`, `music_libraries.py` and `station_drafts.py` (measured at `2446b10`); they hold no counted comments.
- The gate samples 40 mutants per file, so most mutants in large files have never run.
