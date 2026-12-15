from datetime import date, timedelta
from functools import wraps
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from flask_wtf.csrf import generate_csrf
from wtforms import SelectChoice

from forms import CURRENCIES, MAX_TRAVELERS, MAX_TRIP_DAYS, TRANSPORT_TYPES, LogoutForm, TripForm
from repositories.location_repository import (
    MAX_DATABASE_ID, MAX_QUERY_LENGTH, city_belongs_to_country, search_cities, search_countries,
)
from repositories import trip_repository
from repositories.itinerary_repository import ItineraryRepository
from repositories.generation_repository import GenerationRepository
from repositories.trip_repository import delete_trip, get_trip, list_categories
from services.itinerary_edit import EditError, apply_edit, layout_from_rows, suggestions
from services.place_quality import TYPES
from services.result_page import build_page
from services.trip_cards import build_cards
from services.trip_generation_service import STAGES, enqueue
from trip_models import DEFAULT_TRAVEL_PACE, TRAVEL_PACES
from services.wikidata_service import COMMONS_THUMB_HOSTS, https_image_url


trips = Blueprint("trips", __name__, url_prefix="/trips")


def generation_repository():
    return GenerationRepository(trip_repository.get_connection)


def submit_job(repository, job):
    if job:
        keys = ("GEOAPIFY_API_KEY", "SERPAPI_API_KEY", "APISH_API_KEY", "PRIAMUI_API_CONTACT",
                "PRIAMUI_WIKIDATA_DISCOVERY")
        enqueue(repository, job, {key: current_app.config.get(key) for key in keys})


@trips.after_request
def private_response(response):
    response.cache_control.no_store = True
    return response


def verified_user_required(view):
    @login_required
    @wraps(view)
    def protected_view(*args, **kwargs):
        if not current_user.is_verified:
            return redirect(url_for("auth.verification_required"))
        return view(*args, **kwargs)

    return protected_view


def search_query():
    query = request.args.get("q", "").strip()
    if len(query) > MAX_QUERY_LENGTH or "\x00" in query:
        abort(400)
    return query


@trips.get("/locations/countries")
@verified_user_required
def countries():
    return {"results": search_countries(search_query())}


@trips.get("/locations/cities")
@verified_user_required
def cities():
    country_id = request.args.get("country_id", type=int)
    if country_id is None or not 1 <= country_id <= MAX_DATABASE_ID:
        abort(400)
    return {"results": search_cities(country_id, search_query())}


def progress_urls(trip_id):
    """Адреси для екрана очікування: стан, результат, сторінка стану та повтор."""
    return {
        "summary_url": url_for("trips.trip_summary", trip_id=trip_id),
        "status_url": url_for("trips.trip_status", trip_id=trip_id),
        "result_url": url_for("trips.trip_result", trip_id=trip_id),
        "retry_url": url_for("trips.retry_trip", trip_id=trip_id),
        "list_url": url_for("trips.trip_list"),
    }


def validated_trip_form(categories):
    """Спільна перевірка анкети для створення й редагування. Повертає (форма, відповідь з помилкою або None)."""
    if request.mimetype not in ("application/x-www-form-urlencoded", "multipart/form-data"):
        return None, ({"errors": {"form": ["Надішліть дані як поля форми."]}}, 415)

    form = TripForm()
    form.category_ids.choices = [SelectChoice(category["id"], category["name"]) for category in categories]
    if not form.validate_on_submit():
        return None, ({"errors": form.errors}, 400)

    errors = {}
    if not city_belongs_to_country(form.country_id.data, form.city_id.data):
        errors["city_id"] = ["Виберіть місто у вказаній країні."]
    if form.need_transport.data and not city_belongs_to_country(
        form.departure_country_id.data, form.departure_city_id.data
    ):
        errors["departure_city_id"] = ["Виберіть місто відправлення у вказаній країні."]
    if errors:
        return None, ({"errors": errors}, 400)
    return form, None


