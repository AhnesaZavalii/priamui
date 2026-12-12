"""Діагностика й імпорт залізничних та автобусних поїздок Omio."""

import argparse
from dataclasses import replace
from datetime import date
import os
from pathlib import Path

import psycopg
import requests

from repositories.transport_repository import TransportRepository
from services.airport_service import City
from services.flight_service import DIRECTIONS
from services.omio_service import (
    DEFAULT_ADULT_AGE, PROVIDER_LIMIT, GroundTrip, OmioClient, OmioPlaces, OmioService,
)


PLACE_CACHE = Path(__file__).resolve().parents[1] / ".omio-cache" / "places.sqlite3"
DEMO = GroundTrip(
    City("Варшава", "Польща", "PL", 52.22977, 21.01178, international_name="Warsaw"),
    City("Париж", "Франція", "FR", 48.85341, 2.3488, international_name="Paris"),
    date(2026, 12, 20), date(2026, 12, 25), 2, need_train=True, need_bus=True,
)
DIRECTION_NAMES = {"outbound": "Туди", "return": "Назад"}
MODE_NAMES = {"train": "Потяг", "bus": "Автобус"}
PRICE_BASIS = {"unknown": "основа ціни невідома", "per_passenger": "за одного пасажира", "group": "за групу"}
BOOLEAN = {True: "так", False: "ні", None: "немає даних"}


