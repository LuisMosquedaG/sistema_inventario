import base64
import hashlib
import json

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db import models

_ENC_PREFIX = 'enc::'


def _get_fernet():
    raw_key = getattr(settings, 'FIELD_ENCRYPTION_KEY', None)
    if raw_key:
        if isinstance(raw_key, str):
            raw_key = raw_key.encode('utf-8')
        return Fernet(raw_key)
    secret = (getattr(settings, 'SECRET_KEY', '') or 'default-fallback-secret').encode('utf-8')
    digest = hashlib.sha256(b'empleado-field-enc::' + secret).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_value(value):
    if value is None or value == '':
        return value
    text = str(value)
    if text.startswith(_ENC_PREFIX):
        return text
    token = _get_fernet().encrypt(text.encode('utf-8')).decode('ascii')
    return f'{_ENC_PREFIX}{token}'


def decrypt_value(value):
    if value is None or value == '':
        return value
    if not isinstance(value, str):
        return value
    if not value.startswith(_ENC_PREFIX):
        return value
    token = value[len(_ENC_PREFIX):].encode('ascii')
    try:
        return _get_fernet().decrypt(token).decode('utf-8')
    except (InvalidToken, ValueError):
        return ''


class EncryptedTextField(models.TextField):
    """TextField cifrado transparentemente con Fernet (AES-128-CBC + HMAC-SHA256)."""

    def from_db_value(self, value, expression, connection):
        return decrypt_value(value)

    def to_python(self, value):
        return decrypt_value(value)

    def get_prep_value(self, value):
        val = super().get_prep_value(value)
        if val is None or val == '':
            return val
        return encrypt_value(val)


class EncryptedJSONField(models.TextField):
    """Almacena estructuras JSON (ej. descriptor facial 128-D) cifradas con Fernet en BD."""

    def from_db_value(self, value, expression, connection):
        return self._decode(value)

    def to_python(self, value):
        return self._decode(value)

    def _decode(self, value):
        if value is None or value == '':
            return None
        if isinstance(value, (list, dict)):
            return value
        plain = decrypt_value(value)
        if not plain:
            return None
        if isinstance(plain, (list, dict)):
            return plain
        try:
            return json.loads(plain)
        except (TypeError, ValueError):
            return None

    def get_prep_value(self, value):
        if value is None or value == '':
            return None
        if isinstance(value, str):
            if value.startswith(_ENC_PREFIX):
                return value
            raw_json = value
        else:
            raw_json = json.dumps(value)
        return encrypt_value(raw_json)
