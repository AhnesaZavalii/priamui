from contextlib import redirect_stdout
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from io import StringIO
import os
from pathlib import Path
import unittest

import psycopg

from repositories.itinerary_repository import ItineraryRepository
from scripts.generate_itinerary import print_report
from services.itinerary_schedule import hours_for_day, make_candidates
from services.itinerary_service import generate


START = date(2026, 12, 20)
END = date(2026, 12, 23)


def place(number, category=1, latitude=48.85, longitude=2.35, **kwargs):
    # У тестах часу та бюджету задаємо конкретний тип замість безіменної широкої категорії.
    kind = {1: "Tower", 3: "Museum", 4: "Park"}.get(category, "Place")
    return dict(id=number, city_id=1, name=f"{kind} {number}", latitude=latitude, longitude=longitude,
                category_ids=[category], category_names=[f"Category {category}"],
                **kwargs)


def snapshot(**trip_changes):
    trip = dict(id=1, city_id=1, city="Test City", departure_city="Origin", departure_city_id=2,
                start_date=START, end_date=END, adults=2, child_ages=[], has_pets=False, need_accommodation=False,
                rooms_count=None, modes=[], category_ids=[], latitude=48.85, longitude=2.35,
                budget=Decimal(500), currency="EUR")
    trip.update(trip_changes)
    return {"trip": trip, "places": [], "transport": [], "hotels": []}


def offer(identifier, direction, depart, arrive, **updates):
    outward = direction == "outbound"
    row = dict(id=identifier, direction=direction, transport_type="train", departure_city_id=2 if outward else 1,
               arrival_city_id=1 if outward else 2, departure_time=datetime.fromisoformat(depart).astimezone(timezone.utc),
               arrival_time=datetime.fromisoformat(arrive).astimezone(timezone.utc),
               departure_timezone="Europe/London" if outward else "Europe/Paris",
               arrival_timezone="Europe/Paris" if outward else "Europe/London", duration_minutes=180, stops=0,
               currency="EUR", price=Decimal(20), price_basis="group", tickets_left=10, pet_friendly=None,
               is_selected=False)
    row.update(updates)
    return row


def outward(**updates):
    return offer(1, "outbound", "2026-12-20T22:00:00+00:00", "2026-12-21T03:00:00+01:00", **updates)


def homeward(**updates):
    return offer(2, "return", "2026-12-23T17:00:00+01:00", "2026-12-24T01:00:00+00:00", **updates)


def hotel(identifier, **updates):
    row = dict(id=identifier, name=f"Hotel {identifier}", check_in=START + timedelta(days=1), check_out=END,
               currency="EUR", total_price=Decimal(80), total_price_tax_status="before_tax",
               pet_friendly=None, amenities=[], rating=Decimal(4), is_selected=False)
    row.update(updates)
    return row


