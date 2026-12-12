from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import logging
import os
from pathlib import Path
import unittest
from unittest.mock import Mock

import psycopg
import requests

from repositories.accommodation_repository import AccommodationRepository
from services.accommodation_service import (
    AccommodationService, Price, Stay, normalize_offer, parse_price, rank_offers,
)
from services.serpapi_service import ENDPOINT, KEY_FILTER, SerpApiClient, SerpApiError


STAY = Stay("Париж", "Франція", date(2026, 12, 20), date(2026, 12, 25), 2,
            latitude=48.85, longitude=2.35, budget=Decimal("3000"))
NOW = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)


def hotel(token="first", **fields):
    return {"name": "Example Hotel", "type": "hotel", "property_token": token, **fields}


def reply(body, status=200):
    return Mock(status_code=status, json=Mock(return_value=body))


class AccommodationTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock()
        self.client = SerpApiClient("example-api-key", session=self.session)
        self.service = AccommodationService(self.client)

    def test_parameters_and_no_rooms_parameter(self):
        self.session.get.return_value = reply({"properties": []})
        stay = replace(STAY, children_ages=(0, 12), rooms_count=2, has_pets=True)
        result = self.service.search(stay, now=NOW)
        request, = self.session.get.call_args.args
        self.assertEqual(request, ENDPOINT)
        params = self.session.get.call_args.kwargs["params"]
        self.assertEqual(params, {
            "engine": "google_hotels", "q": "Париж, Франція", "check_in_date": "2026-12-20",
            "check_out_date": "2026-12-25", "adults": 2, "children": 2, "children_ages": "1,12",
            "currency": "EUR", "hl": "en", "gl": "ua", "amenities": 19, "no_cache": "true",
            "api_key": "example-api-key",
        })
        self.assertEqual(stay.children_ages, (0, 12))
        self.assertFalse(result.errors)

    def test_does_not_query_without_accommodation_or_nights(self):
        for stay in (replace(STAY, need_accommodation=False), replace(STAY, check_out=STAY.check_in)):
            self.assertEqual(self.service.search(stay).offers, [])
        self.session.get.assert_not_called()

    def test_price_normalization_preserves_tax_basis_and_missing_amount(self):
        self.assertEqual(parse_price({"extracted_after_taxes_fees": Decimal("99.995"),
                                      "extracted_before_taxes_fees": 80}), Price(Decimal("100.00"), "after_tax"))
        self.assertEqual(parse_price({"extracted_after_taxes_fees": "NaN", "extracted_before_taxes_fees": 80}),
                         Price(Decimal("80.00"), "before_tax"))
        self.assertEqual(parse_price({"extracted_lowest": 0}), Price(Decimal("0.00"), "unspecified"))
        self.assertIsNone(parse_price({"extracted_display_price": True, "extracted_lowest": 10**10}))
        self.assertIsNone(normalize_offer(hotel(currency="USD", total_rate={"extracted_after_taxes_fees": 123}),
                                          "EUR").total)

    def test_normalization_of_documented_fields_links_and_amenities(self):
        offer = normalize_offer(hotel(
            description="Quiet house", address="Example address",
            gps_coordinates={"latitude": Decimal("48.85"), "longitude": Decimal("2.35")},
            overall_rating=4.9, reviews=12, amenities=["Pet-friendly", "Kid-friendly"],
            images=[{"thumbnail": "https://images.example.com/x"}], link="https://hotel.example.com/",
            prices=[{"link": "https://serpapi.com/search.json?property_token=x"},
                    {"link": "https://www.google.com/travel/clk?pcurl=https%3A%2F%2Fbook.example.com%2Fstay"}],
        ), "EUR")
        self.assertEqual((offer.latitude, offer.longitude), (48.85, 2.35))
        self.assertEqual(offer.address, "Example address")
        self.assertEqual(offer.rating, Decimal("4.90"))
        self.assertEqual(offer.reviews_count, 12)
        self.assertTrue(offer.pet_friendly)
        self.assertTrue(offer.child_friendly)
        self.assertEqual(offer.website_url, "https://hotel.example.com/")
        self.assertEqual(offer.booking_url, "https://book.example.com/stay")
        self.assertEqual(offer.image_url, "https://images.example.com/x")
        rental = normalize_offer(hotel(type="vacation rental", link="https://rental.example.com/"), "EUR")
        self.assertIsNone(rental.website_url)
        self.assertEqual(rental.property_url, "https://rental.example.com/")
        self.assertIsNone(rental.booking_url)
        maps = normalize_offer(hotel(link="https://www.google.com/maps/place/Example"), "EUR")
        self.assertIsNone(maps.website_url)
        self.assertEqual(maps.property_url, "https://www.google.com/maps/place/Example")
        self.assertIsNone(maps.booking_url)

    def test_missing_and_invalid_metadata_are_unknown(self):
        offer = normalize_offer(hotel(
            overall_rating=6, reviews=-1, gps_coordinates={"latitude": 95, "longitude": 0},
            link="https://hotel.example.com/?api_key=bad",
            images=[{"thumbnail": "https://api.serpapi.com/image"}],
            excluded_amenities=["Pets allowed"],
        ), "EUR")
        self.assertIsNone(offer.latitude)
        self.assertIsNone(offer.rating)
        self.assertIsNone(offer.reviews_count)
        self.assertIsNone(offer.image_url)
        self.assertIsNone(offer.website_url)
        self.assertIsNone(offer.child_friendly)
        self.assertFalse(offer.pet_friendly)
        self.assertIsNone(normalize_offer({"name": "Without reliable ID"}, "EUR"))

    def test_ranking_prefers_verified_needs_and_budget_without_multiplying_rooms(self):
        def offer(token, amount, **data):
            return normalize_offer(hotel(token, total_rate={"extracted_after_taxes_fees": amount}, **data), "EUR")

        preferred = offer("match", 2000, amenities=["Pet-friendly", "Kid-friendly"], overall_rating=4)
        disallowed = offer("no-pets", 200, excluded_amenities=["No pets"], overall_rating=5)
        unknown = offer("unknown", 200, overall_rating=5)
        expensive = offer("expensive", 4000, amenities=["Pet-friendly", "Kid-friendly"], overall_rating=4)
        stay = replace(STAY, has_pets=True, children_ages=(5,), rooms_count=2)
        ranked = rank_offers([disallowed, unknown, preferred, expensive], stay, 4)
        self.assertEqual([item.property_token for item in ranked], ["match", "expensive", "unknown", "no-pets"])
        self.assertEqual(ranked[0].total.value, Decimal("2000"))

    def test_rank_includes_distance_and_review_count(self):
        near = normalize_offer(hotel("near", gps_coordinates={"latitude": 48.85, "longitude": 2.35},
                                     overall_rating=4, reviews=10), "EUR")
        far = normalize_offer(hotel("far", gps_coordinates={"latitude": 48.0, "longitude": 2.35},
                                    overall_rating=4, reviews=10), "EUR")
        popular = replace(near, key="popular", reviews_count=4000)
        self.assertEqual(rank_offers([far, near, popular], STAY, 3), [popular, near, far])

    def test_cached_result_and_changed_stay_or_expiration(self):
        self.session.get.return_value = reply({"properties": [hotel()]})
        result = self.service.search(STAY, limit=1, now=NOW)
        self.assertEqual(result.cache, "оновлено")
        self.assertEqual(self.service.search(STAY, limit=1, now=NOW).cache, "кеш процесу")
        self.assertEqual(AccommodationService(self.client).search(
            STAY, limit=1, saved=result, now=NOW).cache, "кеш PostgreSQL")
        self.assertEqual(self.session.get.call_count, 1)
        self.service.search(replace(STAY, rooms_count=2), limit=1, now=NOW)
        self.service.search(STAY, limit=1, now=NOW + timedelta(minutes=16))
        self.assertEqual(self.session.get.call_count, 3)

    def test_falls_back_to_stale_data_on_malformed_or_failed_response(self):
        self.session.get.return_value = reply({"properties": [hotel()]})
        old = self.service.search(STAY, now=NOW)
        for response in (reply({"properties": [None]}), reply({"properties": {}}), reply({}, 503),
                         reply({"search_parameters": {"currency": "USD"}, "properties": [hotel()]})):
            self.session.get.return_value = response
            result = self.service.search(STAY, now=NOW + timedelta(hours=1), refresh=True)
            self.assertEqual(result.offers, old.offers)
            self.assertEqual(result.fetched_at, NOW)
            self.assertIn("не підтверджені", result.cache)
            self.assertTrue(result.errors)

    def test_bounded_pagination_details_and_duplicate_properties(self):
        first = hotel(total_rate={"extracted_after_taxes_fees": 550})
        self.session.get.side_effect = [
            reply({"properties": [first], "serpapi_pagination": {"next_page_token": "CBI="}}),
            reply({"properties": [first, hotel("second")]}),
            reply(hotel(address="Example address", total_rate={"extracted_before_taxes_fees": 400})),
        ]
        result = self.service.search(STAY, limit=2, pages=2, details=1, now=NOW)
        self.assertEqual((result.received, len(result.offers), self.client.request_count), (3, 2, 3))
        self.assertEqual(self.session.get.call_args_list[1].kwargs["params"]["next_page_token"], "CBI=")
        self.assertEqual(self.session.get.call_args_list[2].kwargs["params"]["property_token"], "first")
        self.assertEqual(result.offers[0].address, "Example address")
        self.assertEqual(result.offers[0].total.value, 550)

    def test_quota_network_and_log_messages_hide_the_key(self):
        self.session.get.side_effect = [reply({"error": "example-api-key"}, 429),
                                        reply({"error": "No credits for example-api-key"}),
                                        requests.Timeout("example-api-key")]
        for expected in ("429", "квоту", "вчасно"):
            with self.assertRaisesRegex(SerpApiError, expected) as caught:
                self.client.search("google_hotels", {})
            self.assertNotIn("example-api-key", str(caught.exception))
        record = logging.LogRecord("urllib3.connectionpool", logging.DEBUG, "", 0, "GET %s",
                                   ("/search.json?api_key=example-api-key&engine=google_hotels",), None)
        self.assertTrue(KEY_FILTER.filter(record))
        self.assertNotIn("example-api-key", record.getMessage())
        self.assertEqual(self.client.request_count, 3)


