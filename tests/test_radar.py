import os
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request
from zoneinfo import ZoneInfo

from defusedxml.common import DefusedXmlException

from app import create_app
from engine import (SOURCES, Store, cleanup, date_of_edition, feedback, preferences, rank,
                    save_edition, select, settings)
from feeds import PublisherRedirects, canonical_url, plain_text, read_entries
from market import recent_change, scan_market


def article(db, url, title, now, score=92, discovery=False, saved=False):
    return db.execute("""
        INSERT INTO article(url,source,topic,published,title,summary,body,full_text,translated,
                            title_original,keywords,score,reason,discover,kind,saved)
        VALUES (?, 'apple-news', 'apple', ?, ?, 'Extracto', 'Texto', 1, 0, ?,
                '["macos"]', ?, 'Afinidad', ?, 'Publicación', ?)
    """, (url, now, title, title, score, discovery, saved)).lastrowid


class EditorialTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / "radar.db")
        self.now = int(time.time())

    def test_scoring_and_learning(self):
        source = SOURCES["apple-news"]
        candidate = dict(published=self.now, title="Apple presenta las nuevas funciones de macOS e iOS",
                         summary="Guía de productividad, configuración y atajos de iPhone.", full_text=True)
        with self.store.connect() as db:
            initial = rank(candidate, source, settings(db), preferences(db, self.now), self.now)
            article_id = article(db, "https://example.com/story", candidate["title"], self.now)
            entry = db.execute("SELECT * FROM article WHERE id=?", (article_id,)).fetchone()
            for action in ("read", "more", "more", "saved"):
                feedback(db, entry, action, self.now, True)
            weights = preferences(db, self.now)
            self.assertEqual((weights[0]["apple"], weights[1]["macos"], weights[2]["apple-news"]), (13, 13, 13))
            self.assertGreater(rank(candidate, source, settings(db), weights, self.now)["score"], initial["score"])
            feedback(db, entry, "quality", self.now, True)
            weights = preferences(db, self.now)
            self.assertEqual((weights[0]["apple"], weights[2]["apple-news"]), (5, -7))
            feedback(db, entry, "unsave", self.now, True)
            self.assertEqual(preferences(db, self.now)[0]["apple"], 1)

    def test_bitcoin_price_predictions_excluded(self):
        candidate = dict(published=self.now, title="Predicción del precio de Bitcoin",
                         summary="Predice el precio de Bitcoin y la adopción institucional.", full_text=True)
        with self.store.connect() as db:
            self.assertIsNone(rank(candidate, SOURCES["xataka-btc"], settings(db),
                                   preferences(db, self.now), self.now))

    def test_bitcoin_feeds_require_bitcoin_in_the_headline(self):
        source = SOURCES["cointelegraph-es"]
        candidate = dict(published=self.now, summary="También se menciona bitcoin.", full_text=True)
        with self.store.connect() as db:
            config, learned = settings(db), preferences(db, self.now)
            for title in ("Las novedades de Solana", "Pronóstico de precio de Bitcoin durante esta semana"):
                with self.subTest(title=title):
                    self.assertIsNone(rank(dict(candidate, title=title), source, config, learned, self.now))
            adoption = dict(candidate, title="Nuevas medidas de seguridad de Bitcoin")
            self.assertIsNotNone(rank(adoption, source, config, learned, self.now))

    def test_market_alerts_include_both_directions_at_threshold(self):
        quotes = {"BTC": (5, "Últimas 24 h", self.now, "CoinGecko"),
                  "AVGO": (-7, "Frente al cierre anterior", "11/12/2026", "Nasdaq"),
                  "NVDA": (4.99, "Frente al cierre anterior", "11/12/2026", "Nasdaq")}
        with patch("market.recent_change", side_effect=lambda symbol, now: quotes.get(symbol)):
            self.assertEqual([(a["symbol"], a["change"]) for a in scan_market(self.now)],
                             [("AVGO", -7), ("BTC", 5)])
        old = {"bitcoin": {"last_updated_at": self.now - 7 * 3600, "usd_24h_change": 9}}
        with patch("market.quote_json", return_value=old):
            self.assertIsNone(recent_change("BTC", self.now))

    def test_nuclear_filters_routine_missions_and_limits_milestones(self):
        source = SOURCES["iaea"]
        candidate = dict(published=self.now, summary="Nuclear power and operational safety.", full_text=True)
        with self.store.connect() as db:
            config, learned = settings(db), preferences(db, self.now)
            routine = dict(candidate, title="IAEA mission reviews operational safety at a nuclear power plant")
            milestone = dict(candidate, title="First reactor reaches first criticality")
            self.assertIsNone(rank(routine, source, config, learned, self.now))
            self.assertIsNotNone(rank(milestone, source, config, learned, self.now))
            for title in (
                "IAEA SMR School in the Republic of Korea Highlights Pathways to Deployment",
                "IAEA Concludes Long Term Operation Safety Review at Japan’s Mihama Nuclear Power Plant",
                "Update 379 – IAEA Director General Statement on Situation in Ukraine",
            ):
                with self.subTest(title=title):
                    self.assertIsNone(rank(dict(candidate, title=title), source, config, learned, self.now))
            guide = dict(candidate, title="IAEA and OECD/NEA Release New Guide for Rating and Communicating Nuclear and Radiological Events")
            self.assertIn("Nueva guía internacional", rank(guide, source, config, learned, self.now)["reason"])
        shortlist = [dict(id=i, topic="nuclear", source="iaea", discover=False) for i in range(3)]
        self.assertEqual(select(shortlist, 10, 20), [(0, False)])

    def test_edition_filters_deduplicates_and_reserves_slots(self):
        with self.store.connect() as db:
            lead = article(db, "https://example.com/original", "Las nuevas funciones de seguridad para macOS",
                           self.now, score=98)
            revised = article(db, "https://example.net/repeated", "Nuevas funciones de seguridad para macOS",
                              self.now, score=97)
            old = article(db, "https://example.com/old", "Privacidad en tus dispositivos", self.now - 8*86400)
            low = article(db, "https://example.com/low", "Revisión semanal", self.now, score=79)
            for number in range(13):
                entry = article(db, f"https://example.com/{number}", f"Actualización editorial {number}",
                                self.now, discovery=number >= 9)
                db.execute("UPDATE article SET topic=? WHERE id=?",
                           (("ai", "bitcoin", "tax", "insurance", "nuclear")[number % 5], entry))
            save_edition(db, self.now, settings(db))
            rows = db.execute("SELECT article, discovery FROM edition_article").fetchall()
            ids = {row["article"] for row in rows}
            self.assertIn(lead, ids)
            self.assertFalse(ids.intersection({revised, old, low}))
            self.assertEqual((len(rows), sum(row["discovery"] for row in rows)), (10, 2))
            save_edition(db, self.now, settings(db))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM edition_article").fetchone()[0], 10)

    def test_short_edition_and_local_day(self):
        candidates = [dict(id=i, discover=i in (2, 3), topic=("ai", "apple")[i % 2],
                           source="google-ai") for i in range(4)]
        self.assertEqual(sum(flag for _, flag in select(candidates, 10, 20)), 1)
        madrid = ZoneInfo("Europe/Madrid")
        before = datetime(2026, 3, 29, 5, 59, tzinfo=madrid).timestamp()
        after = datetime(2026, 3, 29, 6, 0, tzinfo=madrid).timestamp()
        self.assertEqual(date_of_edition(before), "2026-03-28")
        self.assertEqual(date_of_edition(after), "2026-03-29")

    def test_cleanup_protects_library_and_signal_identity(self):
        with self.store.connect() as db:
            past = self.now - 100 * 86400
            old = article(db, "https://example.com/old", "Eliminar", past)
            saved = article(db, "https://example.com/saved", "Conservar", past, saved=True)
            cleanup(db, settings(db), self.now)
            self.assertEqual([row[0] for row in db.execute("SELECT id FROM article")], [saved])
            new = article(db, "https://example.com/new", "Nuevo", self.now)
            self.assertGreater(new, old)


