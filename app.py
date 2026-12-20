"""پنل مدیریت «از درس»: مدیریت بسته‌های محتوا (اکسل) و پیام‌های پاپ‌آپ اپ."""
import fcntl, hmac, json, os, re, secrets, shutil, tempfile, time, uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from flask import (Flask, abort, flash, redirect, render_template, request,
                   send_file, send_from_directory, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import builder

BASE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("DATA_DIR", BASE / "data")).resolve()
EXCEL, DIST = DATA / "excel", DATA / "dist"
MSG_FILE, AUDIT = DATA / "messages.json", DATA / "audit.log"
for d in (EXCEL, DIST / "packs"):
    d.mkdir(parents=True, exist_ok=True)

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}\.xlsx$")
PID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
MID_RE = re.compile(r"^m_[0-9a-f]{8}$")

# ---------- پیکربندی ----------
def _secret():
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    f = DATA / ".secret_key"
    if not f.exists():
        f.write_text(secrets.token_hex(32)); f.chmod(0o600)
    return f.read_text().strip()

ADMIN_HASH = os.environ.get("ADMIN_PASSWORD_HASH") or (
    generate_password_hash(os.environ["ADMIN_PASSWORD"]) if os.environ.get("ADMIN_PASSWORD") else None)
if not ADMIN_HASH:
    raise RuntimeError("ADMIN_PASSWORD_HASH (یا ADMIN_PASSWORD) را تنظیم کنید.")

