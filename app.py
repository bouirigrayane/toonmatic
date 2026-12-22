#!/usr/bin/env python3
"""
ToonMatic — Backend de vente & livraison.
- Webhook Whop : paiement réussi -> licence créée -> email envoyé avec lien de téléchargement sécurisé.
- Base : Supabase (PostgREST) si SUPABASE_URL + SUPABASE_SERVICE_KEY sont réglés, sinon SQLite local.
- Envoi email : Resend si RESEND_API_KEY, sinon SMTP si SMTP_HOST, sinon fichier .eml dans outbox/.
Lancer : python3 app.py  (port sur PORT, défaut 5002)
"""
import base64, hashlib, html, hmac, json, os, secrets, smtplib, sqlite3, string, time, urllib.request, urllib.error
from email.message import EmailMessage
from pathlib import Path
from flask import Flask, jsonify, redirect, request, send_file, abort

BASE = Path(__file__).resolve().parent
FILES_DIR = BASE / "files"
PRODUCT_ZIP = FILES_DIR / "ToonMatic.zip"
OUTBOX = BASE / "outbox"
DB_PATH = BASE / "data.db"

def load_env():
    vals = {}
    p = BASE / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals

ENV = load_env()
def cfg(k, default=""):
    return os.environ.get(k) or ENV.get(k) or default

