from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import psycopg
import requests

from repositories.transport_repository import TransportRepository
from scripts.import_ground_transport import DEMO
from services.omio_service import (
    BASE_URL, DEFAULT_ADULT_AGE, PROVIDER_LIMIT, GroundResult, OmioClient, OmioError, OmioPlaces,
    OmioService, is_available, normalize_offer, ranked_offers, select_offers, select_place,
)


NOW = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
SEARCH_URL = "https://www.omio.com/app/search-frontend/results/example/train?locale=en"


def place(identifier, city, name, **changes):
    return {"id": identifier, "type": "location", "name": name, "country_code": city.country_code,
            "lat": city.latitude, "lng": city.longitude, "time_zone": "Europe/Paris", **changes}


WARSAW = place(1, DEMO.origin, "Warsaw")
PARIS = place(2, DEMO.destination, "Paris")


def response(payload, status=200, headers=None):
    return Mock(status_code=status, headers=headers or {}, json=Mock(return_value=payload))


def segment(mode, start, end, origin="Warsaw station", destination="Paris station", service="AB123", **changes):
    return {
        "mode": mode, "from": {"id": origin.replace(" ", "_"), "name": origin, "lat": 52.23, "lng": 21.01},
        "to": {"id": destination.replace(" ", "_"), "name": destination},
        "departure": start, "arrival": end, "departure_time_zone": "Europe/Warsaw",
        "arrival_time_zone": "Europe/Paris", "operator": "Example", "service": service, **changes,
    }


def route(*segments, mode=None, **changes):
    return {
        "id": "123", "journey_id": "-456", "mode": mode or segments[0]["mode"], "departure": segments[0]["departure"],
        "arrival": segments[-1]["arrival"], "currency": "EUR", "price": Decimal("100.50"),
        "status": "available", "bookable": True, "tickets_left": 12, "classes": ["Standard"],
        "fare_options": [{"type": "ONE_WAY", "class": "Standard", "price": Decimal("100.50"), "available": True}],
        "split_ticket": False, "connection_guarantee": True, "segments": list(segments), **changes,
    }


def outbound(mode="train", **changes):
    return route(segment(mode, "2026-12-20T08:00:00+01:00", "2026-12-20T14:00:00+01:00"), **changes)


def returning(mode="bus", day=25, start="15:00:00", end="21:00:00", **changes):
    return route(segment(mode, f"2026-12-{day}T{start}+01:00", f"2026-12-{day}T{end}+01:00",
                         "Paris station", "Warsaw station"), **changes)


class OmioPlaceTests(unittest.TestCase):
    def test_matches_localized_city_by_distance_and_country(self):
        options = [
            place(9, DEMO.destination, "Paris", country_code="US"),
            place(8, DEMO.destination, "Paris station", type="station"),
            place(7, DEMO.destination, "Other Paris", lat=44.5),
            PARIS,
        ]
        selected = select_place(DEMO.destination, options)
        self.assertEqual((selected.id, selected.name), ("2", "Paris"))
        self.assertIsNone(select_place(DEMO.destination, options[:-1]))
        self.assertIsNone(select_place(DEMO.destination, [PARIS, {**PARIS, "id": 11}]))

    def test_reuses_place_cache_between_invocations(self):
        client = Mock()
        client.get.return_value = {"places": [WARSAW]}
        with TemporaryDirectory() as temp:
            path = Path(temp) / "places.sqlite3"
            for _ in range(2):
                self.assertEqual(OmioPlaces(client, path).resolve(DEMO.origin, NOW).id, "1")
            client.get.assert_called_once_with("places", {"q": "Warsaw", "type": "location", "locale": "en"})
            OmioPlaces(client, path).resolve(DEMO.origin, NOW + timedelta(days=8))
            self.assertEqual(client.get.call_count, 2)


