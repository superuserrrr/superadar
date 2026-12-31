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
from functools import lru_cache
from math import tanh
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from advisories import ADVISORY_MAX_AGE, ADVISORY_SOURCES, security_notices
from feeds import fetch_all
from market import scan_market

ROOT = Path(__file__).resolve().parent
PROFILE = json.loads((ROOT / "config/editorial.json").read_text())
SOURCES = {source["id"]: source for source in json.loads((ROOT / "config/sources.json").read_text())}
TOPICS = PROFILE["topics"]
DAY = 86400
TRANSLATED_BODY_LIMIT = 3500
SPANISH_MARGIN = 8
SCAN_RETRY_SECONDS = 15 * 60
REACTIONS = {"more": 8, "less": -8, "quality": -12, "saved": 4, "read": 0.25}
READ_AFFINITY_CAP = 2
FULL_AFFINITY_SUPPORT = 3
STOPWORDS = set(("para sobre como esta este estas estos desde entre puede nuevo nueva nuevos nuevas "
                 "todo todos ahora tras cada sido the with that this from what which their your "
                 "have more will first has and are not por del con los las una sus más han puede "
                 "pueden datos informa importante a al de el en la un y o by for in is of on to").split())
GENERIC_NEGATIVE_TERMS = frozenset("apple iphone bitcoin synology lanza anuncia presenta llega publica".split())
# Canonical subtopics, intentionally conservative; source quality stays separate.
CONCEPTS = {
    "synology": {
        "synology photos": ("photos para synology",),
        "synology drive": ("drive para synology",),
        "synology calendar": ("synology calendar", "calendario synology"),
        "container manager": ("container manager", "docker", "contenedores"),
        "dsm": ("dsm", "diskstation manager"),
        "seguridad": ("security update", "actualizacion de seguridad", "vulnerability", "vulnerabilidad"),
        "copias de seguridad": ("backup", "backups", "copia de seguridad", "hyper backup"),
    },
    "apple": {"atajos": ("shortcuts", "shortcut", "atajo", "atajos"),
              "macos": ("macos", "mac os", "os x"), "ios": ("ios",),
              "privacidad": ("privacy", "privacidad"), "automatizacion": ("automation", "automatizacion")},
    "ai": {"modelos locales": ("local model", "local models", "modelo local", "modelos locales", "ollama", "lm studio"),
           "agentes": ("agent", "agents", "agente", "agentes"), "codigo abierto": ("open source", "codigo abierto"),
           "automatizacion": ("automation", "automatizacion")},
    "bitcoin": {"autocustodia": ("self custody", "self-custody", "autocustodia"),
                "mineria": ("mining", "mineria"), "lightning": ("lightning network", "lightning"),
                "bitcoin core": ("bitcoin core",)},
    "tax": {"alquiler": ("arrendamiento", "arrendamientos", "alquiler", "alquileres"),
            "irpf": ("irpf", "renta de las personas fisicas")},
    "insurance": {"seguro de salud": ("seguro de salud", "seguros de salud", "adeslas"),
                  "responsabilidad civil": ("responsabilidad civil", "liability insurance")},
    "nuclear": {"smr": ("small modular reactor", "reactor modular", "smr", "smrs"), "uranio": ("uranium", "uranio")},
    "quantum": {"criptografia poscuantica": ("post quantum", "post-quantum", "criptografia poscuantica"),
                "correccion de errores": ("error correction", "correccion de errores")},
}
LEARNING_GENERIC = GENERIC_NEGATIVE_TERMS | frozenset(
    ("synology nas diskstation apple iphone ipad macbook mac bitcoin btc inteligencia artificial ai ia seguros seguro "
     "nuclear quantum cuantica datos lanzamiento actualizacion actualizaciones update release new nueva nuevas presenta "
     "version versiones announced announces now users mejores mejor mejoras noticia noticias novedades ultima ultimas "
     "latest disponible guia tutorial").split()
) | frozenset(("inteligencia artificial", "energia nuclear", "nuclear energy", "nuclear power",
               "computacion cuantica", "quantum computing", "el seguro"))
TOPIC_IMPACT = {
    "apple": ("automatización", "privacidad", "nueva versión", "atajos", "shortcuts",
              "ajustes", "permisos", "app permission", "app permissions"),
    "ai": ("agentes", "benchmark", "pesos abiertos", "automatización", "context window"),
    "bitcoin": ("consenso", "bitcoin core", "minería", "autocustodia", "mainnet", "custody"),
    "tax": tuple(TOPICS["tax"]["legal_terms"]),
    "insurance": ("solvencia", "supervisión", "cobertura", "mediación", "dgsfp", "eiopa", "reaseguro"),
    "nuclear": ("smr", "licencia", "uranio", "nuclear safety", "operational safety"),
    "quantum": ("quantum computer", "qubits", "error correction", "criptografía poscuántica", "results"),
    "synology": ("actualización de seguridad", "security update", "container manager", "vulnerabilidad",
                 "package update", "synology photos", "synology drive", "synology calendar"),
}
TITLE_EVENTS = (
    ("Cambio normativo", ("aprueba una ley", "aprueba la ley", "entra en vigor", "publica el decreto",
                          "grants operating licence", "law takes effect")),
    ("Corrección de seguridad", ("corrige una vulnerabilidad", "corrige vulnerabilidades",
                                 "parche de seguridad", "fixes a vulnerability", "security patch")),
    ("Disponibilidad anunciada", ("ya está disponible", "publica el código fuente",
                                   "libera los pesos", "general availability", "open weights released")),
    ("Resultados empresariales", ("resultados trimestrales", "publica sus resultados", "presenta el 10 q",
                                   "earnings report", "reports quarterly results")),
    ("Avance experimental", ("demuestra la corrección de errores", "demonstrates quantum error correction")),
)
IMPACT_TERMS = (
    "publica", "ley", "decreto", "reglamento", "vulnerabilidad", "seguridad",
    "releases", "release", "fix", "security", "updates", "actualización",
    "lanzamiento", "compatible", "introduces", "resultados", "nuevas funciones",
    "entra en vigor", "implementación", "study", "research", "demuestra", "reactor",
)
HEADLINE_EQUIVALENTS = {"examina": "evalua", "reaseguros": "reaseguro"}
PREMIUM_EQUIVALENTS = {"prima": "primas", "subira": "sube", "suben": "sube", "subiran": "sube"}
SOFTWARE_VERSION = re.compile(
    r"\b(ios|ipados|macos|watchos|tvos|visionos|dsm|bitcoin core)(?: [a-z]+)?\s+v?(\d+(?:\.\d+)+)"
    r"(?![a-z0-9]|\.\d)"
)
RELEASE_BEFORE = re.compile(
    r"\b(?:(?:lanza|publica|libera|releases|released)(?: oficialmente)?"
    r"|llega|ya (?:esta )?disponible|novedades de|actualizacion de"
    r"|ya puedes (?:actualizar|instalar|descargar)(?: tu (?:iphone|ipad|mac))?(?: a)?)\s+$"
)
RELEASE_AFTER = re.compile(r"^\W*(?:ya (?:esta )?disponible|(?:is )?now available|is (?:out|here|ready)"
                           r"|has landed|rolls out|(?:is )?rolling out)\b")
