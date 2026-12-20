#!/usr/bin/env python3
"""
Opportunity Brain — Servidor MCP (Model Context Protocol).

Expone el cerebro como HERRAMIENTA para cualquier cliente MCP
(Claude Desktop, Cursor, Windsurf, agentes propios, etc.):
consultar señales, buscar en la memoria, ver reportes, consultar
reputación de los LLM y disparar un ciclo de recolección.

Transporte: stdio con JSON-RPC 2.0 delimitado por newline.
Stack: solo open source, sin dependencias externas.

Uso:
    python3 mcp_server.py

Ejemplo de config en Claude Desktop:
    {
      "mcpServers": {
        "opportunity-brain": {
          "command": "python3",
          "args": ["/ruta/a/opportunity-brain/mcp_server.py"]
        }
      }
    }
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import brain

REPO = Path(__file__).resolve().parent
DB_PATH = REPO / "data" / "brain.db"
CONFIG_PATH = REPO / "config.json"
REPORT_MD = REPO / "reports" / "latest_report.md"

SERVER_INFO = {"name": "opportunity-brain", "version": "1.1.0"}
PROTOCOL_FALLBACK = "2025-03-26"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "brain_status",
        "description": (
            "Estado del Cerebro Investigador: último ciclo (señales vistas, nuevas, "
            "alertas, errores), conteo total de señales en memoria y reputación actual "
            "de los LLM arbitradores."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "top_signals",
        "description": (
            "Top señales de oportunidad ordenadas por puntaje 0-100 "
            "(tracción + recencia + intención comercial + boost Costa Rica − ruido)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
                "min_score": {"type": "number", "minimum": 0, "maximum": 100, "default": 0},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "search_signals",
        "description": (
            "Búsqueda en la memoria del cerebro (título, resumen y etiquetas). "
            "Úsala para preguntas tipo '¿qué hay sobre SINPE?', '¿OCR en Costa Rica?', "
            "'¿agentes MCP esta semana?'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Texto libre a buscar"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
                "source": {
                    "type": "string",
                    "enum": ["github", "hf_model", "hf_space", "hackernews", "rss"],
                    "description": "Filtrar por fuente (opcional)",
                },
                "min_score": {"type": "number", "minimum": 0, "maximum": 100, "default": 0},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "latest_report",
        "description": "Reporte de inteligencia completo (Markdown) con el ranking actual de oportunidades.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "run_cycle",
        "description": (
            "Ejecuta UN ciclo de recolección ahora (GitHub, Hugging Face, Hacker News, RSS), "
            "puntúa, deduplica en memoria y actualiza reportes. Puede tardar ~5-10 segundos."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "dry_run": {
                    "type": "boolean",
                    "default": False,
                    "description": "true = solo datos de ejemplo offline (sin red)",
                }
            },
            "additionalProperties": False,
        },
    },
]


def _connect() -> sqlite3.Connection:
    if not DB_PATH.exists():
        raise FileNotFoundError(
            f"No existe {DB_PATH}. Ejecuta primero: python3 brain.py --once"
        )
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def _reputation_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    try:
        rows = conn.execute(
            "SELECT provider, alpha, beta, updated_at FROM provider_reputation ORDER BY alpha / (alpha + beta) DESC"
        ).fetchall()
    except sqlite3.Error:
        return []
    return [
        {
            "provider": r["provider"],
            "confidence": round(float(r["alpha"]) / (float(r["alpha"]) + float(r["beta"])), 3),
            "alpha": float(r["alpha"]),
            "beta": float(r["beta"]),
            "updated_at": r["updated_at"],
        }
        for r in rows
    ]


def _tool_brain_status(_: dict[str, Any]) -> dict[str, Any]:
    status: dict[str, Any] = {"db": str(DB_PATH.relative_to(REPO)) if DB_PATH.exists() else "sin datos"}
    if DB_PATH.exists():
        with _connect() as conn:
            status["total_senalos"] = conn.execute("SELECT COUNT(*) c FROM signals").fetchone()["c"]
            status["total_ciclos"] = conn.execute("SELECT COUNT(*) c FROM runs").fetchone()["c"]
            status["alertas"] = conn.execute(
                "SELECT COUNT(*) c FROM signals WHERE alerted = 1"
            ).fetchone()["c"]
            last = conn.execute(
                "SELECT started_at, finished_at, fetched_count, new_count, alert_count, errors_json "
                "FROM runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if last:
                status["ultimo_ciclo"] = {
                    "finished_at": last["finished_at"],
                    "fetched": last["fetched_count"],
                    "new": last["new_count"],
                    "alerts": last["alert_count"],
                    "errors": json.loads(last["errors_json"] or "[]"),
                }
            status["reputacion_llm"] = _reputation_rows(conn)
            try:
                d = conn.execute(
                    "SELECT drift_count, last_drift_at FROM drift_state WHERE id = 1"
                ).fetchone()
                status["concept_drift"] = {
                    "drift_count": int(d["drift_count"]) if d else 0,
                    "last_drift_at": d["last_drift_at"] if d else None,
                }
            except sqlite3.Error:
                pass
            try:
                e = conn.execute(
                    "SELECT "
                    "SUM(CASE WHEN promoted = 1 THEN 1 ELSE 0 END) p, "
                    "SUM(CASE WHEN pruned = 1 THEN 1 ELSE 0 END) r, "
                    "COUNT(*) t FROM keyword_evolution"
                ).fetchone()
                status["evolucion_keywords"] = {
                    "seguimiento": int(e["t"] or 0),
                    "promovidas": int(e["p"] or 0),
                    "podadas": int(e["r"] or 0),
                }
            except sqlite3.Error:
                pass
    return status


def _row_to_signal(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "score": row["score"],
        "source": row["source"],
        "title": row["title"],
        "url": row["url"],
        "summary": row["summary"],
        "published_at": row["published_at"],
        "metrics": json.loads(row["metrics_json"]),
        "tags": json.loads(row["tags_json"]),
        "breakdown": json.loads(row["score_breakdown_json"]),
        "arbitration": json.loads(row["arbitration_json"]) if row["arbitration_json"] else None,
    }


def _tool_top_signals(args: dict[str, Any]) -> dict[str, Any]:
    limit = int(args.get("limit", 10))
    min_score = float(args.get("min_score", 0))
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT * FROM signals
            WHERE score >= ?
            ORDER BY score DESC, last_seen_at DESC
            LIMIT ?
            """,
            (min_score, limit),
        ).fetchall()
    return {"count": len(rows), "signals": [_row_to_signal(r) for r in rows]}


