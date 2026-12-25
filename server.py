"""SHADOW PASS v3 — Flask + PostgreSQL (SQLite en secours) + bot Telegram admin conversationnel."""
import hashlib, hmac, json, os, re, secrets, threading, time
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
from zoneinfo import ZoneInfo

import requests
from flask import Flask, Response, jsonify, request, send_from_directory

HTI = ZoneInfo("America/Port-au-Prince")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_APP_DIR = os.path.join(BASE_DIR, "web-app")
os.makedirs(WEB_APP_DIR, exist_ok=True)

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
USE_PG = DATABASE_URL.startswith("postgres")
if USE_PG:
    import psycopg2, psycopg2.extras
else:
    import sqlite3
DB_PATH = os.path.join(os.environ.get("DATA_DIR", BASE_DIR), "shadow_pass.db")

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_CHAT_ID = os.environ.get("ADMIN_CHAT_ID", "8887641063").strip()
NATCASH_NUMBER = os.environ.get("NATCASH_NUMBER", "+509 56466804").strip()
TELEGRAM_CONTACT = os.environ.get("TELEGRAM_CONTACT", "Kaizen_sensi").lstrip("@").strip()
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
SECRET_KEY = os.environ.get("SECRET_KEY", "")
if not SECRET_KEY:
    SECRET_KEY = secrets.token_hex(32)
    print("ATTENTION: SECRET_KEY absent -> les clients seront déconnectés à chaque redémarrage.")

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
TABLES = ["users", "products", "product_options", "orders", "order_items", "notifications", "gifts", "gift_claims", "announcements", "settings"]
CAT_LABEL = {"panel": "Pass Panel", "vpn": "VPN", "whatsapp": "Bot WhatsApp", "custom": "Autres"}


# ------------------------------------------------------------------ base de données
def connect():
    if USE_PG:
        return psycopg2.connect(DATABASE_URL)
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    return c


class Tx:
    def __init__(self, conn):
        self.conn = conn
        self.cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) if USE_PG else conn.cursor()

    def run(self, sql, params=()):
        self.cur.execute(sql.replace("?", "%s") if USE_PG else sql, params)
        return [dict(r) for r in self.cur.fetchall()] if self.cur.description else []

    def one(self, sql, params=()):
        r = self.run(sql, params)
        return r[0] if r else None


@contextmanager
def tx():
    conn = connect()
    t = Tx(conn)
    try:
        yield t
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def q(sql, params=()):
    with tx() as t:
        return t.run(sql, params)


