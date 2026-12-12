from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import psycopg

from repositories.transport_repository import TransportRepository
from scripts.import_flights import DEMO
from services.airport_service import AirportService, airport_catalogue, select_airports
from services.flight_service import (
    FlightResult, FlightService, instant, normalize_offer, normalize_segment, sort_offers,
)
from services.serpapi_service import ENDPOINT, SerpApiClient


NOW = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
CATALOGUE = airport_catalogue()


def suggestions(*codes):
    return {"suggestions": [{"name": "Example", "type": "city", "airports": [{"id": code} for code in codes]}]}


def leg(origin, destination, departure, arrival, duration=120, number="AB 123"):
    return {
        "departure_airport": {"id": origin, "time": departure}, "arrival_airport": {"id": destination, "time": arrival},
        "duration": duration, "airline": "Example Air", "flight_number": number, "travel_class": "Economy",
        "airline_logo": "https://images.example.com/air.png",
    }


def itinerary(*legs, price=120):
    return {"flights": list(legs), "price": price, "type": "One way", "booking_token": "fixture-only"}


def outbound(price=120):
    return itinerary(leg("WAW", "CDG", "2026-12-20 08:00", "2026-12-20 10:00"), price=price)


def returning(departure="17:00", arrival="19:00", day=25):
    return itinerary(leg("CDG", "WAW", f"2026-12-{day} {departure}", f"2026-12-{day} {arrival}"))


def reply(value, status=200):
    return Mock(status_code=status, json=Mock(return_value=value))


class AirportTests(unittest.TestCase):
    def test_localized_city_coordinates_filter_foreign_and_distant_homonyms(self):
        candidates = [
            {"name": "Париж, Техас", "type": "city", "airports": [{"id": "JFK"}]},
            {"name": "Paris, France", "type": "city", "airports": [
                {"id": "CDG", "distance": "23 km"}, {"id": "ORY", "distance": "9 mi"},
                {"id": "LHR"}, {"id": "NCE"}]},
        ]
        result = select_airports(DEMO.destination, candidates, CATALOGUE)
        self.assertEqual({item.code for item in result}, {"CDG", "ORY"})
        without_coordinates = replace(DEMO.destination, latitude=None, longitude=None)
        self.assertEqual(select_airports(without_coordinates, candidates, CATALOGUE), ())

    def test_airport_cache_is_reused_across_service_instances(self):
        client = Mock()
        client.search.return_value = suggestions("WAW")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "airports.json"
            for _ in range(2):
                airports = AirportService(client, cache_path=path)
                self.assertEqual(airports.resolve(DEMO.origin, now=NOW)[0].code, "WAW")
            client.search.assert_called_once()
            client.search.reset_mock()
            other_day = NOW + timedelta(days=8)
            airports.resolve(DEMO.origin, now=other_day)
            client.search.assert_called_once()
            self.assertNotIn("Варшава", path.read_text(encoding="utf-8"))


class FlightNormalizationTests(unittest.TestCase):
    def test_passenger_groups_preserve_actual_ages(self):
        trip = replace(DEMO, adults=1, children_ages=(0, 1, 2, 11, 12, 17))
        self.assertEqual(trip.passengers(), {
            "adults": 3, "children": 2, "infants_in_seat": 1, "infants_on_lap": 1,
        })
        self.assertEqual(trip.children_ages, (0, 1, 2, 11, 12, 17))
        with self.assertRaises(ValueError):
            replace(trip, children_ages=(18,)).passengers()

    def test_overnight_flight_uses_distinct_timezones_and_utc_duration(self):
        segment = normalize_segment(leg("JFK", "LHR", "2026-12-20 22:00", "2026-12-21 10:00", 420), CATALOGUE)
        self.assertEqual((segment.origin.timezone, segment.destination.timezone), ("America/New_York", "Europe/London"))
        self.assertEqual(segment.duration, 420)
        self.assertEqual(instant(segment.departure).isoformat(), "2026-12-21T03:00:00+00:00")

    def test_dst_repeated_time_requires_duration_and_gap_is_rejected(self):
        mixed = leg("CDG", "WAW", "2026-10-25 02:30", "2026-10-25 05:00", 150)
        segment = normalize_segment(mixed, CATALOGUE)
        self.assertEqual(segment.departure.utcoffset(), timedelta(hours=1))
        self.assertIsNone(normalize_segment(mixed | {"duration": 121}, CATALOGUE))
        missing = leg("CDG", "WAW", "2026-03-29 02:30", "2026-03-29 05:00", 90)
        self.assertIsNone(normalize_segment(missing, CATALOGUE))

    def test_unknown_airport_needs_explicit_offset_and_wrong_type_is_rejected(self):
        missing = leg("XXX", "LHR", "2026-12-20 08:00", "2026-12-20 12:00")
        catalogue = {"LHR": CATALOGUE["LHR"]}
        self.assertIsNone(normalize_segment(missing, catalogue))
        missing["departure_airport"]["time"] += "+01:00"
        self.assertEqual(normalize_segment(missing, catalogue).duration, 300)
        self.assertIsNone(normalize_offer(outbound() | {"type": "Round trip"}, "outbound", "EUR", CATALOGUE))

    def test_stops_price_and_public_link_remain_distinct_from_booking(self):
        connection = itinerary(
            leg("WAW", "FRA", "2026-12-20 08:00", "2026-12-20 09:30", 90),
            leg("FRA", "CDG", "2026-12-20 11:00", "2026-12-20 12:15", 75, "XY 654"),
            price=Decimal("177.60"),
        )
        offer = normalize_offer(connection, "outbound", "EUR", CATALOGUE)
        self.assertEqual((offer.stops, offer.duration, offer.price, offer.price_basis), (1, 255, Decimal("177.60"), "unknown"))
        self.assertTrue(offer.search_url.startswith("https://www.google.com/travel/flights?"))
        self.assertNotIn("fixture-only", offer.search_url)
        self.assertIsNone(normalize_offer(connection | {"price": None}, "outbound", "EUR", CATALOGUE).price)
        direct = normalize_offer(outbound(200), "outbound", "EUR", CATALOGUE)
        self.assertEqual(sort_offers([offer, direct], replace(DEMO, children_ages=(5,)))[0], direct)


class FlightSearchTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock()
        self.client = SerpApiClient("fixture-key", session=self.session)
        self.airports = AirportService(self.client, catalogue=CATALOGUE)
        self.service = FlightService(self.client, self.airports)

    def responses(self, going, back):
        self.session.get.side_effect = [reply(suggestions("WAW", "WMI")), reply(suggestions("CDG", "ORY")),
                                        reply(going), reply(back)]

    def test_four_requests_for_two_one_way_directions_and_cache(self):
        self.responses({"best_flights": [outbound()], "other_flights": [outbound(111)]},
                       {"other_flights": [returning()]})
        trip = replace(DEMO, children_ages=(5, 12), has_pets=True, budget=Decimal("3000"))
        result = self.service.search(trip, now=NOW)
        self.assertFalse(result.errors)
        self.assertEqual(self.client.request_count, 4)
        self.assertEqual(result.received, {"outbound": 2, "return": 1})
        self.assertEqual(result.offers["outbound"][0].price, 111)
        for index, day in ((2, "2026-12-20"), (3, "2026-12-25")):
            call = self.session.get.call_args_list[index]
            self.assertEqual(call.args[0], ENDPOINT)
            params = call.kwargs["params"]
            self.assertEqual((params["type"], params["outbound_date"], params["adults"], params["children"]),
                             (2, day, 3, 1))
            self.assertNotIn("booking_token", params)
            self.assertNotIn("return_date", params)
        self.assertEqual(self.service.search(trip, now=NOW).status, "кеш")
        self.assertEqual(self.client.request_count, 4)
        self.session.get.side_effect = [reply({"best_flights": [outbound()]}), reply({}, 503)]
        stale = self.service.search(trip, now=NOW + timedelta(minutes=16))
        self.assertEqual(stale.fetched_at, NOW)
        self.assertIn("не підтверджена", stale.status)
        self.assertEqual([len(stale.offers[key]) for key in ("outbound", "return")], [1, 1])
        self.assertEqual(self.client.request_count, 6)

    def test_no_flight_and_no_suitable_airports(self):
        self.service.search(replace(DEMO, need_flight=False), now=NOW)
        self.session.get.assert_not_called()
        self.session.get.side_effect = [reply(suggestions("LHR")), reply(suggestions("CDG"))]
        report = self.service.search(DEMO, now=NOW)
        self.assertIn("Не знайдено відповідних аеропортів", report.errors[0])
        self.assertEqual(self.client.request_count, 2)

    def test_same_day_keeps_only_compatible_pairs(self):
        trip = replace(DEMO, end_date=DEMO.start_date)
        self.responses({"best_flights": [outbound()]}, {"best_flights": [
            returning("11:00", "13:00", 20), returning("12:00", "14:00", 20), returning("23:00", "23:55", 20),
        ]})
        report = self.service.search(trip, now=NOW)
        self.assertEqual([offer.segments[0].departure.hour for offer in report.offers["return"]], [12, 23])
        self.session.get.side_effect = [reply({"best_flights": [outbound()]}),
                                        reply({"best_flights": [returning("11:59", "13:59", 20)]})]
        report = self.service.search(trip, refresh=True, now=NOW)
        self.assertFalse(any(report.offers.values()))
        self.assertIn("немає перевіреної пари", report.status)


DSN = os.environ.get("PRIAMUI_TRANSPORT_TEST_DSN")


