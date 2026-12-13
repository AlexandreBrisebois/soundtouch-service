# Technical debt ledger

Measured 2026-12-13 at `8b7f6a2`. Ranked by saving per change × how often it is
hit ÷ effort. Remove an entry when it is cleared.

## Zero tolerance

| Rule | Count | Entry |
| --- | --- | --- |
| Unrequested comments | 11 in 3 files (`code-comments` baseline) | TD-6 |
| Skipped tests | 0 | none |
| Flaky tests | 0 confirmed; no repeat-run hunt was made | none |
| Dead code | 0 confirmed | none |

## Ranked findings

### TD-5: The most-edited file holds about 1,900 lines of inline script

- Evidence: regex count of `<script>` blocks in `app/templates/index.html` → 2 inline blocks, 1,904 lines (13 and 1,891); file 125,177 bytes. The theme code moved to `app/static/theme.js` (was 1,972 inline lines, 130,397 bytes)
- Cause: page behavior lives in the template, so reading or editing it loads markup and script together, and writers collide.
- Fix: move one cohesive section at a time into `app/static/`, each with tests that kill all its Stryker mutants. The 13-line splash fallback stays inline on purpose: it must run even when a script file fails to load.
- Owned files: `app/templates/index.html`, new files under `app/static/`, `tests/`, `stryker.config.json`
- Done when: the only inline block left is the splash fallback, and verify passes
- Risk: `tests/test_playback_ui.py` extracts the last inline `<script>` by regex; script order and service worker caching can change behavior. Tests that run page code in a Node `vm` context must pass `process` in, or Stryker cannot switch mutants on.

## Zero-tolerance entries

### TD-6: 11 comments remain in three large JavaScript files

- Evidence: `python3 scripts/harness/ratchet.py` with `.agents/ratchets/code-comments.json` → 11 in 3 files (was 109 in 22)
- Blocked by surviving JavaScript mutants (Stryker runs every mutant): `music.js` 1 comment, 1,372 of 1,903 survive; `stations.js` 7 comments, 852 of 1,620; `presets.js` 3 comments, 503 of 780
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
