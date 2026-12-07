"""ntfy notifications via JSON publish (POST to the server root).

JSON publishing avoids HTTP header encoding problems with non-ASCII titles.
"""

from __future__ import annotations

from .config import NtfyConfig
from .sites.base import Listing


def _money(v) -> str:
    return f"${v:,.0f}" if isinstance(v, (int, float)) else "?"


def deal_payload(
    topic: str,
    l: Listing,
    evaluation: dict | None,
    status: str = "new",
    old_price: float | None = None,
) -> dict:
    price = _money(l.price)
    if status == "price_drop" and old_price is not None:
        title = f"Price drop {_money(old_price)} to {price}: {l.title}"
        tags = ["chart_with_downwards_trend"]
    else:
        title = f"{price} {l.title}"
        tags = ["moneybag"]

    lines = [f"{l.site} | {l.location or 'location n/a'} | search: {l.search}"]
    priority = 3
    if evaluation:
        score = evaluation.get("score")
        verdict = evaluation.get("verdict") or ""
        lines.append(f"Score {score:.0f}/10, {verdict}".strip(", "))
        if evaluation.get("model") or evaluation.get("size"):
            lines.append(" | ".join(str(x) for x in (evaluation.get("model"), evaluation.get("size")) if x))
        fair = evaluation.get("estimated_fair_price")
        if fair:
            lines.append(f"Est. fair price: {_money(fair)}")
        if evaluation.get("reason"):
            lines.append(evaluation["reason"])
        qs = evaluation.get("questions_for_seller") or []
        if qs:
            lines.append("Ask: " + "; ".join(qs[:3]))
        if isinstance(score, (int, float)):
            priority = 5 if score >= 9 else 4 if score >= 8 else 3
            if score >= 9:
                tags.append("fire")

    return {
        "topic": topic,
        "title": title[:250],
        "message": "\n".join(lines)[:3500],
        "tags": tags,
        "priority": priority,
        "click": l.url,
        "actions": [{"action": "view", "label": "Open listing", "url": l.url}],
    }


def alert_payload(topic: str, title: str, message: str, tags: list[str] | None = None) -> dict:
    return {"topic": topic, "title": title, "message": message, "tags": tags or ["warning"], "priority": 4}


def send(cfg: NtfyConfig, payload: dict) -> None:
    import httpx

    if not cfg.topic:
        raise RuntimeError("ntfy.topic is empty in config.yaml")
    headers = {"Authorization": f"Bearer {cfg.token}"} if cfg.token else {}
    r = httpx.post(cfg.server, json=payload, headers=headers, timeout=15)
    r.raise_for_status()
