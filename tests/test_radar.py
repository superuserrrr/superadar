import json
import os
import sqlite3
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request
from zoneinfo import ZoneInfo

from defusedxml.common import DefusedXmlException

from advisories import security_notices
from app import create_app
from engine import (SOURCES, Store, cleanup, date_of_edition, edition_candidates, feedback, ingest, learning_features,
                    learning_timeline, preferences, rank, save_edition, scheduler, select, settings, similar)
from feeds import PublisherRedirects, canonical_url, plain_text, read_entries, read_synology_releases
from market import BITCOIN, STOCKS, recent_change, scan_market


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
        self.now = int(datetime(2026, 12, 14, 12, tzinfo=ZoneInfo("Europe/Madrid")).timestamp())

    def test_learning_timeline_counts_retained_actions_on_madrid_calendar_days(self):
        madrid = ZoneInfo("Europe/Madrid")
        now = int(datetime(2026, 3, 29, 12, tzinfo=madrid).timestamp())
        start = int(datetime(2026, 3, 23, tzinfo=madrid).timestamp())
        with self.store.connect() as db:
            learned = preferences(db, now, enabled=False)
            self.assertEqual(learning_timeline(db, now, learned)["totals"]["total"], 0)
            events = (("more", start - 1), ("more", start), ("read", now - 1),
                      ("saved", now), ("quality", now), ("less", now + 1))
            db.executemany("INSERT INTO learning VALUES (?, ?, 'apple', 'apple-news', '[]', ?)",
                           [(index, action, timestamp) for index, (action, timestamp) in enumerate(events, 1)])
            chart = learning_timeline(db, now, learned)
        self.assertEqual(chart["totals"], {"read": 1, "positive": 2, "negative": 1, "total": 4})
        self.assertEqual([row["total"] for row in chart["days"]], [1, 0, 0, 0, 0, 0, 3])
        self.assertEqual(chart["days"][0]["label"], "23/03")
        self.assertEqual(chart["max"], 3)

    def test_editorial_calibration(self):
        cases = json.loads(Path(__file__).with_name("calibration.json").read_text(encoding="utf-8"))
        with self.store.connect() as db:
            config, learned = settings(db), preferences(db, self.now)
            for case in cases:
                with self.subTest(case["title"]):
                    entry = dict(published=self.now, title=case["title"], summary="", full_text=False)
                    result = rank(entry, SOURCES[case["source"]], config, learned, self.now)
                    if "topic" in case:
                        self.assertIsNotNone(result)
                        self.assertEqual(result["topic"], case["topic"])
                    self.assertEqual(bool(result and result["score"] >= config["threshold"]), case["publish"])

    def test_official_apple_channel_matches_stable_editions_only(self):
        source = SOURCES["apple-releases"]
        entry = dict(summary="View downloads", published=self.now, full_text=False)
        with self.store.connect() as db:
            config, learned = settings(db), preferences(db, self.now)
            for title in ("iOS 27.3.1 (24C101)", "macOS 27.3.1 (26C91)"):
                result = rank(dict(entry, title=title), source, config, learned, self.now)
                self.assertGreaterEqual(result["score"], config["threshold"])
                self.assertIn("Versión estable publicada", result["reason"])
            for title in ("iOS 27.4 beta 1 v2 (24D5036l)", "macOS 27.4 RC (26D91)", "tvOS 27.3.1 (24K330)"):
                self.assertIsNone(rank(dict(entry, title=title), source, config, learned, self.now))
            self.assertTrue(similar({"title": "iOS 27.3.1 (24C101)"}, {"title": "Apple lanza iOS 27.3.1"}))
            leaked = rank(dict(entry, title="Filtran la supuesta fecha de lanzamiento del iPhone 18"),
                          SOURCES["macrumors"], config, learned, self.now)
            self.assertEqual(leaked["kind"], "Rumor")

    def test_app_channels_prioritize_reviews_and_recommendations_with_utility(self):
        entry = dict(published=self.now, full_text=True)
        with self.store.connect() as db:
            config, learned = settings(db), preferences(db, self.now)
            cases = (
                ("applesfera", "Onda lleva la radio gratis al iPhone", "Una aplicación de radio para iPhone", True),
                ("applesfera-apps-mac", "Una app para ordenar automáticamente las capturas en Mac", "", True),
                ("macstories-reviews", "Tripod Is the Best New Podcast App I’ve Tried", "Tripod for iPhone offers a queue", True),
                ("applesfera", "Esto cambia en X cuando refrescas la app", "La red social en iPhone", False),
                ("macstories-reviews", "Best Apps for iPhone [Sponsor]", "A sponsored list for iOS", False),
                ("applesfera-apps-mac", "Oferta en una app para automatizar el Mac", "", False),
            )
            for source, title, summary, accepted in cases:
                with self.subTest(source=source, title=title):
                    result = rank(dict(entry, title=title, summary=summary), SOURCES[source], config, learned, self.now)
                    self.assertEqual(bool(result), accepted)
                    if accepted:
                        self.assertGreaterEqual(result["score"], config["threshold"])
                        self.assertIn("Aplicación con un uso práctico", result["reason"])

    def test_synology_package_import_checks_versions_and_sanitizes_notes(self):
        source = SOURCES["synology-photos"]
        versions = [
            dict(version="1.9.4-10932", publish_date="2026-12-29", beta=True, content="Preview"),
            dict(version="1.9.3-10931", publish_date="2026-12-28", content="This update was recalled."),
            dict(version="1.9.2-10930", publish_date="2026-12-27", content="<p>Fixed shared albums.</p><script>hidden</script>"),
            dict(version="1.9.1-10928", publish_date="2026-12-12", content="Previous release"),
        ]
        payload = dict(identify="SynologyPhotos", type="Package",
                       info=dict(versions={"DSM": {"7_x_series": versions}}))
        release, = read_synology_releases(json.dumps(payload), source)
        self.assertEqual(release["body"], "Fixed shared albums.")
        self.assertEqual(release["title"], "Synology Photos 1.9.2-10930")
        self.assertTrue(release["url"].endswith("#ver_10930"))
        versions.pop(2)
        older, = read_synology_releases(json.dumps(payload), source)
        self.assertNotEqual(release["url"], older["url"])

    def test_synology_guides_require_a_product_or_a_specific_learned_interest(self):
        entry = dict(published=self.now, full_text=False, summary="")
        with self.store.connect() as db:
            config, learned = settings(db), preferences(db, self.now)
            generic = dict(entry, title="Cómo guardar fotos en Google Photos desde un NAS cualquiera")
            self.assertIsNone(rank(generic, SOURCES["naseros"], config, learned, self.now))
            actual = dict(entry, title="Configura Synology Photos para organizar tu fototeca")
            guide = rank(actual, SOURCES["redeszone-synology"], config, learned, self.now)
            self.assertGreaterEqual(guide["score"], config["threshold"])
            self.assertIn("synology photos", learning_features("synology", actual["title"]))
            mixed = learning_features("synology", "Sincronizar un NAS Synology con Google Drive o Google Photos")
            self.assertFalse({"synology photos", "synology drive"}.intersection(mixed))

    def test_macroeconomy_requires_a_national_publication_or_decision(self):
        summary = "El Índice de Precios de Consumo (IPC) recortó su tasa interanual, según los datos avanzados por el INE."
        ipc = "El IPC se modera cinco décimas en diciembre y cierra el año en el 3,5% por la bajada de los carburantes"
        path = "https://www.europapress.es/economia/macroeconomia-00338/noticia.html"
        cases = (
            (ipc, summary, path, True),
            (ipc, summary, "https://www.europapress.es/galicia/noticia.html", False),
            (ipc, summary.replace("avanzados", "definitivos"), path, False),
            ("El IPC sube una décima en noviembre al 2,9%", summary, path, False),
            ("Saiz destaca la moderación del IPC al 3,5% en diciembre", summary, path, False),
            ("La economía española crece un 0,7% en el tercer trimestre", "El PIB creció, según el INE.", path, True),
            ("La economía española podría crecer un 0,7% en el tercer trimestre", "Previsión del PIB según el INE.", path, False),
            ("España crece un 0,7% en población en el tercer trimestre", "El padrón en España, según el INE.", path, False),
            ("El paro cae al 10,2% en el tercer trimestre", "Encuesta de Población Activa del INE en España.", path, True),
            ("La tasa de paro de Chile cae al 9,7% en el trimestre", "Encuesta de Población Activa de Chile.", path, False),
            ("El Congreso aprueba los Presupuestos Generales del Estado", "", path, True),
            ("El Gobierno plantea aprobar los Presupuestos Generales del Estado", "", path, False),
            ("El Congreso aprueba una moción que reclama los Presupuestos Generales del Estado", "", path, False),
            ("Las ventas del comercio minorista bajan un 0,9% en noviembre", "Según el INE.", path, False),
        )
        with self.store.connect() as db:
            config, learned = settings(db), preferences(db, self.now)
            for title, extract, url, accepted in cases:
                with self.subTest(title=title, url=url, extract=extract):
                    result = rank(dict(title=title, summary=extract, url=url, published=self.now, full_text=False),
                                  SOURCES["ep-macroeconomia"], config, learned, self.now)
                    self.assertEqual(bool(result), accepted)
                    if accepted:
                        self.assertEqual(result["topic"], "tax")
                        self.assertGreaterEqual(result["score"], config["threshold"])

    def test_macroeconomy_only_adds_one_featured_item_even_after_another_scan(self):
        def entry(source, suffix, title, summary=""):
            return dict(url=source + suffix, title=title, summary=summary, body=summary,
                        published=self.now, full_text=False)

        bde = SOURCES["bde-publicaciones"]
        ep = SOURCES["ep-macroeconomia"]
        publications = [
            entry(bde["url"], "proyecciones.html", "Proyecciones macroeconómicas e informe trimestral de la economía española. Cuarto trimestre 2026"),
            entry(bde["url"], "boletin.html", "Boletín Estadístico. Noviembre 2026"),
        ]
        gdp = entry("https://www.europapress.es/economia/macroeconomia-00338/", "pib.html",
                    "La economía española crece un 0,7% en el tercer trimestre",
                    "Datos de Contabilidad Nacional Trimestral del Instituto Nacional de Estadística (INE).")
        with patch("engine.scan_market", return_value=None):
            with patch("engine.fetch_all", return_value=[(ep, [gdp], None), (bde, publications, None)]):
                ingest(self.store, self.now)
        with self.store.connect() as db:
            config = settings(db)
            self.assertEqual(len(config["topics"]), 8)
            self.assertEqual({row["source"] for row in edition_candidates(db, self.now, config)}, {bde["id"], ep["id"]})
            self.assertEqual(db.execute("SELECT count(*) FROM article").fetchone()[0], 2)
            save_edition(db, self.now, dict(config, threshold=85))
            self.assertEqual(db.execute("SELECT count(*) FROM edition_interest").fetchone()[0], 0)
            save_edition(db, self.now + 3600, config)
            selected = db.execute("SELECT a.source FROM edition_article e JOIN article a ON a.id=e.article").fetchall()
            self.assertEqual([row["source"] for row in selected], [bde["id"]])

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
            self.assertEqual((weights[0]["apple"], weights[1]["apple", "macos"], weights[2]["apple-news"]), (12.25, 12.25, 0))
            self.assertGreater(rank(candidate, source, settings(db), weights, self.now)["score"], initial["score"])
            feedback(db, entry, "quality", self.now, True)
            weights = preferences(db, self.now)
            self.assertEqual((weights[0]["apple"], weights[2]["apple-news"]), (4.25, -12))
            feedback(db, entry, "unsave", self.now, True)
            self.assertEqual(preferences(db, self.now)[0]["apple"], 0.25)

    def test_not_interested_changes_the_topic_without_penalizing_the_source(self):
        with self.store.connect() as db:
            article_id = article(db, "https://example.com/affinity", "Nueva versión de macOS", self.now)
            entry = db.execute("SELECT * FROM article WHERE id=?", (article_id,)).fetchone()
            feedback(db, entry, "less", self.now - 60 * 86400, True)
            by_topic, by_keyword, by_source, _ = preferences(db, self.now)
            self.assertEqual((by_topic["apple"], by_keyword["apple", "macos"], by_source["apple-news"]), (-4, -4, 0))

    def test_not_interested_keeps_negative_feedback_specific(self):
        with self.store.connect() as db:
            entry = article(db, "https://example.com/cases", "Apple lanza fundas para iPhone", self.now)
            db.execute("UPDATE article SET keywords=? WHERE id=?", (json.dumps(["apple", "lanza", "fundas", "iphone"]), entry))
            row = db.execute("SELECT * FROM article WHERE id=?", (entry,)).fetchone()
            feedback(db, row, "less", self.now, True)
            by_topic, by_keyword, by_source, _ = preferences(db, self.now)
            self.assertEqual((by_topic["apple"], by_source["apple-news"]), (-8, 0))
            self.assertEqual(by_keyword[("apple", "fundas")], -8)
            feedback(db, row, "more", self.now, True)
            self.assertEqual(preferences(db, self.now)[1]["apple", "fundas"], 8)

    def test_editorial_evidence_prioritizes_a_real_decision(self):
        source = SOURCES["eleconomista"]
        with self.store.connect() as db:
            config, learned = settings(db), preferences(db, self.now)
            regulatory = rank(
                dict(published=self.now, title="Madrid aprueba una ley de inteligencia artificial para los trámites",
                     summary="Incluye cambios sobre los trámites administrativos y menciona bitcoin.", full_text=False),
                source, config, learned, self.now)
            routine = rank(
                dict(published=self.now, title="Varias cifras comerciales del trimestre",
                     summary="Las empresas hablaron de agentes e inteligencia artificial.", full_text=True),
                source, config, learned, self.now)
            self.assertEqual(regulatory["topic"], "ai")
            self.assertIn("Cambio normativo", regulatory["reason"])
            self.assertGreaterEqual(regulatory["score"], config["threshold"])
            self.assertLess(routine["score"], config["threshold"])

    def test_phrase_variants_and_concrete_premium_changes(self):
        with self.store.connect() as db:
            config, learned = settings(db), preferences(db, self.now)

            def score(title, source):
                entry = dict(published=self.now, title=title, summary="", full_text=False)
                return rank(entry, SOURCES[source], config, learned, self.now)

            rates = score("Adeslas sube las primas un 8 % en 2027", "segurosnews")
            promotion = score("Ofertas en fundas para iPhone", "genbeta")
            vague = score("Llegan los agentes a la oficina", "xataka-ai")
            self.assertIn("Cambio de prima o tarifa", rates["reason"])
            self.assertGreaterEqual(rates["score"], config["threshold"])
            self.assertLess(promotion["score"], config["threshold"])
            self.assertLess(vague["score"], config["threshold"])
            self.assertEqual(score("Las aseguradoras suben la prima", "segurosnews")["topic"], "insurance")
            self.assertEqual(score("Cuotas de autónomos para 2027", "boe")["topic"], "tax")
            self.assertIsNone(score("Estoy seguro de que suben los tipos", "segurosnews"))
            self.assertEqual(score("Se regula la deducción por alquiler de vivienda", "boe")["topic"], "tax")
            self.assertEqual(score("Plazo de presentación de autoliquidaciones", "aeat")["topic"], "tax")
            self.assertIsNone(score("Premios del sorteo de la lotería de Navidad", "aeat"))

    def test_apple_guides_and_rumors_receive_different_editorial_treatment(self):
        with self.store.connect() as db:
            config, learned = settings(db), preferences(db, self.now)

            def score(title, source, summary=""):
                return rank(dict(published=self.now, title=title, summary=summary, full_text=False),
                            SOURCES[source], config, learned, self.now)

            guide = score("Fallos de iOS que se arreglan sin restaurar el móvil", "faq-mac")
            english_guide = score("How to fix Safari extension permissions on macOS", "six-colors")
            rumor = score("iPhone Air 2: release date, price, specs and latest rumors", "macworld")
            forecast = score("More multitasking changes expected for iOS 28, macOS 28", "appleinsider")
            self.assertGreaterEqual(guide["score"], config["threshold"])
            self.assertGreaterEqual(english_guide["score"], config["threshold"])
            self.assertEqual(rumor["kind"], "Rumor")
            self.assertLess(forecast["score"], config["threshold"])
            self.assertIsNone(score("(Sponsor) Magic Lasso Adblock improves Safari", "six-colors"))
            self.assertIsNone(score("Nuevo WhatsApp en Android", "ipadizate", "Incluye utilidades y aplicaciones."))

    def test_selected_english_publishers_use_local_translation_without_repeating_a_headline(self):
        first = dict(url="https://9to5mac.com/example", published=self.now,
                     title="Apple releases macOS 27.3 security update for MacBook Pro",
                     summary="A macOS security update is available.", body="Apple has released the update.",
                     full_text=True)
        repeat = dict(first, url="https://www.macrumors.com/example",
                      title="MacBook Pro receives the macOS 27.3 security update released by Apple")
        requested = []

        def scan(sources):
            requested.append({source["id"] for source in sources})
            articles = {"9to5mac": [first], "macrumors": [repeat]}
            return [(source, articles[source["id"]], None) for source in sources if source["id"] in articles]

        spanish = "Apple publica una actualización de seguridad de macOS 27.3 para MacBook Pro"
        with (
            patch("engine.fetch_all", side_effect=scan),
            patch("engine.scan_market", return_value=[]),
            patch("engine.local_translate", return_value=[(spanish, "Actualización disponible.", "Aplica el parche.")])
            as translate,
        ):
            ingest(self.store, self.now)
            self.assertTrue({"macworld", "9to5mac", "macrumors", "appleinsider", "daring-fireball", "six-colors"}
                            <= requested[-1])
            self.assertEqual([article["url"] for article in translate.call_args.args[0]], [first["url"]])
            with self.store.connect() as db:
                row = db.execute("SELECT title, title_original, translated FROM article").fetchone()
                self.assertEqual(tuple(row), (spanish, first["title"], 1))
                self.assertEqual(len(edition_candidates(db, self.now, settings(db))), 1)
                db.execute("INSERT INTO settings (key, value) VALUES ('foreign_official', 'false')")
                self.assertEqual(edition_candidates(db, self.now, settings(db)), [])
            ingest(self.store, self.now)
            self.assertIn("ipadizate", requested[-1])
            self.assertNotIn("9to5mac", requested[-1])
            self.assertEqual(translate.call_count, 1)

    def test_pending_candidates_are_scored_again_before_publication(self):
        source = SOURCES["apple-news"]
        candidate = dict(url="https://example.com/security", published=self.now,
                         title="Apple corrige una vulnerabilidad de macOS",
                         summary="La actualización de seguridad de macOS ya está disponible.",
                         body="La actualización de seguridad de macOS ya está disponible.", full_text=True)
        with patch("engine.fetch_all", return_value=[(source, [candidate], None)]), patch(
                "engine.scan_market", return_value=[]):
            ingest(self.store, self.now)
            with self.store.connect() as db:
                entry = db.execute("SELECT id FROM article WHERE url=?", (candidate["url"],)).fetchone()[0]
                self.assertEqual(db.execute("SELECT summary FROM article_origin WHERE article=?",
                                            (entry,)).fetchone()[0], candidate["summary"])
                unrelated = article(db, "https://example.com/old", "Colección de invierno", self.now, score=99)
                db.execute("INSERT INTO article_origin VALUES (?, ?)", (unrelated, "Nuevas prendas de abrigo."))
                db.execute("UPDATE article SET score=1 WHERE id=?", (entry,))
                save_edition(db, self.now, settings(db))
                self.assertEqual([row[0] for row in db.execute("SELECT article FROM edition_article")], [entry])
                self.assertIn("Corrección de seguridad", db.execute(
                    "SELECT reason FROM article WHERE id=?", (entry,)).fetchone()[0])

    def test_translation_timeout_keeps_complete_articles(self):
        model = Path(self.temp.name) / "model"
        model.mkdir()
        (model / "model.bin").touch()
        first = dict(url="https://9to5mac.com/first", published=self.now,
                     title="Apple releases macOS 27.3 security update for MacBook Pro",
                     summary="A macOS security update is available.", body="Install the update.", full_text=True)
        second = dict(first, url="https://9to5mac.com/second", published=self.now - 60,
                      title="Apple releases macOS 27.1.1 security update for MacBook Pro")
        spanish = "Apple corrige una vulnerabilidad de macOS 27.3"
        output = json.dumps([spanish, "Parches de seguridad", "Instala el parche"], ensure_ascii=False).encode()
        timeout = subprocess.TimeoutExpired("traductor", 150, output=output + b'\n["incompleto')
        with (
            patch.dict(os.environ, {"RADAR_MODEL_DIR": self.temp.name}),
            patch("engine.fetch_all", return_value=[(SOURCES["9to5mac"], [first, second], None)]),
            patch("engine.scan_market", return_value=[]),
            patch("engine.subprocess.run", side_effect=timeout) as run,
            self.assertLogs(level="WARNING"),
        ):
            ingest(self.store, self.now)
        self.assertEqual(len(json.loads(run.call_args.kwargs["input"])), 2)
        run.assert_called_once()
        with self.store.connect() as db:
            rows = db.execute("SELECT url, title FROM article").fetchall()
            self.assertEqual([tuple(row) for row in rows], [(first["url"], spanish)])
            self.assertEqual(settings(db)["translator_error"], "Traducción local parcial (1 de 2)")

    def test_versions_of_the_same_product_are_distinct(self):
        first = {"title": "Synology publica la actualización de seguridad DSM 7.2.1 para el NAS en 2026"}
        revised = {"title": "Publicada la actualización de seguridad de Synology DSM 7.2.1 para el NAS"}
        next_release = {"title": "Synology publica la actualización de seguridad DSM 7.2.2 para el NAS en 2026"}
        self.assertTrue(similar(first, revised))
        self.assertFalse(similar(first, next_release))
        macos = "Apple publica la actualización de seguridad macOS 26.1 para el Mac en 2026"
        self.assertFalse(similar({"title": macos}, {"title": macos.replace("26.1", "26.2")}))

    def test_similar_headlines_can_use_different_terms_for_the_same_report(self):
        first = {"title": "EIOPA evalúa las prácticas nacionales de supervisión del reaseguro en toda Europa"}
        revised = {"title": "Eiopa examina las prácticas nacionales de supervisión en materia de reaseguros"}
        other = {"title": "EIOPA evalúa el crecimiento del mercado mundial de reaseguros"}
        self.assertTrue(similar(first, revised))
        self.assertFalse(similar(first, other))

    def test_release_paraphrases_stay_distinct_from_guides_and_security_notices(self):
        pairs = (
            ("Adeslas sube las primas un 8 %", "Adeslas subirá un 8 % las primas"),
            ("Apple lanza iOS 26.2", "iOS 26.2 ya disponible"),
            ("Apple publica iOS 26.2", "Ya puedes actualizar tu iPhone a iOS 26.2"),
            ("Apple lanza iOS 26.2", "Apple releases iOS 26.2"),
            ("Apple lanza macOS Tahoe 26.2", "macOS 26.2 is now available"),
            ("Llega iOS 26.2", "iOS 26.2 is rolling out"),
        )
        for first, second in pairs:
            with self.subTest(second):
                self.assertTrue(similar({"title": first}, {"title": second}))
        for title in (
            "Apple lanza macOS 26.2", "Apple lanza iOS 26.2 beta", "Apple lanza iOS 26.2.1",
            "Apple lanza iOS 26.2 e iPadOS 26.2", "CarPlay llega a iOS 26.2",
            "Cómo configurar iOS 26.2", "Apple publica los fallos de seguridad de iOS 26.2",
            "Problemas de batería tras actualizar a iOS 26.2",
        ):
            with self.subTest(title):
                self.assertFalse(similar({"title": "Apple lanza iOS 26.2"}, {"title": title}))
        self.assertFalse(similar({"title": pairs[0][0]}, {"title": "Mapfre subirá un 8 % las primas"}))

    def test_preference_for_spanish_only_changes_duplicate_representatives(self):
        with self.store.connect() as db:
            english = article(db, "https://9to5mac.com/ios", "Ya se puede instalar la versión 26.2 de iOS",
                              self.now, score=86)
            db.execute("UPDATE article SET source='9to5mac', title_original='Apple releases iOS 26.2' WHERE id=?",
                       (english,))
            spanish = article(db, "https://www.applesfera.com/ios", "Apple lanza iOS 26.2", self.now, score=81)
            db.execute("UPDATE article SET source='applesfera' WHERE id=?", (spanish,))
            other = article(db, "https://example.com/privacy", "Cómo controlar tus datos en Safari", self.now, score=83)
            config = settings(db)
            for english_score, spanish_score, expected in (
                (86, 81, [(other, 83), (spanish, 81)]),
                (89, 81, [(other, 83), (spanish, 81)]),
                (90, 81, [(english, 90), (other, 83)]),
                (86, 79, [(english, 86), (other, 83)]),
            ):
                with self.subTest(english_score=english_score, spanish_score=spanish_score):
                    db.executemany("UPDATE article SET score=? WHERE id=?", [(english_score, english), (spanish_score, spanish)])
                    candidates = edition_candidates(db, self.now, config)
                    self.assertEqual([(row["id"], row["score"]) for row in candidates], expected)
            candidates = edition_candidates(db, self.now, config, minimum_score=72)
            self.assertEqual([row["id"] for row in candidates], [english, other])

    def test_does_not_translate_a_release_already_covered_by_a_qualified_spanish_source(self):
        spanish = dict(url="https://www.apple.com/es/newsroom/ios", published=self.now,
                       title="iOS 26.2 ya está disponible", summary="Guía de la actualización.",
                       body="Aplica la actualización.", full_text=True)
        english = dict(spanish, url="https://9to5mac.com/ios", title="Apple releases iOS 26.2")
        feeds = [(SOURCES["apple-news"], [spanish], None), (SOURCES["9to5mac"], [english], None)]
        with (
            patch("engine.fetch_all", return_value=feeds),
            patch("engine.scan_market", return_value=[]),
            patch("engine.local_translate") as translate,
        ):
            ingest(self.store, self.now)
        translate.assert_not_called()
        with self.store.connect() as db:
            self.assertEqual([row[0] for row in db.execute("SELECT url FROM article")], [spanish["url"]])

    def test_selection_gives_room_to_a_distinct_topic_when_scores_are_close(self):
        candidates = [
            dict(id=1, score=94, topic="ai", source="google-ai", discover=False, title="Nuevos agentes de IA"),
            dict(id=2, score=92, topic="ai", source="xataka-ai", discover=False, title="Guía de productividad"),
            dict(id=3, score=91, topic="insurance", source="aseguranza", discover=False, title="Cambio normativo de seguros"),
        ]
        self.assertEqual(select(candidates, 2, 20), [(1, False), (3, False)])

    def test_channels_of_the_same_publisher_share_the_diversity_limit(self):
        candidates = [
            dict(id=1, score=100, topic="ai", source="xataka-ai", discover=False),
            dict(id=2, score=99, topic="apple", source="xataka-macbook", discover=False),
            dict(id=3, score=98, topic="bitcoin", source="xataka-btc", discover=False),
            dict(id=4, score=85, topic="quantum", source="google-quantum", discover=False),
        ]
        self.assertEqual(select(candidates, 3, 20), [(1, False), (2, False), (4, False)])
        self.assertEqual(select(candidates[:3], 3, 20), [(1, False), (2, False), (3, False)])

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

    def test_market_accepts_numeric_changes_and_ignores_a_bad_quote(self):
        now = int(datetime(2026, 12, 11, 20, tzinfo=timezone.utc).timestamp())
        quote = {"data": {"primaryData": {"percentageChange": -6.5,
                                         "lastTradeTimestamp": "Dec 11, 2026 3:00 PM ET"}}}

        def response(url):
            if "coingecko" in url:
                return {"bitcoin": {"last_updated_at": now, "usd_24h_change": 6}}
            return {"data": None} if "/AVGO/" in url else quote

        with patch("market.quote_json", side_effect=response), self.assertLogs(level="WARNING"):
            changes = {entry["symbol"]: entry["change"] for entry in scan_market(now)}
        self.assertEqual((changes["NVDA"], changes["BTC"]), (-6.5, 6))
        self.assertNotIn("AVGO", changes)

    def test_truncated_quote_does_not_hide_other_movements(self):
        def quote(symbol, now):
            if symbol == "AMD":
                raise IncompleteRead(b"{")
            return 6, "Últimas 24 h", now, "Mercado de prueba"

        with patch("market.recent_change", side_effect=quote), self.assertLogs(level="WARNING"):
            symbols = {item["symbol"] for item in scan_market(self.now)}
        self.assertEqual(symbols, {BITCOIN, *STOCKS} - {"AMD"})

    def test_official_security_notices_are_recent_and_scope_specific(self):
        synology = dict(published=self.now, title="Synology-SA-26:79 DiskStation Manager",
                        summary="A security update for DSM is now available.",
                        url="https://www.synology.com/en-global/support/security/Synology_SA_26_79")
        for update in (dict(published=self.now - 3 * 86400), dict(url="https://example.test/notice"),
                       dict(title="Synology-SA-26:89 Router", summary="For Synology Router Manager.")):
            self.assertEqual(security_notices("synology", [dict(synology, **update)], self.now), [])
        self.assertEqual(len(security_notices("synology", [synology, synology], self.now)), 1)
        core = dict(published=self.now, title="CVE-2026-10001 · Security advisory",
                    summary="A fix was released in Bitcoin Core.", url="https://bitcoincore.org/en/advisory/")
        self.assertEqual(security_notices("bitcoin-core", [core], self.now)[0]["source"], "bitcoin-core")
        self.assertEqual(security_notices("bitcoin-core", [dict(core, summary="Under investigation.")], self.now), [])

    def test_market_failure_does_not_lose_ingested_news(self):
        entry = dict(url="https://example.com/security", published=self.now,
                     title="Apple corrige una vulnerabilidad de macOS", summary="Una actualización de seguridad.",
                     body="Una actualización de seguridad.", full_text=True)
        result = [(SOURCES["apple-news"], [entry], None)]
        with (
            patch("engine.fetch_all", return_value=result),
            patch("engine.scan_market", side_effect=RuntimeError),
            self.assertLogs(level="ERROR"),
        ):
            ingest(self.store, self.now)
        with self.store.connect() as db:
            self.assertEqual(settings(db)["last_scan"], self.now)
            self.assertEqual(db.execute("SELECT title FROM article").fetchone()[0], entry["title"])

    def test_scans_count_candidates_by_threshold(self):
        source = SOURCES["apple-news"]
        scores = {"Destacada": 84, "De interés": 74, "Por debajo": 73.9}
        entries = [dict(url=f"https://example.com/{index}", title=title, summary="", body="", full_text=False,
                        published=self.now if title != "Antigua" else self.now - 10 * 86400)
                   for index, title in enumerate((*scores, "Filtrada", "Antigua"))]

        def result(entry, source, config, learned, now):
            if entry["title"] in scores:
                return dict(entry, source=source["id"], topic="apple", keywords="[]", score=scores[entry["title"]],
                            reason="Afinidad", discover=False, kind="Publicación")
            return None

        with (
            patch("engine.fetch_all", return_value=[(source, entries, None)]),
            patch("engine.scan_market", return_value=[]),
            patch("engine.rank", side_effect=result),
        ):
            ingest(self.store, self.now)
        with self.store.connect() as db:
            self.assertEqual(settings(db)["funnel"], dict(leidas=5, antiguas=1, sin_tema=1, bajo_minimo=1,
                                                          interes=1, destacadas=1))

    def test_failed_scan_waits_before_retrying_and_can_publish_from_storage(self):
        with self.store.connect() as db:
            entry = article(db, "https://example.com/available", "Disponible en SQLite", self.now)
        wakeup, stop = Mock(), Mock()
        wakeup.is_set.return_value = False
        stop.is_set.side_effect = [False, False, False, False, True]
        deadlines = iter((0, 20, 899, 900, 920))
        elapsed = next(deadlines)

        def wait(_):
            nonlocal elapsed
            elapsed = next(deadlines)

        wakeup.wait.side_effect = wait
        with patch("engine.time.time", side_effect=lambda: self.now + elapsed), patch(
                "engine.time.monotonic", side_effect=lambda: elapsed), patch(
                "engine.ingest", side_effect=[RuntimeError, None]) as scan, self.assertLogs(level="ERROR"):
            scheduler(self.store, wakeup, stop)
        self.assertEqual([call.args[1] for call in scan.call_args_list], [self.now, self.now + 900])
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT article FROM edition_article").fetchone()[0], entry)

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
            self.assertFalse(ids.intersection({revised, old}))
            # 79 puntos: entra aparte, en «También de interés».
            self.assertIn(low, ids)
            self.assertEqual((len(rows), sum(row["discovery"] for row in rows)), (11, 2))
            save_edition(db, self.now, settings(db))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM edition_article").fetchone()[0], 11)

    def test_an_article_from_a_blocked_publisher_still_prevents_repeats(self):
        with self.store.connect() as db:
            yesterday = self.now - 86400
            lead = article(db, "https://example.com/first", "Apple corrige una vulnerabilidad de macOS", yesterday)
            save_edition(db, yesterday, settings(db))
            db.execute("INSERT INTO source_state(source, blocked) VALUES ('apple-news', 1)")
            duplicate = article(db, "https://example.com/duplicate", "Apple corrige una vulnerabilidad de macOS", self.now)
            db.execute("UPDATE article SET source='applesfera' WHERE id=?", (duplicate,))
            save_edition(db, self.now, settings(db))
            self.assertEqual([row[0] for row in db.execute("SELECT article FROM edition_article")], [lead])

    def test_short_edition_and_local_day(self):
        candidates = [dict(id=i, discover=i in (2, 3), topic=("ai", "apple")[i % 2],
                           source="google-ai") for i in range(4)]
        self.assertEqual(sum(flag for _, flag in select(candidates, 10, 20)), 1)
        madrid = ZoneInfo("Europe/Madrid")
        before = datetime(2026, 3, 29, 5, 59, tzinfo=madrid).timestamp()
        after = datetime(2026, 3, 29, 6, 0, tzinfo=madrid).timestamp()
        self.assertEqual(date_of_edition(before), "2026-03-28")
        self.assertEqual(date_of_edition(after), "2026-03-29")

    def test_interest_items_never_take_main_slots(self):
        with self.store.connect() as db:
            config = dict(settings(db), target_max=5, interest_max=2)
            for number, topic in enumerate(("tax", "insurance", "ai", "bitcoin")):
                entry = article(db, f"https://example.com/i{number}", f"Aviso medio de {topic}", self.now, score=76)
                db.execute("UPDATE article SET topic=? WHERE id=?", (topic, entry))
            save_edition(db, self.now, config)
            supplement = [row[0] for row in db.execute("SELECT article FROM edition_interest ORDER BY article")]
            self.assertEqual(len(supplement), 2)
            late = article(db, "https://example.com/late", "Hito posterior muy relevante", self.now + 3600, score=91)
            save_edition(db, self.now + 3600, config)
            self.assertEqual([row[0] for row in db.execute("SELECT article FROM edition_article ORDER BY position")],
                             [*supplement, late])
            self.assertEqual([row[0] for row in db.execute("SELECT article FROM edition_interest ORDER BY article")], supplement)

    def test_below_floor_is_never_published(self):
        with self.store.connect() as db:
            article(db, "https://example.com/weak", "Titular flojo", self.now, score=73.9)
            save_edition(db, self.now, settings(db))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM edition_article").fetchone()[0], 0)
            next_item = article(db, "https://example.com/near", "Titular de interés", self.now, score=74)
            save_edition(db, self.now, dict(settings(db), interest_max=0))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM edition_article").fetchone()[0], 0)
            save_edition(db, self.now, settings(db))
            self.assertEqual([row[0] for row in db.execute("SELECT article FROM edition_interest")], [next_item])

    def test_short_edition_fills_in_order_without_lowering_quality(self):
        with self.store.connect() as db:
            config = settings(db)
            first = article(db, "https://example.com/first", "Una noticia disponible a mediodía", self.now, saved=True)
            save_edition(db, self.now, config)
            db.execute("UPDATE edition_article SET position=3 WHERE article=?", (first,))
            db.execute("UPDATE article SET read_at=? WHERE id=?", (self.now, first))
            for number, topic in enumerate(("tax", "insurance", "ai", "bitcoin", "synology")):
                entry = article(db, f"https://example.com/{topic}", f"Actualidad de {topic}", self.now + 3600,
                                score=92 - number, discovery=topic == "synology")
                db.execute("UPDATE article SET topic=? WHERE id=?", (topic, entry))
            low = article(db, "https://example.com/low", "Titular por debajo del umbral", self.now + 3600, score=79)
            for check in (self.now + 3600, self.now + 7200):
                save_edition(db, check, config)
            rows = db.execute("SELECT * FROM edition_article ORDER BY position").fetchall()
            self.assertEqual([row["position"] for row in rows], [3, 4, 5, 6, 7, 8, 9])
            self.assertEqual(rows[0]["article"], first)
            # 79 puntos: entra en «También de interés», no en destacadas.
            self.assertEqual([row[0] for row in db.execute("SELECT article FROM edition_interest")], [low])
            self.assertEqual(sum(row["discovery"] for row in rows), 1)
            self.assertEqual(tuple(db.execute("SELECT saved, read_at FROM article WHERE id=?", (first,)).fetchone()),
                             (1, self.now))

    def test_short_edition_closes_at_the_end_of_the_local_day(self):
        before_edition = self.now + 17 * 3600
        with self.store.connect() as db:
            config = settings(db)
            first = article(db, "https://example.com/first", "Publicación de ayer", self.now)
            save_edition(db, self.now, config)
            next_item = article(db, "https://example.com/next", "Publicación de madrugada", before_edition)
            save_edition(db, before_edition, config)
            self.assertEqual([row[0] for row in db.execute("SELECT article FROM edition_article")], [first])
            save_edition(db, before_edition + 3600, config)
            self.assertEqual([tuple(row) for row in db.execute("SELECT day, article FROM edition_article ORDER BY day")],
                             [(date_of_edition(self.now), first), (date_of_edition(before_edition + 3600), next_item)])

    def test_cleanup_protects_library_and_signal_identity(self):
        with self.store.connect() as db:
            past = self.now - 100 * 86400
            old = article(db, "https://example.com/old", "Eliminar", past)
            saved = article(db, "https://example.com/saved", "Conservar", past, saved=True)
            cleanup(db, settings(db), self.now)
            self.assertEqual([row[0] for row in db.execute("SELECT id FROM article")], [saved])
            new = article(db, "https://example.com/new", "Nuevo", self.now)
            self.assertGreater(new, old)

    def test_library_over_budget_cannot_empty_todays_edition(self):
        with self.store.connect() as db:
            db.execute("INSERT INTO editions VALUES (?, ?)", (date_of_edition(self.now), self.now))
            today = article(db, "https://example.com/today", "Noticia vigente", self.now)
            save_edition(db, self.now, settings(db))
            past = self.now - 100 * 86400
            saved = article(db, "https://example.com/saved", "Guardado en la biblioteca", past, saved=True)
            article(db, "https://example.com/expired", "Publicación caducada", past)
            db.execute("UPDATE article SET body=? WHERE id=?", ("Texto " * 200_000, saved))
            cleanup(db, dict(settings(db), storage_mb=1), self.now)
            self.assertEqual(db.execute("SELECT article FROM edition_article").fetchone()[0], today)
            self.assertEqual({row[0] for row in db.execute("SELECT id FROM article")}, {today, saved})