@trips.route("/new", methods=["GET", "POST"])
@verified_user_required
def new_trip():
    categories = list_categories()
    if request.method == "GET":
        response = current_app.json.response({
            "csrf_token": generate_csrf(),
            "categories": categories,
            "currencies": CURRENCIES,
            "transport_types": TRANSPORT_TYPES,
            "max_travelers": MAX_TRAVELERS,
            "max_days": MAX_TRIP_DAYS,
        })
        response.cache_control.no_store = True
        return response

    form, problem = validated_trip_form(categories)
    if problem:
        return problem

    repository = generation_repository()
    try:
        # Повтор тієї самої форми безпечний. Змінені дані після «Назад» утворюють новий запит.
        namespace = UUID(request.form["request_id"]) if "request_id" in request.form else NAMESPACE_URL
        fields = sorted((key, values) for key, values in request.form.lists() if key not in ("request_id", "csrf_token"))
        request_id = uuid5(namespace, repr((current_user.id, fields)))
        trip_id, job = repository.create(current_user.id, form, request_id)
    except ValueError:
        return {"errors": {"form": ["Оновіть сторінку планувальника."]}}, 400
    submit_job(repository, job)
    location = url_for("trips.trip_detail", trip_id=trip_id)
    return {"id": trip_id, "days": form.days, **progress_urls(trip_id)}, 201, {"Location": location}


@trips.get("/", strict_slashes=False)
@verified_user_required
def trip_list():
    cards = build_cards(generation_repository().trip_cards(current_user.id), date.today())
    return render_template("trips/list.html", cards=cards, logout_form=LogoutForm())


@trips.post("/<int:trip_id>/delete")
@verified_user_required
def remove_trip(trip_id):
    if not 1 <= trip_id <= MAX_DATABASE_ID or not delete_trip(trip_id, current_user.id):
        abort(404)
    flash("Подорож видалено.", "success")
    return redirect(url_for("trips.trip_list"), code=303)


def planner_page(edit=None):
    """Сторінка анкети: нова подорож або редагування наявної (edit — її поточні дані для попереднього заповнення)."""
    return render_template(
        "index.html", request_id=uuid4(), logout_form=LogoutForm(), currencies=CURRENCIES,
        travel_paces=TRAVEL_PACES.values(), default_travel_pace=DEFAULT_TRAVEL_PACE, max_travelers=MAX_TRAVELERS,
        max_days=MAX_TRIP_DAYS, today=date.today().isoformat(), edit=edit,
    )


@trips.get("/<int:trip_id>/edit")
@verified_user_required
def edit_trip_form(trip_id):
    trip = owned_trip_or_404(trip_id)
    preferences = trip["preferences"] or {}
    transport = [kind for kind in TRANSPORT_TYPES if preferences.get(f"need_{kind}")]
    edit = {
        "id": trip["id"], "update_url": url_for("trips.update_trip", trip_id=trip_id),
        "country": {"id": trip["country_id"], "name": trip["country_name"]},
        "city": {"id": trip["city_id"], "name": trip["city_name"]},
        "start_date": trip["start_date"].isoformat(), "end_date": trip["end_date"].isoformat(),
        "adults": trip["adults"], "child_ages": trip["child_ages"], "has_pets": bool(preferences.get("has_pets")),
        "budget": str(trip["budget"]), "currency": trip["currency"],
        "travel_pace": preferences.get("travel_pace") or DEFAULT_TRAVEL_PACE,
        "need_accommodation": bool(preferences.get("need_accommodation")),
        "rooms_count": preferences.get("rooms_count") or 1,
        "transport_types": transport,
        "departure_country": ({"id": trip["departure_country_id"], "name": trip["departure_country_name"]}
                              if transport and trip["departure_country_id"] else None),
        "departure_city": ({"id": preferences["departure_city_id"], "name": trip["departure_city_name"]}
                           if transport and preferences.get("departure_city_id") else None),
        "category_ids": trip["category_ids"],
    }
    return planner_page(edit)


@trips.post("/<int:trip_id>/update")
@verified_user_required
def update_trip(trip_id):
    owned_trip_or_404(trip_id)
    categories = list_categories()
    form, problem = validated_trip_form(categories)
    if problem:
        return problem
    repository = generation_repository()
    try:
        job = repository.update(trip_id, current_user.id, form)
    except ValueError:
        return {"errors": {"form": ["Маршрут зараз формується. Дочекайтеся завершення й спробуйте ще раз."]}}, 409
    if job is None:
        abort(404)
    submit_job(repository, job)
    return {"id": trip_id, "days": form.days, **progress_urls(trip_id)}


@trips.get("/<int:trip_id>")
@verified_user_required
def trip_detail(trip_id):
    trip = owned_trip_or_404(trip_id)
    trip["start_date"] = trip["start_date"].isoformat()
    trip["end_date"] = trip["end_date"].isoformat()
    return trip


@trips.get("/<int:trip_id>/summary")
@verified_user_required
def trip_summary(trip_id):
    trip = owned_trip_or_404(trip_id)
    state = generation_repository().state(trip_id, current_user.id)
    if state and state["status"] not in ("pending", "running"):
        return redirect(url_for("trips.trip_result", trip_id=trip_id))
    return render_template("trips/summary.html", trip=trip, logout_form=LogoutForm(), state=state, stages=STAGES)


