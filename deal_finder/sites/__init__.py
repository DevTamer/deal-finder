from .base import BlockedError, Listing, Site
from .craigslist import Craigslist
from .offerup import OfferUp
from .shops import Shops

SITES: dict[str, Site] = {
    "craigslist": Craigslist(),
    "offerup": OfferUp(),
    "shops": Shops(),  # not in the browser: see fetch_products
}

__all__ = ["SITES", "BlockedError", "Listing", "Site"]
