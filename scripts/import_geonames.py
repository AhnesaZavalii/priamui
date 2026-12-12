"""Завантаження GeoNames і пакетний імпорт довідника Priamui."""

import argparse
from collections import Counter
from contextlib import closing
from io import TextIOWrapper
import os
from pathlib import Path
import re
import shutil
from tempfile import NamedTemporaryFile
from typing import NamedTuple
from unicodedata import name as unicode_name
from urllib.request import urlopen
from zipfile import BadZipFile, ZipFile


SOURCE_URL = "https://download.geonames.org/export/dump/"
COUNTRIES = "countryInfo.txt"
CITIES = "cities1000.zip"
ALTERNATE_NAMES = "alternateNamesV2.zip"


class GeoCity(NamedTuple):
    code: str
    name: str
    ascii_name: str
    latitude: float
    longitude: float


def get_file(directory, filename, offline):
    path = directory / filename
    if path.is_file():
        return path
    if offline:
        raise FileNotFoundError(f"Відсутній файл {filename}.")
    directory.mkdir(parents=True, exist_ok=True)
    output = NamedTemporaryFile(dir=directory, prefix=filename + ".", suffix=".part", delete=False)
    partial = Path(output.name)
    try:
        with output, closing(urlopen(SOURCE_URL + filename, timeout=90)) as response:
            shutil.copyfileobj(response, output)
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)
    return path


def read_zip_rows(path, member):
    with ZipFile(path) as archive, archive.open(member) as raw:
        with TextIOWrapper(raw, encoding="utf-8-sig") as source:
            for line in source:
                yield line.rstrip("\r\n").split("\t")


def valid_name(name, max_length):
    return 0 < len(name) <= max_length and "\x00" not in name


def read_countries(path, stats):
    countries = {}
    with path.open(encoding="utf-8-sig") as source:
        for line in source:
            if line.startswith("#") or not line.strip():
                continue
            columns = line.rstrip("\r\n").split("\t")
            if (len(columns) < 17 or not re.fullmatch(r"[A-Z]{2}", columns[0])
                    or not valid_name(columns[4].strip(), 100)):
                stats["skipped_countries"] += 1
                continue
            code = columns[0]
            if code in countries:
                stats["duplicate_countries"] += 1
                continue
            countries[code] = (columns[4].strip(), columns[16])
    return countries


def read_cities(path, countries, stats):
    cities = {}
    for columns in read_zip_rows(path, "cities1000.txt"):
        try:
            geoname_id, name, code = columns[0], columns[1].strip(), columns[8]
            latitude, longitude = float(columns[4]), float(columns[5])
        except (IndexError, ValueError):
            stats["skipped_cities"] += 1
            continue
        if (len(columns) != 19 or not re.fullmatch(r"[1-9][0-9]{0,18}", geoname_id)
                or int(geoname_id) > 2**63 - 1 or columns[6] != "P"
                or not re.fullmatch(r"[A-Z]{2}", code) or (countries is not None and code not in countries)
                or not valid_name(name, 150)
                or not (-90 <= latitude <= 90 and -180 <= longitude <= 180)):
            stats["skipped_cities"] += 1
            continue
        if geoname_id in cities:
            stats["duplicate_cities"] += 1
            continue
        cities[geoname_id] = GeoCity(code, name, columns[2].strip(), latitude, longitude)
    return cities


def read_alternate_names(path, limits, *, capture_aliases=False):
    names = {"uk": {}, "en": {}}
    aliases = {}
    for columns in read_zip_rows(path, "alternateNamesV2.txt"):
        if len(columns) < 10 or columns[2] not in names or columns[1] not in limits:
            continue
        alternate_id, geoname_id, language = columns[:3]
        name = columns[3].strip()
        if (any(columns[5:10]) or not valid_name(name, limits[geoname_id])
                or not re.fullmatch(r"[1-9][0-9]*", alternate_id)):
            continue
        priority = (columns[4] != "1", int(alternate_id))
        localized = names[language]
        if geoname_id not in localized or priority < localized[geoname_id][0]:
            localized[geoname_id] = (priority, name)
        if capture_aliases:
            aliases.setdefault(geoname_id, set()).add(name)
    return {language: {key: item[1] for key, item in records.items()}
            for language, records in names.items()}, aliases


def international_name(city, english):
    if english:
        return english
    if (city.ascii_name.isascii() and valid_name(city.ascii_name, 150)
            and any(char.isalpha() and not unicode_name(char, "").startswith("LATIN ") for char in city.name)):
        return city.ascii_name
    return city.name


