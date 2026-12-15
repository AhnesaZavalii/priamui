"""Синтетичні міста, об’єкти й відповіді джерел. Без реального HTTP."""

from collections import Counter
from datetime import datetime, timedelta, time, timezone
from decimal import Decimal
from unittest import TestCase, skipUnless
import os
from pathlib import Path
from uuid import uuid4

import psycopg
from unittest.mock import Mock, patch

from services.geoapify_service import fetch_places, parse_feature
from services.itinerary_schedule import make_candidates, visit_duration
from services.itinerary_service import generate
from services.overpass_service import Place
from services.place_quality import assess
from services.place_service import assign_locations, collect_places
from services.tourism_http import REQUEST_LIMIT, TourismHTTP
from tests.test_geoapify import collection, feature
from tests.test_itinerary import START, place, snapshot


NOW = datetime(2027, 2, 11, tzinfo=timezone.utc)
CITY = dict(id=1, latitude=48.85, longitude=2.35, name="Central", country_code="FR")
LOCAL = dict(id=2, name="Сусіднє", international_name="River Town", latitude=49.15, longitude=2.35)


def attraction(number, name="City Tower", category=1, views=None, **changes):
    return {**place(number, category), "name": name, "popularity_views": views, **changes}


def park(number=7):
    return attraction(number, "Island Adventure", 6, city_id=2, nearby_for=1, latitude=49.15,
                      wikidata_id=f"Q{number}", wikipedia="https://en.wikipedia.org/wiki/Adventure",
                      tourism_metadata={"tags": {"tourism": "theme_park"}, "languages": 60})


def plan_for(*items, days=1, **options):
    data = snapshot(end_date=START + timedelta(days=days-1), **options)
    data["places"] = list(items)
    return generate(data)


