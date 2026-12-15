from smtplib import SMTPException

from flask import Blueprint, Response, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_user
from psycopg.errors import UniqueViolation
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.security import check_password_hash, generate_password_hash

from forms import AvatarForm, LogoutForm, ProfileEmailForm, ProfileNameForm, ProfilePasswordForm
from repositories.user_repository import (
    get_user_by_email,
    get_user_by_id,
    reserve_email_change,
    update_user_email,
    update_user_name,
    update_user_password,
)
from routes.trips import verified_user_required
from services.avatar_service import MAX_AVATAR_BYTES, avatar_path, avatar_version, delete_avatar, save_avatar
from services.email_service import send_email_change_email
from services.login_attempts import release_attempt, reserve_attempt
from services.token_service import verify_email_change_token


profile = Blueprint("profile", __name__, url_prefix="/profile")


@profile.after_request
def private_response(response):
    if request.endpoint != "profile.avatar":
        response.cache_control.no_store = True
    return response


def render_profile(status=200, open_dialog=None, **forms):
    """Сторінка профілю. Форми, яких не надсилали, показуємо з поточними даними, без чужих помилок."""
    forms.setdefault("name_form", ProfileNameForm(formdata=None, data={"name": current_user.name}))
    forms.setdefault("email_form", ProfileEmailForm(formdata=None))
    forms.setdefault("password_form", ProfilePasswordForm(formdata=None))
    return render_template("profile.html", logout_form=LogoutForm(), open_dialog=open_dialog, **forms), status


def password_is_correct(password):
    """Перевірка поточного пароля з обмеженням спроб, щоб відкрита сесія не дозволяла підбирати пароль."""
    key = f"profile:{current_user.id}"
    reservation = reserve_attempt(key)
    if reservation is None:
        flash("Забагато спроб. Спробуйте пізніше.", "error")
        return False
    if check_password_hash(current_user.password_hash, password):
        release_attempt(key, reservation)
        return True
    flash("Поточний пароль неправильний.", "error")
    return False


@profile.get("")
@verified_user_required
def show_profile():
    return render_profile()


@profile.post("/name")
@verified_user_required
def change_name():
    form = ProfileNameForm()
    if not form.validate_on_submit():
        return render_profile(400, name_form=form, open_dialog="name")
    update_user_name(current_user.id, form.name.data.strip())
    flash("Ім’я збережено.", "success")
    return redirect(url_for("profile.show_profile"))


@profile.post("/email")
@verified_user_required
def change_email():
    form = ProfileEmailForm()
    if not form.validate_on_submit():
        return render_profile(400, email_form=form, open_dialog="email")
    new_email = form.email.data.strip().lower()
    if not password_is_correct(form.email_password.data):
        return render_profile(400, email_form=form, open_dialog="email")
    if new_email == current_user.email:
        flash("Це вже ваша поточна адреса.", "info")
        return render_profile(400, email_form=form, open_dialog="email")
    if get_user_by_email(new_email):
        flash("Акаунт із такою поштою вже існує.", "error")
        return render_profile(400, email_form=form, open_dialog="email")
    if not reserve_email_change(current_user.id):
        flash("Зачекайте, поки знову можна буде надіслати лист.", "error")
        return render_profile(429, email_form=form, open_dialog="email")
    try:
        send_email_change_email(current_user, new_email)
    except (SMTPException, OSError):
        current_app.logger.warning("Email change message delivery failed")
        flash("Не вдалося надіслати лист. Спробуйте через хвилину.", "error")
        return render_profile(503, email_form=form, open_dialog="email")
    flash(f"Лист для підтвердження надіслано на {new_email}. "
          "Доки адресу не підтверджено, діє попередня пошта.", "success")
    return redirect(url_for("profile.show_profile"))


@profile.route("/confirm-email/<token>", methods=["GET", "POST"])
@verified_user_required
def confirm_email(token):
    data = verify_email_change_token(token)
    # Посилання діє лише для власника акаунта, поки його пошта не змінилась.
    if data is None or data["user_id"] != current_user.id or data["email"] != current_user.email:
        flash("Посилання недійсне або прострочене.", "error")
        return redirect(url_for("profile.show_profile"))

    if request.method == "POST":
        try:
            changed = update_user_email(current_user.id, data["email"], data["new_email"])
        except UniqueViolation:
            flash("Акаунт із такою поштою вже існує.", "error")
            return redirect(url_for("profile.show_profile"))
        flash("Електронну пошту змінено." if changed else "Посилання вже недійсне.",
              "success" if changed else "error")
        return redirect(url_for("profile.show_profile"))

    return render_template("confirm_email_change.html", token=token, new_email=data["new_email"])


@profile.post("/password")
@verified_user_required
def change_password():
    form = ProfilePasswordForm()
    if not form.validate_on_submit():
        return render_profile(400, password_form=form, open_dialog="password")
    if not password_is_correct(form.current_password.data):
        return render_profile(400, password_form=form, open_dialog="password")
    new_hash = generate_password_hash(form.password.data)
    if not update_user_password(current_user.id, current_user.email, current_user.password_hash, new_hash):
        flash("Не вдалося змінити пароль. Спробуйте ще раз.", "error")
        return render_profile(409, password_form=form, open_dialog="password")
    # Відбиток пароля змінився: інші сесії втрачають чинність, а поточну оновлюємо.
    login_user(get_user_by_id(current_user.id))
    flash("Пароль змінено. На інших пристроях потрібно увійти заново.", "success")
    return redirect(url_for("profile.show_profile"))


@profile.get("/avatar")
@verified_user_required
def avatar():
    """Фото бачить лише власник. Адреса містить версію, тому браузер може кешувати файл."""
    if avatar_version(current_user.id) is None:
        abort(404)
    response = Response(avatar_path(current_user.id).read_bytes(), mimetype="image/jpeg")
    response.headers["Cache-Control"] = "private, max-age=86400"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@profile.post("/avatar")
@verified_user_required
def change_avatar():
    request.max_content_length = MAX_AVATAR_BYTES + 20_000
    if (request.content_length or 0) > request.max_content_length:
        flash("Фото завелике. Оберіть менше зображення.", "error")
        return render_profile(413, open_dialog="avatar")
    try:
        form = AvatarForm()
        if not form.validate_on_submit():
            flash("Не вдалося зберегти фото. Оновіть сторінку й спробуйте ще раз.", "error")
            return render_profile(400, open_dialog="avatar")
        upload = request.files.get("avatar")
        data = upload.read(MAX_AVATAR_BYTES + 1) if upload else b""
    except RequestEntityTooLarge:
        flash("Фото завелике. Оберіть менше зображення.", "error")
        return render_profile(413, open_dialog="avatar")
    try:
        save_avatar(current_user.id, data)
    except ValueError as error:
        flash(str(error), "error")
        return render_profile(400, open_dialog="avatar")
    flash("Фото профілю збережено.", "success")
    return redirect(url_for("profile.show_profile"))


@profile.post("/avatar/delete")
@verified_user_required
def remove_avatar():
    if not AvatarForm().validate_on_submit():
        abort(400)
    delete_avatar(current_user.id)
    flash("Фото видалено.", "success")
    return redirect(url_for("profile.show_profile"))
