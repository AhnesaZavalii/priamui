from datetime import date
from decimal import Decimal

from flask_wtf import FlaskForm
from wtforms import (
    BooleanField, DateField, DecimalField, IntegerField, PasswordField, RadioField,
    SelectChoice, SelectField, SelectMultipleField, StringField, SubmitField,
)
from wtforms.i18n import get_translations
from wtforms.validators import DataRequired, Email, EqualTo, InputRequired, Length, NumberRange, Optional, ValidationError

from trip_models import DEFAULT_TRAVEL_PACE, TRAVEL_PACES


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


class ProfileNameForm(FlaskForm):

    name = StringField(
        "Ім'я",
        validators=[
            DataRequired(message="Введіть своє ім'я"),
            Length(min=2, max=100, message="Ім’я має містити від 2 до 100 символів")
        ]
    )

    submit = SubmitField("Зберегти ім’я")


class ProfileEmailForm(FlaskForm):

    email = StringField(
        "Нова електронна пошта",
        validators=[
            DataRequired(message="Введіть нову електронну пошту"),
            Email(message="Некоректна електронна пошта"),
            Length(max=255, message="Адреса має містити до 255 символів")
        ]
    )

    email_password = PasswordField(
        "Поточний пароль",
        validators=[
            DataRequired(message="Введіть поточний пароль"),
            Length(max=128, message="Пароль має містити до 128 символів")
        ]
    )

    submit = SubmitField("Надіслати лист для підтвердження")


class ProfilePasswordForm(FlaskForm):

    current_password = PasswordField(
        "Поточний пароль",
        validators=[
            DataRequired(message="Введіть поточний пароль"),
            Length(max=128, message="Пароль має містити до 128 символів")
        ]
    )

    password = PasswordField(
        "Новий пароль",
        validators=[
            DataRequired(message="Введіть новий пароль"),
            Length(min=8, max=128, message="Пароль має містити від 8 до 128 символів")
        ]
    )

    confirm_password = PasswordField(
        "Підтвердження нового пароля",
        validators=[
            DataRequired(message="Підтвердьте новий пароль"),
            EqualTo("password", message="Паролі не збігаються")
        ]
    )

    submit = SubmitField("Змінити пароль")


CURRENCIES = ("UAH", "EUR", "USD", "GBP", "PLN", "CZK", "CHF")
TRANSPORT_TYPES = ("flight", "bus", "train")
MAX_TRAVELERS = 20
MAX_TRIP_DAYS = 30
MAX_TRIP_BUDGET = Decimal("9999999999.99")


class TripForm(FlaskForm):
    class Meta(FlaskForm.Meta):
        def get_translations(self, form):
            return get_translations(("uk",))

    country_id = IntegerField("Країна", validators=[InputRequired(), NumberRange(1, 2_147_483_647)])
    city_id = IntegerField("Місто", validators=[InputRequired(), NumberRange(1, 2_147_483_647)])
    start_date = DateField("Дата початку", validators=[InputRequired()])
    end_date = DateField("Дата завершення", validators=[InputRequired()])
    adults = IntegerField("Дорослі", validators=[InputRequired(), NumberRange(1, MAX_TRAVELERS)])
    children = IntegerField("Діти", default=0, validators=[Optional(), NumberRange(0, MAX_TRAVELERS - 1)])
    child_ages = SelectMultipleField("Вік дітей", coerce=int, validate_choice=False)
    has_pets = BooleanField("Домашні тварини")
    budget = DecimalField("Бюджет", validators=[InputRequired()])
    currency = SelectField("Валюта", choices=[SelectChoice(code, code) for code in CURRENCIES])
    travel_pace = RadioField("Темп подорожі", default=DEFAULT_TRAVEL_PACE,
                             choices=[SelectChoice(option.code, option.label) for option in TRAVEL_PACES.values()])
    need_accommodation = BooleanField("Пошук житла")
    rooms_count = IntegerField("Кількість кімнат", validators=[Optional(), NumberRange(1, 2_147_483_647)])
    need_transport = BooleanField("Пошук транспорту")
    transport_types = SelectMultipleField(
        "Види транспорту", choices=[SelectChoice(kind, kind) for kind in TRANSPORT_TYPES],
        validators=[Length(max=len(TRANSPORT_TYPES))],
    )
    departure_country_id = IntegerField(
        "Країна відправлення", validators=[Optional(), NumberRange(1, 2_147_483_647)]
    )
    departure_city_id = IntegerField(
        "Місто відправлення", validators=[Optional(), NumberRange(1, 2_147_483_647)]
    )
    category_ids = SelectMultipleField("Інтереси", choices=[], coerce=int, validators=[Length(max=11)])

    @property
    def days(self):
        if self.start_date.data is not None and self.end_date.data is not None:
            return (self.end_date.data - self.start_date.data).days + 1
        return None

    def validate_start_date(self, field):
        if field.data is not None and field.data < date.today():
            raise ValidationError("Дата початку не може бути в минулому.")

    def validate_end_date(self, field):
        days = self.days
        if days is not None and not 1 <= days <= MAX_TRIP_DAYS:
            raise ValidationError(f"Подорож має тривати від 1 до {MAX_TRIP_DAYS} днів.")

    def validate_child_ages(self, field):
        ages = field.data or []
        if len(ages) != (self.children.data or 0) or any(not 0 <= age <= 17 for age in ages):
            raise ValidationError("Вкажіть вік від 0 до 17 років для кожної дитини.")

    def validate_budget(self, field):
        value = field.data
        if (value is None or not value.is_finite()
                or not 0 < value <= MAX_TRIP_BUDGET or value.as_tuple().exponent < -2):
            raise ValidationError("Вкажіть додатний бюджет із точністю до двох знаків після коми.")

    def validate_need_accommodation(self, field):
        if field.data and self.days == 1:
            raise ValidationError("Для одноденної подорожі пошук житла недоступний.")

    def validate_need_transport(self, field):
        if field.data and not self.transport_types.data:
            raise ValidationError("Виберіть щонайменше один вид транспорту.")

    def validate(self, extra_validators=None):
        super().validate(extra_validators)
        required_fields = []
        if self.need_accommodation.data:
            required_fields.append(self.rooms_count)
        if self.need_transport.data:
            required_fields.extend((self.departure_country_id, self.departure_city_id))
        for field in required_fields:
            if field.data is None and not field.errors:
                field.errors.append("Заповніть це поле.")

        if (self.adults.data is not None and self.adults.data + (self.children.data or 0) > MAX_TRAVELERS
                and not self.children.errors):
            self.children.errors.append(f"У подорожі може бути до {MAX_TRAVELERS} мандрівників.")
        return not self.errors


class AvatarForm(FlaskForm):
    """Лише захист CSRF: сам файл читається з request.files."""