def base_url():
    """URL publique du service : PUBLIC_BASE_URL explicite, sinon celle fournie par Render."""
    return (cfg("PUBLIC_BASE_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")

WHOP_SECRET = cfg("WHOP_WEBHOOK_SECRET")
WHOP_FR = cfg("WHOP_FR_URL")
WHOP_EN = cfg("WHOP_EN_URL")
SUPABASE_URL = cfg("SUPABASE_URL").rstrip("/")
SUPABASE_KEY = cfg("SUPABASE_SERVICE_KEY")
RESEND_KEY = cfg("RESEND_API_KEY")
EMAIL_FROM = cfg("EMAIL_FROM", "ToonMatic <support@toonmatic.com>")
TOKEN_SECRET = cfg("TOKEN_SECRET", "change-moi-avec-une-longue-cle-secrete")
ADMIN_USER = cfg("ADMIN_USER", "admin")
ADMIN_PASS = cfg("ADMIN_PASSWORD", "")
DOWNLOAD_DAYS = int(cfg("DOWNLOAD_DAYS", "30") or 30)
USE_SUPABASE = bool(SUPABASE_URL and SUPABASE_KEY)

app = Flask(__name__)

# ---------------- Base de données (Supabase ou SQLite) ----------------
def db_sqlite():
    con = sqlite3.connect(DB_PATH); con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS orders(
        id INTEGER PRIMARY KEY AUTOINCREMENT, external_order_id TEXT UNIQUE NOT NULL,
        email TEXT NOT NULL, name TEXT, product_name TEXT, lang TEXT DEFAULT 'fr',
        amount REAL, currency TEXT, email_sent INTEGER DEFAULT 0, created_at TEXT DEFAULT (datetime('now')))""")
    con.execute("""CREATE TABLE IF NOT EXISTS licenses(
        id INTEGER PRIMARY KEY AUTOINCREMENT, license_key TEXT UNIQUE NOT NULL,
        order_id INTEGER, email TEXT, product TEXT DEFAULT 'toonmatic',
        status TEXT DEFAULT 'active', downloads INTEGER DEFAULT 0,
        created_at TEXT DEFAULT (datetime('now')), last_download_at TEXT)""")
    con.commit(); return con

def sb_request(method, path, body=None, params=""):
    url = f"{SUPABASE_URL}/rest/v1/{path}{params}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("apikey", SUPABASE_KEY); req.add_header("Authorization", f"Bearer {SUPABASE_KEY}")
    req.add_header("Content-Type", "application/json"); req.add_header("Prefer", "return=representation")
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read().decode()
        return json.loads(raw) if raw else []

def create_order(order):
    """order: dict external_order_id,email,name,product_name,lang,amount,currency -> (order_ref, created_bool)"""
    if USE_SUPABASE:
        rows = sb_request("GET", "toonmatic_orders", params=f"?external_order_id=eq.{order['external_order_id']}")
        if rows: return rows[0]["id"], False
        rows = sb_request("POST", "toonmatic_orders", order)
        return rows[0]["id"], True
    con = db_sqlite()
    cur = con.execute("SELECT id FROM orders WHERE external_order_id=?", (order["external_order_id"],))
    r = cur.fetchone()
    if r: con.close(); return r["id"], False
    cur = con.execute("INSERT INTO orders(external_order_id,email,name,product_name,lang,amount,currency) VALUES(?,?,?,?,?,?,?)",
                      (order["external_order_id"], order["email"], order.get("name"), order.get("product_name"),
                       order.get("lang", "fr"), order.get("amount"), order.get("currency")))
    con.commit(); oid = cur.lastrowid; con.close(); return oid, True

def create_license(key, order_ref, email):
    if USE_SUPABASE:
        rows = sb_request("POST", "toonmatic_licenses",
                          {"license_key": key, "order_ref": str(order_ref), "email": email})
        return rows[0] if rows else {}
    con = db_sqlite()
    con.execute("INSERT INTO licenses(license_key,order_id,email) VALUES(?,?,?)", (key, order_ref, email))
    con.commit(); con.close(); return {"license_key": key}

def get_license(key):
    if USE_SUPABASE:
        rows = sb_request("GET", "toonmatic_licenses", params=f"?license_key=eq.{key}")
        return rows[0] if rows else None
    con = db_sqlite()
    r = con.execute("SELECT * FROM licenses WHERE license_key=?", (key,)).fetchone(); con.close()
    return dict(r) if r else None

def bump_download(key):
    if USE_SUPABASE:
        lic = get_license(key)
        if lic: sb_request("PATCH", "toonmatic_licenses", {"downloads": (lic.get("downloads") or 0) + 1},
                           params=f"?license_key=eq.{key}")
        return
    con = db_sqlite()
    con.execute("UPDATE licenses SET downloads=downloads+1, last_download_at=datetime('now') WHERE license_key=?", (key,))
    con.commit(); con.close()

def mark_email_sent(order_ref):
    if USE_SUPABASE:
        sb_request("PATCH", "toonmatic_orders", {"email_sent": True}, params=f"?id=eq.{order_ref}"); return
    con = db_sqlite()
    con.execute("UPDATE orders SET email_sent=1 WHERE id=?", (order_ref,)); con.commit(); con.close()

def revoke_by_payment(pay_id):
    """Révoque la licence liée à un paiement Whop (refund). Best-effort."""
    if USE_SUPABASE:
        rows = sb_request("GET", "toonmatic_orders", params=f"?external_order_id=eq.{pay_id}&select=id")
        if not rows: return
        sb_request("PATCH", "toonmatic_licenses", {"status": "revoked"}, params=f"?order_ref=eq.{rows[0]['id']}")
        return
    con = db_sqlite()
    con.execute("UPDATE licenses SET status='revoked' WHERE order_id IN (SELECT id FROM orders WHERE external_order_id=?)", (pay_id,))
    con.commit(); con.close()

def count_orders():
    if USE_SUPABASE:
        rows = sb_request("GET", "toonmatic_orders", params="?select=id")
        return len(rows)
    con = db_sqlite(); n = con.execute("SELECT COUNT(*) FROM orders").fetchone()[0]; con.close(); return n

def list_all():
    if USE_SUPABASE:
        lic = sb_request("GET", "toonmatic_licenses", params="?order=created_at.desc&limit=200")
        return lic
    con = db_sqlite(); rows = con.execute("SELECT * FROM licenses ORDER BY id DESC LIMIT 200").fetchall(); con.close()
    return [dict(r) for r in rows]

# ---------------- Tokens de téléchargement signés ----------------
def make_token(license_key, lang):
    payload = {"lic": license_key, "lang": lang, "exp": int(time.time()) + DOWNLOAD_DAYS * 86400}
    raw = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    sig = hmac.new(TOKEN_SECRET.encode(), raw.encode(), hashlib.sha256).hexdigest()
    return f"{raw}.{sig}"

def read_token(token):
    try:
        raw, sig = token.rsplit(".", 1)
        good = hmac.new(TOKEN_SECRET.encode(), raw.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, good): return None
        payload = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
        if payload["exp"] < time.time(): return None
        return payload
    except Exception:
        return None

def new_license_key():
    alpha = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    return "TM-" + "-".join("".join(secrets.choice(alpha) for _ in range(4)) for _ in range(3))

# ---------------- Email de livraison ----------------
MAIL_TEXT = {
 "fr": ("Bienvenue dans ToonMatic 🎬", """Salut {name} !

Merci pour ton achat ToonMatic. Voici ce que tu reçois :

🔑 Ta clé de licence : {key}
⬇️ Télécharge ton produit ici (lien valable {days} jours) : {link}

INSTALLATION (10 minutes, zéro code) :
1. Dézippe le fichier téléchargé.
2. Glisse le dossier dans Claude et écris : « installe-moi ToonMatic »
3. Claude installe tout écran par écran. Ensuite tu lances ta première vidéo.

Vidéos : tu choisis ton style (Roblox / Anime / Cartoon), l'appli trouve le sujet, écrit le script FR + EN, dessine, monte et programme la publication. La voix est intégrée (locale, rien à payer).

Un souci ? Réponds à cet email, je t'aide jusqu'à ta première vidéo publiée.

— L'équipe ToonMatic"""),
 "en": ("Welcome to ToonMatic 🎬", """Hi {name}!

Thanks for your ToonMatic purchase. Here's what you get:

🔑 Your license key: {key}
⬇️ Download your product here (link valid {days} days): {link}

SETUP (10 minutes, zero code):
1. Unzip the downloaded file.
2. Drop the folder into Claude and type: “install ToonMatic for me”
3. Claude installs everything screen by screen. Then you generate your first video.

Videos: pick your style (Roblox / Anime / Cartoon), the app finds the topic, writes the FR + EN script, draws, edits and schedules posting. Voice is built in (local, nothing to pay for).

Stuck? Reply to this email — I'll help you until your first video is posted.

— The ToonMatic team"""),
}

