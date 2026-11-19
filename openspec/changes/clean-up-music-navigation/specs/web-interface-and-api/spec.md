## MODIFIED Requirements

### Requirement: Keep supporting workflows separate and explicit
The UI SHALL expose Speakers and Music navigation, with Radio and Music Libraries under Music. Play, Schedule, Assign, Test and Remove SHALL remain distinct deliberate actions. Saving SHALL not imply playback; assignment SHALL require preview/confirmation. Existing speaker controls, routines, immediate NAS playback and six-slot content readout SHALL remain available.

#### Scenario: User saves a station
- **WHEN** the tested station form succeeds
- **THEN** the UI reports that no new playback or preset changed and refreshes global Radio

#### Scenario: User navigates Music
- **WHEN** the phone dock opens Music
- **THEN** Radio and Music Libraries are clear destinations and choosing a library does not require choosing the eventual Play/Schedule/Assign speaker first

#### Scenario: Home has no redundant Settings entry
- **WHEN** a user views Speakers
- **THEN** no Settings section or Radio shortcut appears below the speaker list; global Radio and Music Libraries remain reachable through Music

#### Scenario: Speaker Settings remains available
- **WHEN** a user opens a speaker and expands Settings
- **THEN** the existing Radio library shortcut and Music libraries & speaker buttons entry retain their labels and behavior
- **AND** opening the existing panel shows the current six numbered assignments, favorites and existing browse, schedule, test and reviewed assignment actions; Close restores entry focus and Radio can return to the speaker
