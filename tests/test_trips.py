from datetime import date, timedelta
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

import psycopg
from psycopg.rows import dict_row
from werkzeug.datastructures import MultiDict
from wtforms import SelectChoice

from scripts.import_geonames import import_locations, prepare_data
from tests.test_auth import app
from forms import TripForm
from models import User
from repositories.trip_repository import create_trip


def city_row(geoname_id, name, latitude, longitude, code):
    return "\t".join(map(str, [
        geoname_id, name, name, "", latitude, longitude, "P", "PPL", code,
        "", "", "", "", "", 2000, "", "", "Europe/Kyiv", "2026-01-01",
    ]))


class GeonamesParsingTests(unittest.TestCase):
    def test_utf8_validation_localization_and_source_duplicates(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            countries = path / "countryInfo.txt"
            countries.write_text(
                "UA\tUKR\t804\t\tUkraine\t" + "\t" * 11 + "100\n"
                "UA\tUKR\t804\t\tUkraine\t" + "\t" * 11 + "100\n"
                "ZZZ\tbad\n", encoding="utf-8",
            )
            cities = path / "cities1000.zip"
            with ZipFile(cities, "w") as archive:
                archive.writestr("cities1000.txt", "\n".join([
                    city_row(1, "Test", 40, 20, "UA"),
                    city_row(1, "Test", 40, 20, "UA"),
                    city_row(2, "Test", 41, 20, "UA"),
                    city_row(3, "Bad", "NaN", 20, "UA"),
                    city_row(4, "Unknown", 40, 20, "XX"),
                    city_row(5, "X" * 151, 40, 20, "UA"),
                    city_row(6, "Outside", 40, 181, "UA"),
                ]))
            names = path / "alternateNamesV2.zip"
            with ZipFile(names, "w") as archive:
                archive.writestr("alternateNamesV2.txt", "\n".join([
                    "1\t100\tuk\tУкраїна\t1\t\t\t\t\t",
                    "2\t1\tuk\tІсторична назва\t1\t\t\t1\t\t",
                    "3\t1\tuk\tТест\t1\t\t\t\t\t",
                    "4\t2\ten\tTranslated\t1\t\t\t\t\t",
                ]))
            country_rows, city_rows, stats = prepare_data(countries, cities, names)

        self.assertEqual(country_rows, [("UA", "Україна")])
        self.assertEqual(city_rows, [("UA", "Тест", 40, 20, "Test", 1), ("UA", "Test", 41, 20, "Translated", 2)])
        self.assertEqual(stats, {
            "duplicate_countries": 1, "skipped_countries": 1,
            "duplicate_cities": 1, "skipped_cities": 4,
        })


def trip_data(**overrides):
    first = date.today() + timedelta(days=1)
    data = {
        "country_id": "1", "city_id": "1", "start_date": first.isoformat(),
        "end_date": (first + timedelta(days=2)).isoformat(), "adults": "1",
        "budget": "250.50", "currency": "EUR",
    }
    data.update(overrides)
    return MultiDict(data)


class TripFormTests(unittest.TestCase):
    def test_valid_paces_and_default_for_submissions_without_a_pace(self):
        with app.test_request_context():
            for value in ("relaxed", "balanced", "active"):
                with self.subTest(value=value):
                    form = TripForm(trip_data(travel_pace=value), meta={"csrf": False})
                    self.assertTrue(form.validate(), form.errors)
                    self.assertEqual(form.travel_pace.data, value)
            form = TripForm(trip_data(), meta={"csrf": False})
            self.assertTrue(form.validate(), form.errors)
            self.assertEqual(form.travel_pace.data, "balanced")

    def test_minimal_and_full_trip(self):
        with app.test_request_context():
            minimal = TripForm(trip_data(), meta={"csrf": False})
            self.assertTrue(minimal.validate(), minimal.errors)
            self.assertEqual(minimal.days, 3)
            same_day = TripForm(trip_data(end_date=minimal.start_date.data.isoformat()), meta={"csrf": False})
            self.assertTrue(same_day.validate(), same_day.errors)
            self.assertEqual(same_day.days, 1)
            full = TripForm(trip_data(
                adults="2", children="2", child_ages=["0", "17"], has_pets="y",
                need_accommodation="y", rooms_count="2", need_transport="y",
                transport_types=["bus", "train"], departure_country_id="1", departure_city_id="2",
                category_ids=["2", "3"],
            ), meta={"csrf": False})
            full.category_ids.choices = [SelectChoice(2, "Історія"), SelectChoice(3, "Мистецтво")]
            self.assertTrue(full.validate(), full.errors)
            self.assertEqual(full.child_ages.data, [0, 17])
            self.assertEqual(full.transport_types.data, ["bus", "train"])

    def test_rejects_invalid_or_oversized_submissions(self):
        first = date.today() + timedelta(days=1)
        cases = [
            ("country_id", {"country_id": ""}), ("city_id", {"city_id": "2147483648"}),
            ("start_date", {"start_date": date.min.isoformat()}),
            ("end_date", {"end_date": "not-a-date"}), ("end_date", {"end_date": date.today().isoformat()}),
            ("end_date", {"end_date": (first + timedelta(days=30)).isoformat()}),
            ("adults", {"adults": "0"}), ("children", {"adults": "20", "children": "1"}),
            ("child_ages", {"children": "1"}), ("child_ages", {"children": "1", "child_ages": "18"}),
            ("child_ages", {"children": "1", "child_ages": "1.5"}),
            ("budget", {"budget": "0"}), ("budget", {"budget": "NaN"}),
            ("budget", {"budget": "Infinity"}), ("budget", {"budget": "0.001"}),
            ("budget", {"budget": "10000000000.00"}), ("currency", {"currency": "JPY"}),
            ("travel_pace", {"travel_pace": "slow"}), ("travel_pace", {"travel_pace": ""}),
            ("rooms_count", {"need_accommodation": "y"}),
            ("need_accommodation", {"need_accommodation": "y", "rooms_count": "1",
                                    "end_date": first.isoformat()}),
            ("need_transport", {"need_transport": "y"}),
            ("departure_country_id", {"need_transport": "y", "transport_types": "bus"}),
            ("departure_city_id", {"need_transport": "y", "transport_types": "train",
                                   "departure_country_id": "1"}),
            ("transport_types", {"transport_types": "car"}),
            ("category_ids", {"category_ids": "999"}),
        ]
        with app.test_request_context():
            for field, values in cases:
                with self.subTest(values=values):
                    form = TripForm(trip_data(**values), meta={"csrf": False})
                    self.assertFalse(form.validate())
                    self.assertIn(field, form.errors)


DSN = os.environ.get("PRIAMUI_TEST_DSN")


@unittest.skipUnless(DSN, "Потрібна окрема тестова PostgreSQL.")
class PlannerDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database = psycopg.conninfo.conninfo_to_dict(DSN).get("dbname", "")
        if not database.startswith("priamui_test_"):
            raise ValueError("Ім’я тимчасової БД має починатися з priamui_test_.")
        root = Path(__file__).resolve().parents[1]
        with psycopg.connect(DSN) as connection:
            if connection.execute("SELECT to_regclass('public.users')").fetchone()[0]:
                raise ValueError("Для інтеграційних тестів потрібна порожня БД.")
            for filename in ("schema.sql", "seed.sql"):
                connection.execute((root / "database" / filename).read_text(encoding="utf-8"))

        cls.countries = [("UA", "Україна"), ("PL", "Польща")]
        cls.cities = [
            ("UA", "Тестове місто", 49.0, 31.0, "Test City", 1),
            ("UA", "Тестове місто", 49.1, 31.0, "Test City", 2),
            ("UA", "Тестове місто", 49.1, 31.0, "Test City", 3),
            ("PL", "Тестове місто", 52.0, 21.0, "Test City", 4),
        ]
        cls.first_import = import_locations(DSN, cls.countries, cls.cities)

    def connection(self):
        return psycopg.connect(DSN, row_factory=dict_row)

    def setUp(self):
        self.enterContext(patch.dict(app.config, {"TESTING": True}))
        self.enqueue = self.enterContext(patch("routes.trips.enqueue"))
        self.app_lookup = self.enterContext(patch("app.get_user_by_id"))
        self.enterContext(patch("repositories.location_repository.get_connection", self.connection))
        self.enterContext(patch("repositories.trip_repository.get_connection", self.connection))
        self.enterContext(patch("db.get_connection", side_effect=AssertionError("Unexpected default database")))
        self.enterContext(patch("flask_mail.Mail.send", side_effect=AssertionError("Unexpected email")))
        self.client = app.test_client()

    def sign_in(self, verified=True):
        with self.connection() as connection:
            row = connection.execute("""
                INSERT INTO users (name, email, password_hash, is_verified)
                VALUES (%s, %s, %s, %s)
                RETURNING id, name, email, password_hash, is_verified
            """, ("Тест", f"{uuid4().hex}@example.com", "fixture-hash", verified)).fetchone()
        user = User(**row)
        self.app_lookup.return_value = user
        with self.client.session_transaction() as session:
            session["_user_id"] = user.get_id()
        return user

    def geographic_ids(self):
        with self.connection() as connection:
            return connection.execute("""
                SELECT countries.code, countries.id AS country_id, min(cities.id) AS city_id
                FROM countries JOIN cities ON cities.country_id = countries.id
                GROUP BY countries.code, countries.id ORDER BY countries.code
            """).fetchall()

    def test_import_is_repeatable_and_preserves_homonyms(self):
        self.assertEqual(self.first_import, (2, 4))
        with self.connection() as connection:
            before = connection.execute("SELECT * FROM cities ORDER BY id").fetchall()
        self.assertEqual(import_locations(DSN, self.countries, self.cities), (0, 0))
        with self.connection() as connection:
            after = connection.execute("SELECT * FROM cities ORDER BY id").fetchall()
        self.assertEqual(before, after)
        self.assertEqual(len({row["id"] for row in after}), 4)

    def test_import_error_rolls_back_new_countries(self):
        with self.assertRaises(psycopg.errors.UniqueViolation):
            import_locations(DSN, [("DE", "Німеччина"), ("FR", "Польща")], [])
        with self.connection() as connection:
            row = connection.execute("SELECT count(*) AS amount FROM countries").fetchone()
        self.assertEqual(row["amount"], len(self.countries))

    def test_location_search_is_scoped_and_literal(self):
        self.assertEqual(self.client.get("/trips/locations/countries").status_code, 302)
        self.sign_in(verified=False)
        self.assertTrue(self.client.get("/trips/new").location.endswith("/verification-required"))
        self.sign_in()
        countries = self.client.get("/trips/locations/countries?q=ua").json["results"]
        self.assertEqual([country["code"] for country in countries], ["UA"])
        self.assertEqual(self.client.get("/trips/locations/countries?q=Укра").json["results"], countries)
        country_id = countries[0]["id"]
        cities = self.client.get("/trips/locations/cities", query_string={
            "country_id": country_id, "q": "тест",
        }).json["results"]
        self.assertEqual(len(cities), 3)
        self.assertEqual(self.client.get("/trips/locations/cities", query_string={
            "country_id": country_id, "q": "%",
        }).json, {"results": []})
        self.assertEqual(self.client.get("/trips/locations/cities?country_id=bad").status_code, 400)

    def test_create_and_read_trip_only_for_owner(self):
        owner = self.sign_in()
        self.assertEqual(self.client.post("/trips/new").status_code, 400)
        metadata = self.client.get("/trips/new").json
        self.assertEqual(len(metadata["categories"]), 11)
        poland, ukraine = self.geographic_ids()
        data = trip_data(
            country_id=str(ukraine["country_id"]), city_id=str(poland["city_id"]),
            children="2", child_ages=["0", "17"], has_pets="y",
            need_accommodation="y", rooms_count="2", need_transport="y",
            transport_types=["bus", "train"], departure_country_id=str(poland["country_id"]),
            departure_city_id=str(ukraine["city_id"]), category_ids=["2", "3", "3"],
            csrf_token=metadata["csrf_token"],
        )
        invalid = self.client.post("/trips/new", data=data)
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(set(invalid.json["errors"]), {"city_id", "departure_city_id"})
        data["city_id"] = str(ukraine["city_id"])
        data["departure_city_id"] = str(poland["city_id"])
        data["user_id"] = str(owner.id + 1)
        created = self.client.post("/trips/new", data=data)
        self.assertEqual(created.status_code, 201, created.get_data(as_text=True))
        self.assertEqual(created.json["days"], 3)
        detail_url = created.headers["Location"]
        detail = self.client.get(detail_url).json
        self.assertEqual(detail["adults"], 1)
        self.assertEqual(detail["child_ages"], [0, 17])
        self.assertEqual(detail["budget"], "250.50")
        self.assertEqual(detail["category_ids"], [2, 3])
        self.assertTrue(detail["preferences"]["need_bus"])
        self.assertTrue(detail["preferences"]["need_train"])
        self.assertTrue(detail["preferences"]["has_pets"])
        self.assertEqual(detail["preferences"]["rooms_count"], 2)
        self.assertEqual(detail["preferences"]["travel_pace"], "balanced")
        summary_url = created.json["summary_url"]
        summary = self.client.get(summary_url)
        self.assertEqual(summary.status_code, 200)
        self.assertIn("Туристичний маршрут ще не сформовано", summary.get_data(as_text=True))
        self.sign_in()
        self.assertEqual(self.client.get(detail_url).status_code, 404)
        self.assertEqual(self.client.get(summary_url).status_code, 404)

    def test_pace_cards_and_submitting_the_selected_pace(self):
        self.sign_in()
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertLess(html.index('name="budget"'), html.index("У якому темпі подорожуємо?"))
        self.assertLess(html.index("У якому темпі подорожуємо?"), html.index("Що вас цікавить?"))
        for value in ("relaxed", "active"):
            self.assertRegex(html, rf'name="travel_pace" type="radio" value="{value}"[^>]*required\s*>')
        self.assertRegex(html, r'name="travel_pace" type="radio" value="balanced"[^>]*checked')
        for icon in ("coffee", "footprints", "zap"):
            with self.client.get(f"/static/icons/{icon}.svg") as asset:
                self.assertEqual(asset.status_code, 200)
        location = self.geographic_ids()[0]
        data = trip_data(country_id=str(location["country_id"]), city_id=str(location["city_id"]),
                         csrf_token=self.client.get("/trips/new").json["csrf_token"], travel_pace="fast")
        rejected = self.client.post("/trips/new", data=data)
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(set(rejected.json["errors"]), {"travel_pace"})
        for value in ("relaxed", "balanced", "active"):
            data["travel_pace"] = value
            created = self.client.post("/trips/new", data=data)
            self.assertEqual(created.status_code, 201, created.get_data(as_text=True))
            self.assertEqual(self.client.get(created.headers["Location"]).json["preferences"]["travel_pace"], value)

    def test_child_insert_error_rolls_back_all_trip_rows(self):
        owner = self.sign_in()
        location = self.geographic_ids()[0]
        with app.test_request_context():
            form = TripForm(trip_data(
                country_id=str(location["country_id"]), city_id=str(location["city_id"]),
            ), meta={"csrf": False})
            self.assertTrue(form.validate(), form.errors)
            # Помилка зовнішнього ключа виникає на останньому записі транзакції.
            form.category_ids.data = [2_147_483_647]
            with self.assertRaises(psycopg.errors.ForeignKeyViolation):
                create_trip(owner.id, form)
        with self.connection() as connection:
            row = connection.execute("SELECT count(*) AS amount FROM trips WHERE user_id = %s",
                                     (owner.id,)).fetchone()
        self.assertEqual(row["amount"], 0)
