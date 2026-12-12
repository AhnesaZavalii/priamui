from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
import re
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from services.airport_service import Airport, City
from services.serpapi_service import SerpApiError
from services.tourism_http import clean_text, web_url
from services.transport_models import Segment


ENGINE = "google_flights"
SOURCE = "serpapi_google_flights"
DIRECTIONS = ("outbound", "return")
CURRENCIES = ("UAH", "EUR", "USD", "GBP", "PLN", "CZK", "CHF")
CACHE_TTL = timedelta(minutes=15)
LIMIT = 5
SAME_DAY_BUFFER = timedelta(hours=2)


@dataclass(frozen=True)
class FlightTrip:
    origin: City | None
    destination: City | None
    start_date: date
    end_date: date
    adults: int
    children_ages: tuple[int, ...] = ()
    currency: str = "EUR"
    has_pets: bool = False
    need_flight: bool = True
    budget: Decimal | None = None

    def passengers(self):
        if (self.adults < 1 or any(type(age) is not int or not 0 <= age <= 17 for age in self.children_ages)
                or self.adults + len(self.children_ages) > 20):
            raise ValueError("Перевірте склад групи. Потрібен щонайменше один дорослий і до 20 мандрівників.")
        infants = sum(age < 2 for age in self.children_ages)
        # Немовля їде на колінах фактичного дорослого; для решти запитуємо окремі місця.
        laps = min(self.adults, infants)
        return {
            "adults": self.adults + sum(age >= 12 for age in self.children_ages),
            "children": sum(2 <= age < 12 for age in self.children_ages),
            "infants_in_seat": infants - laps, "infants_on_lap": laps,
        }

    def cache_prefix(self):
        return "v1:" + sha256(repr(self).encode()).hexdigest() + ":"


@dataclass(frozen=True)
class FlightOffer:
    key: str
    direction: str
    segments: tuple[Segment, ...]
    duration: int
    currency: str
    price: Decimal | None
    price_basis: str | None
    operator: str | None
    logo: str | None
    travel_class: str | None
    search_url: str | None

    @property
    def stops(self):
        return len(self.segments) - 1


@dataclass
class FlightResult:
    offers: dict = field(default_factory=lambda: {direction: [] for direction in DIRECTIONS})
    airports: tuple = ()
    received: dict = field(default_factory=dict)
    rejected: dict = field(default_factory=dict)
    fetched_at: datetime | None = None
    status: str = "оновлено"
    errors: list[str] = field(default_factory=list)


@lru_cache(maxsize=512)
def zone(identifier):
    if not identifier:
        return None
    if re.fullmatch(r"[+-](?:[01]\d|2[0-3]):[0-5]\d", identifier):
        delta = timedelta(hours=int(identifier[1:3]), minutes=int(identifier[4:]))
        return timezone(delta if identifier[0] == "+" else -delta)
    try:
        return ZoneInfo(identifier)
    except (ValueError, ZoneInfoNotFoundError):
        return None


def timestamp_candidates(value, airport):
    if not isinstance(value, str) or not 16 <= len(value) <= 35:
        return ()
    try:
        local = datetime.fromisoformat(value)
        tz = zone(airport.timezone)
        if local.tzinfo is not None:
            if tz and local.astimezone(tz).replace(tzinfo=None) != local.replace(tzinfo=None):
                return ()
            return (local.astimezone(tz) if tz else local,)
        if tz is None:
            return ()
        # Перехід на літній час може пропустити хвилину, а осінній перехід повторює її.
        candidates = {}
        for fold in (0, 1):
            aware = local.replace(tzinfo=tz, fold=fold)
            instant = aware.astimezone(timezone.utc)
            if instant.astimezone(tz).replace(tzinfo=None) == local:
                candidates[instant] = aware
        return tuple(candidates.values())
    except (ValueError, OverflowError):
        return ()


def instant(value):
    return value.astimezone(timezone.utc)


