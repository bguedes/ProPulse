"""The observed field list (story 6.4): every rule of the conversion, one table per rule."""

import pytest

from propulse.domain.answers import MAX_EDIT_LENGTH
from propulse.domain.ats import (
    CHOICE_BUDGET,
    FACT_BUDGET,
    LONG_ANSWER_BUDGET,
    SHORT_ANSWER_BUDGET,
    AtsType,
    Confidence,
    FieldKind,
    ValueSlot,
)
from propulse.domain.driver import (
    MAX_LABEL_LENGTH,
    ControlKind,
    DriverStatus,
    ObservedControl,
    ObservedForm,
    WidgetRole,
)
from propulse.domain.observed_fields import clean_label, is_question, normalised, observed_target

AT = "2026-10-05T08:00:00.000Z"


def _control(
    label: str,
    kind: ControlKind = ControlKind.TEXT,
    *,
    reference: str | None = None,
    maxlength: int | None = None,
    required: bool = False,
    group: str | None = None,
    group_label: str | None = None,
    widget: WidgetRole | None = None,
) -> ObservedControl:
    return ObservedControl(
        reference=reference or f"input|id|{abs(hash((label, kind, group)))}",
        label=label,
        kind=kind,
        maxlength=maxlength,
        required=required,
        group=group,
        group_label=group_label,
        widget=widget,
    )


def _target(*controls: ObservedControl) -> list[tuple[str, FieldKind, ValueSlot | None]]:
    form = ObservedForm(host="jobs.lever.co", status=DriverStatus.OK, controls=controls)
    target = observed_target(form, AtsType.LEVER, AT)
    return [(field.label, field.kind, field.slot) for field in target.fields]


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    [
        ("  First   name \n *", "First name"),
        ("Email (required)", "Email"),
        ("Téléphone (Obligatoire)", "Téléphone"),
        ("Why us? *", "Why us?"),
        ("x" * 600, "x" * MAX_LABEL_LENGTH),
    ],
)
def test_labels_are_collapsed_and_lose_their_required_marker(raw: str, cleaned: str) -> None:
    assert clean_label(raw) == cleaned


def test_normalisation_folds_case_accents_and_punctuation() -> None:
    assert normalised("Adresse E-mail") == "adresse e mail"
    assert normalised("Prénom") == "prenom"
    assert normalised("Resume / CV") == normalised("resume/cv")


@pytest.mark.parametrize(
    ("label", "kind", "slot"),
    [
        ("First name", FieldKind.IDENTITY, ValueSlot.FIRST_NAME),
        ("Given name", FieldKind.IDENTITY, ValueSlot.FIRST_NAME),
        ("Prénom", FieldKind.IDENTITY, ValueSlot.FIRST_NAME),
        ("Nom de famille", FieldKind.IDENTITY, ValueSlot.LAST_NAME),
        ("Surname", FieldKind.IDENTITY, ValueSlot.LAST_NAME),
        ("Name", FieldKind.IDENTITY, ValueSlot.FULL_NAME),
        ("Nom et prénom", FieldKind.IDENTITY, ValueSlot.FULL_NAME),
        ("E-mail", FieldKind.CONTACT, ValueSlot.EMAIL),
        ("Courriel", FieldKind.CONTACT, ValueSlot.EMAIL),
        ("Numéro de téléphone", FieldKind.CONTACT, ValueSlot.PHONE),
        ("Mobile", FieldKind.CONTACT, ValueSlot.PHONE),
        ("Profil LinkedIn", FieldKind.LINK, ValueSlot.LINKEDIN),
        ("LinkedIn URL", FieldKind.LINK, ValueSlot.LINKEDIN),
    ],
)
def test_the_synonym_table_matches_exactly(label: str, kind: FieldKind, slot: ValueSlot) -> None:
    assert _target(_control(label)) == [(label, kind, slot)]


@pytest.mark.parametrize("label", ["First name of your manager", "Your e-mail please", "Nickname"])
def test_near_synonyms_are_never_matched(label: str) -> None:
    assert _target(_control(label))[0][2] is None


