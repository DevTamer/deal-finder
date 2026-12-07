from .base import BlockedError, Listing, Site
from .craigslist import Craigslist
from .offerup import OfferUp

SITES: dict[str, Site] = {
    "craigslist": Craigslist(),
    "offerup": OfferUp(),
}

__all__ = ["SITES", "BlockedError", "Listing", "Site"]
