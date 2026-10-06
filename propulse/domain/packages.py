"""The package Copy Package freezes (story 3.10A, AD-28): its content, its block, its snapshot.

:class:`PackageContent` is what an application package is made of at the moment it is copied:
the adapted CV (its run key and :class:`CvDocument`), its ``target_language``, the answers
shown to Bruno (his edit when there is one, else the draft) with their field labels, the
Offer's expected field list with its values, and the answer draft's run key when there is one.

:class:`PackageBlock` is the text the browser puts on the clipboard: one ``--- Label ---`` line
then its value per field of the field list, in the list's order, then a last ``--- CV file ---``
block with the CV's host path. A value keeps its line breaks (an answer is multi-line), but a
line of it that reads like a marker (``--- … ---``) gets a leading space, so the block's
structure cannot be forged by a value: the pasted text then differs from the answer by that
space, a change the package page states. Nothing is invented: a field with nothing to fill is
its label and an empty line.

A :class:`PackageSnapshot` is the frozen package, append-only, under one ``package_version`` per
Application counted from 1. :func:`content_equal` tells whether a copy would freeze the same
content as the latest snapshot, which it then reuses: the CV run key, the answers' shown texts,
the field list's source, read, values, references and budgets and the target language are
compared, the CV file's value excepted, since it names the version's own folder.
"""

import re
from collections.abc import Iterable
from typing import Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from propulse.domain.ats import AtsTarget, ExpectedField, FieldKind, is_cv_file
from propulse.domain.cv import CvDocument
from propulse.domain.export import no_line_breaks
from propulse.domain.offers import TargetLanguage

CV_FILE_LABEL: Final = "CV file"
"""The label of the block's last entry: the CV's host path."""
MARKER_TEMPLATE: Final = "--- {label} ---"
MARKER_ESCAPE: Final = " "
_MARKER: Final = re.compile(r"^\s*---.*---\s*$")
_LINE_BREAK: Final = re.compile(r"\r\n|[\r\n\v\f\x85  ]")
_KEY_PATTERN: Final = r"^[0-9a-f]{16}$"


class PackageAnswer(BaseModel):
    """One open question's answer as it is copied: the text shown to Bruno.

    Attributes:
        field: The field's label.
        text: His edit when there is one, else the draft's text, else ``""``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    field: str = Field(min_length=1)
    text: str = ""


class PackageContent(BaseModel):
    """What a package is made of when it is copied.

    Attributes:
        adaptation_run_key: The run key of the adapted CV.
        answers_run_key: The run key of the answer draft merged, or ``None`` without one.
        target_language: The language the CV and answers are written in.
        cv_document: The adapted CV.
        answers: The open questions' shown texts, in the field list's order.
        field_list: The expected field list with its values; its CV file values are the host
            path of the version's ``.docx`` once the version is known, ``""`` before.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    adaptation_run_key: str = Field(pattern=_KEY_PATTERN)
    answers_run_key: str | None = Field(default=None, pattern=_KEY_PATTERN)
    target_language: TargetLanguage
    cv_document: CvDocument
    answers: tuple[PackageAnswer, ...] = ()
    field_list: AtsTarget

    def with_cv_path(self, host_path: str) -> "PackageContent":
        """This content with every CV file field's value set to ``host_path``."""
        path = no_line_breaks(host_path)
        fields = tuple(
            field.model_copy(update={"value": path}) if is_cv_file(field) else field
            for field in self.field_list.fields
        )
        return self.model_copy(
            update={"field_list": self.field_list.model_copy(update={"fields": fields})}
        )


type _FieldKey = tuple[str, FieldKind, str, str | None, int]


def _values(fields: Iterable[ExpectedField]) -> tuple[_FieldKey, ...]:
    """Each field's label, kind, value, reference and budget; a CV file's value is left out."""
    return tuple(
        (
            field.label,
            field.kind,
            "" if is_cv_file(field) else field.value,
            field.reference,
            field.char_budget,
        )
        for field in fields
    )


def _read_of(target: AtsTarget) -> tuple[str, str | None]:
    """Which list a target is: its source and, for an observed one, its read's host.

    Not its time (story 9.5): a re-read that found the same form is the same read in content,
    and its package version is reused.
    """
    return (target.source.value, target.observed_host)


def _shape(fields: Iterable[ExpectedField]) -> tuple[tuple[object, ...], ...]:
    """Each field's label, kind, reference, budget and whether the form set it; no value."""
    return tuple(
        (field.label, field.kind, field.reference, field.char_budget, field.budget_observed)
        for field in fields
    )


