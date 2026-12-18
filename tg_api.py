import threading
import time

import requests
from requests.adapters import HTTPAdapter

import config


class TelegramAPIError(Exception):
    def __init__(self, code: int, description: str):
        super().__init__(f"[{code}] {description}")
        self.code = code
        self.description = description


shutdown_event = threading.Event()
_thread_local = threading.local()


def get_http_session() -> requests.Session:
    sess = getattr(_thread_local, "session", None)
    if sess is None:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=8, pool_maxsize=8)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        _thread_local.session = sess
    return sess


def tg_api(method, payload=None, retries=3, connect_timeout=10, read_timeout=35):
    url = f"{config.API_BASE}/{method}"
    sess = get_http_session()

    for attempt in range(retries):
        try:
            resp = sess.post(
                url,
                json=payload or {},
                timeout=(connect_timeout, read_timeout),
            )
            try:
                body = resp.json()
            except Exception:
                body = {}

            if resp.status_code == 200 and body.get("ok"):
                return body.get("result")

            code = body.get("error_code", resp.status_code)
            desc = body.get("description", resp.text[:300] or f"HTTP {resp.status_code}")

            if code == 429:
                retry_after = int(body.get("parameters", {}).get("retry_after", 5)) + 1
                print(f"[FLOODWAIT] {method} tunggu {retry_after}s")
                if attempt == retries - 1:
                    raise TelegramAPIError(429, f"Rate limited (retry_after={retry_after}s)")
                if shutdown_event.wait(min(retry_after, 120)):
                    raise TelegramAPIError(499, "Bot shutting down")
                continue

            if code == 400 and "message is not modified" in desc.lower():
                return None

            if code in (400, 401, 403, 404, 409):
                raise TelegramAPIError(code, desc)

            if attempt == retries - 1:
                raise TelegramAPIError(code, desc)
            time.sleep(1.5 * (attempt + 1))

        except TelegramAPIError:
            raise
        except requests.RequestException as err:
            if attempt == retries - 1:
                raise
            print(f"[RETRY {attempt + 1}] {method}: {type(err).__name__}: {err}")
            time.sleep(1.5 * (attempt + 1))
    return None


def tg_send_file(chat_id, filename, file_bytes, caption="", mime_type="text/plain", retries=3):
    url = f"{config.API_BASE}/sendDocument"
    sess = get_http_session()
    for attempt in range(retries):
        data = {"chat_id": str(chat_id)}
        if caption:
            data["caption"] = caption
            data["parse_mode"] = "HTML"
        files = {"document": (filename, file_bytes, mime_type)}
        try:
            resp = sess.post(url, data=data, files=files, timeout=(10, 45))
            try:
                body = resp.json()
            except Exception:
                body = {}
            if resp.status_code == 200 and body.get("ok"):
                return body.get("result")
            code = body.get("error_code", resp.status_code)
            desc = body.get("description", resp.text[:300] or f"HTTP {resp.status_code}")
            if code == 429:
                retry_after = int(body.get("parameters", {}).get("retry_after", 5)) + 1
                if attempt == retries - 1:
                    raise TelegramAPIError(429, f"Rate limited (retry_after={retry_after}s)")
                time.sleep(min(retry_after, 120))
                continue
            if attempt == retries - 1:
                raise TelegramAPIError(code, desc)
            time.sleep(1.5 * (attempt + 1))
        except TelegramAPIError:
            raise
        except requests.RequestException:
            if attempt == retries - 1:
                raise
            time.sleep(1.5 * (attempt + 1))
    return None


def tg_download_file(file_id: str) -> bytes:
    info = tg_api("getFile", {"file_id": file_id})
    file_path = info.get("file_path")
    if not file_path:
        raise RuntimeError("file_path tidak ditemukan dari Telegram")
    resp = get_http_session().get(f"{config.FILE_BASE}/{file_path}", timeout=(10, 40))
    resp.raise_for_status()
    return resp.content


def send_msg(chat_id, text, reply_markup=None, disable_preview=True, reply_to=None):
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": disable_preview,
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    if reply_to is not None:
        payload["reply_to_message_id"] = reply_to
    return tg_api("sendMessage", payload)


def edit_msg(chat_id, message_id, text, reply_markup=None, disable_preview=True):
    payload = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": disable_preview,
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    return tg_api("editMessageText", payload)


def answer_cb(cb_id, text="", show_alert=False):
    try:
        tg_api(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": text, "show_alert": show_alert},
            retries=1,
            connect_timeout=5,
            read_timeout=10,
        )
    except Exception:
        pass


def delete_msg(chat_id, message_id):
    return tg_api("deleteMessage", {"chat_id": chat_id, "message_id": message_id}, retries=2)


def is_permanent_send_error(err) -> bool:
    if not isinstance(err, TelegramAPIError):
        return False
    desc = err.description.lower()
    if err.code == 403:
        return True
    if err.code == 400 and (
        "chat not found" in desc
        or "user not found" in desc
        or "user_is_blocked" in desc
        or "peer_id_invalid" in desc
    ):
        return True
    return False
