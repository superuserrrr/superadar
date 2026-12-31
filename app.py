"""SuperRadar web interface and single-process scheduler."""
import hmac
import json
import logging
import os
import secrets
import threading
import time
from collections import Counter
from datetime import datetime
from fcntl import LOCK_EX, flock
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

from flask import Flask, abort, flash, redirect, render_template, request, session, url_for
from waitress import serve
from werkzeug.exceptions import SecurityError

from advisories import ADVISORY_MAX_AGE
from engine import (DAY, PROFILE, REACTIONS, SOURCES, TOPICS, Store, date_of_edition,
                    edition_candidates, feedback, preferences, scheduler, settings, similar,
                    learning_suggestions, learning_metrics, learning_timeline, trial_interests)

from reddit import communities as reddit_communities, latest as reddit_latest

APP_DIRECTORY = Path(__file__).resolve().parent
DEFAULT_DATA = APP_DIRECTORY / "data"
APP_VERSION = (APP_DIRECTORY / "VERSION").read_text(encoding="utf-8").strip()
INTEGER_OPTIONS = {
    "threshold": (0, 100), "target_max": (5, 20), "interest_floor": (60, 100), "interest_max": (0, 15),
    "scan_hours": (1, 24), "retention_days": (7, 365), "storage_mb": (50, 5000),
}
BOOLEAN_OPTIONS = ("learning", "cleanup", "foreign_official")
SECTIONS = {"edicion", "biblioteca", "historial"}
SETTINGS_SECTIONS = {"aprendizaje", "edicion", "temas", "fuentes"}


def reading_origin():
    section = request.args.get("origen")
    if section == "descartadas":
        return {"origen": section}
    if section not in SECTIONS:
        return {}
    topic = request.args.get("tema")
    origin = {"origen": section, "tema": topic if topic in TOPICS else None}
    if section == "edicion":
        origin["dia"] = request.args.get("dia")
        origin["leidas"] = "1" if request.args.get("leidas") == "1" else None
        origin["descartadas"] = "1" if request.args.get("descartadas") == "1" else None
    else:
        origin["pagina"] = request.args.get("pagina", type=int)
    return origin


def return_to_listing(origin, anchor=None):
    section = origin.get("origen", "edicion")
    if section == "descartadas":
        return url_for("discarded", _anchor=anchor)
    return url_for("listing", section=section, tema=origin.get("tema"), dia=origin.get("dia"),
                   leidas=origin.get("leidas"), descartadas=origin.get("descartadas"),
                   pagina=origin.get("pagina"), _anchor=anchor)


def local_password(directory):
    configured = os.environ.get("RADAR_PASSWORD", "")
    if configured.strip():
        return configured
    path = directory / "access.txt"
    lock = os.open(directory, os.O_RDONLY)
    try:
        flock(lock, LOCK_EX)
        try:
            password = path.read_text().strip()
        except FileNotFoundError:
            password = ""
        if password:
            return password
        password = secrets.token_urlsafe(24)
        with NamedTemporaryFile(mode="w", dir=directory, delete=False) as temporary:
            try:
                temporary.write(password + "\n")
                temporary.flush()
                os.fsync(temporary.fileno())
                os.replace(temporary.name, path)
            finally:
                Path(temporary.name).unlink(missing_ok=True)
        return password
    finally:
        os.close(lock)


