# Proposal

## Why

The user reports a regression: radio schedules start but do not fade to the configured volume, fade down, or turn the speaker off; MP3 schedules also fail to turn off. MP3 fade behavior has not been established. Restore dependable configured fades and shutdown while retaining intentional manual control.

## What Changes

- Confirm acknowledged volume changes through bounded fresh readback, tolerating device convergence without replaying ambiguous writes or weakening quiet-start and takeover checks.
- Separate an occurrence's playback ownership from the success of its fade operation so a failed fade alone does not discard an otherwise verifiable scheduled end.
- Make scheduled radio and MP3 completion mean verified Standby; distinguish this from a listening-session Stop and from merely closing the relay.
- **BREAKING, proposed for review:** protect manual replacement audio from non-radio schedule OFF, replacing the current contract that allows OFF to adopt and stop that audio. Explicit manual volume/source/transport control releases the current occurrence, including its later OFF.
- **Behavior change, proposed for review:** reconcile a still-owned end missed during a running process, without late ON playback. Retain conservative restart invalidation; never infer ownership from matching music alone.
- The user selected **begin fading at the configured end time; turn off afterward**. Preserve that dispatch timing and make the UI/runtime distinction explicit.

## Capabilities

### New Capabilities

None. Reuse existing schedule and playback safety owners.

### Modified Capabilities

- `schedule-management-and-execution`: occurrence identity, end timing and same-process missed-end reconciliation, accurate runtime timing and outcomes.
- `playback-safety-and-ownership`: bounded volume convergence, occurrence ownership independent of fade success, protected OFF and verified Standby across native radio, relay radio and MP3 paths.

## Impact

Likely implementation seams are `app/core/playback.py`, `app/core/relay_playback.py`, `app/core/direct_radio.py`, `app/core/status.py`, `app/scheduler/jobs.py`, runtime/API presentation and corresponding offline tests. No dependency change is presently needed. No physical preset assignment changes are proposed.

Source inspection confirms immediate readback refusal, native-radio OFF eligibility tied to operation state, and relay Stop without a Standby requirement. These are plausible failure mechanisms, not confirmed causes of the reported hardware regression. Deployed version, actual radio mode, MP3 source binding and hardware traces remain unknown. See [investigation](investigation.md) and [design](design.md).

This change is planning only. Existing local Home Settings cleanup and other OpenSpec changes remain intact. Implementation, speaker qualification, deployment, commit and push are outside this task; software checks cannot establish audibility or firmware compatibility.