DSN = os.environ.get("PRIAMUI_ACCOMMODATION_TEST_DSN")


@unittest.skipUnless(DSN, "Потрібна окрема тестова PostgreSQL для житла.")
class AccommodationRepositoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database = psycopg.conninfo.conninfo_to_dict(DSN).get("dbname", "")
        if not database.startswith("priamui_test_"):
            raise ValueError("Потрібна тимчасова БД priamui_test_*.")
        cls.repository = AccommodationRepository(lambda: psycopg.connect(DSN))
        with psycopg.connect(DSN) as connection:
            if connection.execute("SELECT to_regclass('public.accommodation_offers')").fetchone()[0]:
                raise ValueError("Потрібна порожня тимчасова БД.")
            schema = Path(__file__).resolve().parents[1] / "database" / "schema.sql"
            connection.execute(schema.read_text(encoding="utf-8"))
            country = connection.execute("INSERT INTO countries (name, code) VALUES (%s, %s) RETURNING id",
                                         (STAY.country, "FR")).fetchone()[0]
            cls.city = connection.execute("""
                INSERT INTO cities (name, country_id, latitude, longitude) VALUES (%s,%s,%s,%s) RETURNING id
            """, (STAY.city, country, STAY.latitude, STAY.longitude)).fetchone()[0]
            cls.user = connection.execute("""
                INSERT INTO users (name, email, password_hash) VALUES (%s,%s,%s) RETURNING id
            """, ("Example", "hotels@example.invalid", "fixture")).fetchone()[0]

    def setUp(self):
        with psycopg.connect(DSN) as connection:
            self.trip_id = connection.execute("""
                INSERT INTO trips (user_id, city_id, start_date, end_date, budget, currency)
                VALUES (%s,%s,%s,%s,%s,%s) RETURNING id
            """, (self.user, self.city, STAY.check_in, STAY.check_out, STAY.budget, STAY.currency)).fetchone()[0]
            connection.execute("""
                INSERT INTO trip_preferences (trip_id, need_accommodation, rooms_count, has_pets)
                VALUES (%s,true,2,true)
            """, (self.trip_id,))
            connection.execute("""
                INSERT INTO travelers (trip_id, traveler_type, age)
                VALUES (%s,'adult',NULL), (%s,'adult',NULL), (%s,'child',0), (%s,'child',12)
            """, (self.trip_id,) * 4)
        self.stay = self.repository.trip(self.trip_id)

    def test_repeat_save_updates_price_preserves_selection_and_scopes_cache(self):
        self.assertEqual(self.stay.children_ages, (0, 12))
        self.assertEqual(self.stay.adults, 2)
        self.assertTrue(self.stay.has_pets)
        offer = normalize_offer(hotel(total_rate={"extracted_after_taxes_fees": 500},
                                      rate_per_night={"extracted_before_taxes_fees": 90}), "EUR")
        self.assertEqual(self.repository.save(self.trip_id, self.stay, [offer, offer], NOW), 1)
        with psycopg.connect(DSN) as connection:
            record_id, selected = connection.execute("""
                SELECT id, is_selected FROM accommodation_offers WHERE trip_id = %s
            """, (self.trip_id,)).fetchone()
            self.assertFalse(selected)
            connection.execute("UPDATE accommodation_offers SET is_selected = true WHERE id = %s", (record_id,))
        newer = replace(offer, total=Price(Decimal("510"), "after_tax"))
        self.assertEqual(self.repository.save(self.trip_id, self.stay, [newer], NOW + timedelta(minutes=20)), 1)
        self.assertEqual(self.repository.save(self.trip_id, self.stay, [offer], NOW), 0)
        with psycopg.connect(DSN) as connection:
            rows = connection.execute("""
                SELECT id, is_selected, price_per_night, total_price FROM accommodation_offers WHERE trip_id = %s
            """, (self.trip_id,)).fetchall()
        self.assertEqual(rows, [(record_id, True, Decimal("90.00"), Decimal("510.00"))])
        self.assertEqual(self.repository.load(self.trip_id, self.stay).offers[0].property_token, "first")
        self.assertIsNone(self.repository.load(self.trip_id, replace(self.stay, rooms_count=3)))

    def test_transaction_rolls_back_if_a_later_offer_is_invalid(self):
        offer = normalize_offer(hotel(), "EUR")
        broken = replace(offer, key="p:broken", rating=Decimal("9"))
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.repository.save(self.trip_id, self.stay, [offer, broken], NOW)
        self.assertIsNone(self.repository.load(self.trip_id, self.stay))

    def test_prices_and_public_links_round_trip_through_postgresql_cache(self):
        items = [
            hotel("third", link="https://hotel.example.com/",
                  rate_per_night={"extracted_before_taxes_fees": 100, "extracted_display_price": 95},
                  total_rate={"extracted_display_price": 510}),
            hotel("fourth", type="vacation rental", link="https://property.example.com/",
                  rate_per_night={"extracted_after_taxes_fees": 90, "extracted_before_taxes_fees": 80},
                  prices=[{"link": "https://serpapi.com/search.json"}]),
            hotel("fifth"),
        ]
        offers = [normalize_offer(item, "EUR") for item in items]
        self.assertEqual(self.repository.save(self.trip_id, self.stay, offers, NOW), 3)
        cached = self.repository.load(self.trip_id, self.stay)
        client = Mock()
        reused = AccommodationService(client).search(self.stay, limit=3, now=NOW, saved=cached)
        client.search.assert_not_called()
        self.assertEqual(reused.cache, "кеш PostgreSQL")
        by_token = {item.property_token: item for item in reused.offers}
        self.assertEqual(by_token["third"].nightly, Price(Decimal("100.00"), "before_tax"))
        self.assertEqual(by_token["third"].total, Price(Decimal("510.00"), "unspecified"))
        self.assertEqual(by_token["third"].website_url, "https://hotel.example.com/")
        self.assertIsNone(by_token["third"].booking_url)
        self.assertEqual(by_token["fourth"].nightly, Price(Decimal("90.00"), "after_tax"))
        self.assertEqual(by_token["fourth"].property_url, "https://property.example.com/")
        self.assertIsNone(by_token["fourth"].booking_url)
        self.assertIsNone(by_token["fifth"].total)
        self.assertIsNone(by_token["fifth"].property_url)

    def test_price_constraints_reject_unpaired_amount_and_status(self):
        offer = normalize_offer(hotel(), "EUR")
        self.repository.save(self.trip_id, self.stay, [offer], NOW)
        for assignment in ("price_per_night = 100", "total_price_tax_status = 'after_tax'",
                           "total_price = 100, total_price_tax_status = 'invalid'"):
            with self.assertRaises(psycopg.errors.CheckViolation):
                with psycopg.connect(DSN) as connection:
                    connection.execute(f"UPDATE accommodation_offers SET {assignment} WHERE trip_id = %s",
                                       (self.trip_id,))

    def test_changed_rooms_refresh_the_same_property_and_keep_selection(self):
        offer = normalize_offer(hotel(), "EUR")
        self.repository.save(self.trip_id, self.stay, [offer], NOW)
        with psycopg.connect(DSN) as connection:
            record_id = connection.execute("""
                UPDATE accommodation_offers SET is_selected = true WHERE trip_id = %s RETURNING id
            """, (self.trip_id,)).fetchone()[0]
            connection.execute("UPDATE trip_preferences SET rooms_count = 3 WHERE trip_id = %s", (self.trip_id,))
        changed = self.repository.trip(self.trip_id)
        self.assertIsNone(self.repository.load(self.trip_id, changed))
        with self.assertRaisesRegex(ValueError, "змінилися"):
            self.repository.save(self.trip_id, self.stay, [offer], NOW + timedelta(minutes=1))
        self.assertEqual(self.repository.save(self.trip_id, changed, [offer], NOW + timedelta(minutes=2)), 1)
        self.assertIsNone(self.repository.load(self.trip_id, self.stay))
        with psycopg.connect(DSN) as connection:
            rows = connection.execute("""
                SELECT id, is_selected FROM accommodation_offers WHERE trip_id = %s
            """, (self.trip_id,)).fetchall()
        self.assertEqual(rows, [(record_id, True)])