def send_delivery_email(email, name, license_key, lang):
    link = f"{base_url()}/download/{make_token(license_key, lang)}"
    subject, template = MAIL_TEXT.get(lang, MAIL_TEXT["fr"])
    body = template.format(name=name or "!", key=license_key, days=DOWNLOAD_DAYS, link=link)
    msg = EmailMessage(); msg["Subject"] = subject; msg["From"] = EMAIL_FROM; msg["To"] = email; msg.set_content(body)
    # 1) Resend
    if RESEND_KEY:
        req = urllib.request.Request("https://api.resend.com/emails",
            data=json.dumps({"from": EMAIL_FROM, "to": email, "subject": subject, "text": body}).encode(), method="POST")
        req.add_header("Authorization", f"Bearer {RESEND_KEY}"); req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=20) as r: r.read()
        return "resend"
    # 2) SMTP
    host = cfg("SMTP_HOST")
    if host:
        with smtplib.SMTP(host, int(cfg("SMTP_PORT", "587") or 587), timeout=20) as s:
            s.starttls()
            if cfg("SMTP_USER"): s.login(cfg("SMTP_USER"), cfg("SMTP_PASS"))
            s.send_message(msg)
        return "smtp"
    # 3) Repli local : fichier .eml dans outbox/ (à envoyer manuellement le temps de configurer)
    OUTBOX.mkdir(exist_ok=True)
    (OUTBOX / f"{license_key}.eml").write_bytes(bytes(msg))
    return "outbox"

