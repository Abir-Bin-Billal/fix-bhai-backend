"""Turns a map point into a written address, using OpenStreetMap's free Nominatim service.

Its rules allow one request per second in total, so calls take turns and answers are
remembered. For heavy traffic, use a paid geocoder or run your own Nominatim.
"""

import threading
import time
from functools import lru_cache

import httpx

URL = "https://nominatim.openstreetmap.org/reverse"
# Too broad to help someone find a house, or not meant for people
SKIP = {"state", "postcode", "country", "country_code"}

# Shown to customers as a technician's area, so nothing as exact as a road or building
AREA = {"neighbourhood", "quarter", "residential", "suburb", "hamlet", "village", "town", "city", "county", "state_district"}

_queue = threading.BoundedSemaphore(5)  # more than this many waiting would tie up the whole server
_turn = threading.Lock()
_last = 0.0


class Unavailable(Exception):
    pass


@lru_cache(maxsize=5000)
def _lookup(lat: float, lng: float, lang: str) -> dict:
    if not _queue.acquire(blocking=False):
        raise Unavailable
    try:
        with _turn:
            parts = _ask(lat, lng, lang)
    finally:
        _queue.release()
    kept = [v for k, v in parts.items() if k not in SKIP and not k.startswith("ISO")]
    area = [v for k, v in parts.items() if k in AREA]
    return {
        "address": ", ".join(dict.fromkeys(kept))[:300],
        "area": ", ".join(list(dict.fromkeys(area))[:3])[:120],
    }


def _ask(lat: float, lng: float, lang: str) -> dict:
    global _last
    try:
        time.sleep(max(0, _last + 1 - time.monotonic()))
        params = {"format": "jsonv2", "zoom": 18, "lat": lat, "lon": lng, "accept-language": lang}
        r = httpx.get(URL, params=params, headers={"User-Agent": "FixBhaiApp/0.1"}, timeout=6)
        r.raise_for_status()
        return r.json().get("address", {})
    except (httpx.HTTPError, ValueError) as e:
        raise Unavailable from e
    finally:
        _last = time.monotonic()


def address_at(lat: float, lng: float, lang: str) -> dict:
    """The full address and the wider area, each "" if not on the map. Raises Unavailable if the service is down."""
    return _lookup(round(lat, 4), round(lng, 4), lang)  # 4 decimals is about 11 metres
