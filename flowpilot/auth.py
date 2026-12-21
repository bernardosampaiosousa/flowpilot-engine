import hashlib
import hmac
import secrets

PASSWORD_ROUNDS = 600_000
SESSION_SECONDS = 8 * 60 * 60
# Use a dummy salt for unknown accounts so login still performs the hash.
DUMMY_HASH = '00' * 16 + ':' + '00' * 32


def password_digest(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, PASSWORD_ROUNDS)


def hash_password(password):
    salt = secrets.token_bytes(16)
    return salt.hex() + ':' + password_digest(password, salt).hex()


def verify_password(password, stored):
    salt, expected = (stored or DUMMY_HASH).split(':')
    digest = password_digest(password, bytes.fromhex(salt))
    matches = hmac.compare_digest(digest, bytes.fromhex(expected))
    return stored is not None and matches


def session_token():
    return secrets.token_urlsafe(32)


def token_hash(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()