def same_read(first: AtsTarget, second: AtsTarget) -> bool:
    """Whether two lists are the same read in content: source, host and fields, values aside.

    A pre-fill types a snapshot frozen against an earlier read of the same form against the
    latest read's controls (story 9.5): their references, labels, kinds and budgets are equal.
    """
    return _read_of(first) == _read_of(second) and _shape(first.fields) == _shape(second.fields)


def content_equal(first: PackageContent, second: PackageContent) -> bool:
    """Whether a copy of ``first`` would freeze the same package as ``second``.

    The CV run key, the answers' labels and shown texts, the field list's source and read host,
    its fields' labels, kinds, values (the CV file's excepted), references and budgets (and
    whether the form set them), and the target language are compared; nothing else. The read is
    compared by content, not by its time (story 9.5): a press that read an unchanged form
    again reuses the version.
    """
    return (
        first.adaptation_run_key == second.adaptation_run_key
        and first.target_language == second.target_language
        and [(a.field, a.text) for a in first.answers]
        == [(a.field, a.text) for a in second.answers]
        and _read_of(first.field_list) == _read_of(second.field_list)
        and _values(first.field_list.fields) == _values(second.field_list.fields)
        and _shape(first.field_list.fields) == _shape(second.field_list.fields)
    )


def _escaped(value: str) -> str:
    """``value`` with each line break as a newline and each marker-like line led by a space."""
    lines = _LINE_BREAK.sub("\n", value).split("\n")
    return "\n".join(MARKER_ESCAPE + line if _MARKER.match(line) else line for line in lines)


class BlockEntry(BaseModel):
    """One labelled value of the block.

    Attributes:
        label: The field's label.
        value: What is pasted into it, escaped.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    value: str


class PackageBlock(BaseModel):
    """The labelled block copied into an application form (AD-15, story 3.10A).

    A line of a value that reads like a marker (``--- … ---``) is copied with a leading space,
    so the pasted text differs from the answer by that space; the package page says so.

    Attributes:
        entries: One per field of the field list, in its order, then the CV file.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    entries: tuple[BlockEntry, ...]

    @classmethod
    def of(
        cls, field_list: AtsTarget, answers: Iterable[PackageAnswer], cv_host_path: str
    ) -> "PackageBlock":
        """The block of ``field_list``, each open question answered by its shown text.

        Args:
            field_list: The expected field list, with its identity, contact and link values.
            answers: The shown answers, by field label; an open question without one is empty.
            cv_host_path: The host path of the version's ``.docx``: every CV file field's value
                and the last entry's.
        """
        texts = {answer.field: answer.text for answer in answers}
        path = no_line_breaks(cv_host_path)

        def value(field: ExpectedField) -> str:
            if is_cv_file(field):
                return path
            if field.kind is FieldKind.OPEN_QUESTION:
                return texts.get(field.label, "")
            return field.value

        entries = tuple(
            BlockEntry(label=no_line_breaks(field.label), value=_escaped(value(field)))
            for field in field_list.fields
        )
        return cls(entries=(*entries, BlockEntry(label=CV_FILE_LABEL, value=_escaped(path))))

    def text(self) -> str:
        """The block: ``--- Label ---`` then the value, entry by entry, the CV file last."""
        return "\n".join(
            f"{MARKER_TEMPLATE.format(label=entry.label)}\n{entry.value}" for entry in self.entries
        )


class NewPackageSnapshot(PackageContent):
    """A frozen package before the store dates it.

    Attributes:
        application_id: The Application it was copied for.
        offer_id: Its Offer.
        package_version: Its version, from 1 per Application.
        block: The block's text, as copied.
        docx_host_path: The version's ``.docx``, on the host.
        docx_hash: That file's short hash when written.
        pdf_host_path: The version's ``.pdf``, on the host.
        pdf_hash: That file's short hash when written.
    """

    application_id: UUID
    offer_id: UUID
    package_version: int = Field(ge=1)
    block: str
    docx_host_path: str
    docx_hash: str
    pdf_host_path: str
    pdf_hash: str


class PackageSnapshot(NewPackageSnapshot):
    """A stored, immutable package snapshot.

    Attributes:
        created_at: When it was frozen; UTC ISO-8601 with a trailing ``Z``.
    """

    created_at: str
