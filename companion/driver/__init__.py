"""The visible form driver (ADR-0008, AD-30): it reads and fills a form, and cannot submit one.

:class:`FormDriver` exposes exactly ``read_form`` and ``fill_form``. Submitting is absent, not
guarded: no method, parameter, flag or setting can submit, and the driver's code calls no
Playwright API that clicks, presses keys, dispatches events or runs page script. The one
exception is ``set_checked``, reached only through one audited helper and only for a native
radio or checkbox that passes the plain-choice checks (decision 5, 2026-10-04). Controls with an
inline ``on*`` handler are declined, and a fill that makes the page act by itself stops with
``page_acted``. The browser is the installed Edge or Chrome, always visible and sandboxed, in a
fresh non-persistent context; Playwright's temporary profile exists on disk only while the
window is open, and the driver itself writes nothing.

It goes only where :data:`EMPLOYER_ATS` admits, the form hosts of ADR-0008's five ATS families
declared in code (story 6.2), after the job-board denylist, which refuses LinkedIn and every
other board by name, and after the production floor. A visible CAPTCHA, a login step or an
account-creation step stops it with a named status, and the window closes.

The constructor seams are the host policy (:data:`EMPLOYER_ATS` in production, :data:`REFUSE_ALL`
for tests and seams), the browser
launcher (:func:`visible_launcher`), the companion's stop (:class:`DriverStop`), the upload root,
the deadline and its clock, and the floor, which only tests replace.
"""

from companion.driver._driver import DriverStop, FormDriver
from companion.driver._launch import CHANNELS, BrowserLauncher, visible_launcher
from companion.driver._policy import EMPLOYER_ATS, REFUSE_ALL, HostPolicy

__all__ = [
    "CHANNELS",
    "EMPLOYER_ATS",
    "REFUSE_ALL",
    "BrowserLauncher",
    "DriverStop",
    "FormDriver",
    "HostPolicy",
    "visible_launcher",
]