def q1(sql, params=()):
    r = q(sql, params)
    return r[0] if r else None


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def to_ht(iso_utc):
    try:
        dt = datetime.strptime(iso_utc, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return dt.astimezone(HTI).strftime("%d/%m/%Y %H:%M")
    except Exception:
        return iso_utc


def now_ht_label():
    return datetime.now(HTI).strftime("%d/%m/%Y %H:%M")


def init_db():
    ID = "SERIAL PRIMARY KEY" if USE_PG else "INTEGER PRIMARY KEY AUTOINCREMENT"
    stmts = [
        f"CREATE TABLE IF NOT EXISTS users (id {ID}, email TEXT UNIQUE NOT NULL, name TEXT DEFAULT '', created_at TEXT NOT NULL)",
        f"CREATE TABLE IF NOT EXISTS sessions (id {ID}, user_id INTEGER NOT NULL, token_hash TEXT UNIQUE NOT NULL, device_fp TEXT NOT NULL, created_at TEXT NOT NULL, last_seen TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS products (slug TEXT PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL, device TEXT NOT NULL, description TEXT NOT NULL, compat TEXT NOT NULL, vip INTEGER NOT NULL DEFAULT 0, sort INTEGER NOT NULL DEFAULT 0)",
        f"CREATE TABLE IF NOT EXISTS product_options (id {ID}, product_slug TEXT NOT NULL, label TEXT NOT NULL, price_htg INTEGER NOT NULL, sort INTEGER NOT NULL DEFAULT 0)",
        f"CREATE TABLE IF NOT EXISTS orders (id {ID}, order_code TEXT UNIQUE NOT NULL, user_id INTEGER NOT NULL, email TEXT NOT NULL, total_htg INTEGER NOT NULL, transcode_12 TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'to_verify', reject_reason TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, delivered_at TEXT DEFAULT '')",
        f"CREATE TABLE IF NOT EXISTS order_items (id {ID}, order_id INTEGER NOT NULL, product_slug TEXT NOT NULL, product_name TEXT NOT NULL, category TEXT NOT NULL DEFAULT 'panel', option_label TEXT NOT NULL, price_htg INTEGER NOT NULL, delivery_link TEXT DEFAULT '', delivery_key TEXT DEFAULT '', delivery_video TEXT DEFAULT '')",
        f"CREATE TABLE IF NOT EXISTS notifications (id {ID}, user_id INTEGER NOT NULL, title TEXT NOT NULL, message TEXT NOT NULL, ref_code TEXT DEFAULT '', kind TEXT DEFAULT '', is_read INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL)",
        f"CREATE TABLE IF NOT EXISTS gifts (id {ID}, title TEXT NOT NULL, description TEXT DEFAULT '', link TEXT DEFAULT '', key_value TEXT DEFAULT '', video TEXT DEFAULT '', created_at TEXT NOT NULL)",
        f"CREATE TABLE IF NOT EXISTS gift_claims (id {ID}, gift_id INTEGER NOT NULL, user_id INTEGER NOT NULL, claimed_at TEXT NOT NULL, UNIQUE (gift_id, user_id))",
        f"CREATE TABLE IF NOT EXISTS announcements (id {ID}, message TEXT NOT NULL, created_at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '')",
    ]
    with tx() as t:
        for s in stmts:
            t.run(s)
        if not t.one("SELECT 1 AS x FROM products LIMIT 1"):
            seed = [
                ("pass-android", "Pass Android Panel", "panel", "Android", "VPN optimisé : fichiers plus légers, connexion plus stable, moins de chauffe du téléphone.", "Android 8 et plus", 0,
                 [("2 jours", 701), ("7 jours", 1178), ("30 jours", 2244), ("Permanent", 14331)]),
                ("pass-iphone", "Pass iPhone Panel", "panel", "iPhone", "VPN optimisé : fichiers plus légers, connexion plus stable, moins de chauffe du téléphone.", "iOS 14 et plus", 0,
                 [("1 jour", 701), ("7 jours", 1178), ("Permanent", 14310)]),
                ("pass-emulateur", "Pass Émulateur Panel", "panel", "Émulateur", "VPN optimisé : fichiers plus légers, connexion plus stable, moins de chauffe de l'appareil.", "Émulateurs PC courants", 0,
                 [("1 jour", 701), ("15 jours", 1404), ("30 jours", 2584), ("Permanent", 14331)]),
                ("vpn-standard-android", "VPN Standard Android", "vpn", "Android", "Connexion plus stable sur Free Fire.", "Android 8 et plus", 0, [("30 jours", 405)]),
                ("vpn-vip-android", "VPN VIP Pro Android", "vpn", "Android", "Connexion prioritaire et plus stable sur Free Fire.", "Android 8 et plus", 1, [("45 jours", 600)]),
                ("vpn-standard-iphone", "VPN Standard iPhone", "vpn", "iPhone", "Connexion plus stable sur Free Fire.", "iOS 14 et plus", 0, [("30 jours", 450)]),
                ("vpn-vip-iphone", "VPN VIP Pro iPhone", "vpn", "iPhone", "Connexion prioritaire et plus stable sur Free Fire.", "iOS 14 et plus", 1, [("45 jours", 650)]),
                ("bot-whatsapp", "Bot WhatsApp", "whatsapp", "WhatsApp", "Bot WhatsApp prêt à l'emploi pour ton business.", "Tous appareils", 0, [("30 jours", 500)]),
            ]
            for i, (slug, name, cat, dev, desc, compat, vip, opts) in enumerate(seed):
                t.run("INSERT INTO products (slug, name, category, device, description, compat, vip, sort) VALUES (?,?,?,?,?,?,?,?)",
                      (slug, name, cat, dev, desc, compat, vip, i))
                for j, (label, price) in enumerate(opts):
                    t.run("INSERT INTO product_options (product_slug, label, price_htg, sort) VALUES (?,?,?,?)", (slug, label, price, j))
        for k in ("tuto_video", "support_note"):
            t.run("INSERT INTO settings (key, value) VALUES (?, '') ON CONFLICT DO NOTHING", (k,))


def get_settings():
    return {r["key"]: r["value"] for r in q("SELECT key, value FROM settings")}


def latest_announcement():
    r = q1("SELECT message, created_at FROM announcements ORDER BY id DESC LIMIT 1")
    return r["message"] if r else ""


# ------------------------------------------------------------------ authentification (Google uniquement)
def hash_token(raw):
    return hashlib.sha256(f"{SECRET_KEY}:{raw}".encode()).hexdigest()


def device_fp():
    raw = f"{(request.headers.get('User-Agent') or '').strip()}|{(request.headers.get('X-Device-Id') or '').strip()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def current_user():
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None
    row = q1("""SELECT s.id AS sid, s.device_fp, u.id, u.email, u.name FROM sessions s
                JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?""", (hash_token(auth[7:].strip()),))
    if not row or not hmac.compare_digest(row["device_fp"], device_fp()):
        return None
    q("UPDATE sessions SET last_seen=? WHERE id=?", (now(), row["sid"]))
    return {"id": row["id"], "email": row["email"], "name": row["name"]}


def auth_required(fn):
    @wraps(fn)
    def w(*a, **k):
        u = current_user()
        if not u:
            return jsonify({"ok": False, "error": "Session expirée. Reconnecte-toi avec Google."}), 401
        request.user = u
        return fn(*a, **k)
    return w


_hits = {}


def too_many(key, n=20, win=600):
    t = time.time()
    hits = [x for x in _hits.get(key, []) if t - x < win] + [t]
    _hits[key] = hits
    return len(hits) > n


def notify(user_id, title, message, ref_code="", kind=""):
    q("INSERT INTO notifications (user_id, title, message, ref_code, kind, is_read, created_at) VALUES (?,?,?,?,?,0,?)",
      (user_id, title, message, ref_code, kind, now()))


def notify_all(title, message, kind=""):
    q("INSERT INTO notifications (user_id, title, message, ref_code, kind, is_read, created_at) SELECT id, ?, ?, '', ?, 0, ? FROM users",
      (title, message, kind, now()))


# ------------------------------------------------------------------ Telegram
def tg(method, data=None, files=None):
    if not BOT_TOKEN:
        return {"ok": False}
    try:
        return requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/{method}", data=data, files=files, timeout=25).json()
    except Exception as e:
        return {"ok": False, "description": str(e)}


def tg_send(text, markup=None):
    d = {"chat_id": ADMIN_CHAT_ID, "text": text, "parse_mode": "HTML"}
    if markup:
        d["reply_markup"] = json.dumps(markup)
    return tg("sendMessage", d)


def esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


MAIN_MENU = {"inline_keyboard": [
    [{"text": "🧾 Commandes en attente", "callback_data": "menu:orders"}],
    [{"text": "🛠 Produits", "callback_data": "menu:products"}, {"text": "🎁 Cadeau Pass", "callback_data": "menu:gift"}],
    [{"text": "📢 Annonce", "callback_data": "menu:announce"}, {"text": "💰 Finances", "callback_data": "menu:finance"}],
    [{"text": "🔗 Liens & Vidéos", "callback_data": "menu:links"}, {"text": "💾 Sauvegarde", "callback_data": "menu:backup"}],
]}


def send_main_menu(text="Menu administrateur SHADOW PASS :"):
    tg_send(text, MAIN_MENU)


# ------------------------------------------------------------------ catalogue
def catalog():
    prods = q("SELECT * FROM products ORDER BY category, sort")
    opts = q("SELECT * FROM product_options ORDER BY sort, id")
    by_slug = {}
    for o in opts:
        by_slug.setdefault(o["product_slug"], []).append({"id": o["id"], "label": o["label"], "price_htg": o["price_htg"]})
    out = []
    for p in prods:
        p["vip"] = bool(p["vip"])
        p["options"] = by_slug.get(p["slug"], [])
        p["category_label"] = CAT_LABEL.get(p["category"], p["category"])
        if p["options"]:
            out.append(p)
    return out


def stats():
    r = q1("""SELECT COUNT(*) AS orders, COALESCE(SUM(CASE WHEN status='to_verify' THEN 1 ELSE 0 END),0) AS pending,
              COALESCE(SUM(CASE WHEN status='approved' THEN 1 ELSE 0 END),0) AS approved, COALESCE(SUM(CASE WHEN status='rejected' THEN 1 ELSE 0 END),0) AS rejected,
              COALESCE(SUM(CASE WHEN status='delivered' THEN 1 ELSE 0 END),0) AS delivered,
              COALESCE(SUM(CASE WHEN status IN ('approved','delivered') THEN total_htg ELSE 0 END),0) AS revenue FROM orders""")
    r["clients"] = q1("SELECT COUNT(*) AS n FROM users")["n"]
    return r


# ------------------------------------------------------------------ commandes : logique
def order_full(code):
    o = q1("SELECT * FROM orders WHERE order_code=?", (code,))
    if not o:
        return None
    o["items"] = q("SELECT * FROM order_items WHERE order_id=?", (o["id"],))
    return o


def send_order_to_admin(o):
    lines = "\n".join(f"  • {esc(it['product_name'])} · {esc(it['option_label'])} · {it['price_htg']} HTG" for it in o["items"])
    caption = (f"🧾 <b>NOUVELLE COMMANDE SHADOW PASS</b>\n\n"
               f"Le client <code>{esc(o['email'])}</code> a passé la commande <code>{o['order_code']}</code> :\n{lines}\n\n"
               f"💰 Total : <b>{o['total_htg']} HTG</b>\n🔢 Transcode : <code>{o['transcode_12']}</code>\n"
               f"🕒 {to_ht(o['created_at'])} (heure d'Haïti)\n\nVérifie le paiement NatCash avant d'approuver.")
    markup = {"inline_keyboard": [[{"text": "✅ Approuver", "callback_data": f"ap:{o['order_code']}"},
                                   {"text": "❌ Refuser", "callback_data": f"rj:{o['order_code']}"}]]}
    data = {"chat_id": ADMIN_CHAT_ID, "caption": caption, "parse_mode": "HTML", "reply_markup": json.dumps(markup)}
    proof = o.get("_proof_bytes")
    if proof:
        tg("sendPhoto", data, {"photo": ("preuve.jpg", proof)})
    else:
        tg_send(caption, markup)


def approve_order(code):
    o = q1("UPDATE orders SET status='approved', updated_at=? WHERE order_code=? AND status='to_verify' RETURNING *", (now(), code))
    if not o:
        return None
    notify(o["user_id"], f"✅ Commande {code} approuvée", "L'administrateur a approuvé votre paiement. En attente de votre livraison.", code, "approved")
    return o


def reject_order(code, reason):
    o = q1("UPDATE orders SET status='rejected', reject_reason=?, updated_at=? WHERE order_code=? AND status='to_verify' RETURNING *", (reason, now(), code))
    if o:
        notify(o["user_id"], f"❌ Commande {code} refusée", reason or f"Paiement non validé. Contacte @{TELEGRAM_CONTACT}.", code, "rejected")
    return o


def finalize_delivery(code, items_data):
    o = order_full(code)
    if not o or o["status"] != "approved":
        return False
    with tx() as t:
        for it, d in zip(o["items"], items_data):
            t.run("UPDATE order_items SET delivery_link=?, delivery_key=?, delivery_video=? WHERE id=?",
                  (d.get("link", ""), d.get("key", ""), d.get("video", ""), it["id"]))
        t.run("UPDATE orders SET status='delivered', delivered_at=?, updated_at=? WHERE order_code=?", (now(), now(), code))
    notify(o["user_id"], f"🔑 Commande {code} livrée", "Ta livraison est disponible dans l'onglet Commandes.", code, "delivered")
    return True


# ------------------------------------------------------------------ bot : état de conversation admin (un seul admin)
STATE = {}


def reset_state():
    STATE.clear()


def ask(text, markup=None):
    tg_send(text + ("\n\n<i>Envoie /annuler à tout moment pour arrêter.</i>" if not markup else ""), markup)


def start_deliver_flow(code):
    o = order_full(code)
    if not o:
        return
    STATE["flow"], STATE["data"] = "deliver", {"code": code, "items": [], "step": 0}
    ask_deliver_step()


def ask_deliver_step():
    d = STATE["data"]
    o = order_full(d["code"])
    i = d["step"]
    if i >= len(o["items"]):
        lines = "\n".join(f"{j+1}. {esc(o['items'][j]['product_name'])} ({esc(o['items'][j]['option_label'])})\n"
                           f"   Lien : {esc(x.get('link') or '—')}\n   {'Version' if o['items'][j]['category']=='vpn' else 'Clé'} : {esc(x.get('key') or '—')}\n   Vidéo : {esc(x.get('video') or '—')}"
                           for j, x in enumerate(d["items"]))
        tg_send(f"Récapitulatif de la livraison pour <code>{d['code']}</code> :\n\n{lines}",
                {"inline_keyboard": [[{"text": "✅ Confirmer la livraison", "callback_data": "dlv:confirm"},
                                      {"text": "✏️ Recommencer", "callback_data": "dlv:restart"}],
                                     [{"text": "❌ Annuler", "callback_data": "dlv:cancel"}]]})
        STATE["flow"] = "deliver_confirm"
        return
    it = o["items"][i]
    keylabel = "version" if it["category"] == "vpn" else "clé / identifiants"
    fields = ["lien d'installation", keylabel, "vidéo explicative"]
    cur = d.get("_cur", [])
    ask(f"Livraison {i+1}/{len(o['items'])} — <b>{esc(it['product_name'])}</b> ({esc(it['option_label'])})\nDonne le <b>{fields[len(cur)]}</b> (ou /skip) :")


def handle_deliver_text(text):
    d = STATE["data"]
    cur = d.setdefault("_cur", [])
    cur.append("" if text == "/skip" else text.strip())
    if len(cur) < 3:
        ask_deliver_step()
        return
    link, key, video = cur
    d["items"].append({"link": link, "key": key, "video": video})
    d["_cur"] = []
    d["step"] += 1
    ask_deliver_step()


def start_add_product_flow():
    STATE["flow"], STATE["step"], STATE["data"] = "add_product_name", 0, {}
    ask("Nom du nouveau produit (ex. PASS ÉMULATEUR, ou un nom libre comme FLOURITE iOS IPA OB56) :")


def handle_add_product_name(text):
    STATE["data"]["name"] = text.strip()
    STATE["flow"] = "add_product_cat"
    tg_send("Catégorie du produit :", {"inline_keyboard": [
        [{"text": "🛡 Pass Panel", "callback_data": "cat:panel"}, {"text": "🌐 VPN", "callback_data": "cat:vpn"}],
        [{"text": "💬 Bot WhatsApp", "callback_data": "cat:whatsapp"}, {"text": "✨ Autre", "callback_data": "cat:custom"}]]})


ADD_FIELDS = ["device", "description", "compat", "vip"]
ADD_PROMPTS = {
    "device": "Appareil concerné (ex. Android, iPhone, Émulateur) :",
    "description": "Courte description du produit :",
    "compat": "Compatibilité (ex. Android 8 et plus) :",
    "vip": "Ce produit donne-t-il accès au channel privé VIP ? (oui / non) :",
}


def handle_add_product_fields(text):
    d = STATE["data"]
    field = ADD_FIELDS[STATE["step"]]
    d[field] = text.strip()
    STATE["step"] += 1
    if STATE["step"] < len(ADD_FIELDS):
        ask(ADD_PROMPTS[ADD_FIELDS[STATE["step"]]])
    else:
        d["options"] = []
        STATE["flow"], STATE["step"] = "add_product_duration", 0
        ask("Durée de cette option (ex. 1 jour, 7 jours, Permanent) :")


def handle_add_product_duration(text):
    STATE["data"]["_label"] = text.strip()
    STATE["flow"] = "add_product_price"
    ask("Prix en HTG pour cette durée :")


def handle_add_product_price(text):
    try:
        price = int(re.sub(r"[^\d]", "", text))
    except ValueError:
        ask("Donne un nombre valide, ex. 701.")
        return
    d = STATE["data"]
    d["options"].append((d.pop("_label"), price))
    recap = "\n".join(f"  • {esc(l)} = {p} HTG" for l, p in d["options"])
    tg_send(f"Options ajoutées jusqu'ici :\n{recap}", {"inline_keyboard": [
        [{"text": "➕ Ajouter une durée", "callback_data": "optloop:add"}],
        [{"text": "✅ Envoyer sur le site", "callback_data": "optloop:send"}]]})
    STATE["flow"] = "add_product_loop"


def finalize_add_product():
    d = STATE["data"]
    slug = re.sub(r"[^a-z0-9]+", "-", d["name"].lower()).strip("-") or ("produit-" + secrets.token_hex(2))
    with tx() as t:
        if t.one("SELECT 1 AS x FROM products WHERE slug=?", (slug,)):
            slug += "-" + secrets.token_hex(2)
        t.run("INSERT INTO products (slug, name, category, device, description, compat, vip, sort) VALUES (?,?,?,?,?,?,?,50)",
              (slug, d["name"], d["cat"], d["device"], d["description"], d["compat"], 1 if d["vip"].lower().startswith("o") else 0))
        for j, (label, price) in enumerate(d["options"]):
            t.run("INSERT INTO product_options (product_slug, label, price_htg, sort) VALUES (?,?,?,?)", (slug, label, price, j))
    tg_send(f"✅ Produit <b>{esc(d['name'])}</b> ajouté dans « {CAT_LABEL.get(d['cat'], d['cat'])} » avec {len(d['options'])} option(s). Il est déjà visible sur le site.")
    reset_state()
    send_main_menu()


def start_price_flow():
    rows = catalog()
    txt = "\n".join(f"<code>{p['slug']}</code> ({CAT_LABEL.get(p['category'],p['category'])}) : " +
                    ", ".join(f"{o['label']}={o['price_htg']}" for o in p["options"]) for p in rows)
    STATE["flow"], STATE["data"] = "edit_price", {}
    ask(f"Produits actuels :\n{txt}\n\nEnvoie : <code>produit:durée=nouveauprix</code>\nEx. <code>pass-android:Permanent=15000</code>")


def handle_price_text(text):
    m = re.match(r"\s*([\w-]+)\s*:\s*(.+?)\s*=\s*(\d+)\s*$", text)
    if not m:
        ask("Format invalide. Exemple : pass-android:Permanent=15000")
        return
    slug, label, price = m.group(1), m.group(2), int(m.group(3))
    opt = q1("SELECT id FROM product_options WHERE product_slug=? AND LOWER(label)=LOWER(?)", (slug, label))
    if not opt:
        ask("Produit ou durée introuvable. Vérifie l'orthographe (voir le slug entre <code></code>) et réessaie, ou /annuler.")
        return
    q("UPDATE product_options SET price_htg=? WHERE id=?", (price, opt["id"]))
    tg_send(f"✅ Prix mis à jour : {esc(slug)} / {esc(label)} = {price} HTG.")
    reset_state()
    send_main_menu()


def start_gift_flow():
    STATE["flow"], STATE["step"], STATE["data"] = "gift", 0, {}
    ask("Titre du cadeau (ex. Cadeau de Noël — VPN offert) :")


GIFT_FIELDS = ["title", "description", "link", "key_value", "video"]
GIFT_PROMPTS = {
    "title": "Titre du cadeau :",
    "description": "Petite description du cadeau :",
    "link": "Lien d'installation à donner (ou /skip) :",
    "key_value": "Clé / version à donner (ou /skip) :",
    "video": "Lien de la vidéo explicative (ou /skip) :",
}


def handle_gift_text(text):
    d = STATE["data"]
    field = GIFT_FIELDS[STATE["step"]]
    d[field] = "" if text == "/skip" else text.strip()
    STATE["step"] += 1
    if STATE["step"] < len(GIFT_FIELDS):
        ask(GIFT_PROMPTS[GIFT_FIELDS[STATE["step"]]])
    else:
        q("INSERT INTO gifts (title, description, link, key_value, video, created_at) VALUES (?,?,?,?,?,?)",
          (d["title"], d["description"], d["link"], d["key_value"], d["video"], now()))
        notify_all(f"🎁 Nouveau cadeau : {d['title']}", "Va dans l'onglet Cadeau pour le récupérer.", "gift")
        tg_send(f"🎁 Cadeau <b>{esc(d['title'])}</b> publié et notifié à tous les clients.")
        reset_state()
        send_main_menu()


def start_announce_flow():
    STATE["flow"], STATE["data"] = "announce", {}
    ask("Écris le texte de l'annonce à afficher sur le site et à envoyer à tous les clients :")


def handle_announce_text(text):
    msg = text.strip()
    q("INSERT INTO announcements (message, created_at) VALUES (?,?)", (msg, now()))
    notify_all("📢 Nouvelle annonce", msg, "announce")
    tg_send("✅ Annonce publiée sur le site et envoyée à tous les clients.")
    reset_state()
    send_main_menu()


def start_links_flow():
    STATE["flow"], STATE["step"], STATE["data"] = "links", 0, {}
    ask("Lien de la vidéo tutoriel générale à afficher dans Support (ou /skip) :")


def handle_links_text(text):
    d = STATE["data"]
    if STATE["step"] == 0:
        d["tuto_video"] = "" if text == "/skip" else text.strip()
        STATE["step"] = 1
        ask("Message de support à afficher dans l'onglet Support (ou /skip) :")
    else:
        note = "" if text == "/skip" else text.strip()
        q("UPDATE settings SET value=? WHERE key='tuto_video'", (d["tuto_video"],))
        q("UPDATE settings SET value=? WHERE key='support_note'", (note,))
        tg_send("✅ Liens et message de support mis à jour sur le site.")
        reset_state()
        send_main_menu()


def send_finance():
    s = stats()
    tg_send(f"💰 <b>Finances SHADOW PASS</b>\n\nClients : {s['clients']}\nCommandes : {s['orders']}\n"
            f"En attente : {s['pending']} · Approuvées : {s['approved']} · Livrées : {s['delivered']} · Refusées : {s['rejected']}\n"
            f"Chiffre d'affaires (approuvé + livré) : <b>{s['revenue']} HTG</b>\n\n🕒 {now_ht_label()} (heure d'Haïti)")


def send_pending_orders():
    rows = q("SELECT order_code FROM orders WHERE status='to_verify' ORDER BY id")
    if not rows:
        tg_send("Aucune commande en attente pour le moment. ✅")
        return
    for r in rows:
        send_order_to_admin(order_full(r["order_code"]))


def send_products_menu():
    tg_send("Que veux-tu faire ?", {"inline_keyboard": [
        [{"text": "➕ Ajouter un produit", "callback_data": "prod:add"}],
        [{"text": "✏️ Modifier un prix", "callback_data": "prod:price"}],
        [{"text": "📋 Voir les produits", "callback_data": "prod:list"}]]})


def send_products_list():
    rows = catalog()
    txt = "\n\n".join(f"<b>{esc(p['name'])}</b> — {CAT_LABEL.get(p['category'],p['category'])}{' ⭐ VIP' if p['vip'] else ''}\n" +
                      "\n".join(f"  • {esc(o['label'])} : {o['price_htg']} HTG" for o in p["options"]) for p in rows)
    tg_send(txt or "Aucun produit.")


# ------------------------------------------------------------------ callbacks & messages Telegram
def handle_callback(cb):
    if str(cb.get("from", {}).get("id", "")) != ADMIN_CHAT_ID:
        tg("answerCallbackQuery", {"callback_query_id": cb["id"], "text": "Réservé à l'administrateur.", "show_alert": True})
        return
    data = cb.get("data", "")
    tg("answerCallbackQuery", {"callback_query_id": cb["id"]})
    if data.startswith("ap:"):
        o = approve_order(data[3:])
        tg_send(f"✅ Commande {data[3:]} approuvée." if o else "Commande introuvable ou déjà traitée.")
        if o:
            start_deliver_flow(data[3:])
    elif data.startswith("rj:"):
        o = q1("SELECT user_id FROM orders WHERE order_code=? AND status='to_verify'", (data[3:],))
        if not o:
            tg_send("Commande introuvable ou déjà traitée.")
            return
        STATE["flow"], STATE["data"] = "reject_reason", {"code": data[3:]}
        ask(f"Raison du refus de {data[3:]} (ou /skip) :")
    elif data == "menu:orders":
        send_pending_orders()
    elif data == "menu:products":
        send_products_menu()
    elif data == "prod:add":
        start_add_product_flow()
    elif data == "prod:price":
        start_price_flow()
    elif data == "prod:list":
        send_products_list()
    elif data == "menu:gift":
        start_gift_flow()
    elif data == "menu:announce":
        start_announce_flow()
    elif data == "menu:finance":
        send_finance()
    elif data == "menu:links":
        start_links_flow()
    elif data == "menu:backup":
        send_backup("Sauvegarde demandée")
    elif data.startswith("cat:"):
        STATE["data"]["cat"] = data[4:]
        STATE["flow"], STATE["step"] = "add_product_fields", 0
        ask(ADD_PROMPTS[ADD_FIELDS[0]])
    elif data == "optloop:add":
        STATE["flow"] = "add_product_duration"
        ask("Durée de cette option (ex. 1 jour, 7 jours, Permanent) :")
    elif data == "optloop:send":
        finalize_add_product()
    elif data == "dlv:confirm":
        d = STATE.get("data", {})
        tg_send(f"📦 Commande {d.get('code','')} livrée au client." if finalize_delivery(d.get("code", ""), d.get("items", [])) else "Impossible de livrer cette commande (déjà livrée ou introuvable).")
        reset_state()
        send_main_menu()
    elif data == "dlv:restart":
        code = STATE.get("data", {}).get("code", "")
        if code:
            start_deliver_flow(code)
    elif data == "dlv:cancel":
        tg_send("Livraison annulée. La commande reste « approuvée », relance-la depuis 🧾 Commandes en attente si besoin.")
        reset_state()
        send_main_menu()


def handle_message(m):
    chat = str(m["chat"]["id"])
    text = (m.get("text") or "").strip()
    if chat != ADMIN_CHAT_ID:
        return
    if text in ("/start", "/menu"):
        reset_state()
        send_main_menu()
        return
    if text == "/annuler":
        reset_state()
        tg_send("Action annulée.")
        send_main_menu()
        return
    if text == "/stats":
        send_finance()
        return
    doc = m.get("document")
    if text.startswith("/restore") and doc:
        try:
            info = tg("getFile", {"file_id": doc["file_id"]})
            raw = requests.get(f"https://api.telegram.org/file/bot{BOT_TOKEN}/{info['result']['file_path']}", timeout=60).content
            n = import_json(json.loads(raw.decode("utf-8")))
            tg_send(f"✅ Restauration terminée ({n} lignes ajoutées, rien n'a été écrasé).")
        except Exception as e:
            tg_send(f"❌ Restauration impossible : {esc(e)}")
        return
    flow = STATE.get("flow")
    if flow == "deliver":
        handle_deliver_text(text)
    elif flow == "add_product_name":
        handle_add_product_name(text)
    elif flow == "add_product_fields":
        handle_add_product_fields(text)
    elif flow == "add_product_duration":
        handle_add_product_duration(text)
    elif flow == "add_product_price":
        handle_add_product_price(text)
    elif flow == "edit_price":
        handle_price_text(text)
    elif flow == "gift":
        handle_gift_text(text)
    elif flow == "announce":
        handle_announce_text(text)
    elif flow == "links":
        handle_links_text(text)
    elif flow == "reject_reason":
        code = STATE["data"]["code"]
        reason = "" if text == "/skip" else text
        o = reject_order(code, reason)
        tg_send(f"❌ Commande {code} refusée." if o else "Commande déjà traitée.")
        reset_state()
        send_main_menu()
    else:
        tg_send("Je n'ai pas compris. Envoie /menu pour voir les actions possibles.")


def polling_loop():
    tg("deleteWebhook")
    offset = 0
    while True:
        try:
            data = requests.get(f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates", params={"timeout": 25, "offset": offset}, timeout=35).json()
            for item in data.get("result", []):
                offset = item["update_id"] + 1
                try:
                    if item.get("callback_query"):
                        handle_callback(item["callback_query"])
                    elif item.get("message"):
                        handle_message(item["message"])
                except Exception as e:
                    print("telegram handler error:", e)
        except Exception:
            time.sleep(4)


# ------------------------------------------------------------------ sauvegarde / restauration
def export_json():
    with tx() as t:
        return {name: t.run(f"SELECT * FROM {name}") for name in TABLES}


def import_json(data):
    total = 0
    with tx() as t:
        for name in TABLES:
            for row in data.get(name, []):
                cols = list(row.keys())
                t.run(f"INSERT INTO {name} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))}) ON CONFLICT DO NOTHING", [row[c] for c in cols])
                total += 1
        if USE_PG:
            for name in ("users", "product_options", "orders", "order_items", "notifications", "gifts", "gift_claims", "announcements"):
                t.run(f"SELECT setval(pg_get_serial_sequence('{name}','id'), COALESCE((SELECT MAX(id) FROM {name}),1))")
    return total


def send_backup(reason="Sauvegarde automatique"):
    if not (BOT_TOKEN and ADMIN_CHAT_ID):
        return
    raw = json.dumps(export_json(), ensure_ascii=False).encode("utf-8")
    tg("sendDocument", {"chat_id": ADMIN_CHAT_ID, "caption": f"💾 {reason} · {now_ht_label()} (heure d'Haïti) · réponds /restore pour restaurer"},
       {"document": ("shadow_pass_backup.json", raw)})


def backup_loop():
    time.sleep(30)
    while True:
        try:
            send_backup()
        except Exception as e:
            print("backup error:", e)
        time.sleep(12 * 3600)


# ------------------------------------------------------------------ routes publiques
@app.route("/api/health")
def health():
    return jsonify({"ok": True, "db": "postgres" if USE_PG else "sqlite", "bot": bool(BOT_TOKEN), "google": bool(GOOGLE_CLIENT_ID)})


@app.route("/api/config")
def api_config():
    s = get_settings()
    return jsonify({"ok": True, "brand_name": "SHADOW PASS", "telegram_username": TELEGRAM_CONTACT, "telegram_url": f"https://t.me/{TELEGRAM_CONTACT}",
                    "natcash_number": NATCASH_NUMBER, "announcement": latest_announcement(), "tuto_video": s.get("tuto_video", ""),
                    "support_note": s.get("support_note", ""), "google_client_id": GOOGLE_CLIENT_ID, "products": catalog()})


@app.route("/api/announcements")
def announcements():
    return jsonify({"ok": True, "items": [{"message": a["message"], "created_ht": to_ht(a["created_at"])}
                                          for a in q("SELECT message, created_at FROM announcements ORDER BY id DESC LIMIT 20")]})


def make_session(t, user_id):
    raw = secrets.token_urlsafe(32)
    t.run("INSERT INTO sessions (user_id, token_hash, device_fp, created_at, last_seen) VALUES (?,?,?,?,?)",
          (user_id, hash_token(raw), device_fp(), now(), now()))
    return raw


@app.route("/api/auth/google", methods=["POST"])
def google_login():
    if not GOOGLE_CLIENT_ID:
        return jsonify({"ok": False, "error": "Connexion Google non configurée par l'administrateur."}), 400
    if too_many("gl:" + (request.headers.get("X-Forwarded-For", "") or request.remote_addr or "?")):
        return jsonify({"ok": False, "error": "Trop de tentatives. Réessaie dans quelques minutes."}), 429
    cred = (request.get_json(silent=True) or {}).get("credential", "")
    try:
        info = requests.get("https://oauth2.googleapis.com/tokeninfo", params={"id_token": cred}, timeout=10).json()
    except Exception:
        return jsonify({"ok": False, "error": "Google ne répond pas. Réessaie."}), 502
    if info.get("aud") != GOOGLE_CLIENT_ID or str(info.get("email_verified")).lower() != "true" or not info.get("email"):
        return jsonify({"ok": False, "error": "Connexion Google refusée."}), 401
    email = info["email"].lower()
    name = (info.get("name") or email.split("@")[0])[:80]
    with tx() as t:
        user = t.one("SELECT * FROM users WHERE email=?", (email,))
        is_new = not user
        uid = user["id"] if user else t.one("INSERT INTO users (email, name, created_at) VALUES (?,?,?) RETURNING id", (email, name, now()))["id"]
        raw = make_session(t, uid)
    if is_new:
        notify(uid, "Bienvenue sur SHADOW PASS 👋",
               "Ton compte est créé. ⭐ Astuce : les clients qui achètent un Pass VIP Pro (Android ou iPhone) reçoivent une invitation à notre channel privé avec des annonces exclusives.")
    return jsonify({"ok": True, "token": raw, "user": {"id": uid, "email": email, "name": name}, "is_new": is_new})


@app.route("/api/auth/me")
def me():
    u = current_user()
    return jsonify({"ok": bool(u), "authenticated": bool(u), "user": u})


@app.route("/api/auth/logout", methods=["POST"])
def logout():
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        q("DELETE FROM sessions WHERE token_hash=?", (hash_token(auth[7:].strip()),))
    return jsonify({"ok": True})


@app.route("/api/orders")
@auth_required
def list_orders():
    rows = q("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC", (request.user["id"],))
    out = []
    for o in rows:
        o["items"] = q("SELECT product_name, category, option_label, price_htg, delivery_link, delivery_key, delivery_video FROM order_items WHERE order_id=?", (o["id"],))
        o["created_ht"] = to_ht(o["created_at"])
        out.append(o)
    paid = sum(o["total_htg"] for o in out if o["status"] in ("approved", "delivered"))
    return jsonify({"ok": True, "orders": out, "summary": {"count": len(out), "paid_htg": paid}})


@app.route("/api/orders", methods=["POST"])
@auth_required
def create_order():
    user = request.user
    try:
        items_in = json.loads(request.form.get("items") or "[]")
    except json.JSONDecodeError:
        items_in = []
    transcode = (request.form.get("transcode_12") or "").strip()
    if not items_in:
        return jsonify({"ok": False, "error": "Ton panier est vide."}), 400
    if not re.fullmatch(r"\d{12}", transcode):
        return jsonify({"ok": False, "error": "Le code de transaction doit avoir exactement 12 chiffres."}), 400
    shot = request.files.get("screenshot")
    data = shot.read() if shot else b""
    if not data or not (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n" or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")):
        return jsonify({"ok": False, "error": "Ajoute une capture d'écran valide (JPG, PNG ou WEBP)."}), 400
    lines, total = [], 0
    for it in items_in[:12]:
        row = q1("""SELECT p.slug, p.name, p.category, po.label, po.price_htg FROM product_options po
                    JOIN products p ON p.slug=po.product_slug WHERE po.id=?""", (it.get("option_id"),))
        if row:
            lines.append(row)
            total += row["price_htg"]
    if not lines:
        return jsonify({"ok": False, "error": "Les articles du panier ne sont plus disponibles."}), 400
    code = "SP-" + secrets.token_hex(3).upper()
    with tx() as t:
        oid = t.one("INSERT INTO orders (order_code, user_id, email, total_htg, transcode_12, status, created_at, updated_at) VALUES (?,?,?,?,?,'to_verify',?,?) RETURNING id",
                    (code, user["id"], user["email"], total, transcode, now(), now()))["id"]
        for r in lines:
            t.run("INSERT INTO order_items (order_id, product_slug, product_name, category, option_label, price_htg) VALUES (?,?,?,?,?,?)",
                  (oid, r["slug"], r["name"], r["category"], r["label"], r["price_htg"]))
    notify(user["id"], f"🧾 Commande {code} créée", f"{len(lines)} article(s) · {total} HTG. Paiement en cours de vérification.", code, "created")
    o = order_full(code)
    o["_proof_bytes"] = data
    threading.Thread(target=send_order_to_admin, args=(o,), daemon=True).start()
    return jsonify({"ok": True, "order_code": code, "total_htg": total})


@app.route("/api/notifications")
@auth_required
def notifications():
    items = q("SELECT id, title, message, ref_code, kind, is_read, created_at FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 40", (request.user["id"],))
    for i in items:
        i["created_ht"] = to_ht(i["created_at"])
        if i["ref_code"] and i["kind"] == "delivered":
            o = order_full(i["ref_code"])
            i["items"] = o["items"] if o else []
        else:
            i["items"] = []
    return jsonify({"ok": True, "items": items, "unread": sum(1 for i in items if not i["is_read"])})


@app.route("/api/notifications/read", methods=["POST"])
@auth_required
def notifications_read():
    q("UPDATE notifications SET is_read=1 WHERE user_id=?", (request.user["id"],))
    return jsonify({"ok": True})


@app.route("/api/gifts")
@auth_required
def gifts():
    mine = {c["gift_id"] for c in q("SELECT gift_id FROM gift_claims WHERE user_id=?", (request.user["id"],))}
    out = []
    for g in q("SELECT * FROM gifts ORDER BY id DESC LIMIT 20"):
        item = {"id": g["id"], "title": g["title"], "description": g["description"], "claimed": g["id"] in mine}
        if g["id"] in mine:
            item.update({"link": g["link"], "key": g["key_value"], "video": g["video"]})
        out.append(item)
    return jsonify({"ok": True, "gifts": out})


@app.route("/api/gifts/<int:gid>/claim", methods=["POST"])
@auth_required
def claim_gift(gid):
    g = q1("SELECT * FROM gifts WHERE id=?", (gid,))
    if not g:
        return jsonify({"ok": False, "error": "Cadeau introuvable."}), 404
    try:
        q("INSERT INTO gift_claims (gift_id, user_id, claimed_at) VALUES (?,?,?)", (gid, request.user["id"], now()))
    except Exception:
        return jsonify({"ok": False, "error": "Tu as déjà récupéré ce cadeau."}), 409
    return jsonify({"ok": True, "link": g["link"], "key": g["key_value"], "video": g["video"]})


# ------------------------------------------------------------------ fichiers statiques et erreurs
@app.route("/", defaults={"path": ""})
@app.route("/<path:path>")
def static_files(path):
    if path.startswith("api/"):
        return jsonify({"ok": False, "error": "Route introuvable."}), 404
    if path and os.path.isfile(os.path.join(WEB_APP_DIR, path)):
        return send_from_directory(WEB_APP_DIR, path)
    if re.search(r"\.[A-Za-z0-9]{2,5}$", path):
        return Response("Not found", status=404)
    return send_from_directory(WEB_APP_DIR, "index.html")


@app.errorhandler(413)
def too_big(_):
    return jsonify({"ok": False, "error": "Image trop lourde (8 Mo max)."}), 413


@app.errorhandler(500)
def server_error(_):
    return jsonify({"ok": False, "error": "Erreur interne du serveur."}), 500


_started = False


def start_workers():
    global _started
    if _started:
        return
    _started = True
    if BOT_TOKEN:
        threading.Thread(target=polling_loop, daemon=True).start()
        threading.Thread(target=backup_loop, daemon=True).start()
    else:
        print("ATTENTION: BOT_TOKEN absent -> le bot admin ne fonctionnera pas.")
    if not USE_PG:
        print("ATTENTION: DATABASE_URL absent -> base SQLite temporaire (perdue à chaque déploiement Render).")
    if not GOOGLE_CLIENT_ID:
        print("ATTENTION: GOOGLE_CLIENT_ID absent -> la connexion Google ne fonctionnera pas.")


init_db()
start_workers()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 10000)))