def _tool_search_signals(args: dict[str, Any]) -> dict[str, Any]:
    query = str(args.get("query", "")).strip()
    if not query:
        raise ValueError("query no puede estar vacío")
    limit = int(args.get("limit", 10))
    min_score = float(args.get("min_score", 0))
    source = args.get("source")
    like = f"%{query.lower()}%"
    sql = """
        SELECT * FROM signals
        WHERE (LOWER(title) LIKE ? OR LOWER(summary) LIKE ? OR LOWER(tags_json) LIKE ?)
          AND score >= ?
    """
    params: list[Any] = [like, like, like, min_score]
    if source:
        sql += " AND source = ?"
        params.append(str(source))
    sql += " ORDER BY score DESC, last_seen_at DESC LIMIT ?"
    params.append(limit)
    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return {"query": query, "count": len(rows), "signals": [_row_to_signal(r) for r in rows]}


def _tool_latest_report(_: dict[str, Any]) -> dict[str, Any]:
    if not REPORT_MD.exists():
        return {"report": "(aún no hay reporte — ejecuta un ciclo primero)"}
    return {"report": REPORT_MD.read_text(encoding="utf-8")}


def _tool_run_cycle(args: dict[str, Any]) -> dict[str, Any]:
    dry_run = bool(args.get("dry_run", False))
    config = brain.load_config(CONFIG_PATH)
    meta = brain.run_cycle(config, DB_PATH, REPO / "reports", use_fixture=dry_run)
    return meta


TOOL_HANDLERS = {
    "brain_status": _tool_brain_status,
    "top_signals": _tool_top_signals,
    "search_signals": _tool_search_signals,
    "latest_report": _tool_latest_report,
    "run_cycle": _tool_run_cycle,
}


def _reply(msg_id: Any, result: dict[str, Any]) -> None:
    _send({"jsonrpc": "2.0", "id": msg_id, "result": result})


def _reply_error(msg_id: Any, code: int, message: str) -> None:
    _send({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}})


def _send(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle_message(msg: dict[str, Any]) -> None:
    method = msg.get("method")
    msg_id = msg.get("id")
    is_notification = "id" not in msg

    if method == "initialize":
        params = msg.get("params") or {}
        _reply(
            msg_id,
            {
                "protocolVersion": params.get("protocolVersion", PROTOCOL_FALLBACK),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": (
                    "Cerebro Investigador 24/7. Herramientas para consultar señales de "
                    "oportunidad (0-100), buscar en su memoria, ver reportes y ejecutar "
                    "ciclos de recolección."
                ),
            },
        )
        return

    if method == "ping":
        _reply(msg_id, {})
        return

    if method == "tools/list":
        _reply(msg_id, {"tools": TOOLS})
        return

    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        handler = TOOL_HANDLERS.get(name)
        if handler is None:
            _reply_error(msg_id, -32602, f"Herramienta desconocida: {name}")
            return
        try:
            result = handler(args)
            text = json.dumps(result, ensure_ascii=False, indent=2)
            _reply(msg_id, {"content": [{"type": "text", "text": text}], "isError": False})
        except Exception as exc:  # noqa: BLE001 — el cliente MCP necesita el error como texto
            _reply(
                msg_id,
                {"content": [{"type": "text", "text": f"Error en {name}: {exc}"}], "isError": True},
            )
        return

    if is_notification:
        return  # notifications/initialized, notifications/cancelled, etc.

    _reply_error(msg_id, -32601, f"Método no soportado: {method}")


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            _reply_error(None, -32700, "JSON inválido")
            continue
        try:
            handle_message(msg)
        except Exception as exc:  # noqa: BLE001
            if "id" in msg:
                _reply_error(msg.get("id"), -32603, f"Error interno: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
