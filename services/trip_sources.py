"""Підготовка сумісних вибірок до транзакції публікації."""

from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import requests

from repositories.accommodation_repository import AccommodationRepository
from repositories.place_repository import PlaceRepository
from repositories.transport_repository import TransportRepository, offer_values
from services.accommodation_service import AccommodationResult, AccommodationService, CACHE_TTL, DEFAULT_LIMIT, PROVIDER, Stay
from services.airport_service import AirportService
from services.flight_service import FlightResult, FlightService, FlightTrip, SOURCE as FLIGHTS, CACHE_TTL as FLIGHT_TTL
from services.itinerary_selection import transport_choice
from services.omio_service import (
    DEFAULT_ADULT_AGE, PROVIDER_LIMIT, PRICES_TTL, SOURCE as GROUND, GroundResult, GroundTrip,
    OmioClient, OmioPlaces, OmioService,
)
from services.geoapify_service import DEFAULT_RADIUS, NEARBY_RADIUS
from services.city_cover import fetch_cover
from services.place_service import collect_places, needs_enrichment
from services.serpapi_service import SerpApiClient
from services.tourism_http import PROJECT_URL, WIKIDATA_REQUEST_LIMIT, TourismHTTP
from services.wikidata_discovery_service import DiscoveryCache


ROOT = Path(__file__).resolve().parents[1]
GROUND_OPTIONS = (DEFAULT_ADULT_AGE, PROVIDER_LIMIT)


@dataclass
class Batch:
    source: str
    query: Stay | FlightTrip | GroundTrip
    result: AccommodationResult | FlightResult | GroundResult

    @property
    def prefix(self):
        if self.source == GROUND:
            return self.query.cache_prefix(*GROUND_OPTIONS)
        return self.query.cache_prefix()

    def fresh(self, now):
        ttl = {PROVIDER: CACHE_TTL, FLIGHTS: FLIGHT_TTL, GROUND: PRICES_TTL}[self.source]
        stamp = self.result.fetched_at
        return stamp is not None and now - ttl <= stamp <= now

    def store(self, conn, trip_id, original_stay):
        # Репозиторії отримують спільне підключення без права закривати зовнішню транзакцію.
        def shared():
            return nullcontext(conn)

        if self.source == PROVIDER:
            if self.result.cache == "оновлено":
                AccommodationRepository(shared).save(trip_id, self.query, self.result.offers,
                                                     self.result.fetched_at, original_stay=original_stay)
        elif self.source == FLIGHTS:
            TransportRepository(shared).save_flights(trip_id, self.query, self.result)
        else:
            TransportRepository(shared).save_ground(trip_id, self.query, self.result, *GROUND_OPTIONS)

    def identities(self):
        prefix = self.prefix
        if self.source == PROVIDER:
            for offer in self.result.offers:
                yield self.source, prefix + offer.key, self.result.fetched_at, None, None
        else:
            for direction, offers in self.result.offers.items():
                for offer in offers:
                    mode = "flight" if self.source == FLIGHTS else offer.mode
                    yield self.source, prefix + offer.key, self.result.fetched_at, direction, mode


def restrict_offers(snapshot, batches):
    # Старі рядки зберігаються в БД, але не конкурують із поточною відповіддю.
    allowed = {key for batch in batches for key in batch.identities()}
    for group in ("transport", "hotels"):
        snapshot[group] = [
            row for row in snapshot[group]
            if (row.get("source") or row.get("provider"), row["external_id"], row["fetched_at"],
                row.get("direction"), row.get("transport_type")) in allowed
        ]


def stay_dates(snapshot, batches):
    trip = snapshot["trip"]
    if not trip["modes"]:
        return trip["start_date"], trip["end_date"]
    # Приміряємо транспорт до запиту житла до запису нових пропозицій у БД.
    previous = {(row["source"], row["direction"], row["external_id"]): row for row in snapshot["transport"]}
    preview = []
    for batch in batches:
        prefix = batch.prefix
        for direction, offers in batch.result.offers.items():
            for offer in offers:
                key, fields, segments = offer_values(batch.query, offer)
                saved = previous.get((batch.source, direction, prefix + key), {})
                preview.append({
                    **fields, "id": saved.get("id", 2**31 + len(preview)), "is_selected": saved.get("is_selected", False),
                    "transport_type": getattr(offer, "mode", "flight"),
                    "segments": [{"transport_type": leg.mode, "operator": leg.operator} for leg in offer.segments],
                    "departure_timezone": segments[0]["departure_timezone"],
                    "arrival_timezone": segments[-1]["arrival_timezone"],
                    "departure_latitude": segments[0]["departure_latitude"],
                    "departure_longitude": segments[0]["departure_longitude"],
                    "tickets_left": getattr(offer, "tickets_left", None),
                    "pet_friendly": getattr(offer, "pet_friendly", None),
                    "provider_details": getattr(offer, "details", None),
                })
    there, back, _, _ = transport_choice(trip, preview, [])
    if there and back:
        return there["arrival_local"].date(), back["departure_local"].date()
    return trip["start_date"], trip["end_date"]