@pytest.mark.parametrize(
    ("control", "kind", "slot"),
    [
        (_control("Work address", ControlKind.EMAIL), FieldKind.CONTACT, ValueSlot.EMAIL),
        (_control("Reach me on", ControlKind.TEL), FieldKind.CONTACT, ValueSlot.PHONE),
        (_control("Anything else", ControlKind.URL), FieldKind.LINK, None),
        (_control("GitHub profile"), FieldKind.LINK, None),
        (_control("Personal website"), FieldKind.LINK, None),
        (_control("Your LinkedIn account"), FieldKind.LINK, ValueSlot.LINKEDIN),
        (_control("Resume", ControlKind.FILE), FieldKind.FILE, ValueSlot.CV_FILE),
        (_control("Curriculum vitae", ControlKind.FILE), FieldKind.FILE, ValueSlot.CV_FILE),
        (_control("CV", ControlKind.FILE), FieldKind.FILE, ValueSlot.CV_FILE),
        (_control("Cover letter", ControlKind.FILE), FieldKind.FILE, None),
        (_control("Resume"), FieldKind.FACT, None),
        (_control("Country", ControlKind.SELECT), FieldKind.CHOICE, None),
        (_control("Location", ControlKind.CUSTOM), FieldKind.CHOICE, None),
        (_control("Email", ControlKind.SELECT), FieldKind.CHOICE, None),
        (_control("Anything to add", ControlKind.TEXTAREA), FieldKind.OPEN_QUESTION, None),
        (_control("Why us?"), FieldKind.OPEN_QUESTION, None),
        (_control("Describe your best project"), FieldKind.OPEN_QUESTION, None),
        (_control("Tell us about yourself"), FieldKind.OPEN_QUESTION, None),
        (_control("Parlez-nous de vous"), FieldKind.OPEN_QUESTION, None),
        (_control("Décrivez un projet"), FieldKind.OPEN_QUESTION, None),
        (_control("Quelles sont vos attentes"), FieldKind.OPEN_QUESTION, None),
        (_control("Whyever not", ControlKind.TEXT), FieldKind.FACT, None),
        (_control("Salary expectation"), FieldKind.FACT, None),
        (_control("Notice period", ControlKind.NUMBER), FieldKind.FACT, None),
        (_control("Why now?", ControlKind.NUMBER), FieldKind.FACT, None),
        (_control("Start date", ControlKind.DATE), FieldKind.FACT, None),
        (_control("Other", ControlKind.OTHER), FieldKind.FACT, None),
    ],
)
def test_each_kind_rule(control: ObservedControl, kind: FieldKind, slot: ValueSlot | None) -> None:
    assert _target(control)[0][1:] == (kind, slot)


def test_question_openers_are_whole_words() -> None:
    assert is_question("How did you hear about us")
    assert not is_question("Howard's reference")
    assert is_question("Anything else?")


def test_a_radio_group_is_one_choice_named_by_its_legend() -> None:
    controls = (
        _control("Contract: Permanent", ControlKind.RADIO, group="c", group_label="Contract"),
        _control("Contract: Interim", ControlKind.RADIO, group="c", group_label="Contract"),
    )
    form = ObservedForm(host="h", status=DriverStatus.OK, controls=controls)
    field = observed_target(form, AtsType.ASHBY, AT).fields
    assert [(f.label, f.kind, f.reference) for f in field] == [
        ("Contract", FieldKind.CHOICE, controls[0].reference)
    ]


def test_a_group_without_a_name_joins_its_options_labels() -> None:
    assert _target(
        _control("Yes", ControlKind.RADIO, group="r"),
        _control("No", ControlKind.RADIO, group="r"),
        _control("Red", ControlKind.CHECKBOX, group="colour", required=True),
        _control("Blue", ControlKind.CHECKBOX, group="colour"),
    ) == [
        ("Unlabelled choice: Yes / No", FieldKind.CHOICE, None),
        ("Red / Blue", FieldKind.CHOICE, None),
    ]


