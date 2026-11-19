# Spec Delta

## MODIFIED Requirements

### Requirement: Preview physical-button changes before writing
Wisp SHALL create a short-lived physical-button plan only from playable, preset-capable `STORED_MUSIC` content reported by the selected speaker. The plan SHALL identify the exact speaker, numbered slot, proposed collection/library and current six-slot map. It SHALL require explicit Assign or Replace Button N confirmation, and cancel on expiry, restart, identity change or competing map change. Replacement SHALL warn about affected existing button-based schedules and pause them for review before a write can proceed.

#### Scenario: User cancels a preview
- **WHEN** confirmation is canceled
- **THEN** no preset command or schedule pause is issued, all six buttons remain untouched by Wisp, and the previous browser state is restored

#### Scenario: Current map changed after preview
- **WHEN** any preset differs from the previewed map at confirmation time
- **THEN** Wisp rejects the write rather than overwriting concurrent changes

#### Scenario: User reviews an assignment
- **WHEN** a target speaker is selected for Assign
- **THEN** the existing readout shows six numbered slots with current content or Empty and review identifies collection, library, speaker, slot and old content
- **AND** the final button explicitly says Assign or Replace Button N

#### Scenario: Replacing a scheduled button
- **WHEN** the user confirms a replacement with known button-based schedules
- **THEN** Wisp durably pauses affected bound and legacy slot schedules with a review reason before sending the write, and keeps them paused if the write becomes uncertain
- **AND** direct collection schedules are unaffected and a pause-persistence failure prevents the button write

#### Scenario: Radio content is submitted for a preset plan
- **WHEN** a client submits a station identifier, radio URL, or non-`STORED_MUSIC` item as new physical-preset content
- **THEN** Wisp rejects the request before persisting an intent or sending a speaker command

#### Scenario: Existing speaker presets are inspected
- **WHEN** Wisp opens the native-preset workflow after this change
- **THEN** it reads the current six-slot map without clearing, rewriting, or migrating any existing assignment