@unittest.skipUnless(DSN, "Потрібна окрема тимчасова PostgreSQL для транспорту.")
class TransportRepositoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not psycopg.conninfo.conninfo_to_dict(DSN).get("dbname", "").startswith("priamui_test_"):
            raise ValueError("Очікується тимчасова БД priamui_test_*.")
        cls.repository = TransportRepository(lambda: psycopg.connect(DSN))
        schema = Path(__file__).resolve().parents[1] / "database" / "schema.sql"
        with psycopg.connect(DSN) as connection:
            if connection.execute("SELECT to_regclass('public.transport_offers')").fetchone()[0]:
                raise ValueError("Очікується порожня тимчасова БД.")
            connection.execute(schema.read_text(encoding="utf-8"))
            cls.user = connection.execute("""
                INSERT INTO users (name, email, password_hash) VALUES ('Test','flight@example.invalid','fixture') RETURNING id
            """).fetchone()[0]
            cls.cities = []
            for city in (DEMO.origin, DEMO.destination):
                country_id = connection.execute("INSERT INTO countries (name,code) VALUES (%s,%s) RETURNING id",
                                                (city.country, city.country_code)).fetchone()[0]
                city_id = connection.execute("""
                    INSERT INTO cities (name,country_id,latitude,longitude) VALUES (%s,%s,%s,%s) RETURNING id
                """, (city.name, country_id, city.latitude, city.longitude)).fetchone()[0]
                cls.cities.append(city_id)

    def setUp(self):
        with psycopg.connect(DSN) as connection:
            self.trip_id = connection.execute("""
                INSERT INTO trips (user_id, city_id, start_date, end_date, budget, currency)
                VALUES (%s,%s,%s,%s,3000,'EUR') RETURNING id
            """, (self.user, self.cities[1], DEMO.start_date, DEMO.end_date)).fetchone()[0]
            connection.execute("""
                INSERT INTO trip_preferences (trip_id, need_flight, departure_city_id, has_pets)
                VALUES (%s,true,%s,true)
            """, (self.trip_id, self.cities[0]))
            connection.execute("""
                INSERT INTO travelers (trip_id, traveler_type, age)
                VALUES (%s,'adult',NULL), (%s,'adult',NULL), (%s,'child',5), (%s,'child',12)
            """, (self.trip_id,) * 4)
        self.trip = self.repository.trip(self.trip_id)

    def batch(self):
        connection = itinerary(
            leg("WAW", "FRA", "2026-12-20 08:00", "2026-12-20 09:30", 90, "AA 100"),
            leg("FRA", "CDG", "2026-12-20 11:00", "2026-12-20 12:15", 75, "AA 200"),
        )
        return FlightResult(offers={"outbound": [normalize_offer(connection, "outbound", "EUR", CATALOGUE)],
                                     "return": [normalize_offer(returning(), "return", "EUR", CATALOGUE)]},
                            fetched_at=NOW)

    def test_repeat_import_persists_order_selection_and_non_flight_rows(self):
        self.assertEqual(self.trip.children_ages, (5, 12))
        self.assertEqual(self.trip.origin.name, DEMO.origin.name)
        batch = self.batch()
        self.assertEqual(self.repository.save_flights(self.trip_id, self.trip, batch), (2, 3))
        with psycopg.connect(DSN) as connection:
            chosen = connection.execute("""
                UPDATE transport_offers SET is_selected = true WHERE trip_id = %s AND direction = 'outbound' RETURNING id
            """, (self.trip_id,)).fetchone()[0]
            connection.execute("""
                INSERT INTO transport_offers (trip_id,transport_type,direction,departure_city_id,arrival_city_id,
                  departure_time,arrival_time,duration_minutes,currency,source)
                VALUES (%s,'train','outbound',%s,%s,'2026-12-20 08:00+00','2026-12-20 09:00+00',60,'EUR','example')
            """, (self.trip_id, *self.cities))
        later = replace(batch, fetched_at=NOW + timedelta(minutes=20))
        self.assertEqual(self.repository.save_flights(self.trip_id, self.trip, later), (2, 3))
        self.assertEqual(self.repository.save_flights(self.trip_id, self.trip, batch), (0, 0))
        cached = self.repository.load_flights(self.trip_id, self.trip, CATALOGUE)
        there = cached.offers["outbound"][0]
        self.assertEqual((there.price_basis, there.price), ("unknown", Decimal("120")))
        self.assertEqual([segment.flight_number for segment in there.segments], ["AA 100", "AA 200"])
        self.assertEqual(there.segments[0].departure.utcoffset(), timedelta(hours=1))
        self.assertEqual(there.segments[0].logo, "https://images.example.com/air.png")
        self.assertEqual(there.travel_class, "Economy")
        with psycopg.connect(DSN) as connection:
            self.assertEqual(connection.execute("""
                SELECT id, is_selected FROM transport_offers WHERE trip_id = %s AND is_selected
            """, (self.trip_id,)).fetchall(), [(chosen, True)])
            self.assertEqual(connection.execute("""
                SELECT count(*) FROM transport_offers WHERE trip_id = %s AND transport_type = 'train'
            """, (self.trip_id,)).fetchone()[0], 1)

    def test_invalid_later_segment_rolls_back_batch(self):
        batch = self.batch()
        offer = batch.offers["outbound"][0]
        batch.offers["outbound"] = [replace(offer, segments=(offer.segments[0], replace(offer.segments[1], duration=-1)))]
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.repository.save_flights(self.trip_id, self.trip, batch)
        self.assertIsNone(self.repository.load_flights(self.trip_id, self.trip, CATALOGUE))
