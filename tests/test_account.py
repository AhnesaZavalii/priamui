"""Профіль, «Мої подорожі», редагування й видалення подорожі (тимчасова БД, пошта підмінена)."""

import io
import re
import unittest
from tempfile import TemporaryDirectory
from uuid import uuid4
from unittest.mock import patch

from werkzeug.security import check_password_hash, generate_password_hash

import tests.test_generation as base  # першим: налаштовує середовище застосунку
from models import User
from repositories import user_repository

PASSWORD = "example-passphrase"
NEW_PASSWORD = "another-passphrase"


class AccountTests(base.GenerationTests):
    def setUp(self):
        super().setUp()
        # Справжні користувачі з відомим паролем і перевіркою сесії через БД, як у робочому застосунку.
        self.enterContext(patch("repositories.user_repository.get_connection", self.connect))
        self.lookup.side_effect = user_repository.get_user_by_id
        self.mail = self.enterContext(patch("routes.profile.send_email_change_email"))
        self.enterContext(patch("services.login_attempts._attempts", {}))
        self.enterContext(patch.object(base.app, "instance_path", self.enterContext(TemporaryDirectory())))

    def login(self):
        with self.connect() as conn:
            row = conn.execute("""
                INSERT INTO users(name,email,password_hash,is_verified) VALUES ('Test',%s,%s,true)
                RETURNING id,name,email,password_hash,is_verified
            """, (f"{uuid4().hex}@example.com", generate_password_hash(PASSWORD))).fetchone()
        self.user = User(**row)
        self.lookup.return_value = self.user
        with self.client.session_transaction() as session:
            session["_user_id"] = self.user.get_id()
        self.csrf = self.client.get("/trips/new").json["csrf_token"]

    def row(self, user_id):
        with self.connect() as conn:
            return conn.execute("SELECT * FROM users WHERE id=%s", (user_id,)).fetchone()

    def post(self, path, **data):
        return self.client.post(path, data={"csrf_token": self.csrf, **data})

    # ---- профіль
    def test_profile_page_requires_login_and_shows_forms(self):
        anonymous = self.client.__class__(self.client.application, self.client.response_wrapper)
        self.assertEqual(anonymous.get("/profile").status_code, 302)
        page = self.client.get("/profile").get_data(as_text=True)
        for text in ("Мій профіль", "Ім’я", "Електронна пошта", "Пароль"):
            self.assertIn(text, page)

    def test_name_change_is_saved_and_validated(self):
        self.assertEqual(self.post("/profile/name", name="Олена").status_code, 302)
        self.assertEqual(self.row(self.user.id)["name"], "Олена")
        self.assertEqual(self.post("/profile/name", name=" ").status_code, 400)
        self.assertEqual(self.row(self.user.id)["name"], "Олена")
        self.assertEqual(self.client.post("/profile/name", data={"name": "Без токена"}).status_code, 400)

    def test_password_change_needs_current_password_and_revokes_other_sessions(self):
        old_hash = self.row(self.user.id)["password_hash"]
        other = self.client.application.test_client()
        with other.session_transaction() as session:
            session["_user_id"] = self.user.get_id()
        wrong = self.post("/profile/password", current_password="wrong-password", password=NEW_PASSWORD,
                          confirm_password=NEW_PASSWORD)
        self.assertEqual(wrong.status_code, 400)
        self.assertEqual(self.row(self.user.id)["password_hash"], old_hash)
        mismatch = self.post("/profile/password", current_password=PASSWORD, password=NEW_PASSWORD,
                             confirm_password="different-password")
        self.assertEqual(mismatch.status_code, 400)
        done = self.post("/profile/password", current_password=PASSWORD, password=NEW_PASSWORD,
                         confirm_password=NEW_PASSWORD)
        self.assertEqual(done.status_code, 302)
        saved = self.row(self.user.id)
        self.assertTrue(check_password_hash(saved["password_hash"], NEW_PASSWORD))
        self.assertEqual(self.client.get("/profile").status_code, 200)  # поточна сесія оновлена
        self.assertEqual(other.get("/profile").status_code, 302)  # стара сесія недійсна

    def upload_avatar(self, data, csrf=True):
        fields = {"avatar": (io.BytesIO(data), "avatar.jpg", "image/jpeg")}
        if csrf:
            fields["csrf_token"] = self.csrf
        return self.client.post("/profile/avatar", data=fields, content_type="multipart/form-data")

    def test_avatar_upload_is_validated_served_to_owner_and_removable(self):
        jpeg = b"\xff\xd8\xff\xe0" + b"0" * 500 + b"\xff\xd9"
        self.assertEqual(self.client.get("/profile/avatar").status_code, 404)
        self.assertEqual(self.upload_avatar(jpeg, csrf=False).status_code, 400)
        png = self.upload_avatar(b"\x89PNG\r\n\x1a\n" + b"0" * 100)
        self.assertEqual(png.status_code, 400)
        self.assertRegex(png.get_data(as_text=True), r'id="dialog-avatar"[^>]*data-open')
        self.assertEqual(self.upload_avatar(b"\xff\xd8\xff" + b"0" * 400_000 + b"\xff\xd9").status_code, 413)
        self.assertEqual(self.client.get("/profile/avatar").status_code, 404)
        self.assertEqual(self.upload_avatar(jpeg).status_code, 302)
        shown = self.client.get("/profile/avatar")
        self.assertEqual((shown.status_code, shown.mimetype, shown.data), (200, "image/jpeg", jpeg))
        self.assertEqual(shown.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("/profile/avatar?v=", self.client.get("/profile").get_data(as_text=True))
        self.assertEqual(self.client.application.test_client().get("/profile/avatar").status_code, 302)
        self.assertEqual(self.client.post("/profile/avatar/delete").status_code, 400)  # без CSRF
        self.assertEqual(self.post("/profile/avatar/delete").status_code, 302)
        self.assertEqual(self.client.get("/profile/avatar").status_code, 404)

    def test_profile_errors_reopen_the_matching_dialog(self):
        page = self.client.get("/profile").get_data(as_text=True)
        self.assertNotIn("data-open>", page)  # вікна закриті, постійних форм немає
        wrong = self.post("/profile/password", current_password="wrong-password", password=NEW_PASSWORD,
                          confirm_password=NEW_PASSWORD).get_data(as_text=True)
        self.assertIn('id="dialog-password"', wrong)
        self.assertRegex(wrong, r'id="dialog-password"[^>]*data-open')
        self.assertNotRegex(wrong, r'id="dialog-name"[^>]*data-open')
        self.assertIn("Поточний пароль неправильний", wrong)
        self.assertIn("Підтверджено", wrong)

    def test_email_change_requires_password_and_confirmation_link(self):
        email = self.row(self.user.id)["email"]
        bad = self.post("/profile/email", email="new@example.com", email_password="wrong-password")
        self.assertEqual(bad.status_code, 400)
        self.mail.assert_not_called()
        taken = self.post("/profile/email", email=email, email_password=PASSWORD)
        self.assertEqual(taken.status_code, 400)
        ok = self.post("/profile/email", email="New@Example.com", email_password=PASSWORD)
        self.assertEqual(ok.status_code, 302)
        self.assertEqual(self.mail.call_args.args[1], "new@example.com")
        self.assertEqual(self.row(self.user.id)["email"], email)  # до підтвердження діє стара адреса
        # Повторне надсилання одразу відхиляється інтервалом.
        again = self.post("/profile/email", email="third@example.com", email_password=PASSWORD)
        self.assertEqual(again.status_code, 429)

        from services.token_service import generate_email_change_token
        token = generate_email_change_token(self.user, "new@example.com")
        page = self.client.get(f"/profile/confirm-email/{token}")
        self.assertIn("new@example.com", page.get_data(as_text=True))
        self.assertEqual(self.row(self.user.id)["email"], email)  # GET нічого не змінює
        self.assertEqual(self.post(f"/profile/confirm-email/{token}").status_code, 302)
        self.assertEqual(self.row(self.user.id)["email"], "new@example.com")
        self.assertTrue(self.row(self.user.id)["is_verified"])
        # Те саме посилання вже недійсне: стара адреса змінилась.
        self.post(f"/profile/confirm-email/{token}")
        self.assertEqual(self.row(self.user.id)["email"], "new@example.com")

    def test_email_confirmation_link_is_useless_for_another_account(self):
        from services.token_service import generate_email_change_token
        token = generate_email_change_token(self.user, "stolen@example.com")
        owner_email = self.row(self.user.id)["email"]
        self.login()  # інший користувач
        self.post(f"/profile/confirm-email/{token}")
        self.assertEqual(self.row(self.user.id)["email"] != "stolen@example.com", True)
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM users WHERE email='stolen@example.com'").fetchone()["n"], 0)
        self.assertTrue(owner_email)

    # ---- мої подорожі
    def test_empty_state_then_cards_only_for_own_trips(self):
        page = self.client.get("/trips").get_data(as_text=True)
        self.assertIn("Валізи ще порожні?", page)
        self.assertIn("Створити першу подорож", page)
        self.create()
        page = self.client.get("/trips").get_data(as_text=True)
        self.assertNotIn("Валізи ще порожні?", page)
        for text in ("Париж", "3 дні", "турист", "Відкрити", "Редагувати", "Видалити"):
            self.assertIn(text, page)
        trip_id = self.trip_id
        self.login()
        self.assertIn("Валізи ще порожні?", self.client.get("/trips").get_data(as_text=True))
        self.assertEqual(self.client.get(f"/trips/{trip_id}/edit").status_code, 404)

    def test_delete_needs_post_csrf_and_ownership(self):
        self.create()
        trip_id = self.trip_id
        self.assertEqual(self.client.get(f"/trips/{trip_id}/delete").status_code, 405)
        self.assertEqual(self.client.post(f"/trips/{trip_id}/delete").status_code, 400)
        owner = self.user
        self.login()
        self.assertEqual(self.post(f"/trips/{trip_id}/delete").status_code, 404)
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM trips WHERE id=%s", (trip_id,)).fetchone()["n"], 1)
        with self.client.session_transaction() as session:
            session["_user_id"] = owner.get_id()
        self.assertEqual(self.post(f"/trips/{trip_id}/delete").status_code, 303)
        with self.connect() as conn:
            for table in ("trips", "trip_places", "trip_plan_results", "travelers"):
                column = "id" if table == "trips" else "trip_id"
                self.assertEqual(conn.execute(f"SELECT count(*) AS n FROM {table} WHERE {column}=%s", (trip_id,)).fetchone()["n"], 0)

    # ---- редагування
    def test_edit_form_is_prefilled_and_update_replaces_plan_in_place(self):
        self.create(budget="1000")
        trip_id = self.trip_id
        page = self.client.get(f"/trips/{trip_id}/edit").get_data(as_text=True)
        self.assertIn("data-edit=", page)
        self.assertIn("Редагування подорожі", page)
        self.assertIn(f"/trips/{trip_id}/update", page)
        first_attempt = self.result()["attempt_id"]
        form = self.form.copy()
        form["budget"] = "2500"
        form["csrf_token"] = self.csrf
        response = self.client.post(f"/trips/{trip_id}/update", data=form)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.json["id"], trip_id)
        for key in ("status_url", "result_url", "retry_url", "summary_url"):
            self.assertIn(key, response.json)
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM trips WHERE user_id=%s", (self.user.id,)).fetchone()["n"], 1)
            self.assertEqual(str(conn.execute("SELECT budget FROM trips WHERE id=%s", (trip_id,)).fetchone()["budget"]), "2500.00")
        result = self.result()
        self.assertIn(result["status"], ("completed", "partial"))
        self.assertNotEqual(result["attempt_id"], first_attempt)
        self.assertTrue(result["visits"])

    def test_update_is_validated_and_limited_to_the_owner(self):
        self.create()
        trip_id = self.trip_id
        form = self.form.copy()
        form["budget"] = "-5"
        form["csrf_token"] = self.csrf
        self.assertEqual(self.client.post(f"/trips/{trip_id}/update", data=form).status_code, 400)
        form["budget"] = "900"
        self.login()
        form["csrf_token"] = self.csrf
        self.assertEqual(self.client.post(f"/trips/{trip_id}/update", data=form).status_code, 404)

    def test_update_is_refused_while_planning_is_running(self):
        self.create()
        holder = self.connect()  # сесійне блокування діє, доки відкрите це підключення
        self.addCleanup(holder.close)
        holder.execute("UPDATE trip_plan_results SET status='running' WHERE trip_id=%s", (self.trip_id,))
        holder.commit()
        holder.execute("SELECT pg_advisory_lock(81755, %s)", (self.trip_id,))
        form = self.form.copy()
        form["csrf_token"] = self.csrf
        response = self.client.post(f"/trips/{self.trip_id}/update", data=form)
        self.assertEqual(response.status_code, 409)

    def test_status_reports_real_stage_code(self):
        self.create()
        data = self.client.get(f"/trips/{self.trip_id}/status").json
        self.assertEqual(data["stage_code"], "done")
        self.assertTrue(data["saved"])
        self.assertTrue(re.fullmatch(r"[0-9a-f-]{36}", data["attempt"]))


for _name in dir(base.GenerationTests):
    if _name.startswith("test"):
        setattr(AccountTests, _name, None)
