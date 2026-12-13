# Design

## Context

See [proposal](proposal.md) for motivation and [investigation](investigation.md) for source and history evidence. Checkout and GitHub main both resolve to `27425424a82d47763d220bfc9e193f07602c11f1`. No deployed version, device trace or production reproduction is available.

`jobs.queue_on` chooses preset/favorite, direct collection, native station or relay station. Shared playback confirms volume through a single immediate read; relay playback uses immediate strict actual/target snapshots. Native-radio OFF is admitted only for a matching playing/verified operation. Non-radio OFF starts a new operation against current audio. Relay OFF sends AVTransport Stop and accepts source-inactive or stopped, without requiring Standby.

The canonical contracts presently allow non-radio OFF to stop manually started audio and prohibit all missed-minute catch-up. This proposal deliberately changes those two behaviors. It does not silently repair, sync or archive the older active radio deltas.

## Goals / Non-Goals

**Goals:** implement the two delta specifications with one safe ownership model across source adapters, bounded delayed-feedback handling, independently evaluated end actions and visible incomplete outcomes. Keep physical button assignments and deliberate listening Stop semantics intact.

**Non-Goals:** automatic source fallback, speaker grouping support, persistence of control authority across restart, new media playback engines, exact audible timing, instant physical-control interception, or production/hardware work in this planning task.

## Decisions

The user requested implementation of this reviewed change on 2026-11-06, accepting the proposed policies below for implementation. The schedule delta covers captured edits, overnight and startup behavior, restart limits, and off-only/Run Now behavior; the playback delta covers protected non-radio OFF and manual volume overrides. The selected OFF time starts fade-out.

### 1. OFF time starts fade-out — selected by the user

The user answered: “Begin fading at the end time; turn off afterward.” An 08:00 end with a 60-second fade therefore intends shutdown at 08:01. Include both instants in runtime/UI copy. Readback confirmation may finish later; completion is evidence-based.

The alternative, fading beforehand to be off at 08:00, would shorten listening, change saved schedule interpretation and require advance dispatch. It is rejected for this change by the user's decision.

### 2. Keep an occurrence lease separate from its fade task

Bind an automatic occurrence to stable device ID, schedule revision, start date/instant, exact source identity or relay generation/URI, and captured OFF/fade settings. Distinguish its authority from the transient ON, fade and OFF operation outcomes. A fade timeout can end a task without deleting the occurrence lease; the end must still perform fresh checks. No lease exists merely because audio starts or a command is accepted: require verified selected playback. Before that point, failures remain unowned and cannot trigger speculative cleanup.

Transfer the lease from ON to OFF atomically, invalidating further fade-up reservations. Do not implement OFF by unrestricted `begin()` against whatever is now playing. New deliberate playback or an eligible superseding owner revokes the prior lease; stale OFF checks compare the exact occurrence, never only schedule name or station ID. Preserve current polite automatic ON: an active speaker is skipped rather than replaced. A skipped/failed new ON must not revoke the existing valid owner merely by being due.

Manual API volume/source/transport/power, Cancel and Turn All Off invalidate the occurrence before waiting for the device write lock. A physical change is detected by fresh incompatible evidence and has the same effect. A volume-only manual override is proposed to release both fades and later OFF, keeping the user's control consistent. Keeping shutdown while canceling only volume automation is an alternative, but can unexpectedly switch off intentionally extended listening; it requires a separate explicit product decision.

This replaces the canonical non-radio “stop whatever is playing” behavior and its current happy-path test. Treat that as an explicit compatibility change for review. Off-only legacy routines lacking an owned ON now skip visibly; do not silently bind them to current music. ON-only legacy routines still start normally and create no end deadline. Run Now remains deliberate manual playback without an inherited timed OFF. Captured ends survive schedule edits/pause/delete; Cancel automation remains the explicit way to release a currently playing occurrence. These are proposed policies, not claims about existing behavior.

### 3. Confirm one acknowledged volume transition at a time

Use a shared conceptual convergence policy through source-specific observation adapters, preserving the stricter relay identity/URI/transport checks. A volume observation contains actual value, optional target, freshness and verified device context. Obtain a fresh baseline before writing, including the initial zeroing operation.

