#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import json
import time
import secrets
import threading
import http.client
import urllib.parse

# ============================================================
# CONFIG – HARDCODED VALUES
# ============================================================
BOT_TOKEN = "9104338592:AAFq-jUFPTs2X9gw_4wY139y16CijycBO5Q"
ADMIN_ID = 6339678222
STORAGE_CHANNEL_ID = -1003239881799

PUBLIC_CHANNELS = [
    {"id": -1002840609707, "link": "https://t.me/hasan_modex"},
    {"id": -1002284161300, "link": "https://t.me/ALLMETHODX"},
]

DATA_FILE = "bot_data.json"
API_HOST = "api.telegram.org"
API_PREFIX = f"/bot{BOT_TOKEN}"
BOT_USERNAME = None

# অ্যাডমিন স্টেট ট্র্যাকিং:
# step: "private_forward" | "waiting_file_for_share" | "choose_share_type"
#     | "waiting_password" | "waiting_limit" | "choose_expiry_type"
#     | "waiting_expiry_time" | "set_notice"
ADMIN_STATE = {
    ADMIN_ID: {
        "step": "private_forward",
        "pending_msg": None,
        "password": None,
        "limit": None,
        "expires_at": None,
        "expiry_label": "Unlimited",
    }
}

# ইউজার স্টেট (পাসওয়ার্ড ইনপুট দেওয়ার জন্য):
# user_id -> {"token": str}
USER_PASS_WAIT = {}

DATA_LOCK = threading.Lock()
NET_LOCK = threading.Lock()
CONN = None


# ============================================================
# FAST PERSISTENT HTTPS CONNECTION
# ============================================================
def _get_conn() -> http.client.HTTPSConnection:
    global CONN
    if CONN is None:
        CONN = http.client.HTTPSConnection(API_HOST, timeout=20)
    return CONN


def _reset_conn():
    global CONN
    try:
        if CONN is not None:
            CONN.close()
    except Exception:
        pass
    CONN = None


def api_call(method: str, params: dict = None) -> dict:
    path = f"{API_PREFIX}/{method}"
    body = urllib.parse.urlencode(params or {}).encode("utf-8")
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Content-Length": str(len(body)),
        "Connection": "keep-alive",
    }

    with NET_LOCK:
        for attempt in range(2):
            try:
                conn = _get_conn()
                conn.request("POST", path, body=body, headers=headers)
                resp = conn.getresponse()
                raw = resp.read().decode("utf-8")
                return json.loads(raw)
            except Exception as e:
                _reset_conn()
                if attempt == 1:
                    print(f"API call {method} failed: {e}")
                    return {"ok": False, "description": str(e)}


# ============================================================
# DATA STORAGE & ADMIN-CONTROLLED EXPIRY HELPERS
# ============================================================
def default_db() -> dict:
    return {
        "shares": {},  # token -> {"chat_id", "message_id", "created_at", "expires_at", "expiry_label", "password", "limit", "used"}
        "notice": {
            "mode": "none",
            "text": "👋 স্বাগতম! এখন কোনো নোটিশ সেট করা নেই।",
            "from_chat_id": None,
            "message_id": None,
        },
    }


def load_data() -> dict:
    base = default_db()
    if not os.path.exists(DATA_FILE):
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(base, f, ensure_ascii=False, indent=2)
        return base
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            loaded = json.load(f)
            if isinstance(loaded, dict):
                base["shares"] = loaded.get("shares", {})
                if isinstance(loaded.get("notice"), dict):
                    base["notice"].update(loaded["notice"])
    except Exception as e:
        print(f"Error loading {DATA_FILE}: {e}")
    return base


def save_data_unlocked(data: dict):
    try:
        tmp_file = f"{DATA_FILE}.tmp"
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_file, DATA_FILE)
    except Exception as e:
        print(f"Error saving {DATA_FILE}: {e}")


DB = load_data()


def is_share_expired(item: dict, now: float = None) -> bool:
    if not isinstance(item, dict):
        return True
    exp = item.get("expires_at")
    if exp is None:
        return False
    if now is None:
        now = time.time()
    return now >= float(exp)


