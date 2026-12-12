from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
from math import log10
import json
import re
from urllib.parse import parse_qs, urlsplit

from services.overpass_service import valid_coordinates
from services.place_service import distance_metres
from services.serpapi_service import SerpApiError
from services.tourism_http import clean_text, web_url


ENGINE = "google_hotels"
PROVIDER = "serpapi_google_hotels"
CURRENCIES = ("UAH", "EUR", "USD", "GBP", "PLN", "CZK", "CHF")
DEFAULT_LIMIT = 10
MAX_LIMIT = 40
MAX_PAGES = 3
MAX_DETAILS = 5
CACHE_TTL = timedelta(minutes=15)


@dataclass(frozen=True)
class Stay:
    city: str
    country: str
    check_in: date
    check_out: date
    adults: int
    children_ages: tuple[int, ...] = ()
    currency: str = "EUR"
    rooms_count: int | None = 1
    has_pets: bool = False
    need_accommodation: bool = True
    budget: Decimal | None = None
    latitude: float | None = None
    longitude: float | None = None

    def parameters(self):
        if not self.need_accommodation or self.check_in == self.check_out:
            return None
        if self.check_out < self.check_in:
            raise ValueError("Дата виїзду має бути пізнішою за дату заїзду.")
        if not clean_text(self.city, 150) or not clean_text(self.country, 100):
            raise ValueError("Вкажіть місто та країну.")
        if not (1 <= self.adults <= 20 and self.adults + len(self.children_ages) <= 20
                and all(type(age) is int and 0 <= age <= 17 for age in self.children_ages)):
            raise ValueError("Перевірте кількість дорослих і вік дітей. Максимум 20 мандрівників.")
        if not self.rooms_count or self.rooms_count < 1 or self.currency not in CURRENCIES:
            raise ValueError("Перевірте кількість кімнат і валюту.")
        params = {
            "q": f"{self.city}, {self.country}", "check_in_date": self.check_in.isoformat(),
            "check_out_date": self.check_out.isoformat(), "adults": self.adults,
            "children": len(self.children_ages), "currency": self.currency, "hl": "en", "gl": "ua", "no_cache": "true",
        }
        if self.children_ages:
            params["children_ages"] = ",".join(str(max(1, age)) for age in self.children_ages)
        if self.has_pets:
            params["amenities"] = 19
        return params

    def cache_prefix(self):
        budget = str(self.budget.normalize()) if self.budget is not None else None
        context = (self.parameters(), self.children_ages, self.rooms_count, budget, self.latitude, self.longitude)
        fingerprint = sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()
        return f"v1:{fingerprint}:"


@dataclass(frozen=True)
class Price:
    value: Decimal
    basis: str


@dataclass(frozen=True)
class Offer:
    key: str
    name: str
    currency: str
    property_token: str | None = None
    accommodation_type: str | None = None
    description: str | None = None
    address: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    nightly: Price | None = None
    total: Price | None = None
    rating: Decimal | None = None
    reviews_count: int | None = None
    pet_friendly: bool | None = None
    child_friendly: bool | None = None
    amenities: tuple[str, ...] = ()
    image_url: str | None = None
    booking_url: str | None = None
    website_url: str | None = None
    property_url: str | None = None


@dataclass
class AccommodationResult:
    offers: list[Offer] = field(default_factory=list)
    received: int | None = 0
    cache: str = "оновлено"
    fetched_at: datetime | None = None
    errors: list[str] = field(default_factory=list)


def mapping(value):
    return value if isinstance(value, dict) else {}


def items(value):
    return value if isinstance(value, list) else []


def number(value, maximum):
    if type(value) not in (int, float, Decimal, str):
        return None
    try:
        decimal = Decimal(str(value))
        if decimal.is_finite() and 0 <= decimal <= maximum:
            return decimal.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        pass
    return None


def parse_price(raw):
    maximum = Decimal("9999999999.99")
    for field_name, basis in (("extracted_after_taxes_fees", "after_tax"),
                              ("extracted_before_taxes_fees", "before_tax"),
                              ("extracted_display_price", "unspecified"),
                              ("extracted_lowest", "unspecified")):
        value = number(mapping(raw).get(field_name), maximum)
        if value is not None:
            return Price(value, basis)
    return None


def public_url(value):
    url = web_url(value)
    if not url:
        return None
    parts = urlsplit(url)
    host = parts.hostname.rstrip(".")
    keys = {key.casefold() for key in parse_qs(parts.query, keep_blank_values=True)}
    if host == "serpapi.com" or host.endswith(".serpapi.com") or keys & {"api_key", "apikey"}:
        return None
    return url


