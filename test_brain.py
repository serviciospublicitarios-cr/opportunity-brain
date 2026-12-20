import copy
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import brain


class OpportunityBrainTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = brain.load_config(Path(__file__).parent / "config.json")

    def test_parse_rss_google_trends_cr(self) -> None:
        xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0" xmlns:ht="https://trends.google.com/trending/rss">
          <channel>
            <item>
              <title>calendario escolar mep 2027</title>
              <link>https://trends.google.com/trending/rss?geo=CR</link>
              <ht:approx_traffic>20,000+</ht:approx_traffic>
              <pubDate>Fri, 18 Dec 2026 12:00:00 +0000</pubDate>
              <description>Inicio de lecciones 2027</description>
            </item>
          </channel>
        </rss>"""
        items = brain.parse_rss_items(xml, "Google Trends CR", "CR")
        self.assertEqual(len(items), 1)
        self.assertIn("calendario escolar mep 2027", items[0].title)
        self.assertEqual(items[0].metrics["approx_traffic"], 20000)
        self.assertEqual(items[0].metrics["geo"], "CR")

    def test_score_signal_boosts_commercial_and_cr(self) -> None:
        now = brain.utc_now()
        hot = brain.Signal(
            source="github",
            external_id="1",
            title="cr/sinpe-factura-mcp",
            url="https://github.com/cr/sinpe-factura-mcp",
            summary="Automated OCR invoice billing and SINPE Movil reconciliation for Costa Rica PyMEs",
            published_at=brain.iso_utc(now),
            metrics={"stars": 200, "forks": 40},
            tags=["github", "mcp", "ocr", "sinpe", "costa rica"],
        )
        noisy = brain.Signal(
            source="github",
            external_id="2",
            title="user/dotfiles awesome-list",
            url="https://github.com/user/dotfiles",
            summary="curated list of wallpaper configs",
            published_at=brain.iso_utc(now),
            metrics={"stars": 2, "forks": 0},
            tags=["github"],
        )
        brain.score_signal(hot, self.config, now=now)
        brain.score_signal(noisy, self.config, now=now)
        self.assertGreater(hot.score, 75.0)
        self.assertLess(noisy.score, 35.0)
        self.assertEqual(noisy.score_breakdown["local_boost"], 0.0)

    def test_word_boundary_prevents_cr_false_positive(self) -> None:
        now = brain.utc_now()
        sig = brain.Signal(
            source="hackernews",
            external_id="fp-1",
            title="Create a script for crypto credits",
            url="https://example.com/crypto",
            summary="Nothing related to local markets or document parsing.",
            published_at=brain.iso_utc(now),
            metrics={"points": 5, "comments": 1},
            tags=["hackernews"],
        )
        brain.score_signal(sig, self.config, now=now)
        self.assertEqual(sig.score_breakdown["local_boost"], 0.0)

    def test_extract_json_object_with_markdown_fences(self) -> None:
        raw = '```json\n{"monetization_score": 82, "business_model": "SaaS B2B"}\n```'
        parsed = brain.extract_json_object(raw)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["monetization_score"], 82)

    def test_llm_arbitration_consensus(self) -> None:
        sig = brain.fixture_signals()[0]
        brain.score_signal(sig, self.config)

        def fake_post(url: str, payload: dict, headers: dict | None, timeout: int) -> dict:
            if "openrouter.ai" in url:
                return {"choices": [{"message": {"content": '{"monetization_score": 80}'}}]}
            if "api.groq.com" in url:
                return {"choices": [{"message": {"content": '{"monetization_score": 90}'}}]}
            raise AssertionError(f"Unexpected URL: {url}")

        with mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": "k1", "GROQ_API_KEY": "k2"}, clear=True):
            arb = brain.call_free_llms_for_signal(sig, self.config, poster=fake_post)
        self.assertIsNotNone(arb)
        self.assertEqual(arb["vote_count"], 2)
        self.assertEqual(arb["consensus_score"], 85.0)

    def test_run_cycle_deduplication_and_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "data" / "brain.db"
            reports_dir = tmp_path / "reports"

            meta1 = brain.run_cycle(self.config, db_path, reports_dir, use_fixture=True)
            self.assertEqual(meta1["fetched_count"], 4)
            self.assertEqual(meta1["new_count"], 4)
            self.assertTrue(Path(meta1["report_md"]).exists())
            self.assertTrue(Path(meta1["report_json"]).exists())

            # Second run should deduplicate and emit 0 new alerts
            meta2 = brain.run_cycle(self.config, db_path, reports_dir, use_fixture=True)
            self.assertEqual(meta2["new_count"], 0)
            self.assertEqual(meta2["alert_count"], 0)

            data = json.loads(Path(meta2["report_json"]).read_text(encoding="utf-8"))
            self.assertEqual(len(data["top_signals"]), 4)

    def test_thompson_weighted_consensus_uses_reputation(self) -> None:
        """Consensus ponderado por reputación Beta(a,b) aprendida entre ciclos."""
        sig = brain.fixture_signals()[0]
        brain.score_signal(sig, self.config)

        def fake_post(url: str, payload: dict, headers: dict | None, timeout: int) -> dict:
            if "openrouter.ai" in url:
                return {"choices": [{"message": {"content": '{"monetization_score": 80}'}}]}
            if "api.groq.com" in url:
                return {"choices": [{"message": {"content": '{"monetization_score": 90}'}}]}
            raise AssertionError(f"Unexpected URL: {url}")

        with tempfile.TemporaryDirectory() as tmp:
            conn = brain.init_db(Path(tmp) / "rep.db")
            # Groq histórico muy confiable (10 aciertos, 1 fallo); OpenRouter nuevo (1,1)
            conn.execute(
                "INSERT INTO provider_reputation (provider, alpha, beta, updated_at) VALUES (?, ?, ?, ?)",
                ("groq:openai/gpt-oss-20b", 10.0, 1.0, brain.iso_utc()),
            )
            conn.commit()

            with mock.patch.dict(
                "os.environ",
                {"OPENROUTER_API_KEY": "k1", "GROQ_API_KEY": "k2"},
                clear=True,
            ):
                arb = brain.call_free_llms_for_signal(sig, self.config, poster=fake_post, conn=conn)

            w_groq = 10.0 / 11.0
            w_or = 0.5
            expected = round((w_groq * 90.0 + w_or * 80.0) / (w_groq + w_or), 2)
            self.assertEqual(arb["consensus_score"], expected)
            self.assertGreater(arb["consensus_score"], 85.0)  # pesa más el modelo confiable

            # Actualización de creencias: ambos votaron bien -> alpha +1
            row_g = conn.execute(
                "SELECT alpha, beta FROM provider_reputation WHERE provider = ?",
                ("groq:openai/gpt-oss-20b",),
            ).fetchone()
            self.assertEqual(row_g["alpha"], 11.0)
            row_o = conn.execute(
                "SELECT alpha, beta FROM provider_reputation WHERE provider = ?",
                ("openrouter:openrouter/free",),
            ).fetchone()
            self.assertEqual((row_o["alpha"], row_o["beta"]), (2.0, 1.0))
            conn.close()

    def test_alert_fatigue_guard_caps_and_rotates(self) -> None:
        """Guardián: tope por ciclo, diferimiento y rotación en ciclos posteriores."""
        cfg = copy.deepcopy(self.config)
        cfg["alert_fatigue"] = {
            "enabled": True,
            "max_alerts_per_cycle": 2,
            "max_alerts_per_source": 5,
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "data" / "brain.db"
            reports_dir = tmp_path / "reports"

            # Ciclo 1: 4 señales >= 68 pero solo se envían 2, 2 quedan diferidas
            meta1 = brain.run_cycle(cfg, db_path, reports_dir, use_fixture=True)
            self.assertEqual(meta1["alert_count"], 2)
            self.assertEqual(meta1["alerts_detail"]["deferred"], 2)

            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            sent = conn.execute(
                "SELECT COUNT(*) c FROM signals WHERE alerted = 1 AND score >= 68"
            ).fetchone()["c"]
            waiting = conn.execute(
                "SELECT COUNT(*) c FROM signals WHERE alerted = 0 AND score >= 68"
            ).fetchone()["c"]
            self.assertEqual(sent, 2)
            self.assertEqual(waiting, 2)
            conn.close()

            # Ciclo 2: las 2 diferidas se envían (rotación)
            meta2 = brain.run_cycle(cfg, db_path, reports_dir, use_fixture=True)
            self.assertEqual(meta2["alert_count"], 2)

            # Ciclo 3: todas alertadas → 0 alertas
            meta3 = brain.run_cycle(cfg, db_path, reports_dir, use_fixture=True)
            self.assertEqual(meta3["alert_count"], 0)

            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            total_alerted = conn.execute(
                "SELECT COUNT(*) c FROM signals WHERE alerted = 1"
            ).fetchone()["c"]
            conn.close()
            self.assertEqual(total_alerted, 4)

    def test_alert_fatigue_per_source_cap(self) -> None:
        def mk(source: str, eid: str, score: float) -> brain.Signal:
            return brain.Signal(
                source=source,
                external_id=eid,
                title=f"{source}-{eid}",
                url="",
                summary="",
                published_at=brain.iso_utc(),
                metrics={},
                tags=[source],
                score=score,
            )

        alerts = [mk("github", str(i), 90.0 - i) for i in range(4)] + [mk("hackernews", "h1", 70.0)]
        kept, deferred = brain.apply_alert_fatigue(
            alerts,
            {"enabled": True, "max_alerts_per_cycle": 10, "max_alerts_per_source": 2},
        )
        self.assertEqual(len(kept), 3)  # 2 github (tope/fuente) + 1 hackernews
        self.assertEqual(len(deferred), 2)
        self.assertEqual(sum(1 for s in kept if s.source == "github"), 2)

    def test_concept_drift_page_hinkley(self) -> None:
        """Page-Hinkley bilateral detecta subida (ola) y bajada sostenida de la media."""
        cfg = {"enabled": True, "delta": 1.0, "lambda": 15.0, "min_samples": 10}
        with tempfile.TemporaryDirectory() as tmp:
            conn = brain.init_db(Path(tmp) / "drift.db")

            # Base estable: nunca debe disparar
            for _ in range(20):
                st = brain.update_concept_drift(conn, 50.0, cfg)
                self.assertFalse(st["detected"])

            # Subida brusca (ola nueva) → drift
            st = brain.update_concept_drift(conn, 90.0, cfg)
            self.assertTrue(st["detected"])
            self.assertEqual(st["drift_count"], 1)

            # Tras el reset, base estable otra vez
            for _ in range(20):
                st = brain.update_concept_drift(conn, 50.0, cfg)
                self.assertFalse(st["detected"])

            # Bajada brusca → drift bilateral
            st = brain.update_concept_drift(conn, 10.0, cfg)
            self.assertTrue(st["detected"])
            self.assertEqual(st["drift_count"], 2)
            conn.close()

    def test_keyword_evolution_prunes_and_promotes(self) -> None:
        """Scorer que aprende: poda palabras que nunca generan dinero, promueve las que sí."""
        cfg = copy.deepcopy(self.config)
        cfg["commercial_keywords"]["high_intent"].append("zebra")
        cfg["keyword_evolution"] = {
            "enabled": True,
            "promote_hits": 3,
            "prune_min_exposures": 10,
            "min_cycles_before_prune": 5,
            "min_high_intent": 15,
            "scan_limit_signals": 50,
        }
        with tempfile.TemporaryDirectory() as tmp:
            conn = brain.init_db(Path(tmp) / "evo.db")
            now = brain.iso_utc()
            signals: list[brain.Signal] = []

            # 10 señales NO alertadas que contienen "zebra" → 10 exposures, 0 hits → poda
            for i in range(10):
                s = brain.Signal(
                    source="github",
                    external_id=f"z{i}",
                    title=f"zebra utility {i}",
                    url="https://example.com/z",
                    summary="common low value repo",
                    published_at=now,
                    metrics={},
                    tags=["github"],
                )
                s.score = 40.0
                signals.append(s)

            # 3 señales ALERTADAS con token nuevo "quantumfoam" → 3 hits → promoción
            for i in range(3):
                s = brain.Signal(
                    source="github",
                    external_id=f"q{i}",
                    title=f"quantumfoam engine {i}",
                    url="https://example.com/q",
                    summary="breakthrough monetizable automation",
                    published_at=now,
                    metrics={},
                    tags=["github", "quantumfoam"],
                )
                s.score = 80.0
                signals.append(s)

            stats = brain.evolve_keywords(conn, cfg, signals)
            self.assertTrue(stats["enabled"])

            # UN solo ciclo NUNCA poda (protección de evidencia múltiple)
            row_z = conn.execute(
                "SELECT pruned, exposures, hits, cycles_seen FROM keyword_evolution WHERE word = 'zebra'"
            ).fetchone()
            self.assertIsNotNone(row_z)
            self.assertEqual(row_z["pruned"], 0)
            self.assertEqual(row_z["exposures"], 10)
            self.assertEqual(row_z["cycles_seen"], 1)

            # La promoción sí puede pasar en el primer ciclo (3 hits)
            row_q = conn.execute(
                "SELECT promoted, hits FROM keyword_evolution WHERE word = 'quantumfoam'"
            ).fetchone()
            self.assertIsNotNone(row_q)
            self.assertEqual(row_q["promoted"], 1)
            self.assertGreaterEqual(row_q["hits"], 3)

            # 4 ciclos más (total 5) → ahora sí poda
            for _ in range(4):
                brain.evolve_keywords(conn, cfg, signals)
            row_z = conn.execute(
                "SELECT pruned, hits, cycles_seen FROM keyword_evolution WHERE word = 'zebra'"
            ).fetchone()
            self.assertEqual(row_z["pruned"], 1)
            self.assertEqual(row_z["hits"], 0)
            self.assertGreaterEqual(row_z["cycles_seen"], 5)

            # Genoma efectivo: sin zebra, con quantumfoam
            merged = brain.merge_evolved_keywords(conn, cfg)
            self.assertNotIn("zebra", merged["commercial_keywords"]["high_intent"])
            self.assertIn("quantumfoam", merged["commercial_keywords"]["high_intent"])

            # REDENCIÓN: una alerta con "zebra" la devuelve al genoma
            redeemed = brain.Signal(
                source="github",
                external_id="z-red",
                title="zebra profit engine",
                url="https://example.com/zr",
                summary="monetizable automation hit",
                published_at=brain.iso_utc(),
                metrics={},
                tags=["github"],
            )
            redeemed.score = 85.0
            brain.evolve_keywords(conn, cfg, [redeemed])
            row_z = conn.execute(
                "SELECT pruned, hits FROM keyword_evolution WHERE word = 'zebra'"
            ).fetchone()
            self.assertEqual(row_z["pruned"], 0)
            self.assertEqual(row_z["hits"], 1)
            merged = brain.merge_evolved_keywords(conn, cfg)
            self.assertIn("zebra", merged["commercial_keywords"]["high_intent"])
            conn.close()

    def test_load_secrets_env_file(self) -> None:
        """SECRETS.env (secure tokens file) is loaded, never overrides real env vars."""
        with tempfile.TemporaryDirectory() as tmp:
            secrets_file = Path(tmp) / "SECRETS.env"
            secrets_file.write_text(
                "# comentario\n"
                'GROQ_API_KEY="clave-demo-123"\n'
                "\n"
                "VACIA=\n"
                "ALERT_WEBHOOK_URL=https://discord.example/webhook\n",
                encoding="utf-8",
            )

            with mock.patch.dict("os.environ", {}, clear=True):
                loaded = brain.load_secrets(secrets_file)
                self.assertEqual(loaded.get("GROQ_API_KEY"), "clave-demo-123")
                self.assertEqual(os.environ.get("GROQ_API_KEY"), "clave-demo-123")
                self.assertEqual(
                    os.environ.get("ALERT_WEBHOOK_URL"), "https://discord.example/webhook"
                )
                self.assertNotIn("VACIA", loaded)

            # Real environment always wins over SECRETS.env
            with mock.patch.dict("os.environ", {"GROQ_API_KEY": "original"}, clear=True):
                loaded2 = brain.load_secrets(secrets_file)
                self.assertNotIn("GROQ_API_KEY", loaded2)
                self.assertEqual(os.environ["GROQ_API_KEY"], "original")

            # Missing file is not an error
            with mock.patch.dict("os.environ", {}, clear=True):
                self.assertEqual(brain.load_secrets(Path(tmp) / "no-existe.env"), {})


if __name__ == "__main__":
    unittest.main()
