import html
import json
import math
import secrets
import threading
import time
from datetime import datetime, timedelta

import config
import storage
import tg_api
import tokens

control_msg_lock = threading.Lock()
upload_lock = threading.Lock()
batch_processing_lock = threading.Lock()
cooldown_lock = threading.Lock()

draft_upload = {
    "draft_id": None,
    "owner_chat_id": None,
    "videos": [],
    "seen_unique_ids": set(),
    "skipped_dupes": 0,
    "control_msg_id": None,
    "control_chat_id": None,
    "dirty": False,
    "dirty_since": 0.0,
    "last_input_ts": 0.0,
}

broadcast_state = {"running": False, "cancel": False}
user_cooldowns = {}
non_admin_notice_cd = {}
bot_username = ""


def set_bot_username(username: str):
    global bot_username
    bot_username = username


def is_admin(user_id: int) -> bool:
    return user_id in config.ADMIN_IDS


def is_rate_limited(user_id: int) -> bool:
    if is_admin(user_id):
        return False
    now = time.monotonic()
    with cooldown_lock:
        last = user_cooldowns.get(user_id, 0.0)
        if now - last < config.USER_COOLDOWN_SECONDS:
            return True
        user_cooldowns[user_id] = now
        if len(user_cooldowns) > 5000:
            cutoff = now - 60.0
            for uid, ts in list(user_cooldowns.items()):
                if ts < cutoff:
                    user_cooldowns.pop(uid, None)
    return False


def extract_video_unique_id(msg: dict):
    if "video" in msg and isinstance(msg["video"], dict):
        return msg["video"].get("file_unique_id")
    if "animation" in msg and isinstance(msg["animation"], dict):
        return msg["animation"].get("file_unique_id")
    if "document" in msg and isinstance(msg["document"], dict):
        doc = msg["document"]
        mime = (doc.get("mime_type") or "").lower()
        fname = (doc.get("file_name") or "").lower()
        if mime.startswith("video/") or fname.endswith(config.VIDEO_EXTENSIONS):
            return doc.get("file_unique_id")
    return None


def reset_draft_unlocked():
    draft_upload["draft_id"] = None
    draft_upload["owner_chat_id"] = None
    draft_upload["videos"].clear()
    draft_upload["seen_unique_ids"].clear()
    draft_upload["skipped_dupes"] = 0
    draft_upload["control_msg_id"] = None
    draft_upload["control_chat_id"] = None
    draft_upload["dirty"] = False
    draft_upload["dirty_since"] = 0.0
    draft_upload["last_input_ts"] = 0.0


def build_draft_keyboard(draft_id: str) -> dict:
    return {
        "inline_keyboard": [
            [{"text": "⚡ Proses Link Premium Sekarang", "callback_data": f"go_{draft_id}"}],
            [{"text": "❌ Batal / Reset Antrean", "callback_data": f"bc_{draft_id}"}],
        ]
    }


def build_draft_text(total: int, skipped: int = 0) -> str:
    total_batches = math.ceil(total / config.BATCH_SIZE) if total > 0 else 0
    with storage.state_lock:
        auto_sec = storage.app_state["auto_process_seconds"]
    dupe_line = f"\n♻️ Duplikat dilewati: <code>{skipped}</code> video" if skipped > 0 else ""
    storage_note = f"Channel {config.DB_CHANNEL_ID}" if config.DB_CHANNEL_ID else "Chat Admin"
    auto_note = (
        f"Otomatis mulai {auto_sec} detik setelah video terakhir masuk (atau klik tombol di bawah)."
        if auto_sec > 0
        else "Mode manual — klik tombol di bawah kalau semua video sudah masuk."
    )
    return (
        f"💎 <b>Antrean Video PREMIUM</b>\n"
        f"⚙️ <code>{config.BOT_VERSION}</code> | Bot: <code>{config.BOT_ID}</code> | <code>#{config.SESSION_ID}</code>\n"
        f"🗄️ Gudang: <code>{html.escape(storage_note)}</code>\n\n"
        f"🎬 Video masuk: <code>{total}</code> video{dupe_line}\n"
        f"📦 Pembagian: <code>{total_batches}</code> batch (maks <code>{config.BATCH_SIZE}</code> link/batch)\n\n"
        f"ℹ️ {auto_note}"
    )


