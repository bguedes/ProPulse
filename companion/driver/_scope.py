"""Which part of the page is the application form (story 6.4): read-only, by locators only.

A careers page carries more than its form: a search box in the header, a newsletter sign-up, a
cookie banner. A read lists only the controls of the application form:

- the ``<form>`` that holds submit-like controls, the one with the most controls when several
  do (a newsletter form has a submit button too);
- failing that, the ``<form>`` with the most controls;
- failing that, ``<main>``;
- failing that, the whole page.

Membership is one XPath count per control: a form is named by how many forms precede it, so
no script is run. A control in a shadow root is kept, since XPath cannot see its ancestors; the
fill declines it anyway.
"""

from dataclasses import dataclass
from typing import Final

from playwright.sync_api import Locator, Page

MAX_FORMS: Final = 50
"""The most forms a page is searched through; a page with more is read whole."""
SUBMIT_IN_FORM: Final = "button, input[type=submit], input[type=image]"
"""A submit-like control inside a form: a button, a submit or image input."""
IN_FORM: Final = "xpath=ancestor::form[count(preceding::form)={index}]"
"""The control sits inside the form that has ``index`` forms before it."""
IN_MAIN: Final = "xpath=ancestor::main"
IN_SHADOW: Final = "xpath=ancestor::html"
"""No ``html`` ancestor: the control lives in a shadow root (kept, see the module docstring)."""


@dataclass(frozen=True)
class Scope:
    """The application form's part of the page: an ancestor test, or ``None`` for the page."""

    within: str | None

    def holds(self, element: Locator) -> bool:
        """Whether ``element`` belongs to the application form."""
        if self.within is None:
            return True
        if element.locator(self.within).count() != 0:
            return True
        return element.locator(IN_SHADOW).count() == 0


WHOLE_PAGE: Final = Scope(None)


def application_scope(page: Page, controls_selector: str) -> Scope:
    """The application form of ``page``, by the rules of the module docstring."""
    forms = page.locator("form")
    count = forms.count()
    if count > MAX_FORMS:
        return WHOLE_PAGE
    best: tuple[bool, int, int] | None = None
    for index in range(count):
        form = forms.nth(index)
        controls = form.locator(controls_selector).count()
        if controls == 0:
            continue
        rank = (form.locator(SUBMIT_IN_FORM).count() != 0, controls, -index)
        if best is None or rank > best:
            best = rank
    if best is not None:
        return Scope(IN_FORM.format(index=-best[2]))
    if page.locator("main").count() != 0:
        return Scope(IN_MAIN)
    return WHOLE_PAGE