def elapsed_minutes(departure, arrival):
    return int((instant(arrival) - instant(departure)).total_seconds() // 60)


def endpoint(raw, catalogue):
    if not isinstance(raw, dict) or not isinstance(code := raw.get("id"), str) or not re.fullmatch("[A-Z]{3}", code):
        return None
    return catalogue.get(code) or Airport(code, clean_text(raw.get("name"), 255) or code, None, "", None, None, "")


def logo_url(value):
    url = web_url(value)
    if url:
        parts = urlsplit(url)
        host = parts.hostname.rstrip(".")
        query_keys = {key.casefold() for key in parse_qs(parts.query, keep_blank_values=True)}
        if host != "serpapi.com" and not host.endswith(".serpapi.com") and not query_keys & {"api_key", "apikey"}:
            return url
    return None


def normalize_segment(raw, catalogue):
    if not isinstance(raw, dict):
        return None
    departure_raw, arrival_raw = raw.get("departure_airport"), raw.get("arrival_airport")
    origin, destination = endpoint(departure_raw, catalogue), endpoint(arrival_raw, catalogue)
    if not origin or not destination:
        return None
    departures = timestamp_candidates(departure_raw.get("time"), origin)
    arrivals = timestamp_candidates(arrival_raw.get("time"), destination)
    possible = [(dep, arr, difference) for dep in departures for arr in arrivals
                if 0 < (difference := elapsed_minutes(dep, arr)) <= 24 * 60]
    reported = raw.get("duration")
    if len(possible) > 1 and type(reported) is int:
        possible = [option for option in possible if option[2] == reported]
    if len(possible) != 1:
        return None
    dep, arr, duration = possible[0]
    return Segment(
        origin, destination, dep, arr, duration, clean_text(raw.get("airline"), 255),
        logo_url(raw.get("airline_logo")), clean_text(raw.get("flight_number"), 100),
        clean_text(raw.get("travel_class"), 100),
    )


def public_search_url(segments):
    first, last = segments[0], segments[-1]
    query = f"one way flights from {first.origin.code} to {last.destination.code} on {first.departure.date()}"
    return "https://www.google.com/travel/flights?" + urlencode({"q": query})


def normalize_offer(raw, direction, currency, catalogue):
    if not isinstance(raw, dict):
        return None
    trip_type = raw.get("type")
    if trip_type is not None and (not isinstance(trip_type, str) or trip_type.lower().replace("-", " ") != "one way"):
        return None
    legs = raw.get("flights")
    if not isinstance(legs, list) or not 1 <= len(legs) <= 12:
        return None
    segments = tuple(normalize_segment(leg, catalogue) for leg in legs)
    if any(segment is None for segment in segments) or any(
        instant(before.arrival) > instant(after.departure) for before, after in zip(segments, segments[1:])
    ):
        return None
    duration = elapsed_minutes(segments[0].departure, segments[-1].arrival)
    if not 0 < duration <= 7 * 24 * 60:
        return None
    raw_price = raw.get("price")
    price = None
    if (raw.get("currency", currency) == currency and type(raw_price) in (int, Decimal)
            and Decimal(raw_price).is_finite() and 0 <= raw_price <= Decimal("9999999999.99")):
        price = Decimal(raw_price).quantize(Decimal("0.01"))
    identity = tuple((seg.origin.code, seg.destination.code, instant(seg.departure).isoformat(),
                      instant(seg.arrival).isoformat(), seg.flight_number or seg.airline, seg.travel_class)
                     for seg in segments)
    key = sha256(repr(identity).encode()).hexdigest()
    airlines = list(dict.fromkeys(seg.airline for seg in segments if seg.airline))
    classes = list(dict.fromkeys(seg.travel_class for seg in segments if seg.travel_class))
    return FlightOffer(
        key, direction, segments, duration, currency, price, "unknown" if price is not None else None,
        clean_text(" / ".join(airlines), 255), logo_url(raw.get("airline_logo")) or segments[0].logo,
        clean_text(" / ".join(classes), 100), public_search_url(segments),
    )


def sort_offers(offers, trip):
    offers = list(offers)
    cheapest = max(Decimal(1), min((offer.price for offer in offers if offer.price is not None), default=Decimal(1)))

    def key(offer):
        first, last = offer.segments[0], offer.segments[-1]
        overnight = int(first.departure.hour < 7 or first.departure.hour >= 22)
        overnight += int(last.arrival.hour < 7 or last.arrival.hour >= 22)
        # Ціну використовуємо як сигнал для сортування, без розрахунку групової суми.
        price_weight = min(6, float(offer.price / cheapest)) if offer.price is not None else 3
        score = (price_weight + offer.duration / 120 + offer.stops * (2.5 if trip.children_ages else 1.25)
                 + overnight * (1.25 if trip.children_ages else 0.5))
        return (score, offer.price is None, offer.duration, offer.key)
    return sorted(offers, key=key)


def same_day_pairs(outbound, returning, travel_date):
    return [(there, back) for there in outbound for back in returning
            if there.segments[-1].destination.code == back.segments[0].origin.code
            and there.segments[-1].arrival.date() == back.segments[-1].arrival.date() == travel_date
            and instant(back.segments[0].departure) - instant(there.segments[-1].arrival) >= SAME_DAY_BUFFER]


class FlightService:
    def __init__(self, client, airports):
        self.client = client
        self.airports = airports
        self.cache = OrderedDict()

    def _direction(self, trip, direction, origin, destination, travel_date, passengers, result):
        departure_ids = {airport.code for airport in origin}
        arrival_ids = {airport.code for airport in destination}
        payload = self.client.search(ENGINE, {
            "departure_id": ",".join(airport.code for airport in origin),
            "arrival_id": ",".join(airport.code for airport in destination),
            "outbound_date": travel_date.isoformat(), "type": 2, "travel_class": 1,
            "currency": trip.currency, "hl": "en", "gl": "ua", "no_cache": "true", **passengers,
        })
        parameters = payload.get("search_parameters", {})
        if (not isinstance(parameters, dict) or parameters.get("currency", trip.currency) != trip.currency
                or str(parameters.get("type", 2)) != "2"):
            raise SerpApiError("SerpApi повернула іншу валюту або тип перельоту.")
        groups = [payload[name] for name in ("best_flights", "other_flights") if name in payload]
        if not groups or not all(isinstance(group, list) for group in groups):
            raise SerpApiError("SerpApi не повернула коректного списку рейсів.")
        offers = {}
        result.received[direction] = sum(map(len, groups))
        result.rejected[direction] = 0
        for group in groups:
            for raw in group:
                offer = normalize_offer(raw, direction, trip.currency, self.airports.catalogue)
                if (not offer or offer.segments[0].origin.code not in departure_ids
                        or offer.segments[-1].destination.code not in arrival_ids
                        or offer.segments[0].departure.date() != travel_date):
                    result.rejected[direction] += 1
                    continue
                existing = offers.get(offer.key)
                if not existing or (offer.price is not None and (existing.price is None or offer.price < existing.price)):
                    offers[offer.key] = offer
        if result.received[direction] and not offers:
            raise SerpApiError("Не вдалося перевірити час, аеропорти або напрямок отриманих рейсів.")
        return sort_offers(offers.values(), trip)

    def search(self, trip, *, saved=None, refresh=False, now=None):
        if not trip.need_flight:
            return FlightResult(status="пошук не потрібен")
        if not trip.origin or not trip.destination or trip.end_date < trip.start_date or trip.currency not in CURRENCIES:
            raise ValueError("Перевірте міста, дати й валюту перельоту.")
        passengers = trip.passengers()
        now = now or datetime.now(timezone.utc)
        key = trip.cache_prefix()
        cached = max((item for item in (self.cache.get(key), saved) if item and item.fetched_at),
                     key=lambda item: item.fetched_at, default=None)
        if cached and not refresh and now - CACHE_TTL <= cached.fetched_at <= now:
            offers = {direction: sort_offers(items, trip) for direction, items in cached.offers.items()}
            return replace(cached, status="кеш", offers=offers)
        result = FlightResult(fetched_at=now)
        try:
            origin = self.airports.resolve(trip.origin, now=now)
            result.airports = (origin, ())
            destination = self.airports.resolve(trip.destination, now=now)
            result.airports = (origin, destination)
            if not origin or not destination:
                missing = trip.origin.name if not origin else trip.destination.name
                raise SerpApiError(f"Не знайдено відповідних аеропортів для міста {missing}.")
            outbound = self._direction(trip, "outbound", origin, destination, trip.start_date, passengers, result)
            returning = self._direction(trip, "return", destination, origin, trip.end_date, passengers, result)
        except SerpApiError as error:
            status = "попередні дані, доступність не підтверджена" if cached else "пошук не завершено"
            airports = result.airports
            if cached and cached.airports:
                airports = tuple(new or old for new, old in zip(airports, cached.airports)) if airports else cached.airports
            return replace(cached or FlightResult(), airports=airports, status=status, errors=[str(error)],
                           received=result.received, rejected=result.rejected)
        if trip.start_date == trip.end_date:
            pairs = same_day_pairs(outbound, returning, trip.start_date)
            allowed_out = set()
            allowed_back = set()
            # Відбираємо лише рейси, для яких серед показаних є сумісна пара.
            for there, back in pairs:
                if ((there.key in allowed_out or len(allowed_out) < LIMIT)
                        and (back.key in allowed_back or len(allowed_back) < LIMIT)):
                    allowed_out.add(there.key)
                    allowed_back.add(back.key)
            outbound = [offer for offer in outbound if offer.key in allowed_out]
            returning = [offer for offer in returning if offer.key in allowed_back]
            if not pairs:
                result.status = "немає перевіреної пари для поїздки одним днем"
        result.offers = {"outbound": outbound[:LIMIT], "return": returning[:LIMIT]}
        self.cache[key] = result
        self.cache.move_to_end(key)
        if len(self.cache) > 32:
            self.cache.popitem(last=False)
        return result
