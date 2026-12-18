import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import requests

import config

state_lock = threading.Lock()
_io_lock = threading.Lock()
_remote_exec = ThreadPoolExecutor(max_workers=2, thread_name_prefix="remote-sync")

app_state = {
    "users": {},
    "auto_delete_jobs": [],
    "last_batch": None,
    "auto_process_seconds": max(0, config.DEFAULT_AUTO_PROCESS_SECONDS),
}


def remote_enabled() -> bool:
    return bool(config.REMOTE_API_URL and config.REMOTE_API_KEY)


def _remote_post(action: str, payload: dict, timeout: int = 12):
    if not remote_enabled():
        return None
    url = f"{config.REMOTE_API_URL}?action={action}" if "?" not in config.REMOTE_API_URL else f"{config.REMOTE_API_URL}&action={action}"
    headers = {
        "Content-Type": "application/json",
        "X-Bot-Api-Key": config.REMOTE_API_KEY,
    }
    resp = requests.post(url, json=payload, headers=headers, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("error", "Remote API error"))
    return data


def _sync_async(action: str, payload: dict):
    if not remote_enabled():
        return

    def _run():
        try:
            _remote_post(action, payload)
        except Exception as err:
            print(f"[REMOTE WARN] {action}: {type(err).__name__}: {err}")

    _remote_exec.submit(_run)


