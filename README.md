# 🧠 Opportunity Brain — Cerebro Investigador 24/7 (costo $0)

Motor autónomo en **Python open source** (única regla de stack: **todo debe ser open source** —
sin vendor lock-in, sin APIs de pago, sin librerías propietarias) que vigila tendencias y
oportunidades en tiempo real desde **GitHub**, **Hugging Face**, **Hacker News**,
**Google Trends (CR/US)** y **feeds RSS**, las puntúa matemáticamente (0–100),
las deduplica en **SQLite**, arbitra las mejores con **LLMs gratuitos en la nube**
y emite reportes + alertas por webhook. Diseñado para vivir **24/7 gratis en la nube**
y, cuando esté perfecto, migrar a tu PC.

```
GitHub Actions 24/7 gratis  (o loop local: 5m / 1h / daemon)
        │
        ▼
Recolectores públicos (sin API key)
  ├─ GitHub Search API (repos en alza)
  ├─ Hugging Face Hub API (modelos & Spaces trending)
  ├─ Hacker News Algolia API (últimas 24h)
  └─ RSS: Google Trends CR/US + Delfino CR
        │
        ▼
Scorer cuantitativo determinístico (0–100) con word boundaries
  (tracción 40 + recencia 25 + intención comercial 25 + boost CR 10 − ruido 20)
        │
        ▼
Arbitraje multi-modelo gratis (OpenRouter / Groq / Gemini / Cloudflare Workers AI)
        │
        ▼
SQLite deduplicado (data/brain.db)
        │
        ├─▶ Reportes (reports/latest_report.md + latest_signals.json)
        └─▶ Webhook opcional (Discord / Slack)
```

---

## ⚠️ REGLA DE ORO — Archivo seguro de tokens

> **Todos los tokens viven en [`SECRETS.env`](SECRETS.env)** — un solo archivo para
> que nunca se olvide ninguno. Está en `.gitignore`: **jamás se sube a GitHub**.
>
> - **Local:** `brain.py` lo carga solo al arrancar (las variables reales del
>   entorno siempre tienen prioridad, y los placeholders `PEGA_AQUI_...` se ignoran).
> - **Nube:** copia los valores a *Settings → Secrets and variables → Actions* de
>   GitHub (los nombres de clave son idénticos).
> - Cada token trae su enlace de creación **gratis** y su casilla de estado `[ ]/[x]`.

---

## Arranque rápido (local)

```bash
# 1) Prueba offline con datos de ejemplo (0 red, 0 keys)
python3 brain.py --once --dry-run-fixture

# 2) Ciclo real (GitHub + HF + HN + RSS — no necesita ninguna key)
python3 brain.py --once

# 3) Escaneo continuo local
python3 brain.py --duration-minutes 15 --interval-minutes 5   # 15 min
python3 brain.py --duration-minutes 60 --interval-minutes 15  # 1 hora
python3 brain.py --daemon --interval-minutes 15               # 24/7 local
```

## Pruebas

```bash
python3 -m unittest test_brain.py -v   # 7/7 OK
```

Cubre: parsing RSS de Google Trends, scorer con word boundaries (falsos positivos de
`"cr"` eliminados), extracción de JSON con fences markdown, consenso LLM multi-voto,
deduplicación + reportes, y la carga segura de `SECRETS.env`.

---

## Despliegue 24/7 gratis en la nube (GitHub Actions)

1. Crea el repo en GitHub y sube esta carpeta (`brain.py`, `config.json`,
   `.github/workflows/brain_24_7.yml`, `SECRETS.env` **NO** — ya está ignorado).
2. Elige tu modo (ver `FREE_TIERS.md` para el detalle con fuentes):
   - **Público** → `cron: '*/15 * * * *'` = escaneo cada 15 min, **ilimitado y gratis**.
   - **Privado** → `cron: '0 * * * *'` (horario) = ~720 min/mes, dentro de los
     2,000 min gratis del plan Free.
3. Agrega los secretos en *Settings → Secrets and variables → Actions*
   (nombres exactos los tienes en `SECRETS.env`):
   `OPENROUTER_API_KEY`, `GROQ_API_KEY`, `GEMINI_API_KEY`,
   `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN`, `HF_TOKEN`,
   `ALERT_WEBHOOK_URL`.
   - `GITHUB_TOKEN` lo inyecta GitHub solo.
   - **Sin secretos también funciona**: solo se desactiva el arbitraje LLM opcional.
4. El workflow sube cada corrida: reportes como *artifact* (14 días) y hace commit de
   `data/brain.db` + `reports/` para persistir el estado (con `[skip ci]` para no
   auto-dispararse).

---

## Configuración (`config.json`)

| Campo | Qué controla |
| --- | --- |
| `github_queries` / `hn_queries` / `rss_feeds` | Qué busca el cerebro |
| `commercial_keywords.high_intent` | Palabras que suman intención comercial |
| `commercial_keywords.costa_rica` | Palabras que suman boost local CR/LatAm |
| `commercial_keywords.noise_penalty` | Palabras que restan (listas, memes, dotfiles) |
| `alert_threshold` (68.0) | Puntaje mínimo para alertar |
| `llm_arbitration.*` | Modelos gratis y cupos del arbitraje |

---

## Roadmap (visión: tu cerebro, sin dueño empresarial)

- [x] Recolectores públicos + scorer determinístico + SQLite + reportes
- [x] Arbitraje multi-modelo gratuito con consenso ponderado por reputación
- [x] Nube 24/7 gratis (GitHub Actions) + archivo seguro `SECRETS.env`
- [x] **Servidor MCP** — el cerebro como herramienta para cualquier cliente IA
      (Claude Desktop, Cursor, agentes propios): `python3 mcp_server.py`
- [x] **Dashboard web** — estado vivo desde cualquier navegador: `python3 dashboard.py`
      → `http://localhost:8080` (auto-refresh cada 60 s)
- [x] **P1 — Tres mejoras del compendio Grok+Gravity** (commit de esta fase):
      - **Guardián de fatiga de alertas** — tope por ciclo/fuente + rotación (no quema tu atención)
      - **Concept Drift (Page-Hinkley bilateral)** — detecta cuando el mercado cambió de onda
      - **Evolución de keywords** — el scorer aprende solo: promueve palabras que generan
        alertas y poda las que nunca puntúan (genoma persistido en `brain.db`)
- [ ] **Memoria RAG** de mejora propia (el cerebro aprende de sus ciclos anteriores)
- [ ] **Modo PC local**: cuando la nube esté perfecta, migrar el daemon a tu máquina

## Servidor MCP (el cerebro como herramienta)

```bash
python3 mcp_server.py   # stdio JSON-RPC, sin dependencias
```

Herramientas expuestas: `brain_status`, `top_signals`, `search_signals`
(memoria del cerebro), `latest_report` y `run_cycle`.

Config en Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "opportunity-brain": {
      "command": "python3",
      "args": ["/ruta/a/opportunity-brain/mcp_server.py"]
    }
  }
}
```

## Dashboard web

```bash
python3 dashboard.py          # http://localhost:8080
PORT=9000 python3 dashboard.py
```

Ranking de señales, contadores del último ciclo, reputación de los LLM y
enlace al reporte Markdown — auto-actualización cada 60 segundos.

*Investigación completa de tiers gratis con fuentes: [FREE_TIERS.md](FREE_TIERS.md).*
