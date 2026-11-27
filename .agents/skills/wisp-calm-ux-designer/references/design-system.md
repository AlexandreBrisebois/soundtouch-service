# Wisp Sanctuary Design System

## 1. Color Palette (Warm Linen & Accessible Sage)

| Token | Value | Purpose |
|---|---|---|
| `--bg` | `#F8F5F0` | Warm linen canvas — soft on morning/night eyes |
| `--surface` | `#FFFFFF` | Elevated cards, sheets, form groups |
| `--surface-2` | `#F2EFEA` | Soft stone recess for quiet footers, steppers, segmented tracks |
| `--primary` | `#4F7870` | Deep calm sage — primary actions, active toggles (WCAG AA compliant with white text) |
| `--primary-lt` | `#E6F0ED` | Soft sage tint — active dock pill, secondary buttons, playing card tint |
| `--primary-dk` | `#3A5C55` | Deepest sage — text on `--primary-lt`, focus outlines |
| `--text` | `#1C1917` | Warm charcoal — primary titles & inputs |
| `--text-muted` | `#6B6560` | Warm stone — subtitles, quiet metadata, labels |
| `--border` | `rgba(28, 25, 23, 0.12)` | Hairline organic card divider |
| `--control-border` | `#76716B` | Interactive input/button boundary (4.83:1 on white, ≥3:1 SC 1.4.11) |
| `--dot-on` | `#047857` | Living emerald pulse for active playback (5.48:1 on white, ≥3:1 SC 1.4.11) |
| `--dot-off` | `#76716B` | Quiet stone dot for standby/idle (≥3:1 non-text contrast) |
| `--paused` | `#475569` | Cool slate for paused badges (6.92:1 on `--paused-bg`) |
| `--paused-bg` | `#F1F5F9` | Quiet slate surface for paused cards |
| `--danger` | `#B42318` | Restrained warm crimson for destructive/all-off actions (5.91:1 on `--danger-lt`, 6.57:1 on white) |
| `--danger-lt` | `#FDF0EF` | Soft blush tint for calm destructive buttons |

## 2. Elevation & Radii

- `--radius-sm: 10px` — Buttons, inputs, pills, quiet status strips
- `--radius: 16px` — Speaker cards, schedule cards, form cards, action bars
- `--radius-lg: 22px` — Bottom sheets
- `--shadow: 0 1px 3px rgba(28, 25, 23, 0.04), 0 4px 16px rgba(28, 25, 23, 0.04)`
- `--shadow-lg: 0 8px 32px rgba(28, 25, 23, 0.12)`

## 3. Typography & Hierarchy

- Font stack: `'Inter', system-ui, -apple-system, sans-serif`
- Page title (`.header-title`): `22px–26px`, weight `700`, `-0.5px` tracking
- Card title (`.speaker-name`, `.schedule-name`): `15px–16px`, weight `600`
- Secondary metadata (`.speaker-status`, `.schedule-meta`): `13px`, `--text-muted`, `1.5` line-height
- Quiet telemetry footer (`.schedule-runtime`, `#detail-operation`): `11.5px–12px`, `--text-muted`, tucked cleanly at the bottom of the card on `--surface-2` or separated by a hairline `--border`.
- Form section labels (`.form-card-title` / `.form-label`): `11px`, uppercase, `0.7px` tracking, weight `600`, `--text-muted`.

## 4. Component Anatomy

### Speaker Card (Hub)
- Left: `.status-dot` (`on` pulses gently; `off` rests quietly).
- Center: Room name, concise status (`Standby` or `Playing · Source · Vol%`), compact `.schedule-badge`.
- Right: Subtle `.chevron`.
- Playing state: Soft sage-tinted left accent (`3.5px solid var(--dot-on)`) and subtle warm tint.

### Schedule Card (Speaker Detail)
- Top: Routine name + optional `Paused` pill.
- Middle: Human summary (`Weekdays · 06:15–07:30 · Vol 10 · Preset 1`).
- Quiet Runtime Strip (`.schedule-runtime`): Separated by a hairline top border, muted small type.
- Bottom Action Row: Prominent `Pause` / `Resume` button + quiet `···` overflow button.

### Grouped Form Cards (`.form-card`)
Group form inputs into 3–4 calm cards:
1. **Routine & Days** — Name + quick day chips + circular day pills.
2. **Timing** — On Time + Fade-out Start Time + helpful one-line note.
3. **Music** — Source selector + conditional source picker.
4. **Volume & Fades** — Slider + Fade In / Fade Out steppers.

### Frosted Phone Dock (`.phone-dock`)
- Fixed bottom bar (`rgba(255, 255, 255, 0.92)` + `backdrop-filter: blur(12px)`).
- Two balanced tabs (`Speakers`, `Music`) with clean `20px` stroke icons + text labels.
- Active tab (`aria-current="page"`) gets `--primary-lt` pill background and `--primary-dk` ink.

### Segmented Control (`.music-destinations`)
- Track in `--surface-2` with `4px` padding and `--radius` corners.
- Buttons fill evenly (`flex: 1`) with clean white active pill and subtle shadow.