def direct_booking(value):
    url = public_url(value)
    if url:
        parts = urlsplit(url)
        if parts.hostname in {"www.google.com", "google.com"}:
            if parts.path == "/travel/clk":
                target = parse_qs(parts.query).get("pcurl", [None])[0]
                url = public_url(target)
                if url and urlsplit(url).hostname not in {"www.google.com", "google.com"}:
                    return url
            return None
    return url


def text_items(value):
    return tuple(dict.fromkeys(text for item in items(value) if (text := clean_text(item, 200))))


def amenity_state(amenities, excluded, kind):
    included = {item.casefold().replace("-", " ") for item in amenities}
    denied = {item.casefold().replace("-", " ") for item in excluded}
    if kind == "pet":
        yes, no = {"pet friendly", "pets allowed"}, {"no pets", "pets not allowed", "not pet friendly"}
    else:
        yes, no = {"child friendly", "kid friendly", "family friendly"}, {"adults only", "not child friendly", "no children"}
    if no & (included | denied) or yes & denied:
        return False
    return True if yes & included else None


def property_token(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_+/=-]{1,2048}", value) else None


def normalize_offer(raw, currency):
    raw = mapping(raw)
    name = clean_text(raw.get("name"), 255)
    if not name:
        return None
    token = property_token(raw.get("property_token"))
    kind = clean_text(raw.get("type"), 100)
    address = clean_text(raw.get("address"))
    coordinates = mapping(raw.get("gps_coordinates"))
    lat, lon = coordinates.get("latitude"), coordinates.get("longitude")
    if type(lat) in (int, float, Decimal) and type(lon) in (int, float, Decimal):
        lat, lon = float(lat), float(lon)
    if not valid_coordinates(lat, lon):
        lat = lon = None
    link = public_url(raw.get("link"))
    property_url = link if kind != "hotel" else None
    if link and kind == "hotel":
        parts = urlsplit(link)
        if parts.hostname in {"www.google.com", "google.com", "maps.google.com"} and parts.path.startswith(("/maps", "/travel/")):
            property_url = link
    if not (token or address or lat is not None or link):
        return None
    fallback = sha256(json.dumps((name.casefold(), address, lat, lon, link)).encode()).hexdigest() if not token else None
    amenities = text_items(raw.get("amenities"))
    excluded = text_items(raw.get("excluded_amenities"))
    links = (mapping(source).get("link") for key in ("featured_prices", "prices") for source in items(raw.get(key)))
    booking = next((url for link_value in links if (url := direct_booking(link_value))), None)
    image = next((url for entry in items(raw.get("images")) for key in ("thumbnail", "original_image")
                  if (url := public_url(mapping(entry).get(key)))), None) or public_url(raw.get("thumbnail"))
    reviews = raw.get("reviews")
    same_currency = raw.get("currency", currency) == currency
    return Offer(
        key="p:" + token if token else "f:" + fallback, name=name, currency=currency, property_token=token,
        accommodation_type=kind, description=clean_text(raw.get("description"), 4000), address=address,
        latitude=lat, longitude=lon, nightly=parse_price(raw.get("rate_per_night")) if same_currency else None,
        total=parse_price(raw.get("total_rate")) if same_currency else None,
        rating=number(raw.get("overall_rating"), 5),
        reviews_count=reviews if type(reviews) is int and 0 <= reviews <= 2_147_483_647 else None,
        amenities=amenities, pet_friendly=amenity_state(amenities, excluded, "pet"),
        child_friendly=amenity_state(amenities, excluded, "child"), image_url=image, booking_url=booking,
        website_url=link if kind == "hotel" and not property_url else None, property_url=property_url,
    )


def rank_offers(offers, stay, limit):
    def rank(offer):
        # Навіть підтверджена ціна нижче межі бюджету не гарантує ціну для всієї групи.
        cost = offer.total
        if stay.budget is None or cost is None:
            budget_score = 0
        elif cost.value > stay.budget:
            budget_score = -5 if cost.basis == "after_tax" else -3
        else:
            budget_score = (2 if stay.rooms_count == 1 else 1) * (1 if cost.basis == "after_tax" else 0.5)
        pet_score = {True: 7, None: 0, False: -12}[offer.pet_friendly] if stay.has_pets else 0
        child_score = {True: 3, None: 0, False: -6}[offer.child_friendly] if stay.children_ages else 0
        location_score = 0
        if (valid_coordinates(stay.latitude, stay.longitude)
                and valid_coordinates(offer.latitude, offer.longitude)):
            location_score = 2 / (1 + distance_metres(stay, offer) / 2000)
        score = (budget_score + pet_score + child_score + location_score
                 + float(offer.rating or 0) + min(2, log10(1 + (offer.reviews_count or 0)) / 2))
        return (-score, offer.name.casefold(), offer.key)

    return sorted(offers, key=rank)[:limit]


