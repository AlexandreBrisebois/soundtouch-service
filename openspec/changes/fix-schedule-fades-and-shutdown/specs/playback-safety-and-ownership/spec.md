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
A radio routine (one that names a station) SHALL act at OFF only while its own automatic occurrence owns the speaker session. A non-radio routine's OFF SHALL always fade and power off whatever the speaker is playing, except audio another routine's automatic occurrence currently owns. Every OFF SHALL require fresh identity-matched known-awake state before POWER and SHALL leave Standby alone.

#### Scenario: Non-radio OFF finds active audio
- **WHEN** a non-radio OFF is due after the user started other music, changed volume or source through Wisp or on the speaker, or cancelled automation for that run
- **THEN** Wisp fades from the freshly confirmed volume and requests verified Standby

#### Scenario: Scheduled ON was skipped or does not exist
- **WHEN** a non-radio OFF is due for a routine whose ON was skipped because the speaker was already in use, or a routine that has only an OFF time
- **THEN** Wisp fades and powers off the current audio

#### Scenario: Another routine owns the speaker
- **WHEN** a non-radio OFF is due while another routine's automatic occurrence is still playing its own content at its own volume
- **THEN** Wisp sends no command and records that another routine owns the speaker
- **AND** while that other automatic start is still unverified, the due OFF waits for its result

#### Scenario: Takeover during the OFF fade
- **WHEN** volume or source changes while an OFF fade is in progress
- **THEN** Wisp cancels the remaining fade and sends no POWER
- **AND** track advancement within the same NAS music account is not a takeover

#### Scenario: Radio ownership changed
- **WHEN** an old radio OFF event no longer owns the speaker session
- **THEN** Wisp skips the stop and does not touch the new owner

#### Scenario: Fade-up ended without reaching the target
- **WHEN** playback was confirmed for the occurrence but its fade ended unknown solely because volume convergence expired
- **THEN** the due end is evaluated independently of fade success using current identity and volume evidence, and for radio also current occurrence, content and transport evidence

#### Scenario: Explicit manual control overrides an occurrence
- **WHEN** a user changes volume, source, power, transport or cancels automation through Wisp
- **THEN** Wisp revokes that occurrence's pending fades, and for a radio routine its future OFF, before reserving the manual command
- **AND** fresh contradictory physical-control evidence has the same effect; absence of observable evidence does not imply infallible physical interception
- **AND** a non-radio routine's OFF time still applies

## ADDED Requirements

### Requirement: Bound volume convergence without masking takeover
After one acknowledged volume write, Wisp SHALL allow at most five seconds of fresh read-only convergence checks, bounded by remaining operation time. It SHALL confirm the requested value before a later volume write. Out-of-transition values, changed source/transport/identity, cancellation and supersession SHALL stop pending automation. Unavailable evidence SHALL end unknown at the deadline without rollback or write replay.

#### Scenario: Actual volume trails target volume
- **WHEN** fresh actual/target feedback identifies the requested transition but actual volume has not settled
- **THEN** Wisp waits within the convergence deadline, keeps the target unconfirmed and sends no next fade step
- **AND** adapters lacking target feedback accept only the last confirmed value, the pending value or monotonic intermediate values within that transition

#### Scenario: External volume interrupts convergence
- **WHEN** a fresh value lies outside the acknowledged transition, regresses after observed progress, or reports a target other than the pending target or the unchanged pre-write actual/target pair
- **THEN** Wisp releases automation ownership and sends no later fade command; a radio occurrence sends no scheduled power command, while a non-radio routine's OFF time still applies

#### Scenario: Command acknowledgement is ambiguous
- **WHEN** a volume or shutdown command times out or returns an unrecognized acknowledgement
- **THEN** Wisp records unknown, quarantines the occurrence against every later automatic speaker write including OFF, and sends no retry or compensating write
- **AND** subsequent observations are read-only and cannot rehabilitate its authority, even if source and volume match

#### Scenario: Volume never settles
- **WHEN** the convergence deadline expires without target confirmation
- **THEN** Wisp records volume-not-confirmed, leaves volume unchanged and sends no further fade write
- **AND** a later radio end can proceed only after fresh evidence resolves the pending transition and confirms retained ownership

### Requirement: Scheduled shutdown requires verified Standby
Scheduled OFF completion SHALL require fresh identity-matched Standby. Stop, source inactivity, relay closure or acknowledgement alone SHALL NOT count. POWER SHALL require fresh known-awake state and OFF authority, at most once; unknown or contradictory state SHALL prohibit a blind toggle. One speaker SHALL NOT get a second shutdown while one is in progress or just ended unconfirmed.

#### Scenario: Relay transport stops but the speaker remains awake
- **WHEN** an owned scheduled relay fade reaches zero and Stop reports source inactivity
- **THEN** Wisp retains only the bounded shutdown authority for that occurrence, verifies current identity and expected post-Stop state, and requests POWER once if the speaker is still known awake
- **AND** it closes relay resources without converting inactivity to verified Standby

#### Scenario: Speaker is already in Standby
- **WHEN** fresh matching state reports Standby before shutdown
- **THEN** Wisp sends no POWER toggle and records verified Standby for that end

#### Scenario: Standby is delayed or unavailable
- **WHEN** one shutdown command is acknowledged but Standby is not yet reported
- **THEN** Wisp performs bounded read-only confirmation and records completed only after Standby
- **AND** expiry reports shutdown unknown without a second POWER toggle

#### Scenario: Fade-down fails before shutdown
- **WHEN** fade-down cannot finish but fresh evidence still proves the OFF authority and known awake state
- **THEN** Wisp may request the single safe shutdown without claiming the fade succeeded
- **AND** ownership loss, ambiguous writes or unresolved pending volume prohibit that command and produce a visible incomplete-end reason

#### Scenario: User stops a listening session
- **WHEN** the user invokes an exact-session listening Stop rather than scheduled OFF
- **THEN** its existing transport Stop contract remains separate and no new automatic POWER action is inferred
