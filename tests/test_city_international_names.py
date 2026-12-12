from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
import os
import unittest

import psycopg

from scripts.backfill_city_international_names import backfill, plan_updates, prepare_reference
from scripts.import_geonames import GeoCity, international_name, import_locations
from tests.test_trips import city_row


def sources(directory):
    directory = Path(directory)
    cities = directory / "cities1000.zip"
    alt = directory / "alternateNamesV2.zip"
    rows = [
        city_row(101, "Warszawa", 52.22977, 21.01178, "PL"),
        city_row(102, "Paris", 48.85341, 2.3488, "FR"),
        city_row(103, "Paris", 48.85341, 2.3488, "FR"),
        city_row(104, "Paris", 48.85341, 2.3488, "US"),
    ]
    with ZipFile(cities, "w") as archive:
        archive.writestr("cities1000.txt", "\n".join(rows))
    alternates = [
        "1\t101\tuk\tВаршава\t\t\t\t\t\t",
        "2\t101\ten\tHistorical Warsaw\t1\t\t\t1\t\t",
        "3\t101\ten\tWarszawa\t\t\t\t\t\t",
        "4\t101\ten\tWarsaw\t1\t\t\t\t\t",
        "5\t102\tuk\tПариж\t\t\t\t\t\t",
        "6\t103\tuk\tПариж\t\t\t\t\t\t",
        "7\t104\tuk\tПариж\t\t\t\t\t\t",
    ]
    with ZipFile(alt, "w") as archive:
        archive.writestr("alternateNamesV2.txt", "\n".join(alternates))
    return prepare_reference(cities, alt)


class CityNamesTests(unittest.TestCase):
    def test_confirmed_english_beats_primary_and_historical_alternates(self):
        with TemporaryDirectory() as temporary:
            reference = sources(temporary)
        rows = [(12, "PL", "Варшава", 52.22977, 21.01178, None, None)]
        self.assertEqual(plan_updates(rows, reference)[0], [(12, "Warsaw", 101)])
        self.assertEqual(international_name(GeoCity("UA", "Львів", "Lviv", 0, 0), None), "Lviv")
        self.assertEqual(international_name(GeoCity("PL", "Łódź", "Lodz", 0, 0), None), "Łódź")

    def test_same_location_ambiguity_and_coordinate_drift_are_skipped(self):
        with TemporaryDirectory() as temporary:
            reference = sources(temporary)
        rows = [(1, "FR", "Париж", 48.85341, 2.3488, None, None),
                (2, "PL", "Варшава", 52.22978, 21.01178, None, None),
                (3, "PL", "Варшава", 52.22977, 21.01178, None, None),
                (4, "PL", "Warszawa", 52.22977, 21.01178, None, None),
                (5, "US", "Париж", 48.85341, 2.3488, None, None)]
        updates, stats = plan_updates(rows, reference)
        self.assertEqual(updates, [(5, "Paris", 104)])
        self.assertEqual((stats["ambiguous"], stats["unmatched"]), (3, 1))

    def test_reference_already_assigned_cannot_be_reassigned(self):
        with TemporaryDirectory() as temporary:
            reference = sources(temporary)
        rows = [(1, "PL", "Варшава", 52.22977, 21.01178, "Warsaw", 101),
                (2, "PL", "Варшава", 52.22977, 21.01178, None, None)]
        updates, stats = plan_updates(rows, reference)
        self.assertFalse(updates)
        self.assertEqual((stats["already_complete"], stats["ambiguous"]), (1, 1))


DSN = os.environ.get("PRIAMUI_GEONAMES_TEST_DSN")


@unittest.skipUnless(DSN, "Потрібна окрема тимчасова PostgreSQL для GeoNames.")
class CityNamesDatabaseTests(unittest.TestCase):
    def test_migration_dry_run_backfill_and_future_import_keep_city_and_trip_ids(self):
        if not psycopg.conninfo.conninfo_to_dict(DSN).get("dbname", "").startswith("priamui_test_"):
            raise ValueError("Очікується тимчасова БД priamui_test_*.")
        migration = Path(__file__).resolve().parents[1] / "database/migrations/004_city_international_names.sql"
        with psycopg.connect(DSN) as connection:
            if connection.execute("SELECT to_regclass('public.cities')").fetchone()[0]:
                raise ValueError("Очікується порожня тимчасова БД.")
            connection.execute("""
                CREATE TABLE countries (
                    id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY, code varchar(2) UNIQUE, name varchar(100)
                );
                CREATE TABLE cities (
                    id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    country_id integer NOT NULL REFERENCES countries(id), name varchar(150) NOT NULL,
                    latitude double precision, longitude double precision
                );
                CREATE TABLE trips (
                    id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY, city_id integer NOT NULL REFERENCES cities(id)
                );
            """)
            connection.execute("INSERT INTO countries (code,name) VALUES (%s,%s),(%s,%s)",
                               ("PL", "Польща", "FR", "Франція"))
            for code, name, latitude, longitude in (("PL", "Варшава", 52.22977, 21.01178),
                                                     ("FR", "Париж", 48.85341, 2.3488)):
                connection.execute("""
                    INSERT INTO cities (country_id,name,latitude,longitude)
                    SELECT id,%s,%s,%s FROM countries WHERE code=%s
                """, (name, latitude, longitude, code))
            connection.execute("INSERT INTO trips (city_id) VALUES (1)")
        with psycopg.connect(DSN, autocommit=True) as connection:
            connection.execute(migration.read_text(encoding="utf-8"))

        with TemporaryDirectory() as temporary:
            reference = sources(temporary)
        report = backfill(DSN, reference)
        self.assertEqual((report["matched"], report["ambiguous"], report["updated"]), (1, 1, 0))
        with psycopg.connect(DSN) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM cities WHERE international_name IS NOT NULL")
                             .fetchone()[0], 0)
        self.assertEqual(backfill(DSN, reference, apply=True)["updated"], 1)
        self.assertEqual(backfill(DSN, reference, apply=True)["updated"], 0)
        with psycopg.connect(DSN) as connection:
            self.assertEqual(connection.execute("""
                SELECT id,name,latitude,longitude,international_name,geonames_id FROM cities ORDER BY id
            """).fetchall(), [(1, "Варшава", 52.22977, 21.01178, "Warsaw", 101),
                               (2, "Париж", 48.85341, 2.3488, None, None)])
            self.assertEqual(connection.execute("SELECT city_id FROM trips").fetchone()[0], 1)
        self.assertEqual(import_locations(DSN, [], [("PL", "Warszawa", 52.23, 21.01, "Warsaw", 101)]), (0, 0))
        with psycopg.connect(DSN) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM cities").fetchone()[0], 2)
