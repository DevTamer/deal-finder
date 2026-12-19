"""Cheap keyword/price prefilter, then Claude judges fit and value."""

from __future__ import annotations

import json
import re
from enum import IntEnum

from .config import ClaudeConfig, SearchConfig
from .sites.base import Listing, mentions

FAIR_PRICE_SCORE = 6.0  # the most a listing gets without a real discount; 7 is "worth a message"

SYSTEM_PROMPT = """You screen used-marketplace listings for one buyer.
You get the buyer's criteria and one listing (title, price, location, and sometimes the
listing text). Decide whether it fits the criteria and whether the price is good.

Rules:
- Only use facts in the listing. If size, model year or components are not stated, say so
  and lower your confidence instead of guessing.
- Estimate fair used value from typical resale prices for that model, year and condition.
- Be strict about hard requirements in the criteria (for example frame size).
- A price at or just under the fair price is "fair", not a deal, even if the listing fits the
  criteria perfectly. A shop's own "list price" is not evidence of the fair price.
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


# "54cm", "Size: 54" and "sz 54" say it plainly. A bare "54" might be something else.
PLAIN_SIZE = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d)?)\s?cm\b|\b(?:size|sz)\W{0,3}(\d{1,3}(?:\.\d)?)(?!\d)", re.I)
BARE_SIZE = re.compile(r"(?<![\w.$/])(\d{1,3}(?:\.\d)?)(?![\w./])")
SIZE_SPAN = 15  # numbers further than this from the wanted size are something else, like 42cm handlebars


def _other_size(title: str, sizes: list[str], pattern: re.Pattern) -> str | None:
    """A size the title gives, when it gives none of the wanted ones."""
    if not sizes or any(mentions(title, s) for s in sizes):
        return None
    try:
        wanted = [float(s) for s in sizes]
    except ValueError:
        return None  # sizes like M and L are too easy to misread in a title
    for m in pattern.finditer(title):
        found = next(g for g in m.groups() if g)
        if any(abs(float(found) - w) <= SIZE_SPAN for w in wanted):
            return found
    return None


class Promise(IntEnum):
    """How likely a listing is to be the right thing, going by its title. Lowest is judged first."""

    RIGHT_SIZE = 0
    RIGHT_NAME = 1
    UNCLEAR = 2
    MAYBE_OTHER_SIZE = 3


def promise(l: Listing, s: SearchConfig) -> Promise:
    # A shop listing only exists when the shop has a wanted size in stock.
    if s.sizes and (l.site == "shops" or any(mentions(l.title, size) for size in s.sizes)):
        return Promise.RIGHT_SIZE
    if _other_size(l.title, s.sizes, BARE_SIZE):
        return Promise.MAYBE_OTHER_SIZE
    if all(mentions(l.title, word) for word in s.query.split()):
        return Promise.RIGHT_NAME
    return Promise.UNCLEAR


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
    if l.site != "shops" and (size := _other_size(l.title, s.sizes, PLAIN_SIZE)):
        return False, f"title says size {size}"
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


def require_discount(data: dict, price: float | None, percent: float) -> dict:
    """Keep the score below "worth a message" unless the price is clearly under the fair price.

    Claude has scored a bike asking $2,499.99 an 8 for being "under" a fair price of $2,500.
    """
    fair = data.get("estimated_fair_price")
    if price is None or not isinstance(fair, (int, float)) or fair <= 0:
        return data
    if price > fair * (1 - percent / 100) and data["score"] > FAIR_PRICE_SCORE:
        data["score"] = FAIR_PRICE_SCORE
        data["verdict"] = "fair"
        data["reason"] = (f"{data.get('reason') or ''} Not a deal: the price is not "
                          f"{percent:g}% under the fair price.").strip()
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
        return require_discount(parse_evaluation(text), l.price, self.cfg.min_discount_percent)
