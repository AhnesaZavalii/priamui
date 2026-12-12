"""Заповнення міжнародних назв і GeoNames ID за наявними локальними архівами."""

import argparse
from collections import Counter, defaultdict
import os
from pathlib import Path
from unicodedata import normalize
from zipfile import BadZipFile

import psycopg

from scripts.import_geonames import (
    ALTERNATE_NAMES, CITIES, get_file, international_name, read_alternate_names, read_cities,
)


def matching_name(value):
    return normalize("NFC", " ".join(value.split()).casefold())


def prepare_reference(city_file, alternate_file):
    cities = read_cities(city_file, None, Counter())
    if not cities:
        raise ValueError("Довідник міст GeoNames порожній.")
    names, aliases = read_alternate_names(alternate_file, dict.fromkeys(cities, 150), capture_aliases=True)
    reference = defaultdict(dict)
    for identifier, city in cities.items():
        spelling = international_name(city, names["en"].get(identifier))
        known_names = {matching_name(value) for value in (city.name, city.ascii_name, *aliases.get(identifier, ())) if value}
        records = reference[city.code, city.latitude, city.longitude]
        for alias in known_names:
            records.setdefault(alias, {})[int(identifier)] = spelling
    return reference


def plan_updates(rows, reference):
    occupied = {row[6] for row in rows if row[6] is not None}
    stats = Counter()
    possible = []
    references = Counter()
    for city_id, code, name, latitude, longitude, current_name, identifier in rows:
        if current_name and identifier is not None:
            stats["already_complete"] += 1
            continue
        candidates = reference.get((code, latitude, longitude), {}).get(matching_name(name), {})
        if identifier is not None:
            candidates = {identifier: candidates[identifier]} if identifier in candidates else {}
        else:
            references.update(candidates.keys())
        possible.append((city_id, identifier, candidates))

    updates = []
    for city_id, current_id, candidates in possible:
        if not candidates:
            stats["unmatched"] += 1
            continue
        if len(candidates) > 1:
            stats["ambiguous"] += 1
            continue
        identifier, spelling = next(iter(candidates.items()))
        # Одне джерело не можна прив'язати до кількох наявних рядків навіть за однакових координат.
        if current_id is None and (identifier in occupied or references[identifier] != 1):
            stats["ambiguous"] += 1
            continue
        updates.append((city_id, spelling, identifier))
        stats["matched"] += 1
    return updates, stats


def backfill(dsn, reference, *, apply=False):
    with psycopg.connect(dsn, connect_timeout=10) as connection, connection.cursor() as cursor:
        if apply:
            cursor.execute("LOCK TABLE public.cities IN SHARE ROW EXCLUSIVE MODE")
        else:
            cursor.execute("SET TRANSACTION READ ONLY")
        rows = cursor.execute("""
            SELECT cities.id, countries.code, cities.name, cities.latitude, cities.longitude,
                   cities.international_name, cities.geonames_id
            FROM public.cities JOIN public.countries ON countries.id = cities.country_id
        """).fetchall()
        updates, stats = plan_updates(rows, reference)
        if apply and updates:
            cursor.execute("""
                CREATE TEMP TABLE city_name_matches (
                    city_id integer PRIMARY KEY, international_name varchar(150), geonames_id bigint
                ) ON COMMIT DROP
            """)
            with cursor.copy("COPY city_name_matches FROM STDIN") as copy:
                for update in updates:
                    copy.write_row(update)
            cursor.execute("""
                UPDATE public.cities
                SET international_name = COALESCE(cities.international_name, matches.international_name),
                    geonames_id = COALESCE(cities.geonames_id, matches.geonames_id)
                FROM city_name_matches AS matches
                WHERE cities.id = matches.city_id
            """)
            stats["updated"] = cursor.rowcount
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path(".geonames"))
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--dry-run", action="store_true", help="Зіставити записи PostgreSQL у транзакції лише для читання.")
    modes.add_argument("--apply", action="store_true", help="Заповнити нові поля в явно вказаній БД.")
    args = parser.parse_args()
    dsn = os.environ.get("PRIAMUI_IMPORT_DSN")
    if not dsn:
        parser.error("Задайте PRIAMUI_IMPORT_DSN для потрібної PostgreSQL.")
    try:
        reference = prepare_reference(get_file(args.data_dir, CITIES, True),
                                      get_file(args.data_dir, ALTERNATE_NAMES, True))
        stats = backfill(dsn, reference, apply=args.apply)
    except psycopg.errors.UndefinedColumn:
        parser.exit(1, "Спочатку застосуйте міграцію 004_city_international_names.sql.\n")
    except psycopg.Error as error:
        parser.exit(1, f"Помилка PostgreSQL ({type(error).__name__}, SQLSTATE {error.sqlstate or '—'}).\n")
    except FileNotFoundError as error:
        parser.exit(1, f"{error}\n")
    except (OSError, ValueError, KeyError, BadZipFile) as error:
        parser.exit(1, f"Не вдалося прочитати локальні архіви GeoNames ({type(error).__name__}).\n")
    print(f"Зіставлено: {stats['matched']}. Уже заповнено: {stats['already_complete']}. "
          f"Неоднозначних: {stats['ambiguous']}. Без збігу: {stats['unmatched']}. "
          f"Записано: {stats['updated']}.")


if __name__ == "__main__":
    main()
