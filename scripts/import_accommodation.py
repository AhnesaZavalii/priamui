"""Діагностика та імпорт пропозицій житла з Google Hotels через SerpApi."""

import argparse
from datetime import date
from decimal import Decimal, InvalidOperation
import os

import psycopg
import requests

from repositories.accommodation_repository import AccommodationRepository
from services.accommodation_service import (
    CURRENCIES, DEFAULT_LIMIT, ENGINE, MAX_DETAILS, MAX_LIMIT, MAX_PAGES, AccommodationService, Stay,
)
from services.serpapi_service import SerpApiClient, SerpApiError


DEMO = Stay("Париж", "Франція", date(2026, 12, 20), date(2026, 12, 25), 2,
            latitude=48.85341, longitude=2.3488)


def demo_stay(args, parser):
    data = vars(args)
    values = {name: data[name] for name in (
        "city", "country", "check_in", "check_out", "adults", "children_ages",
        "currency", "rooms_count", "budget", "latitude", "longitude", "has_pets",
    ) if data[name] is not None}
    if args.trip_id is not None and values:
        parser.error("Для --trip-id параметри беруться зі збереженої подорожі.")
    if args.trip_id is not None:
        return None
    if ("latitude" in values) != ("longitude" in values):
        parser.error("Вкажіть обидві координати центру міста.")
    if "city" in values or "country" in values:
        values.setdefault("latitude", None)
        values.setdefault("longitude", None)
    if "latitude" in values and values["latitude"] is not None:
        if not (-90 <= values["latitude"] <= 90 and -180 <= values["longitude"] <= 180):
            parser.error("Некоректні координати центру міста.")
    if "budget" in values and (not values["budget"].is_finite() or values["budget"] <= 0):
        parser.error("Бюджет має бути більшим за нуль.")
    return Stay(**{**vars(DEMO), **values})