# ---------------- Vérification de signature Whop (Standard Webhooks) ----------------
def _whop_key_candidates(secret):
    """Whop signe avec une clé dérivée du secret ws_... (Standard Webhooks :
    décodage base64 du suffixe après le préfixe). On essaie aussi les octets bruts."""
    cands = []
    if "_" in secret:
        sfx = secret.split("_", 1)[1].strip()
        sfx_pad = sfx + "=" * (-len(sfx) % 4)
        for decoder in (base64.b64decode, base64.urlsafe_b64decode):
            try:
                k = decoder(sfx_pad)
                if k and k not in cands: cands.append(k)
            except Exception:
                pass
    raw = secret.encode()
    if raw not in cands: cands.append(raw)
    return cands

def whop_signature_ok(raw):
    if not WHOP_SECRET:
        return True  # dev uniquement — régler WHOP_WEBHOOK_SECRET en production
    wid = request.headers.get("webhook-id", "")
    ts = request.headers.get("webhook-timestamp", "")
    sig_header = request.headers.get("webhook-signature", "")
    try:
        ts_int = int(float(ts))
    except Exception:
        return False
    if abs(int(time.time()) - ts_int) > 300:
        return False  # anti-rejeu : Whop rejette au-delà de 5 minutes
    signed = f"{wid}.{ts}.".encode() + raw
    expected = [base64.b64encode(hmac.new(k, signed, hashlib.sha256).digest()).decode()
                for k in _whop_key_candidates(WHOP_SECRET)]
    for part in sig_header.split():
        if part.startswith("v1,"):
            if any(hmac.compare_digest(part[3:], e) for e in expected):
                return True
    return False

# ---------------- Routes ----------------
@app.get("/health")
def health():
    try: n = count_orders()
    except Exception as e: return jsonify(ok=False, db="supabase", error=str(e)[:200]), 500
    return jsonify(ok=True, app="toonmatic-backend", db=("supabase" if USE_SUPABASE else "sqlite"),
                   orders=n, checkout_fr=bool(WHOP_FR), checkout_en=bool(WHOP_EN),
                   email=("resend" if RESEND_KEY else ("smtp" if cfg("SMTP_HOST") else "outbox")))

def _soon_page(title, text):
    return (f"<!doctype html><html lang='fr'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<link href='https://fonts.googleapis.com/css2?family=Baloo+2:wght@700;800&family=Nunito:wght@600;800&display=swap' rel='stylesheet'>"
            f"<style>body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;font-family:Nunito,system-ui,sans-serif;color:#f6f2ee;background:radial-gradient(rgba(255,255,255,.14) 1.3px,transparent 1.4px) 0 0/26px 26px,linear-gradient(180deg,#3a86f2,#164db6 60%,#0a1d4d);text-align:center;padding:24px}}"
            f".card{{background:rgba(10,29,77,.55);border:1px solid rgba(255,255,255,.16);border-radius:26px;padding:38px 32px;max-width:540px;backdrop-filter:blur(12px)}}"
            f"h1{{font-family:'Baloo 2',Nunito,sans-serif;font-size:32px;margin:0 0 12px;color:#fff}}h1 span{{color:#ffa45c}}p{{color:rgba(246,242,238,.82);font-weight:600;margin:0}}</style></head>"
            f"<body><div class='card'><h1>{title}</h1><p>{text}</p></div></body></html>")

@app.get("/checkout/fr")
def checkout_fr():
    if WHOP_FR: return redirect(WHOP_FR)
    return _soon_page("ToonMatic <span>· bientôt</span>",
                      "La boutique n'est pas encore connectée.<br>Ajoute WHOP_FR_URL dans .env (lien checkout Whop FR), puis redémarre le serveur."), 503

@app.get("/checkout/en")
def checkout_en():
    if WHOP_EN: return redirect(WHOP_EN)
    return _soon_page("ToonMatic <span>· coming soon</span>",
                      "The store is not connected yet.<br>Add WHOP_EN_URL to .env (Whop EN checkout link), then restart the server."), 503

