"""Editorial selection, durable reader state and scheduled maintenance."""
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import time
import unicodedata
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from feeds import fetch_all
from market import scan_market

ROOT = Path(__file__).resolve().parent
PROFILE = json.loads((ROOT / "config/editorial.json").read_text())
SOURCES = {source["id"]: source for source in json.loads((ROOT / "config/sources.json").read_text())}
TOPICS = PROFILE["topics"]
DAY = 86400
REACTIONS = {"more": 8, "less": -8, "quality": -12, "saved": 4, "read": 1}
STOPWORDS = set(("para sobre como esta este estas estos desde entre puede nuevo nueva nuevos nuevas "
                 "todo todos ahora tras cada sido the with that this from what which their your "
                 "have more will first has and are not por del con los las una sus más han puede "
                 "pueden datos informa importante").split())
LEGAL_TAX_TERMS = ("fiscalidad", "tributaria", "tributario", "tributarias", "tributarios", "irpf",
                   "impuesto", "impuestos", "iva", "deducciones", "ley de arrendamientos",
                   "renta de las personas físicas", "rentas", "cuota de autónomos", "retenciones")
TOPIC_IMPACT = {
    "apple": ("automatización", "privacidad", "nueva versión", "atajos", "shortcuts"),
    "ai": ("agentes", "benchmark", "pesos abiertos", "automatización", "context window"),
    "bitcoin": ("consenso", "bitcoin core", "minería", "autocustodia", "mainnet", "custody"),
    "tax": LEGAL_TAX_TERMS,
    "insurance": ("solvencia", "supervisión", "cobertura", "mediación", "dgsfp", "eiopa", "reaseguro"),
    "nuclear": ("smr", "licencia", "uranio", "nuclear safety", "operational safety"),
    "quantum": ("quantum computer", "qubits", "error correction", "criptografía poscuántica", "results"),
    "synology": ("actualización de seguridad", "security update", "container manager", "vulnerabilidad",
                 "package update", "synology photos", "synology drive", "synology calendar"),
}


def normalize(text):
    return "".join(char for char in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(char))


def words(text):
    return re.findall(r"[a-z0-9]+", normalize(text))


def contains(tokens, keyword):
    return f" {' '.join(words(keyword))} " in tokens


def terms(title):
    return [word for word in dict.fromkeys(words(title))
            if len(word) >= 4 and word not in STOPWORDS and not word.isdecimal()][:8]


def clamp(value):
    return max(0, min(100, value))


def date_of_edition(timestamp):
    local = datetime.fromtimestamp(timestamp, ZoneInfo(PROFILE["timezone"]))
    return (local.date() - timedelta(days=local.hour < PROFILE["edition_hour"])).isoformat()


