from email.utils import make_msgid
from smtplib import SMTPException

from flask import current_app, render_template
from flask_mail import Message

from config import Config
from extensions import mail
from services.token_service import generate_verification_token
from services.token_service import generate_reset_token
from services.token_service import generate_email_change_token


def send_message(message):
    if not current_app.config["MAIL_DEFAULT_SENDER"][1]:
        raise SMTPException("Mail sender is not configured")
    mail.send(message)


def add_html_content(message, template, user_name, action_url):
    # Вкладений PNG не потребує публічної адреси для завантаження логотипа.
    logo_id = make_msgid(domain="priamui")
    message.html = render_template(
        template, user_name=user_name, action_url=action_url, logo_cid=logo_id[1:-1]
    )
    with current_app.open_resource("static/images/logo-email.png") as logo:
        message.attach(
            "priamui.png", "image/png", logo.read(), "inline", {"Content-ID": logo_id}
        )


def send_verification_email(user):

    token = generate_verification_token(user)

    verification_url = (
        f"{Config.APP_URL}/verify-email/{token}"
    )

    message = Message(
        subject="Підтвердження пошти — Priamui",
        recipients=[user.email]
    )

    message.body = (
        f"Привіт, {user.name}!\n\n"
        "Підтвердьте свою електронну адресу, "
        "щоб завершити реєстрацію в Priamui.\n\n"
        f"{verification_url}\n\n"
        "Посилання дійсне протягом 24 годин.\n\n"
        "Якщо ви не створювали акаунт у Priamui, "
        "можете проігнорувати цей лист.\n\n"
        "До зустрічі,\n"
        "Команда Priamui"
    )

    add_html_content(message, "email/verify_email.html", user.name, verification_url)
    send_message(message)

def send_password_reset_email(user):

    token = generate_reset_token(user)

    reset_url = f"{Config.APP_URL}/reset-password/{token}"

    message = Message(
        subject="Відновлення пароля — Priamui",
        recipients=[user.email]
    )

    message.body = (
        f"Привіт, {user.name}!\n\n"
        "Отримали запит на відновлення пароля "
        "до вашого акаунта в Priamui.\n\n"
        "Щоб створити новий пароль, перейдіть за посиланням:\n\n"
        f"{reset_url}\n\n"
        "Посилання дійсне протягом 30 хвилин.\n\n"
        "Якщо ви не просили відновити пароль, "
        "можете проігнорувати цей лист.\n\n"
        "До зустрічі,\n"
        "Команда Priamui"
    )

    add_html_content(message, "email/reset_password.html", user.name, reset_url)
    send_message(message)


def send_email_change_email(user, new_email):
    """Лист із підтвердженням надсилається на нову адресу. Стара діє, доки посилання не відкрито."""
    token = generate_email_change_token(user, new_email)
    confirm_url = f"{Config.APP_URL}/profile/confirm-email/{token}"

    message = Message(
        subject="Підтвердження нової пошти — Priamui",
        recipients=[new_email]
    )

    message.body = (
        f"Привіт, {user.name}!\n\n"
        "Ви змінюєте електронну адресу акаунта в Priamui. "
        "Щоб підтвердити нову адресу, перейдіть за посиланням:\n\n"
        f"{confirm_url}\n\n"
        "Посилання дійсне протягом 24 годин.\n\n"
        "Якщо ви не змінювали пошту, можете проігнорувати цей лист: "
        "доки посилання не відкрито, діє попередня адреса.\n\n"
        "До зустрічі,\n"
        "Команда Priamui"
    )

    add_html_content(message, "email/change_email.html", user.name, confirm_url)
    send_message(message)
