"""Secrets out of everything llmproof reports.

A finding quotes values your code returned and errors it raised. If one of them holds a secret (an
API key a function read from a local .env file, a database URL with its password), the report would
carry it to a pull-request comment, an uploaded artifact, or the model behind a coding agent. Each
secret-looking part is replaced with <redacted> in what llmproof reports. The test files in
.llmproof/findings keep the real values, so they stay on this machine.

The patterns are adapted from llmshift's redaction (the same author's earlier tool). Every
quantifier is bounded, so a long or hostile text can't make a pattern slow.
"""

from __future__ import annotations

import re

PLACEHOLDER = "<redacted>"

_SECRET_WORD = r"(?:passw(?:or)?d|secret|api[-_]?key|access[-_]?key|private[-_]?key|token|credential)s?"
# A value counts when its first 64 characters hold both a digit and a letter: hunter2x9, not "hello".
_VALUE = r"(?=[^\s\"',;]{0,63}\d)(?=[^\s\"',;]{0,63}[A-Za-z])[^\s\"',;<>]{6,512}"

# Group "v", where a pattern has one, is the only part replaced; otherwise the whole match is.
_PATTERNS = [re.compile(p) for p in (
    r"\bsk-ant-[A-Za-z0-9_\-]{20,}",  # Anthropic
    r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_\-]{20,}",  # OpenAI and others
    r"\bgh[pousr]_[A-Za-z0-9]{30,}",  # GitHub
    r"\bgithub_pat_[A-Za-z0-9_]{40,}",
    r"\bxox[abprs]-[A-Za-z0-9-]{10,}",  # Slack
    r"\bAIza[0-9A-Za-z_\-]{35}",  # Google
    r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}",  # a JSON web token
    r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",  # AWS access key ids
    r"(?i)secret[ _.-]?access[ _.-]?key[^A-Za-z0-9/+\n]{1,8}(?P<v>[A-Za-z0-9/+]{40})(?![A-Za-z0-9/+=])",
    r"\b(?:xai-|gsk_|hf_|r8_|pplx-|npm_|glpat-)[A-Za-z0-9_\-]{20,}",
    r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}",  # Stripe
    r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----(?:(?!-----BEGIN )[\s\S]){1,20000}?-----END [A-Z ]{0,40}PRIVATE KEY-----",
    r"(?i)\bbearer\s+(?P<v>[A-Za-z0-9_\-.=]{20,})",
    r"(?i)\bauthorization[\"']?\s{0,4}[:=]\s{0,4}[\"']?basic\s+(?P<v>[A-Za-z0-9+/=]{8,})",
    # A password in a URL: postgres://bob:PASSWORD@host (a template like {user}:{password}@ holds none).
    r"\b[A-Za-z][A-Za-z0-9+.-]{1,20}://[^\s:/@\"'<>{}$%()]{0,128}:(?P<v>[^\s@/\"'<>{}$%()]{1,256})@",
    # The value of a password, secret, key or token setting: password=..., {'api_key': '...'}.
    r"(?i)" + _SECRET_WORD + r"[\"']?\s{0,4}(?:=>|[:=])\s{0,4}[\"']?(?P<v>" + _VALUE + r")",
)]


def text(value: str) -> tuple[str, int]:
    """``value`` with every secret-looking part replaced by <redacted>, and how many were."""
    count = 0

    def swap(match: re.Match) -> str:
        nonlocal count
        if "v" not in match.re.groupindex or match.group("v") is None:
            count += 1
            return PLACEHOLDER
        # No pattern's value can hold "<" or ">", so a placeholder is never redacted again (see the test of twice)
        count += 1
        start, end = match.start("v") - match.start(), match.end("v") - match.start()
        return match.group(0)[:start] + PLACEHOLDER + match.group(0)[end:]

    if not isinstance(value, str) or not value:
        return value, 0
    for pattern in _PATTERNS:
        value = pattern.sub(swap, value)
    return value, count


def looks_secret(value: str) -> bool:
    return text(value)[1] > 0


def result(res) -> int:
    """Redact every text a result reports, in place: notes, the reason it stopped, each finding's
    input, facts, expected and actual values, suspect line and test source, the intended changes,
    and what task checks and task examples said. Returns how many values were replaced."""
    total = 0

    def clean(value):
        nonlocal total
        if isinstance(value, str):
            value, n = text(value)
            total += n
            return value
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return type(value)(clean(v) for v in value)
        return value

    res.notes = clean(res.notes)
    res.stopped = clean(res.stopped)
    res.intended = clean(res.intended)
    res.task_checks = clean(res.task_checks)
    res.task_examples = clean(res.task_examples)
    for finding in res.findings:
        for name in ("call", "facts", "expected", "actual", "suspect", "test_source", "mutant"):
            setattr(finding, name, clean(getattr(finding, name)))
    return total