def purge_expired_shares() -> int:
    """শুধুমাত্র অ্যাডমিন নির্ধারিত সময় পার হলে লিংক মুছে ফেলে।"""
    now = time.time()
    removed = 0
    with DATA_LOCK:
        shares = DB.get("shares", {})
        expired_tokens = [
            tok for tok, item in shares.items()
            if is_share_expired(item, now)
        ]
        for tok in expired_tokens:
            shares.pop(tok, None)
            removed += 1
        stale_users = [
            uid for uid, st in USER_PASS_WAIT.items()
            if st.get("token") not in shares
        ]
        for uid in stale_users:
            USER_PASS_WAIT.pop(uid, None)
        if removed:
            save_data_unlocked(DB)
    return removed


def auto_cleanup_worker():
    """ব্যাকগ্রাউন্ডে প্রতি ৫ সেকেন্ড পরপর মেয়াদোত্তীর্ণ ফাইল চেক করে।"""
    while True:
        try:
            purge_expired_shares()
        except Exception as e:
            print(f"Cleanup error: {e}")
        time.sleep(5)


def parse_expiry_input(raw_text: str):
    """
    উদাহরণ:
    - '30' বা '30s' -> 30 সেকেন্ড
    - '5m' -> 300 সেকেন্ড (৫ মিনিট)
    - '2h' -> 7200 সেকেন্ড (২ ঘণ্টা)
    - '1d' -> 86400 সেকেন্ড (১ দিন)
    """
    s = (raw_text or "").strip().lower().replace(" ", "")
    if not s:
        return None
    unit = s[-1]
    mult = 1
    num_part = s
    if unit == "s":
        mult = 1
        num_part = s[:-1]
    elif unit == "m":
        mult = 60
        num_part = s[:-1]
    elif unit == "h":
        mult = 3600
        num_part = s[:-1]
    elif unit == "d":
        mult = 86400
        num_part = s[:-1]

    if not num_part.isdigit():
        return None
    val = int(num_part)
    if val <= 0:
        return None
    seconds = val * mult
    label = f"{val}s" if unit == "s" or s.isdigit() else f"{val}{unit}"
    return seconds, label


def generate_long_token(length: int = 36) -> str:
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    while True:
        token = "".join(secrets.choice(alphabet) for _ in range(length))
        if token not in DB["shares"]:
            return token


# ============================================================
# TELEGRAM API HELPERS
# ============================================================
def get_bot_username() -> str:
    global BOT_USERNAME
    if BOT_USERNAME:
        return BOT_USERNAME
    res = api_call("getMe", {})
    if res.get("ok"):
        BOT_USERNAME = res["result"].get("username", "")
    return BOT_USERNAME


def send_message(chat_id, text, reply_markup=None, disable_web_page_preview=False, parse_mode=None):
    params = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": disable_web_page_preview,
    }
    if parse_mode:
        params["parse_mode"] = parse_mode
    if reply_markup is not None:
        params["reply_markup"] = json.dumps(reply_markup)
    return api_call("sendMessage", params)


def edit_message_text(chat_id, message_id, text, reply_markup=None, parse_mode=None):
    params = {
        "chat_id": chat_id,
        "message_id": message_id,
        "text": text,
    }
    if parse_mode:
        params["parse_mode"] = parse_mode
    if reply_markup is not None:
        params["reply_markup"] = json.dumps(reply_markup)
    return api_call("editMessageText", params)


def delete_message(chat_id, message_id):
    return api_call(
        "deleteMessage",
        {
            "chat_id": chat_id,
            "message_id": message_id,
        },
    )


def answer_callback_query(callback_query_id, text="", show_alert=False):
    return api_call(
        "answerCallbackQuery",
        {
            "callback_query_id": callback_query_id,
            "text": text,
            "show_alert": show_alert,
        },
    )


def copy_message(chat_id, from_chat_id, message_id):
    return api_call(
        "copyMessage",
        {
            "chat_id": chat_id,
            "from_chat_id": from_chat_id,
            "message_id": message_id,
        },
    )


def forward_message(chat_id, from_chat_id, message_id):
    return api_call(
        "forwardMessage",
        {
            "chat_id": chat_id,
            "from_chat_id": from_chat_id,
            "message_id": message_id,
        },
    )


def get_chat_member(chat_id, user_id):
    return api_call(
        "getChatMember",
        {
            "chat_id": chat_id,
            "user_id": user_id,
        },
    )


def get_updates(offset=None):
    params = {"timeout": 15, "limit": 50}
    if offset:
        params["offset"] = offset
    return api_call("getUpdates", params)


