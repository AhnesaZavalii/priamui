from flask import Flask, render_template, redirect, url_for
from flask_login import LoginManager, login_required, current_user
from flask_wtf.csrf import CSRFProtect
from psycopg import Error as DatabaseError
from extensions import mail
from config import Config
from forms import LogoutForm
from routes.auth import auth
from repositories.user_repository import get_user_by_id
import hmac
from services.token_service import password_fingerprint


# Створення вебзастосунку
app = Flask(__name__)
app.config.from_object(Config)
if not app.secret_key or not app.secret_key.strip():
    raise RuntimeError("Задайте SECRET_KEY перед запуском Priamui.")
mail.init_app(app)


@app.errorhandler(DatabaseError)
def handle_database_error(error):
    app.logger.error("Database operation failed (%s)", type(error).__name__)
    return "Сервіс тимчасово недоступний. Спробуйте пізніше.", 503

# Захист від CSRF-атак
csrf = CSRFProtect(app)


# Налаштування авторизації
login_manager = LoginManager()
login_manager.init_app(app)

login_manager.login_view = "auth.login"
login_manager.login_message = "Спочатку увійдіть у свій акаунт."
login_manager.login_message_category = "info"


# Завантаження користувача з бази даних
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


# Підключення модуля авторизації
app.register_blueprint(auth)


# Головна сторінка
@app.route("/")
@login_required
def index():

    # Перевіряємо, чи підтверджена пошта
    if not current_user.is_verified:
        return redirect(url_for("auth.verification_required"))

    return render_template(
        "index.html",
        logout_form=LogoutForm()
    )


# Запуск вебзастосунку
if __name__ == "__main__":
    app.run(debug=app.debug)