def draft_ui_worker():
    while not tg_api.shutdown_event.is_set():
        try:
            if tg_api.shutdown_event.wait(0.8):
                break
            now = time.monotonic()
            with control_msg_lock:
                with upload_lock:
                    if not draft_upload["dirty"] or not draft_upload["draft_id"]:
                        continue
                    total = len(draft_upload["videos"])
                    if total == 0:
                        draft_upload["dirty"] = False
                        continue
                    if (now - draft_upload["last_input_ts"]) < 0.8 and (now - draft_upload["dirty_since"]) < 2.2:
                        continue
                    snap_draft_id = draft_upload["draft_id"]
                    snap_chat_id = draft_upload["control_chat_id"] or draft_upload["owner_chat_id"] or config.PRIMARY_ADMIN_ID
                    snap_msg_id = draft_upload["control_msg_id"]
                    snap_total = total
                    snap_skipped = draft_upload["skipped_dupes"]

                text = build_draft_text(snap_total, snap_skipped)
                kb = build_draft_keyboard(snap_draft_id)
                active_msg_id = snap_msg_id

                if active_msg_id is not None:
                    try:
                        tg_api.edit_msg(snap_chat_id, active_msg_id, text, reply_markup=kb)
                    except tg_api.TelegramAPIError as err:
                        print(f"[INFO] Edit pesan antrean gagal ({err}), kirim ulang.")
                        active_msg_id = None
                    except Exception:
                        continue

                if active_msg_id is None:
                    sent = tg_api.send_msg(snap_chat_id, text, reply_markup=kb)
                    if sent:
                        active_msg_id = sent["message_id"]

                with upload_lock:
                    if draft_upload["draft_id"] == snap_draft_id:
                        draft_upload["control_msg_id"] = active_msg_id
                        draft_upload["control_chat_id"] = snap_chat_id
                        if len(draft_upload["videos"]) == snap_total and draft_upload["skipped_dupes"] == snap_skipped:
                            draft_upload["dirty"] = False
                            draft_upload["dirty_since"] = 0.0
                        else:
                            draft_upload["dirty_since"] = time.monotonic()
        except Exception as err:
            print(f"[WARN] draft_ui_worker: {err}")


def auto_process_worker():
    while not tg_api.shutdown_event.is_set():
        try:
            if tg_api.shutdown_event.wait(1.0):
                break
            with storage.state_lock:
                auto_sec = storage.app_state["auto_process_seconds"]
            if auto_sec <= 0 or batch_processing_lock.locked():
                continue
            now = time.monotonic()
            with upload_lock:
                if not draft_upload["draft_id"] or not draft_upload["videos"]:
                    continue
                if (now - draft_upload["last_input_ts"]) < auto_sec:
                    continue
                target_draft_id = draft_upload["draft_id"]
                target_chat_id = draft_upload["control_chat_id"] or draft_upload["owner_chat_id"] or config.PRIMARY_ADMIN_ID
                target_msg_id = draft_upload["control_msg_id"]
            process_batch(target_draft_id, target_chat_id, target_msg_id, trigger="auto")
        except Exception as err:
            print(f"[WARN] auto_process_worker: {err}")


def start_background_workers():
    threading.Thread(target=draft_ui_worker, daemon=True).start()
    threading.Thread(target=auto_process_worker, daemon=True).start()


def deliver_premium_video(user_obj: dict, info: dict):
    user_id = user_obj["id"]
    lang = (user_obj.get("language_code") or "").lower()
    is_indo = True if not lang else (lang in ["id", "ms"])

    keyboard = {
        "inline_keyboard": [
            [{"text": config.PREMIUM_BUTTON_TEXT, "url": config.PREMIUM_WEBSITE_URL}]
        ]
    }
    try:
        tg_api.tg_api(
            "copyMessage",
            {
                "chat_id": user_id,
                "from_chat_id": info["chat_id"],
                "message_id": info["msg_id"],
                "caption": config.PREMIUM_CAPTION,
                "reply_markup": keyboard,
                "protect_content": True,
            },
        )
    except tg_api.TelegramAPIError as err:
        print(f"[ERR] copyMessage user={user_id} src={info['chat_id']}:{info['msg_id']}: {err}")
        if not tg_api.is_permanent_send_error(err):
            desc_l = err.description.lower()
            if "not found" in desc_l or "can't be copied" in desc_l:
                msg_err = (
                    "❌ Videonya gagal diambil (pesan video sumber sudah terhapus). Silakan info admin."
                    if is_indo
                    else "❌ Could not load this video (source message missing). Please contact the admin."
                )
            else:
                msg_err = (
                    "⚠️ Gangguan sementara saat mengirim video, coba klik linknya lagi sebentar ya."
                    if is_indo
                    else "⚠️ Temporary error while sending video, please try again shortly."
                )
            try:
                tg_api.send_msg(user_id, msg_err)
            except Exception:
                pass


