from collections import OrderedDict
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
import re
import sqlite3
from urllib.parse import parse_qs, unquote, urlsplit

import requests

from services.airport_service import City, folded
from services.flight_service import CURRENCIES, DIRECTIONS, elapsed_minutes, instant, timestamp_candidates, zone
from services.overpass_service import valid_coordinates
from services.place_service import distance_metres
from services.tourism_http import clean_text, web_url
from services.transport_models import Segment, Station


BASE_URL = "https://api.api.sh/omio/v1"
SOURCE = "apish_omio"
MODES = ("train", "bus")
DEFAULT_ADULT_AGE = 30
PROVIDER_LIMIT = 60
DISPLAY_LIMIT = 5
PLACES_TTL = timedelta(days=7)
PRICES_TTL = timedelta(minutes=5)


class OmioError(Exception):
    pass


class OmioClient:
    def __init__(self, api_key, *, session):
        self._api_key = api_key
        self.session = session
        self.requests = 0
        self.credits = 0
        self.unreported_credits = 0

    def get(self, endpoint, params):
        if endpoint not in ("places", "search"):
            raise ValueError("Невідомий маршрут Omio.")
        if not isinstance(self._api_key, str) or not re.fullmatch(r"[\x21-\x7e]{1,256}", self._api_key):
            raise OmioError("Задайте APISH_API_KEY у середовищі.")
        self.requests += 1
        try:
            response = self.session.get(
                f"{BASE_URL}/{endpoint}", params={**params, "raw": 0},
                headers={"x-api-key": self._api_key, "Accept": "application/json"},
                timeout=(5, 15 if endpoint == "places" else 45), allow_redirects=False,
            )
        except requests.RequestException:
            self.unreported_credits += 1
            raise OmioError("API.SH недоступна або не відповіла вчасно.") from None
        try:
            payload = response.json(parse_float=Decimal)
        except ValueError:
            payload = None
        credits = integer(as_dict(payload).get("credits_used"))
        if credits is None:
            header = response.headers.get("x-credits-used", "")
            if isinstance(header, str) and header.isascii() and header.isdecimal() and len(header) <= 9:
                credits = int(header)
        if credits is None:
            self.unreported_credits += 1
        else:
            self.credits += credits
        status = response.status_code
        if status == 404 and credits is not None and credits > 0:
            return {"places" if endpoint == "places" else "trips": []}
        if status == 402:
            raise OmioError("Вичерпано кредити API.SH або досягнуто ліміту витрат (HTTP 402).")
        if status == 429:
            wait = response.headers.get("Retry-After", "")
            suffix = f" Повторіть через {wait} с." if isinstance(wait, str) and re.fullmatch("[0-9]{1,8}", wait) else ""
            raise OmioError("API.SH обмежила частоту запитів (HTTP 429)." + suffix)
        if status in (401, 403):
            raise OmioError(f"API.SH відхилила доступ (HTTP {status}). Перевірте ключ і його права.")
        if status != 200:
            raise OmioError(f"API.SH повернула HTTP {status}.")
        if not isinstance(payload, dict) or payload.get("success") is False or payload.get("error"):
            raise OmioError("API.SH повернула помилку або некоректний JSON.")
        return payload


@dataclass(frozen=True)
class GroundTrip:
    origin: City | None
    destination: City | None
    start_date: date
    end_date: date
    adults: int
    children_ages: tuple[int, ...] = ()
    currency: str = "EUR"
    has_pets: bool = False
    need_train: bool = False
    need_bus: bool = False
    budget: Decimal | None = None

    @property
    def modes(self):
        return tuple(mode for mode, needed in (("train", self.need_train), ("bus", self.need_bus)) if needed)

    def passengers(self, adult_age):
        if (type(adult_age) is not int or not 18 <= adult_age <= 120 or self.adults < 1
                or self.adults + len(self.children_ages) > 20
                or any(type(age) is not int or not 0 <= age <= 17 for age in self.children_ages)):
            raise ValueError("Перевірте кількість мандрівників і вік пасажирів.")
        return (adult_age,) * self.adults + self.children_ages

    def cache_prefix(self, adult_age, limit):
        names = tuple(city.international_name if city else None for city in (self.origin, self.destination))
        return "v1:" + sha256(repr((self, adult_age, limit, names)).encode()).hexdigest() + ":"


@dataclass(frozen=True)
class OmioPlace:
    id: str
    name: str
    latitude: float | None
    longitude: float | None
    timezone: str | None


