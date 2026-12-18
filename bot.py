import hmac
import json
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import config
import handlers
import storage
import tg_api
import tokens

_active_mode = "starting"
_webhook_path = f"/webhook/{tokens.make_webhook_path()}"
_webhook_secret = tokens.get_webhook_secret_token()
_executor = ThreadPoolExecutor(max_workers=10, thread_name_prefix="bot-worker")


def _handle_signal(signum, _frame):
    print(f"[SHUTDOWN] Signal {signum} diterima, menutup bot...")
    tg_api.shutdown_event.set()


for _sig in (signal.SIGINT, signal.SIGTERM):
    try:
        signal.signal(_sig, _handle_signal)
    except Exception:
        pass


def _process_update(upd: dict):
    try:
        if "message" in upd:
            handlers.dispatch_message(upd["message"], _executor)
        elif "callback_query" in upd:
            _executor.submit(handlers.safe_exec, handlers.handle_callback, upd["callback_query"])
    except Exception as err:
        print(f"[ERR] _process_update: {type(err).__name__}: {err}")


class BotHTTPHandler(BaseHTTPRequestHandler):
    def _send_bytes(self, status: int, body: bytes, content_type: str = "text/plain; charset=utf-8", include_body: bool = True):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if include_body:
            self.wfile.write(body)

    def _send_health(self, include_body: bool = True):
        uptime = int(time.time() - config.START_TIME_TS)
        with handlers.upload_lock:
            q_len = len(handlers.draft_upload["videos"])
        with storage.state_lock:
            del_len = len(storage.app_state["auto_delete_jobs"])
            u_len = len(storage.app_state["users"])
        if self.path.startswith("/health"):
            payload = {
                "ok": True,
                "version": config.BOT_VERSION,
                "role": config.ROLE,
                "bot_id": config.BOT_ID,
                "session": config.SESSION_ID,
                "mode": _active_mode,
                "remote_db": storage.remote_enabled(),
                "queue": q_len,
                "users": u_len,
                "del_jobs": del_len,
                "uptime_s": uptime,
            }
            self._send_bytes(200, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8", include_body)
        else:
            extra = f" | del_jobs={del_len}" if config.ROLE == "gratis" else ""
            txt = (
                f"OK | {config.BOT_VERSION} | role={config.ROLE} | mode={_active_mode} | "
                f"bot={config.BOT_ID} | #{config.SESSION_ID} | queue={q_len}{extra} | uptime={uptime}s"
            )
            self._send_bytes(200, txt.encode("utf-8"), "text/plain; charset=utf-8", include_body)

    def do_GET(self):
        self._send_health(include_body=True)

    def do_HEAD(self):
        self._send_health(include_body=False)

    def do_POST(self):
        if _active_mode != "webhook" or self.path.split("?", 1)[0] != _webhook_path:
            self._send_bytes(404, b"Not Found")
            return

        recv_secret = (self.headers.get("X-Telegram-Bot-Api-Secret-Token") or "").strip()
        if not hmac.compare_digest(recv_secret, _webhook_secret):
            self._send_bytes(403, b"Forbidden")
            return

        try:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0 or length > 2_000_000:
                self._send_bytes(400, b"Bad Request")
                return
            raw = self.rfile.read(length)
            upd = json.loads(raw.decode("utf-8"))
            if isinstance(upd, dict):
                _process_update(upd)
            self._send_bytes(200, b"OK")
        except Exception as err:
            print(f"[WEBHOOK ERR] {type(err).__name__}: {err}")
            self._send_bytes(400, b"Bad Request")

    def log_message(self, _format, *_args):
        return


def run_http_server():
    server = ThreadingHTTPServer(("0.0.0.0", config.PORT), BotHTTPHandler)
    print(f"[HTTP] Server aktif di port {config.PORT} (health: /health)")
    server.serve_forever()


def _resolve_webhook_url() -> str:
    if config.WEBHOOK_URL:
        return config.WEBHOOK_URL.rstrip("/")
    if config.USE_WEBHOOK and config.RENDER_EXTERNAL_URL:
        return config.RENDER_EXTERNAL_URL.rstrip("/")
    return ""


def _run_polling_loop():
    offset = 0
    while not tg_api.shutdown_event.is_set():
        try:
            updates = tg_api.tg_api(
                "getUpdates",
                {
                    "offset": offset,
                    "timeout": 25,
                    "limit": 100,
                    "allowed_updates": ["message", "callback_query"],
                },
                retries=1,
                connect_timeout=10,
                read_timeout=40,
            ) or []

            for upd in updates:
                upd_id = upd.get("update_id", 0)
                if upd_id >= offset:
                    offset = upd_id + 1
                _process_update(upd)

        except tg_api.TelegramAPIError as err:
            if err.code == 409:
                print(
                    f"[CRITICAL 409 CONFLICT] Ada bot lain yang masih hidup pakai BOT_TOKEN {config.ROLE.upper()} yang sama! "
                    "Matikan service lama atau revoke token di @BotFather (atau aktifkan mode webhook)."
                )
                tg_api.shutdown_event.wait(5)
            elif err.code == 401:
                print("[CRITICAL 401] BOT_TOKEN tidak valid / sudah di-revoke!")
                tg_api.shutdown_event.wait(30)
            else:
                print(f"[WARN] getUpdates: {err}")
                tg_api.shutdown_event.wait(3)
        except Exception as err:
            print(f"[WARN] getUpdates: {type(err).__name__}: {err}")
            tg_api.shutdown_event.wait(3)


def main():
    global _active_mode

    threading.Thread(target=run_http_server, daemon=True).start()

    if ":" not in config.BOT_TOKEN or "ISI_BOT_TOKEN" in config.BOT_TOKEN.upper():
        _active_mode = "unconfigured"
        print(
            f"[CONFIG ERROR] BOT_TOKEN {config.ROLE.upper()} belum diisi! "
            "Set Environment Variable BOT_TOKEN di Render lalu redeploy."
        )
        while not tg_api.shutdown_event.is_set():
            tg_api.shutdown_event.wait(30)
        return

    storage.load_state()
    me = tg_api.tg_api("getMe")
    handlers.set_bot_username(me.get("username", ""))
    actual_id = str(me.get("id", config.BOT_ID))
    storage.sync_bot_username(handlers.bot_username)

    webhook_base = _resolve_webhook_url()
    if webhook_base:
        full_wh_url = f"{webhook_base}{_webhook_path}"
        tg_api.tg_api(
            "setWebhook",
            {
                "url": full_wh_url,
                "secret_token": _webhook_secret,
                "allowed_updates": ["message", "callback_query"],
                "drop_pending_updates": False,
            },
        )
        _active_mode = "webhook"
        print(f"[WEBHOOK] Aktif di {webhook_base}/webhook/<secret>")
    else:
        try:
            tg_api.tg_api("deleteWebhook", {"drop_pending_updates": False}, retries=2)
        except Exception:
            pass
        _active_mode = "polling"

    print(
        f"=== BOT {config.ROLE.upper()} AKTIF: @{handlers.bot_username} | ID={actual_id} | "
        f"VER={config.BOT_VERSION} | MODE={_active_mode} | REMOTE_DB={storage.remote_enabled()} | "
        f"DB_CH={config.DB_CHANNEL_ID} | #{config.SESSION_ID} ==="
    )

    handlers.start_background_workers()

    try:
        if _active_mode == "webhook":
            while not tg_api.shutdown_event.is_set():
                tg_api.shutdown_event.wait(10)
        else:
            _run_polling_loop()
    finally:
        _executor.shutdown(wait=False)
        print(f"[EXIT] Bot {config.ROLE.upper()} berhenti.")


if __name__ == "__main__":
    main()
