import os
import re
import runpy
import unittest
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from smtplib import SMTPException
from unittest.mock import patch

from psycopg import OperationalError
from werkzeug.security import check_password_hash, generate_password_hash

# Імпорт застосунку використовує лише вигадану конфігурацію.
with patch.dict(os.environ, {"SECRET_KEY": "unittest-only-key"}, clear=True):
    with patch("dotenv.load_dotenv"):
        from app import app
        from forms import LoginForm, RegisterForm
        from models import User
        from services import email_service, login_attempts, token_service


EMAIL = "traveler@example.com"
PASSWORD = "example-passphrase"
NEW_PASSWORD = "another-passphrase"


class AuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password_hash = generate_password_hash(PASSWORD)

    def setUp(self):
        self.enterContext(patch.dict(app.config, {
            "TESTING": True,
            "MAIL_SUPPRESS_SEND": True,
        }))
        self.enterContext(patch("services.login_attempts._attempts", login_attempts.OrderedDict()))
        self.enterContext(patch("db.psycopg.connect", side_effect=AssertionError("Unexpected database connection")))
        self.enterContext(patch("flask_mail.Mail.send", side_effect=AssertionError("Unexpected mail delivery")))
        self.client = app.test_client()
        self.user = User(42, "Мандрівник", EMAIL, self.password_hash, is_verified=True)

    def post(self, path, **data):
        page = self.client.get(path)
        csrf = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page.get_data(as_text=True))
        self.assertIsNotNone(csrf)
        return self.client.post(path, data={"csrf_token": csrf.group(1), **data})

    def sign_in_session(self):
        with self.client.session_transaction() as session:
            session["_user_id"] = self.user.get_id()

    def test_unknown_page_shows_branded_ukrainian_404(self):
        response = self.client.get("/no-such-page")
        self.assertEqual(response.status_code, 404)
        page = response.get_data(as_text=True)
        self.assertIn("Такої сторінки немає.", page)
        self.assertIn("На головну", page)
        self.assertNotIn("Not Found", page)

    def test_registration_form(self):
        with app.test_request_context(method="POST", data={
            "name": "Мандрівник", "email": EMAIL,
            "password": PASSWORD, "confirm_password": PASSWORD,
        }):
            self.assertTrue(RegisterForm(meta={"csrf": False}).validate())
        with app.test_request_context(method="POST", data={
            "name": " ", "email": "invalid", "password": "short",
            "confirm_password": "different",
        }):
            form = RegisterForm(meta={"csrf": False})
            self.assertFalse(form.validate())
            self.assertEqual(set(form.errors), {"name", "email", "password", "confirm_password"})

    def test_login_form(self):
        for email, password, valid in ((EMAIL, PASSWORD, True), ("invalid", "", False)):
            with self.subTest(valid=valid), app.test_request_context(
                method="POST", data={"email": email, "password": password}
            ):
                self.assertEqual(LoginForm(meta={"csrf": False}).validate(), valid)

    def test_password_hash(self):
        self.assertNotEqual(self.password_hash, PASSWORD)
        self.assertTrue(check_password_hash(self.password_hash, PASSWORD))
        self.assertFalse(check_password_hash(self.password_hash, NEW_PASSWORD))

    def test_verification_token(self):
        token = token_service.generate_verification_token(self.user)
        self.assertEqual(token_service.verify_email_token(token), {"user_id": 42, "email": EMAIL})

    def test_expired_damaged_and_wrong_type_tokens(self):
        for generate, verify, other_verify, ttl in (
            (token_service.generate_verification_token, token_service.verify_email_token,
             token_service.verify_reset_token, 86400),
            (token_service.generate_reset_token, token_service.verify_reset_token,
             token_service.verify_email_token, 1800),
        ):
            with self.subTest(ttl=ttl), patch("itsdangerous.timed.time.time", return_value=100000) as clock:
                token = generate(self.user)
                self.assertIsNotNone(verify(token))
                self.assertIsNone(other_verify(token))
                self.assertIsNone(verify(token + ".invalid"))
                clock.return_value += ttl + 1
                self.assertIsNone(verify(token))

    def test_protected_home(self):
        self.assertIn("/login", self.client.get("/").location)
        self.sign_in_session()
        with patch("app.get_user_by_id", return_value=self.user):
            self.user.is_verified = False
            self.assertTrue(self.client.get("/").location.endswith("/verification-required"))
            self.user.is_verified = True
            self.assertEqual(self.client.get("/").status_code, 200)

    def test_old_session_is_rejected_after_password_change(self):
        self.sign_in_session()
        with patch("app.get_user_by_id", return_value=self.user):
            self.assertEqual(self.client.get("/").status_code, 200)
            self.user.password_hash = generate_password_hash(NEW_PASSWORD)
            self.assertIn("/login", self.client.get("/").location)

    def test_login_rejects_missing_csrf(self):
        with patch("routes.auth.get_user_by_email") as lookup:
            response = self.client.post("/login", data={"email": EMAIL, "password": PASSWORD})
        self.assertEqual(response.status_code, 400)
        lookup.assert_not_called()

    def test_startup_rejects_missing_secret_key(self):
        with patch("config.Config.SECRET_KEY", None):
            with self.assertRaisesRegex(RuntimeError, "SECRET_KEY"):
                runpy.run_module("app")

    def test_debug_is_disabled_with_default_configuration(self):
        self.assertFalse(app.debug)

    def test_manual_mail_script_is_safe_to_import(self):
        runpy.run_module("test_mail")

    def test_registration_stores_hash_and_queues_verification(self):
        self.user.is_verified = False
        with patch("routes.auth.get_user_by_email", return_value=None):
            with patch("routes.auth.create_user", return_value=self.user) as create:
                with patch("routes.auth.try_send_verification") as send:
                    response = self.post(
                        "/register", name="Мандрівник", email=EMAIL.upper(),
                        password=PASSWORD, confirm_password=PASSWORD,
                    )
        self.assertTrue(response.location.endswith("/verification-required"))
        name, email, password_hash = create.call_args.args
        self.assertEqual((name, email), ("Мандрівник", EMAIL))
        self.assertTrue(check_password_hash(password_hash, PASSWORD))
        send.assert_called_once_with(self.user)

    def test_verification_changes_state_only_on_valid_post(self):
        self.user.is_verified = False
        token = token_service.generate_verification_token(self.user)
        path = f"/verify-email/{token}"
        with patch("routes.auth.get_user_by_id", return_value=self.user):
            with patch("routes.auth.verify_user_email", return_value=True) as verify:
                self.assertEqual(self.client.get(path).status_code, 200)
                self.assertEqual(self.client.post(path).status_code, 400)
                verify.assert_not_called()
                self.assertEqual(self.post(path).status_code, 302)
                verify.assert_called_once_with(42, EMAIL)

    def test_verification_respects_reservation_and_handles_smtp_error(self):
        self.user.is_verified = False
        self.sign_in_session()

        def fail_delivery(user):
            self.assertEqual(user.id, self.user.id)
            raise SMTPException

        with patch("app.get_user_by_id", return_value=self.user):
            with patch("routes.auth.reserve_verification_email", side_effect=[True, False]):
                with patch("routes.auth.send_verification_email", side_effect=fail_delivery) as send:
                    for _ in range(2):
                        page = self.client.get("/verification-required")
                        csrf = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page.get_data(as_text=True))
                        self.assertIsNotNone(csrf)
                        response = self.client.post("/resend-verification", data={"csrf_token": csrf.group(1)})
                        self.assertTrue(response.location.endswith("/verification-required"))
        send.assert_called_once()

    def test_guest_verification_shows_one_success_message(self):
        self.user.is_verified = False
        token = token_service.generate_verification_token(self.user)
        with patch("routes.auth.get_user_by_id", return_value=self.user):
            with patch("routes.auth.verify_user_email", return_value=True):
                response = self.post(f"/verify-email/{token}")

        self.assertEqual(response.location, "/login")
        with self.client.session_transaction() as session:
            self.assertEqual(session.get("_flashes"), [
                ("success", "Пошту підтверджено! Тепер можете увійти у свій акаунт"),
            ])

    def test_account_emails_include_escaped_html_plain_text_and_inline_logo(self):
        self.user.name = "<b>Тест & перевірка</b>"
        for send_email, token_function, path, button, expiry in (
            (email_service.send_verification_email, "generate_verification_token",
             "verify-email", "Підтвердити пошту", "24 годин"),
            (email_service.send_password_reset_email, "generate_reset_token",
             "reset-password", "Відновити пароль", "30 хвилин"),
        ):
            with self.subTest(path=path), app.app_context():
                with patch.object(email_service.Config, "APP_URL", "https://example.com"):
                    with patch.object(email_service, token_function, return_value="sample-token"):
                        with patch.object(email_service, "send_message") as send:
                            send_email(self.user)

                send.assert_called_once()
                message = send.call_args.args[0]
                message.sender = "priamui@example.com"
                wire = BytesParser(policy=policy.default).parsebytes(message.as_bytes())
                plain = wire.get_body(("plain",)).get_content()
                html = wire.get_body(("html",)).get_content()
                logo = next(part for part in wire.walk() if part.get_content_type() == "image/png")
                url = f"https://example.com/{path}/sample-token"

                self.assertIn(url, plain)
                self.assertEqual(html.count(f'href="{url}"'), 2)
                self.assertIn(button, html)
                self.assertIn(expiry, plain)
                self.assertIn(expiry, html)
                self.assertIn("&lt;b&gt;Тест &amp; перевірка&lt;/b&gt;", html)
                self.assertNotIn(self.user.name, html)
                self.assertIn(f'src="cid:{logo["Content-ID"][1:-1]}"', html)
                self.assertEqual(logo.get_content_disposition(), "inline")
                self.assertTrue(logo.get_payload(decode=True).startswith(b"\x89PNG\r\n\x1a\n"))

    def test_verification_countdown_uses_remaining_server_cooldown(self):
        self.user.is_verified = False
        self.sign_in_session()
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with patch("app.get_user_by_id", return_value=self.user):
            with patch("routes.auth.datetime") as clock:
                clock.now.return_value = now
                for sent_at, remaining in (
                    (None, 0),
                    (now, 60),
                    (now - timedelta(seconds=25), 35),
                    (now - timedelta(seconds=61), 0),
                ):
                    with self.subTest(sent_at=sent_at):
                        self.user.verification_sent_at = sent_at
                        response = self.client.get("/verification-required")
                        self.assertEqual(response.status_code, 200)
                        self.assertIn(f'data-resend-seconds="{remaining}"', response.get_data(as_text=True))

    def test_login_rate_limit_and_expiration(self):
        with patch("services.login_attempts.monotonic", return_value=1000) as clock:
            with patch("routes.auth.get_user_by_email", return_value=self.user) as lookup:
                for _ in range(login_attempts.MAX_ATTEMPTS):
                    self.assertEqual(self.post("/login", email=EMAIL, password=NEW_PASSWORD).status_code, 200)
                self.assertEqual(self.post("/login", email=EMAIL, password=PASSWORD).status_code, 429)
                self.assertEqual(lookup.call_count, login_attempts.MAX_ATTEMPTS)
                clock.return_value += login_attempts.WINDOW_SECONDS
                response = self.post("/login", email=EMAIL, password=PASSWORD)
                self.assertTrue(response.location.endswith("/"))

    def test_login_database_error_is_generic_and_releases_attempt(self):
        with patch("routes.auth.get_user_by_email", side_effect=OperationalError):
            response = self.post("/login", email=EMAIL, password=PASSWORD)
        self.assertEqual(response.status_code, 503)
        self.assertFalse(login_attempts._attempts)

    def test_forgot_password_requests_mail_for_verified_user(self):
        with patch("routes.auth.get_user_by_email", return_value=self.user):
            with patch("routes.auth.reserve_password_reset_email", side_effect=[True, False]) as reserve:
                with patch("routes.auth.send_password_reset_email") as send:
                    for _ in range(2):
                        response = self.post("/forgot-password", email=EMAIL)
                        self.assertTrue(response.location.endswith("/login"))
        self.assertEqual(reserve.call_count, 2)
        send.assert_called_once_with(self.user)

    def test_forgot_password_responses_are_generic(self):
        self.user.is_verified = False
        messages = []
        for user in (None, self.user):
            with patch("routes.auth.get_user_by_email", return_value=user):
                with patch("routes.auth.reserve_password_reset_email") as reserve:
                    self.post("/forgot-password", email=EMAIL)
                    reserve.assert_not_called()
            with self.client.session_transaction() as session:
                messages.append(session.pop("_flashes"))
        self.assertEqual(messages[0], messages[1])

    def test_forgot_password_handles_smtp_failure(self):
        with patch("routes.auth.get_user_by_email", return_value=self.user):
            with patch("routes.auth.reserve_password_reset_email", return_value=True):
                with patch("routes.auth.send_password_reset_email", side_effect=SMTPException):
                    response = self.post("/forgot-password", email=EMAIL)
        self.assertTrue(response.location.endswith("/login"))

    def test_password_reset_changes_hash_ends_session_and_invalidates_link(self):
        self.sign_in_session()
        token = token_service.generate_reset_token(self.user)
        path = f"/reset-password/{token}"

        def update(user_id, email, old_hash, new_hash):
            self.assertEqual((user_id, email, old_hash), (42, EMAIL, self.password_hash))
            self.assertTrue(check_password_hash(new_hash, NEW_PASSWORD))
            self.user.password_hash = new_hash
            return True

        with patch("app.get_user_by_id", return_value=self.user):
            with patch("routes.auth.get_user_by_id", return_value=self.user):
                with patch("routes.auth.update_user_password", side_effect=update) as save:
                    response = self.post(path, password=NEW_PASSWORD, confirm_password=NEW_PASSWORD)
                    self.assertTrue(response.location.endswith("/login"))
                    self.assertTrue(self.client.get(path).location.endswith("/forgot-password"))
                    save.assert_called_once()
        with self.client.session_transaction() as session:
            self.assertNotIn("_user_id", session)

    def test_reset_rejects_invalid_token_and_concurrent_update(self):
        self.assertTrue(self.client.get("/reset-password/invalid").location.endswith("/forgot-password"))
        token = token_service.generate_reset_token(self.user)
        with patch("routes.auth.get_user_by_id", return_value=self.user):
            with patch("routes.auth.update_user_password", return_value=False) as save:
                response = self.post(f"/reset-password/{token}", password=NEW_PASSWORD, confirm_password=NEW_PASSWORD)
        self.assertTrue(response.location.endswith("/forgot-password"))
        save.assert_called_once()
