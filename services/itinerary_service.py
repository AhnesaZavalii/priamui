"""Планування на основі знімка збережених даних."""

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import Decimal
from math import ceil

from services.flight_service import instant
from services.itinerary_schedule import Candidate, DailyPace, DaySummary, Visit, schedule
from services.price_estimates import daily_costs
from services.itinerary_selection import (
    Cost, accommodation_choice, budget_summary, departure_margin, hotel_cost, proximity, transport_choice, transport_cost,
)


@dataclass(frozen=True)
class Itinerary:
    trip_id: int
    outbound: dict | None
    returning: dict | None
    hotel: dict | None
    arrival: datetime | None
    departure: datetime | None
    city_start: datetime | None
    city_end: datetime | None
    visits: list[Visit]
    costs: list[Cost]
    totals: dict
    remaining: Decimal
    unresolved: list[Cost]
    transport_alternatives: dict
    hotel_alternatives: list
    warnings: list[str]
    pace: DailyPace
    days: list[DaySummary]
    leaders: list[Candidate]
    exclusions: dict


def shift_local(timestamp, minutes, city_zone=None):
    shifted = instant(timestamp) + timedelta(minutes=minutes)
    return shifted.astimezone(city_zone or timestamp.tzinfo).replace(tzinfo=None)


def generate(snapshot, *, reserve=Decimal(0), layout=None):
    trip = snapshot["trip"]
    if trip["budget"] <= 0 or trip["start_date"] > trip["end_date"] or trip["adults"] < 1:
        raise ValueError("Некоректні дати, бюджет або склад групи.")
    if not reserve.is_finite() or reserve < 0:
        raise ValueError("Плановий резерв має бути невід’ємною сумою.")
    warnings = []
    outbound, returning, transport_alternatives, joint_hotel = transport_choice(
        trip, snapshot["transport"], warnings, hotels=snapshot["hotels"], reserve=reserve,
    )
    arrival = departure = None
    calendar_end = datetime.combine(trip["end_date"], time.min) + timedelta(days=1)
    if outbound and returning:
        arrival, departure = outbound["arrival_local"], returning["departure_local"]
        nights = trip["need_accommodation"] and arrival.date() < departure.date()
        city_start = shift_local(arrival, outbound["buffer"] + (45 if nights else 0))
        city_end = shift_local(departure, -returning["buffer"], arrival.tzinfo)
        city_start = max(city_start, datetime.combine(trip["start_date"], time.min))
        city_end = min(city_end, calendar_end)
        if returning["arrival_local"].date() > trip["end_date"]:
            warnings.append(f"Повернення додому {returning['arrival_local'].date()}, після дати відправлення з міста.")
    elif trip["modes"]:
        city_start = city_end = None
    else:
        city_start = datetime.combine(trip["start_date"], time.min)
        city_end = calendar_end

    costs = []
    if trip["modes"]:
        costs.extend((transport_cost(outbound, "Транспорт туди", trip), transport_cost(returning, "Транспорт назад", trip)))
    check_in = arrival.date() if arrival else trip["start_date"] if city_start else None
    check_out = departure.date() if departure else trip["end_date"] if city_end else None
    hotel, hotel_alternatives = accommodation_choice(
        trip, snapshot["hotels"], check_in, check_out, warnings, selected=joint_hotel, reserve=reserve,
    )
    if trip["need_accommodation"] and (check_in is None or check_out is None or check_in < check_out):
        costs.append(hotel_cost(hotel))
    # Харчування й місцевий транспорт рахуємо за кількістю днів у місті та резервуємо до вибору платних місць.
    days = ((min(city_end.date(), trip["end_date"]) - max(city_start.date(), trip["start_date"])).days + 1
            if city_start and city_end else 0)
    daily = daily_costs(trip, days)
    available = trip["budget"] - reserve - sum(
        (item.value for item in (*costs, *daily) if item.value is not None and item.currency == trip["currency"]),
        Decimal(0),
    )
    def visit_deadline(place):
        # З віддаленого району до вокзалу або аеропорту потрібен довший запас.
        minutes = max(returning["buffer"], departure_margin(trip, returning, place).total)
        if hotel and (distance := proximity(place, hotel)) is not None:
            via_hotel = departure_margin(trip, returning, hotel).total + ceil(distance * 60 / 18)
            minutes = max(minutes, via_hotel)
        return shift_local(departure, -minutes, arrival.tzinfo)

    schedule_result = schedule(trip, snapshot["places"], city_start, city_end, hotel or trip, available,
                               deadline=visit_deadline if returning else None, layout=layout)
    visits = schedule_result.visits
    if not visits:
        warnings.append("За наявними даними не сформовано жодного відвідування основного маршруту.")
    if any("Уточніть години роботи." in visit.notes for visit in visits):
        warnings.append("Години роботи частини місць потребують перевірки.")
    if visits:
        warnings.append("У святкові дні графік може змінитися. Перевірте години роботи перед візитом.")
    if visits and trip["has_pets"]:
        warnings.append("Доступ із твариною перевіряйте для кожного відвідування окремо.")
    costs.extend(visit.cost for visit in visits)
    costs.extend(daily)
    costs.append(Cost("Інші витрати (сувеніри, екскурсії, непередбачене)", "невідомо"))
    totals, remaining, unresolved = budget_summary(trip, costs, reserve, warnings)
    return Itinerary(trip["id"], outbound, returning, hotel, arrival, departure, city_start, city_end,
                     visits, costs, totals, remaining, unresolved, transport_alternatives, hotel_alternatives, warnings,
                     schedule_result.pace, schedule_result.days, schedule_result.leaders, schedule_result.exclusions)
