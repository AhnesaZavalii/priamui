from flask_login import UserMixin
from services.token_service import password_fingerprint

class User(UserMixin):

    def __init__(
        self,
        id,
        name,
        email,
        password_hash,
        is_verified=False,
        verified_at=None
    ):
        self.id = id
        self.name = name
        self.email = email
        self.password_hash = password_hash
        self.is_verified = is_verified
        self.verified_at = verified_at

    # Ідентифікатор сесії, прив'язаний до поточного пароля
    def get_id(self):
        fingerprint = password_fingerprint(
            self.password_hash
        )

        return f"{self.id}:{fingerprint}"