RELEASE_EXCLUSIONS = (
    "beta", "rc", "release candidate", "preview", "próximamente", "rumor", "expected", "podría",
    "guía", "cómo", "how to", "trucos", "problema", "problemas", "batería", "battery",
    "seguridad", "security", "vulnerabilidad", "vulnerability", "fallo", "parche", "corrige", "fixes", "cve",
)
APPLE_STABLE_RELEASE = re.compile(r"(?:iOS|macOS) \d+(?:\.\d+){1,2} \(\d{2}[A-Z]\d+\)", re.IGNORECASE)
APPLE_SUBJECTS = ("apple", "iphone", "ipad", "mac", "macbook", "imac", "ios", "ipados", "macos",
                  "carplay", "safari", "airpods", "siri", "icloud", "app store")
APPLE_GUIDANCE = ("trucos", "configurar", "solucionar", "se arreglan", "how to fix", "troubleshoot",
                  "troubleshooting", "workaround", "permission warnings", "avisos de permisos")
APPLE_SPECULATION = ("expected for", "is expected to", "per report", "report suggests", "se espera que apple",
                     "podría llegar", "rumored", "rumoured", "may have leaked", "may have just leaked",
                     "supuesta fecha", "filtran la fecha", "filtrada la fecha", "prototipo filtrado")
APP_USES = (
    "atajos", "automatización", "automatizar", "organizar", "dictado", "capturas", "editar", "edición",
    "convertir archivos", "calendario", "notas", "contraseñas", "copias de seguridad", "sincronizar",
    "privacidad", "radio", "podcast", "productividad", "screen sharing", "shortcuts", "dictation",
    "screenshots", "password", "file conversion", "calendar", "automation", "productivity",
)
SYNOLOGY_SUBJECTS = ("synology", "dsm", "diskstation", "ds224+", "container manager")
SYNOLOGY_GUIDANCE = ("configura", "configurar", "sincroniza", "sincronizar", "restaurar", "recuperar",
                    "compartir", "copia automática", "copias de seguridad", "solucionas", "solucionar",
                    "migrar", "problema de permisos")


def normalize(text):
    return "".join(char for char in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(char))


def words(text):
    return re.findall(r"[a-z0-9]+", normalize(text))


@lru_cache(maxsize=512)
def normalized_phrase(keyword):
    phrase = " ".join(words(keyword))
    return f" {phrase} " if phrase else ""