class ItineraryTests(unittest.TestCase):
    def test_budget_and_unknown_prices_without_transport_or_hotel(self):
        data = snapshot(end_date=START, budget=Decimal(25))
        data["places"] = [place(1, estimated_price=Decimal(26), currency="EUR"),
                          place(2, fee="no"), place(3, category=4)]
        plan = generate(data, reserve=Decimal(5))
        self.assertTrue(plan.visits)
        self.assertNotIn(1, [v.place["id"] for v in plan.visits])
        # Безкоштовний вхід з OSM — відомий, решта цін — позначені оцінки за типом місця, а не нулі без пояснення.
        by_id = {v.place["id"]: v.cost for v in plan.visits}
        self.assertEqual((by_id[2].state, by_id[2].value), ("відомо", Decimal(0)))
        self.assertTrue(all(cost.note.startswith("Вхід:") for cost in by_id.values()))
        # Один день: харчування 70 і місцевий транспорт 16 EUR для двох дорослих входять у витрати.
        self.assertEqual(plan.remaining, Decimal(20) - Decimal(86))
        self.assertIsNone(plan.hotel)
        self.assertIsNone(plan.outbound)

    def test_travel_note_names_where_the_road_starts(self):
        data = snapshot(end_date=START, category_ids=[1])
        data["places"] = [place(1, 1, longitude=2.30), place(2, 1, longitude=2.33)]
        for place_row in data["places"]:
            place_row.update(popularity_views=200000, wikidata_id=f"Q{place_row['id']}")
        plan = generate(data)
        notes = [row[-1] for row in ItineraryRepository.validated_rows(data, plan)]
        self.assertGreaterEqual(len(notes), 2)
        self.assertIn("Дорога від центру міста:", notes[0])
        self.assertIn("Дорога від попереднього місця:", notes[1])
        self.assertFalse(any("Дорога до місця" in note for note in notes))

    def test_overnight_arrival_manual_choices_hotel_dates_and_after_date_return(self):
        data = snapshot(modes=["train"], child_ages=[5, 12], need_accommodation=True, rooms_count=2)
        data["transport"] = [outward(is_selected=True, price=Decimal(39), price_basis="unknown"),
                             homeward(), {**outward(), "id": 7, "price": Decimal(1)}]
        data["hotels"] = [hotel(3, check_in=START), hotel(4, is_selected=True)]
        data["places"] = [place(1), place(2, 11), place(3, 4)]
        plan = generate(data)
        self.assertEqual(plan.arrival.date(), START + timedelta(days=1))
        self.assertEqual(plan.outbound["id"], 1)
        self.assertEqual(plan.hotel["id"], 4)
        self.assertEqual(plan.costs[0].value, Decimal(39))
        self.assertEqual(plan.costs[0].state, "орієнтовно")
        self.assertTrue(any("після дати" in warning for warning in plan.warnings))
        self.assertEqual({v.place["id"] for v in plan.visits}, {1, 3})
        self.assertTrue(all(v.day >= 2 for v in plan.visits))
        self.assertTrue(all(v.duration <= 55 for v in plan.visits))
        self.assertIn("до податків", plan.costs[2].note)
        data["hotels"] = [hotel(3, check_in=START)]
        self.assertTrue(any("новий пошук житла" in w for w in generate(data).warnings))

    def test_pet_prohibition_and_insufficient_seats_override_manual_flags(self):
        data = snapshot(modes=["train"], has_pets=True, need_accommodation=True, rooms_count=1)
        data["transport"] = [outward(pet_friendly=False, is_selected=True), homeward(),
                             {**outward(tickets_left=1), "id": 3}, {**outward(), "id": 4}]
        data["hotels"] = [hotel(1, is_selected=True, amenities=["No pets"]), hotel(2)]
        plan = generate(data)
        self.assertEqual(plan.outbound["id"], 4)
        self.assertEqual(plan.hotel["id"], 2)
        self.assertTrue(any("Транспорт умовний" in warning for warning in plan.warnings))
        self.assertTrue(any("Житло умовне" in warning for warning in plan.warnings))

    def test_same_day_routes_without_compatible_pair_preserve_no_schedule(self):
        data = snapshot(modes=["train"], end_date=START)
        data["transport"] = [
            offer(1, "outbound", "2026-12-20T08:00:00+00:00", "2026-12-20T11:00:00+01:00"),
            offer(2, "return", "2026-12-20T12:00:00+01:00", "2026-12-20T14:00:00+00:00"),
            offer(3, "return", "2026-12-20T17:00:00+01:00", "2026-12-20T19:00:00+00:00"),
        ]
        data["places"] = [place(1)]
        plan = generate(data)
        self.assertEqual(plan.returning["id"], 3)
        self.assertTrue(all(time(12) <= v.start < time(16) for v in plan.visits))
        data["transport"].pop()
        self.assertFalse(generate(data).visits)
        self.assertTrue(generate(data).transport_alternatives["outbound"])

    def test_unknown_foreign_amount_and_confirmed_budget_deficit(self):
        data = snapshot(modes=["train"], budget=Decimal(70))
        data["transport"] = [outward(price=Decimal(40), price_basis="per_passenger"),
                             homeward(price=Decimal(100), currency="USD")]
        data["places"] = [place(1, fee="no")]
        plan = generate(data)
        self.assertEqual(plan.remaining, Decimal(-10) - 3 * Decimal(86))
        self.assertEqual(plan.totals["відомо"], Decimal(80))
        self.assertTrue(any(cost.currency == "USD" for cost in plan.unresolved))
        self.assertTrue(any("перевищують бюджет" in warning for warning in plan.warnings))

    def test_diversity_proximity_reproducibility_and_hours(self):
        data = snapshot(category_ids=[1, 3], child_ages=[10])
        data["places"] = [place(1, 1, popularity_views=1000, opening_hours="Su off"),
                          place(2, 1, latitude=48.851, popularity_views=1000),
                          place(3, 3, latitude=48.852, opening_hours="09:00-18:00"),
                          place(4, 1, latitude=48.95, popularity_views=1000)]
        plan = generate(data)
        first = [v for v in plan.visits if v.day == 1]
        self.assertEqual(first[0].place["id"], 2)
        self.assertEqual(first[1].place["id"], 3)
        self.assertGreater(first[1].break_minutes, 0)
        self.assertNotIn(1, [v.place["id"] for v in first])
        self.assertEqual(len({v.place["id"] for v in plan.visits}), len(plan.visits))
        data["places"].reverse()
        self.assertEqual(plan, generate(data))
        self.assertEqual(hours_for_day("Mo-Fr 09:00-17:00; Su off; PH off", 6), ([], True))
        self.assertEqual(hours_for_day("sunrise-sunset", 0), ([(0, 1440)], False))

    def test_no_data_returns_explainable_empty_result(self):
        plan = generate(snapshot())
        self.assertFalse(plan.visits)
        self.assertTrue(plan.warnings)
        self.assertTrue(plan.unresolved)

    def test_landmark_without_a_photo_outranks_nearby_secondary_places(self):
        data = snapshot(end_date=START, category_ids=[1, 2, 3])
        landmark = {**place(1, 1, longitude=2.41), "name": "Royal Tower", "popularity_views": 370000,
                    "wikidata_id": "Q1", "image_url": None}
        nearby = {**place(2, 3), "name": "Local cultural space", "popularity_views": 160,
                  "image_url": "https://example.invalid/photo"}
        broad = {**landmark, "id": 3, "category_ids": [1, 2, 3], "image_url": "https://example.invalid/photo"}
        candidates, _, _ = make_candidates(data["trip"], [landmark, nearby, broad])
        self.assertEqual(candidates[1].rating, candidates[3].rating)
        self.assertGreater(candidates[1].rating.popularity, candidates[2].rating.popularity)
        data["places"] = [nearby, landmark]
        plan = generate(data)
        self.assertEqual(plan.days[0].anchor, "Royal Tower")
        self.assertEqual(plan.visits[0].place["id"], 1)
        # Пам’ятка без даних про вхід: орієнтовно безкоштовна, і це чітко позначено.
        self.assertEqual(plan.visits[0].cost.state, "орієнтовно")
        self.assertIn("зазвичай безкоштовно", plan.visits[0].cost.note)

    def test_anchors_span_districts_companions_stay_nearby(self):
        data = snapshot(end_date=START + timedelta(days=2), category_ids=[1, 3, 4])
        data["places"] = [
            {**place(1, 1, longitude=2.31), "name": "West Tower", "popularity_views": 340000},
            {**place(2, 3, longitude=2.36), "name": "Central Museum", "popularity_views": 320000},
            {**place(3, 1, longitude=2.42), "name": "East Palace", "popularity_views": 300000},
            {**place(4, 4, longitude=2.312), "name": "West Park"},
            {**place(5, 4, longitude=2.419), "name": "East Park"},
        ]
        plan = generate(data)
        self.assertEqual({day.anchor for day in plan.days}, {"West Tower", "Central Museum", "East Palace"})
        dates = {v.place["id"]: v.date for v in plan.visits}
        self.assertEqual(dates[1], dates[4])
        self.assertEqual(dates[3], dates[5])

    def test_family_day_has_lunch_varied_durations_and_at_most_one_event_venue(self):
        data = snapshot(end_date=START, child_ages=[5, 12], category_ids=[1, 3, 4, 5, 6, 9])
        data["places"] = [
            {**place(1, 3), "name": "History Museum", "popularity_views": 250000},
            {**place(2, 1), "name": "Royal Tower", "popularity_views": 200000},
            {**place(3, 4), "name": "River Park", "popularity_views": 170000},
            {**place(4, 9), "name": "Harbour Viewpoint", "popularity_views": 130000},
            {**place(5, 5), "name": "Local Restaurant", "opening_hours": "24/7"},
            *[{**place(i, 6), "name": f"Cinema {i}", "popularity_views": 600000} for i in range(6, 11)],
        ]
        plan = generate(data)
        kinds = {visit.kind: visit.duration for visit in plan.visits}
        self.assertLessEqual(sum(v.kind in {"cinema", "performance"} for v in plan.visits), 1)
        self.assertNotIn("restaurant", kinds)
        self.assertGreater(kinds["museum"], kinds["park"])
        self.assertGreater(kinds["landmark"], kinds["viewpoint"])
        self.assertEqual(len(plan.visits), 4)
        self.assertEqual(plan.days[0].day.lunch[0].time(), time(12, 30))
        self.assertEqual(plan.days[0].meal_suggestion, "Local Restaurant")
        self.assertTrue(any(visit.start >= time(13, 30) for visit in plan.visits))
        for visit in plan.visits:
            self.assertTrue(
                visit.start >= time(13, 30)
                or (datetime.combine(START, visit.start) + timedelta(minutes=visit.duration)).time() <= time(12, 30),
            )

    def test_confirmed_carrier_prohibition_is_scoped_to_each_operating_segment(self):
        data = snapshot(modes=["flight", "train", "bus"], has_pets=True)
        data["transport"] = [
            outward(transport_type="flight", operator="Marketing Carrier", pet_friendly=True, is_selected=True,
                    segments=[{"transport_type": "flight", "operator": "Marketing Carrier",
                               "operating_operator": "Wizz Air Malta"}]),
            {**outward(transport_type="bus", operator="FlixBus"), "id": 3},
            {**outward(transport_type="train", operator="FlixTrain"), "id": 4},
            homeward(operator="Rail Example", pet_friendly=True),
        ]
        plan = generate(data)
        self.assertEqual(plan.outbound["id"], 4)
        self.assertEqual(plan.outbound["pet_status"], "conditional")
        self.assertEqual([item["id"] for item in plan.transport_alternatives["outbound"]], [4])
        self.assertTrue(any("Wizz Air" in warning and "FlixBus" in warning for warning in plan.warnings))
        self.assertTrue(any("Підтверджено сумісної пари" in warning for warning in plan.warnings))

    def test_airport_transfer_terminal_baggage_and_checkout_are_reserved_separately(self):
        data = snapshot(modes=["flight"], need_accommodation=True, rooms_count=2, child_ages=[5, 12])
        data["transport"] = [
            outward(transport_type="flight"),
            offer(2, "return", "2026-12-23T14:00:00+01:00", "2026-12-23T16:00:00+00:00",
                  transport_type="flight", departure_latitude=49.01, departure_longitude=2.55),
        ]
        data["hotels"] = [hotel(1)]
        data["places"] = [{**place(i), "name": f"Historic Tower {i}", "popularity_views": 200000} for i in range(1, 18)]
        plan = generate(data)
        margin = plan.returning["margin"]
        self.assertGreaterEqual(margin.transfer, 60)
        self.assertEqual((margin.terminal, margin.baggage, margin.family, margin.checkout), (120, 15, 20, 30))
        self.assertEqual(plan.city_end, datetime.combine(END, time(14)) - timedelta(minutes=margin.total))
        self.assertLess(plan.city_end.time(), time(12))
        self.assertTrue(all(visit.date < END or datetime.combine(visit.date, visit.start)
                            + timedelta(minutes=visit.duration) <= plan.city_end for visit in plan.visits))

    def test_combined_transport_and_hotel_estimate_changes_the_pair(self):
        data = snapshot(modes=["train"], need_accommodation=True, rooms_count=1, budget=Decimal(100))
        data["transport"] = [
            offer(1, "outbound", "2026-12-20T08:00:00+00:00", "2026-12-20T11:00:00+01:00", price=Decimal(55)),
            {**outward(price=Decimal(15), duration_minutes=1200), "id": 3},
            homeward(price=Decimal(10)),
        ]
        self.assertEqual(generate(data).outbound["id"], 1)
        data["hotels"] = [hotel(1, check_in=START, total_price=Decimal(65)),
                          hotel(2, total_price=Decimal(65))]
        plan = generate(data)
        self.assertEqual((plan.outbound["id"], plan.hotel["id"]), (3, 2))
        # Мінус харчування (70 EUR/день) і транспорт (16 EUR/день) для двох дорослих за три дні.
        self.assertEqual(plan.remaining, Decimal(10) - 3 * Decimal(86))


