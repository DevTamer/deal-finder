"""Load config.yaml and .env into typed objects."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

KNOWN_SITES = {"craigslist", "offerup", "shops"}
SHOP_FEEDS = {"shopify", "lebel"}


class ConfigError(ValueError):
    pass


@dataclass
class BrowserConfig:
    profile_dir: Path
    channel: str = "chrome"
    headless: bool = False
    min_delay: float = 4.0
    max_delay: float = 12.0
    page_timeout_ms: int = 45_000


@dataclass
class NtfyConfig:
    server: str = "https://ntfy.sh"
    topic: str = ""
    token: str = ""
    min_score: float = 7.0
    notify_price_drops: bool = True


@dataclass
class ClaudeConfig:
    enabled: bool = True
    model: str = "claude-haiku-5-5"
    max_evaluations_per_run: int = 20
    min_discount_percent: float = 10.0
    api_key: str = ""


@dataclass
class ShopConfig:
    name: str
    url: str
    collections: list[str]
    location: str = ""
    feed: str = "shopify"


@dataclass
class SearchConfig:
    name: str
    query: str
    sites: list[str]
    min_price: float | None = None
    max_price: float | None = None
    include_any: list[str] = field(default_factory=list)
    exclude_any: list[str] = field(default_factory=list)
    criteria: str = ""
    craigslist_regions: list[str] = field(default_factory=lambda: ["losangeles"])
    craigslist_category: str = "sss"
    offerup_params: dict[str, str] = field(default_factory=dict)
    sizes: list[str] = field(default_factory=list)
    fetch_details: bool = True


@dataclass
class Config:
    path: Path
    base_dir: Path
    browser: BrowserConfig
    ntfy: NtfyConfig
    claude: ClaudeConfig
    searches: list[SearchConfig]
    database: Path
    max_detail_pages_per_run: int = 20
    block_cooldown_hours: float = 12.0
    ui_allowed_hosts: list[str] = field(default_factory=list)
    shops: list[ShopConfig] = field(default_factory=list)  # only the enabled ones
    shops_every_hours: float = 6.0


_from_dotenv: set[str] = set()


def load_dotenv(path: Path) -> None:
    """Minimal .env reader. Existing environment variables win."""
    if not path.is_file():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value
            _from_dotenv.add(key)


def env_without_dotenv() -> dict[str, str]:
    """The environment this process was started with, so that a new one reads .env afresh."""
    return {k: v for k, v in os.environ.items() if k not in _from_dotenv}


def _as_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value]


def _resolve(base: Path, value: str) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else (base / p).resolve()


def parse_search(raw: dict) -> SearchConfig:
    if not raw.get("name") or not raw.get("query"):
        raise ConfigError(f"Each search needs a name and a query: {raw!r}")
    sites = _as_list(raw.get("sites") or ["craigslist", "offerup"])
    unknown = set(sites) - KNOWN_SITES
    if unknown:
        raise ConfigError(f"Search {raw['name']!r} has unknown sites: {sorted(unknown)}")
    if "shop_sizes" in raw:
        raise ConfigError(f"Search {raw['name']!r}: shop_sizes is now called sizes, and counts for every site")
    return SearchConfig(
        name=str(raw["name"]),
        query=str(raw["query"]),
        sites=sites,
        min_price=raw.get("min_price"),
        max_price=raw.get("max_price"),
        include_any=_as_list(raw.get("include_any")),
        exclude_any=_as_list(raw.get("exclude_any")),
        criteria=str(raw.get("criteria") or ""),
        craigslist_regions=_as_list(raw.get("craigslist_regions") or ["losangeles"]),
        craigslist_category=str(raw.get("craigslist_category") or "sss"),
        offerup_params={str(k): str(v) for k, v in (raw.get("offerup_params") or {}).items()},
        sizes=_as_list(raw.get("sizes")),
        fetch_details=bool(raw.get("fetch_details", True)),
    )


def parse_shop(raw: dict) -> ShopConfig:
    shop = ShopConfig(
        name=str(raw.get("name") or ""),
        url=str(raw.get("url") or "").rstrip("/"),
        collections=_as_list(raw.get("collections")),
        location=str(raw.get("location") or ""),
        feed=str(raw.get("feed", "shopify")),
    )
    if not shop.name or shop.name in KNOWN_SITES or not re.fullmatch(r"https://[a-z0-9.-]+", shop.url):
        raise ConfigError(f"Each shop needs a name and an address like https://shop.com: {raw!r}")
    if not shop.collections or not all(re.fullmatch(r"[a-z0-9-]+", c) for c in shop.collections):
        raise ConfigError(f"Shop {shop.name!r} needs collections, as they appear in its addresses")
    if shop.feed not in SHOP_FEEDS:
        raise ConfigError(f"Shop {shop.name!r} has an unknown feed: {shop.feed!r}")
    return shop


def load_config(path: str | Path) -> Config:
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise ConfigError(
            f"Config not found: {path}\nCopy config.example.yaml to config.yaml and edit it."
        )
    base = path.parent
    load_dotenv(base / ".env")
    try:
        raw = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"config.yaml is not valid YAML: {e}") from None

    b = raw.get("browser") or {}
    browser = BrowserConfig(
        profile_dir=_resolve(base, b.get("profile_dir", ".chrome-profile")),
        channel=str(b.get("channel", "chrome")),
        headless=bool(b.get("headless", False)),
        min_delay=float(b.get("min_delay_seconds", 4)),
        max_delay=float(b.get("max_delay_seconds", 12)),
        page_timeout_ms=int(float(b.get("page_timeout_seconds", 45)) * 1000),
    )
    if browser.max_delay < browser.min_delay:
        raise ConfigError("browser.max_delay_seconds must be >= min_delay_seconds")

    n = raw.get("ntfy") or {}
    ntfy = NtfyConfig(
        server=str(n.get("server", "https://ntfy.sh")).rstrip("/"),
        topic=str(n.get("topic", "")),
        token=str(n.get("token") or os.environ.get("NTFY_TOKEN", "")),
        min_score=float(n.get("min_score", 7)),
        notify_price_drops=bool(n.get("notify_price_drops", True)),
    )

    c = raw.get("claude") or {}
    claude = ClaudeConfig(
        enabled=bool(c.get("enabled", True)),
        model=str(c.get("model", "claude-haiku-5-5")),
        max_evaluations_per_run=int(c.get("max_evaluations_per_run", 20)),
        min_discount_percent=float(c.get("min_discount_percent", 10)),
        api_key=os.environ.get("ANTHROPIC_API_KEY", ""),
    )

    searches = [parse_search(s) for s in (raw.get("searches") or [])]
    if not searches:
        raise ConfigError("config.yaml has no searches")
    names = [s.name for s in searches]
    if len(names) != len(set(names)):
        raise ConfigError("Search names must be unique")
    shops = [parse_shop(s) for s in (raw.get("shops") or []) if s.get("enabled", True)]
    if len({s.name for s in shops}) != len(shops):
        raise ConfigError("Shop names must be unique")

    return Config(
        path=path,
        base_dir=base,
        browser=browser,
        ntfy=ntfy,
        claude=claude,
        searches=searches,
        database=_resolve(base, raw.get("database", "deals.db")),
        max_detail_pages_per_run=int(raw.get("max_detail_pages_per_run", 20)),
        block_cooldown_hours=float(raw.get("block_cooldown_hours", 12)),
        shops=shops,
        shops_every_hours=float(raw.get("shops_every_hours", 6)),
        ui_allowed_hosts=[h.lower() for h in _as_list((raw.get("ui") or {}).get("allowed_hosts"))],
    )