@dataclass(frozen=True)
class GroundOffer:
    key: str
    mode: str
    direction: str
    segments: tuple[Segment, ...]
    duration: int
    stops: int
    currency: str
    price: Decimal | None
    price_basis: str | None
    operator: str | None
    logo: str | None
    travel_class: str | None
    tickets_left: int | None
    pet_friendly: bool | None
    search_url: str | None
    booking_url: str | None
    details: dict


@dataclass
class GroundResult:
    offers: dict = field(default_factory=lambda: {direction: [] for direction in DIRECTIONS})
    places: tuple = ()
    received: dict = field(default_factory=dict)
    rejected: dict = field(default_factory=dict)
    fetched_at: datetime | None = None
    status: str = "оновлено"
    errors: list[str] = field(default_factory=list)


def as_dict(value):
    return value if isinstance(value, dict) else {}


def as_list(value):
    return value if isinstance(value, list) else []


def flag(value):
    return value if type(value) is bool else None


def integer(value):
    return value if type(value) is int and 0 <= value <= 2_147_483_647 else None


def external_id(value):
    if type(value) is int:
        value = str(value)
    return value if isinstance(value, str) and re.fullmatch("[A-Za-z0-9_-]{1,100}", value) else None


def coordinates(raw):
    lat = raw.get("lat", raw.get("latitude"))
    lon = raw.get("lng", raw.get("lon", raw.get("longitude")))
    if type(lat) in (Decimal, float, int) and type(lon) in (Decimal, float, int):
        lat, lon = float(lat), float(lon)
        if valid_coordinates(lat, lon):
            return lat, lon
    return None, None


def select_place(city, candidates):
    scores = {}
    city_names = {folded(name) for name in (city.name, city.international_name) if name}
    for value in candidates:
        candidate = as_dict(value)
        country = candidate.get("country_code")
        if candidate.get("type") != "location" or not isinstance(country, str) or country.upper() != city.country_code.upper():
            continue
        identifier = external_id(candidate.get("id"))
        name = clean_text(candidate.get("name"), 150) or clean_text(candidate.get("default_name"), 150)
        if not identifier or not name:
            continue
        names = {folded(name), folded(clean_text(candidate.get("default_name"), 150) or name)}
        match = bool(city_names & names)
        place = OmioPlace(identifier, name, *coordinates(candidate), timezone_name(candidate.get("time_zone")))
        if valid_coordinates(city.latitude, city.longitude) and valid_coordinates(place.latitude, place.longitude):
            distance = distance_metres(city, place)
            if distance > (50_000 if match else 15_000):
                continue
        elif match:
            distance = None
        else:
            continue
        scores[identifier] = ((not match, distance if distance is not None else float("inf")), place)
    ranked = sorted(scores.values(), key=lambda item: item[0])
    if not ranked:
        return None
    if len(ranked) > 1:
        first, second = ranked[0][0], ranked[1][0]
        if first[0] == second[0] and (first[1] == second[1] or second[1] - first[1] < 2000):
            return None
    return ranked[0][1]


def international_query(city):
    query = clean_text(city.international_name, 150)
    if not query:
        raise OmioError(f"Для міста {city.name} немає міжнародної назви GeoNames. Заповніть довідник міст.")
    return query


class OmioPlaces:
    def __init__(self, client, cache_path=None):
        self.client = client
        self.cache_path = cache_path
        self.memory = {}

    def _persistent(self, key, entry=None):
        if self.cache_path is None:
            return None
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.cache_path, timeout=1)) as connection, connection:
                connection.execute("CREATE TABLE IF NOT EXISTS places (key TEXT PRIMARY KEY, stamp REAL, value TEXT)")
                if entry:
                    stamp, place = entry
                    connection.execute("DELETE FROM places WHERE stamp < ?", (stamp - PLACES_TTL.total_seconds(),))
                    connection.execute("INSERT OR REPLACE INTO places VALUES (?, ?, ?)",
                                       (key, stamp, json.dumps(vars(place))))
                else:
                    row = connection.execute("SELECT stamp, value FROM places WHERE key = ?", (key,)).fetchone()
                    if row:
                        return row[0], OmioPlace(**json.loads(row[1]))
        except (OSError, sqlite3.Error, ValueError, TypeError):
            return None
        return None

    def resolve(self, city, now):
        query = international_query(city)
        key = sha256(repr((city.name, query, city.country_code, city.latitude, city.longitude)).encode()).hexdigest()
        previous = self.memory.get(key) or self._persistent(key)
        stamp = now.timestamp()
        if previous and 0 <= stamp - previous[0] <= PLACES_TTL.total_seconds():
            return previous[1]
        payload = self.client.get("places", {"q": query, "type": "location", "locale": "en"})
        places = payload.get("places")
        if not isinstance(places, list):
            raise OmioError("API.SH не повернула список міст Omio.")
        place = select_place(city, places)
        if place:
            self.memory[key] = (stamp, place)
            self._persistent(key, (stamp, place))
        return place


