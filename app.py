from datetime import date
from uuid import uuid4

from flask import Flask, render_template, redirect, url_for
from flask_login import LoginManager, login_required, current_user
from flask_wtf.csrf import CSRFError, CSRFProtect
from psycopg import Error as DatabaseError
from extensions import mail
from config import Config
from forms import CURRENCIES, MAX_TRAVELERS, MAX_TRIP_DAYS, LogoutForm
from trip_models import DEFAULT_TRAVEL_PACE, TRAVEL_PACES
from routes.auth import auth
from routes.profile import profile
from services.avatar_service import avatar_version
from routes.trips import generation_repository, planner_page, trips
from repositories.user_repository import get_user_by_id
import hmac
from services.token_service import password_fingerprint


app = Flask(__name__)
app.config.from_object(Config)
if not app.secret_key or not app.secret_key.strip():
    raise RuntimeError("Задайте SECRET_KEY перед запуском Priamui.")
mail.init_app(app)


def error_page(title, text):
    return render_template("error.html", title=title, text=text)


@app.errorhandler(DatabaseError)
def handle_database_error(error):
    app.logger.error("Database operation failed (%s)", type(error).__name__)
    return error_page("Сервіс тимчасово недоступний.", "Спробуйте пізніше."), 503

csrf = CSRFProtect(app)


@app.errorhandler(CSRFError)
def handle_csrf_error(error):
    return error_page("Оновіть сторінку та спробуйте ще раз.", "Сесія форми застаріла."), 400


@app.errorhandler(404)
def handle_not_found(error):
    return error_page("Такої сторінки немає.", "Можливо, посилання застаріло або містить помилку."), 404


login_manager = LoginManager()
login_manager.init_app(app)

login_manager.login_view = "auth.login"
login_manager.login_message = "Спочатку увійдіть у свій акаунт."
login_manager.login_message_category = "info"


# Зміна пароля робить відбиток у старих сесіях недійсним.
@login_manager.user_loader
def load_user(session_id):

    try:
        user_id, fingerprint = session_id.split(":", 1)

        user = get_user_by_id(int(user_id))

        if user is None:
            return None

        current_fingerprint = password_fingerprint(
            user.password_hash
        )

        if not hmac.compare_digest(
            fingerprint,
            current_fingerprint
        ):
            return None

        return user

    except (ValueError, TypeError):
        return None


app.register_blueprint(auth)
app.register_blueprint(trips)
app.register_blueprint(profile)


@app.context_processor
def inject_avatar():
    """Адреса фото профілю для шапки й сторінки профілю (None, якщо фото не обрано)."""
    try:
        if not getattr(current_user, "is_authenticated", False):
            return {"user_avatar": None}
        version = avatar_version(current_user.id)
    except DatabaseError:  # сторінка помилки не повинна падати разом із БД
        return {"user_avatar": None}
    return {"user_avatar": url_for("profile.avatar", v=version) if version else None}


@app.route("/")
@login_required
def index():

    if not current_user.is_verified:
        return redirect(url_for("auth.verification_required"))

    return planner_page()


if __name__ == "__main__":
    generation_repository().recover()
    app.run(debug=app.debug)