def contains(tokens, keyword):
    phrase = normalized_phrase(keyword)
    return bool(phrase) and phrase in tokens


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
                CREATE TABLE IF NOT EXISTS article_origin (
                    article INTEGER PRIMARY KEY REFERENCES article(id) ON DELETE CASCADE,
                    summary TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS editions (day TEXT PRIMARY KEY, created INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS edition_article (
                    day TEXT NOT NULL REFERENCES editions(day) ON DELETE CASCADE,
                    article INTEGER NOT NULL REFERENCES article(id) ON DELETE CASCADE,
                    position INTEGER NOT NULL, discovery INTEGER NOT NULL, PRIMARY KEY(day, article),
                    UNIQUE(article)
                );
                CREATE TABLE IF NOT EXISTS edition_interest (
                    article INTEGER PRIMARY KEY REFERENCES edition_article(article) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS edition_dismissal (
                    article INTEGER PRIMARY KEY REFERENCES edition_article(article) ON DELETE CASCADE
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
                CREATE TABLE IF NOT EXISTS learning_ignored (
                    topic TEXT NOT NULL, feature TEXT NOT NULL, PRIMARY KEY(topic, feature)
                );
                CREATE INDEX IF NOT EXISTS learning_time ON learning(time);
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
    topics = {key: dict(topic, priority=50, excluded=list(topic.get("excluded", ()))) for key, topic in TOPICS.items()}
    for row in db.execute("SELECT * FROM topic_settings"):
        topics[row["topic"]].update(priority=row["priority"], keywords=json.loads(row["keywords"]),
                                    excluded=row["excluded"].splitlines())
    result["topics"] = topics
    return result


def source_enabled(source, config):
    return source["language"] == "es" or (
        source["language"] == "en" and config["foreign_official"]
        and (source["official"] or source.get("translate", False))
    )


def learning_features(topic, title, fallback=()):
    return list(_learning_features(topic, title, tuple(fallback)))


@lru_cache(maxsize=4096)
def _learning_features(topic, title, fallback):
    """Canonical features scoped to a topic; preserve relevant short product names."""
    tokens = normalized_phrase(title)
    concepts = []
    consumed = set()
    for concept, aliases in CONCEPTS.get(topic, {}).items():
        matching = [alias for alias in (concept, *aliases) if contains(tokens, alias)]
        if (concept == "synology photos" and contains(tokens, "synology") and contains(tokens, "gestión de fotos")
                and not any(contains(tokens, service) for service in ("google fotos", "google photos", "amazon photos"))):
            matching.append("gestión de fotos")
        if matching:
            concepts.append(concept)
            consumed.update(word for alias in matching for word in words(alias))
    # Configured phrases and their known variants are useful even outside the curated list.
    for keyword in sorted(TOPICS[topic]["keywords"], key=lambda key: -len(words(key))):
        aliases = TOPICS[topic].get("aliases", {}).get(keyword.casefold(), ())
        matching = [alias for alias in (keyword, *aliases) if contains(tokens, alias)]
        key = " ".join(words(keyword))
        if matching and key in LEARNING_GENERIC:
            consumed.update(word for alias in matching for word in words(alias))
            continue
        if (matching and key
                and not set(words(key)).issubset(consumed)
                and not any(set(words(key)) <= set(words(c)) for c in concepts)):
            concepts.append(key)
            consumed.update(word for alias in matching for word in words(alias))
    generic = [word for word in dict.fromkeys(words(title))
               if len(word) >= 4 and word not in STOPWORDS and word not in LEARNING_GENERIC
               and word not in consumed and not word.isdecimal()]
    if not title:
        # Legacy events may outlive their article. Their stored features are still usable.
        generic = [feature for word in fallback if word
                   for feature in learning_features(topic, word)]
    return tuple(dict.fromkeys(concepts + generic))[:8]


def preferences(db, now, enabled=True):
    by_topic, by_keyword, by_source = Counter(), Counter(), Counter()
    state = {"familiar": set(), "seen_sources": set(), "ignored": set(), "support": {}}
    if not enabled:
        return by_topic, by_keyword, by_source, state
    read_topics, read_features = Counter(), Counter()
    state["ignored"] = {(row["topic"], row["feature"]) for row in db.execute("SELECT * FROM learning_ignored")}
    # No destructive migration: reinterpret old events using the original title where available.
    signals = db.execute("""
        SELECT l.*, a.title_original, a.title FROM learning l
        LEFT JOIN article a ON a.id=l.article WHERE l.time BETWEEN ? AND ?
    """, (now - 180 * DAY, now))
    for signal in signals:
        action = signal["action"]
        age = max(0, now - signal["time"])
        weight = REACTIONS[action] * 0.5 ** (age / (60 * DAY))
        if action == "quality":
            by_source[signal["source"]] += weight
            continue
        topic = signal["topic"]
        if topic not in TOPICS:
            continue
        topic_weights, feature_weights = (read_topics, read_features) if action == "read" else (by_topic, by_keyword)
        topic_weights[topic] += weight
        if action in ("more", "saved"):
            state["seen_sources"].add(signal["source"])
        title = signal["title_original"] or signal["title"]
        features = (learning_features(topic, title) if title
                    else learning_features(topic, "", json.loads(signal["keywords"])))
        for feature in features:
            key = (topic, feature)
            if key in state["ignored"]:
                continue
            feature_weights[key] += weight
            if action in ("more", "saved", "less"):
                state["familiar"].add(key)
            if action in ("more", "saved") and age <= 60 * DAY:
                state["support"].setdefault(key, set()).add(signal["article"])
    by_topic.update({key: min(weight, READ_AFFINITY_CAP) for key, weight in read_topics.items()})
    by_keyword.update({key: min(weight, READ_AFFINITY_CAP) for key, weight in read_features.items()})
    return by_topic, by_keyword, by_source, state


def learning_suggestions(config, learned):
    """Offer terms with repeated independent explicit evidence, never auto-edit topics."""
    _, weights, _, state = learned
    suggestions = []
    for (topic, feature), articles in state["support"].items():
        if len(articles) < FULL_AFFINITY_SUPPORT or weights[topic, feature] < 8:
            continue
        info = config["topics"][topic]
        configured = {" ".join(words(keyword)) for keyword in info["keywords"]}
        configured.update(" ".join(words(alias)) for aliases in info.get("aliases", {}).values() for alias in aliases)
        if feature in configured or feature in state["ignored"] or len(info["keywords"]) >= 40:
            continue
        if not feature or len(feature) > 80 or any(contains(normalized_phrase(feature), word) for word in info["excluded"]):
            continue
        suggestions.append((topic, feature, len(articles), weights[topic, feature]))
    return sorted(suggestions, key=lambda item: (-item[2], -item[3], item[0], item[1]))[:8]


@lru_cache(maxsize=len(TOPICS))
def default_topic_terms(topic):
    info = TOPICS[topic]
    phrases = {normalized_phrase(word) for word in info["keywords"]}
    phrases.update(normalized_phrase(alias) for aliases in info.get("aliases", {}).values() for alias in aliases)
    canonical = {normalized_phrase(concept) for concept, aliases in CONCEPTS.get(topic, {}).items()
                 if any(normalized_phrase(word) in phrases for word in (concept, *aliases))}
    return phrases | canonical


def trial_interests(suggestions):
    terms = {}
    for topic, feature, _, _ in suggestions:
        # A default removed from a topic can still be added manually in Ajustes.
        if normalized_phrase(feature) not in default_topic_terms(topic):
            terms.setdefault(topic, []).append(feature)
    return terms


def ranking_preferences(db, now, config):
    """Prepare the visible interests to try for one scan or edition."""
    learned = preferences(db, now, config["learning"])
    learned[3]["trial_terms"] = trial_interests(learning_suggestions(config, learned))
    return learned


def learning_metrics(db, now):
    """Comparable 7-day edition cohorts; interactions reflect current article state."""
    end = datetime.fromisoformat(date_of_edition(now)).date()
    result = []
    for weeks in (0, 1):
        last = end - timedelta(days=7 * weeks)
        first = last - timedelta(days=6)
        row = db.execute("""
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(a.read_at IS NOT NULL), 0) AS read,
                   COALESCE(SUM(a.saved), 0) AS saved,
                   COALESCE(SUM(a.reaction='more'), 0) AS liked,
                   COALESCE(SUM(a.reaction='less' OR a.reaction='quality'), 0) AS rejected,
                   COALESCE(SUM(e.discovery), 0) AS discovery
            FROM edition_article e JOIN article a ON a.id=e.article
            WHERE e.day BETWEEN ? AND ?
        """, (first.isoformat(), last.isoformat())).fetchone()
        result.append(dict(row, first=first.isoformat(), last=last.isoformat()))
    return result


def learning_timeline(db, now, learned):
    """Count retained actions in the last seven Madrid calendar days."""
    zone = ZoneInfo(PROFILE["timezone"])
    today = datetime.fromtimestamp(now, zone).date()
    first = today - timedelta(days=6)
    start = int(datetime.combine(first, datetime.min.time(), zone).timestamp())
    days = [first + timedelta(days=offset) for offset in range(7)]
    series = {day.isoformat(): {"day": day.isoformat(), "label": day.strftime("%d/%m"),
                                "read": 0, "positive": 0, "negative": 0} for day in days}
    categories = {"read": "read", "more": "positive", "saved": "positive", "less": "negative", "quality": "negative"}
    for row in db.execute("SELECT action, time FROM learning WHERE time BETWEEN ? AND ?", (start, now)):
        day = datetime.fromtimestamp(row["time"], zone).date().isoformat()
        category = categories.get(row["action"])
        if category:
            series[day][category] += 1
    rows = list(series.values())
    keys = ("read", "positive", "negative")
    totals = {key: sum(row[key] for row in rows) for key in keys}
    totals["total"] = sum(totals.values())
    for row in rows:
        row["total"] = sum(row[key] for key in keys)
    maximum = max(1, max(row["total"] for row in rows))
    for row in rows:
        for key in keys:
            row[key + "_pct"] = round(100 * row[key] / maximum, 2)
    return {"days": rows, "max": maximum, "totals": totals,
            "features": sum(abs(weight) >= 1 for weight in learned[1].values())}


def nuclear_milestone(tokens):
    return any(contains(tokens, term) for term in (
        "smr", "uranio", "uranium", "nuke", "nukl", "licencia", "otorga autorización",
        "license granted", "operating licence", "construction permit", "autorización de construcción",
        "primer reactor", "first reactor", "primera criticidad", "first criticality", "grid connection",
        "conexión a la red", "entra en servicio", "commercial operation", "final investment decision",
        "decisión de inversión", "cierre definitivo", "abandono nuclear", "prórroga nuclear",
        "fusión nuclear", "nuclear fusion", "reactor modular", "reactores modulares", "nuclear accident",
        "accidente nuclear", "micromodular", "autorización de explotación", "cierre nuclear", "parada nuclear",
    )) or (contains(tokens, "almaraz") and any(contains(tokens, term) for term in ("prórroga", "cierre")))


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


def macroeconomic_event(article, title, summary, feed):
    """Require a concrete national release in the headline of the selected feed."""
    if feed == "bde":
        if (title.startswith(" proyecciones macroeconomicas e informe trimestral de la economia espanola ")
                and re.search(r"\b(?:primer|segundo|tercer|cuarto) trimestre (?:de )?20\d{2}\b", title)):
            return "Proyecciones trimestrales de la economía española"
        if (title.startswith(" informe de estabilidad financiera ")
                and re.search(r"\b(?:primavera|otono) (?:de )?20\d{2}\b", title)):
            return "Informe semestral de estabilidad financiera"
    if feed != "ep":
        return None
    link = urlsplit(article.get("url", ""))
    if link.hostname != "www.europapress.es" or not link.path.startswith("/economia/macroeconomia-00338/"):
        return None
    if any(contains(title, word) for word in (
        "prevé", "prevén", "previsión", "podría", "podrían", "espera", "esperan", "pronostica",
    )):
        return None
    budget = "presupuestos generales del estado"
    if (contains(title, "congreso aprueba los " + budget)
            or contains(title, "gobierno prorroga los " + budget)
            or re.search(rf"\b{budget}(?: (?:de )?20\d{{2}})? (?:entran en vigor|publicados en el boe)\b", title)):
        return "Decisión sobre los Presupuestos Generales del Estado"
    if not any(contains(summary, name) for name in ("ine", "instituto nacional de estadística")):
        return None

    rate = re.search(r"\b\d+(?:[.,]\d+)?\s*%", article["title"])
    if (re.match(r" el ipc (?:se )?(?:modera|acelera|sube|baja|cae|repunta) ", title) and rate
            and summary.startswith(" el indice de precios de consumo ipc ")
            and any(contains(summary, word) for word in ("avanzados", "adelantados", "indicador adelantado"))
            and (contains(title, "cierra el año") or re.search(
                r"\b(?:cuatro|cinco|seis|siete|ocho|nueve|(?<!\d )[4-9]) decimas\b"
                r"|\b(?:un|dos|tres) puntos? porcentuales\b", title))):
        return "Avance del IPC con un movimiento relevante"

    national = any(contains(title + summary, subject) for subject in (
        "economía española", "pib español", "pib de españa", "en españa", "mercado laboral español",
    ))
    if not national or not contains(title + summary, "trimestre"):
        return None
    if (rate and re.match(r" (?:el pib|la economia espanola|espana) ", title)
            and any(contains(title + summary, measure) for measure in ("pib", "producto interior bruto", "contabilidad nacional trimestral"))
            and any(contains(title, verb) for verb in ("crece", "creció", "se estanca", "cae", "retrocede", "avanza"))):
        return "Publicación del PIB trimestral de España"
    if (re.match(r" (?:el paro|el empleo|la ocupacion|la tasa de paro|espana) ", title)
            and contains(summary, "encuesta de población activa")
            and (rate or re.search(r"\b\d{1,3}(?:\.\d{3})+\b", article["title"]))):
        return "Publicación de la EPA trimestral de España"
    return None


@lru_cache(maxsize=256)
def keyword_phrases(keyword, aliases):
    phrases = {normalized_phrase(word) for word in (keyword, *aliases)}
    return tuple(sorted(phrases - {""}, key=lambda phrase: (-len(phrase), phrase)))


def topic_matches(keywords, title, summary, aliases):
    """Count distinct phrases, giving priority to evidence in the headline."""
    headline, supporting = [], []
    seen = {}
    ordered = sorted(keywords, key=lambda keyword: len(normalized_phrase(keyword)), reverse=True)
    for text, matches in ((title, headline), (summary, supporting)):
        for keyword in ordered:
            if keyword in seen:
                continue
            phrases = keyword_phrases(keyword, tuple(aliases.get(keyword.casefold(), ())))
            phrase = next((phrase for phrase in phrases if phrase in text), None)
            if not phrase or any(phrase in match or match in phrase for match in seen.values()):
                continue
            matches.append(keyword)
            seen[keyword] = phrase
    match = min(24, 16 + 6 * (len(headline) - 1) + 2 * len(supporting)) if headline else min(12, 4 * len(supporting))
    return match, bool(headline), headline + supporting


def headline_event(title, summary, topic):
    direct = next((name for name, phrases in TITLE_EVENTS
                   if any(contains(title, phrase) for phrase in phrases)), None)
    if direct:
        return direct
    if topic == "apple" and any(contains(title, phrase) for phrase in ("ya es compatible", "now supports")):
        return "Compatibilidad confirmada"
    if topic == "insurance" and any(contains(title, word) for word in (
        "prima", "primas", "tarifa", "tarifas",
    )) and any(contains(title, word) for word in (
        "sube", "suben", "subirá", "subida", "baja", "bajan", "rebaja", "aumenta", "aumentan", "encarece",
    )) and not any(contains(title, word) for word in (
        "podría", "podrían", "estudia", "planea", "desmiente",
    )):
        return "Cambio de prima o tarifa"
    if topic == "insurance" and any(contains(title, term) for term in ("eiopa", "dgsfp")) and any(
        contains(summary, phrase) for phrase in ("ha publicado un informe", "publicó un informe",
                                                   "publicó la memoria", "publica su informe")
    ):
        return "Informe de supervisión"
    if topic == "bitcoin" and any(contains(title, term) for term in
                                  ("mejoras de seguridad", "vulnerabilidad", "fallo de seguridad")) and any(
        contains(title, phrase) for phrase in ("fecha límite", "actualizar sus dispositivos", "instalar el parche")
    ):
        return "Aviso de seguridad con acción o plazo"
    return None


def apple_app_review(title, summary):
    text = title + summary
    if any(contains(title, term) for term in (
        "chollo", "oferta", "ofertas", "descuento", "sorteo", "patrocinado", "sponsor", "sponsored",
        "black friday", "beta", "feliz año", "fondo de pantalla", "fondo navideño",
    )):
        return False
    return (any(contains(text, term) for term in ("iphone", "ios", "mac", "macos", "macbook"))
            and any(contains(text, term) for term in ("app", "apps", "aplicación", "aplicaciones"))
            and any(contains(title, term) for term in (*APP_USES, "mejores apps", "mejores aplicaciones",
                                                     "favorite indie apps", "best apps")))


def rank(article, source, config, learned, now):
    title = f" {' '.join(words(article['title']))} "
    summary = f" {' '.join(words(article['summary']))} "
    text = title + summary.lstrip()
    if source.get("apple_focus") and not any(contains(title, term) for term in APPLE_SUBJECTS):
        return None
    apple_release = source.get("apple_releases") and APPLE_STABLE_RELEASE.fullmatch(article["title"])
    if source.get("apple_releases") and not apple_release:
        return None
    app_review = source.get("apple_apps") and apple_app_review(title, summary)
    if source.get("apple_apps") and not app_review:
        return None
    synology_headline = "synology" in source["topics"] and any(contains(title, term) for term in SYNOLOGY_SUBJECTS)
    synology_guide = synology_headline and any(contains(title, term) for term in SYNOLOGY_GUIDANCE)
    if source.get("synology_focus") == "guide" and not synology_guide:
        return None
    focused_bitcoin = source.get("bitcoin_focus") and any(
        contains(title, term) for term in ("bitcoin", "btc", "lightning network")
    )
    if source.get("bitcoin_focus") and not focused_bitcoin:
        return None
    iaea_reason = iaea_impact(title) if source["id"] == "iaea" else None
    if source["id"] == "iaea" and not iaea_reason:
        return None
    macro_focus = source.get("macro_focus")
    macro_reason = macroeconomic_event(article, title, summary, macro_focus) if macro_focus else None
    if macro_focus and not macro_reason:
        return None
    hardware_coverage = source.get("hardware") and any(contains(title, term) for term in (
        "presenta", "lanzamiento", "análisis", "review", "comparativa", "a prueba",
        "batería", "autonomía", "rendimiento", "reparación", "seguridad",
        "actualización", "retirada", "precio oficial", "disponibilidad",
    ))
    if source.get("hardware") and not hardware_coverage:
        return None
    if title.startswith((" sponsor ", " sponsored ", " patrocinado ")) or any(
        contains(title, word) for word in ("contenido patrocinado", "sponsored content", "publirreportaje")
    ):
        return None
    flags = sum(contains(title, word) for word in (
        "patrocinado", "sponsored", "no vas a creer", "no te lo pierdas", "grand slam",
        "te hará rico", "rentabilidad garantizada", "beneficios garantizados",
    ))
    promotion = any(contains(title, word) for word in ("chollo", "ofertas en", "oferta del día", "cupón descuento",
                                                   "sortea", "sorteo", "patrocina", "patrocinar", "patrocinio"))
    rumor = any(contains(title, word) for word in (
        "rumor", "rumors", "rumores", "filtración", "filtraciones", "leak", "leaks", "rumour", "rumours",
    ))
    opinion = any(contains(title, word) for word in ("opinión", "editorial", "opinion"))
    trial_terms = learned[3].get("trial_terms", {})
    topic_scores = []
    for key in source["topics"]:
        topic = config["topics"][key]
        needs_custom_match = key == "synology" and source.get("synology_focus") == "product" and not synology_headline
        keywords = topic["keywords"]
        if needs_custom_match:
            keywords = [word for word in keywords if normalized_phrase(word) not in default_topic_terms(key)]
        if key == "nuclear" and not (iaea_reason or nuclear_milestone(title)):
            continue
        if key == "tax" and source.get("tax_filter") and not any(
                contains(title, word) for word in topic["legal_terms"]):
            continue
        if any(contains(text, word) for word in topic["excluded"]):
            continue
        aliases = dict(topic.get("aliases", {}))
        for keyword in keywords:
            canonical = " ".join(words(keyword))
            if canonical in CONCEPTS.get(key, {}):
                aliases[keyword.casefold()] = [*aliases.get(keyword.casefold(), ()), *CONCEPTS[key][canonical]]
        match, headline, hits = topic_matches(keywords, title, summary, aliases)
        if focused_bitcoin and key == "bitcoin" and not hits and contains(title, "btc"):
            match, headline, hits = 16, True, ["BTC"]
        trial = None
        if iaea_reason and key == "nuclear":
            match, headline = max(17, match), True
        elif macro_reason and key == "tax":
            match, headline = max(22, match), True
        elif app_review and key == "apple" and hits:
            match, headline = max(22, match), True
        elif not headline:
            trial = next((feature for feature in trial_terms.get(key, ()) if contains(title, feature)), None)
            if trial:
                match, headline, hits = 16, True, [trial]
        if headline or (hits and not needs_custom_match):
            topic_scores.append((match, headline, key, hits, trial))
    if not topic_scores:
        return None
    match, headline, topic, hits, trial = max(topic_scores, key=lambda choice: (choice[1], choice[4] is None, choice[0]))
    if topic == "bitcoin" and any(contains(title, word) for word in
                                  ("predicción", "predice", "pronóstico de precio", "objetivo de precio",
                                   "price prediction", "price forecast", "precio hoy", "price today")):
        return None

    topic_weights, keyword_weights, source_weights, state = learned
    keywords = learning_features(topic, article["title"])
    keys = [(topic, word) for word in keywords if (topic, word) not in state["ignored"]]
    signals = [keyword_weights[key] for key in keys]
    # Full positive affinity needs evidence from several separate articles.
    support = state["support"]
    positive = max((weight * min(1, max(1, len(support.get(key, ()))) / FULL_AFFINITY_SUPPORT)
                    for key, weight in zip(keys, signals) if weight > 0), default=0)
    negative = min([0, *signals])
    adjustment = 3 * tanh(topic_weights[topic] / 24) + 17 * tanh((positive + negative) / 18)
    recognized = set(CONCEPTS.get(topic, {})) | {normalized_phrase(hit).strip() for hit in hits}
    new_subtopic = next((feature for topic_key, feature in keys
                        if feature in recognized and (topic_key, feature) not in state["familiar"]), None)
    explore_source = (source["discover"] and source["id"] not in state["seen_sources"]
                      and state["familiar"].isdisjoint(keys))
    discover = negative >= -3 and bool((config["learning"] and (new_subtopic or trial)) or explore_source)
    official = source["official"]
    if topic == "apple" and not official:
        rumor = rumor or any(contains(title, phrase) for phrase in APPLE_SPECULATION)
    apple_guide = topic == "apple" and headline and any(contains(title, phrase) for phrase in APPLE_GUIDANCE)
    synology_guide = topic == "synology" and synology_guide
    if apple_release:
        event = "Versión estable publicada"
    elif app_review:
        event = "Aplicación con un uso práctico"
    elif source.get("synology_package"):
        event = "Notas oficiales del paquete para DS224+"
    else:
        event = macro_reason or headline_event(title, summary, topic)
    watching = event is not None and any(
        contains(title, entity) for entity in config["topics"][topic].get("watchlist", ())
    )
    impact_terms = IMPACT_TERMS + TOPIC_IMPACT[topic]
    if iaea_reason or event:
        impact = 30
    elif hardware_coverage or apple_guide or synology_guide or any(contains(title, word) for word in impact_terms):
        impact = 18
    else:
        impact = 9 if any(contains(summary, word) for word in impact_terms) else 0
    actionable = apple_guide or app_review or synology_guide or any(contains(text, word) for word in (
        "guía", "tutorial", "cómo", "how to", "requisitos", "deducciones",
        "paso a paso", "documentación", "compatible", "solución", "configuración"))
    actionable = actionable or (event is not None and any(contains(title, word) for word in (
        "trámites", "plazo", "fecha límite", "actualizar sus dispositivos", "instalar el parche",
    )))
    reliability = source["quality"] + max(-20, min(8, source_weights[source["id"]] / 2))
    if topic in {"tax", "insurance"} and not official:
        reliability -= 4
    age = max(0, now - article["published"])
    criteria = dict(affinity=clamp(64 + match + (config["topics"][topic]["priority"] - 50) * 0.45
                                  + adjustment + (4 if watching else 0)),
                    impact=clamp(60 + impact + (12 if official else 0)),
                    reliability=clamp(reliability),
                    utility=clamp(68 + (18 if actionable else 0) + (10 if article["full_text"] else 0)),
                    community=50,
                    freshness=100 * 0.5 ** (age / (3 * DAY)))
    score = sum(criteria[key] * weight for key, weight in config["weights"].items()) / 100
    score -= 15 * flags + 16 * rumor + 5 * opinion + 8 * promotion
    reason = iaea_reason or macro_reason or ("Coincide con " if headline else "El extracto menciona ") + ", ".join(hits[:3])
    if trial:
        reason = "Interés en prueba · " + trial
    if official:
        reason += " · Fuente oficial"
    if event and not (iaea_reason or macro_reason):
        reason += " · " + event
    elif impact and not (iaea_reason or macro_reason):
        reason += " · Contexto de impacto"
    if actionable:
        reason += " · Aplicación práctica"
    if adjustment > 2:
        strongest = max(keys, key=lambda key: keyword_weights[key], default=None)
        reason += " · Afinidad aprendida" + (": " + strongest[1] if strongest and keyword_weights[strongest] > 0 else "")
    elif adjustment < -2:
        reason += " · Menor afinidad aprendida"
    if discover and not trial:
        reason += (" · Subtema por descubrir · " + new_subtopic
                   if config["learning"] and new_subtopic else " · Fuente por descubrir")
    if watching:
        reason += " · En seguimiento"
    return dict(article, source=source["id"], topic=topic, score=round(clamp(score), 1),
                reason=reason, keywords=json.dumps(keywords),
                discover=discover,
                kind="Rumor" if rumor else "Opinión" if opinion else "Publicación")


@lru_cache(maxsize=2048)
def headline_terms(title):
    phrase = f" {' '.join(words(title))} ".replace(" en materia de ", " ")
    equivalents = HEADLINE_EQUIVALENTS
    if contains(phrase, "primas") or contains(phrase, "prima"):
        equivalents = HEADLINE_EQUIVALENTS | PREMIUM_EQUIVALENTS
    return frozenset(equivalents.get(word, word) for word in phrase.split() if word not in STOPWORDS)


@lru_cache(maxsize=2048)
def software_release(title):
    """Find named versions and recognize a direct announcement of a single version."""
    normalized = normalize(title)
    matches = list(SOFTWARE_VERSION.finditer(normalized))
    versions = frozenset(match.groups() for match in matches)
    if len(matches) != 1:
        return versions, False
    match, = matches
    announces = (APPLE_STABLE_RELEASE.fullmatch(title) or RELEASE_BEFORE.search(normalized[:match.start()])
                 or RELEASE_AFTER.match(normalized[match.end():]))
    tokens = normalized_phrase(title)
    return versions, bool(announces and not any(contains(tokens, word) for word in RELEASE_EXCLUSIONS))


def original_title(article):
    return (article["title_original"] if "title_original" in article.keys() else None) or article["title"]


def similar(left, right):
    left_software, left_release = software_release(original_title(left))
    right_software, right_release = software_release(original_title(right))
    if left_software and right_software:
        if left_software.isdisjoint(right_software):
            return False
        if left_release or right_release:
            return left_release and right_release and left_software == right_software
    left_words = headline_terms(left["title"])
    right_words = headline_terms(right["title"])
    common = len(left_words & right_words)
    same_words = bool(left_words) and left_words == right_words
    near_match = common >= 5 and (
        common / len(left_words | right_words) >= 0.72
        or (common / min(len(left_words), len(right_words)) >= 0.9
            and common / max(len(left_words), len(right_words)) >= 0.65)
    )
    if not (same_words or near_match):
        return False
    version = r"\b[vV]?(\d+(?:\.\d+)+)\b"
    left_versions = set(re.findall(version, left["title"]))
    right_versions = set(re.findall(version, right["title"]))
    if left_versions and right_versions and left_versions.isdisjoint(right_versions):
        return False
    left_numbers = set(re.findall(r"\b\d+(?:[.,]\d+)*\b", left["title"]))
    right_numbers = set(re.findall(r"\b\d+(?:[.,]\d+)*\b", right["title"]))
    return not left_numbers or not right_numbers or bool(left_numbers & right_numbers)


def unique_headlines(candidates, previous=()):
    seen = list(previous)
    unique = []
    for article in candidates:
        if not any(similar(article, other) for other in seen):
            unique.append(article)
            seen.append(article)
    return unique


def publisher_group(source_id):
    source = SOURCES.get(source_id)
    if not source:
        return source_id
    if source.get("publisher_group"):
        return source["publisher_group"]
    url = urlsplit(source["url"])
    if url.hostname == "github.com":
        return "github.com/" + url.path.strip("/").split("/", 1)[0].casefold()
    return (source.get("publisher_host") or url.hostname or source_id).removeprefix("www.")


def select(candidates, limit, percentage, *, published=()):
    """Reserve discovery slots and favor diversity across topics and publishers."""
    candidates = [dict(article) for article in candidates]
    available = Counter(article["topic"] for article in candidates)
    topic_limits = {"nuclear": 1}
    by_topic = Counter(article["topic"] for article in published)
    by_publisher = Counter(publisher_group(article["source"]) for article in published)
    size = min(limit, sum(max(0, min(topic_limits.get(topic, 3) - by_topic[topic], count))
                          for topic, count in available.items()))
    target = ((size + len(published)) * percentage + 50) // 100 - sum(article["discovery"] for article in published)
    target = max(0, min(size, target))
    chosen = {}
    title_words = {article["id"]: headline_terms(article.get("title", "")) for article in candidates}
    selected_words = [headline_terms(article["title"]) for article in published]
    publishers = {source: publisher_group(source) for source in {article["source"] for article in candidates}}

    def marginal_value(article):
        tokens = title_words[article["id"]]
        overlap = max((len(tokens & other) / max(1, len(tokens | other))
                       for other in selected_words), default=0)
        return (article.get("score", 0) - 3 * by_topic[article["topic"]]
                - 2.5 * by_publisher[publishers[article["source"]]] - 6 * overlap)

    def pick(pool, goal, discovery, diversify=True):
        while len(chosen) < goal:
            eligible = (article for article in pool
                        if article["id"] not in chosen
                        and by_topic[article["topic"]] < topic_limits.get(article["topic"], 3)
                        and (not diversify or by_publisher[publishers[article["source"]]] < 2))
            article = max(eligible, key=marginal_value, default=None)
            if article is None:
                break
            chosen[article["id"]] = discovery
            selected_words.append(title_words[article["id"]])
            by_topic[article["topic"]] += 1
            by_publisher[publishers[article["source"]]] += 1

    exploratory = [article for article in candidates if article["discover"]]
    pick(exploratory, target, True)
    pick(exploratory, target, True, diversify=False)
    pick(candidates, size, False)
    pick(candidates, size, False, diversify=False)
    return [(article["id"], chosen[article["id"]]) for article in candidates if article["id"] in chosen]


def edition_candidates(db, timestamp, config, minimum_score=None):
    minimum_score = config["threshold"] if minimum_score is None else minimum_score
    recent = db.execute("""
        SELECT a.id, a.url, a.source, a.topic, a.published, a.title, a.title_original, a.full_text,
               a.keywords, a.score, a.reason, a.discover, a.kind, a.read_at, a.reaction,
               origin.summary AS summary_original, previous.article IS NOT NULL AS already_published,
               state.blocked
        FROM article a
        LEFT JOIN article_origin origin ON origin.article=a.id
        LEFT JOIN edition_article previous ON previous.article=a.id
        LEFT JOIN source_state state ON state.source=a.source
        WHERE a.published BETWEEN ? AND ?
    """, (timestamp - config["max_age_days"] * DAY, timestamp)).fetchall()
    prior = [row for row in recent if row["already_published"] or row["read_at"] is not None]
    learned = ranking_preferences(db, timestamp, config)
    ranked = []
    for row in recent:
        if row["already_published"] or row["read_at"] is not None or row["blocked"]:
            continue
        source = SOURCES.get(row["source"])
        if source and not source_enabled(source, config):
            continue
        article = dict(row)
        if source and row["summary_original"] is not None:
            original = dict(article, title=row["title_original"], summary=row["summary_original"])
            updated = rank(original, source, config, learned, timestamp)
            if not updated:
                continue
            article.update({key: updated[key] for key in ("topic", "keywords", "score", "reason", "discover", "kind")})
        elif row["topic"] == "nuclear":
            title = normalized_phrase(row["title_original"])
            relevant = iaea_impact(title) if row["source"] == "iaea" else nuclear_milestone(title)
            if not relevant:
                continue
        if article["score"] >= minimum_score:
            ranked.append(article)

    def order(article):
        return -article["score"], -article["published"], article["id"]

    def representative_order(article):
        score, published, identifier = order(article)
        preferred = (article["score"] >= config["threshold"]
                     and SOURCES.get(article["source"], {}).get("language") == "es")
        return score - SPANISH_MARGIN * preferred, not preferred, published, identifier

    representatives = unique_headlines(sorted(ranked, key=representative_order), prior)
    # Keep the actual scores for ordering the chosen versions.
    return sorted(representatives, key=order)


def save_edition(db, timestamp, config):
    day = date_of_edition(timestamp)
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    published = db.execute("""
        SELECT e.position, e.discovery, a.topic, a.source, a.title, i.article IS NOT NULL AS is_interest
        FROM edition_article e JOIN article a ON a.id=e.article
        LEFT JOIN edition_interest i ON i.article=e.article
        WHERE e.day=?
    """, (day,)).fetchall()
    local = datetime.fromtimestamp(timestamp, ZoneInfo(PROFILE["timezone"]))
    if published and day != local.date().isoformat():
        return
    threshold = config["threshold"]
    floor = min(threshold, config["interest_floor"])
    main = [row for row in published if not row["is_interest"]]
    interest = [row for row in published if row["is_interest"]]
    main_slots = max(0, config["target_max"] - len(main))
    interest_slots = max(0, config["interest_max"] - len(interest)) if floor < threshold else 0
    if not (main_slots or interest_slots):
        return
    candidates = edition_candidates(db, timestamp, config, minimum_score=floor if interest_slots else threshold)
    main_pool, interest_pool = [], []
    macro_available = not any(SOURCES.get(row["source"], {}).get("macro_focus") for row in published)
    for article in candidates:
        above_threshold = article["score"] >= threshold
        if SOURCES.get(article["source"], {}).get("macro_focus"):
            if not (macro_available and above_threshold):
                continue
            macro_available = False
        (main_pool if above_threshold else interest_pool).append(article)
    featured = select(main_pool, main_slots, config["discovery_percent"], published=main)
    supplementary = select(interest_pool, interest_slots, config["discovery_percent"], published=interest)
    chosen = featured + supplementary
    if not chosen:
        return
    by_id = {article["id"]: article for article in candidates}
    db.executemany("""
        UPDATE article SET topic=:topic, keywords=:keywords, score=:score, reason=:reason,
                           discover=:discover, kind=:kind WHERE id=:id
    """, (by_id[article_id] for article_id, _ in chosen))
    db.execute("INSERT OR IGNORE INTO editions VALUES (?, ?)", (day, timestamp))
    start = max((article["position"] for article in published), default=-1) + 1
    db.executemany("INSERT INTO edition_article VALUES (?, ?, ?, ?)",
                   [(day, article_id, position, discovery)
                    for position, (article_id, discovery) in enumerate(chosen, start)])
    db.executemany("INSERT INTO edition_interest VALUES (?)", ((article_id,) for article_id, _ in supplementary))


def local_translate(articles):
    model = Path(os.environ.get("RADAR_MODEL_DIR", ROOT / "data/model"))
    if not (model / "model/model.bin").is_file():
        raise FileNotFoundError("Modelo local inglés → castellano no instalado")
    env = os.environ.copy()
    extra_libs = Path("/opt/translator/python")
    if extra_libs.is_dir():
        env["PYTHONPATH"] = str(extra_libs)
    env.update(OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
    items = [(article["title"], article["summary"], article["body"][:TRANSLATED_BODY_LIMIT])
             for article in articles]
    try:
        result = subprocess.run([sys.executable, str(ROOT / "translate_local.py"), str(model)],
                                input=json.dumps(items).encode(), capture_output=True,
                                timeout=150, env=env, check=True)
        output = result.stdout
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as error:
        output = (error.stdout or b"").rpartition(b"\n")[0]
        if not output:
            raise
        logging.warning("Traducción local interrumpida (%s)", type(error).__name__)
    translations = [json.loads(line) for line in output.splitlines()]
    if len(translations) > len(articles) or any(
        not isinstance(item, list) or len(item) != 3 or not all(isinstance(text, str) for text in item)
        for item in translations
    ):
        raise ValueError("Respuesta del traductor local no válida")
    return translations


def ingest(store, now):
    with store.connect() as db:
        config = settings(db)
        learned = ranking_preferences(db, now, config)
        blocked = {row[0] for row in db.execute("SELECT source FROM source_state WHERE blocked")}
        known = {row["url"]: row for row in db.execute("""
            SELECT url, title_original, title, summary, body, translated FROM article WHERE published >= ?
        """, (now - config["max_age_days"] * DAY,))}
    sources = [source for source in SOURCES.values() if source["id"] not in blocked and source_enabled(source, config)]
    notices = {source["id"]: [] for source in sources if source["id"] in ADVISORY_SOURCES}
    for notice in config.get("security_alerts", ()):
        if notice["source"] in notices and 0 <= now - notice["published"] <= ADVISORY_MAX_AGE:
            notices[notice["source"]].append(notice)
    new = {}
    status = []
    funnel = Counter()
    for source, entries, error in fetch_all(sources):
        status.append((source["id"], now, len(entries) if not error else None, error))
        if source["id"] in notices and not error:
            notices[source["id"]] = security_notices(source["id"], entries, now)
        for article in entries:
            funnel["leidas"] += 1
            if not now - config["max_age_days"] * DAY <= article["published"] <= now:
                funnel["antiguas"] += 1
                continue
            if source["language"] == "en" and len(article["body"]) > TRANSLATED_BODY_LIMIT:
                article = dict(article, full_text=False)
            ranked = rank(article, source, config, learned, now)
            if not ranked:
                funnel["sin_tema"] += 1
            elif ranked["score"] >= config["threshold"]:
                funnel["destacadas"] += 1
            elif ranked["score"] >= config["interest_floor"]:
                funnel["interes"] += 1
            else:
                funnel["bajo_minimo"] += 1
            if ranked and (article["url"] not in new or ranked["score"] > new[article["url"]]["score"]):
                new[article["url"]] = ranked

    market_scan = int(time.time())
    try:
        market_alerts = scan_market(market_scan)
    except Exception:
        logging.exception("No se pudieron comprobar los movimientos de mercado")
        market_alerts = None
    translated = {}
    threshold = config["threshold"]
    translation_floor = threshold - 6
    if config["interest_max"]:
        translation_floor = min(translation_floor, config["interest_floor"])
    spanish = [article for article in new.values() if SOURCES[article["source"]]["language"] == "es"
               and article["score"] >= threshold]
    untranslated = sorted((dict(article, id=url) for url, article in new.items()
                           if SOURCES[article["source"]]["language"] == "en" and url not in known
                           and article["score"] >= translation_floor),
                          key=lambda article: (article["score"], article["published"]), reverse=True)
    untranslated = [article for article in untranslated if not any(
        local["score"] + SPANISH_MARGIN >= article["score"] and similar(local, article) for local in spanish
    )]
    unique = unique_headlines(untranslated)
    featured = [article for article in unique if article["score"] >= threshold]
    supplementary = [article for article in unique if article["score"] < threshold]
    selected = select(featured, 12, config["discovery_percent"])
    selected += select(supplementary, 12 - len(selected), config["discovery_percent"])
    pending = [new[url] for url, _ in selected]
    translator_error = None
    if pending:
        try:
            results = local_translate(pending)
            translated = {article["url"]: text for article, text in zip(pending, results)}
            if len(translated) < len(pending):
                translator_error = f"Traducción local parcial ({len(translated)} de {len(pending)})"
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
            original, original_summary = article["title"], article["summary"]
            if foreign:
                cached = known.get(url)
                text = translated.get(url)
                if text is None and cached and cached["translated"] and cached["title_original"] == original:
                    text = cached["title"], cached["summary"], cached["body"]
                if text is None:
                    continue
                article["title"], article["summary"], article["body"] = text
            record = db.execute("""
                INSERT INTO article(url, source, topic, published, title, summary, body, full_text,
                                    translated, title_original, keywords, score, reason, discover, kind)
                VALUES (:url, :source, :topic, :published, :title, :summary, :body, :full_text,
                        :translated, :title_original, :keywords, :score, :reason, :discover, :kind)
                ON CONFLICT(url) DO UPDATE SET score=excluded.score, reason=excluded.reason, discover=excluded.discover
                WHERE article.source=excluded.source AND article.title_original=excluded.title_original
                  AND NOT EXISTS (SELECT 1 FROM edition_article WHERE edition_article.article=article.id)
                RETURNING id
            """, dict(article, translated=foreign, title_original=original)).fetchone()
            if record:
                db.execute("""
                    INSERT INTO article_origin(article, summary) VALUES (?, ?)
                    ON CONFLICT(article) DO UPDATE SET summary=excluded.summary
                    WHERE article_origin.summary <> excluded.summary
                """, (record["id"], original_summary))
        updates = {"last_scan": now, "translator_error": translator_error, "funnel": funnel,
                   "security_alerts": [notice for recent in notices.values() for notice in recent]}
        if market_alerts is not None:
            updates.update(market_alerts=market_alerts, market_scan=market_scan)
        db.executemany("INSERT OR REPLACE INTO settings VALUES (?, ?)",
                       [(key, json.dumps(value)) for key, value in updates.items()])


def cleanup(db, config, now):
    if not config["cleanup"]:
        return
    day = date_of_edition(now)
    db.execute("""
        DELETE FROM article WHERE NOT saved AND published < ?
        AND NOT EXISTS (SELECT 1 FROM edition_article e WHERE e.article=article.id AND e.day=?)
    """, (now - config["retention_days"] * DAY, day))
    while True:
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        free = db.execute("PRAGMA freelist_count").fetchone()[0]
        size = db.execute("PRAGMA page_size").fetchone()[0]
        if (pages - free) * size <= config["storage_mb"] * 1_000_000:
            break
        removed = db.execute("""
            DELETE FROM article WHERE id IN (
                SELECT a.id FROM article a WHERE NOT a.saved
                AND NOT EXISTS (SELECT 1 FROM edition_article e WHERE e.article=a.id AND e.day=?)
                ORDER BY a.published, a.id LIMIT 100
            )
        """, (day,)).rowcount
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
    if action == "unreact":
        db.execute("UPDATE article SET reaction=NULL WHERE id=?", (article["id"],))
        db.execute("DELETE FROM learning WHERE article=? AND action IN ('more','less','quality')", (article["id"],))
        return
    if action in {"more", "less", "quality"}:
        db.execute("UPDATE article SET reaction=? WHERE id=?", (action, article["id"]))
        db.execute("DELETE FROM learning WHERE article=? AND action IN ('more','less','quality') AND action!=?",
                   (article["id"], action))
    if learning_on:
        db.execute("INSERT OR IGNORE INTO learning VALUES (?, ?, ?, ?, ?, ?)",
                   (article["id"], action, article["topic"], article["source"],
                    json.dumps(learning_features(article["topic"], article["title_original"] or article["title"])), now))


def scheduler(store, wakeup, stop, scans_enabled=True):
    last_edition_day = None
    next_edition_check = 0
    retry_scan_after = 0
    scan_requested = False
    while not stop.is_set():
        if wakeup.is_set():
            wakeup.clear()
            scan_requested = True
        try:
            now = int(time.time())
            with store.connect() as db:
                config = settings(db)
            last_scan = config.get("last_scan", 0)
            scanned = False
            scan_due = now - last_scan >= config["scan_hours"] * 3600
            if scans_enabled and (scan_due or scan_requested) and time.monotonic() >= retry_scan_after:
                try:
                    ingest(store, now)
                except Exception:
                    retry_scan_after = time.monotonic() + SCAN_RETRY_SECONDS
                    scan_requested = True
                    logging.exception("Fallo en el escaneo de fuentes")
                else:
                    scanned = True
                    scan_requested = False
            now = int(time.time())
            edition_day = date_of_edition(now)
            if scanned or edition_day != last_edition_day or time.monotonic() >= next_edition_check:
                with store.connect() as db:
                    config = settings(db)
                    save_edition(db, now, config)
                    if scanned:
                        cleanup(db, config, now)
                last_edition_day = edition_day
                next_edition_check = time.monotonic() + 300
        except Exception:
            logging.exception("Fallo en el ciclo de SuperRadar")
        wakeup.wait(20)