class TravelPaceTests(unittest.TestCase):
    def test_profiles_change_load_start_and_breaks_without_shortening_visits(self):
        durations = {}
        for pace, count, opening, pause, lunch in (
            ("relaxed", 3, 10, 25, 90), ("balanced", 5, 9, 15, 60), ("active", 7, 8, 10, 45),
        ):
            with self.subTest(pace=pace):
                data = snapshot(end_date=START, travel_pace=pace, category_ids=[3, 9])
                data["places"] = [
                    {**place(1, 3), "name": "History Museum", "popularity_views": 500000},
                    *[{**place(number, 9), "name": f"Viewpoint {number}", "popularity_views": 100000}
                      for number in range(2, 10)],
                ]
                plan = generate(data)
                day = plan.days[0].day
                self.assertEqual((day.opening.time(), day.closing.time()), (time(opening), time(21)))
                self.assertEqual((day.lunch[1] - day.lunch[0]).total_seconds() / 60, lunch)
                self.assertEqual(len(plan.visits), count)
                self.assertEqual({visit.break_minutes for visit in plan.visits[1:]}, {pause})
                self.assertEqual(plan.days[0].anchor, "History Museum")
                durations[pace] = next(visit.duration for visit in plan.visits if visit.kind == "museum")
                pointer = day.opening
                for visit in plan.visits:
                    start = datetime.combine(visit.date, visit.start)
                    end = start + timedelta(minutes=visit.duration)
                    self.assertGreaterEqual(start, pointer + timedelta(minutes=visit.transfer_minutes + visit.break_minutes))
                    self.assertTrue(end <= day.lunch[0] or start >= day.lunch[1])
                    pointer = end
        self.assertEqual(set(durations.values()), {105})

    def test_day_limits_use_youngest_age_instead_of_first_age(self):
        for ages, youngest, hour, limit in (([15, 5], 5, 18, 4), ([12, 6], 6, 19, 5), ([17, 12], 12, 20, 6)):
            with self.subTest(ages=ages):
                plan = generate(snapshot(end_date=START, child_ages=ages, travel_pace="active", category_ids=[11]))
                self.assertEqual((plan.pace.youngest, plan.pace.maximum, plan.pace.pause, plan.pace.lunch),
                                 (youngest, limit, 15, 60))
                day = plan.days[0].day
                self.assertEqual(day.closing.time(), time(hour))

    def test_adults_only_nightlife_requires_interest_skips_closed_hours_and_stays_optional(self):
        data = snapshot(end_date=START, category_ids=[11])
        data["places"] = [
            {**place(1, 11, opening_hours="Su 22:00-02:00", estimated_price=Decimal(30), currency="EUR"),
             "name": "Late Venue"},
            {**place(2, 11, opening_hours="Su off", popularity_views=500000), "name": "Closed Venue"},
            place(3, 1),
        ]
        plan = generate(data)
        day = plan.days[0]
        self.assertEqual(day.day.closing, datetime.combine(START + timedelta(days=1), time.min))
        self.assertEqual(day.evening.candidate.place["id"], 1)
        self.assertEqual(day.evening.start.time(), time(22))
        self.assertTrue(day.evening.hours_verified)
        self.assertEqual([visit.place["id"] for visit in plan.visits], [3])
        self.assertNotIn("Late Venue", [cost.label for cost in plan.costs])
        for ages, categories in (([], []), ([4], [11]), ([16], [11])):
            data["trip"].update(child_ages=ages, category_ids=categories)
            self.assertIsNone(generate(data).days[0].evening)

    def test_evening_suggestion_is_distinct_after_the_main_schedule_and_reports_unknown_hours(self):
        data = snapshot(category_ids=[5], child_ages=[12])
        data["places"] = [place(1), {**place(2, 5), "name": "Local Restaurant"}]
        plan = generate(data)
        evenings = [day.evening for day in plan.days if day.evening]
        self.assertEqual(len(evenings), 1)
        self.assertEqual(evenings[0].candidate.place["id"], 2)
        self.assertFalse(evenings[0].hours_verified)
        self.assertGreaterEqual(evenings[0].start.time(), time(17))
        last = plan.visits[0]
        self.assertGreater(evenings[0].start, datetime.combine(last.date, last.start) + timedelta(minutes=last.duration))
        output = StringIO()
        with redirect_stdout(output):
            print_report(data["trip"], plan)
        for message in ("Темп: Збалансований", "вік 12", "Необов’язково ввечері", "Уточніть години роботи"):
            self.assertIn(message, output.getvalue())

    def test_one_day_uses_transport_window_for_main_and_optional_activities(self):
        data = snapshot(end_date=START, modes=["train"], travel_pace="relaxed", category_ids=[11])
        data["transport"] = [
            offer(1, "outbound", "2026-12-20T06:00:00+00:00", "2026-12-20T11:00:00+01:00"),
            offer(2, "return", "2026-12-20T20:00:00+01:00", "2026-12-20T23:00:00+00:00"),
        ]
        data["places"] = [place(1), place(2, 11, opening_hours="20:00-23:00")]
        plan = generate(data)
        self.assertTrue(plan.visits)
        self.assertEqual(len(plan.days), 1)
        day = plan.days[0].day
        self.assertEqual(day.opening, plan.city_start)
        self.assertEqual(day.closing, plan.city_end)
        self.assertIsNone(plan.days[0].evening)
        self.assertTrue(all(plan.city_start <= datetime.combine(visit.date, visit.start)
                            <= plan.city_end - timedelta(minutes=visit.duration) for visit in plan.visits))