def test_a_lone_checkbox_keeps_its_own_label() -> None:
    assert _target(
        _control("Agreed: I agree", ControlKind.CHECKBOX, group="ok", group_label="Agreed")
    ) == [("Agreed: I agree", FieldKind.CHOICE, None)]


def test_unnamed_radios_stay_separate() -> None:
    assert len(_target(_control("A", ControlKind.RADIO), _control("B", ControlKind.RADIO))) == 2


def test_a_group_required_when_any_member_is() -> None:
    controls = (
        _control("Yes", ControlKind.RADIO, group="r"),
        _control("No", ControlKind.RADIO, group="r", required=True),
    )
    form = ObservedForm(host="h", status=DriverStatus.OK, controls=controls)
    assert observed_target(form, AtsType.LEVER, AT).fields[0].required is True


@pytest.mark.parametrize(
    ("control", "kind"),
    [
        (_control("", ControlKind.TEXTAREA), FieldKind.FACT),
        (_control("", ControlKind.EMAIL), FieldKind.FACT),
        (_control("  *", ControlKind.TEXT), FieldKind.FACT),
        (_control("", ControlKind.SELECT), FieldKind.CHOICE),
        (_control("", ControlKind.FILE), FieldKind.FILE),
    ],
)
def test_an_unlabelled_field_is_uncertain_and_never_drafted(
    control: ObservedControl, kind: FieldKind
) -> None:
    form = ObservedForm(host="h", status=DriverStatus.OK, controls=(control,))
    field = observed_target(form, AtsType.LEVER, AT).fields[0]
    assert (field.label, field.kind, field.uncertain, field.slot) == (
        "Unlabelled field 1",
        kind,
        True,
        None,
    )


def test_duplicates_are_numbered_in_document_order() -> None:
    labels = [
        label
        for label, _, _ in _target(
            _control("Link", reference="input|id|a"),
            _control("", reference="input|id|b"),
            _control("Link", reference="input|id|c"),
            _control("", reference="input|id|d"),
            _control("Link", reference="input|id|e"),
            _control("Link (2)", reference="input|id|f"),
        )
    ]
    assert labels == [
        "Link",
        "Unlabelled field 1",
        "Link (2)",
        "Unlabelled field 2",
        "Link (3)",
        "Link (2) (2)",
    ]
    assert len(set(labels)) == len(labels)


def test_a_duplicate_keeps_its_kind_and_slot() -> None:
    assert _target(
        _control("Email", ControlKind.EMAIL, reference="input|id|a"),
        _control("Email", ControlKind.TEXT, reference="input|id|b"),
    ) == [
        ("Email", FieldKind.CONTACT, ValueSlot.EMAIL),
        ("Email (2)", FieldKind.CONTACT, ValueSlot.EMAIL),
    ]


@pytest.mark.parametrize(
    ("control", "budget"),
    [
        (_control("Why us?", maxlength=300), 300),
        (_control("Why us?", maxlength=0), SHORT_ANSWER_BUDGET),
        (_control("Why us?"), SHORT_ANSWER_BUDGET),
        (_control("Tell us more", ControlKind.TEXTAREA), LONG_ANSWER_BUDGET),
        (_control("Country", ControlKind.SELECT), CHOICE_BUDGET),
        (_control("Salary"), FACT_BUDGET),
        (_control("First name", maxlength=40), 40),
    ],
)
def test_budgets(control: ObservedControl, budget: int) -> None:
    form = ObservedForm(host="h", status=DriverStatus.OK, controls=(control,))
    assert observed_target(form, AtsType.LEVER, AT).fields[0].char_budget == budget


def test_passwords_are_dropped() -> None:
    assert _target(_control("Password", ControlKind.PASSWORD), _control("Name")) == [
        ("Name", FieldKind.IDENTITY, ValueSlot.FULL_NAME)
    ]