@trips.get("/<int:trip_id>/status")
@verified_user_required
def trip_status(trip_id):
    if not 1 <= trip_id <= MAX_DATABASE_ID:
        abort(404)
    state = generation_repository().state(trip_id, current_user.id)
    if not state:
        abort(404)
    # stage_code — фактичний етап роботи. Інтерфейс показує за ним відповідне повідомлення.
    return {"status": state["status"], "stage": stage_message(state), "stage_code": state["stage"],
            "saved": state["saved_at"] is not None, "attempt": str(state["attempt_id"])}


def stage_message(state):
    if state["status"] == "failed" and state["stage"] not in ("error", "busy", "empty", "previous"):
        return STAGES["interrupted"]
    return STAGES.get(state["stage"], STAGES["error"])


@trips.get("/<int:trip_id>/result")
@verified_user_required
def trip_result(trip_id):
    trip = owned_trip_or_404(trip_id)
    result = generation_repository().result(trip_id, current_user.id)
    if not result or result["status"] in ("pending", "running"):
        return redirect(url_for("trips.trip_summary", trip_id=trip_id))
    for visit in result["visits"]:
        visit["image_url"] = https_image_url(visit["image_url"], COMMONS_THUMB_HOSTS)
    dates = [trip["start_date"] + timedelta(days=index) for index in range(trip["days"])]
    page = build_page(trip, dates, result)
    editable = result["status"] in ("completed", "partial")
    return render_template("trips/result.html", trip=trip, dates=dates, result=result, message=stage_message(result),
                           page=page, editable=editable, logout_form=LogoutForm())


def editing_state(trip_id):
    """Поточний розклад і знімок даних для редагування. Лише для готового плану, що не перепланується."""
    repository = generation_repository()
    state = repository.state(trip_id, current_user.id)
    if not state or state["status"] not in ("completed", "partial"):
        abort(409)
    snapshot = ItineraryRepository(trip_repository.get_connection).load(trip_id)
    if snapshot is None:
        abort(404)
    rows = repository.visit_rows(trip_id, current_user.id)
    return repository, snapshot, rows, layout_from_rows(snapshot["trip"]["start_date"], rows)


@trips.get("/<int:trip_id>/alternatives")
@verified_user_required
def trip_alternatives(trip_id):
    owned_trip_or_404(trip_id)
    place_id = request.args.get("place_id", type=int)
    if place_id is None or not 1 <= place_id <= MAX_DATABASE_ID:
        abort(400)
    _, snapshot, _, layout = editing_state(trip_id)
    try:
        options = suggestions(snapshot, layout, place_id)
    except EditError as error:
        return {"error": str(error)}, 400
    return {"options": [{
        "id": item["id"], "name": item["name"], "start": item["start"], "distance_km": item["distance_km"],
        "category": TYPES.get(item["kind"], ("",))[0].capitalize(), "state": item["state"],
        "price": str(item["price"]) if item["price"] is not None else None,
    } for item in options]}


@trips.post("/<int:trip_id>/plan/edit")
@verified_user_required
def edit_trip(trip_id):
    owned_trip_or_404(trip_id)
    action = request.form.get("action", "")
    place_id = request.form.get("place_id", type=int)
    replacement = request.form.get("replacement_id", type=int)
    if action not in ("remove", "replace") or place_id is None or (action == "replace" and replacement is None):
        return {"error": "Некоректний запит."}, 400
    repository, snapshot, rows, layout = editing_state(trip_id)
    try:
        plan, _ = apply_edit(snapshot, layout, action, place_id, replacement)
        repository.save_edit(trip_id, current_user.id, snapshot, plan,
                             [(row["place_id"], row["day_number"]) for row in rows])
    except (EditError, ValueError) as error:
        return {"error": str(error)}, 409
    return {"ok": True}


@trips.post("/<int:trip_id>/retry")
@verified_user_required
def retry_trip(trip_id):
    owned_trip_or_404(trip_id)
    try:
        expected = UUID(request.form["attempt"]) if request.form.get("attempt") else None
    except ValueError:
        abort(400)
    repository = generation_repository()
    submit_job(repository, repository.retry(trip_id, current_user.id, expected))
    return redirect(url_for("trips.trip_summary", trip_id=trip_id), code=303)


def owned_trip_or_404(trip_id):
    if not 1 <= trip_id <= MAX_DATABASE_ID:
        abort(404)
    trip = get_trip(trip_id, current_user.id)
    if trip is None:
        abort(404)
    return trip
