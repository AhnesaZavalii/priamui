from flask import Blueprint, render_template, redirect, url_for, flash, current_app, request
from flask_login import login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from psycopg.errors import UniqueViolation
from psycopg import Error as DatabaseError
from smtplib import SMTPException

from forms import RegisterForm, LoginForm, LogoutForm
from repositories.user_repository import (
    create_user,
    get_user_by_email,
    verify_user_email,
    reserve_verification_email,
    get_user_by_id,
)

from services.email_service import send_verification_email
from services.token_service import verify_email_token
from services.login_attempts import reserve_attempt, release_attempt

import hmac

from forms import ForgotPasswordForm, ResetPasswordForm

from repositories.user_repository import (
    reserve_password_reset_email,
    update_user_password,
)

from services.email_service import send_password_reset_email

from services.token_service import (
    verify_reset_token,
    password_fingerprint
)


auth = Blueprint("auth", __name__)
_dummy_password_hash = generate_password_hash("")


# Безпечне надсилання листа
def try_send_verification(user):

    # Перевіряємо, чи можна надіслати лист
    if not reserve_verification_email(user.id):
        flash(
            "Зачекайте 60 секунд перед повторним надсиланням.",
            "error"
        )
        return

    try:
        send_verification_email(user)

        flash(
            "Лист для підтвердження надіслано.",
            "success"
        )

    except (SMTPException, OSError):
        current_app.logger.warning(
            "Verification email delivery failed"
        )

        flash(
            "Не вдалося надіслати лист. Спробуйте через хвилину.",
            "error"
        )

# Реєстрація
@auth.route("/register", methods=["GET", "POST"])
def register():

    if current_user.is_authenticated:
        return redirect(url_for("index"))

    form = RegisterForm()

    if form.validate_on_submit():

        name = form.name.data.strip()
        email = form.email.data.strip().lower()
        password = form.password.data

        if get_user_by_email(email):
            flash("Акаунт із такою поштою вже існує.", "error")
            return render_template("register.html", form=form)

        password_hash = generate_password_hash(password)

        try:
            user = create_user(name, email, password_hash)

        except UniqueViolation:
            flash("Акаунт із такою поштою вже існує.", "error")
            return render_template("register.html", form=form)

        login_user(user)

        # Надсилаємо лист після реєстрації
        try_send_verification(user)

        return redirect(url_for("auth.verification_required"))

    return render_template("register.html", form=form)


# Вхід
@auth.route("/login", methods=["GET", "POST"])
def login():

    if current_user.is_authenticated:
        return redirect(url_for("index"))

    form = LoginForm()

    if form.validate_on_submit():

        email = form.email.data.strip().lower()
        password = form.password.data

        address = request.remote_addr
        reservation = reserve_attempt(address)
        if reservation is None:
            flash("Забагато спроб входу. Спробуйте пізніше.", "error")
            return render_template("login.html", form=form), 429

        try:
            user = get_user_by_email(email)
        except DatabaseError:
            release_attempt(address, reservation)
            raise

        # Виконуємо перевірку хешу також для невідомої адреси.
        stored_hash = user.password_hash if user else _dummy_password_hash
        password_matches = check_password_hash(stored_hash, password)
        if user and password_matches:

            release_attempt(address, reservation)
            login_user(user)

            if not user.is_verified:
                return redirect(url_for("auth.verification_required"))

            return redirect(url_for("index"))

        flash("Неправильна електронна пошта або пароль.", "error")

    return render_template("login.html", form=form)


# Сторінка очікування підтвердження
@auth.route("/verification-required")
@login_required
def verification_required():

    if current_user.is_verified:
        return redirect(url_for("index"))

    return render_template(
        "verification_required.html",
        logout_form=LogoutForm()
    )


# Підтвердження пошти
@auth.route("/verify-email/<token>", methods=["GET", "POST"])
def verify_email(token):

    data = verify_email_token(token)

    if data is None:
        flash("Посилання недійсне або прострочене.", "error")
        return redirect(url_for("index"))

    user = get_user_by_id(data["user_id"])

    if user is None or user.email != data["email"]:
        flash("Посилання недійсне.", "error")
        return redirect(url_for("auth.login"))

    if user.is_verified:
        flash("Ця пошта вже підтверджена.", "info")
        return redirect(url_for("index"))

    if request.method == "POST":

        if verify_user_email(user.id, user.email):
            flash(
                "Електронну пошту успішно підтверджено!",
                "success"
            )
        else:
            flash("Пошту вже підтверджено або дані змінилися.", "info")

        return redirect(url_for("index"))

    return render_template("verify_email.html", token=token)


# Повторне надсилання листа
@auth.route("/resend-verification", methods=["POST"])
@login_required
def resend_verification():

    if current_user.is_verified:
        return redirect(url_for("index"))

    try_send_verification(current_user)

    return redirect(url_for("auth.verification_required"))


# Вихід
@auth.route("/logout", methods=["POST"])
@login_required
def logout():

    form = LogoutForm()

    if form.validate_on_submit():
        logout_user()
        return redirect(url_for("auth.login"))

    return redirect(url_for("index"))


# Запит на відновлення пароля
@auth.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():

    form = ForgotPasswordForm()

    if form.validate_on_submit():

        email = form.email.data.strip().lower()

        user = get_user_by_email(email)

        if user and user.is_verified:

            if reserve_password_reset_email(user.id):

                try:
                    send_password_reset_email(user)

                except (SMTPException, OSError):
                    current_app.logger.warning(
                        "Password reset email delivery failed"
                    )

        flash(
            "Якщо акаунт із такою поштою існує "
            "та підтверджений, ви отримаєте лист "
            "для відновлення пароля.",
            "info"
        )

        return redirect(url_for("auth.login"))

    return render_template(
        "forgot_password.html",
        form=form
    )

# Створення нового пароля
@auth.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):

    # Перевіряємо токен
    data = verify_reset_token(token)

    if data is None:
        flash(
            "Посилання недійсне або прострочене.",
            "error"
        )
        return redirect(url_for("auth.forgot_password"))

    # Знаходимо користувача в базі даних
    user = get_user_by_id(data["user_id"])

    if (
        user is None
        or user.email != data["email"]
        or not user.is_verified
    ):
        flash("Посилання недійсне.", "error")
        return redirect(url_for("auth.forgot_password"))

    # Перевіряємо, чи пароль ще не був змінений
    current_fingerprint = password_fingerprint(
        user.password_hash
    )

    if not hmac.compare_digest(
        current_fingerprint,
        data["fingerprint"]
    ):
        flash(
            "Посилання вже було використане або втратило чинність.",
            "error"
        )
        return redirect(url_for("auth.forgot_password"))

    form = ResetPasswordForm()

    if form.validate_on_submit():

        # Завантажуємо поточну сесію, поки старий відбиток пароля ще чинний.
        reset_own_password = current_user.is_authenticated and current_user.id == user.id

        # Створюємо хеш нового пароля
        new_password_hash = generate_password_hash(
            form.password.data
        )

        # Оновлюємо пароль у PostgreSQL
        updated = update_user_password(
            user.id,
            user.email,
            user.password_hash,
            new_password_hash
        )

        if not updated:
            flash(
                "Посилання більше не дійсне.",
                "error"
            )
            return redirect(url_for("auth.forgot_password"))

        # Завершуємо поточну сесію цього користувача
        if reset_own_password:
            logout_user()

        flash(
            "Пароль успішно змінено! "
            "Увійдіть до акаунта з новим паролем.",
            "success"
        )

        return redirect(url_for("auth.login"))

    return render_template(
        "reset_password.html",
        form=form,
        token=token
    )