# ============================================================
# KEYBOARDS
# ============================================================
def admin_main_keyboard() -> dict:
    return {
        "keyboard": [
            [{"text": "📤 File share"}, {"text": "📢 Set Notice"}],
            [{"text": "❌ Cancel"}],
        ],
        "resize_keyboard": True,
    }


def share_option_inline_keyboard() -> dict:
    return {
        "inline_keyboard": [
            [{"text": "🔐 Password + Limit", "callback_data": "share_opt:pw_limit"}],
            [{"text": "🔓 No Limit + No Password", "callback_data": "share_opt:open"}],
        ]
    }


def expiry_option_inline_keyboard() -> dict:
    return {
        "inline_keyboard": [
            [{"text": "♾️ Unlimited (মুছবে না)", "callback_data": "exp_opt:unlimited"}],
            [{"text": "⏳ সময় দিন (Auto Delete)", "callback_data": "exp_opt:timed"}],
        ]
    }


def build_join_keyboard(token: str) -> dict:
    rows = []
    for idx, ch in enumerate(PUBLIC_CHANNELS, start=1):
        rows.append([{"text": f"📢 Channel {idx} Join করুন", "url": ch["link"]}])
    rows.append([{"text": "✅ Done", "callback_data": f"verify:{token}"}])
    return {"inline_keyboard": rows}


def get_admin_welcome_text() -> str:
    return (
        "✨━━━━━━━━━━━━━━━━━━━━━━✨\n"
        "       👑 **ADMIN CONTROL PANEL** 👑\n"
        "✨━━━━━━━━━━━━━━━━━━━━━━✨\n\n"
        "স্বাগতম **HASAN**! আপনার বট এখন একদম রেডি ও ফাস্ট মোডে চলছে।\n\n"
        "🔹 **📤 File share**\n"
        "   ├ প্রাইভেট চ্যানেলে পোস্ট না করে বড় Share Link বানাবে\n"
        "   ├ `Password + Limit` বা `No Limit + No Password` বেছে নেওয়া যাবে\n"
        "   └ লিংক **Unlimited** থাকবে নাকি **সময় শেষে অটো মুছবে**, তা আপনিই ঠিক করবেন\n\n"
        "🔹 **📢 Set Notice**\n"
        "   └ সাধারণ ইউজারদের `/start`-এ অটো নোটিশ/ফরোয়ার্ড মেসেজ পাঠাবে\n\n"
        "🔹 **❌ Cancel**\n"
        "   └ চাপলে এখন থেকে যা পাঠাবেন শুধু **Private Channel**-এ যাবে\n\n"
        "✨━━━━━━━━━━━━━━━━━━━━━━✨"
    )


# ============================================================
# FORCE JOIN, PASSWORD/LIMIT, EXPIRY & FILE DELIVERY HELPERS
# ============================================================
def check_user_joined_all(user_id: int) -> bool:
    for ch in PUBLIC_CHANNELS:
        res = get_chat_member(ch["id"], user_id)
        if not res.get("ok"):
            return False
        status = res.get("result", {}).get("status", "")
        if status not in ("member", "administrator", "creator"):
            return False
    return True


def send_unlock_prompt(chat_id, token: str):
    text = (
        "🔒 ফাইলটি আনলক করতে নিচের ২টি Public চ্যানেলে জয়েন করুন।\n"
        "জয়েন করা হয়ে গেলে নিচের Done বাটনে চাপ দিন:"
    )
    return send_message(chat_id, text, reply_markup=build_join_keyboard(token))


def create_share_entry(
    src_chat_id: int,
    src_msg_id: int,
    password: str = None,
    limit: int = None,
    expires_at: float = None,
    expiry_label: str = "Unlimited",
) -> tuple[str, dict]:
    now = time.time()
    with DATA_LOCK:
        token = generate_long_token(36)
        entry = {
            "chat_id": src_chat_id,
            "message_id": src_msg_id,
            "created_at": now,
            "expires_at": expires_at,
            "expiry_label": expiry_label,
            "password": password,
            "limit": limit,
            "used": 0,
        }
        DB["shares"][token] = entry
        save_data_unlocked(DB)
    return token, entry