def print_report(trip, result, client):
    credits = f"{client.credits} підтверджено"
    if client.unreported_credits:
        credits += f", для {client.unreported_credits} запитів немає підтвердження"
    print(f"Запитів: {client.requests}. Кредитів: {credits}. Стан: {result.status}.")
    if result.fetched_at:
        print(f"Час вибірки: {result.fetched_at.isoformat(timespec='seconds')}.")
    matches = result.places or (None, None)
    for city, place in zip((trip.origin, trip.destination), matches):
        info = f"{place.name} · Omio ID {place.id}" if place else "немає перевіреного збігу"
        print(f"{city.name}: {info}.")
    if trip.has_pets:
        print("Умови перевезення тварин уточнюйте в перевізника.")
    if result.status != "оновлено":
        print("Доступність, ціни й посилання пошукової сесії потрібно перевірити перед купівлею.")
    for direction in DIRECTIONS:
        received = result.received.get(direction)
        if received is not None:
            print(f"{DIRECTION_NAMES[direction]} · отримано {received} · "
                  f"пропущено через неповні дані {result.rejected.get(direction, 0)}")
        for mode in trip.modes:
            offers = [offer for offer in result.offers[direction] if offer.mode == mode]
            print(f"{DIRECTION_NAMES[direction]} · {MODE_NAMES[mode]} · відібрано {len(offers)}")
            for index, offer in enumerate(offers, 1):
                price = "ціна невідома" if offer.price is None else (
                    f"{offer.price:.2f} {offer.currency} ({PRICE_BASIS.get(offer.price_basis, PRICE_BASIS['unknown'])})"
                )
                print(f"  {index:02}. {offer.operator or 'перевізника не вказано'} · {price} · "
                      f"{offer.duration} хв · пересадок {offer.stops}")
                status = offer.details.get("status") or "немає даних"
                bookable = BOOLEAN[offer.details.get("bookable")]
                tickets = offer.tickets_left if offer.tickets_left is not None else "невідомо"
                print(f"      Стан у відповіді API: {status}. Бронювання: {bookable}. "
                      f"Залишок місць: {tickets}. Тварини: {BOOLEAN[offer.pet_friendly]}.")
                print(f"      Клас: {offer.travel_class or 'немає даних'}. "
                      f"Окремі квитки: {BOOLEAN[offer.details.get('split_ticket')]}. "
                      f"Гарантія пересадки: {BOOLEAN[offer.details.get('connection_guarantee')]}.")
                for leg in offer.segments:
                    print(f"      {MODE_NAMES[leg.mode]} {leg.service_number or ''} · "
                          f"{leg.origin.name or 'станцію не вказано'} "
                          f"{leg.departure.isoformat(sep=' ', timespec='minutes')} → "
                          f"{leg.destination.name or 'станцію не вказано'} "
                          f"{leg.arrival.isoformat(sep=' ', timespec='minutes')} · {leg.duration} хв")
                if offer.search_url:
                    print(f"      Результати пошуку Omio: {offer.search_url}")
                if offer.booking_url:
                    print(f"      Посилання бронювання Omio: {offer.booking_url}")
    for error in result.errors:
        print(f"Omio: {error}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--dry-run", action="store_true", help="Пошук без запису в PostgreSQL.")
    modes.add_argument("--apply", action="store_true", help="Записати свіжі пропозиції для подорожі.")
    parser.add_argument("--trip-id", type=int, help="ID подорожі в явно вказаній PostgreSQL.")
    parser.add_argument("--refresh", action="store_true", help="Оминути кеш цін.")
    parser.add_argument("--adult-age", type=int, default=DEFAULT_ADULT_AGE,
                        help=f"Типовий вік дорослого, за замовчуванням {DEFAULT_ADULT_AGE} років.")
    parser.add_argument("--limit", type=int, default=PROVIDER_LIMIT, help="Ліміт API на напрямок (1–300).")
    parser.add_argument("--start-date", type=date.fromisoformat)
    parser.add_argument("--end-date", type=date.fromisoformat)
    args = parser.parse_args()
    if args.trip_id is not None and not 1 <= args.trip_id <= 2_147_483_647:
        parser.error("Некоректний ID подорожі.")
    if args.apply and args.trip_id is None:
        parser.error("Для --apply потрібен --trip-id.")
    if args.trip_id is not None and (args.start_date or args.end_date):
        parser.error("Для --trip-id дати беруться зі збереженої подорожі.")
    trip = replace(DEMO, start_date=args.start_date or DEMO.start_date, end_date=args.end_date or DEMO.end_date)
    repository = None
    try:
        if args.trip_id is not None:
            dsn = os.environ.get("PRIAMUI_TRANSPORT_DSN")
            if not dsn:
                parser.error("Для --trip-id задайте PRIAMUI_TRANSPORT_DSN.")
            repository = TransportRepository(lambda: psycopg.connect(dsn, connect_timeout=5))
            trip = repository.ground_trip(args.trip_id)
            if trip is None:
                parser.error("Подорож не знайдено у вказаній БД.")
        if not trip.modes:
            print("Автобус або потяг для цієї подорожі не потрібен. Запитів: 0. Кредитів: 0.")
            if args.apply:
                print("Записано пропозицій: 0. Сегментів: 0.")
            return
        if not trip.origin or not trip.destination:
            parser.error("Вкажіть міста відправлення та призначення.")
        ages = trip.passengers(args.adult_age)
        print(f"{trip.origin.name} → {trip.destination.name} · {trip.start_date} — {trip.end_date} · {trip.currency}.")
        print(f"Види транспорту: {', '.join(trip.modes)}. Вік пасажирів: {', '.join(map(str, ages))}. "
              f"Для дорослих підставлено {args.adult_age} років.")
        if trip.budget is not None:
            print(f"Бюджет усієї подорожі: {trip.budget:.2f} {trip.currency}.")
        with requests.Session() as session:
            client = OmioClient(os.environ.get("APISH_API_KEY"), session=session)
            places = OmioPlaces(client, cache_path=PLACE_CACHE)
            saved = repository.load_ground(args.trip_id, trip, args.adult_age, args.limit) if repository else None
            result = OmioService(client, places).search(trip, adult_age=args.adult_age, limit=args.limit,
                                                        refresh=args.refresh, saved=saved)
            print_report(trip, result, client)
        if args.apply:
            offers, segments = repository.save_ground(args.trip_id, trip, result, args.adult_age, args.limit)
            print(f"Записано пропозицій: {offers}. Сегментів: {segments}.")
        if result.errors:
            parser.exit(2 if any(result.offers.values()) else 1)
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    except psycopg.Error as error:
        parser.exit(1, f"Помилка PostgreSQL ({type(error).__name__}, SQLSTATE {error.sqlstate or '—'}).\n")


if __name__ == "__main__":
    main()
