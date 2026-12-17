"""What a change was meant to do: from --intent, the commit messages, the pull request, or the agent's task.

llmproof uses intent in two ways:
- **Changes that were asked for.** If a behaviour change is in a function the intent names, the task asked
  for it. It is listed, but it is not counted as proof of a bug (``--strict`` turns this off).
- **Extra inputs.** Numbers and quoted values in the intent become edge-case inputs ("percentages like 20"
  makes llmproof try 20).

Intent text may come from a stranger's pull request. It is only ever searched and quoted, never run.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import gitdiff

MAX_CHARS = 20000

# A sentence with one of these words says the behaviour should stay the same ("tidy up the shipping
# calculation"). Naming a function in such a sentence never makes a behaviour change in it look
# asked for: a missed regression is worse than one extra question.
# Whole words only: format_float or clean_name names a function, and a sentence that names it asks for a change
_SAME_BEHAVIOUR = re.compile(
    r"\b(refactor[a-z]*|tid(?:y|ies|ied)|clean[a-z]*|simplif[a-z]*|restructur[a-z]*|reorgani[sz][a-z]*|renam[a-z]*|"
    r"mov(?:e|es|ed|ing)|reformat[a-z]*|format[a-z]*|lint[a-z]*|typos?|docs?|documentation|docstrings?|comments?|style|"
    r"type hints?|typing|annotat[a-z]*|logging|logs?|speed[a-z]*|faster|optimi[sz][a-z]*|performance|perf|"
    r"no (?:functional|behaviou?r[a-z]*) changes?|behaviou?r[- ]preserving|without changing)(?!\w)", re.IGNORECASE)


def _sentences(text: str) -> list[str]:
    return re.split(r"(?<=[.!?])\s+|\n+", text)


@dataclass
class Intent:
    text: str = ""
    sources: list = field(default_factory=list)
    # Each source's own text, as it came, cut to MAX_CHARS: a task example's lines are counted in it, and nothing
    # in it is cleaned away (a pull request's <class 'int'> is an output; examples.py)
    parts: list = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.text.strip())

    def add(self, source: str, text: str | None, raw: str | None = None) -> None:
        cleaned = (text or "").strip()
        if cleaned and len(self.text) < MAX_CHARS:
            self.sources.append(source)
            self.text = (self.text + "\n" + cleaned)[:MAX_CHARS]
            self.parts.append((source, (raw if raw is not None else text or "")[:MAX_CHARS]))

    def mentions(self, qualname: str, module: str = "") -> str | None:
        """The words in the intent that ask for a change to this function, or None.

        A sentence must name the function and must not say the behaviour stays the same. A name with dots before
        it counts only when every word before it is a part of the function's module or class, case aside: an issue's
        "io.fits.Card._format_float()" names astropy.io.fits.card._format_float (SWE-bench astropy-14508), and
        "os.path.join" never names a join of yours.
        """
        if not self:
            return None
        cls, _, name = qualname.rpartition(".")
        if name.startswith("__") and cls:
            name = cls  # Cart.__init__ is named by "Cart"
        candidates = sorted({qualname, name, name.replace("_", " ").strip()}, key=len, reverse=True)
        places = {word.lower() for word in [*module.split("."), *cls.split(".")] if word}
        for sentence in _sentences(self.text):
            if _SAME_BEHAVIOUR.search(sentence):
                continue
            lowered = sentence.lower()
            for phrase in candidates:
                phrase = phrase.lower()
                if len(phrase) < 3:
                    continue
                for found in re.finditer(r"(?<![\w.])((?:[a-z_]\w*\.)*)" + re.escape(phrase) + r"(?:e?s)?(?!\w)",
                                         lowered):
                    if set(found.group(1).split(".")[:-1]) <= places:
                        return phrase
        return None

    def names_value(self, value) -> str | None:
        """The value as the intent writes it, if a sentence names it ('3.19', 20, "gold"), or None.

        One-character values ("a", 0, 1) mean nothing on their own and never count, nor do sentences
        that say the behaviour stays the same.
        """
        if not self or isinstance(value, bool) or not isinstance(value, (str, int, float)):
            return None
        text = str(value).strip()
        if len(text) < 2 or not re.search(r"\w", text):
            return None
        pattern = re.compile(r"(?<![\w.])" + re.escape(text) + r"(?!\w|\.\d)")
        for sentence in _sentences(self.text):
            if not _SAME_BEHAVIOUR.search(sentence) and pattern.search(sentence):
                return text
        return None

    def constants(self) -> dict:
        """Numbers and quoted values in the intent, as extra edge-case inputs."""
        found: dict[str, list] = {"int": [], "float": [], "str": []}
        for match in re.finditer(r"(?<![\w.])(-?\d+(?:\.\d+)?)(?!\w|\.\d)", self.text):  # not inside 7.0.1
            number = match.group(1)
            if "." in number:
                found["float"].append(float(number))
            elif abs(int(number)) < 10**12:
                found["int"].append(int(number))
        for match in re.finditer(r"[\"'`]([^\"'`\n]{1,40})[\"'`]", self.text):
            found["str"].append(match.group(1))
        return {k: list(dict.fromkeys(v))[:12] for k, v in found.items()}


def _what_a_person_wrote(body: str, limit: int = 4000) -> str:
    """A pull request's description without folded release notes, HTML or links (their numbers are not intent)."""
    body = re.sub(r"<details>.*?</details>", " ", body or "", flags=re.S | re.I)
    body = re.sub(r"<[^>]+>|https?://\S+|\]\([^)]*\)", " ", body)
    return body[:limit]


def gather(root: Path, base_sha: str, explicit: str | None = None) -> Intent:
    """Intent from --intent, the commits after the base, and the pull request when running in GitHub Actions."""
    intent = Intent()
    intent.add("--intent", explicit)
    try:
        intent.add("commit messages", gitdiff.git(root, "log", "--format=%B", f"{base_sha}..HEAD"))
    except gitdiff.GitError:
        pass
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    if event_path:
        try:
            event = json.loads(Path(event_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            event = None
        pull = event.get("pull_request") if isinstance(event, dict) else None
        if isinstance(pull, dict):
            title, body = pull.get("title") or "", pull.get("body") or ""
            unfolded = re.sub(r"<details>.*?</details>", lambda m: "\n" * m.group().count("\n"), str(body),
                              flags=re.S | re.I)  # folded release notes go, and every line keeps its number
            intent.add("pull request", f"{title}\n{_what_a_person_wrote(body)}", raw=f"{title}\n{unfolded}")
    return intent


def last_prompt(transcript_path: str | None, limit: int = 4000) -> str:
    """The most recent message the person typed, from a Claude Code transcript (JSON lines)."""
    if not transcript_path:
        return ""
    try:
        lines = Path(transcript_path).read_text(encoding="utf-8", errors="replace").splitlines()[-500:]
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("type") != "user":
            continue
        message = entry.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str) and content.strip():
            return content[:limit]
        if isinstance(content, list):  # tool results are "user" entries too, but carry no text blocks
            texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
            if any(t.strip() for t in texts):
                return "\n".join(texts)[:limit]
    return ""
