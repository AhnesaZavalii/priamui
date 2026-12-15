"""Сценарії вебгенерації на окремій порожній PostgreSQL."""

from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from tests.test_trips import app, trip_data
from tests.test_accommodation import hotel
from tests.test_flights import itinerary, leg, suggestions
from tests.test_omio import PARIS, WARSAW, route, segment
from models import User
from repositories.generation_repository import GenerationRepository
from repositories.itinerary_repository import ItineraryRepository
from services.itinerary_service import generate
from services.overpass_service import Place
from services.place_service import ImportReport, collect_places
from services.geoapify_service import SEARCH_VERSION, parse_feature
from services.wikidata_discovery_service import Candidate, DiscoveryResult
from tests.test_geoapify import feature
from services.trip_generation_service import enqueue, run_job


DSN = os.getenv("PRIAMUI_GENERATION_TEST_DSN")


def answers(payload):
    """Підмінена відповідь Wikidata; запити до Вікіпедії отримують порожній список статей."""
    def respond(method, url, **kwargs):
        return {"query": {"pages": []}} if "wikipedia.org" in url else payload
    return respond

START = date(date.today().year + 1, 1, 10)
END = START + timedelta(days=2)


@unittest.skipUnless(DSN, "Потрібна тимчасова БД для тестів генерації.")
class GenerationTests(unittest.TestCase):
    @staticmethod
    def connect():
        return psycopg.connect(DSN, row_factory=dict_row)

    @classmethod
    def setUpClass(cls):
        if not psycopg.conninfo.conninfo_to_dict(DSN).get("dbname", "").startswith("priamui_test_"):
            raise ValueError("Потрібна тимчасова БД priamui_test_*.")
        with cls.connect() as conn:
            if conn.execute("SELECT to_regclass('public.trips') AS existing").fetchone()["existing"]:
                raise ValueError("Очікується порожня тестова БД.")
            for file in ("schema.sql", "seed.sql"):
                conn.execute((Path(__file__).resolve().parents[1] / "database" / file).read_text(encoding="utf-8"))
            cls.france = conn.execute("INSERT INTO countries(name,code) VALUES ('France','FR') RETURNING id").fetchone()["id"]
            cls.poland = conn.execute("INSERT INTO countries(name,code) VALUES ('Poland','PL') RETURNING id").fetchone()["id"]
            cls.origin = conn.execute("""
                INSERT INTO cities(country_id,name,international_name,latitude,longitude)
                VALUES (%s,'Варшава','Warsaw',52.22977,21.01178) RETURNING id
            """, (cls.poland,)).fetchone()["id"]

    def setUp(self):
        with self.connect() as conn:
            self.city = conn.execute("""
                INSERT INTO cities(country_id,name,international_name,latitude,longitude)
                VALUES (%s,'Париж','Paris',48.85341,2.3488) RETURNING id
            """, (self.france,)).fetchone()["id"]
        self.repository = GenerationRepository(self.connect)
        self.enterContext(patch.dict(app.config, TESTING=True, GEOAPIFY_API_KEY="fixture",
                                     APISH_API_KEY="fixture", SERPAPI_API_KEY="fixture",
                                     PRIAMUI_WIKIDATA_DISCOVERY="0"))
        self.enterContext(patch("services.trip_sources.ROOT", Path(self.enterContext(TemporaryDirectory()))))
        self.lookup = self.enterContext(patch("app.get_user_by_id"))
        self.enterContext(patch("repositories.location_repository.get_connection", self.connect))
        self.enterContext(patch("repositories.trip_repository.get_connection", self.connect))
        self.http = self.enterContext(patch("requests.sessions.Session.send", side_effect=AssertionError("HTTP")))
        self.queue = self.enterContext(patch("routes.trips.enqueue", side_effect=run_job))
        self.discovery = self.enterContext(patch("services.trip_sources.collect_places", side_effect=self.places))
        self.cover = self.enterContext(patch("services.trip_sources.TripSources.cover", return_value=None))
        self.serp = self.enterContext(patch("services.trip_sources.SerpApiClient.search", side_effect=self.provider))
        self.omio = self.enterContext(patch("services.trip_sources.OmioClient.get"))
        self.client = app.test_client()
        self.login()

    def tearDown(self):
        self.http.assert_not_called()

    def login(self):
        with self.connect() as conn:
            row = conn.execute("""
                INSERT INTO users(name,email,password_hash,is_verified) VALUES ('Test',%s,'fixture',true)
                RETURNING id,name,email,password_hash,is_verified
            """, (f"{uuid4().hex}@example.invalid",)).fetchone()
        self.user = User(**row)
        self.lookup.return_value = self.user
        with self.client.session_transaction() as session:
            session["_user_id"] = self.user.get_id()
        self.csrf = self.client.get("/trips/new").json["csrf_token"]

    def places(self, http, latitude, longitude, cached, **options):
        return ImportReport(places=[
            Place(f"poi-{self.city}-{i}", None, f"Test Museum {i}", latitude, longitude, {3},
                  popularity_views=50000, updated_at=options["now"]) for i in range(12)
        ])

    @staticmethod
    def provider(engine, params):
        if engine == "google_flights_autocomplete":
            return suggestions("WAW" if "Варшава" in params["q"] else "CDG")
        if engine == "google_flights":
            if params["departure_id"] == "WAW":
                flight = leg("WAW", "CDG", f"{START} 23:00", f"{START + timedelta(days=1)} 01:00")
            else:
                flight = leg("CDG", "WAW", f"{END} 18:00", f"{END} 20:00")
            return {"best_flights": [itinerary(flight, price=50)]}
        if engine == "google_hotels":
            return {"properties": [hotel(total_rate={"extracted_display_price": 75})]}
        raise AssertionError(engine)

    def create(self, mode=None, rooms=False, **changes):
        fields = dict(country_id=str(self.france), city_id=str(self.city), start_date=str(START),
                      end_date=str(END), csrf_token=self.csrf, request_id=str(uuid4()), budget="1000")
        if mode:
            fields.update(need_transport="y", departure_city_id=str(self.origin),
                          departure_country_id=str(self.poland), transport_types=[mode])
        if rooms:
            fields.update(need_accommodation="y", rooms_count="2")
        fields.update(changes)
        self.form = trip_data(**fields)
        response = self.client.post("/trips/new", data=self.form)
        self.assertEqual(response.status_code, 201, response.data)
        self.trip_id = response.json["id"]
        self.url = response.headers["Location"]
        return self.trip_id

    def result(self):
        return self.repository.result(self.trip_id, self.user.id)

    def retry(self, attempt):
        response = self.client.post(self.url + "/retry", data={"attempt": str(attempt), "csrf_token": self.csrf})
        self.assertEqual(response.status_code, 303)

    def test_page_shows_wikipedia_summary_entry_price_and_no_technical_notes(self):
        def places(http, latitude, longitude, cached, **options):
            summary = {"text": "Музей із великою колекцією живопису.", "url": "https://uk.wikipedia.org/wiki/Test"}
            return ImportReport(places=[
                Place(f"poi-{self.city}-0", None, "Test Museum", latitude, longitude, {3}, fee="12 EUR",
                      popularity_views=50000, updated_at=options["now"], tourism_metadata={"summary": summary})])

        self.discovery.side_effect = places
        self.create()
        result = self.result()
        self.assertEqual(result["status"], "completed", result)
        visit = result["visits"][0]
        self.assertEqual(visit["description"], "Музей із великою колекцією живопису.")
        self.assertEqual(visit["description_url"], "https://uk.wikipedia.org/wiki/Test")
        self.assertTrue(visit["price"].startswith("Вхід: орієнтовно 12 EUR"), visit["price"])
        self.assertNotIn("Вхід:", visit["notes"])
        page = self.client.get(self.url + "/summary", follow_redirects=True).get_data(as_text=True)
        self.assertIn("Музей із великою колекцією живопису.", page)
        self.assertIn("≈ 12 EUR для групи", page)

    def test_result_page_has_tabs_day_blocks_and_scheme_label_only_for_chosen_options(self):
        self.create()
        page = self.client.get(self.url + "/result").get_data(as_text=True)
        for text in ("data-tab=\"route\"", "data-tab=\"costs\"", "схематичний маршрут", "id=\"map-data\"", "Замінити"):
            self.assertIn(text, page)
        for text in ("data-tab=\"lodging\"", "data-tab=\"tickets\"", "Tier", "score"):
            self.assertNotIn(text, page)
        self.create("flight", rooms=True)
        page = self.client.get(self.url + "/result").get_data(as_text=True)
        self.assertIn("data-tab=\"lodging\"", page)
        self.assertIn("data-tab=\"tickets\"", page)
        self.assertIn("Example Hotel", page)

    def edit(self, **data):
        return self.client.post(f"/trips/{self.trip_id}/plan/edit", data={"csrf_token": self.csrf, **data})

    def visits(self):
        return [(v["place_id"], v["day_number"]) for v in self.result()["visits"]]

    def test_removing_a_visit_updates_schedule_costs_and_is_saved(self):
        self.create()
        before, cost = self.visits(), self.result()["estimated_cost"]
        self.assertGreater(len(before), 1)
        response = self.edit(action="remove", place_id=before[0][0])
        self.assertEqual(response.status_code, 200, response.data)
        after = self.visits()
        self.assertEqual(len(after), len(before) - 1)
        self.assertNotIn(before[0][0], [place for place, _ in after])
        result = self.result()
        self.assertLess(result["estimated_cost"], cost)
        self.assertTrue(result["recommendations"]["edited"])
        self.assertNotIn(str(before[0][0]), result["recommendations"]["visits"])

    def test_replacing_a_visit_offers_alternatives_and_swaps_the_place(self):
        self.create()
        before = self.visits()
        target = before[0][0]
        options = self.client.get(f"/trips/{self.trip_id}/alternatives?place_id={target}").json["options"]
        self.assertTrue(options)
        self.assertNotIn(target, [item["id"] for item in options])
        response = self.edit(action="replace", place_id=target, replacement_id=options[0]["id"])
        self.assertEqual(response.status_code, 200, response.data)
        after = [place for place, _ in self.visits()]
        self.assertIn(options[0]["id"], after)
        self.assertNotIn(target, after)

    def test_edit_rejects_unsuitable_replacement_bad_input_missing_csrf_and_foreign_trip(self):
        self.create()
        first = self.visits()[0][0]
        self.assertEqual(self.edit(action="replace", place_id=first, replacement_id=999999).status_code, 409)
        self.assertEqual(self.edit(action="explode", place_id=first).status_code, 400)
        self.assertEqual(self.edit(action="replace", place_id=first).status_code, 400)
        self.assertEqual(self.client.post(f"/trips/{self.trip_id}/plan/edit",
                                          data={"action": "remove", "place_id": first}).status_code, 400)
        trip_id = self.trip_id
        self.login()  # інший користувач
        self.assertEqual(self.client.post(f"/trips/{trip_id}/plan/edit", data={
            "csrf_token": self.csrf, "action": "remove", "place_id": first}).status_code, 404)
        self.assertEqual(self.client.get(f"/trips/{trip_id}/alternatives?place_id={first}").status_code, 404)

    def test_stale_edit_is_refused_when_schedule_changed_in_another_tab(self):
        self.create()
        stale = self.visits()
        self.assertEqual(self.edit(action="remove", place_id=stale[0][0]).status_code, 200)
        snapshot = ItineraryRepository(self.connect).load(self.trip_id)
        with self.assertRaises(ValueError):
            self.repository.save_edit(self.trip_id, self.user.id, snapshot, generate(snapshot), stale)

    def test_form_to_overnight_flights_adjusted_hotel_and_cached_reload(self):
        self.create("flight", rooms=True)
        result = self.result()
        self.assertEqual(result["status"], "completed", result)
        self.assertTrue(result["visits"])
        self.assertEqual(result["visits"][0]["day_number"], 2)
        self.assertEqual(result["check_in"], START + timedelta(days=1))
        self.assertEqual(result["check_out"], END)
        # 175 — транспорт і житло, 24 — два відвідування музею (12 EUR за типом місця),
        # 86 — харчування й місцевий транспорт одного мандрівника за два дні в місті (43 EUR на день).
        self.assertEqual(result["estimated_cost"], Decimal(285))
        self.assertTrue(result["recommendations"]["outbound"]["conditional"])
        self.assertFalse(result["recommendations"]["hotel"]["manual"])
        self.assertEqual(self.serp.call_count, 5)
        self.assertEqual(self.serp.call_args.args[1]["check_in_date"], str(START + timedelta(days=1)))
        self.omio.assert_not_called()
        for _ in range(2):
            page = self.client.get(self.url + "/summary", follow_redirects=True)
            self.assertEqual(page.status_code, 200)
            for title in ("Test Museum", "Example Hotel", "Example Air", "невідомо"):
                self.assertIn(title, page.get_data(as_text=True))
            # Технічні оцінки значущості не показуються користувачу.
            self.assertNotIn("Tier ", page.get_data(as_text=True))
            self.assertNotIn("Pageviews:", page.get_data(as_text=True))
        self.assertIn("description", result["visits"][0])
        self.queue.assert_called_once()
        self.retry(result["attempt_id"])
        self.assertEqual(self.result()["status"], "completed")
        self.discovery.assert_called_once()
        self.assertEqual(self.serp.call_count, 5)

    def test_places_only_duplicate_create_and_retry(self):
        self.create()
        original = self.result()
        self.assertEqual(original["status"], "completed", original)
        duplicate = self.client.post("/trips/new", data=self.form)
        self.assertEqual(duplicate.json["id"], self.trip_id)
        self.queue.assert_called_once()
        self.retry(original["attempt_id"])
        self.retry(original["attempt_id"])
        self.assertEqual(self.queue.call_count, 2)
        self.assertEqual(self.result()["visits"], original["visits"])
        self.discovery.assert_called_once()
        self.serp.assert_not_called()
        self.omio.assert_not_called()

    def test_bus_only_uses_two_searches_and_two_cities(self):
        back = segment("bus", f"{END}T15:00:00+01:00", f"{END}T21:00:00+01:00",
                       "Paris station", "Warsaw station",
                       departure_time_zone="Europe/Paris", arrival_time_zone="Europe/Warsaw")
        back["from"].update(lat=48.85, lng=2.35)
        self.omio.side_effect = [
            {"places": [WARSAW]}, {"places": [PARIS]},
            {"trips": [route(segment("bus", f"{START}T08:00:00+01:00", f"{START}T14:00:00+01:00"))]},
            {"trips": [route(back)]},
        ]
        self.create("bus")
        result = self.result()
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["return_mode"], "bus")
        self.assertEqual([c.args[1]["modes"] for c in self.omio.call_args_list[2:]], ["bus", "bus"])
        self.serp.assert_not_called()
        self.retry(result["attempt_id"])
        self.assertEqual(self.omio.call_count, 4)

    def test_changed_age_rechecks_cache_but_preserves_manual_hotel(self):
        self.create(rooms=True, children="1", child_ages=["5"])
        before = self.result()
        with self.connect() as conn:
            conn.execute("UPDATE travelers SET age=6 WHERE trip_id=%s AND traveler_type='child'", (self.trip_id,))
            conn.execute("UPDATE accommodation_offers SET is_selected=true WHERE id=%s", (before["accommodation_id"],))
        self.retry(before["attempt_id"])
        updated = self.result()
        self.assertEqual(updated["status"], "completed")
        self.assertEqual([str(call.args[1]["children_ages"]) for call in self.serp.call_args_list], ["5", "6"])
        self.assertTrue(updated["recommendations"]["hotel"]["manual"])
        self.assertEqual(updated["accommodation_id"], before["accommodation_id"])
        self.discovery.assert_called_once()

    def test_new_parameters_after_back_navigation_and_shared_city_cache(self):
        first = self.create()
        request_id = self.form["request_id"]
        second = self.create(request_id=request_id, budget="1500")
        self.assertNotEqual(first, second)
        self.assertEqual(self.queue.call_count, 2)
        self.discovery.assert_called_once()
        self.assertEqual(self.result()["status"], "completed")

    def test_busy_worker_pool_does_not_start_http_and_retry_is_explicit(self):
        self.queue.side_effect = enqueue
        with patch("services.trip_generation_service.SLOTS") as slots:
            slots.acquire.return_value = False
            self.create()
            slots.acquire.assert_called_once_with(blocking=False)
        self.assertEqual(self.result()["stage"], "busy")
        self.assertEqual(self.client.get(self.url + "/status").json["status"], "failed")
        self.discovery.assert_not_called()
        self.queue.side_effect = run_job
        self.retry(self.result()["attempt_id"])
        self.assertEqual(self.result()["status"], "completed")

    def test_stale_pending_is_read_only_and_old_worker_is_ignored(self):
        self.queue.side_effect = None
        self.create()
        job = self.queue.call_args.args[1]
        with self.connect() as conn:
            conn.execute("UPDATE trip_plan_results SET queued_at=now()-interval '2 minutes' WHERE trip_id=%s",
                         (self.trip_id,))
        self.assertEqual(self.client.get(self.url + "/status").json["status"], "failed")
        with self.connect() as conn:
            row = conn.execute("SELECT status FROM trip_plan_results WHERE trip_id=%s", (self.trip_id,)).fetchone()
            self.assertEqual(row["status"], "pending")
        self.queue.side_effect = run_job
        self.retry(job.attempt)
        run_job(self.repository, job, {})
        self.assertEqual(self.result()["status"], "completed")
        self.discovery.assert_called_once()

    def test_legacy_trip_requires_post_and_cli_cannot_split_published_plan(self):
        self.queue.side_effect = None
        self.create()
        with self.connect() as conn:
            conn.execute("DELETE FROM trip_plan_results WHERE trip_id=%s", (self.trip_id,))
        page = self.client.get(self.url + "/result", follow_redirects=True).get_data(as_text=True)
        self.assertIn("Сформувати маршрут", page)
        self.assertNotIn("data-status-url", page)
        self.discovery.assert_not_called()
        self.queue.side_effect = run_job
        self.retry("")
        self.assertEqual(self.result()["status"], "completed")
        repository = ItineraryRepository(self.connect)
        snapshot = repository.load(self.trip_id)
        with self.assertRaisesRegex(ValueError, "вебзастосунку"):
            repository.save(snapshot, generate(snapshot))

    def test_optional_evening_is_separate_and_survives_reload(self):
        def parks(*args, **kwargs):
            report = self.places(*args, **kwargs)
            for index, place in enumerate(report.places):
                place.name = f"Park {index}"
                place.categories = {4}
            return report

        self.discovery.side_effect = parks
        self.create(category_ids=["4"], travel_pace="relaxed")
        result = self.result()
        self.assertTrue(result["evenings"])
        self.assertTrue(result["visits"])
        self.assertTrue(set(result["evening_names"].values()).isdisjoint(v["name"] for v in result["visits"]))
        self.assertIn("За бажанням увечері", self.client.get(self.url + "/result").get_data(as_text=True))
        self.discovery.assert_called_once()

    def test_hotel_failure_keeps_schedule_and_hides_internal_errors(self):
        self.serp.side_effect = RuntimeError("private diagnostic")
        self.create(rooms=True)
        result = self.result()
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["visits"])
        self.assertIsNone(result["hotel"])
        page = self.client.get(self.url + "/result").get_data(as_text=True)
        self.assertIn("Частковий результат", page)
        self.assertNotIn("private diagnostic", page)
        self.assertNotIn("fixture", page)

    def test_missing_key_no_cache_and_explicit_recovery(self):
        with patch.dict(app.config, GEOAPIFY_API_KEY=None):
            self.create()
        self.discovery.assert_not_called()
        self.assertEqual(self.result()["status"], "failed")
        self.assertIn("Спробувати ще раз", self.client.get(self.url + "/result").get_data(as_text=True))
        self.retry(self.result()["attempt_id"])
        self.assertEqual(self.result()["status"], "completed")

    def test_missing_tickets_do_not_assume_arrival(self):
        self.serp.side_effect = RuntimeError()
        self.create("flight")
        result = self.result()
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["city_start"])
        self.assertEqual(result["visits"], [])
        self.assertIn("Час перебування невідомий", " ".join(result["warnings"]))

    def test_unknown_hotel_amount_is_not_zero(self):
        self.serp.side_effect = None
        self.serp.return_value = {"properties": [hotel()]}
        self.create(rooms=True)
        result = self.result()
        self.assertIsNotNone(result["accommodation_id"])
        self.assertIsNone(next(cost for cost in result["costs"] if cost["label"] == "Житло")["value"])

    def test_stale_prices_are_not_recommended_after_failure(self):
        self.create(rooms=True)
        original = self.result()
        with self.connect() as conn:
            conn.execute("UPDATE accommodation_offers SET fetched_at=now()-interval '1 day' WHERE trip_id=%s",
                         (self.trip_id,))
        self.serp.side_effect = RuntimeError()
        self.retry(original["attempt_id"])
        failed = self.result()
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["saved_at"], original["saved_at"])
        self.assertEqual(failed["visits"], original["visits"])
        self.assertEqual(failed["estimated_cost"], original["estimated_cost"])
        self.assertIn("попередній результат", self.client.get(self.url + "/result").get_data(as_text=True))

    def test_foreign_owner_and_csrf(self):
        self.create()
        self.assertEqual(self.client.post(self.url + "/retry").status_code, 400)
        self.assertEqual(self.client.get(self.url + "/retry").status_code, 405)
        self.login()
        for suffix in ("/result", "/summary", "/status"):
            self.assertEqual(self.client.get(self.url + suffix).status_code, 404)
        self.assertEqual(self.client.post(self.url + "/retry", data={"csrf_token": self.csrf}).status_code, 404)
        self.queue.assert_called_once()

    def test_running_job_has_live_lock_and_interrupted_job_can_be_retried(self):
        self.queue.side_effect = None
        self.create()
        job = self.queue.call_args.args[1]
        self.assertEqual(self.client.get(self.url + "/status").json["status"], "pending")
        self.assertIn("data-status-url", self.client.get(self.url + "/summary").get_data(as_text=True))
        with self.connect() as conn:
            conn.autocommit = True
            self.assertTrue(self.repository.start(conn, job))
            self.assertEqual(self.client.get(self.url + "/status").json["status"], "running")
            self.retry(job.attempt)
            self.queue.assert_called_once()
            run_job(self.repository, job, {})
            self.discovery.assert_not_called()
        self.assertEqual(self.client.get(self.url + "/status").json["status"], "failed")
        self.repository.recover()
        self.assertEqual(self.result()["stage"], "interrupted")
        self.queue.side_effect = run_job
        self.retry(job.attempt)
        self.assertEqual(self.result()["status"], "completed")

    def test_background_generation_has_no_open_transaction_during_search(self):
        started, finish, finished = Event(), Event(), Event()

        def blocked(*args, **kwargs):
            started.set()
            finish.wait(10)
            return self.places(*args, **kwargs)

        def execute(*args):
            try:
                run_job(*args)
            finally:
                finished.set()

        self.discovery.side_effect = blocked
        self.queue.side_effect = enqueue
        with patch("services.trip_generation_service.run_job", side_effect=execute):
            try:
                self.create()
                self.assertTrue(started.wait(5))
                self.assertEqual(self.client.get(self.url + "/status").json["status"], "running")
                with self.connect() as conn:
                    self.assertFalse(conn.execute("""
                        SELECT 1 FROM pg_stat_activity WHERE datname=current_database()
                        AND pid<>pg_backend_pid() AND xact_start IS NOT NULL
                    """).fetchall())
            finally:
                finish.set()
                self.assertTrue(finished.wait(15))
        self.assertEqual(self.result()["status"], "completed")

    def test_atomic_rollback_after_replacing_visits(self):
        self.create(rooms=True)
        before = self.result()
        with self.connect() as conn:
            conn.execute("UPDATE trip_preferences SET travel_pace='relaxed' WHERE trip_id=%s", (self.trip_id,))
            conn.execute("UPDATE accommodation_offers SET fetched_at=now()-interval '2 hours' WHERE trip_id=%s",
                         (self.trip_id,))
        self.serp.side_effect = None
        self.serp.return_value = {"properties": [hotel(total_rate={"extracted_display_price": 99})]}
        original_publish = GenerationRepository.publish

        def rollback(*args):
            original_publish(*args)
            raise RuntimeError("forced rollback")

        with patch.object(GenerationRepository, "publish", side_effect=rollback) as publish:
            self.retry(before["attempt_id"])
            publish.assert_called_once()
        after = self.result()
        self.assertEqual(after["status"], "failed")
        self.assertEqual(after["visits"], before["visits"])
        self.assertEqual(after["saved_at"], before["saved_at"])
        with self.connect() as conn:
            row = conn.execute("SELECT total_price FROM accommodation_offers WHERE id=%s",
                               (before["accommodation_id"],)).fetchone()
            self.assertEqual(row["total_price"], Decimal(75))

    def test_database_rejects_wrong_direction_and_foreign_offers(self):
        first = self.create("flight", rooms=True)
        result = self.result()
        self.create("flight", rooms=True)
        self.assertNotEqual(first, self.trip_id)
        for column, identifier in (("outbound_id", self.result()["return_id"]),
                                   ("return_id", result["return_id"]), ("accommodation_id", result["accommodation_id"])):
            self.assertIsNotNone(identifier)
            with self.assertRaises(psycopg.errors.ForeignKeyViolation), self.connect() as conn:
                conn.execute(f"UPDATE trip_plan_results SET {column}=%s WHERE trip_id=%s", (identifier, self.trip_id))

    def test_wikidata_discovery_adds_regional_theme_park_without_repeating_geoapify(self):
        with self.connect() as conn:
            nearby = conn.execute("""
                INSERT INTO cities(country_id,name,international_name,latitude,longitude)
                VALUES (%s,'Озеро Вікі','Wiki Lake',49.15,2.35) RETURNING id
            """, (self.france,)).fetchone()["id"]
            conn.execute("""
                INSERT INTO place_search_cache(city_id,version,radius_m,nearby_radius_m,searched_at)
                VALUES (%s,%s,6000,50000,now())
            """, (self.city, SEARCH_VERSION))
        item = Candidate("Q9877", 49.15, 2.35, 60, {"amusement"}, "nearby_entertainment", True,
                         name_en="Lakeside World", countries={"fr"}, admin=[{"Wiki Lake"}, set(), set()])
        found = DiscoveryResult(candidates=[item], group_counts={"nearby_entertainment": 1})
        links = {f"{lang}wiki": {"title": "Park"} for lang in
                 "de fr es en uk pl it pt zh ru no sv ja ko hi ar nl fi hu cs da el ca sl ro id is bg ka be tr".split()}
        self.discovery.side_effect = collect_places
        with patch.dict(app.config, PRIAMUI_WIKIDATA_DISCOVERY="1"), \
                patch("services.place_service.discover_wikidata", return_value=found) as wikidata, \
                patch("services.place_service.fetch_geoapify") as geoapify, \
                patch("services.tourism_http.TourismHTTP.json", side_effect=answers({"entities": {"Q9877": {"sitelinks": links}}})), \
                patch("services.place_service.fetch_views", return_value=250000):
            self.create(category_ids=["6"])
            result = self.result()
            self.assertEqual(result["status"], "completed")
            self.assertEqual([v["name"] for v in result["visits"]], ["Lakeside World"])
            geoapify.assert_not_called()
            self.assertEqual(wikidata.call_count, 1)
        with self.connect() as conn:
            rows = conn.execute("""
                SELECT p.source, p.external_id, p.city_id, p.significance_tier, p.tourist_type, n.destination_id
                FROM trip_places t JOIN places p ON p.id=t.place_id
                JOIN nearby_places n ON n.place_id=p.id WHERE t.trip_id=%s
            """, (self.trip_id,)).fetchall()
        self.assertEqual(rows, [dict(source="wikidata", external_id="wd:Q9877", city_id=nearby,
                                     significance_tier=1, tourist_type="amusement", destination_id=self.city)])

    def test_wikidata_failure_does_not_replace_previous_complete_route(self):
        self.create(category_ids=["3"])
        before = self.result()
        self.assertEqual(before["status"], "completed")
        self.discovery.side_effect = collect_places
        failed = DiscoveryResult(errors={"WDQS": "HTTP 429."}, failed_groups=["landmarks"])
        with patch.dict(app.config, PRIAMUI_WIKIDATA_DISCOVERY="1"), \
                patch("services.place_service.discover_wikidata", return_value=failed), \
                patch("services.tourism_http.TourismHTTP.json", side_effect=answers({"entities": {}})), \
                patch("services.place_service.fetch_views", return_value=None):
            self.retry(before["attempt_id"])
        after = self.result()
        # Неповна відповідь джерела не замінює попередній повний результат.
        self.assertEqual(after["status"], "failed")
        self.assertEqual([v["name"] for v in after["visits"]], [v["name"] for v in before["visits"]])
        self.assertEqual(after["saved_at"], before["saved_at"])

    def test_old_cache_refresh_links_regional_park_and_reuses_it_on_retry(self):
        # Старі рядки свіжі, але не засвідчують проведення розширеного пошуку.
        with self.connect() as conn:
            nearby = conn.execute("""
                INSERT INTO cities(country_id,name,international_name,latitude,longitude)
                VALUES (%s,'Озеро','Lake Town',49.15,2.35) RETURNING id
            """, (self.france,)).fetchone()["id"]
            conn.execute("""
                WITH existing AS (
                    INSERT INTO places(city_id, source, external_id, name, latitude, longitude)
                    SELECT %s,'osm','node:' || (990000+i),'Local Square',48.85,2.35 FROM generate_series(1,20) i
                    RETURNING id
                ) INSERT INTO place_categories(place_id,category_id) SELECT id,4 FROM existing
            """, (self.city,))
        outside = parse_feature(feature("entertainment.theme_park", city="Lake Town", lat=49.15, lon=2.35,
                                        name="Lakeside World", raw={"wikidata": "Q9876"}), "fr")
        outside.tourism_metadata["regional_search"] = True
        self.discovery.side_effect = collect_places
        links = {f"{lang}wiki": {"title": "Park"} for lang in
                 "de fr es en uk pl it pt zh ru no sv ja ko hi ar nl fi hu cs da el ca sl ro id is bg ka be tr".split()}
        with patch("services.place_service.fetch_geoapify", return_value=([outside], Counter(received=1))) as search, \
                patch("services.tourism_http.TourismHTTP.json", side_effect=answers({"entities": {"Q9876": {"sitelinks": links}}})), \
                patch("services.place_service.fetch_views", return_value=250000) as views:
            self.create(category_ids=["6"])
            result = self.result()
            self.assertEqual(result["status"], "completed")
            self.assertEqual([v["name"] for v in result["visits"]], ["Lakeside World"])
            self.assertIn("Lakeside World", self.client.get(self.url + "/result").get_data(as_text=True))
            self.retry(result["attempt_id"])
            self.assertEqual(self.result()["status"], "completed")
            search.assert_called_once()
            views.assert_called_once()
        with self.connect() as conn:
            rows = conn.execute("""
                SELECT p.city_id, p.significance_tier, p.tourist_type, n.destination_id
                FROM trip_places t JOIN places p ON p.id=t.place_id
                JOIN nearby_places n ON n.place_id=p.id WHERE t.trip_id=%s
            """, (self.trip_id,)).fetchall()
            self.assertEqual(rows, [dict(city_id=nearby, significance_tier=1, tourist_type="amusement",
                                         destination_id=self.city)])
            self.assertEqual(conn.execute("SELECT count(*) FROM places WHERE city_id=%s",
                                          (self.city,)).fetchone()["count"], 20)