def format_share_link_message(token: str, entry: dict) -> str:
    username = get_bot_username()
    link_part = f"https://t.me/{username}?start={token}" if username else f"/start {token}"
    pw_text = f"`{entry['password']}`" if entry.get("password") else "নেই (No Password)"
    lim_text = f"{entry['limit']} জন" if entry.get("limit") is not None else "আনলিমিটেড (No Limit)"
    exp_label = entry.get("expiry_label") or ("Unlimited" if entry.get("expires_at") is None else "Timed")
    exp_text = "♾️ Unlimited (অটো মুছবে না)" if entry.get("expires_at") is None else f"⏳ {exp_label} পর অটো ডিলিট"

    return (
        "━━━━━━━━━━━━━━━━━━━━\n"
        "✅ **LONG SHARE LINK READY**\n"
        "━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🔗 `{link_part}`\n\n"
        f"📢 Channel Verify: বাধ্যতামূলক (২টি চ্যানেল)\n"
        f"🔐 Password: {pw_text}\n"
        f"👥 Open Limit: {lim_text}\n"
        f"🕒 Auto Delete: {exp_text}\n"
        "━━━━━━━━━━━━━━━━━━━━"
    )


def _render_loading_bar(val: int) -> str:
    filled = max(1, min(10, int(round((val / 1000) * 10))))
    bar = "▓" * filled + "░" * (10 - filled)
    pct = int(round((val / 1000) * 100))
    return (
        "⚡ **Preparing Your File...**\n\n"
        f"`[{bar}]` **{val}/1000** ({pct}%)"
    )


def play_fast_loading_and_welcome(chat_id: int) -> list[int]:
    """১ সেকেন্ডের ভেতর ১-১০০০ লোডিং দেখিয়ে ওয়েলকাম + টেলিগ্রাম ইমোজি পাঠায় এবং মেসেজ আইডি ফেরত দেয়।"""
    temp_msg_ids = []
    start_t = time.monotonic()

    first = send_message(chat_id, _render_loading_bar(1), parse_mode="Markdown")
    msg_id = first.get("result", {}).get("message_id") if first.get("ok") else None
    if msg_id:
        temp_msg_ids.append(msg_id)

    steps = [250, 520, 790, 1000]
    total_budget = 0.72  # ১ সেকেন্ডের কম সময়ে লোডিং শেষ করতে

    if msg_id:
        for idx, val in enumerate(steps):
            elapsed = time.monotonic() - start_t
            target_t = (total_budget / len(steps)) * (idx + 1)
            sleep_for = max(0.0, min(0.18, target_t - elapsed))
            if sleep_for > 0:
                time.sleep(sleep_for)
            edit_message_text(chat_id, msg_id, _render_loading_bar(val), parse_mode="Markdown")

    welcome_res = send_message(
        chat_id,
        "🎉 **স্বাগতম!** 🚀✨\nআপনার ফাইলটি এখন পাঠানো হচ্ছে...",
        parse_mode="Markdown",
    )
    w_id = welcome_res.get("result", {}).get("message_id") if welcome_res.get("ok") else None
    if w_id:
        temp_msg_ids.append(w_id)

    time.sleep(0.15)
    return temp_msg_ids


def proceed_after_join_check(chat_id: int, user_id: int, token: str):
    if not check_user_joined_all(user_id):
        send_unlock_prompt(chat_id, token)
        return

    purge_expired_shares()
    with DATA_LOCK:
        item = DB["shares"].get(token)
        if not item:
            send_message(chat_id, "❌ ফাইল লিংকটির মেয়াদ শেষ হয়ে গেছে অথবা লিংকটি সঠিক নয়।")
            return
        if item.get("limit") is not None and item.get("used", 0) >= item["limit"]:
            send_message(chat_id, "❌ এই ফাইলটি খোলার নির্ধারিত লিমিট শেষ হয়ে গেছে।")
            return
        pw = item.get("password")

    if pw:
        USER_PASS_WAIT[user_id] = {"token": token}
        send_message(
            chat_id,
            "🔑 এই ফাইলটি খুলতে **Password** লিখে পাঠান:",
            parse_mode="Markdown",
        )
        return

    deliver_shared_file(chat_id, user_id, token)


