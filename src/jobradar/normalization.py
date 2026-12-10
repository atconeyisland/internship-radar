from __future__ import annotations

import html
import re

TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
ASHBY_DESCRIPTION_LIMIT = 3500


def clean_text(raw: str | None, limit: int = 12000) -> str:
    text = html.unescape(raw or "")
    text = TAG_RE.sub(" ", text)
    return WS_RE.sub(" ", html.unescape(text)).strip()[:limit]


def infer_work_mode(location: str, description: str = "") -> str | None:
    text = f"{location} {description}".casefold()
    if re.search(r"\b(remote|work from home|wfh)\b", text):
        return "remote"
    if re.search(r"\b(hybrid)\b", text):
        return "hybrid"
    if re.search(r"\b(on[- ]site|in[- ]office|office based)\b", text):
        return "onsite"
    return None


def extract_ctc_lpa(value: str | None) -> float | None:
    if not value:
        return None
    text = value.casefold().replace(",", "")
    number = r"(\d+(?:\.\d+)?)"
    range_match = re.search(
        rf"{number}\s*(?:-|to|–)\s*{number}\s*(?:lpa|lakhs?|lac(?:s)?)(?:\b|/)",
        text,
    )
    if range_match:
        return round((float(range_match.group(1)) + float(range_match.group(2))) / 2, 2)

    single_match = re.search(rf"{number}\s*(?:lpa|lakhs?|lac(?:s)?)(?:\b|/)", text)
    if single_match:
        return float(single_match.group(1))

    inr_match = re.search(
        rf"(?:₹|inr|rs\.?)\s*{number}\s*(?:per\s+annum|/year|per\s+year|pa)\b",
        text,
    )
    if inr_match:
        amount = float(inr_match.group(1))
        return round(amount / 100000, 2)
    return None


def extract_notice_period(description: str | None) -> str | None:
    if not description:
        return None
    match = re.search(
        r"\b(immediate joiners?|join immediately|notice period\s*(?:of|:)?\s*\d+\s*(?:days?|weeks?|months?))\b",
        description,
        re.IGNORECASE,
    )
    return match.group(0) if match else None
