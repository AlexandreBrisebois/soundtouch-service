# Spec Delta

## MODIFIED Requirements

### Requirement: Quiet starts require ordered confirmation
For normal preset, favorite, collection, AUX, and supported station starts, Wisp SHALL verify target identity, confirm volume zero before audible source release, require fresh matching Playing evidence, and guard every fade-up write against current source, playback, ownership, and volume. Wisp SHALL stop rather than retry an ambiguous write; acknowledged writes SHALL use bounded convergence readback.

#### Scenario: Matching playback is confirmed
- **WHEN** the selected content is freshly reported Playing and volume writes are confirmed
- **THEN** Wisp may fade toward the configured target and reports playing only after confirming the final volume

#### Scenario: Manual takeover occurs during fade
- **WHEN** fresh source, transport, or volume evidence no longer matches the owned operation or its pending acknowledged volume transition
- **THEN** Wisp cancels remaining automation writes and does not restore or amplify the prior source

#### Scenario: Speaker reports an acknowledged change late
- **WHEN** fresh readback still shows the last confirmed volume or progresses toward the single pending target
- **THEN** Wisp waits within a fixed convergence budget without repeating the write or sending a further volume command
- **AND** source selection or relay audio release still waits for confirmed zero

### Requirement: Apply explicit OFF ownership rules
A schedule OFF SHALL act only on its accepted occurrence's current speaker/session ownership, for radio and non-radio sources. Failed fade completion alone SHALL NOT remove an otherwise verifiable occurrence owner. Manual override, supersession, restart or contradictory evidence SHALL invalidate that authority. An OFF SHALL never adopt unrelated current audio, including a manual run of the same source.

#### Scenario: Non-radio OFF finds active audio
- **WHEN** a configured non-radio OFF occurs and fresh state confirms its current occurrence still owns that audio
- **THEN** Wisp fades from the confirmed volume and requests verified Standby
- **AND** manually started replacement audio is left untouched

#### Scenario: Radio ownership changed
- **WHEN** an old radio OFF event no longer owns the speaker session
- **THEN** Wisp skips the stop and does not touch the new owner

#### Scenario: Fade-up ended without reaching the target
- **WHEN** playback was confirmed for the occurrence but its fade ended unknown solely because volume convergence expired
- **THEN** the due end is evaluated independently of fade success using current occurrence, identity, content, transport and volume evidence
- **AND** ambiguous writes or unexplained external state do not authorize cleanup commands

#### Scenario: Explicit manual control overrides an occurrence
- **WHEN** a user changes volume, source, power, transport or cancels automation through Wisp
- **THEN** Wisp revokes that occurrence's pending fades and future OFF before reserving the manual command
- **AND** fresh contradictory physical-control evidence has the same effect; absence of observable evidence does not imply infallible physical interception

## ADDED Requirements

### Requirement: Bound volume convergence without masking takeover
After one acknowledged volume write, Wisp SHALL allow at most five seconds of fresh read-only convergence checks, bounded by remaining operation time. It SHALL confirm the requested value before a later volume write. Out-of-transition values, changed source/transport/identity, cancellation and supersession SHALL stop pending automation. Unavailable evidence SHALL end unknown at the deadline without rollback or write replay.

#### Scenario: Actual volume trails target volume
- **WHEN** fresh actual/target feedback identifies the requested transition but actual volume has not settled
- **THEN** Wisp waits within the convergence deadline, keeps the target unconfirmed and sends no next fade step
- **AND** adapters lacking target feedback accept only the last confirmed value, the pending value or monotonic intermediate values within that transition

#### Scenario: External volume interrupts convergence
- **WHEN** a fresh value lies outside the acknowledged transition, regresses after observed progress, or reports a target other than the pending target or the unchanged pre-write actual/target pair
- **THEN** Wisp releases automation ownership and sends no later fade or scheduled power command

#### Scenario: Command acknowledgement is ambiguous
- **WHEN** a volume or shutdown command times out or returns an unrecognized acknowledgement
- **THEN** Wisp records unknown, quarantines the occurrence against every later automatic speaker write including OFF, and sends no retry or compensating write
- **AND** subsequent observations are read-only and cannot rehabilitate its authority, even if source and volume match

#### Scenario: Volume never settles
- **WHEN** the convergence deadline expires without target confirmation
- **THEN** Wisp records volume-not-confirmed, leaves volume unchanged and sends no further fade write
- **AND** a later end can proceed only after fresh evidence resolves the pending transition and confirms retained ownership

### Requirement: Scheduled shutdown requires verified Standby
Scheduled OFF completion SHALL require fresh identity-matched Standby for native radio, relay radio and MP3 playback. Transport Stop, source inactivity, relay closure and command acknowledgement alone SHALL NOT count as powered off. Wisp SHALL request POWER only with fresh adapter-proven known-awake state and current ownership, at most once; Unknown, unsupported invalid, missing or contradictory state SHALL prohibit a blind toggle.

#### Scenario: Relay transport stops but the speaker remains awake
- **WHEN** an owned scheduled relay fade reaches zero and Stop reports source inactivity
- **THEN** Wisp retains only the bounded shutdown authority for that occurrence, verifies current identity and expected post-Stop state, and requests POWER once if the speaker is still known awake
- **AND** it closes relay resources without converting inactivity to verified Standby

#### Scenario: Speaker is already in Standby
- **WHEN** fresh matching state reports Standby before shutdown
- **THEN** Wisp sends no POWER toggle and records verified Standby for that owned end

#### Scenario: Standby is delayed or unavailable
- **WHEN** one shutdown command is acknowledged but Standby is not yet reported
- **THEN** Wisp performs bounded read-only confirmation and records completed only after Standby
- **AND** expiry reports shutdown unknown without a second POWER toggle

#### Scenario: Fade-down fails before shutdown
- **WHEN** fade-down cannot finish but fresh evidence still proves current ownership and known awake state
- **THEN** Wisp may request the single safe shutdown without claiming the fade succeeded
- **AND** ownership loss, ambiguous writes or unresolved pending volume prohibit that command and produce a visible incomplete-end reason

#### Scenario: User stops a listening session
- **WHEN** the user invokes an exact-session listening Stop rather than scheduled OFF
- **THEN** its existing transport Stop contract remains separate and no new automatic POWER action is inferred