class OmioNormalizationTests(unittest.TestCase):
    def test_multimodal_night_trip_keeps_offsets_order_and_details(self):
        legs = [
            segment("train", "2026-12-20T21:00:00+01:00", "2026-12-20T23:00:00+01:00", destination="Transfer"),
            segment("bus", "2026-12-20T23:30:00+01:00", "2026-12-21T04:30:00+00:00",
                    origin="Transfer", arrival_time_zone="Europe/London", service="BN876"),
        ]
        raw = route(*legs, split_ticket=True, operator_logo="https://static.omio.design/logo.png",
                    booking_url="https://www.omio.com/booking/example")
        offer = normalize_offer(raw, "outbound", "EUR", DEMO.modes, SEARCH_URL)
        self.assertEqual([leg.mode for leg in offer.segments], ["train", "bus"])
        self.assertEqual((offer.duration, offer.stops, offer.segments[-1].arrival.day), (510, 1, 21))
        self.assertEqual(offer.segments[-1].arrival.utcoffset(), timedelta(0))
        self.assertEqual(offer.segments[-1].service_number, "BN876")
        self.assertEqual(offer.segments[0].origin.latitude, 52.23)
        self.assertEqual((offer.price, offer.price_basis), (Decimal("100.50"), "unknown"))
        self.assertEqual(offer.details["fare_options"][0]["price"], "100.50")
        self.assertEqual(offer.details["journey_id"], "-456")
        self.assertTrue(offer.details["split_ticket"])
        self.assertEqual(offer.search_url, SEARCH_URL)
        self.assertEqual(offer.booking_url, "https://www.omio.com/booking/example")

    def test_unavailable_group_and_unsafe_links(self):
        raw = outbound(tickets_left=3, booking_url="https://api.api.sh/internal?x-api-key=fixture")
        offer = normalize_offer(raw, "outbound", "EUR", DEMO.modes, None)
        self.assertFalse(is_available(offer, 4))
        self.assertTrue(is_available(offer, 3))
        self.assertIsNone(offer.booking_url)
        self.assertIsNone(offer.pet_friendly)
        self.assertFalse(is_available(replace(offer, details={**offer.details, "bookable": False}), 1))
        self.assertIsNone(normalize_offer(outbound("flight"), "outbound", "EUR", DEMO.modes, None))
        unknown = normalize_offer(outbound(price=None, tickets_left=None), "outbound", "EUR", DEMO.modes, None)
        self.assertIsNone(unknown.price)
        self.assertIsNone(unknown.price_basis)
        self.assertTrue(is_available(unknown, 4))
        result_url = normalize_offer(outbound(booking_url=SEARCH_URL), "outbound", "EUR", DEMO.modes, SEARCH_URL)
        self.assertIsNone(result_url.booking_url)

    def test_same_day_keeps_compatible_cross_mode_pairs(self):
        trip = replace(DEMO, end_date=DEMO.start_date)
        there = normalize_offer(outbound(), "outbound", "EUR", trip.modes, None)
        early = normalize_offer(returning(day=20, start="14:29:00"), "return", "EUR", trip.modes, None)
        later = normalize_offer(returning(day=20, start="14:45:00"), "return", "EUR", trip.modes, None)
        result = select_offers({"outbound": [there], "return": [early, later]}, trip)
        self.assertEqual(result, {"outbound": [there], "return": [later]})

    def test_import_ranking_accounts_for_children_pets_and_travel_time(self):
        trip = replace(DEMO, has_pets=True, children_ages=(5,), end_date=DEMO.start_date + timedelta(days=1))
        normal = normalize_offer(outbound(pet_friendly=True, price=150), "outbound", "EUR", trip.modes, None)
        long = replace(normal, key="long", price=Decimal("90"), pet_friendly=False, duration=1000, stops=2)
        self.assertEqual(ranked_offers([long, normal], trip), [normal, long])

    def test_timezone_and_sequence_validation(self):
        later = segment("train", "2026-12-20T13:00:00+01:00", "2026-12-20T15:00:00+01:00")
        raw = route(outbound()["segments"][0], later)
        self.assertIsNone(normalize_offer(raw, "outbound", "EUR", DEMO.modes, None))
        warning = outbound()
        warning["segments"][0]["arrival_time_zone"] = "Europe/London"
        self.assertIsNone(normalize_offer(warning, "outbound", "EUR", DEMO.modes, None))


class OmioRequestTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock()
        self.client = OmioClient("fixture-only", session=self.session)
        self.service = OmioService(self.client, OmioPlaces(self.client))

    def replies(self, outbound_data, returning_data):
        self.session.get.side_effect = [
            response({"places": [WARSAW], "credits_used": 1}), response({"places": [PARIS], "credits_used": 1}),
            outbound_data, returning_data,
        ]

    def test_exact_requests_credits_and_prices_cache(self):
        self.replies(response({"trips": [outbound(), outbound(tickets_left=0)], "url": SEARCH_URL, "credits_used": 1}),
                     response({"trips": [returning()], "credits_used": 1}))
        trip = replace(DEMO, children_ages=(0, 12), has_pets=True)
        result = self.service.search(trip, adult_age=37, now=NOW)
        self.assertEqual((self.client.requests, self.client.credits), (4, 4))
        self.assertEqual([len(batch) for batch in result.offers.values()], [1, 1])
        req = self.session.get.call_args_list[2]
        self.assertEqual(req.args[0], BASE_URL + "/search")
        self.assertEqual(req.kwargs["headers"]["x-api-key"], "fixture-only")
        self.assertNotIn("fixture-only", str(req.kwargs["params"]))
        self.assertEqual(req.kwargs["params"], {
            "from": "1", "to": "2", "date": "2026-12-20", "modes": "train,bus", "passenger_ages": "37,37,0,12",
            "currency": "EUR", "sort": "price", "limit": PROVIDER_LIMIT, "locale": "en", "fresh": 1, "raw": 0,
        })
        self.assertEqual(self.session.get.call_args_list[3].kwargs["params"]["from"], "2")
        self.assertEqual(self.service.search(trip, adult_age=37, now=NOW).status, "кеш")
        self.assertEqual(self.client.requests, 4)
        self.assertEqual(trip.children_ages, (0, 12))

    def test_only_requested_bus_and_no_search_without_preference(self):
        self.service.search(replace(DEMO, need_train=False, need_bus=False), now=NOW)
        self.session.get.assert_not_called()
        self.replies(response({"trips": [outbound("bus")]}), response({"trips": [returning()]}))
        trip = replace(DEMO, need_train=False)
        report = self.service.search(trip, now=NOW)
        self.assertEqual({offer.mode for offers in report.offers.values() for offer in offers}, {"bus"})
        self.assertEqual(self.session.get.call_args_list[2].kwargs["params"]["modes"], "bus")

    def test_international_names_are_required_before_any_paid_request(self):
        no_name = replace(DEMO, destination=replace(DEMO.destination, international_name=None))
        report = self.service.search(no_name, now=NOW)
        self.assertIn("немає міжнародної назви GeoNames", report.errors[0])
        self.session.get.assert_not_called()

    def test_international_query_still_rejects_other_country(self):
        wrong = {"id": 408339, "type": "location", "name": "Varva", "country_code": "UA",
                 "lat": 50.49503, "lng": 32.71968}
        self.session.get.return_value = response({"places": [wrong]})
        report = self.service.search(DEMO, now=NOW)
        self.assertIn("не повернула однозначного збігу", report.errors[0])
        self.assertEqual(self.session.get.call_args.kwargs["params"]["q"], "Warsaw")
        self.assertEqual(self.client.requests, 1)

    def test_empty_results_distinct_from_partial_and_stale_fallback(self):
        self.replies(response({"trips": [outbound()], "url": SEARCH_URL}), response({"trips": [returning()]}))
        old = self.service.search(DEMO, now=NOW)
        self.session.get.side_effect = [response({"trips": [outbound()]}),
                                        response({"trips": [], "modes": {"train": {"status": "pending"}}})]
        stale = self.service.search(DEMO, now=NOW + timedelta(minutes=6))
        self.assertTrue(stale.errors)
        self.assertEqual(stale.fetched_at, old.fetched_at)
        self.assertIsNone(stale.offers["outbound"][0].search_url)
        self.assertIn("не підтверджена", stale.status)
        self.session.get.side_effect = [response({"error": "not found"}, 404, {"x-credits-used": "1"}),
                                        response({"trips": []})]
        empty = self.service.search(DEMO, now=NOW + timedelta(minutes=6), refresh=True)
        self.assertFalse(empty.errors)
        self.assertFalse(any(empty.offers.values()))

    def test_http_errors_never_surface_secrets(self):
        self.session.get.side_effect = [response({"error": "fixture-only"}, 402),
                                        response({"error": "fixture-only"}, 429, {"Retry-After": "4"}),
                                        requests.Timeout("fixture-only"), response({}, 503)]
        for phrase in ("402", "4 с", "вчасно", "503"):
            with self.assertRaisesRegex(OmioError, phrase) as caught:
                self.client.get("search", {})
            self.assertNotIn("fixture-only", str(caught.exception))
        self.assertEqual(self.client.requests, 4)