def prepare_data(country_file, city_file, alternate_file=None, *, ukrainian=True):
    stats = Counter()
    countries = read_countries(country_file, stats)
    cities = read_cities(city_file, countries, stats)
    if not countries or not cities:
        raise ValueError("Довідник країн або міст порожній після перевірки.")

    names = {"uk": {}, "en": {}}
    if alternate_file:
        limits = {geoname_id: 150 for geoname_id in cities}
        limits.update({geoname_id: 100 for _, geoname_id in countries.values()})
        names, _ = read_alternate_names(alternate_file, limits)
    local_names = names["uk"] if ukrainian else {}

    country_rows = [
        (code, local_names.get(geoname_id, name)) for code, (name, geoname_id) in countries.items()
    ]
    city_rows = [
        (city.code, local_names.get(geoname_id, city.name), city.latitude, city.longitude,
         international_name(city, names["en"].get(geoname_id)), int(geoname_id))
        for geoname_id, city in cities.items()
    ]
    return country_rows, city_rows, stats


def import_locations(dsn, countries, cities):
    import psycopg

    with psycopg.connect(dsn, connect_timeout=10) as connection, connection.cursor() as cursor:
        # Блокування серіалізує паралельні імпорти, а довідник лишається доступним для читання.
        cursor.execute("LOCK TABLE public.countries, public.cities IN SHARE ROW EXCLUSIVE MODE")
        cursor.execute("""
            CREATE TEMP TABLE geonames_cities (
                code varchar(2), name varchar(150), latitude double precision, longitude double precision,
                international_name varchar(150), geonames_id bigint
            ) ON COMMIT DROP
        """)
        with cursor.copy("COPY geonames_cities FROM STDIN") as copy:
            for city in cities:
                copy.write_row(city)

        cursor.executemany("""
            INSERT INTO public.countries (code, name) VALUES (%s, %s)
            ON CONFLICT (code) DO NOTHING
        """, countries)
        new_countries = cursor.rowcount

        # Спочатку звіряємо стабільні ID. Для старих рядків без ID зберігаємо попередній облік кратності.
        cursor.execute("""
            WITH incoming AS (
                SELECT countries.id AS country_id, staged.*,
                       row_number() OVER (
                           PARTITION BY countries.id, staged.name, staged.latitude, staged.longitude
                           ORDER BY staged.geonames_id
                       ) AS position
                FROM geonames_cities AS staged
                JOIN public.countries ON countries.code = staged.code
                WHERE NOT EXISTS (SELECT 1 FROM public.cities WHERE geonames_id = staged.geonames_id)
            ), existing AS (
                SELECT country_id, name, latitude, longitude, COUNT(*) AS amount
                FROM public.cities
                WHERE geonames_id IS NULL
                GROUP BY country_id, name, latitude, longitude
            )
            INSERT INTO public.cities (country_id, name, latitude, longitude, international_name, geonames_id)
            SELECT incoming.country_id, incoming.name, incoming.latitude, incoming.longitude,
                   incoming.international_name, incoming.geonames_id
            FROM incoming
            LEFT JOIN existing USING (country_id, name, latitude, longitude)
            WHERE incoming.position > COALESCE(existing.amount, 0)
        """)
        new_cities = cursor.rowcount

    return new_countries, new_cities


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path(".geonames"))
    parser.add_argument("--offline", action="store_true", help="Використати тільки локальні файли.")
    parser.add_argument("--ukrainian", action="store_true", help="Використати alternateNamesV2.zip.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Перевірити дані без підключення до БД.")
    mode.add_argument("--apply", action="store_true", help="Записати дані до явно вказаної БД.")
    args = parser.parse_args()
    dsn = os.environ.get("PRIAMUI_IMPORT_DSN")
    if args.apply and not dsn:
        parser.error("Для запису задайте PRIAMUI_IMPORT_DSN. Налаштування застосунку не читаються.")

    try:
        alternate = (get_file(args.data_dir, ALTERNATE_NAMES, args.offline)
                     if args.ukrainian or not args.offline or (args.data_dir / ALTERNATE_NAMES).is_file() else None)
        countries, cities, stats = prepare_data(
            get_file(args.data_dir, COUNTRIES, args.offline),
            get_file(args.data_dir, CITIES, args.offline),
            alternate,
            ukrainian=args.ukrainian,
        )
    except (OSError, ValueError, KeyError, BadZipFile) as error:
        parser.exit(1, f"Не вдалося підготувати GeoNames ({type(error).__name__}). "
                       "Перевірте джерело або завантажте файли вручну.\n")

    print(f"Країн: {len(countries)}. Міст: {len(cities)}.")
    print(f"Пропущено: країн {stats['skipped_countries']}, міст {stats['skipped_cities']}.")
    print(f"Повтори у файлах: країн {stats['duplicate_countries']}, міст {stats['duplicate_cities']}.")
    if args.apply:
        import psycopg

        try:
            new_countries, new_cities = import_locations(dsn, countries, cities)
        except psycopg.Error as error:
            parser.exit(1, f"Імпорт не виконано ({type(error).__name__}, "
                           f"SQLSTATE {error.sqlstate or '—'}). Записи не зафіксовано.\n")

        print(f"Додано: країн {new_countries}, міст {new_cities}.")
        print(f"Уже наявні: країн {len(countries) - new_countries}, міст {len(cities) - new_cities}.")


if __name__ == "__main__":
    main()
