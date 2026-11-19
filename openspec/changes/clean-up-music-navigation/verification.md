# Verification — 2026-11-02 UTC

## Final scope and local result

The user clarified: speaker Settings is important because it lists what is set to each button. The final change removes ONLY home Settings below the speaker list and the obsolete btn-hub-stations handler. All earlier speaker-level edits made by this task were restored. The entire speaker view, app/static/presets.js, app/static/styles.css and tests/test_presets_ui.py were compared to HEAD and match exactly. No unrelated work was reset or overwritten.

Preserved route: **Speakers > [speaker] > Settings > Music libraries & speaker buttons**. The existing panel retains six current numbered assignments, Wisp favorites, connected-source browsing, scheduling, quiet tests, reviewed assignment and Close/focus behavior. The speaker Settings label and Radio library shortcut remain unchanged. Music > Radio / Music Libraries also remains available.

Initial clean main was 27425424a82d47763d220bfc9e193f07602c11f1, verified against GitHub main through the connector. All changes remain local and uncommitted; no deployment, commit, push, tag, canonical spec sync or archive.

## Passed after scope correction

- `PYTHONDONTWRITEBYTECODE=1 .venv/bin/pytest -q -p no:cacheprovider tests/test_presets_ui.py tests/test_stations_ui.py tests/test_playback_ui.py tests/test_music_ui.py`: **82 passed**. Autouse fixtures forbid live network, discovery and WebSockets.
- Synthetic DOM integration loads three UI modules against actual template IDs, checks preserved Settings opening, six slots/current names, favorite actions, Close/focus, speaker Radio/back and global Music/Radio/back/library/Speakers routes, with read-only requests.
- Whole speaker-view source, preset implementation, Settings CSS and preset tests match HEAD exactly.
- `.venv/bin/ruff check --no-cache app tests`.
- `.venv/bin/mypy --cache-dir /tmp/wisp-nav-mypy`: 22 source files.
- `node --check app/static/stations.js`; inline-script syntax checked by UI suite.
- `openspec validate clean-up-music-navigation --strict --no-interactive` under installed CLI 1.15.0.
- `git diff --check`.

## Other check results and limitations

- Earlier in this session `.venv/bin/python -m pip check` passed, as did JavaScript syntax for presets.js/music.js. Dependencies and those implementations are unchanged by the final correction.
- Required `.venv/bin/pre-commit run --all-files`: Ruff/MyPy passed, OpenSpec hook failed its version precondition. `task spec:check` requires 1.14.3; installed CLI is 1.15.0. No pin changed.
- Direct aggregate strict validation under 1.15.0 reported **13 passed, 1 failed**. The pre-existing unrelated use-wisp-radio-playback delta omits current assignment, legacy configuration and Music navigation scenarios; left untouched. The final home-only delta passes strict validation.
- Visual browser validation is blocked, not passed. Attempting `python3 -m http.server 9147 --bind 127.0.0.1 --directory /tmp/wisp-navigation-fixture` failed at bind with `PermissionError: [Errno 1] Operation not permitted`. The fixture server did not start. No retry, alternate route or permission bypass attempted. This was a sandbox restriction, not an auto-review rejection. Synthetic DOM checks pass; browser layout is unverified.

## Not run / qualification retained

No production tests, Wisp startup, live discovery, playback, physical presets or native registration/removal. No full backend/container/dependency-audit rerun for this home-only shell change. Existing archived shared-music tasks 7.3–7.5 remain pending, including hardware/audibility and physical-phone review. Synthetic evidence does not qualify them.