def load_state():
    # 1. Muat file lokal terlebih dulu sebagai cadangan cepat
    if os.path.exists(config.STATE_FILE):
        try:
            with open(config.STATE_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                with state_lock:
                    if isinstance(raw.get("users"), dict):
                        app_state["users"] = raw["users"]
                    if isinstance(raw.get("auto_delete_jobs"), list):
                        app_state["auto_delete_jobs"] = raw["auto_delete_jobs"]
                    if isinstance(raw.get("last_batch"), dict):
                        app_state["last_batch"] = raw["last_batch"]
                    if isinstance(raw.get("auto_process_seconds"), int):
                        app_state["auto_process_seconds"] = max(0, raw["auto_process_seconds"])
            print(
                f"[STATE LOCAL] {config.STATE_FILE}: users={len(app_state['users'])} "
                f"auto_delete={len(app_state['auto_delete_jobs'])}"
            )
        except Exception as err:
            print(f"[WARN] Gagal load state lokal: {err}")

    # 2. Jika REMOTE_API_URL & REMOTE_API_KEY aktif, tarik data permanen dari MySQL
    if remote_enabled():
        try:
            data = _remote_post(
                "load_state",
                {"bot_role": config.ROLE, "bot_id": config.BOT_ID},
                timeout=15,
            )
            if isinstance(data, dict):
                meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
                with state_lock:
                    if isinstance(data.get("users"), dict):
                        for k, v in data["users"].items():
                            if isinstance(v, dict):
                                app_state["users"][str(k)] = v
                    if config.ROLE == "gratis" and isinstance(data.get("auto_delete_jobs"), list):
                        existing = {
                            (j.get("chat_id"), j.get("message_id"))
                            for j in app_state["auto_delete_jobs"]
                        }
                        for j in data["auto_delete_jobs"]:
                            if isinstance(j, dict):
                                jk = (j.get("chat_id"), j.get("message_id"))
                                if jk not in existing:
                                    app_state["auto_delete_jobs"].append(j)
                                    existing.add(jk)
                    if isinstance(meta.get("last_batch"), dict):
                        app_state["last_batch"] = meta["last_batch"]
                    if isinstance(meta.get("auto_process_seconds"), int):
                        app_state["auto_process_seconds"] = max(0, meta["auto_process_seconds"])
                save_state()
                print(
                    f"[STATE REMOTE] Sinkron MySQL OK: users={len(app_state['users'])} "
                    f"auto_delete={len(app_state['auto_delete_jobs'])}"
                )
        except Exception as err:
            print(f"[REMOTE WARN] Gagal load_state MySQL (lanjut pakai lokal): {err}")


def save_state():
    with _io_lock:
        try:
            with state_lock:
                payload = {
                    "users": app_state["users"],
                    "auto_delete_jobs": app_state["auto_delete_jobs"],
                    "last_batch": app_state["last_batch"],
                    "auto_process_seconds": app_state["auto_process_seconds"],
                }
                data_str = json.dumps(payload, ensure_ascii=False)
            tmp_file = f"{config.STATE_FILE}.tmp"
            with open(tmp_file, "w", encoding="utf-8") as f:
                f.write(data_str)
            os.replace(tmp_file, config.STATE_FILE)
        except Exception as err:
            print(f"[WARN] Gagal simpan state lokal: {err}")


def sync_bot_username(username: str):
    if username:
        _sync_async(
            "set_bot_username",
            {"bot_role": config.ROLE, "bot_username": username},
        )


def upsert_user(user_obj: dict):
    uid = user_obj["id"]
    key = str(uid)
    new_val = {
        "user_id": uid,
        "username": user_obj.get("username"),
        "first_name": user_obj.get("first_name"),
        "status": "active",
    }
    changed = False
    with state_lock:
        if app_state["users"].get(key) != new_val:
            app_state["users"][key] = new_val
            changed = True
    if changed:
        save_state()
        _sync_async(
            "upsert_user",
            {
                "bot_role": config.ROLE,
                "bot_id": config.BOT_ID,
                **new_val,
            },
        )


def mark_user_inactive(user_id: int):
    key = str(user_id)
    changed = False
    with state_lock:
        if key in app_state["users"] and app_state["users"][key].get("status") != "inactive":
            app_state["users"][key]["status"] = "inactive"
            changed = True
    if changed:
        save_state()
        _sync_async(
            "set_user_status",
            {
                "bot_role": config.ROLE,
                "bot_id": config.BOT_ID,
                "user_id": user_id,
                "status": "inactive",
            },
        )


def save_last_batch(batch_record: dict):
    with state_lock:
        app_state["last_batch"] = batch_record
    save_state()
    _sync_async(
        "save_meta",
        {
            "bot_role": config.ROLE,
            "bot_id": config.BOT_ID,
            "meta_key": "last_batch",
            "meta_value": batch_record,
        },
    )


def save_auto_process_seconds(seconds: int):
    with state_lock:
        app_state["auto_process_seconds"] = max(0, int(seconds))
        val = app_state["auto_process_seconds"]
    save_state()
    _sync_async(
        "save_meta",
        {
            "bot_role": config.ROLE,
            "bot_id": config.BOT_ID,
            "meta_key": "auto_process_seconds",
            "meta_value": val,
        },
    )


def add_auto_delete_job(job: dict):
    with state_lock:
        app_state["auto_delete_jobs"].append(job)
    save_state()
    _sync_async("add_auto_delete", {"bot_id": config.BOT_ID, **job})


def apply_auto_delete_updates(to_remove: set, retry_updates: dict):
    with state_lock:
        new_jobs = []
        for j in app_state["auto_delete_jobs"]:
            k = (j.get("chat_id"), j.get("message_id"))
            if k in to_remove:
                continue
            if k in retry_updates:
                j["attempts"] = retry_updates[k]
            new_jobs.append(j)
        app_state["auto_delete_jobs"] = new_jobs
    save_state()
    if to_remove:
        _sync_async(
            "remove_auto_delete",
            {
                "bot_id": config.BOT_ID,
                "items": [{"chat_id": c, "message_id": m} for c, m in to_remove],
            },
        )
    if retry_updates:
        _sync_async(
            "update_auto_delete_attempts",
            {
                "bot_id": config.BOT_ID,
                "items": [
                    {"chat_id": c, "message_id": m, "attempts": a}
                    for (c, m), a in retry_updates.items()
                ],
            },
        )


def register_redirects_bulk(items: list) -> bool:
    """Daftarkan short_code -> token ke MySQL secara bulk (1 request per batch)."""
    if not remote_enabled() or not items:
        return False
    try:
        _remote_post(
            "register_redirects",
            {"bot_role": config.ROLE, "items": items},
            timeout=15,
        )
        return True
    except Exception as err:
        print(f"[REMOTE WARN] register_redirects gagal: {err}")
        return False
