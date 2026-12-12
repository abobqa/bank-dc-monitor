import hashlib, hmac, secrets, os
from cryptography.fernet import Fernet
from .db import ROOT

def local_secret(name, generator):
    path = ROOT / name
    if not path.exists():
        try:
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as f:
                f.write(generator())
        except FileExistsError:
            pass
    return path.read_bytes()

def hash_password(password):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 600_000).hex()
    return f'{salt}${digest}'

def verify_password(password, encoded):
    try:
        salt, expected = encoded.split('$')
        actual = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 600_000).hex()
        return hmac.compare_digest(expected, actual)
    except (ValueError, TypeError):
        return False

SESSION_KEY = local_secret('session.key', lambda: secrets.token_hex(32).encode()).decode()
CIPHER = Fernet(local_secret('backup.key', Fernet.generate_key))