def deliver_shared_file(chat_id: int, user_id: int, token: str) -> bool:
    if not check_user_joined_all(user_id):
        send_unlock_prompt(chat_id, token)
        return False

    purge_expired_shares()
    with DATA_LOCK:
        item = DB["shares"].get(token)
        if not item:
            send_message(chat_id, "❌ ফাইল লিংকটির মেয়াদ শেষ হয়ে গেছে অথবা লিংকটি সঠিক নয়।")
            return False

        limit = item.get("limit")
        used = item.get("used", 0)
        if limit is not None and used >= limit:
            send_message(chat_id, "❌ এই ফাইলটি খোলার নির্ধারিত লিমিট শেষ হয়ে গেছে।")
            return False

        src_chat_id = item["chat_id"]
        src_msg_id = item["message_id"]

    temp_ids = play_fast_loading_and_welcome(chat_id)

    res = copy_message(chat_id, src_chat_id, src_msg_id)
    for mid in temp_ids:
        delete_message(chat_id, mid)

    if res.get("ok"):
        with DATA_LOCK:
            if token in DB["shares"]:
                DB["shares"][token]["used"] = DB["shares"][token].get("used", 0) + 1
                save_data_unlocked(DB)
        USER_PASS_WAIT.pop(user_id, None)
        return True

    send_message(chat_id, "❌ ফাইলটি পাঠানো যায়নি বা মূল মেসেজটি পাওয়া যায়নি।")
    return False


def deliver_admin_notice(user_chat_id):
    with DATA_LOCK:
        notice = dict(DB.get("notice", {}))
    mode = notice.get("mode", "none")

    if mode == "copy" and notice.get("from_chat_id") and notice.get("message_id"):
        res = forward_message(user_chat_id, notice["from_chat_id"], notice["message_id"])
        if res.get("ok"):
            return

    if mode == "text" and notice.get("text"):
        send_message(user_chat_id, notice["text"])
        return

    send_message(user_chat_id, "👋 স্বাগতম! কোনো ফাইল লিংক ছাড়া বটে প্রবেশ করেছেন।")


def set_admin_step(
    user_id: int,
    step: str,
    pending_msg=None,
    password=None,
    limit=None,
    expires_at=None,
    expiry_label: str = "Unlimited",
):
    ADMIN_STATE[user_id] = {
        "step": step,
        "pending_msg": pending_msg,
        "password": password,
        "limit": limit,
        "expires_at": expires_at,
        "expiry_label": expiry_label,
    }


def finalize_share_from_admin_state(chat_id: int, user_id: int, st: dict, expires_at, expiry_label: str):
    pending = st.get("pending_msg") or {}
    pw_val = st.get("password")
    lim_val = st.get("limit")
    token, entry = create_share_entry(
        pending["chat_id"],
        pending["message_id"],
        password=pw_val,
        limit=lim_val,
        expires_at=expires_at,
        expiry_label=expiry_label,
    )
    set_admin_step(user_id, "waiting_file_for_share")
    send_message(
        chat_id,
        format_share_link_message(token, entry),
        reply_markup=admin_main_keyboard(),
        disable_web_page_preview=True,
        parse_mode="Markdown",
    )


