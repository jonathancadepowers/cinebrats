"""Encrypted model fields.

``EncryptedTextField`` stores its value Fernet-encrypted at rest: plaintext in
Python, ciphertext in the database. The symmetric key comes from
``settings.FIELD_ENCRYPTION_KEY`` (sourced from an env var, never committed), so
a raw DB dump is useless without the key.

Ciphertext is non-deterministic (Fernet embeds a timestamp + IV), so these
fields can't be filtered or looked up by value — which is exactly right for
secrets like API keys, where you only ever read the whole value to use it.
"""
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import models


def _fernet():
    key = getattr(settings, "FIELD_ENCRYPTION_KEY", "")
    if not key:
        raise ImproperlyConfigured(
            "FIELD_ENCRYPTION_KEY is not set — generate one with "
            "`python -c \"from cryptography.fernet import Fernet; "
            "print(Fernet.generate_key().decode())\"` and put it in .env "
            "(and the Heroku config vars in prod)."
        )
    return Fernet(key.encode() if isinstance(key, str) else key)


class EncryptedTextField(models.TextField):
    """TextField whose DB value is Fernet-encrypted; the Python value is plain."""

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        if value in (None, ""):
            return value
        return _fernet().encrypt(value.encode()).decode()

    def from_db_value(self, value, expression, connection):
        if value in (None, ""):
            return value
        try:
            return _fernet().decrypt(value.encode()).decode()
        except InvalidToken:
            # Wrong/rotated key or corrupt ciphertext: fail soft (empty) rather
            # than crash a page render. The stored ciphertext is untouched.
            return ""