@app.post("/webhook/whop")
def webhook_whop():
    raw = request.get_data(cache=True)
    if not whop_signature_ok(raw):
        return jsonify(error="bad signature"), 401
    try: payload = json.loads(raw or b"{}")
    except Exception: return jsonify(error="bad json"), 400
    etype = payload.get("type", "")
    data = payload.get("data") or {}
    if etype in ("refund.created", "refund.updated"):
        try:
            pay_id = (data.get("payment") or {}).get("id") or data.get("payment_id") or data.get("paymentId") or data.get("id")
            if pay_id: revoke_by_payment(str(pay_id))
        except Exception:
            pass
        return jsonify(ok=True, refund=True)
    if etype != "payment.succeeded":
        return jsonify(ok=True, ignored=etype)
    email = data.get("customer_email") or (data.get("user") or {}).get("email") or data.get("email") or ""
    if not email: return jsonify(error="no email"), 400
    pay_id = str(data.get("id") or f"manual-{int(time.time())}")
    meta = data.get("metadata") or {}
    items = data.get("line_items") or []
    title = (items[0].get("product_title") or "") if items else ""
    t_up = title.upper()
    if meta.get("lang") in ("fr", "en"):
        lang = meta["lang"]
    elif "EN" in t_up[:80] and "FR" not in t_up[:80]:
        lang = "en"
    elif "FR" in t_up[:80]:
        lang = "fr"
    else:
        lang = "en" if (data.get("currency") or "").lower() == "usd" else "fr"
    amount = None
    tot = data.get("total")
    if isinstance(tot, dict): amount = tot.get("amount")
    elif tot is not None: amount = tot
    if amount is None:
        ac = data.get("amount_charged")
        amount = ac.get("amount") if isinstance(ac, dict) else ac
    try: amount = float(amount) if amount is not None else None
    except Exception: amount = None
    name = (data.get("user") or {}).get("name") or meta.get("name") or ""
    order = {"external_order_id": pay_id, "email": email, "name": name,
             "product_name": title or "ToonMatic", "lang": lang,
             "amount": amount, "currency": (data.get("currency") or "").upper() or None}
    order_ref, created = create_order(order)
    if not created:
        return jsonify(ok=True, duplicate=True)
    key = meta.get("license_key") or new_license_key()
    create_license(key, order_ref, email)
    try:
        via = send_delivery_email(email, name, key, lang)
        mark_email_sent(order_ref)
        return jsonify(ok=True, license=key, email_via=via)
    except Exception as e:
        return jsonify(ok=True, license=key, email_error=str(e)[:200]), 200

@app.get("/download/<token>")
def download(token):
    payload = read_token(token)
    if not payload: abort(403, "Lien invalide ou expiré.")
    lic = get_license(payload["lic"])
    if not lic or lic.get("status") != "active": abort(403, "Licence inactive.")
    if not PRODUCT_ZIP.exists(): abort(404, "Produit introuvable côté serveur.")
    bump_download(payload["lic"])
    return send_file(PRODUCT_ZIP, as_attachment=True, download_name="ToonMatic.zip")

@app.get("/license/verify")
def verify():
    lic = get_license(request.args.get("key", ""))
    if not lic: return jsonify(valid=False), 404
    return jsonify(valid=lic.get("status") == "active", product=lic.get("product"),
                   created=lic.get("created_at"), downloads=lic.get("downloads"))

def _auth_ok():
    if not ADMIN_PASS: return False
    u = request.authorization.username if request.authorization else ""
    pw = request.authorization.password if request.authorization else ""
    return hmac.compare_digest(u or "", ADMIN_USER) and hmac.compare_digest(pw or "", ADMIN_PASS)

