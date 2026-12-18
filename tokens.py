import base64
import hashlib
import hmac
import secrets
import struct

import config

TOKEN_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
TOKEN_LEN = 36
RAW_LEN = 27  # nonce(6B) + ct(13B) + tag(8B)

_SECRET_KEY = hashlib.sha256(config.TOKEN_SECRET_SOURCE.encode("utf-8")).digest()


def encode_video_token(chat_id: int, msg_id: int, use_channel: bool = False) -> str:
    """Encode (chat_id, msg_id, role) jadi token acak 36 karakter anti-tebak."""
    flags = config.ROLE_FLAG | (0x02 if use_channel else 0x00)
    pt = struct.pack(">BqI", flags, int(chat_id), int(msg_id))
    nonce = secrets.token_bytes(6)
    ks = hmac.new(_SECRET_KEY, config.ENC_DOMAIN + nonce, hashlib.sha256).digest()[:13]
    ct = bytes(a ^ b for a, b in zip(pt, ks))
    tag = hmac.new(_SECRET_KEY, config.MAC_DOMAIN + nonce + ct, hashlib.sha256).digest()[:8]
    return base64.urlsafe_b64encode(nonce + ct + tag).decode("ascii")


def decode_video_token(token: str):
    """Decode token & validasi HMAC + role bot. Return dict atau None jika tidak valid."""
    t = (token or "").strip()
    if len(t) != TOKEN_LEN or any(ch not in TOKEN_CHARS for ch in t):
        return None
    try:
        raw = base64.urlsafe_b64decode(t.encode("ascii"))
    except Exception:
        return None
    if len(raw) != RAW_LEN:
        return None
    nonce, ct, tag = raw[:6], raw[6:19], raw[19:27]
    expected_tag = hmac.new(_SECRET_KEY, config.MAC_DOMAIN + nonce + ct, hashlib.sha256).digest()[:8]
    if not hmac.compare_digest(tag, expected_tag):
        return None
    ks = hmac.new(_SECRET_KEY, config.ENC_DOMAIN + nonce, hashlib.sha256).digest()[:13]
    pt = bytes(a ^ b for a, b in zip(ct, ks))
    flags, chat_id, msg_id = struct.unpack(">BqI", pt)
    if (flags & 0xFC) != 0 or (flags & 0x01) != config.ROLE_FLAG or msg_id <= 0 or chat_id == 0:
        return None
    return {
        "chat_id": chat_id,
        "msg_id": msg_id,
        "use_channel": bool(flags & 0x02),
    }


def make_webhook_path() -> str:
    return hmac.new(_SECRET_KEY, b"webhook-path", hashlib.sha256).hexdigest()[:24]


def get_webhook_secret_token() -> str:
    if config.WEBHOOK_SECRET:
        return config.WEBHOOK_SECRET
    return hmac.new(_SECRET_KEY, b"webhook-header", hashlib.sha256).hexdigest()[:32]