class TripSources:
    def __init__(self, connect, config):
        self.places = PlaceRepository(connect)
        self.transport = TransportRepository(connect)
        self.hotels = AccommodationRepository(connect)
        self.config = config

    def cover(self, trip):
        """Фото міста для обкладинки: з будь-якої попередньої подорожі до цього міста або з Вікіпедії."""
        saved = self.places.city_cover(trip["city_id"])
        if saved:
            return saved
        city = self.places.city_names(trip["city_id"])
        with requests.Session() as session:
            http = TourismHTTP(self.config.get("PRIAMUI_API_CONTACT") or PROJECT_URL, session=session, limit=6)
            return fetch_cover(http, city)

    def discover(self, trip):
        city = self.places.trip_city(trip["id"])
        cached = self.places.load(city["id"])
        now = datetime.now(timezone.utc)
        search = DEFAULT_RADIUS, NEARBY_RADIUS
        current = self.places.search_is_current(city["id"], *search, now)
        # Wikidata Query Service має власний кеш і не залежить від Geoapify.
        wikidata_cache = (DiscoveryCache(ROOT / ".wikidata-cache")
                          if str(self.config.get("PRIAMUI_WIKIDATA_DISCOVERY", "1")).strip() != "0" else None)
        wikidata_due = bool(wikidata_cache) and not wikidata_cache.is_fresh(
            city["latitude"], city["longitude"], DEFAULT_RADIUS, NEARBY_RADIUS, now)
        if current and not wikidata_due and cached and not any(needs_enrichment(p, now) for p in cached):
            return []
        key = self.config.get("GEOAPIFY_API_KEY")
        if not key and not cached:
            return ["Пошук місць недоступний. Використовуємо лише збережені дані."]
        discover = not current and bool(key)
        localities = self.places.localities(city["id"]) if discover or wikidata_due else ()
        with requests.Session() as session:
            http = TourismHTTP(self.config.get("PRIAMUI_API_CONTACT") or PROJECT_URL, session=session,
                               limit=WIKIDATA_REQUEST_LIMIT)
            report = collect_places(http, city["latitude"], city["longitude"], cached, now=now,
                                    refresh=discover, enrich_only=not discover, progressive=True,
                                    country=city["country_code"], api_key=key, interests=city["interests"],
                                    nearby_radius=NEARBY_RADIUS, city=city, localities=localities,
                                    wikidata=wikidata_cache if wikidata_due else None, summaries=True)
        changed = report.changed()
        if changed:
            coverage = search if discover and "Geoapify" not in report.errors and not report.cached else None
            self.places.save(city["id"], changed, now=now, search=coverage)
        if report.errors or not current and (not key or report.cached):
            return ["Частину даних про туристичні місця не вдалося оновити. Уточніть умови відвідування."]
        if not report.places:
            return ["Пошук не повернув нових місць. Перевірте актуальність збережених даних."]
        return []

    def flights(self, trip_id):
        query = self.transport.trip(trip_id)
        with requests.Session() as session:
            client = SerpApiClient(self.config.get("SERPAPI_API_KEY"), session=session)
            airports = AirportService(client, cache_path=ROOT / ".flight-cache" / "airports.json")
            saved = self.transport.load_flights(trip_id, query, airports.catalogue)
            result = FlightService(client, airports).search(query, saved=saved)
        return Batch(FLIGHTS, query, result)

    def ground(self, trip_id):
        query = self.transport.ground_trip(trip_id)
        with requests.Session() as session:
            client = OmioClient(self.config.get("APISH_API_KEY"), session=session)
            places = OmioPlaces(client, cache_path=ROOT / ".omio-cache" / "places.sqlite3")
            saved = self.transport.load_ground(trip_id, query, *GROUND_OPTIONS)
            result = OmioService(client, places).search(query, saved=saved)
        return Batch(GROUND, query, result)

    def accommodation(self, trip_id, stay):
        saved = self.hotels.load(trip_id, stay)
        now = datetime.now(timezone.utc)
        # Навіть коротка попередня вибірка придатна до завершення строку дії ціни.
        limit = DEFAULT_LIMIT
        if saved and now - CACHE_TTL <= saved.fetched_at <= now:
            limit = min(limit, len(saved.offers))
        with requests.Session() as session:
            client = SerpApiClient(self.config.get("SERPAPI_API_KEY"), session=session)
            result = AccommodationService(client).search(stay, saved=saved, limit=limit, now=now)
        return Batch(PROVIDER, stay, result)