def timezone_name(value):
    value = clean_text(value, 100)
    return value if value and zone(value) else None


def station(value, tz):
    raw = as_dict(value)
    city = raw.get("city_name", raw.get("city"))
    if isinstance(city, dict):
        city = city.get("name")
    return Station(external_id(raw.get("id")), clean_text(raw.get("name"), 255), clean_text(city, 150),
                   *coordinates(raw), timezone_name(tz) or timezone_name(raw.get("time_zone")))


def normalize_segment(raw, modes):
    raw = as_dict(raw)
    mode = raw.get("mode")
    if mode not in modes:
        return None
    origin = station(raw.get("from"), raw.get("departure_time_zone"))
    destination = station(raw.get("to"), raw.get("arrival_time_zone"))
    starts = timestamp_candidates(raw.get("departure"), origin)
    ends = timestamp_candidates(raw.get("arrival"), destination)
    options = [(a, b, elapsed_minutes(a, b)) for a in starts for b in ends if elapsed_minutes(a, b) > 0]
    if len(options) > 1:
        options = [option for option in options if option[2] == integer(raw.get("duration_min"))]
    if len(options) != 1:
        return None
    departure, arrival, duration = options[0]
    return Segment(origin, destination, departure, arrival, duration, clean_text(raw.get("operator"), 255),
                   safe_url(raw.get("operator_logo")), clean_text(raw.get("service"), 100),
                   clean_text(raw.get("class"), 100), mode)


def safe_url(value, *, omio=False):
    url = web_url(value)
    if not url:
        return None
    parts = urlsplit(url)
    host = parts.hostname.rstrip(".")
    sensitive = {"api_key", "apikey", "x-api-key", "x_api_key", "access_token", "authorization"}
    if (parts.scheme != "https" or host == "api.sh" or host.endswith(".api.sh")
            or "ash_live_" in unquote(url).lower()
            or set(key.lower() for key in parse_qs(parts.query, keep_blank_values=True)) & sensitive
            or (omio and host != "omio.com" and not host.endswith(".omio.com"))):
        return None
    return url


def money(value):
    if type(value) not in (int, float, Decimal):
        return None
    dec = Decimal(str(value))
    if dec.is_finite() and 0 <= dec <= Decimal("9999999999.99"):
        return dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return None


def fare_options(values):
    normalized = []
    for value in as_list(values)[:30]:
        if not isinstance(value, dict):
            continue
        amount = money(value.get("price"))
        normalized.append({
            "type": clean_text(value.get("type"), 100), "class": clean_text(value.get("class"), 100),
            "price": str(amount) if amount is not None else None, "available": flag(value.get("available")),
            "fare_id": clean_text(value.get("fare_id"), 150),
            "discounts": [label for item in as_list(value.get("discounts"))[:10] if (label := clean_text(item, 100))],
        })
    return normalized