def test_the_target_is_observed_throughout() -> None:
    form = ObservedForm(
        host="jobs.lever.co", status=DriverStatus.OK, controls=(_control("Why us?"),)
    )
    target = observed_target(form, AtsType.LEVER, AT)
    assert target.source is Confidence.OBSERVED
    assert target.recognised is True
    assert (target.observed_host, target.observed_at) == ("jobs.lever.co", AT)
    assert all(field.confidence is Confidence.OBSERVED for field in target.fields)
    assert all(field.uncertain is False for field in target.fields)


def test_no_control_gives_no_field() -> None:
    assert _target() == []


# ------------------------------------------------------------------ the review folds (6.4)


@pytest.mark.parametrize(
    "label",
    [
        "Referrer email",
        "Email of your manager",
        "Référent : téléphone",
        "Recommandé par (e-mail)",
        "Emergency contact phone",
        "Contact person email",
        "Personne à contacter : téléphone",
        "Téléphone en cas d'urgence",
        "Parrain",
    ],
)
@pytest.mark.parametrize("kind", [ControlKind.EMAIL, ControlKind.TEL])
def test_another_persons_email_or_phone_never_takes_the_users(
    label: str, kind: ControlKind
) -> None:
    assert _target(_control(label, kind)) == [(label, FieldKind.FACT, None)]


@pytest.mark.parametrize(
    ("control", "slot"),
    [
        (_control("Contact email", ControlKind.EMAIL), ValueSlot.EMAIL),
        (_control("Contact phone", ControlKind.TEL), ValueSlot.PHONE),
    ],
)
def test_contact_alone_still_means_the_users_own_value(
    control: ObservedControl, slot: ValueSlot
) -> None:
    assert _target(control)[0][1:] == (FieldKind.CONTACT, slot)


@pytest.mark.parametrize(
    ("control", "slot"),
    [
        (_control("Profil LinkedIn (URL complète)", ControlKind.URL), ValueSlot.LINKEDIN),
        (_control("Your LinkedIn page"), ValueSlot.LINKEDIN),
        (_control("GitHub", ControlKind.URL), None),
    ],
)
def test_a_link_naming_linkedin_takes_the_linkedin_value(
    control: ObservedControl, slot: ValueSlot | None
) -> None:
    assert _target(control)[0][1:] == (FieldKind.LINK, slot)


@pytest.mark.parametrize(
    ("controls", "slots"),
    [
        ((_control("Upload your résumé", ControlKind.FILE),), [ValueSlot.CV_FILE]),
        ((_control("CV (PDF)", ControlKind.FILE),), [ValueSlot.CV_FILE]),
        ((_control("Curriculum", ControlKind.FILE),), [ValueSlot.CV_FILE]),
        ((_control("Attachment", ControlKind.FILE),), [ValueSlot.CV_FILE]),
        ((_control("Cover letter", ControlKind.FILE),), [None]),
        ((_control("Lettre de motivation", ControlKind.FILE),), [None]),
        ((_control("Motivation CV", ControlKind.FILE),), [None]),
        (
            (
                _control("Attachment", ControlKind.FILE, reference="input|id|a"),
                _control("Other attachment", ControlKind.FILE, reference="input|id|b"),
            ),
            [None, None],
        ),
    ],
)
def test_a_file_field_takes_the_cv_by_its_words_or_alone(
    controls: tuple[ObservedControl, ...], slots: list[ValueSlot | None]
) -> None:
    assert [slot for _, _, slot in _target(*controls)] == slots


@pytest.mark.parametrize(
    ("control", "kind"),
    [
        (_control("Why do you want to work at GitHub?"), FieldKind.OPEN_QUESTION),
        (_control("What is your LinkedIn story"), FieldKind.OPEN_QUESTION),
        (_control("Your portfolio", ControlKind.TEXTAREA), FieldKind.OPEN_QUESTION),
        (_control("Portfolio"), FieldKind.LINK),
    ],
)
def test_the_link_words_never_turn_a_question_into_a_link(
    control: ObservedControl, kind: FieldKind
) -> None:
    assert _target(control)[0][1] is kind


