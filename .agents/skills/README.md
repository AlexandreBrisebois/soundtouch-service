# Skills

Load skills on demand only. Hosts with native skill support (Claude Code via the
`.claude/skills` symlink) match on each `SKILL.md` frontmatter `description`. Other
hosts read this index and load a `SKILL.md` by path when its trigger matches.

The frontmatter `description` is the single source of truth for triggers. The
table below is generated from it; never edit the table by hand.

<!-- BEGIN:skills-index (generated: python3 scripts/harness/check.py --write-index) -->
| Skill | Use when (from frontmatter `description`) |
| --- | --- |
| [`dependency-upgrade`](dependency-upgrade/SKILL.md) | Procedure for updating package manifests and lockfiles safely, covering baseline capture, peer-range resolution without force flags, regenerating derived clients, and validating each check independently. Use when a task bumps, adds or removes dependencies. |
| [`designer`](designer/SKILL.md) | Design, change or review anything a user sees or touches, including new screens and flows, UI changes, interaction states, copy, visual style, and accessibility (WCAG 2.2 AA, optional high-contrast AAA). Works design-first with checkable SVG boards and computed token contrast, so good design does not depend on taste. Use whenever a change is user-visible or the user asks for UX/UI design or critique. Not for backend-only work. |
| [`harness-retro`](harness-retro/SKILL.md) | Post-session retrospective that turns observed agent friction into the smallest durable harness fix (script, check, review rule, or prose) and prunes stale instructions. Use after a non-trivial session, a repeated mistake, a verification miss, or when the user asks to improve the agent instructions. |
| [`openspec-apply-change`](openspec-apply-change/SKILL.md) | Implement tasks from an OpenSpec change. Use when the user wants to start implementing, continue implementation, or work through tasks. Also use when the user says "openspec apply", "opsx apply", or "openspec implement". |
| [`openspec-archive-change`](openspec-archive-change/SKILL.md) | Archive a completed OpenSpec change in the experimental workflow. Use when the user wants to finalize and archive a change after implementation is complete. Also use when the user says "openspec archive" or "opsx archive". |
| [`openspec-explore`](openspec-explore/SKILL.md) | Enter OpenSpec explore mode - a thinking partner for exploring ideas, investigating problems, and clarifying requirements in a project that uses OpenSpec. Use when the user wants to think through something before or during an OpenSpec change. Also use when the user says "openspec explore" or "opsx explore". |
| [`openspec-propose`](openspec-propose/SKILL.md) | Propose a new OpenSpec change with all artifacts generated in one step. Use when the user wants to quickly describe what they want to build and get a complete proposal with design, specs, and tasks ready for implementation. Also use when the user says "openspec propose" or "opsx propose". |
| [`openspec-sync-specs`](openspec-sync-specs/SKILL.md) | Sync delta specs from an OpenSpec change to main specs. Use when the user wants to update main specs with changes from a delta spec, without archiving the change. Also use when the user says "openspec sync" or "opsx sync". |
| [`openspec-update-change`](openspec-update-change/SKILL.md) | Update an OpenSpec change by revising its existing planning artifacts and keeping them coherent with one another. Use when the user wants to revise a change's plan, fold new decisions into it, or reconcile its artifacts after an edit. Also use when the user says "openspec update change" or "opsx update". If the user means the openspec update CLI command, which refreshes generated files, run that command instead. Never edits code. |
| [`parallel-work`](parallel-work/SKILL.md) | Run 2+ concurrent writer agents (a swarm, crew or team) on one codebase with wave.py, covering the placement check, the tracer-bullet anchor, file leases, worktrees, worker briefs, slice-only verification, single-lane integration and cleanup, resumable after a break. Use when the user or an approved plan authorizes parallel writers. Not for single-agent edits or read-only fan-out. |
| [`python`](python/SKILL.md) | Write or review Python - project tooling (uv, ruff, pyright or mypy strict), full type annotations with no Any leaks, parsing outside data once into dataclasses or pydantic models, Literal and enum unions with exhaustive match, explicit exceptions, context-managed resources, asyncio without blocking calls, injected time, FastAPI routes as thin edges, and pytest tests that pin behavior. Use for any .py change or Python review. |
| [`review-defects`](review-defects/SKILL.md) | Read-only defect review of a diff (working tree or commit range) for bugs, regressions, broken invariants, data loss and missing guards. Use only when the user asks for a code or defect review. Not for style or design quality; use review-quality for that. |
| [`review-modularity`](review-modularity/SKILL.md) | Measure where parallel agents will collide and decide placement. Mode A checks a planned change or fan-out before editing (placement and ownership table, GO/NO-GO). Mode B audits a diff, area or repository for choke points, hotspots and test monoliths. Use before fanning out writers, when planning a multi-file change, or when asked for a modularity or SRP audit. Read-only. |
| [`review-quality`](review-quality/SKILL.md) | Read-only review of a diff for avoidable complexity, weak or fake tests, duplicate systems, dead code and poor fit with established repository patterns. Use only when the user asks for a quality, slop or maintainability review. Not a bug hunt; use review-defects for that. |
| [`review-spec`](review-spec/SKILL.md) | Read-only review of whether a diff delivers the approved specification, scenario by scenario, with no unrequested scope. Use when the user asks to check a change against its spec, issue or acceptance criteria. Not for code defects or quality. |
| [`review-usability`](review-usability/SKILL.md) | Read-only review of a flow or screen from the point of view of the people who use the app, under their real conditions (interrupted attention, changing plans, one hand busy, someone else finishing the task). Finds blocked tasks, lost work, misleading state and needless decisions, with the smallest fix for each. Use when the user asks for a usability, UX or "would a busy person manage this?" review. Not for producing new designs (use designer) or code defects (use review-defects). |
| [`wisp-calm-ux-designer`](wisp-calm-ux-designer/SKILL.md) | Calm, low-mental-load UX and visual design guide for Wisp's SoundTouch web interface and PWA (app/templates/index.html, app/static/*.css, app/static/*.js). Use this skill whenever auditing, designing, redesigning, or polishing Wisp's UI to ensure it feels serene, effortless, human-centered, and faithful to Wisp's sanctuary mission. |
| [`writing-challenger`](writing-challenger/SKILL.md) | Stress-test project writing before it goes out - strongest objections, a publication premortem (which line becomes the misleading takeaway), and an accusation audit (how a skeptical reader could read it) - anchored in the actual text. Use for announcements, release notes, comparisons, posts and public docs when the author asks for a premortem, objections or a credibility check. Read-only; use writing-editor to apply changes. |
| [`writing-editor`](writing-editor/SKILL.md) | Shape, draft or revise writing about the project (README, docs, ADRs, release notes, changelog entries, announcements, blog posts) while keeping the author's voice and decisions, as the one writer of the canonical draft. Use when the author wants an angle, outline, draft, revision or next step. For checking claims use writing-researcher; for objections and premortems use writing-challenger. |
| [`writing-researcher`](writing-researcher/SKILL.md) | Verify specific claims in project writing (docs, release notes, posts, comparisons) against code, specs, changelogs, measurements and primary sources, and make uncertainty explicit. Use when a material claim needs checking or the author asks for research. Read-only: it never edits the draft; use writing-editor to apply findings. |
<!-- END:skills-index -->

## Writing a skill

- One folder per skill: `.agents/skills/<kebab-name>/SKILL.md`, with `name` equal
  to the folder name.
- The `description` says what the skill does, **when to use it**, and **when not
  to** (naming the sibling skill to use instead). Keep it to 1–3 sentences.
- The body is a procedure, not an essay: numbered steps, imperative verbs,
  exact commands. Link to core rules by anchor instead of restating them.
- Put long references in sibling files and link the one that applies; the agent
  reads only that file.
- Vendored skills (generated by a tool) live here too. Regenerate them with their
  tool; never hand-edit them.
- Then run `python3 scripts/harness/check.py --write-index`.
