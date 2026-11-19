# Investigation carried into Whisp / Wisp

Prepared 2026-11-06 UTC. Project checkout: `/Users/alex/Code/soundtouch-service` (repository/product spelling: Wisp). The delegated investigation's findings and source context are preserved below; this is a written handoff into the project, not a verbatim import of the earlier chat.

## User report and authorization

- Radio schedules start playback but do not fade up to target, fade down or turn off; the user reports this previously worked.
- MP3 schedules also fail to turn off. MP3 fade symptoms are not established.
- Desired behavior: follow configured fades and turn the speaker off, with intentional manual overrides preserved in the proposed design, subject to review.
- User selected: **begin fading at the configured end time; turn off afterward**.
- This task authorizes investigation and planning only. No app code changes, device actions, production tests, deployment, commit or push.

## Checkout and preserved work

Local HEAD: `27425424a82d47763d220bfc9e193f07602c11f1`. GitHub connector comparison of that commit to `main` returned `identical`, ahead/behind zero on this review. No fetch/pull/reset was performed.

Pre-existing tracked modifications: `app/static/stations.js`, `app/templates/index.html`, `docs/music-libraries.md`, `tests/test_music_ui.py`, `tests/test_playback_ui.py`, `tests/test_stations_ui.py`; untracked `openspec/changes/clean-up-music-navigation/`. All are unrelated to this regression and left intact. No relevant schedule-regression change already existed in the OpenSpec inventory or inspected docs.

Existing `clean-up-music-navigation/verification.md` records the November 2 local Home-only Settings cleanup, preserving speaker-level Settings and button/library access. It records no deployment/commit/push, 82 isolated UI tests passed historically, blocked visual browser validation and an OpenSpec CLI pin mismatch. Those tests were not rerun here.

The archived shared library change's `archive-notes.md` confirms canonical sync/archive and tasks 7.3–7.5 still pending (hardware lifecycle, real playback/scheduling/assignment/audibility, physical-phone review). The active relay recovery tasks 4.3–4.5 and radio qualification remain open. This plan neither reopens nor completes any of those tasks. The old `use-wisp-radio-playback` delta is documented as stale against canonical specs; do not apply it over newer requirements.

## Source and history observations

| Observation | Evidence | Meaning / limitation |
|---|---|---|
| An acknowledged shared volume write is checked once immediately; mismatch ends unknown | `app/core/playback.py:765–779` | Device lag could abort fades; no hardware latency evidence yet |
| A fresh value unequal to the last expected volume cancels a guard | `app/core/playback.py:744–762` | Lag and intentional change need careful separation |
| Native station OFF requires prior state playing or verified | `app/core/playback.py:142–176`; `finish` clears verified at `:83–89` | A fade failure after source start could prevent an otherwise appropriate end |
| Non-radio OFF begins against current audio | `app/core/playback.py:179–183`, `:913–971`; `jobs.py:507–522` | Current contract can stop manually replaced audio; new protection is a behavior change |
| Relay volume writes immediately guard the requested target | `app/core/relay_playback.py:21–27`; `app/core/direct_radio.py:89–99` | Actual/target divergence can be rejected as unstable |
| Relay scheduled OFF issues Stop and accepts inactive/stopped | `app/core/relay_playback.py:118–150` | This does not establish speaker power-off/Standby |
| Exact-minute ON/OFF dispatch, per-process deduplication | `app/scheduler/jobs.py:595–658` | A missed end minute can be lost, unrelated to fade readback |
| Reset discards operations and ownership | `app/core/playback.py:44–56`; `jobs.py:681–699` | Restart is a distinct shutdown reliability limitation |

GitHub connector fetched [commit 702e08c](https://github.com/AlexandreBrisebois/soundtouch-service/commit/702e08cc5bc97b39f4c7b31933202cbd655fb3c4), “fix: make per-speaker playback observable and cancelable.” Its added `_volume` code contains the one-write/one-read `volume_not_confirmed` refusal still present today. This confirms the historical code introduction, **not** that it caused this user's regression. Native ownership and relay Stop findings were verified against current local source. No bisect or hardware reproduction was performed.

## Test evidence reviewed, not executed

A read-only subagent independently inspected tests and canonical contracts. Shared fixture volume changes immediately (`tests/test_playback_operations.py:24–27`); relay fixture actual/target do likewise (`tests/test_direct_radio.py:69–72`). Main happy starts mostly use zero fade. The relay test named for OFF fade calls `run_off(op, 0)` (`tests/test_radio_relay.py:106–115`). Direct collection tests cover start and explicit Stop, not a complete scheduled ON/nonzero fades/OFF cycle (`tests/test_collection_schedules.py:195`, `:233`).

Existing manual takeover, command reservation, exact relay ownership, recovery and DST tests are useful and must remain. They do not prove delayed-feedback tolerance, native happy-path positive fade-down, schedule-to-device full lifecycles or hardware audibility. The proposed tasks contain that missing matrix.

## Confidence and next evidence

The immediate-readback, ownership coupling and Stop-versus-Standby paths are confirmed source facts. Their causal connection to reported failures is still hypothetical. Multiple mechanisms may coexist; do not describe the MP3 issue as a confirmed fade defect.

During a separately authorized implementation, use isolated fake-clock/fake-transport tests first. Before any later device qualification, obtain the deployed revision and privacy-safe occurrence trace: scheduled/actual times and timezone, source kind and radio mode, operation/occurrence IDs, acknowledgement classes, actual/target volume timeline, state/reason changes and final transport/Standby evidence. Avoid URLs, content-account values and tokens. Hardware logs and speaker control were not requested or collected by this task.
