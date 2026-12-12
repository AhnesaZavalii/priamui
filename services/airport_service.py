import csv
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from unicodedata import normalize

from services.overpass_service import valid_coordinates
from services.place_service import distance_metres
from services.serpapi_service import SerpApiError


CATALOGUE = Path(__file__).with_name("data") / "airports.csv"
CACHE_SECONDS = 7 * 24 * 60 * 60
MAX_AIRPORTS = 5


@dataclass(frozen=True)
class City:
    name: str
    country: str
    country_code: str
    latitude: float | None
    longitude: float | None
    id: int | None = None
    international_name: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Airport:
    code: str
    name: str
    city: str | None
    country_code: str
    latitude: float | None
    longitude: float | None
    timezone: str


@lru_cache(maxsize=1)
def airport_catalogue():
    with CATALOGUE.open(encoding="utf-8", newline="") as source:
        return {row["iata"]: Airport(row["iata"], row["name"], row["city"] or None, row["country"],
                                     float(row["lat"]), float(row["lon"]), row["tz"])
                for row in csv.DictReader(source)}


def folded(value):
    return " ".join("".join(char for char in normalize("NFKD", value.casefold()) if char.isalnum()
                           or char.isspace()).split())


def advertised_km(value):
    match = re.fullmatch(r"\s*(\d+(?:[.,]\d+)?)\s*(mi|km|км)\s*", value, re.IGNORECASE) if isinstance(value, str) else None
    if match:
        return float(match[1].replace(",", ".")) * (1.609344 if match[2].lower() == "mi" else 1)
    return None


def select_airports(city, suggestions, catalogue):
    best = ()
    best_score = None
    standalone = {}
    has_coordinates = valid_coordinates(city.latitude, city.longitude)
    for position, suggestion in enumerate(suggestions):
        if not isinstance(suggestion, dict) or suggestion.get("type") not in ("airport", "city"):
            continue
        title = suggestion.get("name")
        if not isinstance(title, str):
            continue
        name, _, country = title.partition(",")
        exact_name = folded(city.name) == folded(name)
        exact_country = folded(country) in {folded(city.country), city.country_code.lower()}
        reported_code = suggestion.get("country_code")
        if isinstance(reported_code, str) and reported_code.upper() != city.country_code.upper():
            continue
        options = suggestion.get("airports") if suggestion["type"] == "city" else [suggestion]
        if not isinstance(options, list):
            continue
        candidates = {}
        for entry in options:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                continue
            airport = catalogue.get(entry["id"])
            if not airport or airport.country_code != city.country_code.upper():
                continue
            if has_coordinates:
                if not valid_coordinates(airport.latitude, airport.longitude):
                    continue
                distance = distance_metres(city, airport) / 1000
                advertised = advertised_km(entry.get("distance"))
                match_distance = abs(distance - advertised) if advertised is not None else distance
                if distance > 125 or (not exact_name and match_distance > 35):
                    continue
            else:
                if not exact_name and folded(airport.city or "") != folded(city.name):
                    continue
                distance = advertised_km(entry.get("distance"))
                distance = distance if distance is not None else 125
                match_distance = distance
            candidates[airport.code] = (distance, match_distance, airport)
            if suggestion["type"] == "airport" and folded(airport.city or "") == folded(city.name):
                standalone[airport.code] = (distance, airport)
        if candidates:
            scored = sorted(candidates.values(), key=lambda item: (item[0], item[2].code))
            # Координати та заявлена відстань допомагають зіставляти різні мови назви міста.
            score = (suggestion["type"] != "city", not exact_name, not exact_country,
                     min(item[1] for item in scored), position)
            if best_score is None or score < best_score:
                best_score = score
                best = tuple(item[2] for item in scored[:MAX_AIRPORTS])
    if best_score and best_score[0] and standalone:
        return tuple(airport for _, airport in sorted(standalone.values(), key=lambda item: (item[0], item[1].code))[:MAX_AIRPORTS])
    return best


class AirportService:
    def __init__(self, client, *, catalogue=None, cache_path=None):
        self.client = client
        self.catalogue = catalogue if catalogue is not None else airport_catalogue()
        self.cache_path = cache_path
        self.cached = {}
        if cache_path:
            try:
                stored = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(stored, dict):
                    self.cached = stored
            except (OSError, ValueError):
                pass

    def _store(self):
        if not self.cache_path:
            return
        temporary_path = None
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=self.cache_path.parent, delete=False, encoding="utf-8", mode="w") as file:
                temporary_path = Path(file.name)
                json.dump(self.cached, file)
            temporary_path.replace(self.cache_path)
        except OSError:
            # Помилка локального кешу не заважає використовувати перевірені аеропорти.
            pass
        finally:
            if temporary_path:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def resolve(self, city, *, now=None):
        stamp = (now or datetime.now(timezone.utc)).timestamp()
        key = sha256(repr(city).encode()).hexdigest()
        previous = self.cached.get(key)
        if isinstance(previous, dict):
            checked_at, codes = previous.get("checked_at"), previous.get("codes")
            if (type(checked_at) in (int, float) and 0 <= stamp - checked_at <= CACHE_SECONDS
                    and isinstance(codes, list) and len(codes) <= MAX_AIRPORTS
                    and all(isinstance(code, str) and code in self.catalogue
                            and self.catalogue[code].country_code == city.country_code.upper() for code in codes)):
                return tuple(self.catalogue[code] for code in codes)
        payload = self.client.search("google_flights_autocomplete", {
            "q": f"{city.name}, {city.country}", "hl": "uk", "gl": "ua", "exclude_regions": "true",
        })
        suggestions = payload.get("suggestions")
        if not isinstance(suggestions, list):
            raise SerpApiError("SerpApi не повернула список аеропортів.")
        airports = select_airports(city, suggestions, self.catalogue)
        if airports:
            self.cached.pop(key, None)
            self.cached[key] = {"checked_at": stamp, "codes": [airport.code for airport in airports]}
            if len(self.cached) > 256:
                del self.cached[next(iter(self.cached))]
            self._store()
        return airports
