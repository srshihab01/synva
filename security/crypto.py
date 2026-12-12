import hashlib
import hmac
import secrets
import time

from core import config


def _secret_bytes() -> bytes:
    raw = config.WEBHOOK_SECRET or config.BOT_TOKEN or "synva-vault-secret"
    return raw.encode("utf-8")


_PBKDF2_ITERATIONS = 200_000


def _legacy_hash(vault_id: str, password: str) -> str:
    """Original scheme (single SHA-256). Kept ONLY to verify hashes created before the upgrade."""
    return hashlib.sha256(f"{vault_id}:{password}".encode("utf-8")).hexdigest()


def hash_vault_password(vault_id: str, password: str) -> str:
    """Salted PBKDF2-HMAC-SHA256: ``pbkdf2$<iterations>$<salt>$<digest>``."""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", f"{vault_id}:{password}".encode("utf-8"), bytes.fromhex(salt), _PBKDF2_ITERATIONS)
    return f"pbkdf2${_PBKDF2_ITERATIONS}${salt}${digest.hex()}"


def verify_vault_password(vault_id: str, password: str, stored_hash: str) -> bool:
    """Verify new PBKDF2 hashes and legacy SHA-256 hashes (existing vaults keep working)."""
    if not stored_hash:
        return False
    if stored_hash.startswith("pbkdf2$"):
        try:
            _, iters, salt, digest = stored_hash.split("$")
            cand = hashlib.pbkdf2_hmac("sha256", f"{vault_id}:{password}".encode("utf-8"), bytes.fromhex(salt), int(iters))
            return hmac.compare_digest(cand.hex(), digest)
        except (ValueError, TypeError):
            return False
    return hmac.compare_digest(_legacy_hash(vault_id, password), stored_hash)


def sign_value(payload: str) -> str:
    sig = hmac.new(_secret_bytes(), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    return f"{payload}.{sig}"


def verify_signed(token: str) -> str:
    if not token or "." not in token:
        return ""
    payload, sig = token.rsplit(".", 1)
    expected = hmac.new(_secret_bytes(), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    if hmac.compare_digest(sig, expected):
        return payload
    return ""


def make_stream_token(filename: str, vault_id: str, ttl: int = 900) -> str:
    exp = int(time.time()) + ttl
    return sign_value(f"{filename}|{vault_id}|{exp}")


def verify_stream_token(token: str, filename: str, vault_id: str) -> bool:
    payload = verify_signed(token)
    if not payload:
        return False
    parts = payload.split("|")
    if len(parts) != 3:
        return False
    fn, vid, exp_str = parts
    if fn != filename or vid != vault_id:
        return False
    try:
        return int(exp_str) >= int(time.time())
    except Exception:
        return False


def make_cookie_token(kind: str, vault_id: str, ttl: int = 900) -> str:
    exp = int(time.time()) + ttl
    return sign_value(f"{kind}|{vault_id}|{exp}")


def verify_cookie_token(token: str, kind: str, vault_id: str) -> bool:
    payload = verify_signed(token)
    if not payload:
        return False
    parts = payload.split("|")
    if len(parts) != 3:
        return False
    k, vid, exp_str = parts
    if k != kind or vid != vault_id:
        return False
    try:
        return int(exp_str) >= int(time.time())
    except Exception:
        return False


def verify_webhook_secret(req_secret: str) -> bool:
    if not config.WEBHOOK_SECRET:
        return False  # fail closed: never accept unauthenticated webhook calls
    return hmac.compare_digest(str(req_secret or "").encode("utf-8"), config.WEBHOOK_SECRET.encode("utf-8"))