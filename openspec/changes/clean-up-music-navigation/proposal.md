# Proposal

## Why
The home speaker list still exposes a redundant Settings section after shared Music navigation shipped. The user clarified that speaker-level Settings is important because it lists each button assignment and must remain intact.

## What Changes
- Remove only Settings below the home speaker list and its obsolete Radio handler.
- Preserve speaker-level Settings, its labels, Radio shortcut, preset panel and six-slot readout exactly as they are.
- Keep Music > Radio / Music Libraries and all existing speaker workflows reachable.

## Capabilities

### New Capabilities
None.

### Modified Capabilities
- `web-interface-and-api`: clarify home-only cleanup and explicit preservation of speaker Settings.

## Impact
Only home markup, its station handler, fixture tests and navigation documentation change. No APIs, dependencies, ownership, volume safeguards, physical presets or scheduling semantics change. Initial checkout was clean at 27425424, verified against GitHub main. No applicable AGENTS.md found. No live device interactions or production startup; existing hardware/audibility/phone qualification gaps remain open.
