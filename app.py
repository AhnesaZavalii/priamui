from datetime import date

from flask import Flask, render_template, redirect, url_for
from flask_login import LoginManager, login_required, current_user
from flask_wtf.csrf import CSRFError, CSRFProtect
from psycopg import Error as DatabaseError
from extensions import mail
from config import Config
from forms import CURRENCIES, MAX_TRAVELERS, MAX_TRIP_DAYS, LogoutForm
from trip_models import DEFAULT_TRAVEL_PACE, TRAVEL_PACES
from routes.auth import auth
from routes.trips import trips
from repositories.user_repository import get_user_by_id
import hmac
from services.token_service import password_fingerprint


app = Flask(__name__)
app.config.from_object(Config)
if not app.secret_key or not app.secret_key.strip():
    raise RuntimeError("Задайте SECRET_KEY перед запуском Priamui.")
mail.init_app(app)


@app.errorhandler(DatabaseError)
def handle_database_error(error):
    app.logger.error("Database operation failed (%s)", type(error).__name__)
    return "Сервіс тимчасово недоступний. Спробуйте пізніше.", 503

csrf = CSRFProtect(app)


@app.errorhandler(CSRFError)
def handle_csrf_error(error):
    return "Оновіть сторінку та спробуйте ще раз.", 400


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


@app.route("/")
@login_required
def index():

    if not current_user.is_verified:
        return redirect(url_for("auth.verification_required"))

    return render_template(
        "index.html",
        logout_form=LogoutForm(),
        currencies=CURRENCIES,
        travel_paces=TRAVEL_PACES.values(),
        default_travel_pace=DEFAULT_TRAVEL_PACE,
        max_travelers=MAX_TRAVELERS,
        max_days=MAX_TRIP_DAYS,
        today=date.today().isoformat(),
    )


if __name__ == "__main__":
    app.run(debug=app.debug)
