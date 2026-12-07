from smtplib import SMTPException

from flask import current_app
from flask_mail import Message

from config import Config
from extensions import mail
from services.token_service import generate_verification_token
from services.token_service import generate_reset_token


def send_message(message):
    if not current_app.config["MAIL_DEFAULT_SENDER"][1]:
        raise SMTPException("Mail sender is not configured")
    mail.send(message)

# Надсилання листа для підтвердження пошти
def send_verification_email(user):

    # Генеруємо токен
    token = generate_verification_token(user)

    # Формуємо посилання для підтвердження
    verification_url = (
        f"{Config.APP_URL}/verify-email/{token}"
    )

    # Створюємо електронний лист
    message = Message(
        subject="Підтвердження пошти — Priamui",
        recipients=[user.email]
    )

    # Текст листа
    message.body = (
        f"Привіт, {user.name}!\n\n"
        "Підтвердь свою електронну адресу, "
        "щоб завершити реєстрацію в Priamui.\n\n"
        f"{verification_url}\n\n"
        "Посилання дійсне протягом 24 годин.\n\n"
        "Якщо ти не реєструвався в Priamui, "
        "просто проігноруй цей лист.\n\n"
        "До зустрічі,\n"
        "Команда Priamui"
    )

    # Надсилаємо лист
    send_message(message)

# Надсилання листа для відновлення пароля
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
        "до твого акаунта в Priamui.\n\n"
        "Щоб створити новий пароль, перейди за посиланням:\n\n"
        f"{reset_url}\n\n"
        "Посилання дійсне протягом 30 хвилин.\n\n"
        "Якщо ти не надсилав запит на відновлення пароля, "
        "просто проігноруй цей лист.\n\n"
        "До зустрічі,\n"
        "Команда Priamui"
    )

    send_message(message)
