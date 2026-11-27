---
name: wisp-calm-ux-designer
description: >-
  Calm, low-mental-load UX and visual design guide for Wisp's SoundTouch web
  interface and PWA (app/templates/index.html, app/static/*.css, app/static/*.js).
  Use this skill whenever auditing, designing, redesigning, or polishing Wisp's
  UI to ensure it feels serene, effortless, human-centered, and faithful to
  Wisp's sanctuary mission.
---

# Wisp Calm UX & Visual Designer

Wisp exists so **"home should be a sanctuary, not a source of stress."**
Its interface is meant to be **"seen and then forgotten"** — handling the hard technical work quietly so a tired or busy human can glance at their speakers, adjust a routine, or start gentle music with minimal mental load.

Every UI decision in Wisp must reduce cognitive friction, never add it.

---

## The 6 Low-Mental-Load UX Laws

1. **Progressive Disclosure First**
   - Keep the 95% daily path effortless: glance at rooms, see what is playing, pause/resume a routine, or add/edit a schedule.
   - Tuck setup, diagnostics, raw timestamps, recovery reasons, and hardware warnings into quiet secondary layers (`<details>`, subtle status footers, confirmation sheets) rather than cluttering primary cards.

2. **Calm Visual Hierarchy**
   - One clear focal point per screen.
   - Use generous whitespace (`16–24px` card padding and section breathing room), soft elevation, and muted neutral surfaces (`#F8F5F0` warm linen background, `#FFFFFF` elevated cards) rather than harsh heavy borders or competing boxes.
   - Never give secondary telemetry (timezone strings, operation state details, helper prose) the same visual weight as primary room/routine names.

3. **Human Copy, Honest Safety**
   - Wisp's reliability contract forbids lying about speaker state or audibility (never claim playback is audible when only accepted or speaker-reported).
   - Express those honest boundaries in calm, plain human language — concise, reassuring, and scannable — instead of dumping raw developer strings or walls of `·`-separated telemetry onto primary surfaces.

4. **Thumb-First Mobile Ergonomics**
   - Wisp is used most often from a phone in the morning or at night.
   - Enforce `≥44×44px` tap targets on every interactive control, generous spacing between destructive and primary buttons, a clean frosted bottom dock with icons + labels, and zero horizontal overflow.

5. **Quiet, Purposeful Motion**
   - Transitions should feel like a gentle breath (`0.22s` ease), never jarring snaps or flashy bounces.
   - Reserve living motion (like the soft green pulse dot) strictly for active playback.
   - Always honor `@media (prefers-reduced-motion: reduce)`.

6. **Canadian Accessibility AA Standard (WCAG 2.1 Level AA / CAN/ASC - EN 301 549 / AODA)**
   - **Color & UI Contrast**: Normal text contrast `≥ 4.5:1`; large text (`≥18pt` or `14pt` bold) and interactive UI control boundaries, icons, and focus indicators `≥ 3.0:1` (WCAG 2.1 SC 1.4.3 & 1.4.11). Never use color alone to communicate state.
   - **Landmarks & Headings**: Provide a skip link to `<main>`, keep `<nav>` outside `<main>`, and give every screen a single semantic `<h1>` followed by sequential headings.
   - **Dialogs & Toggles**: Modals/sheets must expose `role="dialog"`, `aria-modal="true"`, `aria-labelledby`, trap/inert background content, move focus in on open, close on `Escape`, and return focus on close. Toggle buttons/chips must keep `aria-pressed` synced and expose full accessible names (e.g., `aria-label="Monday"` on `"M"`).
   - **Reflow, Touch & Forced Colors**: Support 320px width with zero horizontal overflow, `≥44×44px` touch targets, visible `:focus-visible` rings, and `@media (forced-colors: active)` styles.

7. **Respect Wisp's Architecture & Contracts**
   - Wisp uses vanilla HTML, CSS, and modular JS (`app/templates/index.html`, `app/static/*.css`, `app/static/*.js`) with zero build steps or external UI frameworks.
   - Preserve every DOM `id`, `aria-*` attribute, `role`, and offline UI test contract in `tests/test_*_ui.py`.

---

## Audit & Redesign Workflow

1. **Consult Platform Guidance First**: Run `modern-web-guidance` searches before modifying HTML, CSS, or client-side JS.
2. **Audit Against the 6 UX Laws**: Inspect the target screen for:
   - *Visual noise*: Are multiple bordered boxes or button clusters competing?
   - *Jargon & density*: Are primary cards cluttered with implementation details?
   - *Tap count & reach*: Are frequent actions easy to reach with one thumb?
   - *Hierarchy*: Can a sleepy human tell what's happening in under 1 second?
   - *Accessibility & contrast*: Check focus rings (`:focus-visible`), `aria-*` states, and WCAG AA contrast on muted text.
3. **Apply the Design System**: Follow [design-system.md](./references/design-system.md) for color tokens, typography, spacing, grouped form cards, segmented controls, and bottom sheets.
4. **Keep Structural Edits Test-Safe**: Wrap sections in visual containers (like `.form-card`) without renaming or removing existing IDs or test-asserted labels.
5. **Verify**:
   - Run `.venv/bin/pytest -q tests/test_playback_ui.py tests/test_music_ui.py tests/test_presets_ui.py tests/test_stations_ui.py`.
   - Validate JS syntax with `node --check`.

---

## Anti-Patterns to Eliminate

- **Competing Bottom Bars**: Never let action bars and navigation docks fight visually; give the bottom dock a frosted surface and clearly elevate or separate contextual action bars above it.
- **Unstyled Developer Button Clusters**: Never leave raw unspaced inline `.preset-action` buttons piled together without clear primary/secondary/destructive hierarchy.
- **Flat Infinite Forms**: Group long forms (like Add/Edit Schedule or Add Station) into calm, titled `.form-card` sections so the eye scans 3–4 short cards instead of 10 loose inputs.
- **Shouting Telemetry**: Never display `Last run: ...` or `Next run: ...` in bold or high-contrast boxes when nothing is wrong; keep routine runtime status in a quiet, softly separated card footer.