DSN = os.environ.get("PRIAMUI_ITINERARY_TEST_DSN")
PACE_DSN = os.environ.get("PRIAMUI_PACE_TEST_DSN")


@unittest.skipUnless(PACE_DSN, "Потрібна окрема тимчасова PostgreSQL для міграції темпу.")
class TravelPaceMigrationTests(unittest.TestCase):
    def test_migration_preserves_old_preferences_and_matches_fresh_schema(self):
        if not psycopg.conninfo.conninfo_to_dict(PACE_DSN).get("dbname", "").startswith("priamui_test_"):
            raise ValueError("Очікується тимчасова БД priamui_test_*.")
        root = Path(__file__).resolve().parents[1] / "database"
        with psycopg.connect(PACE_DSN, autocommit=True) as conn:
            if conn.execute("SELECT to_regclass('public.trip_preferences')").fetchone()[0]:
                raise ValueError("Очікується порожня тимчасова БД.")
            conn.execute((root / "schema.sql").read_text(encoding="utf-8"))
            conn.execute((root / "seed.sql").read_text(encoding="utf-8"))
            verification = (root / "verify_schema.sql").read_text(encoding="utf-8")
            expected_schema = conn.execute(verification).fetchall()
            conn.execute("ALTER TABLE public.trip_preferences DROP COLUMN travel_pace")
            owner = conn.execute("""INSERT INTO users (name,email,password_hash)
                                    VALUES ('Test','pace@example.invalid','fixture') RETURNING id""").fetchone()[0]
            country = conn.execute("INSERT INTO countries(name,code) VALUES ('Test','FR') RETURNING id").fetchone()[0]
            city = conn.execute("INSERT INTO cities(name,country_id) VALUES ('Test',%s) RETURNING id", (country,)).fetchone()[0]
            trip = conn.execute("""INSERT INTO trips(user_id,city_id,start_date,end_date,budget,currency)
                                   VALUES (%s,%s,%s,%s,100,'EUR') RETURNING id""", (owner, city, START, END)).fetchone()[0]
            conn.execute("""INSERT INTO trip_preferences(trip_id,need_accommodation,rooms_count,has_pets)
                            VALUES (%s,true,2,true)""", (trip,))
            migration = root / "migrations" / "005_travel_pace.sql"
            conn.execute(migration.read_text(encoding="utf-8"))
            self.assertEqual(conn.execute(verification).fetchall(), expected_schema)
            select = "SELECT travel_pace, need_accommodation, rooms_count, has_pets FROM trip_preferences WHERE trip_id=%s"
            self.assertEqual(conn.execute(select, (trip,)).fetchone(), ("balanced", True, 2, True))
            update = "UPDATE trip_preferences SET travel_pace=%s WHERE trip_id=%s"
            for value in ("relaxed", "balanced", "active"):
                conn.execute(update, (value, trip))
                self.assertEqual(conn.execute(select, (trip,)).fetchone()[0], value)
            for value, error in (("fast", psycopg.errors.CheckViolation), (None, psycopg.errors.NotNullViolation)):
                with self.assertRaises(error):
                    conn.execute(update, (value, trip))


