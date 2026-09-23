# ADR-0007 — A structured CV, and quality gates the model cannot argue with

- **Status:** Accepted
- **Date:** 2026-09-22
- **Binds:** FR-4, FR-5, FR-6 · **Spine invariants:** AD-11, AD-19, AD-20, AD-26

## Context

The adapted curriculum vitae is the artifact this application exists to produce, and five different components consume it: the claim comparator that checks it for fabrication, the Judge that scores its structure, the review screen that previews it, the in-place editor, and the exporter that renders it to a file.

Nothing said what it *is*. An adversarial review of the architecture constructed the failure directly: a developer implementing the baseline adaptation would reasonably model it as Markdown — it comes out of a language model, it carries prose, it renders to a document. A developer implementing the Ensemble would just as reasonably model it as structured data — the Judge scores "section-header regularity", the claim extractor needs a schema, and the review screen renders bullets individually. Both readings are correct. They are not interchangeable, and the two developers would discover it at integration.

The same review found the general form of this problem across a dozen objects: two units obeying every architectural rule and still unable to exchange data, because each invented its own shape for the same thing.

There is a second issue, about quality rather than shape. Two of the five Judge criteria are not judgments at all. "Factual preservation — zero fabrications tolerated" is a hard requirement with a binary answer, and a scoring criterion is a thing a judge can trade away for a better score elsewhere. The tone contract has the same problem: three of its rules are mechanical — a banned-phrase list, a mean sentence length, no em-dashes in bullets — and mechanical rules checked by a language model are rules checked unreliably.

## Decision

**One owning model per cross-boundary object, a structured document at the centre, and the mechanical rules moved out of the Judge.**

- **Every object that crosses a boundary is defined once**, as a Pydantic model in a named module, and every producer and consumer imports that definition. No parallel dataclass, no dictionary-shaped equivalent, no hand-written TypeScript copy — the front-end types are generated from the API schema. A table in the architecture document names each object and its owning module.
- **The curriculum vitae is structured, not prose.** An ordered list of typed sections: header, summary, experience entries carrying employer, role, dates, technologies and discrete bullets, then education, certifications and languages. Every generator produces one. The claim extractor reads one.
- **Section-header regularity is computed from the structure**, deterministically. It was never a judgment; it was a property, being scored by a model that could be wrong about it.
- **Rendering happens once, at the edge.** The same structured document renders to `.docx` — the default, because it is the most reliably parsed by applicant tracking systems — and to `.pdf`. They cannot disagree, because they have one source.
- **Claim fidelity is a gate, not a criterion.** After any generation, a model performs schema-constrained extraction *only*, and a pure comparator diffs the result against the canonical claim set **in both directions**: a claim in the output but not in the canonical set is a fabrication; a canonical claim marked required and missing from the output is a drop. Either fails. Every candidate is gated **before the Judge sees it**, and the Judge's synthesised output is gated again — a synthesis is a generation like any other, and the first draft of this architecture let it through unchecked.
- **The tone contract is a gate too**, implemented deterministically, and it runs on every recruiter-facing artifact — each Ensemble candidate *and* every drafted open answer, which the first draft left unprotected. The Judge's tone-alignment score measures voice fit above this floor, not compliance with it.
- The canonical claim set, the profile and the voice samples are versioned entities in the encrypted store, not files on disk, and a snapshot records which version produced it.

## Alternatives considered

**Markdown as the interchange format.** Natural output for a language model, trivially renderable, and human-readable in a diff. Rejected: every consumer would have to parse it back into structure, each with its own parser, and the fabrication check would be doing text comparison where it needs set comparison.

**Let each component hold its own shape and convert at the seams.** Rejected: N shapes need N-squared converters, and every one is a place for a field to be silently dropped.

**Keep factual preservation as a Judge criterion, as originally specified.** Rejected on consequence: a scoring criterion is tradeable by construction. A candidate could win on keyword recall and narrative while carrying an invented employer, and the invented employer would reach a real recruiter. The cost of that error is not symmetrical with the others, so it does not belong on the same scale as them.

**Enforce tone by prompt instruction.** What the supporting analysis originally proposed. Rejected for the rules that are mechanical: a denylist and a sentence-length rule are cheap to check exactly and unreliable to check by asking. Prompt guidance remains, for the part that is genuinely a matter of voice.

**Render PDF only, matching the interface mock.** Rejected: `.docx` parses more reliably in applicant tracking systems, which is the audience the whole Ensemble is optimising for. Both are produced; the default changed.

## Consequences

**Good.** The largest class of integration failure available at this scale is closed by a table. Two people can build the baseline adaptation and the Ensemble in parallel and their outputs will fit.

**Good.** Two of the five Judge criteria became exact. The Judge now scores what is genuinely a matter of judgment — keyword recall, narrative coherence, voice — and the binary facts are settled before it runs.

**Good.** A fabrication cannot reach an export. Not because the Judge weighted it heavily, but because the candidate carrying it was discarded before scoring.

**Costly.** Generating structured output is harder than generating prose. Every generation is schema-constrained, which local models handle well but which constrains prompt design, and the extraction step adds a model call to every candidate — real latency against a ninety-second budget.

**Costly.** A gate that regenerates on failure can loop. Both gates are bounded at three attempts, after which the failure surfaces to the user with the offending phrase or claim quoted, rather than retrying forever or shipping the violation quietly.