def normalize_offer(raw, direction, currency, modes, search_url):
    raw = as_dict(raw)
    mode = raw.get("mode")
    if mode not in modes or raw.get("currency", currency) != currency:
        return None
    source_segments = as_list(raw.get("segments"))
    if not 1 <= len(source_segments) <= 20:
        return None
    segments = tuple(normalize_segment(segment, modes) for segment in source_segments)
    if any(segment is None for segment in segments) or any(
        instant(before.arrival) > instant(after.departure) for before, after in zip(segments, segments[1:])
    ):
        return None
    first, last = segments[0], segments[-1]
    for field_name, station_value, time_value in (("departure", first.origin, first.departure),
                                                  ("arrival", last.destination, last.arrival)):
        if raw.get(field_name) is not None and instant(time_value) not in {
            instant(value) for value in timestamp_candidates(raw[field_name], station_value)
        }:
            return None
    classes = list(dict.fromkeys(label for value in as_list(raw.get("classes"))[:20] if (label := clean_text(value, 100))))
    fares = fare_options(raw.get("fare_options"))
    price = money(raw.get("price"))
    details = {
        "id": external_id(raw.get("id")), "journey_id": external_id(raw.get("journey_id")),
        "status": clean_text(raw.get("status"), 50), "bookable": flag(raw.get("bookable")),
        "classes": classes, "fare_options": fares, "split_ticket": flag(raw.get("split_ticket")),
        "connection_guarantee": flag(raw.get("connection_guarantee")), "duration_min": integer(raw.get("duration_min")),
    }
    # ID провайдера можуть залежати від пошукової сесії. Ідентичність базується на маршруті та часі.
    identity = tuple((s.mode, s.origin.code or s.origin.name, s.destination.code or s.destination.name,
                      instant(s.departure).isoformat(), instant(s.arrival).isoformat(),
                      s.service_number or s.operator) for s in segments)
    key = sha256(repr(identity).encode()).hexdigest()
    booking = safe_url(raw.get("booking_url") or raw.get("booking_link"), omio=True)
    if booking and ("/results/" in urlsplit(booking).path or booking == search_url):
        booking = None
    return GroundOffer(
        key, mode, direction, segments, elapsed_minutes(first.departure, last.arrival),
        integer(raw.get("stops")) if integer(raw.get("stops")) is not None else len(segments) - 1,
        currency, price, "unknown" if price is not None else None,
        clean_text(raw.get("operator"), 255) or first.operator, safe_url(raw.get("operator_logo")) or first.logo,
        clean_text(" / ".join(classes), 100), integer(raw.get("tickets_left")), flag(raw.get("pet_friendly")),
        search_url, booking, details,
    )


def is_available(offer, group_size):
    status = folded(offer.details["status"] or "").replace(" ", "").replace("_", "")
    return (offer.details["bookable"] is not False
            and status not in {"soldout", "unavailable", "notavailable", "cancelled", "canceled"}
            and (offer.tickets_left is None or offer.tickets_left >= group_size))


def ranked_offers(offers, trip):
    priced = [offer.price for offer in offers if offer.price is not None]
    base_price = max(Decimal(1), min(priced, default=Decimal(1)))
    trip_minutes = max(1, (trip.end_date - trip.start_date).days + 1) * 1440

    def rank(offer):
        price = min(6, float(offer.price / base_price)) if offer.price is not None else 3
        transit = offer.duration / 240 + 8 * min(1, offer.duration / trip_minutes)
        late = offer.segments[-1].arrival.hour < 7 or offer.segments[-1].arrival.hour >= 22
        availability = 0 if offer.details["bookable"] is True else 1
        pets = {True: -3, None: 0, False: 8}[offer.pet_friendly] if trip.has_pets else 0
        return price + transit + offer.stops * (2 if trip.children_ages else 1) + late + availability + pets, offer.key

    return sorted(offers, key=rank)


def compatible(there, back, day):
    arrival, departure = there.segments[-1], back.segments[0]
    same_station = (arrival.destination.code and arrival.destination.code == departure.origin.code)
    buffer = timedelta(minutes=30 if same_station else 90)
    return (arrival.arrival.date() == day == back.segments[-1].arrival.date()
            and instant(departure.departure) - instant(arrival.arrival) >= buffer)


def select_offers(by_direction, trip):
    ranked = {direction: ranked_offers(by_direction[direction], trip) for direction in DIRECTIONS}
    if trip.start_date != trip.end_date:
        result = {direction: [] for direction in DIRECTIONS}
        for direction in DIRECTIONS:
            for mode in trip.modes:
                options = [offer for offer in ranked[direction] if offer.mode == mode]
                result[direction].extend(options[:DISPLAY_LIMIT])
        return result
    picked = {direction: {mode: {} for mode in trip.modes} for direction in DIRECTIONS}
    for there in ranked["outbound"]:
        for back in ranked["return"]:
            outward, homeward = picked["outbound"][there.mode], picked["return"][back.mode]
            if ((there.key in outward or len(outward) < DISPLAY_LIMIT)
                    and (back.key in homeward or len(homeward) < DISPLAY_LIMIT)
                    and compatible(there, back, trip.start_date)):
                outward[there.key], homeward[back.key] = there, back
    return {direction: [offer for mode in picked[direction].values() for offer in mode.values()]
            for direction in DIRECTIONS}


