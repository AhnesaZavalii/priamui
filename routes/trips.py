from functools import wraps

from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from flask_wtf.csrf import generate_csrf
from wtforms import SelectChoice

from forms import CURRENCIES, MAX_TRAVELERS, MAX_TRIP_DAYS, TRANSPORT_TYPES, LogoutForm, TripForm
from repositories.location_repository import (
    MAX_DATABASE_ID, MAX_QUERY_LENGTH, city_belongs_to_country, search_cities, search_countries,
)
from repositories.trip_repository import create_trip, get_trip, list_categories


trips = Blueprint("trips", __name__, url_prefix="/trips")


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

    if request.mimetype not in ("application/x-www-form-urlencoded", "multipart/form-data"):
        return {"errors": {"form": ["Надішліть дані як поля форми."]}}, 415

    form = TripForm()
    form.category_ids.choices = [SelectChoice(category["id"], category["name"]) for category in categories]
    if not form.validate_on_submit():
        return {"errors": form.errors}, 400

    errors = {}
    if not city_belongs_to_country(form.country_id.data, form.city_id.data):
        errors["city_id"] = ["Виберіть місто у вказаній країні."]
    if form.need_transport.data and not city_belongs_to_country(
        form.departure_country_id.data, form.departure_city_id.data
    ):
        errors["departure_city_id"] = ["Виберіть місто відправлення у вказаній країні."]
    if errors:
        return {"errors": errors}, 400

    trip_id = create_trip(current_user.id, form)
    location = url_for("trips.trip_detail", trip_id=trip_id)
    return {
        "id": trip_id, "days": form.days,
        "summary_url": url_for("trips.trip_summary", trip_id=trip_id),
    }, 201, {"Location": location}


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
    return render_template(
        "trips/summary.html", trip=owned_trip_or_404(trip_id), logout_form=LogoutForm(),
    )


def owned_trip_or_404(trip_id):
    if not 1 <= trip_id <= MAX_DATABASE_ID:
        abort(404)
    trip = get_trip(trip_id, current_user.id)
    if trip is None:
        abort(404)
    return trip
