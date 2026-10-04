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

The constructor seams are the host policy (:data:`REFUSE_ALL` until story 6.2), the browser
launcher (:func:`visible_launcher`), the companion's stop (:class:`DriverStop`), the upload root,
the deadline and its clock, and the floor, which only tests replace.
"""

from companion.driver._driver import DriverStop, FormDriver
from companion.driver._launch import CHANNELS, BrowserLauncher, visible_launcher
from companion.driver._policy import REFUSE_ALL, HostPolicy

__all__ = [
    "CHANNELS",
    "REFUSE_ALL",
    "BrowserLauncher",
    "DriverStop",
    "FormDriver",
    "HostPolicy",
    "visible_launcher",
]