class DefensiveChecks(unittest.TestCase):
    def test_syndicated_feed_keeps_only_configured_publisher(self):
        payload = b"""<rss><channel>
          <item><title>Nvidia presenta nuevos chips - El Economista</title>
            <link>https://news.google.com/rss/articles/chips</link>
            <pubDate>Sat, 12 Dec 2026 10:00:00 GMT</pubDate>
            <description>Nvidia presenta nuevos chips El Economista</description>
            <source url="https://www.eleconomista.es">El Economista</source>
          </item>
          <item><title>Nvidia presenta nuevos chips - Otra Fuente</title>
            <link>https://news.google.com/rss/articles/other</link>
            <pubDate>Sat, 12 Dec 2026 10:00:00 GMT</pubDate>
            <source url="https://otra-fuente.example">Otra Fuente</source>
          </item>
        </channel></rss>"""
        source = SOURCES["eleconomista"]
        rows = read_entries(payload, source["url"], source["publisher_host"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "Nvidia presenta nuevos chips")
        self.assertEqual(rows[0]["body"], "")

    def test_direct_access_keeps_csrf(self):
        with tempfile.TemporaryDirectory() as location, patch.dict(os.environ, {"RADAR_AUTH_ENABLED": "0"}):
            app = create_app(location)
            client = app.test_client()
            with app.extensions["radar_store"].connect() as db:
                entry = article(db, "https://example.com/direct", "Acceso directo", int(time.time()))
            self.assertEqual(client.post(f"/leer/{entry}/saved").status_code, 403)
            edition = client.get("/")
            self.assertEqual(edition.status_code, 200)
            self.assertIn(b"Biblioteca", edition.data)
            self.assertNotIn(b"Cerrar sesi", edition.data)
            with client.session_transaction() as browser:
                csrf = browser["csrf"]
            self.assertEqual(client.post(f"/leer/{entry}/saved", data={"csrf":csrf}).status_code, 303)
            self.assertIn(b"Acceso directo", client.get("/biblioteca").data)
            self.assertFalse((Path(location) / "access.txt").exists())

    def test_today_hides_read_articles_and_preserves_history_and_library(self):
        with tempfile.TemporaryDirectory() as location, patch.dict(os.environ, {"RADAR_AUTH_ENABLED": "0"}):
            app = create_app(location)
            client = app.test_client()
            now = int(time.time())
            previous = now - 86400
            with app.extensions["radar_store"].connect() as db:
                archived = article(db, "https://example.com/archive", "Edición anterior", previous)
                save_edition(db, previous, settings(db))
                db.execute("UPDATE article SET read_at=? WHERE id=?", (previous, archived))
                entry = article(db, "https://example.com/saved", "Lectura guardada", now, saved=True)
                pending = article(db, "https://example.com/pending", "Publicación pendiente", now)
                save_edition(db, now, settings(db))

            self.assertIn("Lectura guardada", client.get("/").get_data(as_text=True))
            reader = client.get(f"/leer/{entry}").get_data(as_text=True)
            self.assertIn("Marcar como leído y volver", reader)
            with client.session_transaction() as browser:
                csrf = browser["csrf"]

            finished = client.post(f"/leer/{entry}/read", data={"csrf": csrf, "volver": "edicion"},
                                   follow_redirects=True).get_data(as_text=True)
            self.assertNotIn("Lectura guardada", finished)
            self.assertIn("Publicación pendiente", finished)
            self.assertIn("Incluir leídas", finished)
            for url in ("/?leidas=1", "/biblioteca", "/historial"):
                with self.subTest(url=url):
                    self.assertIn("Lectura guardada", client.get(url).get_data(as_text=True))
            archive = client.get(f"/?dia={date_of_edition(previous)}").get_data(as_text=True)
            self.assertIn("Edición anterior", archive)

            client.post(f"/leer/{pending}/read", data={"csrf": csrf})
            self.assertIn("Estás al día", client.get("/").get_data(as_text=True))

    def test_youtube_atom_description(self):
        payload = b'''<feed xmlns="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/">
          <entry><title>OpenAI</title><published>2026-12-13T10:00:00Z</published>
          <link rel="alternate" href="https://www.youtube.com/watch?v=example"/>
          <media:group><media:description>Descripcion del video</media:description></media:group>
          </entry></feed>'''
        result = read_entries(payload, SOURCES["youtube-openai"]["url"])
        self.assertEqual(result[0]["summary"], "Descripcion del video")
        self.assertFalse(result[0]["full_text"])

    def test_feed_validation_and_text_only(self):
        self.assertEqual(canonical_url("https://example.com/nota?utm_source=feed&id=8#inicio", ""),
                         "https://example.com/nota?id=8")
        self.assertIsNone(canonical_url("http://example.com/", ""))
        self.assertEqual(plain_text("<p>Útil</p><script>ignorado</script><p>Detalle</p>"), "Útil\n\nDetalle")
        with self.assertRaises(DefusedXmlException):
            read_entries(b'<!DOCTYPE rss [<!ENTITY text "test">]><rss>&text;</rss>', "https://example.com")
        with self.assertRaises(ValueError):
            PublisherRedirects("example.com").redirect_request(Request("https://example.com"),
                                                                None, 302, "", {}, "https://elsewhere.test/")

    def test_login_csrf_validation_and_safe_rendering(self):
        with tempfile.TemporaryDirectory() as location, patch.dict(os.environ, {"RADAR_PASSWORD": "test-auth"}):
            app = create_app(location)
            app.testing = True
            client = app.test_client()
            self.assertEqual(client.get("/healthz").status_code, 200)
            self.assertTrue(client.get("/biblioteca").location.endswith("/acceso"))
            client.get("/acceso")
            self.assertEqual(client.post("/acceso", data={"username":"radar","password":"test-auth"}).status_code, 403)
            with client.session_transaction() as browser:
                csrf = browser["csrf"]
            self.assertEqual(client.post("/acceso", data={"username":"radar","password":"wrong","csrf":csrf}).status_code, 401)
            self.assertEqual(client.post("/acceso", data={"username":"radar","password":"test-auth","csrf":csrf}).status_code, 302)
            with client.session_transaction() as browser:
                csrf = browser["csrf"]
            with app.extensions["radar_store"].connect() as db:
                now = int(time.time())
                entry = article(db, "https://example.com/story", "<strong>Texto de la fuente</strong>", now)
                save_edition(db, now, settings(db))
            self.assertIn(b"Me interesa", client.get("/").data)
            response = client.post(f"/leer/{entry}/more", data={"csrf":csrf, "edicion":date_of_edition(now)})
            self.assertEqual(response.status_code, 303)
            self.assertTrue(response.location.endswith(f"#valoracion-{entry}"))
            self.assertIn(b'aria-pressed="true"', client.get(response.location).data)
            reader = client.get(f"/leer/{entry}")
            self.assertIn(b"&lt;strong&gt;", reader.data)
            self.assertIn("frame-ancestors 'none'", reader.headers["Content-Security-Policy"])
            self.assertEqual(client.post(f"/leer/{entry}/saved").status_code, 403)
            self.assertEqual(client.post(f"/leer/{entry}/saved", data={"csrf":csrf}).status_code, 303)
            self.assertIn(b"Texto de la fuente", client.get("/biblioteca").data)
            self.assertEqual(client.post("/ajustes/tema", data={"csrf":csrf, "topic":"apple", "priority":101}).status_code, 400)
            self.assertEqual(client.post("/salir", data={"csrf":csrf}).status_code, 302)
            self.assertTrue(client.get(f"/leer/{entry}").location.endswith("/acceso"))
