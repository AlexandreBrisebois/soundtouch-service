# Spec Delta

## MODIFIED Requirements

### Requirement: Execute each due local occurrence at most once
Wisp SHALL evaluate ON events against server-local wall minutes on selected weekdays, skip missed ON minutes and nonexistent spring-forward times, and run a repeated fall-back wall minute at most once per local date and process. It SHALL reconcile a still-owned occurrence's end if its OFF minute was missed in the same process, under playback ownership rules. It SHALL NOT restart audio to catch up an end.

#### Scenario: A due minute repeats
- **WHEN** the scheduler observes the same local date, minute, speaker, schedule, and event more than once
- **THEN** it queues that occurrence only once

#### Scenario: Service was unavailable during a scheduled minute
- **WHEN** the scheduler next observes a later wall-clock minute with no retained occurrence ownership
- **THEN** it does not replay the missed occurrence or adopt current audio for OFF

#### Scenario: Running process misses an owned end minute
- **WHEN** scheduling resumes after the captured end instant while the occurrence still owns the speaker
- **THEN** Wisp dispatches one end action after fresh ownership checks and records its lateness
- **AND** an end past its intended fade completion skips the expired fade and requests safe shutdown without replaying fade steps

#### Scenario: Worker cannot accept the end action
- **WHEN** a still-owned end is due but its worker reservation is rejected before execution
- **THEN** Wisp exposes pending end dispatch and retries reservation while that owner remains valid
- **AND** it does not mark the end completed or replay an uncertain speaker command

### Requirement: Expose runtime timing separately from saved configuration
Wisp SHALL compute each schedule's next pending ON or OFF occurrence with an offset-bearing timestamp and server timezone, without modifying the saved schedule document. Runtime information SHALL distinguish fade-out start from intended shutdown time and expose end dispatch, late, skipped, unknown and verified completion outcomes.

#### Scenario: Client requests schedule runtime
- **WHEN** a client requests runtime data for a speaker
- **THEN** Wisp returns pause state, next occurrence, timezone, and the matching last operation outcome when available
- **AND** a configured OFF time is labelled as fade-out start, with intended shutdown after the fade duration

## ADDED Requirements

### Requirement: Capture each schedule occurrence's end
An accepted automatic occurrence SHALL bind its speaker identity, source, schedule revision and start date, plus an end instant when OFF is configured. OFF SHALL mean start fading down; shutdown SHALL follow the fade duration. Wisp SHALL pair overnight ends with the selected start day. Equal ON/OFF SHALL not start audio. Zero fade SHALL request safe shutdown at OFF. ON-only routines SHALL create no end; OFF-only routines SHALL NOT adopt current audio.

#### Scenario: User configures an ordinary end
- **WHEN** a schedule has OFF 08:00 and fade-out 60 seconds
- **THEN** fade-out starts at 08:00 and shutdown is intended at 08:01, subject to bounded command/readback latency and safety checks
- **AND** Wisp never claims exact audible timing or verified shutdown solely from the clock

#### Scenario: Overnight schedule ends on an unselected weekday
- **WHEN** a Monday occurrence starts at 23:00 and its OFF time is 01:00
- **THEN** its end belongs to Tuesday at 01:00 even if Tuesday is not a selected start day
- **AND** DST gaps shift that end to the first valid local instant after the gap; repeated end times use the first instant after that start

#### Scenario: End arrives during fade-up
- **WHEN** the occurrence reaches its OFF instant before fade-up completes
- **THEN** its fade-up is canceled and fade-out begins from fresh confirmed volume without an intervening increase

#### Scenario: Schedule is edited or paused during playback
- **WHEN** the accepted occurrence's definition is edited, renamed, deleted or paused
- **THEN** the captured end remains attached to that occurrence unless the user explicitly cancels its automation or another owner takes over
- **AND** edits affect later occurrences and cannot create a second end or extend current audio silently

#### Scenario: Existing routine has only one time
- **WHEN** a supported loaded routine has ON but no OFF
- **THEN** normal quiet start remains available and no shutdown deadline is invented
- **WHEN** a loaded routine has OFF but no owned automatic ON occurrence
- **THEN** Wisp skips its OFF without speaker writes and exposes that there is no owned occurrence to end

### Requirement: Keep restart and deliberate runs conservative
Restart SHALL discard playback authority and pending fades; matching source or volume alone SHALL NOT reacquire an occurrence. Wisp SHALL skip a startup wall minute already in progress for automatic ON. Deliberate Run Now SHALL remain manual playback and SHALL NOT inherit a past or future scheduled OFF without a separately approved timed-run feature.

#### Scenario: Restart happens before an end
- **WHEN** the service restarts after an occurrence began
- **THEN** Wisp sends no resumed fade or reconstructed OFF and exposes that scheduled shutdown ownership was lost
- **AND** subsequent automatic ON occurrences use normal fresh-state and polite-start checks

#### Scenario: Run Now precedes an old schedule OFF
- **WHEN** a user deliberately runs a schedule and an earlier automatic occurrence's OFF later becomes due
- **THEN** the old end cannot fade or stop that deliberate run
