#!/usr/bin/env python3
"""
Opportunity Brain — Dashboard web (navegador, cualquier dispositivo).

Sirve el estado vivo del cerebro en HTML: últimos reportes, ranking de
señales 0-100, reputación de los LLM y contadores. Solo open source,
sin dependencias (http.server de la stdlib).

Uso:
    python3 dashboard.py                 # http://localhost:8080
    PORT=9000 python3 dashboard.py       # otro puerto

En el preview del workspace se sirve en 0.0.0.0 para acceso externo.
"""

from __future__ import annotations

import json
import os
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent
DB_PATH = REPO / "data" / "brain.db"
SIGNALS_JSON = REPO / "reports" / "latest_signals.json"
REPORT_MD = REPO / "reports" / "latest_report.md"

PAGE = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="60">
<title>🧠 Opportunity Brain — Dashboard</title>
<style>
  :root { --bg:#0d1117; --card:#161b22; --border:#30363d; --text:#e6edf3; --muted:#8b949e;
          --green:#3fb950; --amber:#d29922; --red:#f85149; --blue:#58a6ff; --purple:#bc8cff; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--text);
         font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif; }
  header { padding:20px 24px; border-bottom:1px solid var(--border);
           display:flex; align-items:center; gap:12px; flex-wrap:wrap; }
  header h1 { margin:0; font-size:20px; }
  .live { color:var(--green); font-size:13px; }
  .wrap { padding:20px 24px; max-width:1200px; margin:0 auto; }
  .cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:12px; margin-bottom:20px; }
  .card { background:var(--card); border:1px solid var(--border); border-radius:10px; padding:14px 16px; }
  .card .k { color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:.06em; }
  .card .v { font-size:26px; font-weight:700; margin-top:4px; }
  h2 { font-size:15px; color:var(--muted); text-transform:uppercase; letter-spacing:.08em; margin:26px 0 10px; }
  table { width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--border);
          border-radius:10px; overflow:hidden; font-size:14px; }
  th, td { padding:9px 12px; text-align:left; border-bottom:1px solid var(--border); vertical-align:top; }
  th { color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:.05em; background:#1c2128; }
  tr:last-child td { border-bottom:none; }
  a { color:var(--blue); text-decoration:none; } a:hover { text-decoration:underline; }
  .score { font-weight:800; font-variant-numeric:tabular-nums; }
  .hi { color:var(--green); } .mid { color:var(--amber); } .lo { color:var(--muted); }
  .src { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12px; color:var(--purple);
         background:#1c2128; padding:2px 7px; border-radius:6px; white-space:nowrap; }
  .bd { font-family:ui-monospace,Menlo,monospace; font-size:12px; color:var(--muted); white-space:nowrap; }
  .tag { color:var(--muted); font-size:12px; }
  .empty { background:var(--card); border:1px dashed var(--border); border-radius:10px;
           padding:28px; text-align:center; color:var(--muted); }
  footer { color:var(--muted); font-size:12px; padding:18px 24px 30px; text-align:center; }
  .pill { font-size:11px; padding:2px 8px; border-radius:99px; border:1px solid var(--border); color:var(--muted); }
</style>
</head>
<body>
<header>
  <h1>🧠 Opportunity Brain — Cerebro Investigador</h1>
  <span class="live">● en vivo · se actualiza cada 60 s</span>
  <span class="pill">costo $0/mes</span>
</header>
<div class="wrap">
__CONTENT__
</div>
<footer>Escucha → Puntúa → Decide → Aprende → Avisa · Generado por <code>dashboard.py</code> (solo open source)</footer>
</body>
</html>"""


def _score_class(score: float) -> str:
    if score >= 68:
        return "hi"
    if score >= 50:
        return "mid"
    return "lo"


def load_data() -> dict[str, Any]:
    data: dict[str, Any] = {"run": None, "signals": [], "db": {}, "reputation": []}
    if SIGNALS_JSON.exists():
        try:
            payload = json.loads(SIGNALS_JSON.read_text(encoding="utf-8"))
            data["run"] = payload.get("run")
            data["signals"] = payload.get("top_signals", [])
        except (json.JSONDecodeError, OSError):
            pass
    if DB_PATH.exists():
        try:
            conn = sqlite3.connect(str(DB_PATH))
            conn.row_factory = sqlite3.Row
            data["db"] = {
                "total": conn.execute("SELECT COUNT(*) c FROM signals").fetchone()["c"],
                "alertas": conn.execute(
                    "SELECT COUNT(*) c FROM signals WHERE alerted = 1"
                ).fetchone()["c"],
                "ciclos": conn.execute("SELECT COUNT(*) c FROM runs").fetchone()["c"],
            }
            try:
                data["reputation"] = [
                    {
                        "provider": r["provider"],
                        "conf": round(
                            float(r["alpha"]) / (float(r["alpha"]) + float(r["beta"])), 3
                        ),
                        "a": float(r["alpha"]),
                        "b": float(r["beta"]),
                    }
                    for r in conn.execute(
                        "SELECT provider, alpha, beta FROM provider_reputation "
                        "ORDER BY alpha / (alpha + beta) DESC"
                    )
                ]
            except sqlite3.Error:
                pass
            conn.close()
        except sqlite3.Error:
            pass
    return data


def render() -> str:
    data = load_data()
    run = data["run"] or {}
    db = data["db"]
    parts: list[str] = []

    # ---- tarjetas ----
    parts.append('<div class="cards">')
    parts.append(
        f'<div class="card"><div class="k">Última actualización (UTC)</div>'
        f'<div class="v" style="font-size:16px">{run.get("finished_at", "—")}</div></div>'
    )
    parts.append(
        f'<div class="card"><div class="k">Señales en ciclo</div>'
        f'<div class="v">{run.get("fetched_count", "—")}</div></div>'
    )
    parts.append(
        f'<div class="card"><div class="k">Nuevas</div>'
        f'<div class="v">{run.get("new_count", "—")}</div></div>'
    )
    parts.append(
        f'<div class="card"><div class="k">Alertas (≥68)</div>'
        f'<div class="v" style="color:var(--amber)">{run.get("alert_count", db.get("alertas", "—"))}</div></div>'
    )
    parts.append(
        f'<div class="card"><div class="k">Memoria total</div>'
        f'<div class="v">{db.get("total", "—")}</div></div>'
    )
    parts.append(
        f'<div class="card"><div class="k">Ciclos ejecutados</div>'
        f'<div class="v">{db.get("ciclos", "—")}</div></div>'
    )
    parts.append("</div>")

    errors = run.get("errors") or []
    if errors:
        parts.append(
            '<div class="empty" style="border-color:var(--red);color:var(--red)">'
            + "⚠️ "
            + " · ".join(str(e) for e in errors[:5])
            + "</div>"
        )

    drift = run.get("concept_drift") or {}
    if drift.get("enabled") and drift.get("detected"):
        parts.append(
            '<div class="empty" style="border-color:var(--amber);color:var(--amber)">'
            f"⚠️ <strong>Concept Drift detectado</strong> — la distribución del mercado cambió "
            f"(media del ciclo {drift.get('cycle_mean')}, detección #{drift.get('drift_count', 1)})"
            "</div>"
        )
    evo = run.get("keyword_evolution") or {}
    if evo.get("enabled"):
        parts.append(
            f'<div class="tag" style="margin:8px 0">🧬 Evolución de keywords: '
            f'{evo.get("promoted", 0)} promovidas · {evo.get("pruned", 0)} podadas · '
            f'{evo.get("tracked", 0)} en seguimiento</div>'
        )

    # ---- ranking ----
    parts.append("<h2> ranking de oportunidades (0–100) </h2>".strip())
    signals = data["signals"]
    if not signals:
        parts.append(
            '<div class="empty">Aún no hay señales. Ejecuta <code>python3 brain.py --once</code> '
            'o usa la herramienta <code>run_cycle</code> del servidor MCP.</div>'
        )
    else:
        parts.append("<table><thead><tr><th>#</th><th>Score</th><th>Fuente</th>"
                     "<th>Señal / Oportunidad</th><th>Desglose T/R/C/L/P</th><th>Consenso LLM</th></tr></thead><tbody>")
        for i, s in enumerate(signals[:25], 1):
            score = float(s.get("score", 0))
            cls = _score_class(score)
            bd = s.get("breakdown", {})
            bd_str = (
                f"{bd.get('traction', 0):.0f}/{bd.get('recency', 0):.0f}/"
                f"{bd.get('commercial', 0):.0f}/{bd.get('local_boost', 0):.0f}/{bd.get('penalty', 0):.0f}"
            )
            title = str(s.get("title", "")).replace("<", "&lt;").replace(">", "&gt;")
            url = s.get("url") or ""
            link = f'<a href="{url}" target="_blank" rel="noopener">{title}</a>' if url else title
            arb = s.get("arbitration") or {}
            cons = (
                f"{arb.get('consensus_score'):.0f} ({arb.get('vote_count', 0)} votos)"
                if arb.get("consensus_score") is not None
                else "—"
            )
            parts.append(
                f"<tr><td class='tag'>{i}</td>"
                f"<td class='score {cls}'>{score:.1f}</td>"
                f"<td><span class='src'>{s.get('source','')}</span></td>"
                f"<td>{link}<div class='tag'>{str(s.get('summary',''))[:140]}</div></td>"
                f"<td class='bd'>{bd_str}</td><td>{cons}</td></tr>"
            )
        parts.append("</tbody></table>")

    # ---- reputación ----
    rep = data["reputation"]
    parts.append("<h2> reputación de los LLM (β aprendida entre ciclos) </h2>".strip())
    if rep:
        parts.append(
            "<table><thead><tr><th>Proveedor</th><th>Confianza</th><th>Éxitos α</th>"
            "<th>Fallos β</th></tr></thead><tbody>"
        )
        for r in rep:
            pct = r["conf"] * 100
            parts.append(
                f"<tr><td><span class='src'>{r['provider']}</span></td>"
                f"<td class='score {_score_class(pct)}'>{pct:.1f}%</td>"
                f"<td>{r['a']:.0f}</td><td>{r['b']:.0f}</td></tr>"
            )
        parts.append("</tbody></table>")
    else:
        parts.append(
            '<div class="empty">Sin votos LLM todavía — cuando agregues las keys en '
            "<code>SECRETS.env</code>, el arbitraje empezará a aprender.</div>"
        )

    return PAGE.replace("__CONTENT__", "\n".join(parts))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            body = render().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/api/status":
            body = json.dumps(load_data(), ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/report.md" and REPORT_MD.exists():
            body = REPORT_MD.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/markdown; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404, "Not found")

    def log_message(self, fmt: str, *args: Any) -> None:
        sys_stderr = __import__("sys").stderr
        print(f"[dashboard] {self.address_string()} {fmt % args}", file=sys_stderr)


def main() -> int:
    port = int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"[dashboard] http://0.0.0.0:{port}  (Ctrl+C para parar)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
