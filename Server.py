import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib import error, request

from flask import Flask, jsonify, request as flask_request, send_from_directory

BASE_DIR = Path(__file__).resolve().parent
WEB_APP_DIR = BASE_DIR / "web-app"
STORAGE_DIR = BASE_DIR / "storage"
ORDERS_FILE = STORAGE_DIR / "orders.jsonl"

BOT_TOKEN = (os.getenv("BOT_TOKEN") or os.getenv("TELEGRAM_TOKEN") or "").strip()
ADMIN_CHAT_ID = (os.getenv("ADMIN_CHAT_ID") or "8887641063").strip()
NATCASH_NUMBER = (os.getenv("NATCASH_NUMBER") or "").strip()
GOOGLE_CLIENT_ID = (os.getenv("GOOGLE_CLIENT_ID") or "").strip()
DATABASE_URL = (os.getenv("DATABASE_URL") or "").strip()
WEBHOOK_SECRET = (os.getenv("WEBHOOK_SECRET") or "").strip()

app = Flask(__name__, static_folder=str(WEB_APP_DIR), static_url_path="")
app.secret_key = os.getenv("SECRET_KEY") or os.urandom(24).hex()

PG_POOL = None


def init_db() -> None:
    """Crée la table des commandes si DATABASE_URL est configuré et psycopg2 est installé."""
    global PG_POOL
    if not DATABASE_URL:
        return
    try:
        import psycopg2
    except ImportError:
        app.logger.warning("psycopg2 non installé : stockage repli sur storage/orders.jsonl")
        return

    dsn = DATABASE_URL.replace("postgres://", "postgresql://", 1)
    try:
        conn = psycopg2.connect(dsn, connect_timeout=5)
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS shadow_orders (
                        id TEXT PRIMARY KEY,
                        plan TEXT NOT NULL,
                        role TEXT NOT NULL,
                        user_label TEXT NOT NULL,
                        telegram TEXT NOT NULL,
                        player_id TEXT NOT NULL,
                        tx_ref TEXT NOT NULL,
                        notes TEXT,
                        created_at TEXT NOT NULL
                    )
                    """
                )
        conn.close()
        PG_POOL = dsn
    except Exception as exc:
        app.logger.warning("Init PostgreSQL ignorée (%s) : repli fichier local", exc)


def save_order(order: dict) -> str:
    """Enregistre la commande dans PostgreSQL si dispo, sinon dans storage/orders.jsonl."""
    if PG_POOL:
        try:
            import psycopg2

            conn = psycopg2.connect(PG_POOL, connect_timeout=5)
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO shadow_orders
                            (id, plan, role, user_label, telegram, player_id, tx_ref, notes, created_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            order["id"],
                            order["plan"],
                            order["role"],
                            order["user"],
                            order["telegram"],
                            order["player_id"],
                            order["tx_ref"],
                            order["notes"],
                            order["timestamp"],
                        ),
                    )
            conn.close()
            return "Enregistrée (PostgreSQL)"
        except Exception as exc:
            app.logger.warning("Écriture PostgreSQL échouée (%s) : repli JSONL", exc)

    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    with ORDERS_FILE.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(order, ensure_ascii=False) + "\n")
    return "Enregistrée (local)"


def send_telegram_message(chat_id: str, text: str) -> bool:
    if not BOT_TOKEN or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
    req = request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with request.urlopen(req, timeout=8) as resp:
            return 200 <= resp.status < 300
    except (error.URLError, TimeoutError, Exception) as exc:
        app.logger.warning("Envoi Telegram échoué : %s", exc)
        return False


init_db()


@app.get("/")
@app.get("/index.html")
def serve_index():
    index_path = WEB_APP_DIR / "index.html"
    if not index_path.is_file():
        return jsonify({"ok": False, "error": "web-app/index.html introuvable"}), 404
    return send_from_directory(str(WEB_APP_DIR), "index.html")


@app.get("/health")
def health():
    return jsonify({"ok": True, "service": "nox", "has_web_app": (WEB_APP_DIR / "index.html").is_file()})


@app.get("/api/config")
def api_config():
    return jsonify(
        {
            "ok": True,
            "bot_username": "shadow_pass_bot",
            "admin_chat_id": ADMIN_CHAT_ID,
            "natcash_number": NATCASH_NUMBER,
            "google_client_id": GOOGLE_CLIENT_ID,
            "bot_configured": bool(BOT_TOKEN),
            "db_configured": bool(PG_POOL),
        }
    )


@app.post("/api/orders")
def api_orders():
    data = flask_request.get_json(silent=True) or {}
    order = {
        "id": f"SP-{uuid.uuid4().hex[:6].upper()}",
        "plan": str(data.get("plan") or "").strip(),
        "role": str(data.get("role") or "Client").strip(),
        "user": str(data.get("user") or "Invité").strip(),
        "telegram": str(data.get("telegram") or "").strip(),
        "player_id": str(data.get("player_id") or "").strip(),
        "tx_ref": str(data.get("tx_ref") or "").strip(),
        "notes": str(data.get("notes") or "").strip(),
        "timestamp": str(data.get("timestamp") or datetime.now(timezone.utc).isoformat()),
    }

    if not order["plan"] or not order["player_id"]:
        return jsonify({"ok": False, "error": "plan et player_id sont requis"}), 400

    storage_status = save_order(order)

    tg_text = (
        f"SHADOW PASS ORDER ({order['id']})\n"
        f"Rôle: {order['role']} | Utilisateur: {order['user']}\n"
        f"Pass: {order['plan']}\n"
        f"Telegram: {order['telegram']}\n"
        f"Free Fire ID: {order['player_id']}\n"
        f"NatCash: {order['tx_ref']}\n"
        f"Date: {order['timestamp']}"
    )
    notified = send_telegram_message(ADMIN_CHAT_ID, tg_text)

    status = "Envoyée à Telegram" if notified else storage_status
    return jsonify({"ok": True, "order_id": order["id"], "status": status, "telegram_notified": notified})


@app.post("/webhook/telegram")
def telegram_webhook():
    if WEBHOOK_SECRET:
        header_secret = flask_request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if header_secret != WEBHOOK_SECRET:
            return jsonify({"ok": False}), 403

    update = flask_request.get_json(silent=True) or {}
    msg = update.get("message") or update.get("edited_message") or {}
    chat_id = str((msg.get("chat") or {}).get("id") or "")
    text = (msg.get("text") or "").strip()

    if chat_id and text.startswith("/start"):
        send_telegram_message(
            chat_id,
            "Bienvenue sur SHADOW PASS.\n"
            "Boutique : https://nox-production-20b5f7c6.up.railway.app/\n"
            "Commandes : /id , /status",
        )
    elif chat_id and text == "/id":
        send_telegram_message(chat_id, f"Ton chat_id : {chat_id}")
    elif chat_id and text == "/status":
        send_telegram_message(chat_id, "Service nox en ligne.")

    return jsonify({"ok": True})


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8080"))
    app.run(host="0.0.0.0", port=port)