@unittest.skipUnless(DSN, "Потрібна окрема тимчасова PostgreSQL для маршруту.")
class ItineraryDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not psycopg.conninfo.conninfo_to_dict(DSN).get("dbname", "").startswith("priamui_test_"):
            raise ValueError("Очікується тимчасова БД priamui_test_*.")
        root = Path(__file__).resolve().parents[1] / "database"
        cls.repository = ItineraryRepository(lambda: psycopg.connect(DSN))
        with psycopg.connect(DSN) as conn:
            if conn.execute("SELECT to_regclass('public.trip_places')").fetchone()[0]:
                raise ValueError("Очікується порожня тимчасова БД.")
            conn.execute((root / "schema.sql").read_text(encoding="utf-8"))
            conn.execute((root / "seed.sql").read_text(encoding="utf-8"))
            country = conn.execute("INSERT INTO countries(name,code) VALUES ('Test','FR') RETURNING id").fetchone()[0]
            cls.city = conn.execute("""INSERT INTO cities(name,country_id,latitude,longitude)
                                      VALUES ('Test',%s,48.85,2.35) RETURNING id""", (country,)).fetchone()[0]
            cls.user = conn.execute("""INSERT INTO users(name,email,password_hash)
                                      VALUES ('Test','itinerary@example.invalid','fixture') RETURNING id""").fetchone()[0]
            cls.places = []
            for name in ("Park", "Museum"):
                identifier = conn.execute("""INSERT INTO places(city_id,name,latitude,longitude,fee)
                                             VALUES (%s,%s,48.851,2.35,'no') RETURNING id""", (cls.city, name)).fetchone()[0]
                conn.execute("INSERT INTO place_categories (place_id,category_id) VALUES (%s,1)", (identifier,))
                cls.places.append(identifier)

    def setUp(self):
        with psycopg.connect(DSN) as conn:
            self.trip = conn.execute("""
                INSERT INTO trips(user_id,city_id,start_date,end_date,budget,currency)
                VALUES (%s,%s,%s,%s,1000,'EUR') RETURNING id
            """, (self.user, self.city, START, END)).fetchone()[0]
            conn.execute("INSERT INTO travelers(trip_id,traveler_type) VALUES (%s,'adult')", (self.trip,))

    def rows(self):
        with psycopg.connect(DSN) as conn:
            return conn.execute("SELECT * FROM trip_places WHERE trip_id=%s ORDER BY id", (self.trip,)).fetchall()

    def test_save_repeated_plan_and_reject_wrong_city_before_write(self):
        data = self.repository.load(self.trip)
        plan = generate(data)
        self.assertEqual(self.repository.save(data, plan), 2)
        original = self.rows()
        self.assertEqual(self.repository.save(data, generate(data)), 0)
        invalid = replace(plan.visits[0], place={**plan.visits[0].place, "id": 9999})
        with self.assertRaises(ValueError):
            self.repository.save(data, replace(plan, visits=[invalid]))
        self.assertEqual(self.rows(), original)

    def test_saved_pace_applies_during_replanning_without_persisting_evening_options(self):
        self.assertEqual(self.repository.load(self.trip)["trip"]["travel_pace"], "balanced")
        with psycopg.connect(DSN) as conn:
            conn.execute("INSERT INTO trip_preferences(trip_id,travel_pace) VALUES (%s,'active')", (self.trip,))
            conn.execute("INSERT INTO trip_interests(trip_id,category_id) VALUES (%s,11)", (self.trip,))
            club = conn.execute("""INSERT INTO places(city_id,name,latitude,longitude,opening_hours)
                                   VALUES (%s,'Late Venue',48.85,2.35,'22:00-23:30') RETURNING id""", (self.city,)).fetchone()[0]
            conn.execute("INSERT INTO place_categories(place_id,category_id) VALUES (%s,11)", (club,))
        data = self.repository.load(self.trip)
        plan = generate(data)
        self.assertEqual(plan.pace.option.code, "active")
        self.assertEqual(plan.days[0].day.opening.time(), time(8))
        self.assertTrue(any(day.evening and day.evening.candidate.place["id"] == club for day in plan.days))
        self.assertEqual(self.repository.save(data, plan), len(plan.visits))
        with psycopg.connect(DSN) as conn:
            self.assertFalse(conn.execute("SELECT 1 FROM trip_places WHERE trip_id=%s AND place_id=%s", (self.trip, club)).fetchone())
        self.assertEqual(self.repository.save(data, generate(data)), 0)

    def test_insert_error_rolls_back_replacement(self):
        data = self.repository.load(self.trip)
        plan = generate(data)
        self.repository.save(data, plan)
        original = self.rows()
        # Помилка під час реального SQL INSERT після видалення старих рядків.
        with psycopg.connect(DSN) as conn:
            conn.execute("""ALTER TABLE trip_places ADD CONSTRAINT itinerary_test_duration
                            CHECK (duration_minutes <> 61)""")
        try:
            updated = replace(plan, visits=[replace(plan.visits[0], duration=61)])
            with self.assertRaises(psycopg.errors.CheckViolation):
                self.repository.save(data, updated)
            self.assertEqual(self.rows(), original)
        finally:
            with psycopg.connect(DSN) as conn:
                conn.execute("ALTER TABLE trip_places DROP CONSTRAINT itinerary_test_duration")

    def test_save_rejects_changed_snapshot(self):
        data = self.repository.load(self.trip)
        plan = generate(data)
        with psycopg.connect(DSN) as conn:
            conn.execute("UPDATE trips SET budget=999 WHERE id=%s", (self.trip,))
        with self.assertRaisesRegex(ValueError, "змінилися"):
            self.repository.save(data, plan)
        self.assertEqual(self.rows(), [])

    def test_snapshot_reads_local_timezones_and_manual_selection_from_segments(self):
        with psycopg.connect(DSN) as conn:
            country = conn.execute("INSERT INTO countries(name,code) VALUES ('Origin','GB') RETURNING id").fetchone()[0]
            origin = conn.execute("INSERT INTO cities(name,country_id) VALUES ('Origin',%s) RETURNING id",
                                  (country,)).fetchone()[0]
            conn.execute("""INSERT INTO trip_preferences(trip_id,departure_city_id,need_train)
                            VALUES (%s,%s,true)""", (self.trip, origin))
            for direction, left, right, departure, arrival, from_zone, to_zone in (
                ("outbound", origin, self.city, "2026-12-20 22:00+00", "2026-12-21 02:00+00", "Europe/London", "Europe/Paris"),
                ("return", self.city, origin, "2026-12-23 16:00+00", "2026-12-24 01:00+00", "Europe/Paris", "Europe/London"),
            ):
                offer_id = conn.execute("""
                    INSERT INTO transport_offers(trip_id, transport_type, direction, departure_city_id, arrival_city_id,
                        departure_time, arrival_time, duration_minutes, currency, source, is_selected)
                    VALUES (%s,'train',%s,%s,%s,%s,%s,240,'EUR','test',true) RETURNING id
                """, (self.trip, direction, left, right, departure, arrival)).fetchone()[0]
                conn.execute("""
                    INSERT INTO transport_segments(transport_offer_id, segment_order, transport_type,
                        departure_time, arrival_time, departure_timezone, arrival_timezone, operator)
                    VALUES (%s,1,'train',%s,%s,%s,%s,'Example Rail')
                """, (offer_id, departure, arrival, from_zone, to_zone))
        data = self.repository.load(self.trip)
        self.assertEqual(data["transport"][0]["segments"][0]["operator"], "Example Rail")
        plan = generate(data)
        self.assertEqual(plan.arrival.hour, 3)
        self.assertEqual(plan.departure.hour, 17)
        self.assertTrue(plan.outbound["is_selected"])
        self.assertTrue(all(visit.day >= 2 for visit in plan.visits))
        self.assertEqual(self.repository.save(data, plan), 2)
