# Design

## Context
See proposal.md. index.html contains separate hub-settings and speaker-settings wrappers. Speaker Settings includes current button assignments and existing favorite/browse/test/assignment actions. stations.js separately binds both Radio shortcuts. The Music dock already supplies global Radio and Music Libraries.

## Goals / Non-Goals
Remove only home Settings. Preserve the entire speaker view, preset implementation and speaker Settings styling, labels, shortcuts and behavior. No backend, PWA or release changes.

## Decisions
Delete hub-settings markup and its btn-hub-stations handler only. Keep speaker-settings, btn-speaker-stations and its handler, btn-manage-presets and presets-panel unchanged. Reuse existing implementations. Add strict template-ID synthetic checks for module initialization, preserved Settings/preset readout and both speaker/global Radio return paths. The later user clarification narrows the initial cleanup; restore only this task's earlier speaker edits.

## Risks / Trade-offs
Removed home elements can break initialization: test module creation against actual template IDs. Speaker Settings access must remain unchanged: verify whole speaker-view equality to the starting checkout, six current assignments, favorites and existing preset tests. Synthetic checks do not qualify browser layout, physical phones or real hardware.