@app.get("/admin")
def admin():
    if not _auth_ok(): return ("Auth requise", 401, {"WWW-Authenticate": 'Basic realm="toonmatic"'})
    rows = list_all()
    trs = "".join(
        f"<tr><td>{html.escape(str(r.get('created_at', '')))}</td>"
        f"<td>{html.escape(str(r.get('email', '') or ''))}</td>"
        f"<td><code>{html.escape(str(r.get('license_key', '')))}</code></td>"
        f"<td><span class='pill {'ok' if r.get('status') == 'active' else 'ko'}'>{html.escape(str(r.get('status', '')))}</span></td>"
        f"<td>{r.get('downloads', 0)}</td>"
        f"<td><a class='dl' href='{html.escape(base_url())}/download/{make_token(str(r.get('license_key', '')), 'fr')}' target='_blank' rel='noopener'>Télécharger</a></td></tr>" for r in rows)
    if not rows:
        trs = "<tr><td colspan='6' style='text-align:center;color:rgba(246,242,238,.6)'>Aucune licence pour le moment.</td></tr>"
    page = ("<!doctype html><html lang='fr'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
      "<title>ToonMatic — Admin licences</title>"
      "<link href='https://fonts.googleapis.com/css2?family=Baloo+2:wght@700;800&family=Nunito:wght@600;800;900&display=swap' rel='stylesheet'>"
      "<style>*{box-sizing:border-box}body{margin:0;font-family:Nunito,system-ui,sans-serif;color:#f6f2ee;min-height:100vh;padding:28px 18px 60px;background:radial-gradient(rgba(255,255,255,.14) 1.3px,transparent 1.4px) 0 0/26px 26px,linear-gradient(180deg,#3a86f2,#164db6 60%,#0a1d4d)}"
      "h1{font-family:'Baloo 2',Nunito,sans-serif;font-size:34px;margin:6px 0 4px;color:#fff}h1 span{color:#ffa45c}"
      ".count{display:inline-block;background:rgba(249,115,22,.18);border:1px solid rgba(249,115,22,.55);color:#ffc79b;font-weight:900;padding:5px 14px;border-radius:999px;font-size:13px;margin:10px 0 20px}"
      ".card{background:rgba(10,29,77,.55);border:1px solid rgba(255,255,255,.16);border-radius:24px;padding:18px;overflow-x:auto;backdrop-filter:blur(12px);max-width:1080px;margin:0 auto;box-shadow:0 18px 40px rgba(4,16,48,.35)}"
      "table{border-collapse:collapse;width:100%;font-size:14px;min-width:640px}th{text-align:left;color:rgba(246,242,238,.65);text-transform:uppercase;font-size:11.5px;letter-spacing:.06em;padding:10px}td{padding:11px 10px;border-top:1px solid rgba(255,255,255,.1);vertical-align:middle}"
      "code{background:rgba(255,255,255,.1);padding:4px 10px;border-radius:8px;font-weight:800}.dl{color:#ffc79b;font-weight:800;text-decoration:none}.dl:hover{text-decoration:underline}"
      ".pill{font-size:12px;font-weight:900;padding:5px 12px;border-radius:999px;border:1px solid rgba(255,255,255,.2)}.pill.ok{background:rgba(62,207,116,.18);color:#9df0bd}.pill.ko{background:rgba(255,107,94,.16);color:#ffb3ab}"
      "</style></head><body><div style='max-width:1080px;margin:0 auto'><h1>ToonMatic <span>— Licences</span></h1>"
      f"<span class='count'>{len(rows)} licence(s)</span><div class='card'><table><tr><th>Date</th><th>Email</th><th>Licence</th><th>Statut</th><th>Téléchargements</th><th>Lien à envoyer</th></tr>{trs}</table></div></div></body></html>")
    return page

@app.post("/admin/revoke")
def revoke():
    if not _auth_ok(): return jsonify(error="auth"), 401
    key = (request.get_json(silent=True) or {}).get("key", "")
    if USE_SUPABASE:
        sb_request("PATCH", "toonmatic_licenses", {"status": "revoked"}, params=f"?license_key=eq.{key}")
    else:
        con = db_sqlite()
        con.execute("UPDATE licenses SET status='revoked' WHERE license_key=?", (key,)); con.commit(); con.close()
    return jsonify(ok=True)

if __name__ == "__main__":
    FILES_DIR.mkdir(exist_ok=True); OUTBOX.mkdir(exist_ok=True)
    if not USE_SUPABASE: db_sqlite().close()
    port = int(os.environ.get("PORT", "5002"))
    print(f"ToonMatic backend sur http://0.0.0.0:{port} — db={'supabase' if USE_SUPABASE else 'sqlite'}")
    app.run(host="0.0.0.0", port=port)