# ============================================================
# UPDATE HANDLERS
# ============================================================
def handle_message(msg: dict):
    purge_expired_shares()
    chat_id = msg["chat"]["id"]
    user_id = msg["from"]["id"]
    message_id = msg["message_id"]
    text = (msg.get("text") or "").strip()

    # /start <token> হ্যান্ডেল করা
    if text.startswith("/start"):
        parts = text.split(maxsplit=1)
        payload = parts[1].strip() if len(parts) > 1 else ""

        if payload:
            with DATA_LOCK:
                exists = payload in DB["shares"]
            if not exists:
                send_message(chat_id, "❌ এই লিংকটি সঠিক নয় অথবা নির্ধারিত সময় শেষে মুছে গেছে।")
                return

            if check_user_joined_all(user_id):
                proceed_after_join_check(chat_id, user_id, payload)
            else:
                send_unlock_prompt(chat_id, payload)
            return

        if user_id == ADMIN_ID:
            set_admin_step(user_id, "private_forward")
            send_message(
                chat_id,
                get_admin_welcome_text(),
                reply_markup=admin_main_keyboard(),
                parse_mode="Markdown",
            )
        else:
            deliver_admin_notice(chat_id)
        return

    # অ্যাডমিন হ্যান্ডলিং
    if user_id == ADMIN_ID:
        if text == "📤 File share":
            set_admin_step(user_id, "waiting_file_for_share")
            send_message(
                chat_id,
                "📥 **File Share মোড চালু হয়েছে!**\n"
                "এখন আপনার **File, ছবি, ভিডিও, Text বা Link** পাঠান — এটি **Private Channel**-এ যাবে না।\n"
                "বাতিল করতে **❌ Cancel** চাপুন।",
                reply_markup=admin_main_keyboard(),
                parse_mode="Markdown",
            )
            return

        if text == "📢 Set Notice":
            set_admin_step(user_id, "set_notice")
            send_message(
                chat_id,
                "📝 **Notice মোড চালু হয়েছে!**\n"
                "নোটিশটি **Text** হিসেবে লিখুন অথবা যেকোনো মেসেজ **Forward** করে দিন।\n"
                "বাতিল করতে **❌ Cancel** চাপুন।",
                reply_markup=admin_main_keyboard(),
                parse_mode="Markdown",
            )
            return

        if text == "❌ Cancel":
            set_admin_step(user_id, "private_forward")
            send_message(
                chat_id,
                "✅ বাতিল করা হয়েছে। এখন থেকে যা পাঠাবেন তা শুধু **Private forward** (Private চ্যানেলে যাবে) হবে।",
                reply_markup=admin_main_keyboard(),
                parse_mode="Markdown",
            )
            return

        st = ADMIN_STATE.get(user_id) or {"step": "private_forward"}
        step = st.get("step", "private_forward")

        # ১. ফাইল শেয়ারের জন্য ফাইল রিসিভ করে নিচে ২টা বাটন দেওয়া (Private চ্যানেলে যাবে না)
        if step == "waiting_file_for_share":
            set_admin_step(
                user_id,
                "choose_share_type",
                pending_msg={"chat_id": chat_id, "message_id": message_id},
            )
            send_message(
                chat_id,
                "⚙️ ফাইলটি কীভাবে শেয়ার করতে চান তা নিচের ২টি বাটন থেকে নির্বাচন করুন:",
                reply_markup=share_option_inline_keyboard(),
                parse_mode="Markdown",
            )
            return

        if step == "choose_share_type":
            send_message(
                chat_id,
                "⚠️ আগে নিচের ২টি বাটন থেকে যেকোনো একটি নির্বাচন করুন অথবা বাতিল করতে **❌ Cancel** চাপুন।",
                reply_markup=share_option_inline_keyboard(),
                parse_mode="Markdown",
            )
            return

        # ২. পাসওয়ার্ড গ্রহণ করা
        if step == "waiting_password":
            if not text:
                send_message(chat_id, "❌ দয়া করে একটি valid Password লিখুন:")
                return
            st["password"] = text
            st["step"] = "waiting_limit"
            ADMIN_STATE[user_id] = st
            send_message(
                chat_id,
                "👥 কতজন ইউজার এই ফাইলটি open করতে পারবে? সংখ্যায় **Limit** লিখুন (যেমন: `1`, `5`, `20`):",
                parse_mode="Markdown",
            )
            return

        # ৩. লিমিট গ্রহণ করে Expiry টাইপ জিজ্ঞেস করা
        if step == "waiting_limit":
            if not text.isdigit() or int(text) <= 0:
                send_message(chat_id, "❌ সঠিক সংখ্যা লিখুন (যেমন: `1`, `5`, `10`):", parse_mode="Markdown")
                return
            st["limit"] = int(text)
            st["step"] = "choose_expiry_type"
            ADMIN_STATE[user_id] = st
            send_message(
                chat_id,
                "🕒 এই লিংকটি কি **Unlimited** থাকবে নাকি নির্দিষ্ট সময় পর **Auto Delete** হবে?",
                reply_markup=expiry_option_inline_keyboard(),
                parse_mode="Markdown",
            )
            return

        if step == "choose_expiry_type":
            send_message(
                chat_id,
                "⚠️ নিচের ২টি বাটন থেকে **Unlimited** অথবা **সময় দিন** নির্বাচন করুন:",
                reply_markup=expiry_option_inline_keyboard(),
                parse_mode="Markdown",
            )
            return

        # ৪. অ্যাডমিনের দেওয়া সময় অনুযায়ী লিংক তৈরি করা
        if step == "waiting_expiry_time":
            parsed = parse_expiry_input(text)
            if not parsed:
                send_message(
                    chat_id,
                    "❌ সঠিক সময় লিখুন! উদাহরণ: `30s` (৩০ সেকেন্ড), `5m` (৫ মিনিট), `2h` (২ ঘণ্টা), `1d` (১ দিন) অথবা শুধু সংখ্যা `60` (সেকেন্ড)।",
                    parse_mode="Markdown",
                )
                return
            seconds, label = parsed
            expires_at = time.time() + seconds
            finalize_share_from_admin_state(chat_id, user_id, st, expires_at=expires_at, expiry_label=label)
            return

        # ৫. Set Notice মোড
        if step == "set_notice":
            with DATA_LOCK:
                if "forward_from" in msg or "forward_from_chat" in msg or not text:
                    DB["notice"] = {
                        "mode": "copy",
                        "text": "",
                        "from_chat_id": chat_id,
                        "message_id": message_id,
                    }
                else:
                    DB["notice"] = {
                        "mode": "text",
                        "text": text,
                        "from_chat_id": None,
                        "message_id": None,
                    }
                save_data_unlocked(DB)
            set_admin_step(user_id, "private_forward")
            send_message(
                chat_id,
                "✅ নোটিশ সফলভাবে সেভ হয়েছে! সাধারণ ইউজাররা লিংক ছাড়া `/start` দিলে এটি অটো তাদের কাছে যাবে।",
                reply_markup=admin_main_keyboard(),
                parse_mode="Markdown",
            )
            return

        # ৬. শুধুমাত্র "private_forward" (❌ Cancel দেওয়ার পর থেকে) Private চ্যানেলে যাবে
        if step == "private_forward":
            res = copy_message(STORAGE_CHANNEL_ID, chat_id, message_id)
            if res.get("ok"):
                send_message(
                    chat_id,
                    "✅ সফলভাবে Private চ্যানেলে পাঠানো হয়েছে।",
                    reply_markup=admin_main_keyboard(),
                )
            else:
                error_msg = res.get("description", "Unknown error")
                send_message(
                    chat_id,
                    f"❌ Private চ্যানেলে পাঠানো যায়নি!\n\nএরর: {error_msg}\n\n"
                    "(নিশ্চিত করুন বটটি আপনার চ্যানেলে অ্যাডমিন আছে এবং মেসেজ পোস্ট করার পারমিশন আছে।)",
                    reply_markup=admin_main_keyboard(),
                )
        return

    # সাধারণ ইউজার পাসওয়ার্ডের অপেক্ষায় থাকলে
    wait_info = USER_PASS_WAIT.get(user_id)
    if wait_info:
        token = wait_info["token"]
        if not check_user_joined_all(user_id):
            USER_PASS_WAIT.pop(user_id, None)
            send_unlock_prompt(chat_id, token)
            return

        with DATA_LOCK:
            item = DB["shares"].get(token)
        if not item:
            USER_PASS_WAIT.pop(user_id, None)
            send_message(chat_id, "❌ এই ফাইল লিংকটির মেয়াদ শেষ হয়ে গেছে।")
            return

        if text == item.get("password"):
            deliver_shared_file(chat_id, user_id, token)
        else:
            send_message(chat_id, "❌ Password ভুল হয়েছে! সঠিক Password আবার লিখুন:")
        return

    # সাধারণ ইউজার অন্য মেসেজ পাঠালে অ্যাডমিন নোটিশ
    deliver_admin_notice(chat_id)


