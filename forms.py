from flask_wtf import FlaskForm
from wtforms import StringField, PasswordField, SubmitField
from wtforms.validators import DataRequired, Email, Length, EqualTo


# Форма реєстрації
class RegisterForm(FlaskForm):

    name = StringField(
        "Ім'я",
        validators=[
            DataRequired(message="Введіть своє ім'я"),
            Length(min=2, max=100)
        ]
    )

    email = StringField(
        "Електронна пошта",
        validators=[
            DataRequired(message="Введіть електронну пошту"),
            Email(message="Некоректна електронна пошта"),
            Length(max=255)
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


# Форма входу
class LoginForm(FlaskForm):

    email = StringField(
        "Електронна пошта",
        validators=[
            DataRequired(message="Введіть електронну пошту"),
            Email(message="Некоректна електронна пошта"),
            Length(max=255)
        ]
    )

    password = PasswordField(
        "Пароль",
        validators=[
            DataRequired(message="Введіть пароль"),
            Length(max=128)
        ]
    )

    submit = SubmitField("Увійти")


# Форма виходу з акаунта
class LogoutForm(FlaskForm):

    submit = SubmitField("Вийти")

# Форма запиту на відновлення пароля
class ForgotPasswordForm(FlaskForm):

    email = StringField(
        "Електронна пошта",
        validators=[
            DataRequired(message="Введіть електронну пошту"),
            Email(message="Некоректна електронна пошта"),
            Length(max=255)
        ]
    )

    submit = SubmitField("Надіслати посилання")


# Форма створення нового пароля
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