class OmioService:
    def __init__(self, client, places):
        self.client = client
        self.places = places
        self.cache = OrderedDict()

    def _direction(self, trip, direction, origin, destination, travel_date, passengers, limit, result):
        payload = self.client.get("search", {
            "from": origin.id, "to": destination.id, "date": travel_date.isoformat(),
            "modes": ",".join(trip.modes), "passenger_ages": ",".join(map(str, passengers)),
            "currency": trip.currency, "sort": "price", "limit": limit, "locale": "en", "fresh": 1,
        })
        trips = payload.get("trips")
        if not isinstance(trips, list) or payload.get("currency", trip.currency) != trip.currency:
            raise OmioError("API.SH не повернула список поїздок у потрібній валюті.")
        for field_name, place in (("from", origin), ("to", destination)):
            value = as_dict(payload.get(field_name)).get("id")
            if value is not None and external_id(value) != place.id:
                raise OmioError("API.SH повернула інший напрямок поїздки.")
        if payload.get("date", travel_date.isoformat()) != travel_date.isoformat():
            raise OmioError("API.SH повернула поїздки на іншу дату.")
        if payload.get("cached") is True:
            raise OmioError("API.SH повернула кеш постачальника замість свіжого пошуку.")
        coverage = as_dict(payload.get("modes"))
        if any(mode in coverage and as_dict(coverage[mode]).get("status") not in ("done", "notavailable")
               for mode in trip.modes):
            raise OmioError("API.SH не завершила пошук усіх вибраних видів транспорту.")
        result.received[direction] = len(trips)
        skipped = 0
        offers = {}
        search_url = safe_url(payload.get("url"), omio=True)
        for raw in trips:
            offer = normalize_offer(raw, direction, trip.currency, trip.modes, search_url)
            if not offer or offer.segments[0].departure.date() != travel_date:
                skipped += 1
                continue
            if not is_available(offer, len(passengers)):
                continue
            key = (offer.mode, offer.key)
            previous = offers.get(key)
            if not previous or ranked_offers([offer, previous], trip)[0] == offer:
                offers[key] = offer
        result.rejected[direction] = skipped
        if trips and skipped == len(trips):
            raise OmioError("API.SH не повернула жодної поїздки з перевірюваними сегментами.")
        return list(offers.values())

    def search(self, trip, *, adult_age=DEFAULT_ADULT_AGE, limit=PROVIDER_LIMIT, saved=None, refresh=False, now=None):
        if not trip.modes:
            return GroundResult(status="пошук не потрібен")
        if not trip.origin or not trip.destination or trip.end_date < trip.start_date or trip.currency not in CURRENCIES:
            raise ValueError("Перевірте міста, дати й валюту поїздки.")
        if type(limit) is not int or not 1 <= limit <= 300:
            raise ValueError("Ліміт поїздок має бути від 1 до 300.")
        passengers = trip.passengers(adult_age)
        now = now or datetime.now(timezone.utc)
        key = trip.cache_prefix(adult_age, limit)
        cached = max((item for item in (self.cache.get(key), saved) if item and item.fetched_at),
                     key=lambda item: item.fetched_at, default=None)
        if cached and not refresh and now - PRICES_TTL <= cached.fetched_at <= now:
            return replace(cached, status="кеш")
        result = GroundResult(fetched_at=now)
        try:
            for city in (trip.origin, trip.destination):
                international_query(city)
            origin = self.places.resolve(trip.origin, now)
            result.places = (origin, None)
            if not origin:
                raise OmioError(f"Omio не повернула однозначного збігу для міста {trip.origin.name}.")
            destination = self.places.resolve(trip.destination, now)
            result.places = (origin, destination)
            if not destination:
                raise OmioError(f"Omio не повернула однозначного збігу для міста {trip.destination.name}.")
            if origin.id == destination.id:
                raise OmioError("Міста відправлення та прибуття мають бути різними.")
            options = {
                "outbound": self._direction(trip, "outbound", origin, destination, trip.start_date, passengers, limit, result),
                "return": self._direction(trip, "return", destination, origin, trip.end_date, passengers, limit, result),
            }
        except OmioError as error:
            previous = {direction: [replace(offer, search_url=None, booking_url=None) for offer in cached.offers[direction]]
                        for direction in DIRECTIONS} if cached else result.offers
            return replace(result, offers=previous, places=result.places or (cached.places if cached else ()),
                           fetched_at=cached.fetched_at if cached else None,
                           status="попередні дані, доступність не підтверджена" if cached else "пошук не завершено",
                           errors=[str(error)])
        result.offers = select_offers(options, trip)
        if trip.start_date == trip.end_date and not any(result.offers.values()) and any(options.values()):
            result.status = "немає сумісної пари для поїздки одним днем"
        self.cache[key] = result
        self.cache.move_to_end(key)
        if len(self.cache) > 32:
            self.cache.popitem(last=False)
        return result
