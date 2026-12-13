# Spec Delta

## MODIFIED Requirements

### Requirement: Execute each due local occurrence at most once
Wisp SHALL evaluate ON events against server-local wall minutes on selected weekdays, skip missed ON minutes and nonexistent spring-forward times, and run a repeated fall-back wall minute at most once per local date and process. It SHALL reconcile a captured end if its OFF minute was missed in the same process, under playback OFF rules. It SHALL NOT restart audio to catch up an end.

#### Scenario: A due minute repeats
- **WHEN** the scheduler observes the same local date, minute, speaker, schedule, and event more than once
- **THEN** it queues that occurrence only once

#### Scenario: Service was unavailable during a scheduled minute
- **WHEN** the scheduler next observes a later wall-clock minute with no retained occurrence ownership
- **THEN** it does not replay a missed ON
- **AND** it does not replay an OFF missed by more than 60 seconds

#### Scenario: Running process misses an owned end minute
- **WHEN** scheduling resumes after the captured end instant while the occurrence still owns the speaker
- **THEN** Wisp dispatches one end action after fresh ownership checks and records its lateness
- **AND** an end past its intended fade completion skips the expired fade and requests safe shutdown without replaying fade steps

#### Scenario: Non-radio end is long overdue without ownership
- **WHEN** a non-radio end is reached more than 60 seconds late and its own occurrence no longer owns the speaker
- **THEN** Wisp skips it without speaker writes

#### Scenario: Worker cannot accept the end action
- **WHEN** a still-owned end is due but its worker reservation is rejected before execution
- **THEN** Wisp exposes pending end dispatch and retries reservation while the end stays pending; a radio end also needs its owner to remain valid
- **AND** it does not mark the end completed or replay an uncertain speaker command

### Requirement: Expose runtime timing separately from saved configuration
Wisp SHALL compute each schedule's next pending ON or OFF occurrence with an offset-bearing timestamp and server timezone, without modifying the saved schedule document. Runtime information SHALL distinguish fade-out start from intended shutdown time and expose end dispatch, late, skipped, unknown and verified completion outcomes.

#### Scenario: Client requests schedule runtime
- **WHEN** a client requests runtime data for a speaker
- **THEN** Wisp returns pause state, next occurrence, timezone, and the matching last operation outcome when available
- **AND** a configured OFF time is labelled as fade-out start, with intended shutdown after the fade duration

## ADDED Requirements

### Requirement: Capture each schedule occurrence's end
An automatic occurrence SHALL capture its speaker, source, schedule revision, start date and configured end. OFF SHALL start the fade-down, with shutdown after it; overnight ends pair with the selected start day. Equal ON/OFF SHALL not start audio; zero fade shuts down at OFF; ON-only routines have no end. A non-radio routine SHALL have its end whether its ON started, was skipped or is absent; paused routines and unselected start days SHALL do nothing.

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
- **WHEN** the accepted occurrence's definition is edited, renamed or deleted
- **THEN** the captured end remains attached to that occurrence, subject to the playback OFF rules
- **AND** edits do not move the captured end or extend current audio silently
- **AND** a non-radio routine's current OFF time still applies when it comes, including later the same day
- **WHEN** a non-radio routine is paused before its captured end is due
- **THEN** that end does nothing
- **WHEN** a non-radio routine is deleted or renamed before its captured end is due
- **THEN** that end acts only on audio its own occurrence still owns

#### Scenario: Existing routine has only one time
- **WHEN** a supported loaded routine has ON but no OFF
- **THEN** normal quiet start remains available and no shutdown deadline is invented
- **WHEN** a non-radio routine has OFF but no ON
- **THEN** its OFF fades and powers off whatever is playing on selected days
- **WHEN** a radio routine has OFF but no owned automatic ON occurrence
- **THEN** Wisp skips its OFF without speaker writes and exposes that there is no owned occurrence to end

### Requirement: Keep restart and deliberate runs conservative
Restart SHALL discard radio playback authority and pending fades; matching source or volume alone SHALL NOT reacquire an occurrence. A non-radio OFF needs no occurrence ownership and SHALL still apply when its time arrives after restart. Wisp SHALL skip a startup wall minute already in progress for automatic ON. Deliberate Run Now SHALL remain manual playback and SHALL NOT gain a timed OFF of its own.

#### Scenario: Restart happens before an end
- **WHEN** the service restarts after an occurrence began
- **THEN** Wisp sends no resumed fade
- **AND** a non-radio OFF still applies at its time, while a radio end without retained ownership is exposed as lost
- **AND** subsequent automatic ON occurrences use normal fresh-state and polite-start checks

#### Scenario: Run Now precedes an old schedule OFF
- **WHEN** a user deliberately runs a schedule and an earlier radio occurrence's OFF later becomes due
- **THEN** the old radio end cannot fade or stop that deliberate run
- **AND** a due non-radio OFF does fade and power it off