class DefensiveChecks(unittest.TestCase):
    def test_settings_keeps_source_actions_in_sources_and_paused_preferences_visible(self):
        with tempfile.TemporaryDirectory() as location, patch.dict(os.environ, {"RADAR_AUTH_ENABLED": "0"}):
            app = create_app(location)
            store = app.extensions["radar_store"]
            with store.connect() as db:
                db.execute("INSERT INTO settings VALUES ('learning', 'false')")
                db.execute("INSERT INTO learning_ignored VALUES ('synology', 'container manager')")
            client = app.test_client()
            self.assertIn(b"/ajustes/recuperar-interes", client.get("/ajustes").data)
            with client.session_transaction() as browser:
                csrf = browser["csrf"]
            with patch("app.learning_timeline", side_effect=AssertionError("Unexpected chart query")):
                response = client.post("/ajustes/fuente", data={"csrf": csrf, "source": "apple-news"},
                                       follow_redirects=True)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.request.path, "/ajustes")
                self.assertEqual(response.request.args["seccion"], "fuentes")
                self.assertIn("Reactivar", response.get_data(as_text=True))

    def test_interest_block_keeps_its_published_items_when_settings_change(self):
        with tempfile.TemporaryDirectory() as location, patch.dict(os.environ, {"RADAR_AUTH_ENABLED": "0"}):
            app = create_app(location)
            client = app.test_client()
            now = int(time.time())
            with app.extensions["radar_store"].connect() as db:
                article(db, "https://example.com/interest", "Una noticia cercana al umbral", now, score=79.9)
                article(db, "https://example.com/feature", "La destacada de esta edición", now)
                save_edition(db, now, settings(db))
            self.assertEqual(client.get("/").status_code, 200)
            with client.session_transaction() as browser:
                csrf = browser["csrf"]
            saved = client.post("/ajustes/guardar", data=dict(csrf=csrf, threshold=70, target_max=20,
                                interest_floor=65, interest_max=8, scan_hours=3, retention_days=90, storage_mb=1000))
            self.assertEqual(saved.status_code, 303)
            html = client.get("/").get_data(as_text=True)
            self.assertEqual(html.count("También de interés"), 1)
            self.assertLess(html.index("La destacada de esta edición"), html.index("También de interés"))
            self.assertLess(html.index("También de interés"), html.index("Una noticia cercana al umbral"))
            self.assertIn("79,9/100", html)

    def test_trusted_hosts_keeps_direct_access_and_the_container_healthcheck(self):
        with tempfile.TemporaryDirectory() as location, patch.dict(os.environ, {
            "RADAR_AUTH_ENABLED": "0", "RADAR_TRUSTED_HOSTS": " nas.local, 192.168.1.20 , "
        }):
            client = create_app(location).test_client()
            for url in ("http://nas.local:8787", "http://192.168.1.20:8787"):
                with self.subTest(url=url):
                    self.assertEqual(client.get("/", base_url=url).status_code, 200)
            for url in ("http://127.0.0.1:8787", "http://localhost:8787"):
                with self.subTest(url=url):
                    self.assertEqual(client.get("/healthz", base_url=url).status_code, 200)
            rejected = client.get("/", base_url="http://otra-direccion.test")
            self.assertEqual(rejected.status_code, 400)
            self.assertIn("dirección no está configurada", rejected.get_data(as_text=True))
            self.assertFalse((Path(location) / "access.txt").exists())

    def test_common_errors_are_in_spanish(self):
        with tempfile.TemporaryDirectory() as location, patch.dict(os.environ, {"RADAR_AUTH_ENABLED": "0"}):
            app = create_app(location)
            client = app.test_client()
            missing = client.get("/leer/999")
            stale = client.post("/ajustes", data={"csrf": "obsoleto"})
            self.assertEqual((missing.status_code, stale.status_code), (404, 403))
            self.assertIn("Página no encontrada", missing.get_data(as_text=True))
            self.assertIn("El formulario ha caducado", stale.get_data(as_text=True))
            with patch.object(app.extensions["radar_store"], "connect", side_effect=sqlite3.OperationalError), self.assertLogs(app.logger, "ERROR"):
                broken = client.get("/")
            self.assertEqual(broken.status_code, 500)
            self.assertIn("Algo ha fallado", broken.get_data(as_text=True))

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
        with tempfile.TemporaryDirectory() as location, patch.dict(os.environ):
            os.environ.pop("RADAR_AUTH_ENABLED", None)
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

    def test_opt_in_password_recovers_an_empty_file(self):
        with tempfile.TemporaryDirectory() as location, patch.dict(
                os.environ, {"RADAR_AUTH_ENABLED": "1", "RADAR_PASSWORD": ""}):
            path = Path(location) / "access.txt"
            path.write_text("")
            app = create_app(location)
            self.assertTrue(path.read_text().strip())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            client = app.test_client()
            client.get("/acceso")
            with client.session_transaction() as browser:
                csrf = browser["csrf"]
            rejected = client.post("/acceso", data={"username": "radar", "password": "", "csrf": csrf})
            self.assertEqual(rejected.status_code, 401)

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

    def test_edition_dismisses_and_recovers_headlines(self):
        with tempfile.TemporaryDirectory() as location, patch.dict(os.environ, {"RADAR_AUTH_ENABLED": "0"}):
            app = create_app(location)
            client = app.test_client()
            store = app.extensions["radar_store"]
            now = int(time.time())
            day = date_of_edition(now)
            title = "Un titular que quiero apartar"
            with store.connect() as db:
                entry = article(db, "https://example.com/skip", title, now, saved=True)
                following = article(db, "https://example.com/next", "Otra publicación para leer", now, score=79.9)
                save_edition(db, now, settings(db))
            page = client.get(f"/?tema=apple&dia={day}").get_data(as_text=True)
            self.assertIn(f"/edicion/{entry}/descartar", page)
            with client.session_transaction() as browser:
                csrf = browser["csrf"]

            query = f"origen=edicion&tema=apple&dia={day}&leidas=1"
            action = f"/edicion/{entry}/descartar?{query}"
            self.assertEqual(client.post(action).status_code, 403)
            for _ in range(2):
                response = client.post(action, data={"csrf": csrf, "siguiente": following})
                self.assertEqual(response.status_code, 303)
            destination = urlsplit(response.location)
            self.assertEqual(parse_qs(destination.query), {"tema": ["apple"], "dia": [day], "leidas": ["1"]})
            self.assertEqual(destination.fragment, f"publicacion-{following}")
            page = client.get(response.location).get_data(as_text=True)
            self.assertNotIn(title, page)
            self.assertIn("Ver descartadas", page)
            self.assertIn(title, client.get("/biblioteca").get_data(as_text=True))
            self.assertNotIn(title, client.get("/historial").get_data(as_text=True))
            with store.connect() as db:
                self.assertEqual([row[0] for row in db.execute("SELECT article FROM edition_dismissal")], [entry])
                self.assertEqual(db.execute("SELECT COUNT(*) FROM learning").fetchone()[0], 0)

            dismissed = client.get(f"/?tema=apple&dia={day}&descartadas=1").get_data(as_text=True)
            self.assertIn(title, dismissed)
            self.assertIn(f"/edicion/{entry}/recuperar", dismissed)
            restored = client.post(f"/edicion/{entry}/recuperar?{query}&descartadas=1", data={"csrf": csrf},
                                   follow_redirects=True).get_data(as_text=True)
            self.assertNotIn(title, restored)
            self.assertIn("Volver a la edición", restored)
            self.assertIn(title, client.get(f"/?tema=apple&dia={day}").get_data(as_text=True))

    def test_reader_and_reactions_return_to_the_filtered_library(self):
        with tempfile.TemporaryDirectory() as location, patch.dict(os.environ, {"RADAR_AUTH_ENABLED": "0"}):
            app = create_app(location)
            client = app.test_client()
            with app.extensions["radar_store"].connect() as db:
                entry = article(db, "https://example.com/saved", "Guardado de Apple", int(time.time()), saved=True)
            query = "origen=biblioteca&tema=apple"
            reader = client.get(f"/leer/{entry}?{query}").get_data(as_text=True)
            self.assertIn(f'href="/biblioteca?tema=apple#publicacion-{entry}"', reader)
            with client.session_transaction() as browser:
                csrf = browser["csrf"]
            response = client.post(f"/leer/{entry}/read?{query}", data={"csrf": csrf, "volver": "lista"})
            self.assertEqual(response.location, "/biblioteca?tema=apple")

    def test_near_threshold_view_can_undo_a_rating(self):
        with tempfile.TemporaryDirectory() as location, patch.dict(os.environ, {"RADAR_AUTH_ENABLED": "0"}):
            app = create_app(location)
            client = app.test_client()
            now = int(time.time())
            store = app.extensions["radar_store"]
            with store.connect() as db:
                entry = article(db, "https://example.com/almost", "Cerca del umbral", now, score=78)
                article(db, "https://example.com/below", "Lejos del umbral", now, score=51)
            review = client.get("/ajustes/descartadas").get_data(as_text=True)
            self.assertIn("Cerca del umbral", review)
            self.assertNotIn("Lejos del umbral", review)
            self.assertIn("78,0/100", review)
            with client.session_transaction() as browser:
                csrf = browser["csrf"]
            for action, expected in (("more", "more"), ("unreact", None)):
                response = client.post(f"/leer/{entry}/{action}?origen=descartadas",
                                       data={"csrf": csrf, "volver": "lista"})
                self.assertEqual(response.location, f"/ajustes/descartadas#publicacion-{entry}")
                with store.connect() as db:
                    self.assertEqual(db.execute("SELECT reaction FROM article WHERE id=?", (entry,)).fetchone()[0],
                                     expected)
                    self.assertEqual(preferences(db, now)[0]["apple"], 8 if expected else 0)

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
        for title in ("Apple compra AT&T", "Resultados de R&D", "Preguntas en Q&A"):
            self.assertEqual(plain_text(title), title)
        with self.assertRaises(DefusedXmlException):
            read_entries(b'<!DOCTYPE rss [<!ENTITY text "test">]><rss>&text;</rss>', "https://example.com")
        with self.assertRaises(ValueError):
            PublisherRedirects("example.com").redirect_request(Request("https://example.com"),
                                                                None, 302, "", {}, "https://elsewhere.test/")

    def test_login_csrf_validation_and_safe_rendering(self):
        with tempfile.TemporaryDirectory() as location, patch.dict(
                os.environ, {"RADAR_AUTH_ENABLED": "1", "RADAR_PASSWORD": "test-auth"}):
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
