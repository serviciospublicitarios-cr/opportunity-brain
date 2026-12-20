#!/usr/bin/env python3
"""
Opportunity Brain — Cloud-Ready 24/7 Trend & Opportunity Scout (Open Source Only).

Sources (zero API keys required):
  - GitHub Search API (fast-rising recent repositories)
  - Hugging Face Hub API (trending/updated models & Spaces)
  - Hacker News Algolia API (last 24h Show HN / agent / micro-SaaS signals)
  - RSS feeds (Google Trends CR/US, Delfino CR, custom feeds)

Optional Free-Tier Multi-Model Arbitration (via env vars or SECRETS.env):
  - OPENROUTER_API_KEY (supports :free open-weight models or custom endpoint)
  - GROQ_API_KEY (fast open-weight LPU inference)
  - GEMINI_API_KEY (Google AI Studio free tier)
  - CLOUDFLARE_ACCOUNT_ID + CLOUDFLARE_API_TOKEN (Workers AI 10k neurons/day)

Safety & Ethics:
  - Read-only public API discovery; respects timeouts and rate limits.
  - Never bypasses CAPTCHAs, paywalls, or authentication checks.
  - Outputs ranked research opportunities & alerts for human decision-making.
"""

from __future__ import annotations

import argparse
import copy
import dataclasses
import datetime as dt
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

USER_AGENT = "OpportunityBrain/1.0 (+research-scout; polite-rate-limit)"

REPO_ROOT = Path(__file__).resolve().parent
SECRETS_PATH = REPO_ROOT / "SECRETS.env"


