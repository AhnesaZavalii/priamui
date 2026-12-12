"""Діагностика та імпорт окремих перельотів Google Flights."""

import argparse
from dataclasses import replace
from datetime import date
import os
from pathlib import Path

import psycopg
import requests

from repositories.transport_repository import TransportRepository
from services.airport_service import AirportService, City
from services.flight_service import DIRECTIONS, FlightService, FlightTrip
from services.serpapi_service import SerpApiClient


DEMO = FlightTrip(
    City("Варшава", "Польща", "PL", 52.22977, 21.01178),
    City("Париж", "Франція", "FR", 48.85341, 2.3488),
    date(2026, 12, 20), date(2026, 12, 25), 2,
)
LABELS = {"outbound": "Туди", "return": "Назад"}


def print_report(trip, result, request_count):
    print(f"HTTP-запитів: {request_count}. Стан: {result.status}.")
    if result.status == "кеш":
        print("Перевірте поточну ціну й доступність перед купівлею.")
    if result.fetched_at:
        print(f"Час пошуку: {result.fetched_at.isoformat(timespec='seconds')}.")
    cities = (trip.origin, trip.destination)
    for city, airports in zip(cities, result.airports or ((), ())):
        labels = ", ".join(f"{airport.code} ({airport.name})" for airport in airports)
        print(f"Аеропорти міста {city.name}: {labels or 'немає перевірених даних'}.")
    if trip.start_date == trip.end_date:
        print("Для поїздки одним днем перевірено повернення того самого дня та запас від двох годин "
              "в одному аеропорту. Зіставте конкретні рейси перед купівлею.")
    if trip.has_pets:
        print("Правила перевезення тварин потрібно перевірити в кожної авіакомпанії.")
    basis = {"unknown": "основа ціни невідома", "per_passenger": "за одного пасажира", "group": "за групу"}
    for direction in DIRECTIONS:
        offers = result.offers[direction]
        received = result.received.get(direction, "немає даних у кеші")
        rejected = result.rejected.get(direction, "немає даних у кеші")
        print(f"{LABELS[direction]} · отримано {received} · пропущено {rejected} · відібрано {len(offers)}")
        for index, offer in enumerate(offers, 1):
            price = f"{offer.price:.2f} {offer.currency} ({basis.get(offer.price_basis, basis['unknown'])})"
            print(f"  {index:02}. {offer.operator or 'авіакомпанію не вказано'} · "
                  f"{offer.duration} хв · пересадок {offer.stops} · {price if offer.price is not None else 'ціна невідома'}")
            for leg in offer.segments:
                print(f"      {leg.flight_number or 'номер невідомий'} · {leg.origin.code} "
                      f"{leg.departure.isoformat(sep=' ', timespec='minutes')} → {leg.destination.code} "
                      f"{leg.arrival.isoformat(sep=' ', timespec='minutes')} · {leg.duration} хв"
                      f" · {leg.travel_class or 'клас невідомий'}")
            if offer.search_url:
                print(f"      Публічний пошук: {offer.search_url}")
    for message in result.errors:
        print(f"SerpApi: {message}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Пошук без запису в PostgreSQL.")
    mode.add_argument("--apply", action="store_true", help="Зберегти свіжі пропозиції для вибраної подорожі.")
    parser.add_argument("--trip-id", type=int, help="ID подорожі у явно вказаній PostgreSQL.")
    parser.add_argument("--refresh", action="store_true", help="Оновити ціни, зберігши кеш аеропортів.")
    parser.add_argument("--start-date", type=date.fromisoformat, help="Змінити дату вильоту для демонстрації.")
    parser.add_argument("--end-date", type=date.fromisoformat, help="Змінити дату повернення для демонстрації.")
    args = parser.parse_args()
    if args.trip_id is not None and not 1 <= args.trip_id <= 2_147_483_647:
        parser.error("Некоректний ID подорожі.")
    if args.apply and args.trip_id is None:
        parser.error("Для --apply потрібен --trip-id.")
    if args.trip_id is not None and (args.start_date is not None or args.end_date is not None):
        parser.error("Для --trip-id дати беруться зі збереженої подорожі.")
    repository = None
    trip = replace(DEMO, start_date=args.start_date or DEMO.start_date, end_date=args.end_date or DEMO.end_date)
    try:
        if args.trip_id is not None:
            dsn = os.environ.get("PRIAMUI_TRANSPORT_DSN")
            if not dsn:
                parser.error("Для --trip-id задайте PRIAMUI_TRANSPORT_DSN.")
            repository = TransportRepository(lambda: psycopg.connect(dsn, connect_timeout=5))
            trip = repository.trip(args.trip_id)
            if trip is None:
                parser.error("Подорож не знайдено у вказаній БД.")
        if not trip.need_flight:
            print("Переліт для подорожі не потрібен. HTTP-запитів: 0.")
            if args.apply:
                print("Записано пропозицій: 0. Сегментів: 0.")
            return
        if not trip.origin or not trip.destination:
            parser.error("Вкажіть місто відправлення та призначення.")
        passengers = trip.passengers()
        print(f"{trip.origin.name} → {trip.destination.name} · {trip.start_date} — {trip.end_date} · {trip.currency}.")
        print(f"Дорослі в подорожі: {trip.adults}. Вік дітей: {', '.join(map(str, trip.children_ages)) or 'дітей немає'}.")
        print(f"Параметри Google Flights: adults={passengers['adults']}, children={passengers['children']}, "
              f"infants_in_seat={passengers['infants_in_seat']}, infants_on_lap={passengers['infants_on_lap']}, "
              "type=2, travel_class=1, hl=en, gl=ua.")
        if trip.budget is not None:
            print(f"Бюджет усієї подорожі: {trip.budget:.2f} {trip.currency}.")
        with requests.Session() as session:
            client = SerpApiClient(os.environ.get("SERPAPI_API_KEY"), session=session)
            cache = Path(__file__).resolve().parents[1] / ".flight-cache" / "airports.json"
            airports = AirportService(client, cache_path=cache)
            result = FlightService(client, airports).search(
                trip, refresh=args.refresh, saved=repository.load_flights(args.trip_id, trip, airports.catalogue)
                if repository else None,
            )
            print_report(trip, result, client.request_count)
        if args.apply:
            offers, segments = repository.save_flights(args.trip_id, trip, result)
            print(f"Записано пропозицій: {offers}. Сегментів: {segments}.")
        if result.errors:
            parser.exit(2 if any(result.offers.values()) else 1)
    except (OSError, ValueError) as error:
        if isinstance(error, OSError):
            parser.exit(1, "Не вдалося прочитати локальний довідник аеропортів.\n")
        parser.exit(1, f"{error}\n")
    except psycopg.Error as error:
        parser.exit(1, f"Помилка PostgreSQL ({type(error).__name__}, SQLSTATE {error.sqlstate or '—'}).\n")


if __name__ == "__main__":
    main()
