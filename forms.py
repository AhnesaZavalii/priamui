from flask_wtf import FlaskForm
from wtforms import StringField, PasswordField, SubmitField
from wtforms.validators import DataRequired, Email, Length, EqualTo


class RegisterForm(FlaskForm):

    name = StringField(
        "Ім'я",
        validators=[
            DataRequired(message="Введіть своє ім'я"),
            Length(min=2, max=100, message="Ім’я має містити від 2 до 100 символів")
        ]
    )

    email = StringField(
        "Електронна пошта",
        validators=[
            DataRequired(message="Введіть електронну пошту"),
            Email(message="Некоректна електронна пошта"),
            Length(max=255, message="Адреса має містити до 255 символів")
        ]
    )

    password = PasswordField(
        "Пароль",
        validators=[
            DataRequired(message="Введіть пароль"),
            Length(
                min=8,
                max=128,
                message="Пароль має містити від 8 до 128 символів"
            )
        ]
    )

    confirm_password = PasswordField(
        "Підтвердження пароля",
        validators=[
            DataRequired(message="Підтвердіть пароль"),
            EqualTo("password", message="Паролі не збігаються")
        ]
    )

    submit = SubmitField("Створити акаунт")


class LoginForm(FlaskForm):

    email = StringField(
        "Електронна пошта",
        validators=[
            DataRequired(message="Введіть електронну пошту"),
            Email(message="Некоректна електронна пошта"),
            Length(max=255, message="Адреса має містити до 255 символів")
        ]
    )

    password = PasswordField(
        "Пароль",
        validators=[
            DataRequired(message="Введіть пароль"),
            Length(max=128, message="Пароль має містити до 128 символів")
        ]
    )

    submit = SubmitField("Увійти")


class LogoutForm(FlaskForm):

    submit = SubmitField("Вийти")

class ForgotPasswordForm(FlaskForm):

    email = StringField(
        "Електронна пошта",
        validators=[
            DataRequired(message="Введіть електронну пошту"),
            Email(message="Некоректна електронна пошта"),
            Length(max=255, message="Адреса має містити до 255 символів")
        ]
    )

    submit = SubmitField("Надіслати посилання")


class ResetPasswordForm(FlaskForm):

    password = PasswordField(
        "Новий пароль",
        validators=[
            DataRequired(message="Введіть новий пароль"),
            Length(
                min=8,
                max=128,
                message="Пароль має містити від 8 до 128 символів"
            )
        ]
    )

    confirm_password = PasswordField(
        "Підтвердження пароля",
        validators=[
            DataRequired(message="Підтвердьте пароль"),
            EqualTo(
                "password",
                message="Паролі не збігаються"
            )
        ]
    )

    submit = SubmitField("Змінити пароль")