class Store:
    def __init__(self, path):
        self.path = path
        with self.connect() as db:
            db.executescript("""
                PRAGMA auto_vacuum = INCREMENTAL;
                PRAGMA journal_mode = WAL;
                CREATE TABLE IF NOT EXISTS article (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT UNIQUE NOT NULL, source TEXT NOT NULL,
                    topic TEXT NOT NULL, published INTEGER NOT NULL, title TEXT NOT NULL,
                    summary TEXT NOT NULL, body TEXT NOT NULL, full_text INTEGER NOT NULL,
                    translated INTEGER NOT NULL, title_original TEXT NOT NULL,
                    keywords TEXT NOT NULL, score REAL NOT NULL, reason TEXT NOT NULL,
                    discover INTEGER NOT NULL, kind TEXT NOT NULL,
                    saved INTEGER NOT NULL DEFAULT 0, read_at INTEGER,
                    reaction TEXT, resume INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS article_published ON article(published);
                CREATE TABLE IF NOT EXISTS editions (day TEXT PRIMARY KEY, created INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS edition_article (
                    day TEXT NOT NULL REFERENCES editions(day) ON DELETE CASCADE,
                    article INTEGER NOT NULL REFERENCES article(id) ON DELETE CASCADE,
                    position INTEGER NOT NULL, discovery INTEGER NOT NULL, PRIMARY KEY(day, article),
                    UNIQUE(article)
                );
                CREATE TABLE IF NOT EXISTS source_state (
                    source TEXT PRIMARY KEY, blocked INTEGER NOT NULL DEFAULT 0,
                    checked INTEGER, items INTEGER, error TEXT
                );
                CREATE TABLE IF NOT EXISTS learning (
                    article INTEGER NOT NULL, action TEXT NOT NULL, topic TEXT NOT NULL,
                    source TEXT NOT NULL, keywords TEXT NOT NULL, time INTEGER NOT NULL,
                    PRIMARY KEY(article, action)
                );
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS topic_settings (
                    topic TEXT PRIMARY KEY, priority INTEGER NOT NULL, keywords TEXT NOT NULL,
                    excluded TEXT NOT NULL DEFAULT ''
                );
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            with db:
                yield db
        finally:
            db.close()


def settings(db):
    result = dict(PROFILE)
    result.update({row["key"]: json.loads(row["value"]) for row in db.execute("SELECT * FROM settings")})
    topics = {key: dict(topic, priority=50, excluded=[]) for key, topic in TOPICS.items()}
    for row in db.execute("SELECT * FROM topic_settings"):
        topics[row["topic"]].update(priority=row["priority"], keywords=json.loads(row["keywords"]),
                                    excluded=row["excluded"].splitlines())
    result["topics"] = topics
    return result


def preferences(db, now):
    by_topic, by_keyword, by_source = Counter(), Counter(), Counter()
    familiar = set()
    for signal in db.execute("SELECT * FROM learning WHERE time >= ?", (now - 180 * DAY,)):
        weight = REACTIONS[signal["action"]] * 0.5 ** ((now - signal["time"]) / (60 * DAY))
        by_source[signal["source"]] += weight
        if signal["action"] != "quality":
            by_topic[signal["topic"]] += weight
            by_keyword.update({word: weight for word in json.loads(signal["keywords"])})
        if weight > 0:
            familiar.add(signal["source"])
    return by_topic, by_keyword, by_source, familiar


def nuclear_milestone(tokens):
    return any(contains(tokens, term) for term in (
        "smr", "uranio", "uranium", "nuke", "nukl", "licencia", "otorga autorización",
        "license granted", "operating licence", "construction permit", "autorización de construcción",
        "primer reactor", "first reactor", "primera criticidad", "first criticality", "grid connection",
        "conexión a la red", "entra en servicio", "commercial operation", "final investment decision",
        "decisión de inversión", "cierre definitivo", "abandono nuclear", "prórroga nuclear",
        "fusión nuclear", "nuclear fusion", "reactor modular", "nuclear accident", "accidente nuclear",
    ))


def iaea_impact(title):
    """Identify a concrete development in a headline from the OIEA feed."""
    if any(contains(title, term) for term in (
        "school", "training", "workshop", "webinar", "symposium", "townhall",
        "call for papers", "call for abstracts", "career", "careers", "steering committee",
    )):
        return None

    def mentions(*terms):
        return any(contains(title, term) for term in terms)

    plant = mentions("nuclear power plant", "nuclear power station", "nuclear plant",
                     "nuclear reactor", "reactor", "nuclear unit", "smr")
    if plant and mentions("reaches first criticality", "achieves first criticality",
                          "connected to the grid", "connects to the grid", "enters commercial operation",
                          "begins commercial operation", "first concrete poured",
                          "construction begins", "construction starts", "begins construction",
                          "final investment decision", "permanently shuts down", "permanent shutdown"):
        return "Hito de construcción, operación o cierre"
    if plant and mentions("grants operating licence", "grants operating license", "licence granted",
                          "license granted", "issues operating licence", "issues operating license",
                          "approves construction", "grants construction permit", "licence revoked",
                          "license revoked", "approves lifetime extension"):
        return "Decisión regulatoria sobre un reactor o central"
    if plant and mentions("loses off site power", "loss of off site power", "unplanned shutdown",
                          "emergency shutdown", "radiological release confirmed",
                          "confirmed radioactive release", "actual release of radioactive material"):
        return "Incidente con consecuencias operativas o radiológicas"
    if mentions("adopts new safety standards", "issues new safety requirements") and mentions(
        "nuclear", "nuclear power", "reactor", "radiological events"
    ):
        return "Nuevo requisito internacional de seguridad"
    if mentions("new guide for rating and communicating nuclear and radiological events"):
        return "Nueva guía internacional para clasificar y comunicar incidentes"
    return None


def rank(article, source, config, learned, now):
    title = f" {' '.join(words(article['title']))} "
    text = f" {' '.join(words(article['title'] + ' ' + article['summary']))} "
    focused_bitcoin = source.get("bitcoin_focus") and any(
        contains(title, term) for term in ("bitcoin", "btc", "lightning network")
    )
    if source.get("bitcoin_focus") and not focused_bitcoin:
        return None
    iaea_reason = iaea_impact(title) if source["id"] == "iaea" else None
    if source["id"] == "iaea" and not iaea_reason:
        return None
    hardware_coverage = source.get("hardware") and any(contains(title, term) for term in (
        "presenta", "lanzamiento", "análisis", "review", "comparativa", "a prueba",
        "batería", "autonomía", "rendimiento", "reparación", "seguridad",
        "actualización", "retirada", "precio oficial", "disponibilidad",
    ))
    if source.get("hardware") and not hardware_coverage:
        return None
    flags = sum(contains(title, word) for word in
                ("patrocinado", "sponsored", "no vas a creer", "se dispara", "no te lo pierdas", "grand slam"))
    rumor = any(contains(title, word) for word in ("rumor", "filtración", "leak", "rumour"))
    opinion = any(contains(title, word) for word in ("opinión", "editorial", "opinion"))
    topic_scores = []
    for key in source["topics"]:
        topic = config["topics"][key]
        if key == "nuclear" and not (iaea_reason or nuclear_milestone(title)):
            continue
        if key == "tax" and source["id"].startswith("boe") and not any(
                contains(title, word) for word in LEGAL_TAX_TERMS):
            continue
        if any(contains(text, word) for word in topic["excluded"]):
            continue
        hits = [word for word in topic["keywords"] if contains(text, word)]
        if focused_bitcoin and key == "bitcoin" and not hits and contains(title, "btc"):
            hits = ["BTC"]
        strong = sum(contains(title, word) for word in hits)
        if iaea_reason and key == "nuclear":
            topic_scores.append((max(17, min(24, 5 * len(hits) + 10 * strong)), key, hits))
        elif hits:
            topic_scores.append((min(24, 5 * len(hits) + 10 * strong), key, hits))
    if not topic_scores:
        return None
    match, topic, hits = max(topic_scores, key=lambda match: match[0])
    if topic == "bitcoin" and any(contains(title, word) for word in
                                  ("predicción", "predice", "pronóstico de precio", "objetivo de precio",
                                   "price prediction", "price forecast", "precio hoy", "price today")):
        return None

    topic_weights, keyword_weights, source_weights, familiar = learned
    keywords = terms(article["title"])
    adjustment = max(-20, min(20, topic_weights[topic] * 0.5
                              + sum(keyword_weights[word] for word in keywords) * 0.3))
    official = source["official"]
    evidence = iaea_reason or hardware_coverage or any(contains(text, word) for word in (
        "publica", "ley", "decreto", "reglamento", "vulnerabilidad", "seguridad",
        "releases", "release", "fix", "security", "updates", "actualización",
        "lanzamiento", "compatible", "introduces", "resultados", "nuevas funciones",
        "entra en vigor", "implementación", "study", "research", "demuestra", "reactor")
        + TOPIC_IMPACT[topic])
    actionable = any(contains(text, word) for word in (
        "guía", "tutorial", "cómo", "how to", "requisitos", "deducciones",
        "paso a paso", "documentación", "compatible", "solución", "configuración"))
    reliability = source["quality"] + max(-20, min(8, source_weights[source["id"]] / 2))
    if topic in {"tax", "insurance"} and not official:
        reliability -= 10
    criteria = dict(affinity=clamp(64 + match + (config["topics"][topic]["priority"] - 50) * 0.45 + adjustment),
                    impact=clamp(62 + (17 if evidence else 0) + (13 if official else 0)),
                    reliability=clamp(reliability),
                    utility=clamp(68 + (18 if actionable else 0) + (10 if article["full_text"] else 0)),
                    community=50,
                    freshness=clamp(100 - (now - article["published"]) / DAY * 8))
    score = sum(criteria[key] * weight for key, weight in config["weights"].items()) / 100
    score -= 15 * flags + 16 * rumor + 5 * opinion
    reason = iaea_reason or "Coincide con " + ", ".join(hits[:3])
    if official:
        reason += " · Fuente oficial"
    if evidence and not iaea_reason:
        reason += " · Señales de impacto en el texto"
    if actionable:
        reason += " · Aplicación práctica"
    if adjustment > 2:
        reason += " · Afinidad aprendida"
    return dict(article, source=source["id"], topic=topic, score=round(clamp(score), 1),
                reason=reason, keywords=json.dumps(keywords),
                discover=source["id"] not in familiar and source["discover"],
                kind="Rumor" if rumor else "Opinión" if opinion else "Publicación")


def similar(left, right):
    left_words = set(words(left["title"])) - STOPWORDS
    right_words = set(words(right["title"])) - STOPWORDS
    if left_words == right_words:
        return bool(left_words)
    common = len(left_words & right_words)
    return common >= 5 and common / len(left_words | right_words) >= 0.72


def select(candidates, limit, percentage):
    """Reserve discovery slots and favor diversity across topics and publishers."""
    available = Counter(article["topic"] for article in candidates)
    topic_limits = {"nuclear": 1}
    size = min(limit, sum(min(topic_limits.get(topic, 3), count) for topic, count in available.items()))
    target = (size * percentage + 50) // 100
    by_topic, by_source = Counter(), Counter()
    chosen = {}

    def pick(pool, goal, discovery, diversify=True):
        for article in pool:
            if len(chosen) >= goal:
                break
            topic, source = article["topic"], article["source"]
            if (article["id"] in chosen or by_topic[topic] >= topic_limits.get(topic, 3)
                    or (diversify and by_source[source] >= 2)):
                continue
            chosen[article["id"]] = discovery
            by_topic[topic] += 1
            by_source[source] += 1

    exploratory = [article for article in candidates if article["discover"]]
    pick(exploratory, target, True)
    pick(exploratory, target, True, diversify=False)
    pick(candidates, size, False)
    pick(candidates, size, False, diversify=False)
    return [(article["id"], chosen[article["id"]]) for article in candidates if article["id"] in chosen]


def save_edition(db, timestamp, config):
    day = date_of_edition(timestamp)
    if db.execute("SELECT 1 FROM editions WHERE day = ?", (day,)).fetchone():
        return
    recent = db.execute("""
        SELECT * FROM article a
        WHERE published BETWEEN ? AND ? AND score >= ?
          AND NOT EXISTS (SELECT 1 FROM source_state s WHERE s.source=a.source AND blocked)
        ORDER BY score DESC, published DESC, id
    """, (timestamp - config["max_age_days"] * DAY, timestamp, config["threshold"])).fetchall()
    prior_ids = {row[0] for row in db.execute("SELECT article FROM edition_article")}
    prior = [row for row in recent if row["id"] in prior_ids]
    unique = []
    for article in recent:
        if article["topic"] == "nuclear":
            title = f" {' '.join(words(article['title_original']))} "
            relevant = iaea_impact(title) if article["source"] == "iaea" else nuclear_milestone(title)
            if not relevant:
                continue
        if article["id"] in prior_ids or any(similar(article, other) for other in prior + unique):
            continue
        unique.append(article)
    chosen = select(unique, config["target_max"], config["discovery_percent"])
    if not chosen:
        return
    db.execute("INSERT INTO editions VALUES (?, ?)", (day, timestamp))
    db.executemany("INSERT INTO edition_article VALUES (?, ?, ?, ?)",
                   [(day, article_id, position, discovery)
                    for position, (article_id, discovery) in enumerate(chosen)])


def local_translate(articles):
    model = Path(os.environ.get("RADAR_MODEL_DIR", ROOT / "data/model"))
    if not (model / "model/model.bin").is_file():
        raise FileNotFoundError("Modelo local inglés → castellano no instalado")
    env = os.environ.copy()
    extra_libs = Path("/opt/translator/python")
    if extra_libs.is_dir():
        env["PYTHONPATH"] = str(extra_libs)
    env.update(OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
    items = [text for article in articles for text in
             (article["title"], article["summary"], article["body"][:3500])]
    result = subprocess.run([sys.executable, str(ROOT / "translate_local.py"), str(model)],
                            input=json.dumps(items), text=True, capture_output=True,
                            timeout=150, env=env, check=True)
    translations = iter(json.loads(result.stdout))
    return [(next(translations), next(translations), next(translations)) for _ in articles]


def ingest(store, now):
    with store.connect() as db:
        config = settings(db)
        learned = preferences(db, now) if config["learning"] else (Counter(), Counter(), Counter(), set())
        blocked = {row[0] for row in db.execute("SELECT source FROM source_state WHERE blocked")}
        known = {row["url"]: row for row in db.execute(
            "SELECT * FROM article WHERE published >= ?", (now - config["max_age_days"] * DAY,))}
    sources = [source for source in SOURCES.values() if source["id"] not in blocked and
               (source["language"] == "es" or (source["official"] and config["foreign_official"]))]
    new = {}
    status = []
    for source, entries, error in fetch_all(sources):
        status.append((source["id"], now, len(entries) if not error else None, error))
        for article in entries:
            if not now - config["max_age_days"] * DAY <= article["published"] <= now:
                continue
            ranked = rank(article, source, config, learned, now)
            if ranked and (article["url"] not in new or ranked["score"] > new[article["url"]]["score"]):
                new[article["url"]] = ranked

    market_alerts = scan_market(int(time.time()))
    translated = {}
    pending = sorted((article for article in new.values()
                      if SOURCES[article["source"]]["language"] == "en" and article["url"] not in known
                      and article["score"] >= config["threshold"] - 6),
                     key=lambda article: article["score"], reverse=True)[:12]
    translator_error = None
    if pending:
        try:
            translated = dict(zip((article["url"] for article in pending), local_translate(pending), strict=True))
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            translator_error = f"{type(error).__name__}: traducción local no disponible"
            logging.warning("%s", translator_error)
    with store.connect() as db:
        db.executemany("""
            INSERT INTO source_state(source, checked, items, error) VALUES (?, ?, ?, ?)
            ON CONFLICT(source) DO UPDATE SET checked=excluded.checked, items=excluded.items, error=excluded.error
        """, status)
        for url, article in new.items():
            foreign = SOURCES[article["source"]]["language"] == "en"
            original = article["title"]
            if foreign:
                cached = known.get(url)
                text = translated.get(url)
                if text is None and cached and cached["translated"] and cached["title_original"] == original:
                    text = cached["title"], cached["summary"], cached["body"]
                if text is None:
                    continue
                article["full_text"] = article["full_text"] and len(article["body"]) <= 3500
                article["title"], article["summary"], article["body"] = text
            db.execute("""
                INSERT INTO article(url, source, topic, published, title, summary, body, full_text,
                                    translated, title_original, keywords, score, reason, discover, kind)
                VALUES (:url, :source, :topic, :published, :title, :summary, :body, :full_text,
                        :translated, :title_original, :keywords, :score, :reason, :discover, :kind)
                ON CONFLICT(url) DO UPDATE SET score=excluded.score, reason=excluded.reason, discover=excluded.discover
            """, dict(article, translated=foreign, title_original=original))
        db.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)",
                       [("last_scan", json.dumps(now)), ("translator_error", json.dumps(translator_error)),
                        ("market_alerts", json.dumps(market_alerts))])
        cleanup(db, config, now)


def cleanup(db, config, now):
    if not config["cleanup"]:
        return
    db.execute("DELETE FROM article WHERE NOT saved AND published < ?",
               (now - config["retention_days"] * DAY,))
    while True:
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        free = db.execute("PRAGMA freelist_count").fetchone()[0]
        size = db.execute("PRAGMA page_size").fetchone()[0]
        if (pages - free) * size <= config["storage_mb"] * 1_000_000:
            break
        removed = db.execute("""
            DELETE FROM article WHERE id IN (SELECT id FROM article WHERE NOT saved ORDER BY published, id LIMIT 100)
        """).rowcount
        if not removed:
            break
    db.execute("DELETE FROM editions WHERE created < ?", (now - config["retention_days"] * DAY,))
    db.execute("DELETE FROM learning WHERE time < ?", (now - 180 * DAY,))
    db.execute("PRAGMA incremental_vacuum(128)")


def feedback(db, article, action, now, learning_on):
    if action in {"saved", "unsave"}:
        db.execute("UPDATE article SET saved=? WHERE id=?", (action == "saved", article["id"]))
        if action == "unsave":
            db.execute("DELETE FROM learning WHERE article=? AND action='saved'", (article["id"],))
            return
    if action == "read":
        db.execute("UPDATE article SET read_at=COALESCE(read_at, ?) WHERE id=?", (now, article["id"]))
    if action in {"more", "less", "quality"}:
        db.execute("UPDATE article SET reaction=? WHERE id=?", (action, article["id"]))
        db.execute("DELETE FROM learning WHERE article=? AND action IN ('more','less','quality') AND action!=?",
                   (article["id"], action))
    if learning_on:
        db.execute("INSERT OR IGNORE INTO learning VALUES (?, ?, ?, ?, ?, ?)",
                   (article["id"], action, article["topic"], article["source"], article["keywords"], now))


def scheduler(store, wakeup, stop, scans_enabled=True):
    while not stop.is_set():
        try:
            now = int(time.time())
            with store.connect() as db:
                config = settings(db)
            last_scan = config.get("last_scan", 0)
            if scans_enabled and (wakeup.is_set() or now - last_scan >= config["scan_hours"] * 3600):
                wakeup.clear()
                ingest(store, now)
            with store.connect() as db:
                save_edition(db, int(time.time()), settings(db))
        except Exception:
            logging.exception("Fallo en el ciclo de SuperRadar")
        wakeup.wait(20)
