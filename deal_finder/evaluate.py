"""Cheap keyword/price prefilter, then Claude judges fit and value."""

from __future__ import annotations

import json
import re

from .config import ClaudeConfig, SearchConfig
from .sites.base import Listing

SYSTEM_PROMPT = """You screen used-marketplace listings for one buyer.
You get the buyer's criteria and one listing (title, price, location, and sometimes the
listing text). Decide whether it fits the criteria and whether the price is good.

Rules:
- Only use facts in the listing. If size, model year or components are not stated, say so
  and lower your confidence instead of guessing.
- Estimate fair used value from typical resale prices for that model, year and condition.
- Be strict about hard requirements in the criteria (for example frame size).
- Some listings come from shops and can be new, demo or certified pre-owned. Say which, if the
  listing does. Judge a used one against what a comparable new one costs today.

Reply with one JSON object and nothing else:
{
  "is_match": true/false,
  "score": 0-10 (10 = must look at now, 7 = worth a message, below 5 = skip),
  "model": "best identification of make/model/year, or null",
  "size": "frame size as stated, or null",
  "estimated_fair_price": number or null,
  "verdict": "great deal" | "good deal" | "fair" | "overpriced" | "not a match",
  "reason": "one or two plain sentences",
  "questions_for_seller": ["up to 3 short questions worth asking"]
}"""


def _contains(text: str, term: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(term.lower())}(?![a-z0-9])", text) is not None


def prefilter(l: Listing, s: SearchConfig) -> tuple[bool, str]:
    """Fast checks before spending a page load or an API call."""
    if l.price is not None:
        if s.min_price is not None and l.price < s.min_price:
            return False, f"price {l.price:.0f} < min {s.min_price}"
        if s.max_price is not None and l.price > s.max_price:
            return False, f"price {l.price:.0f} > max {s.max_price}"
    # Shop text is marketing copy ("Turbo Pro tires", "parts"), so only the title counts there.
    text = (l.title if l.site == "shops" else f"{l.title}\n{l.description}").lower()
    for term in s.exclude_any:
        if _contains(text, term):
            return False, f"excluded term: {term}"
    if s.include_any and not any(_contains(text, t) for t in s.include_any):
        return False, "no include term"
    return True, "ok"


def build_user_prompt(l: Listing, s: SearchConfig) -> str:
    price = f"${l.price:,.0f}" if l.price is not None else "not stated"
    body = l.description.strip() or "(listing text not fetched)"
    return (
        f"BUYER CRITERIA\n{s.criteria.strip() or s.query}\n\n"
        f"LISTING ({l.site})\nTitle: {l.title}\nPrice: {price}\n"
        f"Location: {l.location or 'not stated'}\nURL: {l.url}\n\nText:\n{body[:4000]}"
    )


def parse_evaluation(text: str) -> dict:
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError(f"No JSON object in model reply: {text[:200]!r}")
    data = json.loads(text[start : end + 1])
    try:
        data["score"] = max(0.0, min(10.0, float(data.get("score", 0))))
    except (TypeError, ValueError):
        data["score"] = 0.0
    data["is_match"] = bool(data.get("is_match", False))
    if not data["is_match"]:
        data["score"] = min(data["score"], 4.0)
    return data


class Evaluator:
    def __init__(self, cfg: ClaudeConfig):
        import anthropic

        self.cfg = cfg
        self.client = anthropic.Anthropic(api_key=cfg.api_key or None)

    def evaluate(self, l: Listing, s: SearchConfig) -> dict:
        msg = self.client.messages.create(
            model=self.cfg.model,
            max_tokens=4000,  # covers thinking too, which current models do by default
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": build_user_prompt(l, s)}],
        )
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        return parse_evaluation(text)
