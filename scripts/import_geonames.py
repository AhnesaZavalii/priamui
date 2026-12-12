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
from urllib.request import urlopen
from zipfile import BadZipFile, ZipFile


SOURCE_URL = "https://download.geonames.org/export/dump/"
COUNTRIES = "countryInfo.txt"
CITIES = "cities1000.zip"
ALTERNATE_NAMES = "alternateNamesV2.zip"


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
        if (len(columns) != 19 or not re.fullmatch(r"[1-9][0-9]*", geoname_id)
                or columns[6] != "P" or code not in countries or not valid_name(name, 150)
                or not (-90 <= latitude <= 90 and -180 <= longitude <= 180)):
            stats["skipped_cities"] += 1
            continue
        if geoname_id in cities:
            stats["duplicate_cities"] += 1
            continue
        cities[geoname_id] = (code, name, latitude, longitude)
    return cities


def read_ukrainian_names(path, limits):
    names = {}
    for columns in read_zip_rows(path, "alternateNamesV2.txt"):
        if len(columns) < 10 or columns[2] != "uk" or columns[1] not in limits:
            continue
        alternate_id, geoname_id = columns[:2]
        name = columns[3].strip()
        if (any(columns[5:10]) or not valid_name(name, limits[geoname_id])
                or not re.fullmatch(r"[1-9][0-9]*", alternate_id)):
            continue
        priority = (columns[4] != "1", int(alternate_id))
        if geoname_id not in names or priority < names[geoname_id][0]:
            names[geoname_id] = (priority, name)
    return {geoname_id: value[1] for geoname_id, value in names.items()}


def prepare_data(country_file, city_file, alternate_file=None):
    stats = Counter()
    countries = read_countries(country_file, stats)
    cities = read_cities(city_file, countries, stats)
    if not countries or not cities:
        raise ValueError("Довідник країн або міст порожній після перевірки.")

    names = {}
    if alternate_file:
        limits = {geoname_id: 150 for geoname_id in cities}
        limits.update({geoname_id: 100 for _, geoname_id in countries.values()})
        names = read_ukrainian_names(alternate_file, limits)

    country_rows = [
        (code, names.get(geoname_id, name)) for code, (name, geoname_id) in countries.items()
    ]
    city_rows = [
        (code, names.get(geoname_id, name), latitude, longitude)
        for geoname_id, (code, name, latitude, longitude) in cities.items()
    ]
    return country_rows, city_rows, stats


def import_locations(dsn, countries, cities):
    import psycopg

    with psycopg.connect(dsn, connect_timeout=10) as connection, connection.cursor() as cursor:
        # Блокування серіалізує паралельні імпорти, а довідник лишається доступним для читання.
        cursor.execute("LOCK TABLE public.countries, public.cities IN SHARE ROW EXCLUSIVE MODE")
        cursor.execute("""
            CREATE TEMP TABLE geonames_cities (
                code varchar(2), name varchar(150), latitude double precision, longitude double precision
            ) ON COMMIT DROP
        """)
        with cursor.copy("COPY geonames_cities (code, name, latitude, longitude) FROM STDIN") as copy:
            for city in cities:
                copy.write_row(city)

        cursor.executemany("""
            INSERT INTO public.countries (code, name) VALUES (%s, %s)
            ON CONFLICT (code) DO NOTHING
        """, countries)
        new_countries = cursor.rowcount

        # Порівнюємо кількість рядків для кожної комбінації назви й координат.
        # Якщо різні GeoNames ID мають однакову комбінацію, зберігаємо їхню кратність.
        cursor.execute("""
            WITH incoming AS (
                SELECT countries.id AS country_id, staged.name, staged.latitude, staged.longitude,
                       COUNT(*) AS amount
                FROM geonames_cities AS staged
                JOIN public.countries ON countries.code = staged.code
                GROUP BY countries.id, staged.name, staged.latitude, staged.longitude
            ), existing AS (
                SELECT country_id, name, latitude, longitude, COUNT(*) AS amount
                FROM public.cities
                GROUP BY country_id, name, latitude, longitude
            )
            INSERT INTO public.cities (country_id, name, latitude, longitude)
            SELECT incoming.country_id, incoming.name, incoming.latitude, incoming.longitude
            FROM incoming
            LEFT JOIN existing USING (country_id, name, latitude, longitude)
            CROSS JOIN LATERAL generate_series(1, incoming.amount - COALESCE(existing.amount, 0))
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
        countries, cities, stats = prepare_data(
            get_file(args.data_dir, COUNTRIES, args.offline),
            get_file(args.data_dir, CITIES, args.offline),
            get_file(args.data_dir, ALTERNATE_NAMES, args.offline) if args.ukrainian else None,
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
