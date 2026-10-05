# Roadmap

What is built, what is in progress, what is deferred, and what waits on the author. There are no
dates here.

## Built

Built means implemented, with its tests green in CI; some of its stories are still in review.

- **Epic 1: first run on the user's own machine.** The host companion, the OS keychain, the
  encrypted store, and the checks the app passes before it starts.
- **Epic 2: the morning list.** Job-alert digests read from the user's mailbox, offers
  deduplicated and scored against the CV and criteria, with the cost meter always visible.
- **Epic 3: from an offer to a submitted application.** The adapted CV, the drafted answers and
  the application brief, reviewed by the user, who submits by hand and marks it submitted.
- **Epic 4: the Ensemble.** Three candidates, gates and a Judge, behind `PROPULSE_ENSEMBLE` (off
  by default); the evaluation harness and its CI gate; tracing to a self-hosted Langfuse.
- **Epic 8: the offer finds its own page.** A registry of declared employers, their careers sites
  read overnight from what they publish for machines (GET requests, plus the Workday search,
  a POST, for declared Workday employers only), and each match confirmed by the user.
- **Epic 6: the form fills itself.** A visible browser that reads an employer's form and
  pre-fills it from the frozen package, then stops: employer form hosts only, job boards refused
  by name, walls stopped at, and every failure falling back to the clipboard. Checks on real
  employer forms are still open.

The submit boundary holds: ProPulse has no operation that submits an application
([ADR-0008](docs/adr/0008-visible-browser-pre-fill-and-the-submit-boundary.md)).

## In progress

- **Epic 9: applying is a review and a click.** The best offers generated overnight and
  marked ready to review, clear matches confirmed without a click, answers regenerated without
  redoing the CV, one button that reads the form and then fills it, and a question, "sent?",
  when the filled window closes. The user still reviews, submits on the employer's site, and
  declares every new employer. Next in line.
- **Epic 7: the repository a recruiter opens.** This README and roadmap, the Quickstart, the
  decision records, the personal-data audit and secret scan, and the claims map with the
  coverage badge. Its stories are in progress or in review.

## Deferred

- **Epic 5: the record and the recovery.** The application history with what was sent, the
  audit log viewer, settings and a raisable cost cap, recovery after a crash, export, and
  scheduled clean-up.

## Pending from the author

- **The evaluation run.** The Ensemble against the single prompt, on a corpus of real offers
  ([eval/README.md](eval/README.md)). `PROPULSE_ENSEMBLE` stays off by default until it runs.
- **The dashboard screenshot** for the README, at `docs/img/dashboard.png`.
- **The cross-machine Quickstart check.** A run of [docs/QUICKSTART.md](docs/QUICKSTART.md) on a
  clean Windows 11 machine and a clean macOS 14+ machine.
- **Choose a licence.** Until one is chosen, all rights are reserved.
