# Tasks

Planning is complete; all implementation tasks below are intentionally unchecked. A separate user instruction is required before applying this change. `S` refers to the schedule delta and `P` to the playback delta in this change.

## 1. Confirm review choices and build delayed-feedback coverage

- [x] 1.1 Record review acceptance of the non-radio OFF policy (reversed 2026-12-13: the OFF time always applies), radio OFF release by manual override, off-only/Run Now behavior, captured edits, overnight/startup semantics and restart limitation in the design; retain the user's selected fade-at-OFF timing. Verify each policy maps to an S/P scenario before app changes.
- [ ] 1.2 Add fake-clock/read-sequence tests to `tests/test_playback_operations.py`, `tests/test_direct_radio.py` and `tests/test_radio_relay.py` for immediate, old-read-then-settle, old-actual/old-target → old-actual/new-target → settled, permanent mismatch, unavailable read and delayed Standby. Verify current code fails the delayed cases for the intended reason; prohibit HTTP/discovery/WebSockets through existing isolated fixtures.
- [ ] 1.3 Implement shared bounded convergence policy and observation adapters in playback/status/relay seams, with fresh baseline, one pending acknowledged write, five-second cap and operation-budget cap. Verify P convergence scenarios include zero gating, target/actual progression, no duplicate POSTs and no rollback; document budgets and observation limits in `docs/playback-reliability.md` alongside the change.
- [ ] 1.4 Add source/volume/transport takeover, reverse transition, explicit cancellation and supersession during every convergence phase, including before quiet zero. Verify no later reservation or cleanup write; preserve already-reserved command ordering and delayed-event reconciliation tests.

## 2. Protect occurrence ownership and independent ends

- [ ] 2.1 Introduce separate automatic occurrence authority and exact ON-to-OFF transfer, with captured device/source/revision/end data; verify P failed-fade end eligibility, two different schedules using the same station, same-source manual replacement, stale OFF, and skipped automatic ON preserving an older valid lease.
- [ ] 2.2 Apply ownership rules consistently to native radio, relay radio, preset/favorite NAS MP3 and direct collections; verify full positive-duration native OFF and scheduled collection OFF tests. Verify non-radio OFF fades and powers off manual audio, skipped and OFF-only routines, while another routine's owned audio and radio routines keep their protection.
- [ ] 2.3 Add manual API control/Cancel/Turn All Off and physical-evidence tests during playing, fade-up, pending volume and fade-down. Verify P explicit manual override revokes fades and future radio OFF, never a non-radio OFF; stale aliases, identity changes and a second speaker cannot bypass that rule.
- [ ] 2.4 Preserve valid collection track progression only when bound-collection membership is provable; verify realistic NAS/playlist identity fixtures and reject unrelated STORED_MUSIC with the same friendly label. Document unsupported identity evidence as a qualification limitation, without widening content matching.

## 3. End timing, missed events and lifecycle

- [ ] 3.1 Implement captured OFF as fade start and elapsed-time fade targets with stale-step coalescing; verify S 08:00/60s intends 08:01, zero durations/volumes, max duration, slow requests, and OFF during unfinished fade-up without an intervening increase.
- [ ] 3.2 Reconcile retained ends each scheduler pass and reserve one worker per generation; verify S missed end within and beyond fade window, worker unavailable then restored, rejection before submission versus uncertain execution, repeated wall minutes and no late ON. Update schedule timing documentation in the same task.
- [ ] 3.3 Pair overnight ends to selected start days and handle edits/rename/delete/pause using the captured end; verify S overnight Monday-to-Tuesday, selected weekdays, ON-only without an end, OFF-only radio refusal and non-radio shutdown, equal times suppressing ON, midnight, DST gaps/repeats and clock changes. Assert old configuration is not rewritten and no duplicate or silently extended end is created.
- [ ] 3.4 Keep restart authority invalidation and startup-minute policy explicit; verify shutdown during queued work, confirmation, fade-up/down, pending end and in-flight command, repeated shutdown and usable replacement worker. Verify S restart warning for radio, no resumed fades, and non-radio OFF after restart; document that an OFF missed during an outage is not replayed.

## 4. Verified power-off and visible outcomes

- [ ] 4.1 Implement single-attempt safe shutdown for owned native/preset/collection paths with bounded Standby readback. Verify P already-Standby no-toggle, delayed Standby, unknown state, source takeover before reservation, ambiguous POWER acknowledgement and failed fade with independently proven ownership. Assert no second POWER on repeated dispatch.
- [ ] 4.2 Add scheduled relay Stop-to-Standby phase with a narrow post-Stop shutdown lease and fresh known-awake proof. Verify P source-inactive is not completed, unsupported state refuses POWER, replacement/physical takeover wins, and intentional Stop/closure cannot trigger relay recovery. Retain listening-session Stop without POWER and document its separate contract.
- [ ] 4.3 Expose fade outcome separately from end dispatch/shutdown outcome, lateness, ownership release and startup loss through runtime/API and existing speaker UI; verify `tests/test_playback_ui.py`, `tests/test_routes_validation.py` and runtime tests show “fade starts” versus intended shutdown without claiming audible or exact-time success. Assert private source/account/URI/token data remains absent and saved schedule response stays compatible.

## 5. Integration and qualification evidence

- [ ] 5.1 Add an isolated scheduler-to-device lifecycle matrix for native radio, relay radio, preset/favorite MP3 and direct collection: ON → quiet confirmation → positive fade-up → OFF → positive fade-down → Standby. Include lag and true takeover, two speakers, overlaps, missed ends, worker rejection and restart. Verify command ordering, no duplicate writes and exact outcome reasons with fake time and no live network.
- [ ] 5.2 Run `.venv/bin/pytest -q` under the repository's network-denying fixtures, `.venv/bin/ruff check --no-cache app tests`, `.venv/bin/mypy --cache-dir /tmp/wisp-schedule-mypy app`, relevant JS syntax/UI checks, `git diff --check`, strict change validation and required `task spec:check`/pre-commit. Record actual outputs; keep existing pinned CLI and unrelated aggregate-spec failures distinct from new regressions.
- [ ] 5.3 Obtain independent review of convergence, command reservation, exact lease transfer, native/relay shutdown, recovery interactions and all matrix evidence. Verify no manual or newer-owner path receives an old end; record outstanding hardware proof without marking it passed.
- [ ] 5.4 After separate hardware authorization, qualify one device/source/action at safe selected volume using the deployed revision and privacy-safe trace described in `investigation.md`. Record actual/target timing, fade timing, transport and Standby independently of human audibility. Cover native/relay radio and the actual MP3 binding over separately approved cycles; leave unsupported paths and untested takeover/restart cases pending.

## Workflow follow-up

- Review artifacts and request implementation separately; this planning task authorizes no implementation, speaker control or production test.
- Keep existing shared-library tasks 7.3–7.5, active radio hardware tasks and Home Settings cleanup intact. New evidence may reference those tasks but must not silently complete them.
- Resolve stale radio deltas in a separate scoped review before any canonical sync/archive; strict validation of this change does not make aggregate validation green.
- Commit/push/deploy/restart and later sync/archive are separate authorized operations, not implied by completing an offline task.
