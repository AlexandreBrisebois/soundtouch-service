# Tasks

## 1. Home-only navigation correction

- [x] 1.1 Remove only home Settings and its obsolete hub handler. Preserve speaker Settings, labels, Radio shortcut and full panel unchanged. Verify actual-template module initialization, speaker Radio/back, six-slot/favorite actions and global Music navigation with isolated UI tests, compare speaker-view source to the starting checkout, and document the preserved route.

## 2. Integration evidence

- [x] 2.1 Run the isolated UI suite, available lint/types and strict OpenSpec validation; record passed, failed and unavailable checks. Preserve the known unrelated stale radio delta and archived hardware/phone qualification gaps.

## Evidence

See [verification.md](verification.md). The home-only correction passed 82 isolated UI tests and direct lint/types/spec checks. Required spec tooling and visual browser limitations are recorded, not marked passed. Hardware qualification remains pending.