After one accepted write, retain `(baseline, pending target, highest progress, deadline)`. Poll reads at roughly 250 ms, with each request bounded by the lesser of remaining time and normal read budget. Use five seconds total per convergence attempt, capped by operation/end budget; no command retry. A fresh old baseline is lag, and monotonic intermediate actual values toward the pending target are allowed. If target feedback exists it must agree with the requested target once that field changes; an unchanged previous target can be tolerated only alongside unchanged pre-write actual feedback. A different target or reverse/out-of-range transition invalidates ownership. Require settled actual/target at the requested value before confirming success. Do not relax preflight stability or accept arbitrary “close enough” volumes.

During convergence, repeat fresh identity and source/transport checks, use interruptible waits, and honor cancellation before every reservation. WebSocket echoes wake reads but never authorize writes or prove takeover. The quiet native/preset/collection path must confirm zero before selection. The relay path must keep the byte gate closed until zero is confirmed; SetURI's known volume reset is not blanket permission to tolerate later changes.

At timeout, no next fade write or rollback. Retain an acknowledged pending transition as unresolved evidence, not as a confirmed target. An end can resolve that transition read-only and proceed only if ownership and the pending target are freshly confirmed. An ambiguous POST acknowledgement instead quarantines the occurrence against every later automatic speaker write, including an independent OFF; matching later observations cannot rehabilitate it. Terminal operation outcomes remain truthful.

### 4. Use elapsed-time fades and a distinct shutdown phase

After confirmed playback, compute fade targets from monotonic elapsed time and configured duration. If reads lag, coalesce obsolete intermediate steps to the current target after the pending write settles; never burst all delayed steps or exceed the target. End dispatch preempts fade-up. Fade-out takes the freshly confirmed current volume as its baseline and never increases it.

OFF uses stages: verify exact occurrence → confirm baseline → fade down → recheck authority/state → request shutdown once → confirm Standby. Fade and shutdown outcomes remain separate. A convergence timeout after an acknowledged write does not prove takeover, but unresolved volume blocks shutdown until fresh evidence resolves that transition and ownership. Ambiguous command acknowledgement permanently quarantines that occurrence from later automatic writes. If a fade cannot complete for a non-ownership reason and state is fully known, allow the bounded shutdown phase without falsely reporting fade success. This is an intentional reliability/safety compromise: shutdown is important, but no blind toggle is permitted.

For native/preset/collection paths, issue POWER only after a fresh known-awake read with matching ownership, then read until Standby within a fixed five-second confirmation budget. For relay schedules, retain a narrow shutdown lease through the intentional Stop and relay closure: post-Stop `INVALID_SOURCE`/paused must be identity-matched, ungrouped and attributable to that exact stop, with zero volume and no replacement evidence. It is not ordinary unknown-state permission to toggle. Then request POWER once only if fresh adapter evidence proves awake; otherwise report shutdown unknown. Retain existing exact-session listening Stop without adding POWER. Do not let intentional relay termination trigger recovery or delete the shutdown lease before completion.

Accepted POWER is never replayed. A repeated end sees the already-reserved command/outcome and performs reads only. Already-Standby sends no POWER. Paused/buffering owned playback may end only if the adapter proves the same current session and no explicit pause/takeover revoked it. Source adapters need evidence for their known states; a broad “anything except Standby is on” test is unsafe.

### 5. Reconcile owned ends in process; do not resurrect control after restart

Capture absolute offset-bearing end and intended fade-completion instants when ON is admitted. Selected weekdays designate start days; an earlier OFF belongs to the next local day. Equal ON/OFF suppresses ON and shows invalid timing at runtime pending user correction. DST gaps move an overnight end to the first valid instant after the gap; ambiguous ends choose the first after the start. Preserve ON spring-gap skip and fall-back deduplication.

Keep the existing normal polling cadence but reconcile outstanding leases on every scheduler pass, not solely exact `HH:MM` equality. A late end uses only the remaining fade window; if the intended fade completion has passed, request safe shutdown directly after ownership checks. A rejected worker reservation remains dispatch-pending; retry reservation with bounded scheduling cadence while the lease is current, not a speaker write. Once accepted, at-most-once generation checks prevent duplicate workers. Include same-instant and cross-midnight races.

Restart cancels operations, closes relay resources and discards authority, including binding provenance. Do not persist a control lease or reconstruct it from matching music. Runtime exposes a service-restarted/no-owned-occurrence explanation when an end cannot act; a startup banner explains that existing audio needs manual review. A diagnostic startup marker is sufficient; no persistent control ledger is proposed. Skip automatic ON in a startup minute already underway to avoid replay after restart. This changes the currently unresolved startup-minute behavior and must be covered in tests.

