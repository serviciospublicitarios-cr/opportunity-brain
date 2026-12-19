import json
import os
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
