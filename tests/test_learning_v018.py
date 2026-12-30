"""Regression tests for the adaptive learner, using only temporary SQLite data."""
import json
import tempfile
import time
import unittest
from pathlib import Path

from app import create_app
from engine import (DAY, SOURCES, Store, feedback, learning_features, learning_metrics,
                    learning_suggestions, learning_timeline, preferences, rank, select, settings)


class LearningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / "radar.db")
        self.now = int(time.time())

    def signal(self, db, title, action, topic="synology", source="test-synology", age=0):
        identifier = db.execute("""
            INSERT INTO article(url,source,topic,published,title,summary,body,full_text,translated,
                                title_original,keywords,score,reason,discover,kind)
            VALUES (?, ?, ?, ?, ?, '', '', 1, 0, ?, '[]', 90, '', 0, 'Publicación')
        """, (f"https://example.test/{db.execute('SELECT COUNT(*) FROM article').fetchone()[0]}",
              source, topic, self.now, title, title)).lastrowid
        entry = db.execute("SELECT * FROM article WHERE id=?", (identifier,)).fetchone()
        feedback(db, entry, action, self.now - age, True)
        return entry

    def candidate(self, db, title):
        source = dict(id="test-synology", topics=["synology"], official=True, quality=95,
                      discover=False, language="es")
        return rank(dict(title=title, summary="", full_text=True, published=self.now), source,
                    settings(db), preferences(db, self.now), self.now)

    def test_subtopics_and_language_equivalence(self):
        self.assertIn("container manager", learning_features("synology", "Synology Docker"))
        self.assertIn("container manager", learning_features("synology", "Synology contenedores"))
        with self.store.connect() as db:
            baseline_docker = self.candidate(db, "Synology Container Manager recibe nueva version")["score"]
            baseline_photos = self.candidate(db, "Synology Photos nueva version")["score"]
            self.signal(db, "Synology Docker", "more")
            self.assertGreater(self.candidate(db, "Synology Container Manager recibe nueva version")["score"], baseline_docker)
            self.assertLessEqual(self.candidate(db, "Synology Photos nueva version")["score"] - baseline_photos, 1)
            self.assertTrue(self.candidate(db, "Synology Photos nueva version")["discover"])

    def test_read_does_not_exhaust_discovery(self):
        with self.store.connect() as db:
            self.signal(db, "Synology Photos", "read")
            self.assertTrue(self.candidate(db, "Synology DSM actualizacion")["discover"])
            self.assertEqual(preferences(db, self.now)[2]["test-synology"], 0)
            self.assertFalse(preferences(db, self.now)[3]["seen_sources"])
            self.signal(db, "Synology DSM", "more")
            self.assertTrue(self.candidate(db, "Synology Calendar nueva version")["discover"])

    def test_feedback_retracts_and_decays_and_quality_separate(self):
        with self.store.connect() as db:
            article = self.signal(db, "Synology Docker", "more", age=60 * DAY)
            self.assertAlmostEqual(preferences(db, self.now)[1]["synology", "container manager"], 4)
            feedback(db, article, "less", self.now, True)
            self.assertEqual(preferences(db, self.now)[1]["synology", "container manager"], -8)
            self.assertFalse(self.candidate(db, "Synology Container Manager actualizacion")["discover"])
            feedback(db, article, "quality", self.now, True)
            learned = preferences(db, self.now)
            self.assertEqual(learned[1]["synology", "container manager"], 0)
            self.assertEqual(learned[2]["test-synology"], -12)
            feedback(db, article, "unreact", self.now, True)
            self.assertEqual(preferences(db, self.now)[2]["test-synology"], 0)

    def test_suggestions_require_distinct_articles_and_opt_in(self):
        with self.store.connect() as db:
            article = self.signal(db, "Synology immich galeria", "more")
            feedback(db, article, "saved", self.now, True)
            self.assertEqual(learning_suggestions(settings(db), preferences(db, self.now)), [])
            self.signal(db, "Synology immich importacion", "more")
            self.signal(db, "Synology immich migracion", "more")
            suggestions = learning_suggestions(settings(db), preferences(db, self.now))
            self.assertTrue(any(x[:2] == ("synology", "immich") for x in suggestions))
            self.assertNotIn("immich", settings(db)["topics"]["synology"]["keywords"])
            db.execute("INSERT INTO learning_ignored VALUES ('synology','immich')")
            self.assertFalse(any(x[:2] == ("synology", "immich") for x in learning_suggestions(settings(db), preferences(db, self.now))))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learning").fetchone()[0], 4)
            db.execute("DELETE FROM learning_ignored")
            self.assertIn(("synology", "immich"), preferences(db, self.now)[1])

    def test_legacy_events_without_article(self):
        with self.store.connect() as db:
            db.execute("INSERT INTO learning VALUES (?, ?, ?, ?, ?, ?)",
                       (123, "more", "synology", "old-source", json.dumps(["docker"]), self.now))
            self.assertEqual(preferences(db, self.now)[1]["synology", "container manager"], 8)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learning").fetchone()[0], 1)
        Store(self.store.path)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learning").fetchone()[0], 1)

    def test_quota_when_candidates_available(self):
        candidates = [dict(id=i, topic=topic, title=f"noticia {i}", source=f"source{i}", score=90-i,
                           discover=i in (7, 9)) for i, topic in enumerate(
                              ["apple","ai","bitcoin","tax","insurance","synology","ai","apple","tax","synology"])]
        self.assertEqual(sum(flag for _, flag in select(candidates, 10, 20)), 2)

    def test_panel_metrics_and_accept_button(self):
        app = create_app(self.temp.name + "/web")
        store = app.extensions["radar_store"]
        with store.connect() as db:
            for title in ("Synology immich galeria", "Synology immich importacion", "Synology immich migracion"):
                self.signal(db, title, "more")
            first = db.execute("SELECT MIN(id) FROM article").fetchone()[0]
            from engine import date_of_edition
            day = date_of_edition(self.now)
            db.execute("INSERT INTO editions VALUES (?, ?)", (day, self.now))
            db.execute("INSERT INTO edition_article VALUES (?, ?, 1, 1)", (day, first))
            stats = learning_metrics(db, self.now)[0]
            self.assertEqual((stats["total"],stats["liked"],stats["discovery"]), (1,1,1))
        client = app.test_client()
        page = client.get("/ajustes")
        self.assertIn(b"immich", page.data)
        self.assertIn(b"learning-chart", page.data)
        with store.connect() as db:
            timeline = learning_timeline(db, self.now, preferences(db, self.now))
            self.assertEqual(len(timeline["days"]), 7)
            self.assertEqual(timeline["days"][-1]["positive"], 3)
            self.assertEqual(timeline["days"][-1]["positive_pct"], 100)
        with client.session_transaction() as session:
            csrf = session["csrf"]
        self.assertEqual(client.post("/ajustes/aceptar-interes", data={"topic":"synology","feature":"immich"}).status_code, 403)
        self.assertEqual(client.post("/ajustes/aceptar-interes", data={"csrf":csrf,"topic":"synology","feature":"immich"}).status_code, 303)
        with store.connect() as db:
            self.assertIn("immich", settings(db)["topics"]["synology"]["keywords"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learning").fetchone()[0], 3)
