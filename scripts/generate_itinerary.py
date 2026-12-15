"""Сформувати маршрут із даних PostgreSQL."""

import argparse
from decimal import Decimal, InvalidOperation
import os

import psycopg

from repositories.itinerary_repository import ItineraryRepository
from services.place_quality import TYPES, assess
from services.itinerary_service import generate


def amount(value):
    try:
        return Decimal(value)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("Вкажіть резерв числом.") from None


def scores_text(scores):
    return " · ".join(f"{label} {value:+.2f}" for label, value in scores.items())


def rating_text(rating):
    return f"{rating.total:.2f} · " + scores_text({
        "інтереси": rating.interests, "популярність": rating.popularity, "значущість": rating.significance,
        "категорія": rating.category, "відстань": rating.distance, "обмеження": rating.constraints,
    })


def print_report(trip, plan):
    ages = ", ".join(map(str, trip["child_ages"])) or "немає"
    print(f"Подорож №{trip['id']} · {trip['departure_city'] or '—'} → {trip['city']} · {trip['start_date']} — {trip['end_date']}")
    print(f"Дорослі: {trip['adults']}. Вік дітей: {ages}. Тварини: {'так' if trip['has_pets'] else 'ні'}.")
    print(f"Бюджет групи: {trip['budget']:.2f} {trip['currency']}. "
          f"Транспорт: {', '.join(trip['modes']) or 'не потрібен'}. Кімнат: {trip['rooms_count'] or '—'}.")
    print("Інтереси: " + (", ".join(trip.get("category_names") or map(str, trip["category_ids"])) or "не вибрано") + ".")
    pace = plan.pace
    print(f"Темп: {pace.option.label}. Орієнтир {pace.minimum}–{pace.maximum} відвідувань за повний день, "
          f"до {pace.effort} хв відвідувань і переміщень. Короткі перерви {pace.pause} хв, обід {pace.lunch} хв.")
    if pace.youngest is not None:
        print(f"Межа основних активностей: {pace.closing_hour:02d}:00. Адаптовано до наймолодшої дитини "
              f"(вік {pace.youngest}), з урахуванням темпу ходьби й сімейних перерв.")
    else:
        if pace.closing_hour == 24:
            print("Доросла компанія обрала інтерес «Нічне життя». Межа активностей до півночі.")
        else:
            print(f"Межа основних активностей для дорослих: {pace.closing_hour:02d}:00.")
    if any(offer and offer["pet_status"] == "conditional" for offer in (plan.outbound, plan.returning)):
        print("Умовна пара для оцінки маршруту. Перевезення тварини потребує підтвердження.")
    for label, offer in (("Туди", plan.outbound), ("Назад", plan.returning)):
        if offer:
            choice = ("вибір користувача" if offer["is_selected"] else "умовний варіант"
                      if offer["pet_status"] == "conditional" else "рекомендація")
            print(f"{label}: №{offer['id']} · {offer['transport_type']} · {offer['operator'] or '—'} · {choice} · "
                  f"{offer['departure_local'].isoformat(timespec='minutes')} → {offer['arrival_local'].isoformat(timespec='minutes')} "
                  f"· {offer['duration_minutes']} хв · пересадок {offer['stops']}.")
            print(f"  Сумісні дати та напрямок. Оцінка витрат і зручності: {scores_text(offer['score_details'])}.")
    if plan.returning:
        margin = plan.returning["margin"]
        print(f"Запас перед відправленням: {margin.total} хв · дорога ≈{margin.transfer} хв · "
              f"термінал {margin.terminal} хв · багаж {margin.baggage} хв · "
              f"сімейний запас {margin.family} хв · виселення {margin.checkout} хв.")
    if plan.arrival:
        print(f"Фактичне перебування: {plan.arrival.isoformat(timespec='minutes')} — {plan.departure.isoformat(timespec='minutes')}.")
    if plan.city_start and plan.arrival:
        print(f"Вікно для маршруту за місцевим часом: {plan.city_start:%Y-%m-%d %H:%M} — {plan.city_end:%Y-%m-%d %H:%M}.")
    if plan.hotel:
        hotel = plan.hotel
        choice = "вибір користувача" if hotel["is_selected"] else "рекомендація"
        print(f"Житло: №{hotel['id']} · {hotel['name']} · {hotel['check_in']} — {hotel['check_out']} · {choice}.")
        print(f"  Дати збігаються з перебуванням. Оцінка: {scores_text(hotel['score_details'])}.")
    for direction, alternatives in plan.transport_alternatives.items():
        chosen = plan.outbound if direction == "outbound" else plan.returning
        alternatives = [offer for offer in alternatives if not chosen or offer["id"] != chosen["id"]]
        for conditional in (False, True):
            options = []
            for offer in alternatives:
                if (offer["pet_status"] == "conditional") != conditional:
                    continue
                cost = offer["cost"]
                price = f"{cost.value:.2f} {cost.currency}, {cost.state}" if cost.value is not None else "ціна невідома"
                options.append(f"№{offer['id']} ({offer['transport_type']}, {offer['departure_local']:%H:%M}, {price})")
            if options:
                label = "туди" if direction == "outbound" else "назад"
                group = "Умовні альтернативи для тварини" if conditional else "Інші пропозиції"
                print(f"{group} {label}, сумісність пари перевіряйте окремо: {', '.join(options)}.")
    if plan.hotel_alternatives:
        print("Інше житло: " + ", ".join(item["name"] for item in plan.hotel_alternatives) + ".")
    print("Витрати")
    for cost in plan.costs:
        money = f"{cost.value:.2f} {cost.currency or '(валюта невідома)'}" if cost.value is not None else "сума невідома"
        print(f"  {cost.label} · {money} · {cost.state}" + (f" · {cost.note}" if cost.note else ""))
    print("Суми у валюті подорожі · " + " · ".join(f"{state} {value:.2f}" for state, value in plan.totals.items()))
    print(f"Бюджет мінус враховані суми: {plan.remaining:.2f} {trip['currency']}. "
          f"Неврахованих витрат: {len(plan.unresolved)}.")
    if plan.leaders:
        print("Кандидати за базовим рейтингом, до перевірки конкретного часу дня")
        for item in plan.leaders:
            print(f"  {item.place['name']} · Tier {item.quality.tier} · {TYPES[item.kind][0]} · {rating_text(item.rating)}")
    for reason, count in sorted(plan.exclusions.items()):
        print(f"Відсіяно {count} місць · {reason}.")
    for summary in plan.days:
        day = summary.day
        closing = "00:00 наступного дня" if day.closing.date() > day.date else f"{day.closing:%H:%M}"
        window = f"{day.opening:%H:%M}–{closing}"
        print(f"День {day.number} · {day.date} · основне вікно {window} · "
              f"розклад {summary.scheduled_minutes} хв, відвідування й переходи {summary.active_minutes} хв.")
        if summary.anchor:
            print(f"  Центр дня: {summary.anchor}.")
        if day.lunch:
            start, end = day.lunch
            print(f"  Обідня перерва: {start:%H:%M}–{end:%H:%M} ({pace.lunch} хв).")
            if summary.meal_suggestion:
                print(f"  Заклад поруч для обіду: {summary.meal_suggestion}. Уточніть умови й ціни.")
        for visit in (visit for visit in plan.visits if visit.day == day.number):
            categories = ", ".join(visit.place["category_names"])
            print(f"  {visit.order}. {visit.start:%H:%M} · {visit.place['name']} ({TYPES[visit.kind][0]}, {categories}) "
                  f"· {visit.duration} хв · {visit.distance_km:.2f} км по прямій · переміщення ≈{visit.transfer_minutes} хв.")
            quality = assess(visit.place)
            print(f"     Tier {quality.tier} · {quality.reason} · {quality.score:.2f} · "
                  f"упевненість {quality.confidence} · {scores_text(quality.parts)}")
            print("     " + rating_text(visit.rating))
            print("     " + " ".join(visit.notes))
        print(f"  {summary.end_reason}")
        if summary.evening:
            slot = summary.evening
            place = slot.candidate.place
            print(f"  Необов’язково ввечері: {slot.start:%H:%M}–{slot.end:%H:%M} · {place['name']} "
                  f"({TYPES[slot.candidate.kind][0]}) · переміщення ≈{slot.movement} хв. Витрати не включено.")
            if not slot.hours_verified:
                print("    Уточніть години роботи.")
            if trip["has_pets"] and place.get("pet_friendly") is not True:
                print("    Уточніть доступ із твариною.")
            if trip["child_ages"] and place.get("child_friendly") is not True:
                print("    Придатність для дітей не підтверджено.")
    for message in plan.warnings:
        print(f"• {message}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--dry-run", action="store_true")
    modes.add_argument("--apply", action="store_true")
    parser.add_argument("--trip-id", type=int, required=True)
    parser.add_argument("--reserve", type=amount, default=Decimal(0), help="Плановий резерв у валюті подорожі.")
    args = parser.parse_args()
    dsn = os.environ.get("PRIAMUI_ITINERARY_DSN")
    if not dsn:
        parser.error("Задайте PRIAMUI_ITINERARY_DSN для потрібної PostgreSQL.")
    if not 1 <= args.trip_id <= 2_147_483_647:
        parser.error("Некоректний ID подорожі.")
    repository = ItineraryRepository(lambda: psycopg.connect(dsn, connect_timeout=5))
    try:
        snapshot = repository.load(args.trip_id)
        if snapshot is None:
            parser.error("Подорож не знайдено у вказаній БД.")
        plan = generate(snapshot, reserve=args.reserve)
        print_report(snapshot["trip"], plan)
        written = repository.save(snapshot, plan) if args.apply else 0
        print(f"Сформовано: {len(plan.visits)}. Записано: {written}.")
        if args.apply and not plan.visits:
            print("Попередній маршрут збережено.")
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    except psycopg.Error as error:
        parser.exit(1, f"Помилка PostgreSQL ({type(error).__name__}, SQLSTATE {error.sqlstate or '—'}).\n")


if __name__ == "__main__":
    main()