app = Flask(__name__)
app.config.update(
    SECRET_KEY=_secret(),
    MAX_CONTENT_LENGTH=20 * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "1") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
)
if os.environ.get("TRUST_PROXY") == "1":
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# ---------- ابزارها ----------
@contextmanager
def locked():
    with open(DATA / ".lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)

def audit(action, detail=""):
    line = "\t".join([datetime.now().isoformat(timespec="seconds"), request.remote_addr or "-",
                      action, detail.replace("\n", " ")[:200]])
    with open(AUDIT, "a", encoding="utf-8") as f:
        f.write(line + "\n")

def recent_audit(n=12):
    if not AUDIT.exists():
        return []
    rows = [l.split("\t", 3) for l in AUDIT.read_text("utf-8").splitlines()[-n:]]
    return [r for r in reversed(rows) if len(r) == 4]

def load_msgs():
    return json.loads(MSG_FILE.read_text("utf-8")) if MSG_FILE.exists() else []

def publish_messages(msgs):
    builder.atomic_write(MSG_FILE, json.dumps(msgs, ensure_ascii=False, indent=1))
    feed = [{k: m[k] for k in ("id", "rev", "title", "body", "button_label", "button_url",
                               "grades", "starts", "ends", "show")} for m in msgs if m["active"]]
    builder.atomic_write(DIST / "messages.json", json.dumps({
        "schema": 1, "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "messages": feed}, ensure_ascii=False, indent=1))

with locked():
    if not (DIST / "index.json").exists():
        builder.build(EXCEL, DIST)
    if not (DIST / "messages.json").exists():
        publish_messages(load_msgs())

# ---------- امنیت ----------
FAILS = {}

@app.before_request
def guard():
    if request.endpoint in ("static", "pub"):
        return
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    if request.method == "POST" and not hmac.compare_digest(request.form.get("csrf", ""), session["csrf"]):
        abort(400)
    if request.endpoint != "login" and not session.get("auth"):
        return redirect(url_for("login"))

@app.after_request
def headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    if request.endpoint not in ("pub",):
        resp.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
    if request.endpoint not in ("static", "pub"):
        resp.headers["Cache-Control"] = "no-store"
    return resp

@app.context_processor
def inject():
    return {"csrf_token": lambda: session.get("csrf", "")}

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        ip, now = request.remote_addr or "-", time.time()
        FAILS[ip] = [t for t in FAILS.get(ip, []) if now - t < 600]
        if len(FAILS[ip]) >= 5:
            flash("تعداد تلاش‌ها زیاد است. ۱۰ دقیقه بعد دوباره امتحان کنید.", "err")
        elif check_password_hash(ADMIN_HASH, request.form.get("password", "")):
            session.clear(); session["auth"] = True; session.permanent = True
            session["csrf"] = secrets.token_urlsafe(32)
            audit("login")
            return redirect(url_for("dashboard"))
        else:
            FAILS[ip].append(now)
            flash("رمز عبور درست نیست.", "err")
    return render_template("login.html")

@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

# ---------- بسته‌های محتوا ----------
@app.route("/")
def dashboard():
    try:
        idx = json.loads((DIST / "index.json").read_text("utf-8"))
    except Exception:
        idx = {"packs": [], "generated_at": "-"}
    packs = idx.get("packs", [])
    return render_template("dashboard.html", packs=packs, generated_at=idx.get("generated_at", "-"),
                           total_cards=sum(p["count"] for p in packs),
                           pub_url=request.url_root + "pub/", audit=recent_audit())

@app.post("/packs/upload")
def upload():
    errs, staged = [], {}
    for f in request.files.getlist("files"):
        name = (f.filename or "").lower()
        if not name:
            continue
        data = f.read()
        if not NAME_RE.match(name):
            errs.append(f"{f.filename}: نام فایل باید انگلیسی باشد (حروف کوچک، عدد، - و _) و با .xlsx تمام شود؛ مثل math-7.xlsx")
        elif not data.startswith(b"PK"):
            errs.append(f"{f.filename}: فایل اکسل معتبر نیست")
        else:
            staged[name] = data
    if not errs and not staged:
        errs.append("هیچ فایلی انتخاب نشده است.")
    if not errs:
        with locked():
            with tempfile.TemporaryDirectory() as t:
                tmp = Path(t) / "excel"
                shutil.copytree(EXCEL, tmp)
                for n, d in staged.items():
                    (tmp / n).write_bytes(d)
                check = builder.build(tmp, write=False)
            if check.errors:
                errs = check.errors
            else:
                for n, d in staged.items():
                    tmpf = EXCEL / (n + ".tmp"); tmpf.write_bytes(d); os.replace(tmpf, EXCEL / n)
                res = builder.build(EXCEL, DIST)
                audit("upload", ", ".join(sorted(staged)))
                for l in res.lines:
                    flash(l, "ok")
                flash(f"✓ {len(staged)} فایل با موفقیت منتشر شد.", "ok")
    if errs:
        for e in errs[:40]:
            flash(e, "err")
        if len(errs) > 40:
            flash(f"… و {len(errs) - 40} خطای دیگر", "err")
        flash("هیچ تغییری اعمال نشد؛ خطاها را در اکسل درست کنید و دوباره آپلود کنید.", "err")
    return redirect(url_for("dashboard"))

@app.get("/packs/<pid>/download")
def pack_download(pid):
    f = EXCEL / f"{pid}.xlsx"
    if not PID_RE.match(pid) or not f.exists():
        abort(404)
    return send_file(f, as_attachment=True, download_name=f"{pid}.xlsx")

@app.post("/packs/<pid>/delete")
def pack_delete(pid):
    f = EXCEL / f"{pid}.xlsx"
    if not PID_RE.match(pid) or not f.exists():
        abort(404)
    with locked():
        f.unlink()
        builder.build(EXCEL, DIST)
        audit("delete_pack", pid)
    flash(f"بسته «{pid}» حذف شد.", "ok")
    return redirect(url_for("dashboard"))

@app.get("/template")
def template_file():
    return send_from_directory(BASE / "static", "cards-template.xlsx", as_attachment=True)

# ---------- پیام‌ها (پاپ‌آپ داخل اپ) ----------
def status_of(m, today):
    if not m["active"]:
        return ("off", "غیرفعال")
    if m["starts"] and today < m["starts"]:
        return ("wait", "زمان‌بندی‌شده")
    if m["ends"] and today > m["ends"]:
        return ("off", "منقضی")
    return ("on", "فعال")

def parse_day(s):
    s = (s or "").strip()
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date().isoformat()
    except ValueError:
        raise ValueError(s)

def read_form(f):
    errors = []
    title, body = f.get("title", "").strip(), f.get("body", "").strip()
    label, url = f.get("button_label", "").strip(), f.get("button_url", "").strip()
    if not title or len(title) > 80:
        errors.append("عنوان الزامی است (حداکثر ۸۰ کاراکتر).")
    if not body or len(body) > 600:
        errors.append("متن پیام الزامی است (حداکثر ۶۰۰ کاراکتر).")
    if url:
        u = urlparse(url)
        if u.scheme != "https" or not u.netloc:
            errors.append("آدرس دکمه باید با https:// شروع شود.")
        if not label:
            label = "مشاهده"
    if len(label) > 30:
        errors.append("متن دکمه حداکثر ۳۰ کاراکتر باشد.")
    if not url:
        label = ""
    grades = sorted({int(g) for g in f.getlist("grades") if g.isdigit() and 4 <= int(g) <= 12})
    try:
        starts, ends = parse_day(f.get("starts")), parse_day(f.get("ends"))
    except ValueError:
        starts = ends = None
        errors.append("تاریخ باید به شکل 2026-12-31 باشد.")
    if starts and ends and ends < starts:
        errors.append("تاریخ پایان قبل از تاریخ شروع است.")
    show = f.get("show") if f.get("show") in ("once", "daily") else "once"
    return {"title": title, "body": body, "button_label": label, "button_url": url, "grades": grades,
            "starts": starts, "ends": ends, "show": show, "active": f.get("active") == "1"}, errors

@app.get("/messages")
def messages():
    today = date.today().isoformat()
    msgs = load_msgs()
    for m in msgs:
        m["status"] = status_of(m, today)
    return render_template("messages.html", msgs=list(reversed(msgs)))

@app.route("/messages/new", methods=["GET", "POST"])
def message_new():
    m = {"title": "", "body": "", "button_label": "", "button_url": "", "grades": [], "starts": "",
         "ends": "", "show": "once", "active": True}
    if request.method == "POST":
        m, errors = read_form(request.form)
        if errors:
            for e in errors:
                flash(e, "err")
        else:
            with locked():
                msgs = load_msgs()
                m.update(id="m_" + uuid.uuid4().hex[:8], rev=1, created=datetime.now().isoformat(timespec="seconds"))
                msgs.append(m)
                publish_messages(msgs)
                audit("message_new", m["id"])
            flash("پیام ذخیره و منتشر شد.", "ok")
            return redirect(url_for("messages"))
    return render_template("message_form.html", m=m, editing=False)

@app.route("/messages/<mid>/edit", methods=["GET", "POST"])
def message_edit(mid):
    if not MID_RE.match(mid):
        abort(404)
    with locked():
        msgs = load_msgs()
        cur = next((x for x in msgs if x["id"] == mid), None)
        if not cur:
            abort(404)
        if request.method == "POST":
            new, errors = read_form(request.form)
            if errors:
                for e in errors:
                    flash(e, "err")
                new.update(id=mid)
                return render_template("message_form.html", m=new, editing=True)
            changed = any(cur[k] != new[k] for k in ("title", "body", "button_label", "button_url", "show"))
            cur.update(new)
            cur["rev"] = cur["rev"] + (1 if changed else 0)   # با تغییر محتوا، پیام دوباره به همه نشان داده می‌شود
            publish_messages(msgs)
            audit("message_edit", mid)
            flash("تغییرات ذخیره و منتشر شد.", "ok")
            return redirect(url_for("messages"))
    return render_template("message_form.html", m=cur, editing=True)

@app.post("/messages/<mid>/toggle")
def message_toggle(mid):
    if not MID_RE.match(mid):
        abort(404)
    with locked():
        msgs = load_msgs()
        m = next((x for x in msgs if x["id"] == mid), None)
        if not m:
            abort(404)
        m["active"] = not m["active"]
        publish_messages(msgs)
        audit("message_toggle", f"{mid} -> {m['active']}")
    return redirect(url_for("messages"))

@app.post("/messages/<mid>/delete")
def message_delete(mid):
    if not MID_RE.match(mid):
        abort(404)
    with locked():
        msgs = [x for x in load_msgs() if x["id"] != mid]
        publish_messages(msgs)
        audit("message_delete", mid)
    flash("پیام حذف شد.", "ok")
    return redirect(url_for("messages"))

# ---------- فایل‌های عمومی (index.json، بسته‌ها، messages.json) ----------
@app.get("/pub/<path:filename>")
def pub(filename):
    if not filename.endswith(".json"):
        abort(404)
    return send_from_directory(DIST, filename, max_age=60)
