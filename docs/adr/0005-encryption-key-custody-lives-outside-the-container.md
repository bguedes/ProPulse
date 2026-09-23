# ADR-0005 — Encryption key custody lives on the host, outside the container

- **Status:** Accepted
- **Date:** 2026-09-22
- **Binds:** FR-13 · **Spine invariants:** AD-14, AD-22, AD-25

## Context

Two requirements were written independently and are, taken literally, incompatible.

The privacy requirement says all user data is encrypted at rest, that the encryption key is derived from the operating system keychain — Keychain on macOS, Credential Manager on Windows — that it is never stored in a file, and that the application refuses to start rather than falling back to plaintext if the keychain is unavailable.

The deployment requirement says the application runs from a local Docker Compose file, on both platforms, with a `docker compose up` quickstart.

A Linux container cannot reach the macOS Keychain or the Windows Credential Manager. Those are host operating system services, and the container is a different operating system. Neither document noticed; the conflict surfaced only when the architecture tried to satisfy both at once.

There is a second, quieter version of the same problem. Alembic's generated migration environment builds its own database engine from a connection string. Against an encrypted database that engine has no key, so on a fresh file it silently creates a **plaintext** database and on an existing one it fails with a misleading error. The very requirement that forbids a plaintext fallback ships with a tool that creates one by default.

## Decision

**Key custody is a host-side responsibility, held by a launcher that is the only component permitted to touch a keychain.**

- A small `launcher` package runs natively on the host. It is the only code in the project allowed to import the keychain library.
- It owns an exhaustive, closed inventory of secrets — the database key, the mailbox password, the cloud API key — each a single named keychain item, and passes them to the container in its process environment at start. There is no "environment file *or* keychain" choice anywhere in the project; the non-secret configuration file carries no secrets and its example ships with no values.
- Inside the container, a connection-event listener issues the keying pragma as the **first statement on every pooled connection**, on the single engine that every session and every migration shares.
- **Migrations run in-process at application boot**, before the API accepts a request, on that same keyed engine. The migration environment never constructs an engine of its own, and there is no separate migration command in the quickstart that could run unkeyed. A continuous-integration check asserts a single migration head.
- A bare `docker compose up` without the key **fails fast with a named remedy**. It never generates a key. It never falls back to plaintext.
- There is **one key for the whole database and no per-blob keys.** The thirty-day purge of discarded work hard-deletes rows and blobs; it does not rotate anything.
- The port binds to loopback only. The application has no login screen *because* it is unreachable from another host — those are one decision, and changing the binding requires adding authentication in the same change.

## Alternatives considered

**Run the backend natively on the host and drop containers.** Solves key access cleanly. Rejected: cross-platform parity across Windows and macOS is a first-release requirement, and Compose is the mechanism that delivers it. It would also have cost the credible one-command quickstart the repository needs.

**Store the key in a file the container mounts.** The common workaround. Rejected outright: it violates the requirement in its exact words, and a key file sitting next to the encrypted database it opens is a rounding error away from no encryption at all.

**Derive the key from a passphrase typed at each start.** Honest and secure. Rejected on use: this is a tool for a morning routine, and a product designed to remove friction cannot open with a password prompt. Kept as a documented fallback for a machine with no working keychain.

**A host-side agent process serving the key over a local socket.** More secure than an environment variable, because the key never sits in the container's inspectable environment. Rejected as disproportionate for the stated threat model, at the cost of a long-running background process to install, supervise and explain in the quickstart.

## Consequences

**Good.** Both requirements are satisfied in their literal form. The keychain is genuinely the root of trust, no key touches the disk, and the plaintext path is not merely discouraged but absent — including through the migration tool, which is where it would otherwise have reappeared.

**Good.** The secret inventory is a table with three rows. There is no ambiguity about where any credential lives.

**Costly.** The supported entry point is the launcher, not `docker compose up` directly. The quickstart in the public README has to explain why, which is a small tax on first impressions — though the explanation is itself a reasonable thing for a reader to see.

**Explicitly bounded.** The threat model is compromise of the disk or a backup: a stolen laptop, a copied drive, a synced folder. A local attacker already running as the user can read the key out of the container's environment. That is not defended against, it is stated, and it is the honest boundary for a single-user application on a personal machine. Pretending otherwise would be security theatre.