def handle_callback_query(cq: dict):
    purge_expired_shares()
    cq_id = cq["id"]
    user_id = cq["from"]["id"]
    data = cq.get("data", "")
    msg = cq.get("message", {})
    chat_id = msg.get("chat", {}).get("id")
    message_id = msg.get("message_id")

    # অ্যাডমিনের শেয়ার অপশন বাটন হ্যান্ডলিং
    if data.startswith("share_opt:") and user_id == ADMIN_ID:
        opt = data.split(":", 1)[1].strip()
        st = ADMIN_STATE.get(user_id) or {}
        pending = st.get("pending_msg")
        if not pending or st.get("step") != "choose_share_type":
            answer_callback_query(cq_id, "❌ কোনো পেন্ডিং ফাইল পাওয়া যায়নি।", show_alert=True)
            return

        if opt == "open":
            st["password"] = None
            st["limit"] = None
            st["step"] = "choose_expiry_type"
            ADMIN_STATE[user_id] = st
            answer_callback_query(cq_id, "🕒 Expiry অপশন বেছে নিন")
            if chat_id and message_id:
                edit_message_text(
                    chat_id,
                    message_id,
                    "🔓 No Limit + No Password নির্বাচন করা হয়েছে।\n\nএবার লিংকটি কি **Unlimited** থাকবে নাকি সময় পর **Auto Delete** হবে?",
                    reply_markup=expiry_option_inline_keyboard(),
                    parse_mode="Markdown",
                )
            return

        if opt == "pw_limit":
            st["step"] = "waiting_password"
            ADMIN_STATE[user_id] = st
            answer_callback_query(cq_id, "🔐 Password ও Limit সেট করুন")
            if chat_id and message_id:
                edit_message_text(
                    chat_id,
                    message_id,
                    "🔐 Password + Limit নির্বাচন করা হয়েছে।\n\nএখন ফাইলটির জন্য একটি Password লিখে পাঠান:",
                )
            return

    # অ্যাডমিনের Expiry অপশন বাটন হ্যান্ডলিং
    if data.startswith("exp_opt:") and user_id == ADMIN_ID:
        opt = data.split(":", 1)[1].strip()
        st = ADMIN_STATE.get(user_id) or {}
        pending = st.get("pending_msg")
        if not pending or st.get("step") != "choose_expiry_type":
            answer_callback_query(cq_id, "❌ কোনো পেন্ডিং শেয়ার পাওয়া যায়নি।", show_alert=True)
            return

        if opt == "unlimited":
            answer_callback_query(cq_id, "♾️ Unlimited লিংক তৈরি হচ্ছে!")
            if chat_id and message_id:
                edit_message_text(chat_id, message_id, "♾️ Unlimited নির্বাচন করা হয়েছে।")
            if chat_id:
                finalize_share_from_admin_state(chat_id, user_id, st, expires_at=None, expiry_label="Unlimited")
            return

        if opt == "timed":
            st["step"] = "waiting_expiry_time"
            ADMIN_STATE[user_id] = st
            answer_callback_query(cq_id, "⏳ সময় লিখে পাঠান")
            if chat_id and message_id:
                edit_message_text(
                    chat_id,
                    message_id,
                    "⏳ কত সময় পর ফাইলটি অটো মুছে যাবে তা লিখুন:\n"
                    "উদাহরণ: `30s` (৩০ সেকেন্ড), `5m` (৫ মিনিট), `2h` (২ ঘণ্টা), `1d` (১ দিন) অথবা শুধু সংখ্যা `60`।",
                    parse_mode="Markdown",
                )
            return

    # ইউজারের Done ভেরিফিকেশন বাটন
    if data.startswith("verify:"):
        token = data.split(":", 1)[1].strip()
        if check_user_joined_all(user_id):
            answer_callback_query(cq_id, "✅ ভেরিফিকেশন সফল হয়েছে!")
            if chat_id and message_id:
                edit_message_text(
                    chat_id,
                    message_id,
                    "✅ উভয় চ্যানেলে জয়েন নিশ্চিত হয়েছে।",
                )
            if chat_id:
                proceed_after_join_check(chat_id, user_id, token)
        else:
            answer_callback_query(
                cq_id,
                "❌ এখনো ২টি চ্যানেলে জয়েন পূর্ণ হয়নি! আগে জয়েন করে তারপর Done চাপুন।",
                show_alert=True,
            )


# ============================================================
# RENDER HEALTH SERVER (Web Service এর জন্য $PORT bind করা)
# ============================================================
def _start_health_server():
    import http.server
    import socketserver

    port = int(os.environ.get("PORT", "8080"))

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Bot is running")

        def log_message(self, *args):
            pass

    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("0.0.0.0", port), _Handler) as httpd:
        httpd.serve_forever()


# ============================================================
# MAIN LOOP
# ============================================================
def main():
    threading.Thread(target=_start_health_server, daemon=True).start()
    threading.Thread(target=auto_cleanup_worker, daemon=True).start()
    get_bot_username()
    print("Bot started (Custom Expiry + 1-1000 Fast Loading + Auto Cleanup active)...")
    offset = 0
    while True:
        try:
            resp = get_updates(offset)
            if resp.get("ok"):
                for update in resp["result"]:
                    offset = update["update_id"] + 1

                    if "message" in update:
                        handle_message(update["message"])
                    elif "callback_query" in update:
                        handle_callback_query(update["callback_query"])
            else:
                time.sleep(0.5)
        except KeyboardInterrupt:
            print("Bot stopped.")
            break
        except Exception as e:
            print(f"Unexpected error: {e}")
            time.sleep(1)


if __name__ == "__main__":
    main()