def send_combined_txt(chat_id: int, batch_data: dict):
    links = batch_data.get("links") or []
    if not links:
        return
    done_b = batch_data.get("completed_batches", 0)
    total_b = batch_data.get("total_batches", 0)
    failed_n = batch_data.get("failed_count", 0)
    created_at = batch_data.get("created_at", "-")
    file_ts = batch_data.get("file_ts", datetime.now(config.WIB).strftime("%Y%m%d_%H%M%S"))

    filename = f"link_premium_{len(links)}_{file_ts}.txt"
    content_bytes = "\n".join(links).encode("utf-8")
    status_note = f"({done_b}/{total_b}) Lengkap" if done_b == total_b else f"({done_b}/{total_b}) Sebagian"
    fail_note = f"\n⚠️ Gagal disalin: <code>{failed_n}</code> video" if failed_n else ""
    caption = (
        f"💎 <b>Gabungan Link Video PREMIUM</b>\n\n"
        f"🔗 Total Link: <code>{len(links)}</code> link (bersih 1 link/baris)\n"
        f"📦 Status Batch: <code>{status_note}</code>{fail_note}\n"
        f"🕒 Dibuat: <code>{html.escape(created_at)}</code>"
    )
    tg_api.tg_send_file(chat_id, filename, content_bytes, caption=caption)


def process_batch(target_draft_id: str, chat_id: int, status_msg_id=None, trigger="manual", cb_id=None):
    if not batch_processing_lock.acquire(blocking=False):
        if cb_id:
            tg_api.answer_cb(cb_id, "⏳ Batch sebelumnya masih diproses, tunggu selesai dulu ya.", show_alert=True)
        return

    try:
        with control_msg_lock:
            with upload_lock:
                if draft_upload["draft_id"] != target_draft_id or not draft_upload["videos"]:
                    if cb_id:
                        tg_api.answer_cb(cb_id, "⚠️ Sesi upload ini sudah diproses atau dibatalkan.", show_alert=True)
                    return
                video_list = list(draft_upload["videos"])
                reset_draft_unlocked()

            total = len(video_list)
            total_batches = math.ceil(total / config.BATCH_SIZE)
            if cb_id:
                tg_api.answer_cb(cb_id, f"Memproses {total} video PREMIUM...")

            init_text = (
                f"⏳ <b>Memproses Video PREMIUM...</b>\n"
                f"⚙️ <code>{config.BOT_VERSION}</code> | Bot: <code>{config.BOT_ID}</code> | <code>#{config.SESSION_ID}</code>\n\n"
                f"📊 Proses: <code>(0/{total_batches})</code>\n"
                f"🎬 Total Video: <code>{total}</code>\n"
                f"🚀 Pemicu: <code>{trigger}</code>"
            )
            try:
                if status_msg_id:
                    tg_api.edit_msg(chat_id, status_msg_id, init_text)
                else:
                    sent = tg_api.send_msg(chat_id, init_text)
                    status_msg_id = sent["message_id"] if sent else None
            except Exception:
                sent = tg_api.send_msg(chat_id, init_text)
                status_msg_id = sent["message_id"] if sent else None

        now_wib = datetime.now(config.WIB)
        batch_record = {
            "total_videos": total,
            "total_batches": total_batches,
            "completed_batches": 0,
            "failed_count": 0,
            "links": [],
            "created_at": now_wib.strftime("%Y-%m-%d %H:%M:%S WIB"),
            "file_ts": now_wib.strftime("%Y%m%d_%H%M%S"),
        }
        storage.save_last_batch(batch_record)

        use_channel = config.DB_CHANNEL_ID != 0
        use_redirect = bool(config.REDIRECT_BASE_URL and storage.remote_enabled())
        redirect_fallback_used = False
        failed_nums = []

        for b_idx in range(total_batches):
            if tg_api.shutdown_event.is_set():
                break
            start_i = b_idx * config.BATCH_SIZE
            chunk = video_list[start_i : start_i + config.BATCH_SIZE]
            generated = []  # (seq_num, token, short_code)

            for offset_i, item in enumerate(chunk):
                seq_num = start_i + offset_i + 1
                try:
                    if use_channel:
                        copied = tg_api.tg_api(
                            "copyMessage",
                            {
                                "chat_id": config.DB_CHANNEL_ID,
                                "from_chat_id": item["chat_id"],
                                "message_id": item["msg_id"],
                            },
                        )
                        store_chat_id = config.DB_CHANNEL_ID
                        store_msg_id = copied["message_id"]
                        time.sleep(0.35)
                    else:
                        store_chat_id = item["chat_id"]
                        store_msg_id = item["msg_id"]

                    tok = tokens.encode_video_token(store_chat_id, store_msg_id, use_channel=use_channel)
                    sc = secrets.token_urlsafe(9).replace("_", "x").replace("-", "y")[:12] if use_redirect else ""
                    generated.append((seq_num, tok, sc))
                except Exception as item_err:
                    print(f"[WARN] Video #{seq_num} gagal: {item_err}")
                    failed_nums.append(seq_num)

            batch_entries = []
            if use_redirect and generated:
                ok_reg = storage.register_redirects_bulk(
                    [{"short_code": sc, "token": tok} for _, tok, sc in generated]
                )
                if ok_reg:
                    batch_entries = [(num, f"{config.REDIRECT_BASE_URL}{sc}") for num, _, sc in generated]
                else:
                    redirect_fallback_used = True
                    batch_entries = [(num, f"https://t.me/{bot_username}?start={tok}") for num, tok, _ in generated]
            else:
                batch_entries = [(num, f"https://t.me/{bot_username}?start={tok}") for num, tok, _ in generated]

            batch_record["links"].extend(lnk for _, lnk in batch_entries)
            batch_record["completed_batches"] = b_idx + 1
            batch_record["failed_count"] = len(failed_nums)
            storage.save_last_batch(dict(batch_record))

            if batch_entries:
                start_num = start_i + 1
                end_num = start_num + len(chunk) - 1
                lines = [f"💎 <b>PREMIUM Batch ({b_idx + 1}/{total_batches})</b> — Video {start_num}–{end_num}\n"]
                for seq_num, link in batch_entries:
                    lines.append(f"{seq_num}. {link}")
                tg_api.send_msg(chat_id, "\n".join(lines), disable_preview=True)

            if status_msg_id:
                try:
                    tg_api.edit_msg(
                        chat_id,
                        status_msg_id,
                        f"⏳ <b>Memproses Video PREMIUM...</b>\n"
                        f"⚙️ <code>{config.BOT_VERSION}</code> | Bot: <code>{config.BOT_ID}</code> | <code>#{config.SESSION_ID}</code>\n\n"
                        f"📊 Proses: <code>({b_idx + 1}/{total_batches})</code>\n"
                        f"🎬 Total Video: <code>{total}</code>",
                    )
                except Exception:
                    pass

            if b_idx + 1 < total_batches:
                tg_api.shutdown_event.wait(config.BATCH_DELAY_SECONDS)

        ok_count = len(batch_record["links"])
        fail_line = (
            f"\n⚠️ Gagal: <code>{len(failed_nums)}</code> video (#{', #'.join(map(str, failed_nums[:15]))})"
            if failed_nums
            else ""
        )
        redir_note = (
            "\nℹ️ Sebagian batch fallback ke link t.me karena MySQL sedang sibuk."
            if redirect_fallback_used
            else ""
        )
        done_text = (
            f"✅ <b>Selesai! Link PREMIUM Siap.</b>\n\n"
            f"⚙️ <code>{config.BOT_VERSION}</code> | Bot: <code>{config.BOT_ID}</code> | <code>#{config.SESSION_ID}</code>\n"
            f"📊 Proses: <code>({batch_record['completed_batches']}/{total_batches})</code>\n"
            f"🔗 Berhasil: <code>{ok_count}/{total}</code> link{fail_line}{redir_note}\n"
            f"🏷️ Mode: <code>Langsung kirim, 1 tombol, tanpa grup, akses selamanya</code>\n"
            f"📄 File <code>.txt</code> dikirim di bawah (bisa tarik ulang pakai /gabung)."
        )
        try:
            if status_msg_id:
                tg_api.edit_msg(chat_id, status_msg_id, done_text)
            else:
                tg_api.send_msg(chat_id, done_text)
        except Exception:
            tg_api.send_msg(chat_id, done_text)

        if ok_count > 0:
            send_combined_txt(chat_id, batch_record)
    except Exception as err:
        err_text = (
            f"⚠️ <b>Proses terhenti:</b> <code>{html.escape(f'{type(err).__name__}: {err}')}</code>\n"
            f"Ketik /gabung kalau mau ambil link yang sudah sempat berhasil dibuat."
        )
        try:
            if status_msg_id:
                tg_api.edit_msg(chat_id, status_msg_id, err_text)
            else:
                tg_api.send_msg(chat_id, err_text)
        except Exception:
            tg_api.send_msg(chat_id, err_text)
    finally:
        batch_processing_lock.release()


