"""
Deterministic resume field extraction — no LLM, no network, no quota.

Contact details (email, phone, LinkedIn, GitHub) are *better* extracted by regex
than by a language model: they are exact strings, a model can hallucinate them,
and they must still work when every LLM provider is rate-limited. This module is
used two ways:

* ``fill_gaps`` — always run after the LLM parse; fills only fields the model left empty.
* ``heuristic_parse`` — last-resort result when every LLM provider has failed, so the
  profile form is still populated instead of blank.
"""

from __future__ import annotations

import re
from typing import Any

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
_LINKEDIN_RE = re.compile(r"(?:https?://)?(?:[a-z]{2,3}\.|www\.)?linkedin\.com/(?:in|pub)/[A-Za-z0-9_\-%.]+/?", re.I)
_GITHUB_RE = re.compile(r"(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9](?:[A-Za-z0-9\-]{0,38}))(?![A-Za-z0-9\-])", re.I)
# Candidate phone: optional +/00 country code, then digit groups separated by space . - ( )
_PHONE_RE = re.compile(r"(?<![\w/])(?:\+|00)?\(?\d[\d\s().\-]{7,18}\d(?![\w/])")
_YEAR_RANGE_RE = re.compile(r"^\(?(?:19|20)\d{2}\)?\s*[-–—/]\s*\(?(?:(?:19|20)\d{2}|\d{1,2})\)?$")
_GITHUB_RESERVED = {"orgs", "settings", "features", "about", "topics", "sponsors", "marketplace", "login", "join", "pricing"}

_NAME_STOP = {"resume", "curriculum", "vitae", "cv", "profile", "summary", "objective", "contact", "email", "phone", "address"}
_SKILL_HEADER_RE = re.compile(r"^\s*(?:technical\s+|key\s+|core\s+)?(?:skills|technologies|tech\s+stack)\b\s*[:\-–]?\s*(.*)$", re.I)
_ANY_HEADER_RE = re.compile(
    r"^\s*(?:work\s+)?(?:experience|employment|education|projects?|certifications?|summary|profile|"
    r"achievements|awards|publications|languages|interests|references)\s*:?\s*$",
    re.I,
)


def extract_email(text: str) -> str:
    m = _EMAIL_RE.search(text or "")
    return m.group().rstrip(".") if m else ""


def extract_phone(text: str) -> str:
    for m in _PHONE_RE.finditer(text or ""):
        raw = m.group().strip()
        digits = re.sub(r"\D", "", raw)
        if not 10 <= len(digits) <= 15:
            continue
        if _YEAR_RANGE_RE.match(raw):  # "2019 - 2023"
            continue
        if re.fullmatch(r"(?:19|20)\d{2}\D+(?:19|20)\d{2}", raw):
            continue
        return re.sub(r"\s+", " ", raw)
    return ""


def extract_linkedin(text: str) -> str:
    m = _LINKEDIN_RE.search(text or "")
    if not m:
        return ""
    url = m.group().rstrip("/.,;)")
    return url if url.lower().startswith("http") else f"https://{url}"


def extract_github(text: str) -> str:
    for m in _GITHUB_RE.finditer(text or ""):
        user = m.group(1)
        if user.lower() not in _GITHUB_RESERVED:
            return f"https://github.com/{user}"
    return ""


def guess_name(text: str) -> str:
    """The name is almost always on one of the first few lines: 2–4 alphabetic words."""
    for line in (text or "").splitlines()[:6]:
        line = line.strip(" \t|•·-–—,")
        if not line or "@" in line or any(ch.isdigit() for ch in line):
            continue
        words = line.replace(",", " ").split()
        if 2 <= len(words) <= 4 and all(re.fullmatch(r"[^\W\d_]+(?:[.'’\-][^\W\d_]+)*\.?", w) for w in words):
            if not ({w.lower().strip(".") for w in words} & _NAME_STOP):
                return " ".join(w.capitalize() if w.isupper() else w for w in words)
    return ""


def extract_skills(text: str, limit: int = 40) -> list[str]:
    lines = (text or "").splitlines()
    for i, line in enumerate(lines):
        m = _SKILL_HEADER_RE.match(line)
        if not m:
            continue
        chunk = [m.group(1)] if m.group(1).strip() else []
        for follow in lines[i + 1 : i + 9]:
            if not follow.strip():
                if chunk:
                    break
                continue
            if _ANY_HEADER_RE.match(follow):
                break
            chunk.append(follow)
        skills: list[str] = []
        for part in re.split(r"[,;|•·●▪\n]", " \n".join(chunk)):
            part = re.sub(r"^[\w &/+#.\-]{1,30}:\s*", "", part.strip(" -–—*\t"))  # drop "Languages:" prefixes
            if 1 < len(part) <= 30 and part.lower() not in {s.lower() for s in skills}:
                skills.append(part)
        if skills:
            return skills[:limit]
    return []


def heuristic_parse(text: str) -> dict[str, Any]:
    """Best-effort structured fields from raw resume text."""
    return {
        "name": guess_name(text),
        "email": extract_email(text),
        "phone": extract_phone(text),
        "linkedin_url": extract_linkedin(text),
        "github_url": extract_github(text),
        "skills": extract_skills(text),
    }


def fill_gaps(parsed: dict[str, Any], text: str) -> tuple[dict[str, Any], list[str]]:
    """Fill fields the model left empty. Never overrides a value the model did return."""
    out = dict(parsed)
    filled: list[str] = []
    for key, value in heuristic_parse(text).items():
        current = out.get(key)
        if value and not (current if not isinstance(current, str) else current.strip()):
            out[key] = value
            filled.append(key)
    return out, filled


def is_empty(parsed: dict[str, Any]) -> bool:
    """True when a parse carries nothing useful (the silent-blank-form case)."""
    return not any(parsed.get(k) for k in ("name", "title", "email", "skills", "summary"))
