# Mission

The detail behind the [north star](../../AGENTS.md#north-star). The purpose, the
users' conditions and the priority order live there and are always loaded; keep
them there, short. Put here what a product or UX trade-off needs beyond that.

## Who it serves and what success feels like

Wisp was built for one family, and then shared with other owners of Bose
SoundTouch homes. Two kinds of user:

- **The household** uses the phone web app (PWA) at home, often half-awake or
  busy. They want a gentle wake-up that replaces harsh phone alarms, pause for
  holidays and sick days, and "run now" for a routine they need early.
- **The power user** wires Wisp into smart-home tools such as Home Assistant
  through the REST API and Swagger docs.

Success feels like music that follows the rhythm of the home: it starts on
time, fades in gently, and "drifts from the first light of morning to the peace
of the night". Wisp is seen once and then forgotten.

## Quality bar

- **Polite:** Wisp checks whether someone is already listening and never
  interrupts them. Ownership is checked before any playback action.
- **Precise:** each routine runs on its own days, times, volume and fade
  durations, per room. A run that fires plays or says clearly why it did not.
- **Invisible and fast:** the UI stays simple, status updates in real time, and
  controls respond quickly on a phone (cached device IPs, WebSocket sync).
- **Safe:** config and state are saved in the background without corrupting
  files. A failed save must not look like success.
- **Honest about hardware:** an accepted request or a readback is not proof of
  audible playback. Say what was observed and what still needs a speaker check.

## Non-goals

- **Not a cloud service.** Wisp is self-hosted; data stays on the home network.
- **Not a general smart-home hub.** It controls SoundTouch speakers. Other
  devices belong to the integrations that call its API.

<!-- Test every line: would it change a decision? If not, cut it. Product facts
     that change often belong in specs. Engineering rules live in engineering.md. -->
