"""The test an agent adds in its next turn after llmproof checked llmshift's 9a36b94 with the hook's settings.

llmshift's tests never notice _windows_rules() always returning None (a planted bug they let through), so the agent
pins what it returns. speed.py's turn case copies this into llmshift's tests/ between the two checks it times.
"""

import os

from llmshift.config import _windows_rules


def test_the_windows_rules_follow_the_platform():
    assert _windows_rules() is (os.name == "nt")
