"""The author's names, as the tests that keep them out of the test data look for them.

Built from parts, so this file does not itself hold either name.
"""

import re
from typing import Final

AUTHOR: Final = re.compile("|".join(("bru" + "no", "gue" + "des")), re.IGNORECASE)
"""The author's given name or surname, in any case."""
ACTOR_LITERAL: Final = re.compile("([\"'])" + "bru" + "no" + r"\1")
"""The quoted lowercase audit actor value (``Actor`` in ``propulse.observability.envelope``,
``DecisionActor`` in ``propulse.domain.posting_match``): a domain constant, allowed."""