DSN = os.environ.get("PRIAMUI_OMIO_TEST_DSN")


@unittest.skipUnless(DSN, "Потрібна окрема тимчасова PostgreSQL для Omio.")
class OmioRepositoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not psycopg.conninfo.conninfo_to_dict(DSN).get("dbname", "").startswith("priamui_test_"):
            raise ValueError("Очікується тимчасова БД priamui_test_*.")
        cls.repository = TransportRepository(lambda: psycopg.connect(DSN))
        root = Path(__file__).resolve().parents[1]
        with psycopg.connect(DSN) as conn:
            if conn.execute("SELECT to_regclass('public.transport_offers')").fetchone()[0]:
                raise ValueError("Очікується порожня тимчасова БД.")
            conn.execute((root / "database" / "schema.sql").read_text(encoding="utf-8"))
            cls.user = conn.execute("""
                INSERT INTO users(name,email,password_hash) VALUES ('Example','omio@example.invalid','fixture') RETURNING id
            """).fetchone()[0]
            cls.cities = []
            for city in (DEMO.origin, DEMO.destination):
                country = conn.execute("INSERT INTO countries(name,code) VALUES (%s,%s) RETURNING id",
                                       (city.country, city.country_code)).fetchone()[0]
                cls.cities.append(conn.execute("""
                    INSERT INTO cities(name,country_id,latitude,longitude,international_name)
                    VALUES (%s,%s,%s,%s,%s) RETURNING id
                """, (city.name, country, city.latitude, city.longitude, city.international_name)).fetchone()[0])

    def setUp(self):
        with psycopg.connect(DSN) as conn:
            self.trip_id = conn.execute("""
                INSERT INTO trips(user_id,city_id,start_date,end_date,budget,currency)
                VALUES (%s,%s,%s,%s,3000,'EUR') RETURNING id
            """, (self.user, self.cities[1], DEMO.start_date, DEMO.end_date)).fetchone()[0]
            conn.execute("""
                INSERT INTO trip_preferences(trip_id,need_flight,need_bus,need_train,has_pets,departure_city_id)
                VALUES (%s,true,true,true,true,%s)
            """, (self.trip_id, self.cities[0]))
            for kind, age in (("adult", None), ("adult", None), ("child", 5), ("child", 12)):
                conn.execute("INSERT INTO travelers(trip_id,traveler_type,age) VALUES (%s,%s,%s)", (self.trip_id, kind, age))
        self.trip = self.repository.ground_trip(self.trip_id)

    def batch(self):
        route_with_change = route(
            segment("train", "2026-12-20T08:00:00+01:00", "2026-12-20T11:00:00+01:00", destination="Transfer"),
            segment("bus", "2026-12-20T11:45:00+01:00", "2026-12-20T15:30:00+01:00", origin="Transfer", service="CD123"),
        )
        return GroundResult(
            {"outbound": [normalize_offer(route_with_change, "outbound", "EUR", DEMO.modes, SEARCH_URL)],
             "return": [normalize_offer(returning(), "return", "EUR", DEMO.modes, SEARCH_URL)]},
            places=(select_place(DEMO.origin, [WARSAW]), select_place(DEMO.destination, [PARIS])), fetched_at=NOW,
        )

    def save(self, batch):
        return self.repository.save_ground(self.trip_id, self.trip, batch, DEFAULT_ADULT_AGE, PROVIDER_LIMIT)

    def test_roundtrip_metadata_no_duplicates_and_preserves_existing_flight(self):
        self.assertEqual(self.trip.passengers(30), (30, 30, 5, 12))
        self.assertEqual((self.trip.origin.name, self.trip.origin.international_name), ("Варшава", "Warsaw"))
        with psycopg.connect(DSN) as conn:
            flight = conn.execute("""
                INSERT INTO transport_offers(trip_id,source,transport_type,direction,departure_city_id,arrival_city_id,
                  departure_time,arrival_time,duration_minutes,currency,is_selected)
                VALUES (%s,'serpapi_google_flights','flight','outbound',%s,%s,
                        '2026-12-20 08:00+00','2026-12-20 10:00+00',120,'EUR',true) RETURNING id
            """, (self.trip_id, *self.cities)).fetchone()[0]
            conn.execute("""
                INSERT INTO transport_segments(transport_offer_id,segment_order,transport_type,departure_time,arrival_time)
                VALUES (%s,1,'flight','2026-12-20 08:00+00','2026-12-20 10:00+00')
            """, (flight,))
        batch = self.batch()
        self.assertEqual(self.save(batch), (2, 3))
        with psycopg.connect(DSN) as conn:
            selected = conn.execute("""
                UPDATE transport_offers SET is_selected=true WHERE trip_id=%s AND transport_type='train' RETURNING id
            """, (self.trip_id,)).fetchone()[0]
        replacement = self.batch()
        replacement.offers["outbound"][0] = replace(replacement.offers["outbound"][0], price=Decimal("90"))
        replacement.fetched_at = NOW + timedelta(minutes=10)
        self.assertEqual(self.save(replacement), (2, 3))
        self.assertEqual(self.save(batch), (0, 0))
        cached = self.repository.load_ground(self.trip_id, self.trip, DEFAULT_ADULT_AGE, PROVIDER_LIMIT)
        self.assertEqual([item.id for item in cached.places], ["1", "2"])
        offer = cached.offers["outbound"][0]
        self.assertEqual([leg.mode for leg in offer.segments], ["train", "bus"])
        self.assertEqual([leg.service_number for leg in offer.segments], ["AB123", "CD123"])
        self.assertEqual((offer.price, offer.price_basis), (Decimal("90"), "unknown"))
        self.assertEqual(offer.details["id"], "123")
        self.assertEqual(offer.search_url, SEARCH_URL)
        with psycopg.connect(DSN) as conn:
            self.assertEqual(conn.execute("SELECT id FROM transport_offers WHERE trip_id=%s AND is_selected ORDER BY id",
                                          (self.trip_id,)).fetchall(), [(flight,), (selected,)])
            self.assertEqual(conn.execute("SELECT count(*) FROM transport_segments WHERE transport_offer_id=%s",
                                          (flight,)).fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT count(*) FROM transport_offers WHERE trip_id=%s",
                                          (self.trip_id,)).fetchone()[0], 3)

    def test_rollback_both_modes_on_later_invalid_segment(self):
        batch = self.batch()
        offer = batch.offers["return"][0]
        batch.offers["return"][0] = replace(offer, segments=(replace(offer.segments[0], duration=-1),))
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.save(batch)
        self.assertIsNone(self.repository.load_ground(self.trip_id, self.trip, DEFAULT_ADULT_AGE, PROVIDER_LIMIT))

    def test_successful_empty_refresh_supersedes_cache_without_deleting_rows(self):
        batch = self.batch()
        self.assertEqual(self.save(batch), (2, 3))
        empty_at = NOW + timedelta(minutes=2)
        self.assertEqual(self.save(GroundResult(fetched_at=empty_at)), (0, 0))
        cached = self.repository.load_ground(self.trip_id, self.trip, DEFAULT_ADULT_AGE, PROVIDER_LIMIT)
        self.assertEqual(cached.fetched_at, empty_at)
        self.assertFalse(any(cached.offers.values()))
        self.assertEqual(self.save(replace(batch, fetched_at=NOW + timedelta(minutes=1))), (0, 0))
        with psycopg.connect(DSN) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM transport_offers WHERE trip_id=%s",
                                          (self.trip_id,)).fetchone()[0], 2)
        self.assertEqual(self.save(replace(batch, fetched_at=NOW + timedelta(minutes=3))), (2, 3))