@dataclasses.dataclass
class Signal:
    source: str
    external_id: str
    title: str
    url: str
    summary: str
    published_at: str
    metrics: dict[str, Any]
    tags: list[str]
    score: float = 0.0
    score_breakdown: dict[str, float] = dataclasses.field(default_factory=dict)
    arbitration: dict[str, Any] | None = None

    def uid(self) -> str:
        raw = f"{self.source}:{self.external_id}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso_utc(value: dt.datetime | None = None) -> str:
    return (value or utc_now()).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso_datetime(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        # Try RFC 2822 (RSS pubDate)
        try:
            from email.utils import parsedate_to_datetime

            parsed = parsedate_to_datetime(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            return parsed.astimezone(dt.timezone.utc)
        except (TypeError, ValueError):
            return None


def load_secrets(secrets_path: Path | None = None) -> dict[str, str]:
    """
    Load SECRETS.env (the secure, gitignored tokens file) into os.environ.

    - Never overrides variables already present in the environment.
    - Lines starting with '#' are comments; format is KEY=VALUE.
    - Missing file is not an error: the pipeline still runs with zero keys
      (all sources except optional LLM arbitration work without keys).
    """
    path = Path(secrets_path) if secrets_path is not None else SECRETS_PATH
    loaded: dict[str, str] = {}
    if not path.exists():
        return loaded
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return loaded
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if not key or not value:
            continue
        if value.startswith("PEGA_AQUI"):
            continue  # placeholder: not a real token yet
        if key in os.environ:
            continue  # real environment always wins
        os.environ[key] = value
        loaded[key] = value
    return loaded


def http_get_bytes(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: int = 20,
) -> bytes:
    req_headers = {"User-Agent": USER_AGENT, "Accept": "application/json, application/xml, text/xml, */*"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def http_post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str] | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    req_headers = {
        "User-Agent": USER_AGENT,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def load_config(config_path: Path) -> dict[str, Any]:
    with config_path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def init_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS signals (
            uid TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            external_id TEXT NOT NULL,
            title TEXT NOT NULL,
            url TEXT NOT NULL,
            summary TEXT NOT NULL,
            published_at TEXT NOT NULL,
            metrics_json TEXT NOT NULL,
            tags_json TEXT NOT NULL,
            score REAL NOT NULL,
            score_breakdown_json TEXT NOT NULL,
            arbitration_json TEXT,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            alerted INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            finished_at TEXT NOT NULL,
            fetched_count INTEGER NOT NULL,
            new_count INTEGER NOT NULL,
            alert_count INTEGER NOT NULL,
            errors_json TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_signals_score ON signals(score DESC);
        CREATE INDEX IF NOT EXISTS idx_signals_last_seen ON signals(last_seen_at DESC);

        CREATE TABLE IF NOT EXISTS provider_reputation (
            provider TEXT PRIMARY KEY,
            alpha REAL NOT NULL DEFAULT 1.0,
            beta REAL NOT NULL DEFAULT 1.0,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS drift_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            samples INTEGER NOT NULL DEFAULT 0,
            mean REAL NOT NULL DEFAULT 0.0,
            ph_up REAL NOT NULL DEFAULT 0.0,
            m_up REAL NOT NULL DEFAULT 0.0,
            ph_dn REAL NOT NULL DEFAULT 0.0,
            m_dn REAL NOT NULL DEFAULT 0.0,
            drift_count INTEGER NOT NULL DEFAULT 0,
            last_drift_at TEXT,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS keyword_evolution (
            word TEXT PRIMARY KEY,
            origin TEXT NOT NULL,
            hits INTEGER NOT NULL DEFAULT 0,
            exposures INTEGER NOT NULL DEFAULT 0,
            promoted INTEGER NOT NULL DEFAULT 0,
            pruned INTEGER NOT NULL DEFAULT 0,
            cycles_seen INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );
        """
    )
    try:
        # Migración: BD creadas sin cycles_seen (solo una vez — si ya existe, falla y se ignora)
        conn.execute(
            "ALTER TABLE keyword_evolution ADD COLUMN cycles_seen INTEGER NOT NULL DEFAULT 0"
        )
        # Data-fix único: ninguna fila podía cumplir el nuevo criterio (>=5 ciclos) aún
        conn.execute("UPDATE keyword_evolution SET pruned = 0")
    except sqlite3.Error:
        pass
    conn.commit()
    return conn


def _load_reputations(conn: sqlite3.Connection | None) -> dict[str, tuple[float, float]]:
    """Historical Beta(a,b) reputation per LLM provider (learned across cycles)."""
    if conn is None:
        return {}
    try:
        rows = conn.execute("SELECT provider, alpha, beta FROM provider_reputation").fetchall()
    except sqlite3.Error:
        return {}
    return {str(r["provider"]): (float(r["alpha"]), float(r["beta"])) for r in rows}


def _bump_reputation(
    conn: sqlite3.Connection | None,
    provider: str,
    success: bool,
) -> None:
    """RLAIF-style belief update: valid vote -> alpha+1, error/invalid -> beta+1."""
    if conn is None:
        return
    now = iso_utc()
    row = conn.execute(
        "SELECT alpha, beta FROM provider_reputation WHERE provider = ?",
        (provider,),
    ).fetchone()
    if row is None:
        alpha, beta = 1.0, 1.0
    else:
        alpha, beta = float(row["alpha"]), float(row["beta"])
    alpha += 1.0 if success else 0.0
    beta += 0.0 if success else 1.0
    if row is None:
        conn.execute(
            "INSERT INTO provider_reputation (provider, alpha, beta, updated_at) VALUES (?, ?, ?, ?)",
            (provider, alpha, beta, now),
        )
    else:
        conn.execute(
            "UPDATE provider_reputation SET alpha = ?, beta = ?, updated_at = ? WHERE provider = ?",
            (alpha, beta, now, provider),
        )
    conn.commit()


# ---------------------------------------------------------------------------
# P1.1 — Guardián de fatiga de alertas (Cadenas de Markov aplicadas al usuario)
# ---------------------------------------------------------------------------

def apply_alert_fatigue(
    alerts: list[Signal],
    cfg: dict[str, Any],
) -> tuple[list[Signal], list[Signal]]:
    """
    Limita el volumen de alertas para no 'quemar' al usuario:
    tope por ciclo + tope por fuente, priorizando siempre el mayor score.
    Returns (kept, deferred). Las diferidas se re-ofrecen en ciclos posteriores.
    """
    if not cfg.get("enabled", True):
        return list(alerts), []
    max_cycle = int(cfg.get("max_alerts_per_cycle", 5))
    max_source = int(cfg.get("max_alerts_per_source", 3))
    ordered = sorted(alerts, key=lambda s: s.score, reverse=True)
    kept: list[Signal] = []
    deferred: list[Signal] = []
    per_source: dict[str, int] = {}
    for sig in ordered:
        if len(kept) >= max_cycle:
            deferred.append(sig)
            continue
        seen = per_source.get(sig.source, 0)
        if seen >= max_source:
            deferred.append(sig)
            continue
        per_source[sig.source] = seen + 1
        kept.append(sig)
    return kept, deferred


def load_pending_alerts(conn: sqlite3.Connection, threshold: float) -> list[Signal]:
    """Señales diferidas por el guardián (alerted=0 pero score >= umbral)."""
    try:
        rows = conn.execute(
            """
            SELECT source, external_id, title, url, summary, published_at,
                   metrics_json, tags_json, score
            FROM signals
            WHERE alerted = 0 AND score >= ?
            ORDER BY score DESC
            LIMIT 50
            """,
            (threshold,),
        ).fetchall()
    except sqlite3.Error:
        return []
    pending: list[Signal] = []
    for r in rows:
        pending.append(
            Signal(
                source=r["source"],
                external_id=r["external_id"],
                title=r["title"],
                url=r["url"],
                summary=r["summary"],
                published_at=r["published_at"],
                metrics=json.loads(r["metrics_json"]),
                tags=json.loads(r["tags_json"]),
                score=float(r["score"]),
            )
        )
    return pending


# ---------------------------------------------------------------------------
# P1.2 — Detección de Concept Drift (Page-Hinkley bilateral)
# ---------------------------------------------------------------------------

def update_concept_drift(
    conn: sqlite3.Connection,
    cycle_mean: float,
    cfg: dict[str, Any],
) -> dict[str, Any]:
    """
    Page-Hinkley sobre la media de scores de cada ciclo.
    Detecta cambios sostenidos de distribución ('el mercado se movió'):
    subida (ola nueva) o bajada. Estado persistido en drift_state (una fila).
    """
    if not cfg.get("enabled", True):
        return {"enabled": False, "detected": False}
    delta = float(cfg.get("delta", 1.0))
    lam = float(cfg.get("lambda", 15.0))
    min_samples = int(cfg.get("min_samples", 10))

    row = conn.execute("SELECT * FROM drift_state WHERE id = 1").fetchone()
    if row is None:
        samples, mean = 0, 0.0
        ph_up = m_up = ph_dn = m_dn = 0.0
        drift_count, last_drift = 0, None
    else:
        samples = int(row["samples"])
        mean = float(row["mean"])
        ph_up, m_up = float(row["ph_up"]), float(row["m_up"])
        ph_dn, m_dn = float(row["ph_dn"]), float(row["m_dn"])
        drift_count = int(row["drift_count"])
        last_drift = row["last_drift_at"]

    x = float(cycle_mean)
    samples += 1
    mean += (x - mean) / samples
    ph_up += (x - mean - delta)
    m_up = min(m_up, ph_up)
    ph_dn += (-x + mean - delta)
    m_dn = min(m_dn, ph_dn)

    detected = samples >= min_samples and (
        (ph_up - m_up > lam) or (ph_dn - m_dn > lam)
    )
    if detected:
        drift_count += 1
        last_drift = iso_utc()
        samples, mean = 0, 0.0
        ph_up = m_up = ph_dn = m_dn = 0.0

    conn.execute(
        """
        INSERT INTO drift_state (id, samples, mean, ph_up, m_up, ph_dn, m_dn, drift_count, last_drift_at, updated_at)
        VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            samples = excluded.samples, mean = excluded.mean,
            ph_up = excluded.ph_up, m_up = excluded.m_up,
            ph_dn = excluded.ph_dn, m_dn = excluded.m_dn,
            drift_count = excluded.drift_count,
            last_drift_at = excluded.last_drift_at,
            updated_at = excluded.updated_at
        """,
        (samples, mean, ph_up, m_up, ph_dn, m_dn, drift_count, last_drift, iso_utc()),
    )
    conn.commit()
    return {
        "enabled": True,
        "detected": detected,
        "drift_count": drift_count,
        "samples": samples,
        "mean": round(mean, 2),
        "cycle_mean": x,
        "last_drift_at": last_drift,
    }


# ---------------------------------------------------------------------------
# P1.3 — Evolución genética de palabras clave (aprendizaje del scorer)
# ---------------------------------------------------------------------------

_KEYWORD_STOP = {
    "the", "and", "for", "with", "this", "that", "from", "using", "free",
    "open", "source", "code", "work", "based", "new", "can", "your", "into",
    "over", "when", "have", "been", "will", "like", "make", "just", "also",
    "more", "most", "them", "then", "they", "what", "how", "all", "any",
    "our", "are", "its", "not", "but", "you", "one", "two", "get", "via",
    "per", "top", "api", "app", "web", "run", "use", "tool", "tools",
    "data", "list", "best", "good", "fast", "easy", "step", "guide",
}


def merge_evolved_keywords(conn: sqlite3.Connection, config: dict[str, Any]) -> dict[str, Any]:
    """
    Genoma efectivo = palabras base del config ⊕ aprendido en la BD
    (candidatas promovidas − base podadas). Nunca baja del mínimo de seguridad.
    """
    out = copy.deepcopy(config)
    try:
        rows = conn.execute(
            "SELECT word, origin, promoted, pruned FROM keyword_evolution"
        ).fetchall()
    except sqlite3.Error:
        return out
    pruned_base = {str(r["word"]) for r in rows if r["origin"] == "base" and int(r["pruned"]) == 1}
    promoted = [
        str(r["word"])
        for r in rows
        if r["origin"] == "candidate" and int(r["promoted"]) == 1 and int(r["pruned"]) == 0
    ]
    base = list(out.get("commercial_keywords", {}).get("high_intent", []))
    merged = [w for w in base if w not in pruned_base]
    min_floor = int(out.get("keyword_evolution", {}).get("min_high_intent", 15))
    if len(merged) < min_floor:
        merged = list(base)  # seguridad: no podar por debajo del suelo
    for w in promoted:
        if w not in merged:
            merged.append(w)
    out.setdefault("commercial_keywords", {})["high_intent"] = merged
    return out


def evolve_keywords(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    scored: list[Signal],
) -> dict[str, Any]:
    """
    Feedback de dinero sobre el vocabulario del scorer:
    - palabra base presente en señal NO alertada  → exposures+1
    - palabra presente en señal ALERTADA          → hits+1
    - token nuevo que aparece en 3+ alertas       → se PROMUEVE al genoma
    - palabra base con 10+ exposures y 0 hits     → se PODA del genoma
    El genoma vive en la BD (persiste con el brain.db en la nube).
    """
    cfg = config.get("keyword_evolution", {})
    if not cfg.get("enabled", True):
        return {"enabled": False}
    threshold = float(config.get("alert_threshold", 68.0))
    promote_hits = int(cfg.get("promote_hits", 3))
    prune_exposures = int(cfg.get("prune_min_exposures", 10))
    min_cycles = int(cfg.get("min_cycles_before_prune", 5))
    scan_limit = int(cfg.get("scan_limit_signals", 50))
    base_words = [str(w).lower() for w in config.get("commercial_keywords", {}).get("high_intent", [])]
    base_set = set(base_words)
    now = iso_utc()
    alerted_texts: list[str] = []
    exposed_words: set[str] = set()

    for sig in scored[:scan_limit]:
        text = f"{sig.title} {sig.summary} {' '.join(sig.tags)}".lower()
        is_alert = sig.score >= threshold
        for w in base_words:
            if not re.search(rf"\b{re.escape(w)}\b", text):
                continue
            exposed_words.add(w)
            row = conn.execute(
                "SELECT word FROM keyword_evolution WHERE word = ?", (w,)
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO keyword_evolution (word, origin, hits, exposures, promoted, pruned, updated_at) "
                    "VALUES (?, 'base', ?, 1, 0, 0, ?)",
                    (w, 1 if is_alert else 0, now),
                )
            elif is_alert:
                # Hit = evidencia de dinero → suma hit y REDEME cualquier poda previa
                conn.execute(
                    "UPDATE keyword_evolution SET exposures = exposures + 1, hits = hits + 1, "
                    "pruned = 0, updated_at = ? WHERE word = ?",
                    (now, w),
                )
            else:
                conn.execute(
                    "UPDATE keyword_evolution SET exposures = exposures + 1, updated_at = ? WHERE word = ?",
                    (now, w),
                )
        if is_alert:
            alerted_texts.append(text)

    for text in alerted_texts:
        for tok in set(re.findall(r"[a-z][a-z0-9\-]{3,12}", text)):
            if tok in base_set or tok in _KEYWORD_STOP:
                continue
            row = conn.execute(
                "SELECT origin FROM keyword_evolution WHERE word = ?", (tok,)
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO keyword_evolution (word, origin, hits, exposures, promoted, pruned, updated_at) "
                    "VALUES (?, 'candidate', 1, 1, 0, 0, ?)",
                    (tok, now),
                )
            elif row["origin"] == "candidate":
                conn.execute(
                    "UPDATE keyword_evolution SET hits = hits + 1, exposures = exposures + 1, updated_at = ? "
                    "WHERE word = ?",
                    (now, tok),
                )

    # Cada palabra observada en este ciclo suma1 ciclo de evidencia
    if exposed_words:
        conn.executemany(
            "UPDATE keyword_evolution SET cycles_seen = cycles_seen + 1, updated_at = ? WHERE word = ?",
            [(now, w) for w in exposed_words],
        )

    conn.execute(
        "UPDATE keyword_evolution SET promoted = 1 WHERE origin = 'candidate' AND promoted = 0 AND hits >= ?",
        (promote_hits,),
    )
    # Poda con evidencia MÚLTIPLE: ≥min_cycles ciclos observada Y ≥prune_exposures
    # apariciones Y cero hits. Un solo ciclo nunca poda.
    conn.execute(
        "UPDATE keyword_evolution SET pruned = 1 WHERE origin = 'base' AND pruned = 0 "
        "AND exposures >= ? AND hits = 0 AND cycles_seen >= ?",
        (prune_exposures, min_cycles),
    )
    conn.commit()
    return {
        "enabled": True,
        "tracked": conn.execute("SELECT COUNT(*) c FROM keyword_evolution").fetchone()["c"],
        "promoted": conn.execute(
            "SELECT COUNT(*) c FROM keyword_evolution WHERE promoted = 1"
        ).fetchone()["c"],
        "pruned": conn.execute(
            "SELECT COUNT(*) c FROM keyword_evolution WHERE pruned = 1"
        ).fetchone()["c"],
    }


def fetch_github_signals(
    config: dict[str, Any],
    fetcher: Callable[[str, dict[str, str] | None, int], bytes] = http_get_bytes,
) -> tuple[list[Signal], list[str]]:
    signals: list[Signal] = []
    errors: list[str] = []
    lookback_days = int(config.get("github_lookback_days", 7))
    per_query = int(config.get("github_per_query", 10))
    since_date = (utc_now() - dt.timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    headers: dict[str, str] = {"Accept": "application/vnd.github+json"}
    gh_token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if gh_token:
        headers["Authorization"] = f"Bearer {gh_token}"

    for query in config.get("github_queries", []):
        q = f"{query} created:>={since_date}"
        params = urllib.parse.urlencode(
            {"q": q, "sort": "stars", "order": "desc", "per_page": str(per_query)}
        )
        url = f"https://api.github.com/search/repositories?{params}"
        try:
            body = fetcher(url, headers, 20)
            data = json.loads(body.decode("utf-8", errors="replace"))
            for item in data.get("items", []):
                full_name = item.get("full_name", "")
                created = item.get("created_at", iso_utc())
                stars = int(item.get("stargazers_count", 0))
                forks = int(item.get("forks_count", 0))
                desc = (item.get("description") or "").strip()
                lang = item.get("language") or "unknown"
                topics = item.get("topics") or []
                signals.append(
                    Signal(
                        source="github",
                        external_id=str(item.get("id", full_name)),
                        title=f"{full_name} ({stars} stars)",
                        url=item.get("html_url", ""),
                        summary=desc[:400],
                        published_at=created,
                        metrics={"stars": stars, "forks": forks, "open_issues": int(item.get("open_issues_count", 0))},
                        tags=["github", lang.lower(), *topics[:6]],
                    )
                )
        except Exception as exc:
            errors.append(f"github[{query}]: {exc}")
    return signals, errors


def fetch_huggingface_signals(
    config: dict[str, Any],
    fetcher: Callable[[str, dict[str, str] | None, int], bytes] = http_get_bytes,
) -> tuple[list[Signal], list[str]]:
    signals: list[Signal] = []
    errors: list[str] = []
    models_limit = int(config.get("huggingface_models_limit", 20))
    spaces_limit = int(config.get("huggingface_spaces_limit", 15))
    endpoints = [
        ("hf_model", f"https://huggingface.co/api/models?sort=trendingScore&direction=-1&limit={models_limit}", "https://huggingface.co/"),
        ("hf_space", f"https://huggingface.co/api/spaces?sort=trendingScore&direction=-1&limit={spaces_limit}", "https://huggingface.co/spaces/"),
    ]
    headers: dict[str, str] = {}
    hf_token = os.environ.get("HF_TOKEN")
    if hf_token:
        headers["Authorization"] = f"Bearer {hf_token}"

    for source, url, base_url in endpoints:
        try:
            body = fetcher(url, headers or None, 20)
            items = json.loads(body.decode("utf-8", errors="replace"))
            if not isinstance(items, list):
                continue
            for item in items:
                model_id = item.get("id") or item.get("modelId") or ""
                if not model_id:
                    continue
                likes = int(item.get("likes", 0))
                downloads = int(item.get("downloads", 0))
                trending = float(item.get("trendingScore", 0) or 0)
                pipeline = item.get("pipeline_tag") or ""
                tags = [source, *(item.get("tags") or [])[:6]]
                if pipeline:
                    tags.append(pipeline)
                published = item.get("lastModified") or item.get("createdAt") or iso_utc()
                summary = f"Pipeline: {pipeline or 'n/a'} | Downloads: {downloads:,} | Likes: {likes:,} | Trending: {trending:.1f}"
                signals.append(
                    Signal(
                        source=source,
                        external_id=model_id,
                        title=model_id,
                        url=f"{base_url}{model_id}",
                        summary=summary,
                        published_at=published,
                        metrics={"likes": likes, "downloads": downloads, "trending_score": trending},
                        tags=list(dict.fromkeys(str(t).lower() for t in tags if t)),
                    )
                )
        except Exception as exc:
            errors.append(f"{source}: {exc}")
    return signals, errors


def fetch_hn_signals(
    config: dict[str, Any],
    fetcher: Callable[[str, dict[str, str] | None, int], bytes] = http_get_bytes,
) -> tuple[list[Signal], list[str]]:
    signals: list[Signal] = []
    errors: list[str] = []
    hours = int(config.get("hn_lookback_hours", 24))
    hits_per_query = int(config.get("hn_hits_per_query", 15))
    since_ts = int((utc_now() - dt.timedelta(hours=hours)).timestamp())

    for query in config.get("hn_queries", []):
        params = urllib.parse.urlencode(
            {
                "query": query,
                "tags": "story",
                "numericFilters": f"created_at_i>{since_ts}",
                "hitsPerPage": str(hits_per_query),
            }
        )
        url = f"https://hn.algolia.com/api/v1/search_by_date?{params}"
        try:
            body = fetcher(url, None, 20)
            data = json.loads(body.decode("utf-8", errors="replace"))
            for hit in data.get("hits", []):
                obj_id = str(hit.get("objectID", ""))
                title = (hit.get("title") or "").strip()
                if not obj_id or not title:
                    continue
                points = int(hit.get("points") or 0)
                comments = int(hit.get("num_comments") or 0)
                story_url = hit.get("url") or f"https://news.ycombinator.com/item?id={obj_id}"
                story_text = (hit.get("story_text") or "").strip()
                story_text = re.sub(r"<[^>]+>", " ", story_text)
                signals.append(
                    Signal(
                        source="hackernews",
                        external_id=obj_id,
                        title=title,
                        url=story_url,
                        summary=f"HN points={points}, comments={comments}. {story_text[:300]}".strip(),
                        published_at=hit.get("created_at") or iso_utc(),
                        metrics={"points": points, "comments": comments},
                        tags=["hackernews", query.lower()],
                    )
                )
        except Exception as exc:
            errors.append(f"hackernews[{query}]: {exc}")
    return signals, errors


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def parse_rss_items(xml_bytes: bytes, feed_name: str, geo: str = "") -> list[Signal]:
    signals: list[Signal] = []
    root = ET.fromstring(xml_bytes)
    for elem in root.iter():
        if _strip_ns(elem.tag) not in ("item", "entry"):
            continue
        fields: dict[str, str] = {}
        approx_traffic = ""
        for child in elem:
            name = _strip_ns(child.tag)
            if name == "link":
                href = child.attrib.get("href")
                fields["link"] = (href or child.text or "").strip()
            elif name == "approx_traffic":
                approx_traffic = (child.text or "").strip()
            elif name in ("title", "description", "summary", "pubDate", "updated", "guid", "id"):
                if name not in fields:
                    fields[name] = (child.text or "").strip()

        title = fields.get("title", "")
        if not title:
            continue
        link = fields.get("link") or ""
        ext_id = fields.get("guid") or fields.get("id") or f"{feed_name}:{title}"
        raw_desc = re.sub(r"<[^>]+>", " ", fields.get("description") or fields.get("summary") or "")
        raw_desc = re.sub(r"\s+", " ", raw_desc).strip()
        pub = fields.get("pubDate") or fields.get("updated") or iso_utc()
        traffic_val = 0
        if approx_traffic:
            digits = re.sub(r"[^\d]", "", approx_traffic)
            traffic_val = int(digits) if digits else 0
        tags = ["rss", feed_name.lower().replace(" ", "_")]
        if geo:
            tags.append(geo.lower())
        summary = f"Traffic: {approx_traffic}. {raw_desc[:300]}".strip() if approx_traffic else raw_desc[:320]
        signals.append(
            Signal(
                source="rss",
                external_id=ext_id,
                title=f"[{feed_name}] {title}",
                url=link,
                summary=summary,
                published_at=pub,
                metrics={"approx_traffic": traffic_val, "geo": geo},
                tags=tags,
            )
        )
    return signals


def fetch_rss_signals(
    config: dict[str, Any],
    fetcher: Callable[[str, dict[str, str] | None, int], bytes] = http_get_bytes,
) -> tuple[list[Signal], list[str]]:
    signals: list[Signal] = []
    errors: list[str] = []
    for feed in config.get("rss_feeds", []):
        name = feed.get("name", "RSS")
        url = feed.get("url", "")
        geo = feed.get("geo", "")
        if not url:
            continue
        try:
            xml_bytes = fetcher(url, None, 20)
            signals.extend(parse_rss_items(xml_bytes, name, geo))
        except Exception as exc:
            errors.append(f"rss[{name}]: {exc}")
    return signals, errors


def score_signal(signal: Signal, config: dict[str, Any], now: dt.datetime | None = None) -> Signal:
    now = now or utc_now()
    text = f"{signal.title} {signal.summary} {' '.join(signal.tags)}".lower()
    kw = config.get("commercial_keywords", {})

    # 1. Velocity / Traction (0..40)
    m = signal.metrics
    if signal.source == "github":
        stars = float(m.get("stars", 0))
        forks = float(m.get("forks", 0))
        traction = min(40.0, math.log1p(stars * 2.0 + forks * 3.0) * 6.5)
    elif signal.source in ("hf_model", "hf_space"):
        likes = float(m.get("likes", 0))
        downloads = float(m.get("downloads", 0))
        trending = float(m.get("trending_score", 0))
        traction = min(40.0, math.log1p(likes * 3.0 + downloads * 0.05 + trending * 10.0) * 5.2)
    elif signal.source == "hackernews":
        points = float(m.get("points", 0))
        comments = float(m.get("comments", 0))
        traction = min(40.0, math.log1p(points * 2.5 + comments * 3.5) * 6.8)
    else:  # rss / trends
        traffic = float(m.get("approx_traffic", 0))
        traction = min(40.0, math.log1p(traffic) * 3.8) if traffic > 0 else 18.0

    # 2. Recency (0..25)
    pub_dt = parse_iso_datetime(signal.published_at)
    if pub_dt is not None:
        age_hours = max(0.0, (now - pub_dt).total_seconds() / 3600.0)
        recency = max(0.0, 25.0 * math.exp(-age_hours / 72.0))
    else:
        recency = 10.0

    # 3. Commercial intent (0..25) — word boundaries avoid substring false positives
    high_hits = sum(
        1 for word in kw.get("high_intent", []) if re.search(rf"\b{re.escape(word.lower())}\b", text)
    )
    commercial = min(25.0, high_hits * 5.5)

    # 4. Costa Rica / LatAm local leverage (0..10)
    cr_hits = sum(
        1 for word in kw.get("costa_rica", []) if re.search(rf"\b{re.escape(word.lower())}\b", text)
    )
    local_boost = min(10.0, cr_hits * 4.5)
    if str(m.get("geo", "")).upper() == "CR":
        local_boost = min(10.0, max(local_boost, 6.0))

    # 5. Noise penalty (-20..0)
    noise_hits = sum(
        1 for word in kw.get("noise_penalty", []) if re.search(rf"\b{re.escape(word.lower())}\b", text)
    )
    penalty = -min(20.0, noise_hits * 10.0)

    total = max(0.0, min(100.0, traction + recency + commercial + local_boost + penalty))
    signal.score = round(total, 2)
    signal.score_breakdown = {
        "traction": round(traction, 2),
        "recency": round(recency, 2),
        "commercial": round(commercial, 2),
        "local_boost": round(local_boost, 2),
        "penalty": round(penalty, 2),
    }
    return signal


def build_arbitration_prompt(signal: Signal) -> str:
    return (
        "Act as a blunt quantitative startup analyst. Return ONLY valid JSON with keys: "
        "monetization_score (0-100 int), speed_to_first_dollar_days (int), "
        "estimated_cost_usd (number), business_model (short string), "
        "first_action (short string), risk_flag (short string).\n"
        f"Source: {signal.source}\nTitle: {signal.title}\n"
        f"URL: {signal.url}\nSummary: {signal.summary}\nMetrics: {json.dumps(signal.metrics)}"
    )


def extract_json_object(raw_text: str) -> dict[str, Any] | None:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            return None
        try:
            parsed = json.loads(match.group(0))
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None


def call_free_llms_for_signal(
    signal: Signal,
    config: dict[str, Any],
    poster: Callable[[str, dict[str, Any], dict[str, str] | None, int], dict[str, Any]] = http_post_json,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any] | None:
    """
    Multi-model arbitrator using whichever free-tier API keys exist in env vars
    (loaded from SECRETS.env locally, or GitHub Actions Secrets in the cloud).
    Consensus is weighted by each provider's historical Beta(a,b) reputation
    (confidence = a/(a+b), learned across cycles — RLAIF without retraining).
    Never fails the pipeline if no keys are configured or a provider returns 429.
    """
    arb_cfg = config.get("llm_arbitration", {})
    if not arb_cfg.get("enabled", True):
        return None
    timeout = int(arb_cfg.get("timeout_seconds", 30))
    prompt = build_arbitration_prompt(signal)
    votes: list[dict[str, Any]] = []
    errors: list[str] = []
    attempts: set[str] = set()

    # 1. OpenRouter (:free open-weight models or custom model slug)
    or_key = os.environ.get("OPENROUTER_API_KEY")
    if or_key:
        for model_id in arb_cfg.get("openrouter_models", ["openrouter/free"]):
            attempts.add(f"openrouter:{model_id}")
            try:
                resp = poster(
                    "https://openrouter.ai/api/v1/chat/completions",
                    {
                        "model": model_id,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.2,
                    },
                    {"Authorization": f"Bearer {or_key}"},
                    timeout,
                )
                content = resp["choices"][0]["message"]["content"]
                parsed = extract_json_object(content)
                if parsed:
                    parsed["_provider"] = f"openrouter:{model_id}"
                    votes.append(parsed)
            except Exception as exc:
                errors.append(f"openrouter:{model_id}: {exc}")

    # 2. Groq (fast open-weight LPU)
    groq_key = os.environ.get("GROQ_API_KEY")
    if groq_key:
        groq_model = arb_cfg.get("groq_model", "openai/gpt-oss-20b")
        attempts.add(f"groq:{groq_model}")
        try:
            resp = poster(
                "https://api.groq.com/openai/v1/chat/completions",
                {
                    "model": groq_model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.2,
                },
                {"Authorization": f"Bearer {groq_key}"},
                timeout,
            )
            content = resp["choices"][0]["message"]["content"]
            parsed = extract_json_object(content)
            if parsed:
                parsed["_provider"] = f"groq:{groq_model}"
                votes.append(parsed)
        except Exception as exc:
            errors.append(f"groq:{groq_model}: {exc}")

    # 3. Google Gemini API (AI Studio free tier)
    gemini_key = os.environ.get("GEMINI_API_KEY")
    if gemini_key:
        gemini_model = arb_cfg.get("gemini_model", "gemini-3.5-flash-lite")
        attempts.add(f"gemini:{gemini_model}")
        try:
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{urllib.parse.quote(gemini_model)}:generateContent?key={urllib.parse.quote(gemini_key)}"
            )
            resp = poster(
                url,
                {
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.2},
                },
                None,
                timeout,
            )
            content = resp["candidates"][0]["content"]["parts"][0]["text"]
            parsed = extract_json_object(content)
            if parsed:
                parsed["_provider"] = f"gemini:{gemini_model}"
                votes.append(parsed)
        except Exception as exc:
            errors.append(f"gemini:{gemini_model}: {exc}")

    # 4. Cloudflare Workers AI (10,000 free neurons/day)
    cf_acc = os.environ.get("CLOUDFLARE_ACCOUNT_ID")
    cf_tok = os.environ.get("CLOUDFLARE_API_TOKEN")
    if cf_acc and cf_tok:
        cf_model = arb_cfg.get("cloudflare_model", "@cf/openai/gpt-oss-20b")
        attempts.add(f"cloudflare:{cf_model}")
        try:
            url = f"https://api.cloudflare.com/client/v4/accounts/{cf_acc}/ai/run/{cf_model}"
            resp = poster(
                url,
                {"messages": [{"role": "user", "content": prompt}]},
                {"Authorization": f"Bearer {cf_tok}"},
                timeout,
            )
            raw_out = resp.get("result", {}).get("response", "")
            parsed = extract_json_object(str(raw_out))
            if parsed:
                parsed["_provider"] = f"cloudflare:{cf_model}"
                votes.append(parsed)
        except Exception as exc:
            errors.append(f"cloudflare:{cf_model}: {exc}")

    if not votes and not errors:
        return None

    # Reputation-weighted consensus (Beta a/(a+b) per provider, learned over cycles)
    reputations = _load_reputations(conn)
    weighted_sum = 0.0
    weight_total = 0.0
    for v in votes:
        score = v.get("monetization_score")
        if not isinstance(score, (int, float)):
            continue
        alpha, beta = reputations.get(str(v.get("_provider", "unknown")), (1.0, 1.0))
        weight = max(0.05, alpha / (alpha + beta))
        weighted_sum += weight * float(score)
        weight_total += weight
    consensus = round(weighted_sum / weight_total, 2) if weight_total > 0 else None

    # Persist belief updates: valid vote -> alpha+1, attempted-but-failed -> beta+1
    voted_providers = {str(v.get("_provider", "")) for v in votes}
    for provider in sorted(attempts):
        _bump_reputation(conn, provider, success=provider in voted_providers)

    if not votes:
        return {"consensus_score": None, "votes": [], "errors": errors}
    return {
        "consensus_score": consensus,
        "vote_count": len(votes),
        "votes": votes,
        "errors": errors,
    }


def persist_signals(
    conn: sqlite3.Connection,
    signals: list[Signal],
    alert_threshold: float,
) -> tuple[int, list[Signal]]:
    now = iso_utc()
    new_count = 0
    new_alerts: list[Signal] = []

    for sig in signals:
        uid = sig.uid()
        existing = conn.execute(
            "SELECT alerted, arbitration_json FROM signals WHERE uid = ?",
            (uid,),
        ).fetchone()
        arb_json = json.dumps(sig.arbitration, ensure_ascii=False) if sig.arbitration is not None else None
        if existing is None:
            new_count += 1
            should_alert = 1 if sig.score >= alert_threshold else 0
            conn.execute(
                """
                INSERT INTO signals (
                    uid, source, external_id, title, url, summary, published_at,
                    metrics_json, tags_json, score, score_breakdown_json,
                    arbitration_json, first_seen_at, last_seen_at, alerted
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uid,
                    sig.source,
                    sig.external_id,
                    sig.title,
                    sig.url,
                    sig.summary,
                    sig.published_at,
                    json.dumps(sig.metrics, ensure_ascii=False),
                    json.dumps(sig.tags, ensure_ascii=False),
                    sig.score,
                    json.dumps(sig.score_breakdown, ensure_ascii=False),
                    arb_json,
                    now,
                    now,
                    should_alert,
                ),
            )
            if should_alert:
                new_alerts.append(sig)
        else:
            already_alerted = int(existing["alerted"])
            kept_arb = arb_json if arb_json is not None else existing["arbitration_json"]
            should_alert = 1 if (already_alerted == 0 and sig.score >= alert_threshold) else already_alerted
            conn.execute(
                """
                UPDATE signals
                SET title = ?, summary = ?, metrics_json = ?, tags_json = ?,
                    score = ?, score_breakdown_json = ?, arbitration_json = ?,
                    last_seen_at = ?, alerted = ?
                WHERE uid = ?
                """,
                (
                    sig.title,
                    sig.summary,
                    json.dumps(sig.metrics, ensure_ascii=False),
                    json.dumps(sig.tags, ensure_ascii=False),
                    sig.score,
                    json.dumps(sig.score_breakdown, ensure_ascii=False),
                    kept_arb,
                    now,
                    should_alert,
                    uid,
                ),
            )
            if already_alerted == 0 and should_alert == 1:
                new_alerts.append(sig)

    conn.commit()
    return new_count, new_alerts


def send_alert_webhook(
    alerts: list[Signal],
    poster: Callable[[str, dict[str, Any], dict[str, str] | None, int], dict[str, Any]] = http_post_json,
) -> str | None:
    webhook_url = os.environ.get("ALERT_WEBHOOK_URL")
    if not webhook_url or not alerts:
        return None
    lines = ["Opportunity Brain — New High-Score Signals:"]
    for s in alerts[:8]:
        lines.append(f"- [{s.score:.1f}] ({s.source}) {s.title} -> {s.url}")
    content = "\n".join(lines)
    payload = {"content": content, "text": content}
    try:
        poster(webhook_url, payload, None, 15)
        return None
    except Exception as exc:
        return f"webhook: {exc}"


def write_reports(
    conn: sqlite3.Connection,
    reports_dir: Path,
    config: dict[str, Any],
    run_meta: dict[str, Any],
) -> tuple[Path, Path]:
    reports_dir.mkdir(parents=True, exist_ok=True)
    limit = int(config.get("max_items_in_report", 25))
    rows = conn.execute(
        """
        SELECT source, title, url, summary, published_at, metrics_json, tags_json,
               score, score_breakdown_json, arbitration_json, last_seen_at
        FROM signals
        ORDER BY score DESC, last_seen_at DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()

    items: list[dict[str, Any]] = []
    for row in rows:
        items.append(
            {
                "source": row["source"],
                "title": row["title"],
                "url": row["url"],
                "summary": row["summary"],
                "published_at": row["published_at"],
                "metrics": json.loads(row["metrics_json"]),
                "tags": json.loads(row["tags_json"]),
                "score": row["score"],
                "score_breakdown": json.loads(row["score_breakdown_json"]),
                "arbitration": json.loads(row["arbitration_json"]) if row["arbitration_json"] else None,
                "last_seen_at": row["last_seen_at"],
            }
        )

    json_path = reports_dir / "latest_signals.json"
    json_path.write_text(
        json.dumps({"run": run_meta, "top_signals": items}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    md_lines = [
        "# Opportunity Brain — Live Intelligence Report",
        "",
        f"- **Updated (UTC):** `{run_meta['finished_at']}`",
        f"- **Fetched:** {run_meta['fetched_count']} | **New:** {run_meta['new_count']} | **Alerts:** {run_meta['alert_count']}",
        f"- **Errors:** {len(run_meta['errors'])}",
        "",
        "| Score | Source | Opportunity / Signal | Breakdown (T/R/C/L/P) | LLM Consensus |",
        "| :---: | :--- | :--- | :--- | :---: |",
    ]
    extra: list[str] = []
    detail = run_meta.get("alerts_detail") or {}
    if detail:
        extra.append(
            f"- **Alertas guardián:** enviadas {detail.get('sent', 0)} · diferidas {detail.get('deferred', 0)} (fatiga)"
        )
    drift = run_meta.get("concept_drift") or {}
    if drift.get("enabled") and drift.get("detected"):
        extra.append(
            f"- **⚠️ CONCEPT DRIFT detectado** (#{drift.get('drift_count', 1)}) — la distribución del mercado cambió "
            f"(media del ciclo {drift.get('cycle_mean')})"
        )
    evo = run_meta.get("keyword_evolution") or {}
    if evo.get("enabled"):
        extra.append(
            f"- **Evolución de keywords:** {evo.get('promoted', 0)} promovidas · {evo.get('pruned', 0)} podadas · "
            f"{evo.get('tracked', 0)} en seguimiento"
        )
    md_lines[5:5] = extra
    for item in items:
        bd = item["score_breakdown"]
        bd_str = f"{bd['traction']:.0f}/{bd['recency']:.0f}/{bd['commercial']:.0f}/{bd['local_boost']:.0f}/{bd['penalty']:.0f}"
        safe_title = item["title"].replace("|", "\\|")
        link = f"[{safe_title}]({item['url']})" if item["url"] else safe_title
        arb = item["arbitration"] or {}
        consensus = f"{arb['consensus_score']:.0f} ({arb.get('vote_count', 0)}v)" if arb.get("consensus_score") is not None else "—"
        md_lines.append(f"| **{item['score']:.1f}** | `{item['source']}` | {link} | `{bd_str}` | {consensus} |")

    if run_meta["errors"]:
        md_lines.extend(["", "## Errors / Rate Limits Encountered", ""])
        for err in run_meta["errors"]:
            md_lines.append(f"- `{err}`")

    md_path = reports_dir / "latest_report.md"
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return md_path, json_path


def fixture_signals() -> list[Signal]:
    now = iso_utc()
    return [
        Signal(
            source="github",
            external_id="fx-1",
            title="example/sinpe-invoice-ocr-mcp (142 stars)",
            url="https://github.com/example/sinpe-invoice-ocr-mcp",
            summary="Open-source OCR + MCP server for Costa Rica Hacienda factura electronica and SINPE Movil receipt reconciliation.",
            published_at=now,
            metrics={"stars": 142, "forks": 28, "open_issues": 4},
            tags=["github", "python", "mcp", "ocr", "sinpe", "costa rica"],
        ),
        Signal(
            source="hf_model",
            external_id="fx-2",
            title="ibm-granite/granite-docling-v2-2b",
            url="https://huggingface.co/ibm-granite/granite-docling-v2-2b",
            summary="Pipeline: image-text-to-text | Downloads: 45,000 | Likes: 890 | Trending: 92.4",
            published_at=now,
            metrics={"likes": 890, "downloads": 45000, "trending_score": 92.4},
            tags=["hf_model", "ocr", "pdf", "docling"],
        ),
        Signal(
            source="hackernews",
            external_id="fx-3",
            title="Show HN: Local-first privacy firewall for AI agents reading email and calendar",
            url="https://news.ycombinator.com/item?id=999999",
            summary="HN points=245, comments=118. Blocks prompt injection and redacts PII before MCP calls.",
            published_at=now,
            metrics={"points": 245, "comments": 118},
            tags=["hackernews", "privacy", "security", "agent", "local-first"],
        ),
        Signal(
            source="rss",
            external_id="fx-4",
            title="[Google Trends CR] calendario escolar mep 2027",
            url="https://trends.google.com/trending/rss?geo=CR",
            summary="Traffic: 20000+. Busquedas sobre regreso a clases y utiles escolares 2027 en Costa Rica.",
            published_at=now,
            metrics={"approx_traffic": 20000, "geo": "CR"},
            tags=["rss", "google_trends_cr", "cr"],
        ),
    ]


def run_cycle(
    config: dict[str, Any],
    db_path: Path,
    reports_dir: Path,
    use_fixture: bool = False,
) -> dict[str, Any]:
    started_at = iso_utc()
    conn = init_db(db_path)
    errors: list[str] = []
    collected: list[Signal] = []

    # Genoma efectivo: palabras base ⊕ evolución aprendida (promovidas − podadas)
    config = merge_evolved_keywords(conn, config)

    if use_fixture:
        collected.extend(fixture_signals())
    else:
        for fn in (fetch_github_signals, fetch_huggingface_signals, fetch_hn_signals, fetch_rss_signals):
            batch, batch_errors = fn(config)
            collected.extend(batch)
            errors.extend(batch_errors)

    now = utc_now()
    scored = [score_signal(sig, config, now=now) for sig in collected]
    scored.sort(key=lambda s: s.score, reverse=True)

    # Concept Drift (Page-Hinkley): ¿la distribución de scores del ciclo cambió?
    cycle_mean = round(sum(s.score for s in scored) / len(scored), 2) if scored else 0.0
    drift = update_concept_drift(conn, cycle_mean, config.get("concept_drift", {}))

    # Optional multi-model free-tier arbitration on top candidates only (saves RPM/RPD!)
    # Each signal is arbitrated ONCE: signals already holding an arbitration in the
    # DB are skipped so we never exceed free-tier daily quotas (e.g. OpenRouter 50/día).
    arb_cfg = config.get("llm_arbitration", {})
    max_cand = int(arb_cfg.get("max_candidates_per_cycle", 5))
    min_score = float(arb_cfg.get("min_deterministic_score", 55.0))
    already_arbitrated = {
        str(row["uid"])
        for row in conn.execute("SELECT uid FROM signals WHERE arbitration_json IS NOT NULL")
    }
    candidates = [
        s
        for s in scored
        if s.score >= min_score and s.uid() not in already_arbitrated
    ][:max_cand]
    for sig in candidates:
        arb = call_free_llms_for_signal(sig, config, conn=conn)
        if arb is not None:
            sig.arbitration = arb

    # Evolución de keywords: este ciclo entrena al scorer para el próximo
    evo_stats = evolve_keywords(conn, config, scored)

    alert_threshold = float(config.get("alert_threshold", 68.0))
    new_count, new_alerts = persist_signals(conn, scored, alert_threshold)

    # Guardián de fatiga: tope por ciclo/fuente; lo diferido se re-ofrece después
    pending = load_pending_alerts(conn, alert_threshold)
    alert_candidates: dict[str, Signal] = {s.uid(): s for s in new_alerts}
    for p in pending:
        alert_candidates.setdefault(p.uid(), p)
    kept, deferred = apply_alert_fatigue(
        list(alert_candidates.values()), config.get("alert_fatigue", {})
    )
    kept_uids = [s.uid() for s in kept]
    deferred_uids = [s.uid() for s in deferred]
    if deferred_uids:
        conn.executemany(
            "UPDATE signals SET alerted = 0 WHERE uid = ?", [(u,) for u in deferred_uids]
        )
    if kept_uids:
        conn.executemany(
            "UPDATE signals SET alerted = 1 WHERE uid = ?", [(u,) for u in kept_uids]
        )
    conn.commit()

    wh_err = send_alert_webhook(kept)
    if wh_err:
        errors.append(wh_err)

    finished_at = iso_utc()
    run_meta = {
        "started_at": started_at,
        "finished_at": finished_at,
        "fetched_count": len(scored),
        "new_count": new_count,
        "alert_count": len(kept),
        "alerts_detail": {"sent": len(kept), "deferred": len(deferred)},
        "concept_drift": drift,
        "keyword_evolution": evo_stats,
        "errors": errors,
    }
    conn.execute(
        """
        INSERT INTO runs (started_at, finished_at, fetched_count, new_count, alert_count, errors_json)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (started_at, finished_at, len(scored), new_count, len(kept), json.dumps(errors, ensure_ascii=False)),
    )
    conn.commit()
    md_path, json_path = write_reports(conn, reports_dir, config, run_meta)
    conn.close()
    run_meta["report_md"] = str(md_path)
    run_meta["report_json"] = str(json_path)
    return run_meta


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Opportunity Brain — 24/7 Trend & Opportunity Scout")
    parser.add_argument("--config", type=Path, default=Path(__file__).parent / "config.json")
    parser.add_argument("--db", type=Path, default=Path(__file__).parent / "data" / "brain.db")
    parser.add_argument("--reports-dir", type=Path, default=Path(__file__).parent / "reports")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Run a single research cycle and exit.")
    mode.add_argument("--duration-minutes", type=float, default=None, help="Run repeatedly for N minutes (e.g. 15 or 60).")
    mode.add_argument("--daemon", action="store_true", help="Run continuously until interrupted (24/7).")
    parser.add_argument("--interval-minutes", type=float, default=15.0, help="Minutes to sleep between cycles.")
    parser.add_argument("--dry-run-fixture", action="store_true", help="Run offline using synthetic fixture signals.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    # Secure local tokens: SECRETS.env (gitignored) — real env vars always win.
    loaded_keys = load_secrets()
    if loaded_keys:
        print(f"[secrets] {len(loaded_keys)} clave(s) cargada(s) desde SECRETS.env: {', '.join(sorted(loaded_keys))}", file=sys.stderr)

    config = load_config(args.config)

    if args.once or (args.duration_minutes is None and not args.daemon):
        meta = run_cycle(config, args.db, args.reports_dir, use_fixture=args.dry_run_fixture)
        print(json.dumps(meta, indent=2, ensure_ascii=False))
        return 0

    deadline = (
        time.monotonic() + max(0.0, args.duration_minutes * 60.0)
        if args.duration_minutes is not None
        else None
    )
    interval_sec = max(5.0, args.interval_minutes * 60.0)
    cycle = 0
    while True:
        cycle += 1
        meta = run_cycle(config, args.db, args.reports_dir, use_fixture=args.dry_run_fixture)
        print(f"[cycle {cycle}] fetched={meta['fetched_count']} new={meta['new_count']} alerts={meta['alert_count']} errors={len(meta['errors'])}")
        sys.stdout.flush()
        if deadline is not None and time.monotonic() >= deadline:
            break
        sleep_for = interval_sec if deadline is None else min(interval_sec, max(0.0, deadline - time.monotonic()))
        if sleep_for <= 0:
            break
        time.sleep(sleep_for)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