def create_app(directory=None):
    data = Path(directory or os.environ.get("RADAR_DATA", DEFAULT_DATA))
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    auth_enabled = os.environ.get("RADAR_AUTH_ENABLED", "0") != "0"
    password = local_password(data) if auth_enabled else None
    username = os.environ.get("RADAR_USERNAME", "radar")
    store = Store(data / "superradar.db")
    wakeup = threading.Event()
    auth_lock = threading.Lock()
    failures = []
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=(hmac.digest(password.encode(), b"superradar-session:" + username.encode(), "sha256")
                    if auth_enabled else secrets.token_bytes(32)),
        MAX_CONTENT_LENGTH=64_000,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=os.environ.get("RADAR_SECURE_COOKIE") == "1",
        PERMANENT_SESSION_LIFETIME=86400 * 7,
    )
    trusted_hosts = [host.strip() for host in os.environ.get("RADAR_TRUSTED_HOSTS", "").split(",") if host.strip()]
    if trusted_hosts:
        app.config["TRUSTED_HOSTS"] = [*trusted_hosts, "127.0.0.1", "localhost"]
    app.extensions.update(radar_store=store, radar_wakeup=wakeup)

    @app.context_processor
    def layout():
        return dict(topics=TOPICS, sources=SOURCES, csrf=session.get("csrf"),
                    radar_auth_enabled=auth_enabled, app_version=APP_VERSION)

    @app.errorhandler(SecurityError)
    def untrusted_host(error):
        return "Esta dirección no está configurada en SuperRadar.", 400, {"Content-Type": "text/plain; charset=utf-8"}

    @app.errorhandler(403)
    def expired_form(error):
        return render_template("error.html", title="El formulario ha caducado",
                               message="Vuelve a la página anterior, recárgala e inténtalo de nuevo."), 403

    @app.errorhandler(404)
    def missing_page(error):
        return render_template("error.html", title="Página no encontrada",
                               message="Si estabas buscando una noticia, puede que la limpieza automática la haya retirado."), 404

    @app.errorhandler(500)
    def internal_error(error):
        return render_template("error.html", title="Algo ha fallado",
                               message="Vuelve a intentarlo en unos instantes. Si persiste, revisa los registros del contenedor."), 500

    @app.before_request
    def protect():
        if request.endpoint in {"health", "static"}:
            return None
        if request.method == "POST":
            supplied = request.form.get("csrf", "")
            if not session.get("csrf") or not hmac.compare_digest(supplied.encode(), session["csrf"].encode()):
                abort(403)
        if not auth_enabled:
            if request.method == "GET":
                session.setdefault("csrf", secrets.token_urlsafe(24))
            return None
        if request.endpoint != "login" and not session.get("authenticated"):
            return redirect(url_for("login"))
        return None

    @app.after_request
    def security(response):
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
            "img-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/healthz")
    def health():
        with store.connect() as db:
            db.execute("SELECT COUNT(*) FROM editions").fetchone()
        return "ok"

    @app.route("/acceso", methods=["GET", "POST"])
    def login():
        if not auth_enabled:
            return redirect(url_for("listing"))
        session.setdefault("csrf", secrets.token_urlsafe(24))
        error = None
        status = 200
        if request.method == "POST":
            now = time.monotonic()
            with auth_lock:
                failures[:] = [stamp for stamp in failures if stamp > now - 60]
                if len(failures) >= 10:
                    error, status = "Espera un minuto antes de volver a intentarlo.", 429
                else:
                    valid_user = hmac.compare_digest(request.form.get("username", "").encode(), username.encode())
                    valid_password = hmac.compare_digest(request.form.get("password", "").encode(), password.encode())
                    if valid_user and valid_password:
                        session.clear()
                        session.update(authenticated=True, csrf=secrets.token_urlsafe(24), permanent=True)
                        return redirect(url_for("listing"))
                    failures.append(now)
                    error, status = "Comprueba el usuario y la contraseña.", 401
        if session.get("authenticated") and request.method == "GET":
            return redirect(url_for("listing"))
        return render_template("login.html", error=error), status

    @app.post("/salir")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.get("/")
    @app.get("/<section>")
    def listing(section="edicion"):
        if section not in SECTIONS:
            abort(404)
        topic = request.args.get("tema", "")
        if topic and topic not in TOPICS:
            abort(404)
        include_read = request.args.get("leidas") == "1"
        show_dismissed = section == "edicion" and request.args.get("descartadas") == "1"
        now = int(time.time())
        with store.connect() as db:
            config = settings(db)
            edition_day = date_of_edition(now)
            day = request.args.get("dia", edition_day)
            current_edition = section == "edicion" and day == edition_day
            read_count = 0
            dismissed_count = 0
            page = 1
            pending_counts = Counter()
            notices = []
            days = [row[0] for row in db.execute("SELECT day FROM editions ORDER BY day DESC LIMIT 90")]
            if section == "edicion":
                if day != edition_day and day not in days:
                    abort(404)
                query = """
                    SELECT a.*, e.discovery, i.article IS NOT NULL AS is_interest,
                           d.article IS NOT NULL AS is_dismissed
                    FROM edition_article e JOIN article a ON a.id=e.article
                    LEFT JOIN edition_interest i ON i.article=e.article
                    LEFT JOIN edition_dismissal d ON d.article=e.article
                    WHERE e.day=? AND (NOT EXISTS (SELECT 1 FROM source_state s WHERE s.source=a.source AND blocked))
                    ORDER BY is_interest, e.position
                """
                rows = db.execute(query, (day,)).fetchall()
                if current_edition:
                    pending_counts.update(row["topic"] for row in rows
                                          if row["read_at"] is None and not row["is_dismissed"])
                if topic:
                    rows = [row for row in rows if row["topic"] == topic]
                dismissed_count = sum(row["is_dismissed"] for row in rows)
                rows = [row for row in rows if row["is_dismissed"] == show_dismissed]
                if current_edition:
                    read_count = sum(row["read_at"] is not None for row in rows)
                    if not (include_read or show_dismissed):
                        rows = [row for row in rows if row["read_at"] is None]
                    if config["foreign_official"] and config.get("security_alerts"):
                        blocked = {row[0] for row in db.execute("SELECT source FROM source_state WHERE blocked")}
                        notices = [notice for notice in config["security_alerts"]
                                   if notice["source"] not in blocked
                                   and 0 <= now - notice["published"] <= ADVISORY_MAX_AGE]
                more = False
            else:
                clause, order = ("saved", "published") if section == "biblioteca" else ("read_at IS NOT NULL", "read_at")
                page = max(1, min(1000, request.args.get("pagina", 1, type=int)))
                rows = db.execute(
                    f"SELECT *, 0 AS discovery FROM article WHERE {clause} AND (?='' OR topic=?) "
                    f"ORDER BY {order} DESC LIMIT 31 OFFSET ?", (topic, topic, (page - 1) * 30)).fetchall()
                more = len(rows) > 30
                rows = rows[:30]
        last_market_scan = config.get("market_scan", config.get("last_scan", 0))
        market_alerts = config.get("market_alerts", []) if now - last_market_scan <= 6 * 3600 else []
        last_scan = config.get("last_scan", 0)
        scan_stale = last_scan and now - last_scan > max(6, config["scan_hours"] * 2) * 3600
        origin = {"origen": section, "tema": topic or None}
        if section == "edicion":
            origin.update(dia=day, leidas="1" if current_edition and include_read else None,
                          descartadas="1" if show_dismissed else None)
        elif page > 1:
            origin["pagina"] = page
        return render_template("listing.html", section=section, rows=rows, day=day, days=days, topic=topic,
                               current_edition=current_edition, include_read=include_read,
                               read_count=read_count, show_dismissed=show_dismissed, dismissed_count=dismissed_count,
                               market_alerts=market_alerts, security_alerts=notices,
                               pending_counts=pending_counts, scan_stale=scan_stale, origin=origin,
                               config=config, page=page, more=more)

    @app.post("/edicion/<int:article_id>/descartar", defaults={"dismissed": True})
    @app.post("/edicion/<int:article_id>/recuperar", defaults={"dismissed": False})
    def edition_dismissal(article_id, dismissed):
        with store.connect() as db:
            if dismissed:
                db.execute("""
                    INSERT OR IGNORE INTO edition_dismissal (article)
                    SELECT article FROM edition_article WHERE article=?
                """, (article_id,))
            else:
                db.execute("DELETE FROM edition_dismissal WHERE article=?", (article_id,))
            edition = db.execute("SELECT day FROM edition_article WHERE article=?", (article_id,)).fetchone()
            if edition is None:
                abort(404)
        origin = reading_origin()
        origin.update(origen="edicion", dia=edition["day"])
        adjacent = request.form.get("siguiente", type=int)
        flash("Publicación descartada." if dismissed else "Publicación recuperada.")
        return redirect(return_to_listing(origin, f"publicacion-{adjacent}" if adjacent else None), 303)

    @app.get("/leer/<int:article_id>")
    def reader(article_id):
        with store.connect() as db:
            article = db.execute("SELECT * FROM article WHERE id=?", (article_id,)).fetchone()
            if article is None:
                abort(404)
            nearby = db.execute("""
                SELECT a.* FROM article a WHERE id != ? AND source != ? AND topic=?
                AND published BETWEEN ? AND ?
                AND NOT EXISTS (SELECT 1 FROM source_state s WHERE s.source=a.source AND blocked)
                ORDER BY score DESC
            """, (article_id, article["source"], article["topic"], article["published"] - 4 * DAY,
                  article["published"] + 4 * DAY))
            related = [other for other in nearby if similar(article, other)][:3]
        origin = reading_origin()
        return render_template("reader.html", article=article, origin=origin,
                               back_url=return_to_listing(origin, f"publicacion-{article_id}" if origin else None),
                               minutes=max(1, (len(article["body"].split()) + 219) // 220),
                               related=related)

    @app.post("/leer/<int:article_id>/<action>")
    def article_action(article_id, action):
        if action not in {*REACTIONS, "unsave", "unreact", "resume"}:
            abort(404)
        with store.connect() as db:
            article = db.execute("SELECT * FROM article WHERE id=?", (article_id,)).fetchone()
            if article is None:
                abort(404)
            if action == "resume":
                position = request.form.get("position", type=int)
                if position is None or not 0 <= position <= 100:
                    abort(400)
                db.execute("UPDATE article SET resume=? WHERE id=?", (position, article_id))
                return "", 204
            feedback(db, article, action, int(time.time()), settings(db)["learning"])
        day = request.form.get("edicion")
        if day and action in {"more", "less", "quality"}:
            topic = request.form.get("tema")
            return redirect(url_for("listing", dia=day, tema=topic or None,
                                    leidas="1" if request.form.get("leidas") == "1" else None,
                                    _anchor=f"valoracion-{article_id}"), 303)
        messages = dict(saved="Guardado en tu biblioteca.", unsave="Retirado de la biblioteca.",
                        read="Marcado como leído.", more="Preferencia guardada.", less="Preferencia guardada.",
                        quality="Valoración de la fuente guardada.", unreact="Valoración retirada.")
        flash(messages[action])
        origin = reading_origin()
        if request.form.get("volver") == "lista":
            anchor = None if action == "read" else f"publicacion-{article_id}"
            return redirect(return_to_listing(origin, anchor), 303)
        if action == "read" and request.form.get("volver") == "edicion":
            return redirect(url_for("listing"), 303)
        return redirect(url_for("reader", article_id=article_id, **origin), 303)

    @app.get("/fuentes/reddit")
    def reddit():
        names = reddit_communities(os.environ.get("RADAR_REDDIT_COMMUNITIES", ""))
        credentials = [os.environ.get(f"RADAR_REDDIT_{key}", "")
                       for key in ("CLIENT_ID", "CLIENT_SECRET", "USER_AGENT")]
        configured = bool(names) and all(credentials)
        community = request.args.get("comunidad", names[0] if names else "")
        if configured and community not in names:
            abort(404)
        posts, error = [], None
        if configured:
            try:
                posts = reddit_latest(community, *credentials)
            except (OSError, KeyError, ValueError, TypeError):
                error = "No se pudo consultar Reddit. Revisa la autorización de la API y vuelve a intentarlo."
        return render_template("reddit.html", configured=configured, communities=names,
                               community=community, posts=posts, error=error)

    @app.get("/ajustes")
    def options():
        section = request.args.get("seccion", "aprendizaje")
        if section not in SETTINGS_SECTIONS:
            section = "aprendizaje"
        now = int(time.time())
        with store.connect() as db:
            config = settings(db)
            context = {"config": config, "settings_section": section}
            if section in {"aprendizaje", "temas", "fuentes"}:
                learned = preferences(db, now, config["learning"])
                context["learned"] = learned
            if section == "aprendizaje":
                terms = ((topic, word, value) for (topic, word), value in learned[1].items() if abs(value) >= 1)
                ignored = learned[3]["ignored"]
                if not config["learning"]:
                    ignored = [tuple(row) for row in db.execute("SELECT topic, feature FROM learning_ignored")]
                suggestions = learning_suggestions(config, learned)
                context.update(learned_terms=sorted(terms, key=lambda item: abs(item[2]), reverse=True)[:20],
                               suggestions=suggestions, trial_terms=trial_interests(suggestions),
                               metrics=learning_metrics(db, now),
                               evolution=learning_timeline(db, now, learned), ignored=sorted(ignored))
            elif section == "edicion":
                usage = db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0]
                context.update(usage=usage, limits=INTEGER_OPTIONS)
            elif section == "fuentes":
                context["state"] = {row["source"]: row for row in db.execute("SELECT * FROM source_state")}
        return render_template("settings.html", **context)

    @app.get("/ajustes/descartadas")
    def discarded():
        with store.connect() as db:
            config = settings(db)
            threshold = config["threshold"]
            candidates = edition_candidates(db, int(time.time()), config, minimum_score=max(0, threshold - 8))
            rows = [article for article in candidates if article["score"] < threshold][:15]
        return render_template("discarded.html", rows=rows, threshold=threshold, origin={"origen": "descartadas"})

    @app.post("/ajustes/<operation>")
    def update_options(operation):
        with store.connect() as db:
            if operation == "guardar":
                values = {}
                for key, (minimum, maximum) in INTEGER_OPTIONS.items():
                    value = request.form.get(key, type=int)
                    if value is None or not minimum <= value <= maximum:
                        abort(400)
                    values[key] = value
                values.update({key: key in request.form for key in BOOLEAN_OPTIONS})
                db.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)",
                               [(key, json.dumps(value)) for key, value in values.items()])
            elif operation == "tema":
                topic = request.form.get("topic")
                priority = request.form.get("priority", type=int)
                if topic not in TOPICS or priority is None or not 0 <= priority <= 100:
                    abort(400)
                keywords = [item.strip()[:80] for item in request.form.get("keywords", "").split(",")
                            if item.strip()][:40]
                if not keywords:
                    abort(400)
                db.execute("INSERT OR REPLACE INTO topic_settings VALUES (?, ?, ?, ?)",
                           (topic, priority, json.dumps(keywords), request.form.get("excluded", "")[:1000]))
            elif operation == "fuente":
                source = request.form.get("source")
                if source not in SOURCES:
                    abort(400)
                db.execute("""
                    INSERT INTO source_state(source, blocked) VALUES (?, 1)
                    ON CONFLICT(source) DO UPDATE SET blocked=NOT source_state.blocked
                """, (source,))
            elif operation == "escanear":
                wakeup.set()
            elif operation in {"aceptar-interes", "ignorar-interes", "recuperar-interes"}:
                topic, feature = request.form.get("topic"), request.form.get("feature", "")
                if topic not in TOPICS or not feature or len(feature) > 80:
                    abort(400)
                if operation == "aceptar-interes":
                    db.execute("BEGIN IMMEDIATE")
                config = settings(db)
                learned = preferences(db, int(time.time()), config["learning"])
                key = (topic, feature)
                if operation == "aceptar-interes":
                    if key not in {(t, f) for t, f, _, _ in learning_suggestions(config, learned)}:
                        abort(400)
                    info = config["topics"][topic]
                    keywords = [*info["keywords"], feature]
                    db.execute("INSERT OR REPLACE INTO topic_settings VALUES (?, ?, ?, ?)",
                               (topic, info["priority"], json.dumps(keywords), "\n".join(info["excluded"])))
                elif operation == "ignorar-interes":
                    if key not in learned[1]:
                        abort(400)
                    db.execute("INSERT OR IGNORE INTO learning_ignored VALUES (?, ?)", key)
                else:
                    db.execute("DELETE FROM learning_ignored WHERE topic=? AND feature=?", key)
            elif operation == "restablecer":
                db.execute("DELETE FROM learning")
                db.execute("DELETE FROM learning_ignored")
            else:
                abort(404)
        flash("Escaneo solicitado." if operation == "escanear" else "Cambios guardados.")
        section = {"guardar": "edicion", "tema": "temas", "fuente": "fuentes", "escanear": "fuentes"}.get(
            operation, "aprendizaje")
        anchor = "senales" if operation.endswith("-interes") else None
        return redirect(url_for("options", seccion=section, _anchor=anchor), 303)

    @app.template_filter("fecha")
    def format_date(value):
        if not value:
            return "—"
        return datetime.fromtimestamp(value, ZoneInfo(PROFILE["timezone"])).strftime("%d/%m/%Y · %H:%M")

    return app


if __name__ == "__main__":
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    application = create_app()
    stop = threading.Event()
    worker = threading.Thread(target=scheduler,
                              args=(application.extensions["radar_store"], application.extensions["radar_wakeup"], stop),
                              daemon=True)
    worker.start()
    try:
        serve(application, host=os.environ.get("RADAR_HOST", "127.0.0.1"),
              port=int(os.environ.get("RADAR_INTERNAL_PORT", "8787")), threads=4,
              channel_timeout=30, max_request_body_size=64000)
    finally:
        stop.set()
