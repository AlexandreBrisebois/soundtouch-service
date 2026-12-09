# Ontology

Shared meanings that prevent naming drift. Specifications and contracts own
normative behavior; this file only orients.

## Domain language

| Term                | Meaning                     | Avoid            | Lives in (code / spec)   |
| ------------------- | --------------------------- | ---------------- | ------------------------ |
| Speaker             | A SoundTouch device found on the local network | Box, device      | app/core/discovery.py, app/core/status.py |
| Schedule            | A timed rule that starts playback on a speaker, with optional fade-in | Alarm, routine | app/scheduler/jobs.py, openspec/specs/schedule-management-and-execution |
| Collection          | A set of music from a music library that a schedule can play | Playlist | app/core/collections.py |
| Ownership           | Wisp's claim on a speaker's playback, which stops it acting over someone else's listening | Lock | app/core/playback.py, openspec/specs/playback-safety-and-ownership |

Do not infer that a wire DTO, a storage entity and UI state are the same thing just
because they share a name.

## Harness terms

| Term                 | Meaning                                                                                  |
| -------------------- | ---------------------------------------------------------------------------------------- |
| Host / Model / Role  | **Host** is the runtime that owns tools and permissions. **Model** is the inference engine, never an authority level. **Role** is the bounded assignment (writer, reviewer). |
| Slice                | A bounded vertical outcome with an explicit acceptance check.                            |
| Seam                 | A boundary where two representations must agree (contract ↔ client ↔ server ↔ store).    |
| Derived artifact     | Generated code, mocks, maps or tests whose correctness depends on a contract.            |
| Check / Result       | A named validation, and its observed outcome (see [verification](verification.md)).      |
| Finding              | A demonstrated defect, with evidence.                                                    |
| Risk                 | A consequential hazard that is plausible but unproven.                                   |
| Open question        | Missing intent that blocks design or scope.                                              |
| Suggestion           | An optional, non-blocking improvement.                                                   |