def handle_start(msg: dict, args: str):
    user_obj = msg["from"]
    user_id = user_obj["id"]
    if is_rate_limited(user_id):
        return
    storage.upsert_user(user_obj)

    lang = (user_obj.get("language_code") or "").lower()
    is_indo = True if not lang else (lang in ["id", "ms"])

    if not args:
        text = (
            "💎 Selamat datang! Silakan buka link video premium yang dibagikan admin untuk mulai menonton."
            if is_indo
            else "💎 Welcome! Please open the premium video link shared by the admin to start watching."
        )
        tg_api.send_msg(user_id, text)
        return

    token = args.split()[0].strip()
    info = tokens.decode_video_token(token)
    if not info:
        text = (
            "❌ Maaf, link video premium ini tidak valid atau bukan milik bot ini."
            if is_indo
            else "❌ Sorry, this premium video link is invalid or does not belong to this bot."
        )
        tg_api.send_msg(user_id, text)
        return

    deliver_premium_video(user_obj, info)


def handle_status(msg: dict):
    chat_id = msg["chat"]["id"]
    if not is_admin(msg["from"]["id"]):
        tg_api.send_msg(chat_id, "❌ Akses ditolak!")
        return

    with upload_lock:
        q_count = len(draft_upload["videos"])
        q_dupes = draft_upload["skipped_dupes"]
    with storage.state_lock:
        active_users = sum(1 for u in storage.app_state["users"].values() if u.get("status") != "inactive")
        total_users = len(storage.app_state["users"])
        auto_sec = storage.app_state["auto_process_seconds"]

    uptime_min = int((time.time() - config.START_TIME_TS) // 60)
    bc_status = "Sedang jalan" if broadcast_state["running"] else "Idle"
    storage_mode = f"Channel {config.DB_CHANNEL_ID}" if config.DB_CHANNEL_ID else "Chat Admin"
    db_mode = "MySQL API + JSON lokal" if storage.remote_enabled() else "JSON lokal saja"
    auto_text = f"Aktif ({auto_sec} detik)" if auto_sec > 0 else "Manual (tombol)"

    tg_api.send_msg(
        chat_id,
        f"💎 <b>Status Bot Video PREMIUM</b>\n\n"
        f"🤖 Bot: @{html.escape(bot_username)} (ID: <code>{config.BOT_ID}</code>)\n"
        f"⚙️ Versi: <code>{config.BOT_VERSION}</code> | <code>#{config.SESSION_ID}</code> | Uptime: <code>{uptime_min}m</code>\n"
        f"🗄️ Gudang Video: <code>{html.escape(storage_mode)}</code>\n"
        f"💾 State DB: <code>{db_mode}</code>\n"
        f"⚡ Auto-Proses: <code>{auto_text}</code>\n"
        f"📥 Antrean: <code>{q_count}</code> video (duplikat dilewati: <code>{q_dupes}</code>)\n"
        f"📣 Broadcast /pesan: <code>{bc_status}</code>\n"
        f"👥 User Aktif: <code>{active_users}</code> / <code>{total_users}</code>\n"
        f"🔗 Link Tombol:\n<code>{html.escape(config.PREMIUM_WEBSITE_URL)}</code>",
    )


def handle_cek(msg: dict, args: str):
    chat_id = msg["chat"]["id"]
    if not is_admin(msg["from"]["id"]):
        tg_api.send_msg(chat_id, "❌ Akses ditolak!")
        return
    if not args:
        tg_api.send_msg(chat_id, "Format: <code>/cek &lt;link_atau_kode&gt;</code>")
        return

    raw = args.split()[0].strip()
    token = raw.split("start=", 1)[1].split("&", 1)[0].strip() if "start=" in raw else raw
    info = tokens.decode_video_token(token)
    if not info:
        tg_api.send_msg(chat_id, f"❌ Kode <code>{html.escape(token)}</code> tidak valid / bukan token PREMIUM bot ini.")
        return
    sumber = "Channel Gudang" if info["use_channel"] else "Chat Admin"
    tg_api.send_msg(
        chat_id,
        f"🔎 <b>Cek Token PREMIUM</b>\n\n"
        f"✅ Valid & terkunci sebagai <b>PREMIUM</b>\n"
        f"📨 Sumber: <code>{info['chat_id']}</code> / msg <code>{info['msg_id']}</code> ({sumber})",
    )


def handle_auto(msg: dict, args: str):
    chat_id = msg["chat"]["id"]
    if not is_admin(msg["from"]["id"]):
        tg_api.send_msg(chat_id, "❌ Akses ditolak!")
        return
    val = args.strip().lower()
    if not val:
        with storage.state_lock:
            sec = storage.app_state["auto_process_seconds"]
        tg_api.send_msg(
            chat_id,
            f"⚡ Mode auto-proses saat ini: <code>{'OFF (manual)' if sec == 0 else f'{sec} detik'}</code>\n"
            f"Ubah pakai: <code>/auto 15</code> atau <code>/auto off</code>",
        )
        return
    if val in ("off", "0", "manual"):
        new_sec = 0
    elif val.isdigit() and 5 <= int(val) <= 300:
        new_sec = int(val)
    else:
        tg_api.send_msg(chat_id, "Isi angka <code>5</code> sampai <code>300</code> detik, atau <code>off</code>.")
        return
    storage.save_auto_process_seconds(new_sec)
    msg_txt = "Mode manual (klik tombol/ketik /proses)." if new_sec == 0 else f"Otomatis proses {new_sec} detik setelah video terakhir masuk."
    tg_api.send_msg(chat_id, f"✅ Pengaturan disimpan: {msg_txt}")


def handle_antrean(msg: dict):
    chat_id = msg["chat"]["id"]
    if not is_admin(msg["from"]["id"]):
        tg_api.send_msg(chat_id, "❌ Akses ditolak!")
        return
    with control_msg_lock:
        with upload_lock:
            current_draft_id = draft_upload["draft_id"]
            total = len(draft_upload["videos"])
            skipped = draft_upload["skipped_dupes"]
        if not current_draft_id or total == 0:
            tg_api.send_msg(chat_id, "ℹ️ Antrean kosong (<code>0</code> video). Upload/forward video untuk mulai.")
            return
        sent = tg_api.send_msg(chat_id, build_draft_text(total, skipped), reply_markup=build_draft_keyboard(current_draft_id))
        if sent:
            with upload_lock:
                if draft_upload["draft_id"] == current_draft_id:
                    draft_upload["control_msg_id"] = sent["message_id"]
                    draft_upload["control_chat_id"] = chat_id
                    if len(draft_upload["videos"]) == total and draft_upload["skipped_dupes"] == skipped:
                        draft_upload["dirty"] = False
                        draft_upload["dirty_since"] = 0.0


def handle_proses(msg: dict):
    chat_id = msg["chat"]["id"]
    if not is_admin(msg["from"]["id"]):
        tg_api.send_msg(chat_id, "❌ Akses ditolak!")
        return
    with upload_lock:
        target_draft_id = draft_upload["draft_id"]
        target_msg_id = draft_upload["control_msg_id"]
        target_chat_id = draft_upload["control_chat_id"] or chat_id
        total = len(draft_upload["videos"])
    if not target_draft_id or total == 0:
        tg_api.send_msg(chat_id, "ℹ️ Tidak ada video di antrean untuk diproses.")
        return
    process_batch(target_draft_id, target_chat_id, target_msg_id, trigger="command")


def handle_reset(msg: dict):
    chat_id = msg["chat"]["id"]
    if not is_admin(msg["from"]["id"]):
        tg_api.send_msg(chat_id, "❌ Akses ditolak!")
        return
    with control_msg_lock:
        with upload_lock:
            prev = len(draft_upload["videos"])
            reset_draft_unlocked()
    tg_api.send_msg(chat_id, f"🗑️ Antrean direset (sebelumnya <code>{prev}</code> video).")


def handle_gabung(msg: dict):
    chat_id = msg["chat"]["id"]
    if not is_admin(msg["from"]["id"]):
        tg_api.send_msg(chat_id, "❌ Akses ditolak!")
        return
    with storage.state_lock:
        last = dict(storage.app_state["last_batch"]) if storage.app_state["last_batch"] else None
    if batch_processing_lock.locked():
        done_b = last.get("completed_batches", 0) if last else 0
        total_b = last.get("total_batches", 0) if last else 0
        tg_api.send_msg(chat_id, f"⏳ Batch masih diproses <code>({done_b}/{total_b})</code>. Tunggu selesai dulu ya.")
        return
    if not last or not last.get("links"):
        tg_api.send_msg(chat_id, "❌ Belum ada batch terakhir tersimpan.")
        return
    send_combined_txt(chat_id, last)


def handle_backup(msg: dict):
    chat_id = msg["chat"]["id"]
    if not is_admin(msg["from"]["id"]):
        tg_api.send_msg(chat_id, "❌ Akses ditolak!")
        return
    with storage.state_lock:
        payload = {
            "role": config.ROLE,
            "users": storage.app_state["users"],
            "last_batch": storage.app_state["last_batch"],
            "auto_process_seconds": storage.app_state["auto_process_seconds"],
        }
        raw_bytes = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        u_count = len(storage.app_state["users"])
    ts = datetime.now(config.WIB).strftime("%Y%m%d_%H%M%S")
    caption = (
        f"💾 <b>Backup State Bot PREMIUM</b>\n"
        f"👥 User: <code>{u_count}</code>\n"
        f"Habis redeploy Render, balas file ini pakai <code>/restore</code>."
    )
    tg_api.tg_send_file(chat_id, f"backup_premium_{config.BOT_ID}_{ts}.json", raw_bytes, caption=caption, mime_type="application/json")


def handle_restore(msg: dict):
    chat_id = msg["chat"]["id"]
    if not is_admin(msg["from"]["id"]):
        tg_api.send_msg(chat_id, "❌ Akses ditolak!")
        return
    target = msg.get("reply_to_message") or msg
    doc = target.get("document")
    if not doc or not (doc.get("file_name") or "").lower().endswith(".json"):
        tg_api.send_msg(chat_id, "Balas file <code>.json</code> dari /backup pakai <code>/restore</code>.")
        return
    try:
        data = json.loads(tg_api.tg_download_file(doc["file_id"]).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Format JSON tidak valid")
        restored_users = []
        with storage.state_lock:
            for k, v in (data.get("users") or {}).items():
                if isinstance(v, dict) and v.get("user_id"):
                    storage.app_state["users"][str(k)] = v
                    restored_users.append(v)
            if isinstance(data.get("last_batch"), dict) and not storage.app_state["last_batch"]:
                storage.app_state["last_batch"] = data["last_batch"]
            if isinstance(data.get("auto_process_seconds"), int):
                storage.app_state["auto_process_seconds"] = max(0, data["auto_process_seconds"])
            total_u = len(storage.app_state["users"])
        storage.save_state()
        for u in restored_users:
            storage._sync_async("upsert_user", {"bot_role": config.ROLE, "bot_id": config.BOT_ID, "user_id": u["user_id"], "username": u.get("username"), "first_name": u.get("first_name"), "status": u.get("status", "active")})
        tg_api.send_msg(chat_id, f"✅ Restore berhasil! Total user: <code>{total_u}</code>")
    except Exception as err:
        tg_api.send_msg(chat_id, f"❌ Gagal restore: <code>{html.escape(str(err))}</code>")


def handle_batalpesan(msg: dict):
    chat_id = msg["chat"]["id"]
    if not is_admin(msg["from"]["id"]):
        tg_api.send_msg(chat_id, "❌ Akses ditolak!")
        return
    if not broadcast_state["running"]:
        tg_api.send_msg(chat_id, "ℹ️ Tidak ada broadcast yang berjalan.")
        return
    broadcast_state["cancel"] = True
    tg_api.send_msg(chat_id, "🛑 Broadcast akan berhenti setelah pengiriman saat ini.")


def handle_pesan(msg: dict, args: str):
    chat_id = msg["chat"]["id"]
    if not is_admin(msg["from"]["id"]):
        tg_api.send_msg(chat_id, "❌ Akses ditolak!")
        return
    if broadcast_state["running"]:
        tg_api.send_msg(chat_id, "⏳ Broadcast sebelumnya masih jalan. Ketik /batalpesan untuk berhenti.")
        return
    with storage.state_lock:
        all_users = [dict(u) for u in storage.app_state["users"].values() if u.get("status") != "inactive"]
    if not all_users:
        tg_api.send_msg(chat_id, "❌ Belum ada user aktif di bot ini.")
        return

    reply_msg = msg.get("reply_to_message")
    has_media = any(k in msg for k in ("video", "photo", "document", "animation", "audio", "voice"))
    text_to_send = args.strip()
    if not reply_msg and not has_media and not text_to_send:
        tg_api.send_msg(chat_id, "⚠️ Balas pesan dengan <code>/pesan</code>, atau ketik <code>/pesan isi pesan</code>.")
        return

    broadcast_state["running"] = True
    broadcast_state["cancel"] = False
    total_users = len(all_users)
    start_time = datetime.now(config.WIB)
    finish_str = (start_time + timedelta(seconds=total_users * config.BROADCAST_DELAY_SECONDS)).strftime("%H:%M:%S")
    status_sent = tg_api.send_msg(
        chat_id,
        f"🚀 <b>Memulai Broadcast PREMIUM...</b>\n\n"
        f"👥 Target: <code>{total_users}</code> orang | Jeda: <code>{config.BROADCAST_DELAY_SECONDS}s</code>\n"
        f"🕒 Mulai: <code>{start_time.strftime('%H:%M:%S')}</code> WIB | ETA: <code>{finish_str}</code> WIB\n"
        f"Ketik /batalpesan untuk berhenti.",
    )
    status_msg_id = status_sent["message_id"] if status_sent else None

    success = failed = blacklisted = 0
    cancelled = False
    try:
        for index, u in enumerate(all_users, start=1):
            if broadcast_state["cancel"] or tg_api.shutdown_event.is_set():
                cancelled = True
                break
            uid = u["user_id"]
            uname = u.get("username") or u.get("first_name") or str(uid)
            try:
                if reply_msg:
                    tg_api.tg_api("copyMessage", {"chat_id": uid, "from_chat_id": chat_id, "message_id": reply_msg["message_id"]})
                elif has_media:
                    tg_api.tg_api("copyMessage", {"chat_id": uid, "from_chat_id": chat_id, "message_id": msg["message_id"]})
                else:
                    tg_api.tg_api("sendMessage", {"chat_id": uid, "text": text_to_send})
                success += 1
            except Exception as err:
                failed += 1
                if tg_api.is_permanent_send_error(err):
                    blacklisted += 1
                    storage.mark_user_inactive(uid)

            if status_msg_id:
                sisa = total_users - index
                eta = (datetime.now(config.WIB) + timedelta(seconds=sisa * config.BROADCAST_DELAY_SECONDS)).strftime("%H:%M:%S")
                try:
                    tg_api.edit_msg(
                        chat_id,
                        status_msg_id,
                        f"🚀 <b>Broadcast PREMIUM Berjalan...</b>\n\n"
                        f"📊 Progress: <code>{index}/{total_users}</code> | Ke: <code>{html.escape(str(uname))}</code>\n"
                        f"🏁 ETA: <code>{eta}</code> WIB\n"
                        f"✅ {success} | ❌ {failed} (Blacklist: {blacklisted})",
                    )
                except Exception:
                    pass

            if index < total_users and not broadcast_state["cancel"]:
                if tg_api.shutdown_event.wait(config.BROADCAST_DELAY_SECONDS):
                    cancelled = True
                    break

        header = "🛑 <b>Broadcast Dihentikan</b>" if cancelled else "✅ <b>Broadcast Selesai!</b>"
        final_text = (
            f"{header}\n👥 Total: <code>{total_users}</code> | ✅ <code>{success}</code> | "
            f"❌ <code>{failed}</code> (Blacklist: <code>{blacklisted}</code>)"
        )
        try:
            if status_msg_id:
                tg_api.edit_msg(chat_id, status_msg_id, final_text)
            else:
                tg_api.send_msg(chat_id, final_text)
        except Exception:
            tg_api.send_msg(chat_id, final_text)
    finally:
        broadcast_state["running"] = False
        broadcast_state["cancel"] = False


def handle_myid(msg: dict):
    tg_api.send_msg(msg["chat"]["id"], f"🆔 Telegram User ID kamu: <code>{msg['from']['id']}</code>")


def handle_callback(cb: dict):
    cb_id = cb["id"]
    user_id = (cb.get("from") or {}).get("id")
    data = cb.get("data") or ""
    msg = cb.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id") or user_id
    msg_id = msg.get("message_id")

    if not is_admin(user_id):
        tg_api.answer_cb(cb_id, "❌ Akses ditolak!", show_alert=True)
        return

    if data.startswith("go_"):
        process_batch(data.split("_", 1)[1], chat_id, msg_id, trigger="tombol", cb_id=cb_id)
        return

    if data.startswith("bc_"):
        draft_id = data.split("_", 1)[1]
        with control_msg_lock:
            with upload_lock:
                if draft_upload["draft_id"] != draft_id:
                    tg_api.answer_cb(cb_id, "⚠️ Antrean ini sudah selesai atau dibatalkan.", show_alert=True)
                    return
                reset_draft_unlocked()
            tg_api.answer_cb(cb_id, "Antrean dibatalkan.")
            if msg_id:
                try:
                    tg_api.edit_msg(chat_id, msg_id, "🗑️ Antrean dibatalkan & dikosongkan. Upload baru mulai dari 0.")
                except Exception:
                    pass


def parse_command(text: str):
    t = (text or "").strip()
    if not t.startswith("/"):
        return None, ""
    parts = t.split(None, 1)
    cmd = parts[0][1:].split("@", 1)[0].lower()
    args = parts[1].strip() if len(parts) > 1 else ""
    return cmd, args


def safe_exec(fn, *args):
    try:
        fn(*args)
    except Exception as err:
        print(f"[ERR] {type(err).__name__}: {err}")


def dispatch_message(msg: dict, executor):
    chat = msg.get("chat") or {}
    if chat.get("type") != "private":
        return
    user_obj = msg.get("from")
    if not user_obj or user_obj.get("is_bot"):
        return

    raw_text = msg.get("text") or msg.get("caption") or ""
    cmd, args = parse_command(raw_text)

    if cmd in config.KNOWN_COMMANDS:
        routes = {
            "start": lambda: handle_start(msg, args),
            "status": lambda: handle_status(msg),
            "statusbot": lambda: handle_status(msg),
            "cek": lambda: handle_cek(msg, args),
            "antrean": lambda: handle_antrean(msg),
            "proses": lambda: handle_proses(msg),
            "reset": lambda: handle_reset(msg),
            "auto": lambda: handle_auto(msg, args),
            "gabung": lambda: handle_gabung(msg),
            "pesan": lambda: handle_pesan(msg, args),
            "batalpesan": lambda: handle_batalpesan(msg),
            "backup": lambda: handle_backup(msg),
            "restore": lambda: handle_restore(msg),
            "myid": lambda: handle_myid(msg),
        }
        executor.submit(safe_exec, routes[cmd])
        return

    unique_id = extract_video_unique_id(msg)
    if not unique_id:
        return

    sender_id = user_obj["id"]
    if not is_admin(sender_id):
        now = time.monotonic()
        if now - non_admin_notice_cd.get(sender_id, 0.0) > 10.0:
            non_admin_notice_cd[sender_id] = now
            executor.submit(
                safe_exec,
                lambda: tg_api.send_msg(sender_id, f"❌ Akses upload khusus admin. ID kamu: <code>{sender_id}</code>"),
            )
        return

    now = time.monotonic()
    with upload_lock:
        if draft_upload["draft_id"] is None:
            draft_upload["draft_id"] = secrets.token_hex(4)
            draft_upload["owner_chat_id"] = chat["id"]
        if unique_id in draft_upload["seen_unique_ids"]:
            draft_upload["skipped_dupes"] += 1
        else:
            draft_upload["seen_unique_ids"].add(unique_id)
            draft_upload["videos"].append({"chat_id": chat["id"], "msg_id": msg["message_id"]})
        if not draft_upload["dirty"]:
            draft_upload["dirty"] = True
            draft_upload["dirty_since"] = now
        draft_upload["last_input_ts"] = now
