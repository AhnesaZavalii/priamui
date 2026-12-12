"""Діагностика та імпорт туристичних місць для одного міста."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import os

import psycopg
import requests

from repositories.place_repository import PlaceRepository
from services.geoapify_service import DEFAULT_RADIUS, probe_geoapify
from services.overpass_service import DEFAULT_ENDPOINTS, endpoint_pair, probe_overpass, qid, valid_coordinates
from services.place_service import DEFAULT_CANDIDATES, MAX_CANDIDATES, collect_places, has_photo
from services.tourism_http import PROJECT_URL, SourceError, TourismHTTP


PARIS = {"name": "Париж", "latitude": 48.85341, "longitude": 2.3488, "country_code": "FR"}
CATEGORIES = (
    "Визначні місця", "Історія та архітектура", "Мистецтво та культура", "Природа та парки",
    "Ресторани та кафе", "Розваги", "Шопінг", "Пляжі та відпочинок", "Оглядові майданчики",
    "Активний відпочинок", "Нічне життя",
)


def print_overpass_attempts(http):
    for attempt in http.overpass_attempts:
        status = f"HTTP {attempt.status}" if attempt.status is not None else "без HTTP-відповіді"
        print(f"Overpass · {attempt.group} · {attempt.url} · {status} · {attempt.seconds:.2f} с")


def print_candidate(index, place, report):
    categories = ", ".join(CATEGORIES[category - 1] for category in sorted(place.categories))
    views = place.popularity_views if place.popularity_views is not None else "немає даних"
    measured = f" ({place.popularity_updated_at.date()})" if place.popularity_updated_at else ""
    status = report.pageviews_status.get(place.external_id, "не перевірено")
    photo = f"{place.image_license}, {place.image_url}" if has_photo(place) else "немає"
    wikidata = f" · {place.wikidata_id}" if place.wikidata_id else ""
    print(f"{index:02}. {place.name}{wikidata} | {categories} | {place.description or 'без опису'}")
    print(f"    Фото: {photo} | Pageviews: {views}{measured} · {status}")


def print_report(report, source, inspect_qid=None):
    source_label = "Geoapify" if source == "geoapify" else "Overpass"
    print(f"Джерело пошуку: {source_label}.")
    if source_label in report.errors and not report.cached:
        print("Джерело туристичних місць тимчасово недоступне, збереженого кешу немає.")
    elif "received" in report.counts and not report.places:
        print("У межах пошуку туристичних місць не знайдено.")
    else:
        print(f"Місць: {len(report.places)}.")
    if "received" in report.counts:
        suffix = " (неповна вибірка)" if source_label in report.errors else ""
        print(f"Отримано об’єктів: {report.counts['received']}{suffix}. "
              f"Вибірок з обмеженням результатів: {report.counts['capped']}.")
    print(f"Відфільтровано: {report.counts['skipped']}. Дублікати: {report.counts['duplicates']}.")
    if source == "geoapify":
        print(f"Оцінка кредитів Geoapify за коректними відповідями: {report.counts['geoapify_credits']}.")
    print(f"HTTP-запитів: {report.requests}. Використано кеш: {'так' if report.cached else 'ні'}.")
    for service in ("Geoapify", "Overpass", "Wikidata", "Wikimedia Commons", "Pageviews"):
        print(f"  {service}: {report.requests_by_service.get(service, 0)} HTTP-запитів.")
    categories = Counter(category for place in report.places for category in place.categories)
    for category, name in enumerate(CATEGORIES, start=1):
        print(f"Категорія {category:02} · {name}: {categories[category]}")

    descriptions = Counter(place.description_language for place in report.places if place.description)
    print(f"Місць із Wikidata ID: {sum(bool(place.wikidata_id) for place in report.places)}. "
          f"Місць із P18 серед перевірених: {report.counts['has_p18']}.")
    print(f"Підтверджених українських назв у цьому запуску: {sum(place.name_uk for place in report.places)}. "
          f"Описів українською: {descriptions['uk']}, іншими мовами: {descriptions.total() - descriptions['uk'] - descriptions[None]}, "
          f"невідомою мовою: {descriptions[None]}.")
    images = report.images
    print(f"Файлів запитано: {len(images.requested)}, отримано з метаданими: {len(images.received)}, "
          f"схвалено: {len(images.accepted)}. Місць із фото та атрибуцією: {sum(map(has_photo, report.places))}.")
    for reason, count in Counter(images.rejected.values()).most_common():
        print(f"  Відхилено {count}: {reason}.")
    print(f"Місць із повними Pageviews за останні три місяці: {report.counts['complete_views']}. "
          f"Статей без повної статистики: {report.counts['unavailable_views']}.")
    if report.places:
        print("До 20 найкращих кандидатів для маршруту:")
    for index, place in enumerate(report.places[:20], start=1):
        print_candidate(index, place, report)
    if inspect_qid:
        print(f"Перевірка Wikidata {inspect_qid}:")
        matches = [(index, place) for index, place in enumerate(report.places, start=1)
                   if place.wikidata_id == inspect_qid]
        for index, place in matches:
            print_candidate(index, place, report)
        if not matches:
            print("Місця з таким Wikidata ID немає серед відібраних результатів.")
    for source, message in report.errors.items():
        print(f"{source}: {message}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Без запису в БД.")
    mode.add_argument("--apply", action="store_true", help="Явно дозволити запис до вибраної БД.")
    mode.add_argument("--probe", action="store_true", help="Мінімальний запит вибраного джерела без PostgreSQL.")
    parser.add_argument("--source", choices=("geoapify", "overpass"), default="geoapify",
                        help="Джерело місць. За замовчуванням Geoapify.")
    parser.add_argument("--radius", type=int, default=DEFAULT_RADIUS,
                        help="Радіус Geoapify в метрах (100–20000).")
    parser.add_argument("--trip-id", type=int, help="Взяти місто з наявної подорожі.")
    parser.add_argument("--candidates", type=int, default=DEFAULT_CANDIDATES,
                        help=f"Ліміт кандидатів окремо для Pageviews і фото (1–{MAX_CANDIDATES}, типово {DEFAULT_CANDIDATES}).")
    parser.add_argument("--inspect-qid", help="Показати місце за Wikidata ID, навіть поза першими 20.")
    parser.add_argument("--refresh", action="store_true", help="Обійти 7-денну перевірку кешу місць.")
    parser.add_argument("--overpass-primary", default=os.environ.get("PRIAMUI_OVERPASS_PRIMARY", DEFAULT_ENDPOINTS[0]),
                        help="HTTPS-адреса основного Overpass /interpreter.")
    parser.add_argument("--overpass-fallback", default=os.environ.get("PRIAMUI_OVERPASS_FALLBACK", DEFAULT_ENDPOINTS[1]),
                        help="HTTPS-адреса резервного Overpass /interpreter.")
    args = parser.parse_args()
    if args.probe and (args.trip_id is not None or args.refresh):
        parser.error("--probe працює без --trip-id та --refresh.")
    if args.apply and args.trip_id is None:
        parser.error("Для запису потрібен --trip-id.")
    if args.trip_id is not None and not 1 <= args.trip_id <= 2_147_483_647:
        parser.error("Некоректний ID подорожі.")
    if not 1 <= args.candidates <= MAX_CANDIDATES:
        parser.error(f"Ліміт кандидатів має бути від 1 до {MAX_CANDIDATES}.")
    if args.inspect_qid and not qid(args.inspect_qid):
        parser.error("Некоректний Wikidata ID.")
    if args.source == "geoapify" and not 100 <= args.radius <= 20_000:
        parser.error("Радіус Geoapify має бути від 100 до 20000 м.")
    dsn = os.environ.get("PRIAMUI_PLACES_DSN")
    if args.trip_id is not None and not dsn:
        parser.error("Для --trip-id задайте PRIAMUI_PLACES_DSN.")
    contact = PROJECT_URL if args.probe else os.environ.get("PRIAMUI_API_CONTACT", "")
    api_key = os.environ.get("GEOAPIFY_API_KEY") if args.source == "geoapify" else None
    now = datetime.now(timezone.utc)

    try:
        with requests.Session() as session:
            http = TourismHTTP(contact, session=session)
            endpoints = (endpoint_pair(args.overpass_primary, args.overpass_fallback)
                         if args.source == "overpass" else DEFAULT_ENDPOINTS)
            if args.probe:
                if args.source == "geoapify":
                    count = probe_geoapify(http, PARIS["latitude"], PARIS["longitude"],
                                           PARIS["country_code"], args.radius, api_key)
                    print(f"Geoapify доступна. Мінімальна вибірка: {count}. Оцінка кредитів: {count}.")
                else:
                    try:
                        count = probe_overpass(http, PARIS["latitude"], PARIS["longitude"], endpoints)
                    finally:
                        print_overpass_attempts(http)
                    print(f"Overpass доступний. Мінімальна вибірка: {count}. HTTP-запитів: {http.request_count}.")
                return
            cache = []
            if args.trip_id is None:
                city = PARIS
            else:
                repository = PlaceRepository(lambda: psycopg.connect(dsn, connect_timeout=10))
                city = repository.trip_city(args.trip_id)
                if city is None:
                    parser.error("Подорож не знайдена у вказаній БД.")
                cache = repository.load(city["id"])
            if not valid_coordinates(city["latitude"], city["longitude"]):
                parser.error("Для міста немає коректних координат.")

            print(f"Місто: {city['name']}")
            report = collect_places(http, city["latitude"], city["longitude"], cache,
                                    refresh=args.refresh, now=now, endpoints=endpoints, source=args.source,
                                    country=city["country_code"], radius=args.radius, api_key=api_key,
                                    candidate_limit=args.candidates, interests=city.get("interests", ()))
            print_overpass_attempts(http)
            print_report(report, args.source, args.inspect_qid)
            if args.apply and report.places:
                changed = [place for place in report.places
                           if place.updated_at == now or place.popularity_updated_at == now]
                if changed:
                    saved, skipped = repository.save(city["id"], changed)
                    print(f"Збережено місць: {saved}. Конфлікти з іншим містом: {skipped}.")
                else:
                    print("Збережений кеш актуальний або джерела недоступні. Змін немає.")
    except (ValueError, SourceError) as error:
        parser.exit(1, f"{error}\n")
    except psycopg.Error as error:
        parser.exit(1, f"Помилка PostgreSQL ({type(error).__name__}, SQLSTATE {error.sqlstate or '—'}).\n")

    if report.errors:
        parser.exit(2 if report.places else 1, "Діагностика виявила помилки джерел.\n")


if __name__ == "__main__":
    main()