def combine_offer(original, detailed):
    # Деталі тієї самої пропозиції можуть доповнити поля першої сторінки.
    updates = {name: value for name, value in vars(detailed).items()
               if name not in ("key", "property_token", "currency") and value is not None and value != ()}
    for name in ("nightly", "total"):
        current, incoming = getattr(original, name), updates.get(name)
        priority = {"after_tax": 2, "before_tax": 1, "unspecified": 0}
        if current and incoming and priority[current.basis] > priority[incoming.basis]:
            updates.pop(name)
    if detailed.amenities:
        updates["amenities"] = tuple(dict.fromkeys(original.amenities + detailed.amenities))
    return replace(original, **updates)


class AccommodationService:
    def __init__(self, client):
        self.client = client
        self.cache = OrderedDict()

    def search(self, stay, *, limit=DEFAULT_LIMIT, pages=1, details=0, refresh=False, saved=None, now=None):
        if not (1 <= limit <= MAX_LIMIT and 1 <= pages <= MAX_PAGES and 0 <= details <= MAX_DETAILS):
            raise ValueError("Перевірте ліміти пропозицій, сторінок і деталей.")
        parameters = stay.parameters()
        if parameters is None:
            return AccommodationResult(cache="пошук не потрібен")
        now = now or datetime.now(timezone.utc)
        key = (stay.cache_prefix(), limit, pages, details)
        memory = self.cache.get(key)
        if not refresh:
            for candidate, label in ((memory, "кеш процесу"), (saved, "кеш PostgreSQL")):
                if candidate and candidate.fetched_at and now - CACHE_TTL <= candidate.fetched_at <= now:
                    if label == "кеш процесу" or (pages == 1 and not details and len(candidate.offers) >= limit):
                        return replace(candidate, cache=label, offers=rank_offers(candidate.offers, stay, limit))
        received = 0
        offers = {}
        next_token = None
        seen_tokens = set()
        try:
            for _ in range(pages):
                request = {**parameters, "next_page_token": next_token} if next_token else parameters
                payload = self.client.search(ENGINE, request)
                if mapping(payload.get("search_parameters")).get("currency", stay.currency) != stay.currency:
                    raise SerpApiError("SerpApi повернула іншу валюту пошуку.")
                properties = payload.get("properties")
                if not isinstance(properties, list):
                    raise SerpApiError("SerpApi не повернула список properties.")
                received += len(properties)
                normalized = [offer for entry in properties if (offer := normalize_offer(entry, stay.currency))]
                if properties and not normalized:
                    raise SerpApiError("SerpApi не повернула придатних пропозицій.")
                for offer in normalized:
                    previous = offers.get(offer.key)
                    offers[offer.key] = combine_offer(previous, offer) if previous else offer
                next_token = property_token(mapping(payload.get("serpapi_pagination")).get("next_page_token"))
                if len(offers) >= limit or not next_token or next_token in seen_tokens:
                    break
                seen_tokens.add(next_token)
        except SerpApiError as error:
            available = [item for item in (memory, saved) if item and item.fetched_at]
            fallback = max(available, key=lambda item: item.fetched_at, default=None)
            return AccommodationResult(
                rank_offers(fallback.offers, stay, limit) if fallback else [], received,
                "попередні дані, ціни й доступність не підтверджені" if fallback else "кеш відсутній",
                fallback.fetched_at if fallback else None, [str(error)],
            )

        errors = []
        if details:
            candidates = [offer for offer in rank_offers(offers.values(), stay, len(offers))
                          if offer.property_token and (not offer.address or not offer.booking_url
                                                       or not offer.image_url or stay.has_pets and offer.pet_friendly is None
                                                       or stay.children_ages and offer.child_friendly is None
                                                       or not offer.total or offer.total.basis != "after_tax")]
            for offer in candidates[:min(details, limit)]:
                try:
                    data = self.client.search(ENGINE, {**parameters, "property_token": offer.property_token})
                    if mapping(data.get("search_parameters")).get("currency", stay.currency) != stay.currency:
                        raise SerpApiError("SerpApi повернула іншу валюту деталей.")
                    if data.get("property_token") not in (None, offer.property_token):
                        raise SerpApiError("SerpApi повернула деталі іншого об’єкта.")
                    detailed = normalize_offer({**data, "property_token": offer.property_token}, stay.currency)
                    if not detailed:
                        raise SerpApiError("SerpApi не повернула придатних деталей житла.")
                    offers[offer.key] = combine_offer(offer, detailed)
                except SerpApiError as error:
                    errors.append(str(error))
                    break
        result = AccommodationResult(rank_offers(offers.values(), stay, limit), received, fetched_at=now, errors=errors)
        if not errors:
            self.cache[key] = result
            self.cache.move_to_end(key)
            if len(self.cache) > 32:
                self.cache.popitem(last=False)
        return result
