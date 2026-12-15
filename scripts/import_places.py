"""Діагностика та імпорт туристичних місць для одного міста."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import os
from pathlib import Path

import psycopg
import requests

from repositories.place_repository import PlaceRepository
from services.geoapify_service import DEFAULT_RADIUS, NEARBY_RADIUS, probe_geoapify
from services.place_quality import TYPES, assess
from services.overpass_service import DEFAULT_ENDPOINTS, endpoint_pair, probe_overpass, qid, valid_coordinates
from services.place_service import DEFAULT_CANDIDATES, MAX_CANDIDATES, collect_places, has_photo
from services.tourism_http import PROJECT_URL, REQUEST_LIMIT, WIKIDATA_REQUEST_LIMIT, SourceError, TourismHTTP
from services.wikidata_discovery_service import GROUPS, DiscoveryCache


DEFAULT_WIKIDATA_CACHE = Path(__file__).resolve().parents[1] / ".wikidata-cache"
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
    quality = assess(place, report.now)
    print(f"    Tier {quality.tier or '—'} · {quality.reason} · {TYPES[quality.kind][0]} · {quality.score:.2f} "
          f"· упевненість {quality.confidence}")
    print("    " + ", ".join(f"{key} {value}" for key, value in quality.parts.items()))
    actual_city = place.tourism_metadata.get("city")
    if place.distance_m is not None:
        print(f"    Поза містом · {place.distance_m / 1000:.1f} км по прямій · населений пункт: {actual_city or '—'}")
    elif actual_city and place.discovery_source == "wikidata":
        print(f"    Населений пункт: {actual_city}")
    print(f"    Фото: {photo} | Pageviews: {views}{measured} · {status}")


def print_wikidata_report(report, quality):
    result = report.wikidata
    labels = {group.name: group.label for group in GROUPS}
    print("Wikidata Query Service:")
    print(f"  Запитів WDQS: {result.queries}. Груп із кешу: {len(result.cached_groups)}. "
          f"Груп зі старого кешу після збою: {len(result.stale_groups)}. Груп без даних: {len(result.failed_groups)}.")
    for name, count in result.group_counts.items():
        print(f"  Група {name} ({labels[name]}): кандидатів {count}.")
    print(f"  Унікальних кандидатів: {report.counts['wikidata_candidates']}. "
          f"Нових місць у вибірці: {report.wikidata_new}. Збігів з наявними: {report.wikidata_matched}. "
          f"Відхилено: {len(report.rejected)}.")
    for reason, count in Counter(item[2] for item in report.rejected).most_common():
        print(f"  Відхилено {count}: {reason}.")
    for name, identifier, reason in report.rejected[:15]:
        print(f"    {name} · {identifier or '—'} · {reason}")
    outside = [p for p in report.places if p.distance_m is not None and p.discovery_source == "wikidata"]
    print(f"  Місць Wikidata за межами міста: {len(outside)}.")
    parks = [(p, q) for p, q in zip(report.places, quality) if q.kind in ("amusement", "small_amusement", "water_park")]
    print(f"Усі знайдені парки розваг незалежно від позиції ({len(parks)}):")
    for place, item in parks:
        print(f"  {place.name} · {place.wikidata_id or '—'} · {TYPES[item.kind][0]} · Tier {item.tier or '—'} "
              f"· {item.score:.2f} · {item.reason}")


def print_report(report, source, inspect_qid=None):
    source_label = "Geoapify" if source == "geoapify" else "Overpass"
    if report.wikidata is not None and not report.requests_by_service.get(source_label):
        source_label = "WDQS"
    print(f"Джерело пошуку: {source_label}.")
    if source_label in report.errors and not report.places:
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
    for service in ("Geoapify", "WDQS", "Overpass", "Wikidata", "Wikimedia Commons", "Pageviews"):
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
    quality = [assess(p, report.now) for p in report.places]
    levels = Counter(item.tier for item in quality)
    print(f"Нових у вибірці: {report.counts['new']}. До оновлення: {report.counts['updated']}. "
          f"Без підтвердженого міста: {report.counts['unverified_city']}.")
    print(f"Tier 1: {levels[1]}. Tier 2: {levels[2]}. Tier 3: {levels[3]}. "
          f"Без рівня: {levels[None]}. За межами міста: {sum(p.distance_m is not None for p in report.places)}.")
    print(f"Тематичних парків рівня 1–2: {sum(q.kind == 'amusement' and q.tier in (1, 2) for q in quality)}. "
          f"З Pageviews за будь-який період: {sum(p.popularity_views is not None for p in report.places)}. "
          f"З описом: {sum(bool(p.description) for p in report.places)}.")
    for reason, count in Counter(q.reason for q in quality if not q.tier).most_common():
        print(f"Без рівня · {count} · {reason}")
    print(f"Метадані: мовні версії відомі для {sum('languages' in p.tourism_metadata for p in report.places)}, "
          f"sitelinks із WDQS для {sum('sitelinks' in p.tourism_metadata for p in report.places)}, "
          f"перевірені Pageviews {sum(p.pageviews_checked_at is not None for p in report.places)}.")
    if report.wikidata is not None:
        print_wikidata_report(report, quality)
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
    parser.add_argument("--nearby-radius", type=int, default=NEARBY_RADIUS,
                        help="Радіус цільового пошуку Geoapify у метрах, 0 вимикає пошук поблизу.")
    parser.add_argument("--enrich-only", action="store_true", help="Обробити наступний пакет із БД без Geoapify.")
    parser.add_argument("--wikidata-only", action="store_true",
                        help="Додати значущі місця з Wikidata Query Service без нового пошуку Geoapify. "
                             "З --refresh ігнорує кеш WDQS.")
    parser.add_argument("--wikidata-cache", default=str(DEFAULT_WIKIDATA_CACHE),
                        help="Папка файлового кешу відповідей WDQS.")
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
    if args.enrich_only and (not args.trip_id or args.refresh or args.probe or args.source != "geoapify"):
        parser.error("--enrich-only потребує --trip-id, без --refresh або --probe.")
    if args.wikidata_only and (not args.trip_id or args.enrich_only or args.probe or args.source != "geoapify"):
        parser.error("--wikidata-only потребує --trip-id, без --enrich-only, --probe або іншого джерела.")
    if args.nearby_radius and not 100 <= args.nearby_radius <= NEARBY_RADIUS:
        parser.error("Радіус пошуку поблизу — 0 або 100–50000 м.")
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
    contact = PROJECT_URL if args.probe else os.environ.get("PRIAMUI_API_CONTACT") or PROJECT_URL
    api_key = os.environ.get("GEOAPIFY_API_KEY") if args.source == "geoapify" else None
    now = datetime.now(timezone.utc)

    try:
        with requests.Session() as session:
            http = TourismHTTP(contact, session=session,
                               limit=WIKIDATA_REQUEST_LIMIT if args.wikidata_only else REQUEST_LIMIT)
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
            geo = args.source == "geoapify"
            search = args.radius, args.nearby_radius
            current = (geo and args.trip_id and not args.refresh and not args.wikidata_only
                       and repository.search_is_current(city["id"], *search, now))
            discover = geo and not current and not args.enrich_only and not args.wikidata_only
            localities = repository.localities(city["id"]) if (discover or args.wikidata_only) and args.trip_id else ()
            wikidata_cache = DiscoveryCache(args.wikidata_cache) if args.wikidata_only else None
            report = collect_places(http, city["latitude"], city["longitude"], cache,
                                    refresh=bool(discover or args.refresh and not args.wikidata_only), now=now, endpoints=endpoints, source=args.source,
                                    nearby_radius=args.nearby_radius, progressive=geo,
                                    city=city if args.trip_id and geo else None, localities=localities,
                                    wikidata=wikidata_cache, wikidata_refresh=bool(args.wikidata_only and args.refresh),
                                    enrich_only=bool(args.enrich_only or current or args.wikidata_only),
                                    country=city["country_code"], radius=args.radius, api_key=api_key,
                                    candidate_limit=args.candidates, interests=city.get("interests", ()), summaries=geo)
            print_overpass_attempts(http)
            print_report(report, args.source, args.inspect_qid)
            if args.apply and report.places:
                changed = report.changed()
                if changed:
                    saved, skipped = repository.save(city["id"], changed, now=now,
                                                     search=search if geo and report.searched else None)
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