@pytest.mark.parametrize(
    ("widget", "label", "kind"),
    [
        (WidgetRole.TEXTBOX, "Tell us about a project", FieldKind.OPEN_QUESTION),
        (WidgetRole.EDITABLE, "Anything to add", FieldKind.OPEN_QUESTION),
        (WidgetRole.TEXTBOX, "Salary expectation", FieldKind.FACT),
        (WidgetRole.EDITABLE, "Ville", FieldKind.FACT),
        (WidgetRole.COMBOBOX, "Country", FieldKind.CHOICE),
        (WidgetRole.LISTBOX, "Skills", FieldKind.CHOICE),
        (WidgetRole.SWITCH, "Remote", FieldKind.CHOICE),
    ],
)
def test_custom_widgets_by_their_role(widget: WidgetRole, label: str, kind: FieldKind) -> None:
    assert _target(_control(label, ControlKind.CUSTOM, widget=widget))[0][1] is kind


def test_custom_radios_are_one_choice_through_their_radiogroup() -> None:
    radios = (
        _control(
            "Yes",
            ControlKind.CUSTOM,
            widget=WidgetRole.RADIO,
            group="relocate",
            group_label="Open to relocating?",
            reference="custom|nth|0",
        ),
        _control(
            "No",
            ControlKind.CUSTOM,
            widget=WidgetRole.RADIO,
            group="relocate",
            group_label="Open to relocating?",
            reference="custom|nth|1",
        ),
    )
    assert _target(*radios) == [("Open to relocating?", FieldKind.CHOICE, None)]


def test_unnamed_radios_sharing_a_legend_are_grouped() -> None:
    radios = (
        _control(
            "Contract: Yes", ControlKind.RADIO, group_label="Contract", reference="input|nth|0"
        ),
        _control(
            "Contract: No", ControlKind.RADIO, group_label="Contract", reference="input|nth|1"
        ),
    )
    assert _target(*radios) == [("Contract", FieldKind.CHOICE, None)]


def test_a_radio_group_without_a_question_is_uncertain_never_yes_no_alone() -> None:
    controls = (
        _control("Yes", ControlKind.RADIO, group="q1", reference="input|nth|0"),
        _control("No", ControlKind.RADIO, group="q1", reference="input|nth|1"),
    )
    form = ObservedForm(host="h", status=DriverStatus.OK, controls=controls)
    field = observed_target(form, AtsType.LEVER, AT).fields[0]
    assert (field.label, field.kind, field.uncertain) == (
        "Unlabelled choice: Yes / No",
        FieldKind.CHOICE,
        True,
    )


@pytest.mark.parametrize(
    ("maxlength", "budget", "observed"),
    [(300, 300, True), (10_000_000, MAX_EDIT_LENGTH, True), (None, 500, False), (0, 500, False)],
)
def test_budgets_are_clamped_and_say_whether_the_form_set_them(
    maxlength: int | None, budget: int, observed: bool
) -> None:
    form = ObservedForm(
        host="h", status=DriverStatus.OK, controls=(_control("Why us?", maxlength=maxlength),)
    )
    field = observed_target(form, AtsType.LEVER, AT).fields[0]
    assert (field.char_budget, field.budget_observed) == (budget, observed)


def test_what_is_stored_of_a_read_is_its_controls_alone() -> None:
    from propulse.domain.driver import SubmitControl, SubmitKind, WallMarker
    from propulse.domain.observed_fields import stored_form

    form = ObservedForm(
        host="h",
        status=DriverStatus.OK,
        controls=(_control("Why us?"),),
        submit_controls=(SubmitControl(label="Send", kind=SubmitKind.BUTTON),),
        remedy="a remedy",
        wall_markers=(WallMarker.CAPTCHA_ON_SUBMIT,),
        page_url="https://jobs.lever.co/acme/1?token=x",
    )
    kept = stored_form(form)
    assert kept.controls == form.controls
    assert (kept.submit_controls, kept.remedy, kept.wall_markers, kept.page_url) == (
        (),
        None,
        (),
        None,
    )