def ages_argument(value):
    try:
        return tuple(int(age) for age in value.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("Введіть вік кожної дитини через кому.") from None


def budget_argument(value):
    try:
        return Decimal(value)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("Введіть бюджет числом, наприклад 3000.00.") from None


def price_text(price, currency):
    if price is None:
        return "невідома"
    basis = {"after_tax": "із податками й зборами", "before_tax": "до податків і зборів",
             "unspecified": "податки й збори не уточнено"}
    return f"{price.value:.2f} {currency} ({basis[price.basis]})"


def print_report(stay, result, request_count):
    status = {True: "підтверджено", False: "не дозволено", None: "немає даних"}
    raw_count = result.received if result.received is not None else "немає даних у кеші"
    print(f"Отримано від SerpApi: {raw_count}. Відібрано: {len(result.offers)}.")
    print(f"HTTP-запитів: {request_count}. Стан: {result.cache}.")
    if result.fetched_at:
        print(f"Час пошуку: {result.fetched_at.isoformat(timespec='seconds')}.")
    if stay.rooms_count and result.fetched_at:
        print(f"Запитано кімнат локально: {stay.rooms_count}. Підтвердьте наявність цієї кількості кімнат "
              "і остаточну ціну для всієї групи у постачальника.")
    for index, offer in enumerate(result.offers, 1):
        rating = offer.rating if offer.rating is not None else "немає даних"
        reviews = offer.reviews_count if offer.reviews_count is not None else "немає даних"
        print(f"{index:02}. {offer.name} · рейтинг {rating} · відгуків {reviews}")
        print(f"    За ніч: {price_text(offer.nightly, offer.currency)}. "
              f"За період: {price_text(offer.total, offer.currency)}.")
        print(f"    Тварини: {status[offer.pet_friendly]}. Діти: {status[offer.child_friendly]}. "
              f"Фото: {'є' if offer.image_url else 'немає'}. "
              f"Сайт: {'є' if offer.website_url else 'немає'}. "
              f"Сторінка об’єкта: {'є' if offer.property_url else 'немає'}. "
              f"Бронювання: {'є' if offer.booking_url else 'немає'}.")
    for message in result.errors:
        print(f"SerpApi: {message}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--probe", action="store_true", help="Один запит Google Hotels без підключення до БД.")
    mode.add_argument("--dry-run", action="store_true", help="Діагностика без запису в БД.")
    mode.add_argument("--apply", action="store_true", help="Зберегти свіжі результати для вибраної подорожі.")
    parser.add_argument("--trip-id", type=int, help="ID подорожі у явно вказаній PostgreSQL.")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help=f"Максимум пропозицій (1–{MAX_LIMIT}).")
    parser.add_argument("--pages", type=int, default=1, help=f"Ліміт сторінок (1–{MAX_PAGES}).")
    parser.add_argument("--details", type=int, default=0, help=f"Ліміт запитів деталей (0–{MAX_DETAILS}).")
    parser.add_argument("--refresh", action="store_true", help="Оновити пошук, оминаючи локальний кеш.")
    parser.add_argument("--city")
    parser.add_argument("--country")
    parser.add_argument("--check-in", type=date.fromisoformat)
    parser.add_argument("--check-out", type=date.fromisoformat)
    parser.add_argument("--adults", type=int)
    parser.add_argument("--children-ages", type=ages_argument)
    parser.add_argument("--currency", choices=CURRENCIES)
    parser.add_argument("--rooms", dest="rooms_count", type=int)
    parser.add_argument("--has-pets", action="store_true", default=None)
    parser.add_argument("--budget", type=budget_argument)
    parser.add_argument("--latitude", type=float)
    parser.add_argument("--longitude", type=float)
    args = parser.parse_args()
    if args.trip_id is not None and not 1 <= args.trip_id <= 2_147_483_647:
        parser.error("Некоректний ID подорожі.")
    if args.apply and args.trip_id is None:
        parser.error("Для --apply потрібен --trip-id.")
    if args.probe and (args.trip_id is not None or args.pages != 1 or args.details or args.refresh):
        parser.error("--probe працює без PostgreSQL, із лімітом в один запит.")
    if not (1 <= args.limit <= MAX_LIMIT and 1 <= args.pages <= MAX_PAGES and 0 <= args.details <= MAX_DETAILS):
        parser.error("Некоректний ліміт пропозицій, сторінок або деталей.")
    stay = demo_stay(args, parser)
    repository = None
    try:
        if args.trip_id is not None:
            dsn = os.environ.get("PRIAMUI_ACCOMMODATION_DSN")
            if not dsn:
                parser.error("Для --trip-id задайте PRIAMUI_ACCOMMODATION_DSN.")
            repository = AccommodationRepository(lambda: psycopg.connect(dsn, connect_timeout=5))
            stay = repository.trip(args.trip_id)
            if stay is None:
                parser.error("Подорож не знайдено у вказаній базі.")
        parameters = stay.parameters()
        print(f"Місто: {stay.city}, {stay.country}. Дати: {stay.check_in} — {stay.check_out}. "
              f"Дорослі: {stay.adults}. Діти: {', '.join(map(str, stay.children_ages)) or 'немає'}. "
              f"Валюта: {stay.currency}. Тварини: {'так' if stay.has_pets else 'ні'}.")
        if stay.budget is not None:
            print(f"Верхня межа витрат на всю подорож: {stay.budget} {stay.currency}.")
        if parameters is None:
            print("Пошук житла не потрібен. HTTP-запитів: 0.")
            if args.apply:
                print("Записано пропозицій: 0.")
            return
        if 0 in stay.children_ages:
            print("SerpApi отримує вік 1 для дітей молодше року.")
        print(f"Локалізація запиту: hl={parameters['hl']}, gl={parameters['gl']}.")
        saved = repository.load(args.trip_id, stay) if repository else None
        with requests.Session() as session:
            client = SerpApiClient(os.environ.get("SERPAPI_API_KEY"), session=session)
            service = AccommodationService(client)
            result = service.search(stay, limit=1 if args.probe else args.limit, pages=args.pages,
                                    details=args.details, refresh=args.refresh, saved=saved)
            print_report(stay, result, client.request_count)
        if args.apply:
            written = 0
            if result.cache == "оновлено" and not result.errors:
                written = repository.save(args.trip_id, stay, result.offers, result.fetched_at)
            print(f"Записано пропозицій: {written}.")
        if result.errors:
            parser.exit(2 if result.offers else 1)
    except (ValueError, SerpApiError) as error:
        parser.exit(1, f"{error}\n")
    except psycopg.Error as error:
        parser.exit(1, f"Помилка PostgreSQL ({type(error).__name__}, SQLSTATE {error.sqlstate or '—'}).\n")


if __name__ == "__main__":
    main()
