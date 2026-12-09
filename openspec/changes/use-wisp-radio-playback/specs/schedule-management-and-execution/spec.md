# Spec Delta

## MODIFIED Requirements

### Requirement: Validate and normalize schedule definitions
Wisp SHALL require a non-empty name, at least one valid weekday, `HH:MM` on/off times, volume from 0 through 100, and fade durations from 0 through 3600 seconds for API-created schedules. It SHALL accept exactly one source mode (station, favorite, direct collection, AUX, or preset) and SHALL reject conflicting or unsupported source data before persistence or execution.

#### Scenario: Invalid schedule is submitted
- **WHEN** days, times, volume, fades or identifiers are malformed, source modes conflict, or a source discriminator/binding is unsupported or incomplete
- **THEN** Wisp returns field-specific errors without queuing a mutation or creating a playback operation

#### Scenario: Station schedule is accepted
- **WHEN** a client selects one saved station for a speaker and readiness succeeds
- **THEN** Wisp stores `station_id` and pinned `speaker_id` while clearing `favorite_id`, `preset`, and `source` from that schedule

#### Scenario: Legacy source-less schedule defaults to preset 1 only without an explicit kind
- **WHEN** a source-less legacy schedule is loaded or submitted without an explicit playback kind
- **THEN** Wisp keeps its preset-1 compatibility
- **AND** an explicit collection request never defaults to a preset

#### Scenario: Existing pinned binding is edited by an older client
- **WHEN** an edit omits an existing speaker, station, favorite or collection binding
- **THEN** Wisp preserves the binding and rejects conflicts rather than silently weakening it or changing source mode

#### Scenario: Old configuration is loaded
- **WHEN** valid legacy station/favorite/AUX/preset or source-less configuration is loaded
- **THEN** its supported behavior remains intact without bulk rewriting or changing button assignments
- **AND** malformed or unsupported collection data is surfaced as invalid/unavailable and never sanitized into preset 1

#### Scenario: Legacy favorite-backed schedule is loaded
- **WHEN** saved configuration contains an existing favorite-backed routine
- **THEN** Wisp preserves its current compatibility behavior without automatically converting it into a station schedule or rewriting a physical preset