Durable restart recovery could reduce unattended playback, but cannot distinguish manual activity while Wisp was offline using source/volume equality. It would need a separately approved provenance/reconciliation design. This plan intentionally cannot guarantee power-off across a service outage; state that limitation visibly rather than claiming dependable completion without authority.

### 6. Treat MP3 as a format, not an execution path

Cover preset/favorite NAS items and direct folder/playlist collections with the shared policy. Identify the user's actual MP3 binding from supplied configuration/logs before hardware qualification; do not assume it is a relay or that its fades fail. Preserve collection identity rules. Track advancement must not be mistaken for takeover when the adapter can prove continued membership in the bound collection; do not solve child-track differences by accepting arbitrary `STORED_MUSIC`. Unsupported membership evidence remains unknown and is a qualification risk.

## Risks / Trade-offs

- [Convergence can resemble manual movement within the same small transition] → Prefer target/provenance evidence, one pending command and monotonic progress; document that same-source/same-volume physical actions remain inherently indistinguishable.
- [Protecting manual overrides weakens unconditional shutdown] → Explicitly show released ownership and skipped OFF. Review the new non-radio policy before implementation.
- [A service outage can leave native audio playing] → Warn after restart; avoid unsafe reclaimed ownership. Durable recovery is a separate design decision.
- [Stop-to-POWER behavior may vary by firmware] → Require adapter-specific fresh awake evidence and later single-speaker qualification; unknown must remain visible and must never trigger a blind toggle.
- [Longer readback windows add requests and could extend fades] → Fixed per-transition/operation budgets, elapsed-time coalescing and deadline-aware OFF; report lateness and incomplete fade separately.
- [Existing deltas conflict with canonical specs] → Author this delta against current canonical requirements and preserve all scenarios. Rebase the old radio changes separately before any future sync/archive.

## Migration Plan

1. Review this plan, especially protected non-radio OFF, Run Now/off-only behavior, captured edits, restart limitation and overnight semantics. Implementation needs a separate user instruction.
2. Implement with failing offline lifecycle/concurrency tests first; retain all source and manual-priority safeguards. Update runtime copy/docs without rewriting existing configured times, fades or preset assignments.
3. Verify isolated suite, lint/types, JavaScript/UI and strict delta validation. Existing aggregate/pinned-CLI failures remain separately visible.
4. Only after separate authorization, qualify one device/source at a safe volume with logs and human listening recorded separately. Obtain deployment/restart approval separately.
5. Roll back a later implementation by reverting its isolated patch and restarting only with authorization; rollback cannot undo speaker state or recover lost ownership. Never perform a compensating speaker write as software rollback.

## Open Questions

Deferrable evidence: deployed revision; native versus relay for each affected station; the MP3 source binding; hardware model/firmware; actual/target readback latency and post-Stop state. These decide qualification fixtures and adapter support, not the selected OFF timing. A missing safe awake-state proof must block that adapter's power-off claim.

## Reversal, 2026-12-13: the OFF time always applies to non-radio routines

The owner reversed the "protected non-radio OFF" policy in Decision 2: when the OFF time of a routine with no station arrives, Wisp fades and powers off whatever the speaker is playing ("it turns off the music I started", "the OFF time always applies"). This covers manual music, volume or source changes, a skipped ON, OFF-only routines and Cancel automation. It restores the main specification's non-radio rule. The delta specs carry the current contract; the parts of Decisions 2 and 5 that protect manual audio, skip OFF-only routines or lose non-radio shutdown at restart are superseded.

Unchanged: radio routines act only while their own session owns the speaker; POWER needs fresh identity-matched known-awake state and is sent at most once; an ambiguous acknowledgement quarantines that occurrence; a takeover during the OFF fade cancels it.

Implementation judgements, not owner decisions:

- Another routine's automatic occurrence that currently owns the speaker is left alone. "Currently" is checked with a fresh read, so an ON-only routine whose audio was replaced hours ago does not block a later OFF.
- A paused routine does nothing at OFF, including a captured end. A deleted or renamed routine keeps its captured end, but that end acts only on audio its own occurrence still owns. A non-radio routine's current OFF time applies even when an earlier end already ran that day.
- A non-radio end more than 60 seconds late is skipped unless its own occurrence still owns the speaker, matching the restart tolerance.
- One speaker has at most one shutdown in progress, so two routines ending together cannot toggle POWER twice.
