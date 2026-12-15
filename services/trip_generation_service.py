"""Обмежений локальний пул. Кожна спроба працює без Flask request context."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from threading import BoundedSemaphore

from repositories.itinerary_repository import ItineraryRepository
from services.itinerary_service import generate
from services.trip_sources import TripSources, restrict_offers, stay_dates


WORKERS = 2
POOL = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="priamui")
SLOTS = BoundedSemaphore(WORKERS)
STAGES = {
    "queue": "Очікуємо початку планування",
    "places": "Перевіряємо туристичні місця",
    "flights": "Шукаємо авіаквитки",
    "ground": "Перевіряємо наземний транспорт",
    "hotel": "Підбираємо житло на дати перебування",
    "schedule": "Узгоджуємо витрати й складаємо розклад",
    "done": "Планування завершено",
    "busy": "Обидва місця для планування зайняті. Спробуйте ще раз трохи пізніше.",
    "empty": "Поки немає місць або пропозицій для маршруту. Спробуйте повторити пошук.",
    "previous": "Оновлення було неповним. Показуємо попередній результат.",
    "interrupted": "Планування перервалося. Спробуйте ще раз.",
    "error": "Не вдалося завершити планування. Спробуйте ще раз.",
}


class Unpublished(Exception):
    pass


def enqueue(repository, job, config):
    if not SLOTS.acquire(blocking=False):
        repository.fail(job, "busy")
        return
    try:
        future = POOL.submit(run_job, repository, job, config)
    except RuntimeError:
        SLOTS.release()
        repository.fail(job, "interrupted")
        return
    future.add_done_callback(lambda _: SLOTS.release())


def run_job(repository, job, config):
    try:
        with repository.connect() as conn:
            # Сесійне блокування звільняється при закритті з’єднання, зокрема після збою.
            conn.autocommit = True
            if not repository.start(conn, job):
                return
            generate_trip(repository, conn, job, TripSources(repository.connect, config))
    except Unpublished as error:
        repository.fail(job, error.args[0])
    except Exception:
        # Технічні винятки можуть містити запит, адресу або ключ постачальника.
        repository.fail(job, "error")


def generate_trip(repository, conn, job, sources):
    snapshot = ItineraryRepository(repository.connect).load(job.trip_id)
    trip = snapshot["trip"]
    issues = []
    batches = []

    # Два одночасні запити одного міста перевіряють кеш послідовно.
    conn.execute("SELECT pg_advisory_lock(81757,%s)", (trip["city_id"],))
    try:
        issues.extend(sources.discover(trip))
    except Exception:
        issues.append("Не вдалося оновити туристичні місця. Використовуємо збережені дані.")
    finally:
        conn.execute("SELECT pg_advisory_unlock(81757,%s)", (trip["city_id"],))

    def search(stage, fetch, warning, *args):
        repository.stage(conn, job, stage)
        try:
            batch = fetch(job.trip_id, *args)
        except Exception:
            issues.append(warning)
            return
        if batch.result.errors:
            issues.append(warning)
        else:
            batches.append(batch)

    if "flight" in trip["modes"]:
        search("flights", sources.flights, "Не вдалося оновити авіаквитки.")
    if {"bus", "train"}.intersection(trip["modes"]):
        search("ground", sources.ground, "Не вдалося оновити пропозиції наземного транспорту.")
    original_stay = None
    if trip["need_accommodation"]:
        check_in, check_out = stay_dates(snapshot, batches)
        if check_in < check_out:
            original_stay = sources.hotels.trip(job.trip_id)
            stay = replace(original_stay, check_in=check_in, check_out=check_out)
            search("hotel", sources.accommodation, "Не вдалося оновити пропозиції житла.", stay)

    try:
        cover = sources.cover(trip)
    except Exception:
        cover = None
    repository.stage(conn, job, "schedule")
    with conn.transaction(), conn.cursor() as cursor:
        # Порядок блокувань збігається з імпортерами. Далі немає мережевих викликів.
        for namespace in (81754, 81753):
            cursor.execute("SELECT pg_advisory_xact_lock(%s,%s)", (namespace, job.trip_id))
        previous = repository.lock_plan(cursor, job)
        if not previous:
            raise Unpublished("interrupted")
        now = datetime.now(timezone.utc)
        fresh = [batch for batch in batches if batch.fresh(now)]
        if len(fresh) != len(batches):
            issues.append("Строк актуальності частини цін минув. Повторіть пошук.")
        for batch in fresh:
            batch.store(conn, job.trip_id, original_stay)
        current = ItineraryRepository.snapshot(cursor, job.trip_id)
        if current["trip"] != trip:
            raise Unpublished("interrupted")
        restrict_offers(current, fresh)
        plan = generate(current)
        if trip["modes"] and not plan.outbound:
            issues.append("Час перебування невідомий. Без сумісних квитків розклад не підтверджено.")
        nights = plan.arrival is None or plan.arrival.date() < plan.departure.date()
        if trip["need_accommodation"] and nights and not plan.hotel:
            issues.append("Сумісного житла на дати перебування не знайдено.")
        if not plan.visits:
            issues.append("Маршрут по днях поки відсутній.")
        if (previous["has_visits"] and not plan.visits
                or previous["result_status"] == "completed" and issues
                or previous["accommodation_id"] and not plan.hotel
                or previous["outbound_id"] and not plan.outbound):
            raise Unpublished("previous")
        if not (plan.visits or plan.hotel or plan.outbound or current["places"] or any(day.evening for day in plan.days)):
            raise Unpublished("empty")
        status = "partial" if issues else "completed"
        repository.publish(cursor, job, current, plan, status, issues + plan.warnings, cover)