class QualityTests(TestCase):
    def test_three_levels_and_unidentified_objects(self):
        self.assertEqual(assess(attraction(1, views=200000)).tier, 1)
        self.assertEqual(assess(attraction(2, "Science Museum", 3, 4000)).tier, 2)
        self.assertEqual(assess(attraction(3, "Local Passage", 7, 80)).tier, 3)
        for name in ("Building 13", "Central Square", "Main Church"):
            self.assertIsNone(assess(attraction(1, name, wikidata_id="Q23")).tier)
        self.assertIsNone(assess(attraction(1, "Local Square", 4)).tier)

    def test_unknown_zero_stale_and_no_photo(self):
        old = attraction(1, views=150000, popularity_updated_at=NOW - timedelta(days=40))
        unknown = assess(attraction(1), NOW)
        self.assertEqual(assess(old, NOW), unknown)
        self.assertNotEqual(assess(attraction(1, views=0), NOW).parts, unknown.parts)
        self.assertEqual(assess(park()), assess({**park(), "image_url": "https://example.invalid/image"}))

    def test_administrative_districts_stations_hotels_and_utilities_are_not_attractions(self):
        base = {"languages": 45, "wd_type": "district"}
        admin = attraction(1, "XI округ Парижа", 1, 30000, wikidata_id="Q1",
                           tourism_metadata={**base, "alt_names": ["11th arrondissement of Paris"]})
        self.assertIsNone(assess(admin).tier)
        historic = attraction(2, "Old Town", 1, 30000, wikidata_id="Q2", tourism_metadata={**base, "heritage": True})
        self.assertIsNotNone(assess(historic).tier)
        station = attraction(3, "Північний вокзал", 1, 30000, wikidata_id="Q3",
                             tourism_metadata={"languages": 45, "wd_type": "building", "heritage": True,
                                               "alt_names": ["Gare du Nord"]})
        self.assertIsNone(assess(station).tier)
        chain_hotel = attraction(4, "Хаят Рідженсі Етуаль", 1, 2000, wikidata_id="Q4",
                                 tourism_metadata={"languages": 30, "wd_type": "landmark",
                                                   "alt_names": ["Hyatt Regency Etoile"]})
        self.assertIsNone(assess(chain_hotel).tier)
        self.assertIsNone(assess(attraction(5, "Lavatory Central", 1, 50000, wikidata_id="Q5")).tier)

    def test_university_and_small_venue_do_not_become_top_attractions(self):
        university = attraction(1, "Université Alpha", 1, 300000, wikidata_id="Q1",
                                tourism_metadata={"languages": 50, "wd_type": "landmark"})
        self.assertIsNone(assess(university).tier)


    def test_short_description_uses_only_ukrainian_source_text(self):
        from repositories.generation_repository import short_description
        self.assertEqual(short_description("собор у Парижі"), "Собор у Парижі.")
        self.assertIsNone(short_description("triumphal arch in Paris"))
        self.assertIsNone(short_description(None))
        long_text = "Музей " + "слово " * 80
        self.assertLessEqual(len(short_description(long_text)), 241)
        self.assertTrue(short_description(long_text).endswith("…"))

    def test_ordinary_hotel_and_confirmed_historic_exterior(self):
        hotel = attraction(1, "Grand Hôtel", views=600000, tourism_metadata={"tags": {"tourism": "hotel"}})
        self.assertIsNone(assess(hotel).tier)
        hotel["tourism_metadata"]["heritage"] = True
        visit = plan_for(hotel).visits[0]
        self.assertEqual(visit.kind, "building")
        self.assertLessEqual(visit.duration, 35)
        self.assertIn("ззовні", " ".join(visit.notes))

    def test_passage_small_monument_and_museum_lengths(self):
        for name, category, kind, low, high in (
            ("Galerie des Arts", 7, "passage", 30, 60),
            ("Local Monument", 1, "monument", 10, 25),
            ("Small Museum", 3, "small_museum", 45, 90),
            ("Large Museum", 3, "large_museum", 120, 240),
            ("Saint Cathedral", 2, "cathedral", 30, 60),
        ):
            quality = assess(attraction(1, name, category, 250))
            self.assertEqual(quality.kind, kind)
            for pace in ("active", "balanced", "relaxed"):
                duration = visit_duration(quality, snapshot(travel_pace=pace)["trip"])
                self.assertTrue(low <= duration <= high)

    def test_structured_type_precedes_loose_culture_tag_and_no_invented_events(self):
        for kind in ("cinema", "theatre", "concert_hall"):
            item = attraction(1, "Gallery", 3, 800000, tourism_metadata={"tags": {"amenity": kind}})
            self.assertFalse(plan_for(item, category_ids=[3, 6]).visits)
        self.assertFalse(plan_for(attraction(1, "Gift Shop", 7), category_ids=[7]).visits)

    def test_priority_places_first_then_secondary_even_when_nearer(self):
        important = [attraction(i, views=500000 // i, longitude=2.38 + i / 1000) for i in (1, 2, 3)]
        fillers = [attraction(10+i, f"Park {i}", 4, 120) for i in range(10)]
        result = plan_for(*fillers, *important, days=3, category_ids=[1, 4])
        self.assertEqual([v.place["id"] for v in result.visits[:3]], [1, 2, 3])
        self.assertEqual(result.visits[2].day, 1)
        self.assertEqual(result, plan_for(*reversed(important + fillers), days=3, category_ids=[1, 4]))

    def test_closed_priority_site_moves_to_first_open_day(self):
        closed = attraction(1, views=300000, opening_hours="Mo 10:00-15:00; Su off")
        visits = plan_for(closed, attraction(2, views=60000), days=3).visits
        self.assertEqual([(v.day, v.place["id"]) for v in visits], [(1, 2), (2, 1)])
        self.assertGreaterEqual(visits[1].start, time(10))

    def test_unknown_museum_hours_and_unrelated_interests(self):
        museum = attraction(3, "Large Museum", 3, 400000)
        self.assertFalse(plan_for(museum, category_ids=[4]).visits)
        result = plan_for(museum, travel_pace="active")
        self.assertGreaterEqual(result.visits[0].start, time(10))
        self.assertIn("Уточніть години роботи.", result.visits[0].notes)
        self.assertTrue(any("святкові" in warning for warning in result.warnings))

    def test_dedicated_day_and_return_for_families_and_adults(self):
        for ages in ([], [4, 12]):
            result = plan_for(park(), park(8), attraction(10, "River Park", 4, 600), days=2,
                              child_ages=ages, category_ids=[4, 6], budget=Decimal(3000))
            self.assertEqual([v.day for v in result.visits], [1, 2])
            for visit, day in zip(result.visits, result.days):
                self.assertEqual(visit.kind, "amusement")
                self.assertGreaterEqual(visit.duration, 240 + result.pace.lunch)
                self.assertGreaterEqual(day.scheduled_minutes, visit.duration + 2 * visit.transfer_minutes)
                self.assertLessEqual(timedelta(minutes=day.scheduled_minutes), day.day.closing - day.day.opening)
                # Тематичний парк: орієнтовна ціна за типом місця для всієї групи, з чіткою позначкою.
                self.assertEqual(visit.cost.state, "орієнтовно")
                self.assertGreater(visit.cost.value, 0)
                self.assertIn("Вхід: орієнтовно", visit.cost.note)
                self.assertIsNone(day.evening)

    def test_remote_short_window_wrong_city_cost_and_pet_prohibition(self):
        for changes in ({"opening_hours": "12:00-15:00"}, {"nearby_for": 4}, {"latitude": 50},
                        {"estimated_price": Decimal(2000), "currency": "EUR"}, {"pet_friendly": False}):
            self.assertFalse(plan_for({**park(), **changes}, has_pets=True, category_ids=[6]).visits)
        self.assertFalse(plan_for(park(), category_ids=[3]).visits)
        self.assertTrue(plan_for(park(), category_ids=[6], has_pets=True).visits)

    def test_remote_places_must_have_explicit_connection(self):
        foreign = {**park(), "nearby_for": None}
        trip = snapshot(category_ids=[6])["trip"]
        self.assertFalse(make_candidates(trip, [foreign])[0])
        self.assertTrue(make_candidates(trip, [park()])[0])


class DiscoveryTests(TestCase):
    def test_only_focused_categories_use_expanded_radius_and_credit_limit(self):
        http = Mock()
        http.json.return_value = collection()
        fetch_places(http, 10, 12, "XX", 6000, "fake", nearby_radius=50000)
        self.assertEqual(http.json.call_count, 14)
        requested = [call.kwargs["params"] for call in http.json.call_args_list]
        self.assertEqual(sum(p["limit"] for p in requested), 600)
        regional = [p for p in requested if "50000" in p["filter"]]
        self.assertEqual(len(regional), 3)
        self.assertTrue(any("theme_park" in p["categories"] for p in regional))
        for params in regional:
            self.assertNotRegex(params["categories"], "catering|commercial|leisure.park|cinema")

    def test_city_resolution_rejects_ambiguity_country_and_wrong_radius(self):
        item = parse_feature(feature("entertainment.theme_park", city="River Town", lat=49.15, lon=2.35), "fr")
        item.tourism_metadata["regional_search"] = True
        for options in ([], [LOCAL, {**LOCAL, "id": 3}], [{**LOCAL, "latitude": 52}]):
            self.assertFalse(assign_locations([item], CITY, options, 6000, 50000, Counter()))
        self.assertFalse(assign_locations([item], CITY, [LOCAL], 6000, 10000, Counter()))
        self.assertFalse(assign_locations([item], {**CITY, "country_code": "IT"}, [LOCAL], 6000, 50000, Counter()))
        matches = assign_locations([item], CITY, [LOCAL], 6000, 50000, Counter())
        self.assertEqual(matches[0].city_id, 2)
        self.assertGreater(matches[0].distance_m, 30000)

    def test_missing_statistics_do_not_block_next_batch(self):
        cached = [Place(f"node:{i}", "node", f"Tower {i}", 10, 12, {1}, updated_at=NOW,
                        wikipedia=f"https://en.wikipedia.org/wiki/Tower_{i}") for i in range(5)]
        http = Mock(request_count=0, request_counts={}, remaining_requests=REQUEST_LIMIT)
        with patch("services.place_service.fetch_views", side_effect=[None, 0, 30, 20, 40]) as fetch:
            for _ in range(4):
                report = collect_places(http, 10, 12, cached, enrich_only=True, progressive=True,
                                        now=NOW, candidate_limit=2)
                cached = report.places
            self.assertEqual(fetch.call_count, 5)
            self.assertEqual(len({c.args[1] for c in fetch.call_args_list}), 5)
            self.assertEqual(sum(p.popularity_views is not None for p in cached), 4)
            self.assertIn(0, [p.popularity_views for p in cached])

    def test_sitelinks_and_continuation_without_geoapify(self):
        cached = [Place(f"node:{i}", "node", "River Park", 10, 12, {4}, wikidata_id=f"Q{i}",
                        updated_at=NOW) for i in range(1, 85)]
        http = Mock(request_count=0, request_counts={}, remaining_requests=48)
        http.json.side_effect = lambda *a, **kw: {"entities": {
            key: {"sitelinks": {"ukwiki": {"title": "Сад"}, "frwiki": {"title": "Jardin"},
                                "commonswiki": {"title": "Category:Garden"}}}
            for key in kw["params"]["ids"].split("|")}}
        for _ in range(3):
            cached = collect_places(http, 10, 12, cached, now=NOW, enrich_only=True, progressive=True).places
        self.assertEqual(http.json.call_count, 3)
        self.assertTrue(all(p.tourism_metadata["languages"] == 2 and p.popularity_views is None for p in cached))
        self.assertTrue(all("sitefilter" not in call.kwargs["params"] for call in http.json.call_args_list))

    def test_credits_and_real_http_ceiling_with_mock_session(self):
        session = Mock()
        fake = Mock(status_code=200, headers={})
        fake.json.return_value = collection()
        session.request.return_value = fake
        http = TourismHTTP("test@example.invalid", session=session, pause=Mock())
        http.request_count = REQUEST_LIMIT - 1
        report = collect_places(http, 10, 12, refresh=True, api_key="fake", country="XX", nearby_radius=50000)
        self.assertEqual(session.request.call_count, 1)
        self.assertEqual(report.requests, REQUEST_LIMIT)
        self.assertIn("Geoapify", report.errors)
        self.assertFalse(report.searched)


    def test_cached_files_are_loaded_without_repeating_entity_fetch(self):
        item = Place("node:7", "node", "Tower", 40, 10, {1}, wikidata_id="Q7", wikidata_checked_at=NOW,
                     tourism_metadata={"files": ["Example.jpg"]}, description="Original")
        http = Mock(request_count=0, request_counts={}, remaining_requests=REQUEST_LIMIT)
        with patch("services.place_service.fetch_images", return_value={}) as images:
            first = collect_places(http, 40, 10, [item], now=NOW, progressive=True, enrich_only=True)
            second = collect_places(http, 40, 10, first.places, now=NOW, progressive=True, enrich_only=True)
            images.assert_called_once()
            http.json.assert_not_called()
            self.assertEqual(second.places[0].description, "Original")

    def test_constrained_hours_and_short_transport_day(self):
        from tests.test_itinerary import offer
        data = snapshot(modes=["train"], category_ids=[6], end_date=START)
        data["places"] = [park()]
        data["transport"] = [
            offer(1, "outbound", "2026-12-20T08:00:00+00:00", "2026-12-20T12:00:00+01:00"),
            offer(2, "return", "2026-12-20T18:00:00+01:00", "2026-12-20T21:00:00+00:00"),
        ]
        plan = generate(data)
        self.assertIsNotNone(plan.city_start)
        self.assertFalse(plan.visits)
        self.assertFalse(plan_for(attraction(3, "Museum", 3, 90000,
                                             opening_hours="Mo-Fr 09:00-17:00; PH off")).visits)


DSN = os.getenv("PRIAMUI_QUALITY_TEST_DSN")


@skipUnless(DSN, "Потрібна окрема порожня PostgreSQL для перевірки 007.")
class PlaceMigrationTests(TestCase):
    def test_007_preserves_prior_visit_and_published_summary(self):
        if not psycopg.conninfo.conninfo_to_dict(DSN).get("dbname", "").startswith("priamui_test_"):
            raise ValueError("Потрібна база priamui_test_*.")
        root = Path(__file__).resolve().parents[1] / "database"
        schema = (root / "schema.sql").read_text(encoding="utf-8")
        migration = (root / "migrations/007_place_significance.sql").read_text(encoding="utf-8")
        ddl = migration.removeprefix("BEGIN;").strip().removesuffix("COMMIT;").strip()
        self.assertIn(ddl, schema)
        with psycopg.connect(DSN, autocommit=True) as conn:
            self.assertIsNone(conn.execute("SELECT to_regclass('public.trips')").fetchone()[0])
            conn.execute(schema.replace(ddl, ""))
            conn.execute("""
                INSERT INTO countries(name,code) VALUES ('Test','XX');
                INSERT INTO cities(country_id,name,latitude,longitude) VALUES (1,'Origin',10,20);
                INSERT INTO users(name,email,password_hash) VALUES ('Test','test@example.invalid','fixture');
                INSERT INTO trips(user_id,city_id,start_date,end_date,budget,currency)
                    VALUES (1,1,current_date,current_date,100,'EUR');
                INSERT INTO places(city_id,name,description,popularity_views) VALUES (1,'A','Old',400);
                INSERT INTO trip_places(trip_id,place_id,day_number,visit_order) VALUES (1,1,1,1);
            """)
            conn.execute("""
                INSERT INTO trip_plan_results(trip_id,request_id,attempt_id,status,stage,saved_at,known_cost)
                VALUES (1,%s,%s,'completed','done',now(),42)
            """, (uuid4(), uuid4()))
            conn.execute(migration)
            actual = conn.execute("""
                SELECT p.id, p.description, p.city_id, p.popularity_views, p.significance_tier, r.known_cost, r.status
                FROM trip_places tp JOIN places p ON p.id=tp.place_id
                JOIN trip_plan_results r ON r.trip_id=tp.trip_id
            """).fetchall()
            self.assertEqual(actual, [(1, "Old", 1, 400, None, 42, "completed")])
            with self.assertRaises(psycopg.errors.CheckViolation):
                conn.execute("UPDATE places SET significance_tier=4 WHERE id=1")
