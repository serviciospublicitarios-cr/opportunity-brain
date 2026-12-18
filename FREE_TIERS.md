# FREE_TIERS.md — Cómo el Cerebro Investigador corre 100% GRATIS (verificado dic. 2026)

> Investigación propia con fuentes verificadas en **diciembre 2026**. Resumen ejecutivo:
> **costo total del sistema = $0/mes** con repositorio **público** en GitHub (minutos ilimitados)
> y las 4 fuentes de recolección sin ninguna API key. Los LLM de arbitraje son opcionales y
> todos tienen capa gratuita sin tarjeta de crédito.

---

## 1. Cómplice principal: GitHub Actions (la nube 24/7)

| Escenario | Costo | Límite real |
| --- | --- | --- |
| Repo **público** + runners estándar | **$0, ilimitado** | "Use of the standard GitHub-hosted runners is free and unlimited on public repositories" [3] |
| Repo **privado** (plan Free) | **$0** hasta agotar la cuota | $12/mes de cómputo incluido = **2,000 minutos Linux** ($0.006/min) [1][2][3] |
| Sin tarjeta de crédito | OK | Si no hay método de pago, el uso **se bloquea** al agotar la cuota (no genera factura) [2][4] |

Notas importantes verificadas:
- Desde el **28 oct 2026** GitHub expresa la cuota en dólares ($12 Free / $18 Pro-Team / $300 Enterprise), equivalente a 2,000 min Linux [3].
- Nuestro workflow con `cron: '0 * * * *'` (horario) en repo **privado** usa ~720 ejecuciones/mes × ~1–2 min ≈ 720–1,440 min → **cabe holgado en 2,000 min gratis** [1].
- En repo **público** podemos subir a `cron: '*/15 * * * *'` (cada 15 min) sin costo alguno [3].
- El `cron` de GitHub es *best-effort* (puede retrasarse minutos en horas pico); mínimo permitido: 5 minutos.
- En repos públicos, GitHub **pausa** workflows programados tras 60 días sin commits — nuestro workflow hace commit de `reports/` y `data/brain.db` cada corrida, así que nunca queda inactivo.
- Cada job se redondea al minuto entero; un ciclo de ~1 min = 1 minuto de cuota [2].

**Veredicto: repo público = 24/7 gratis e ilimitado. Repo privado = gratis con cron horario.**

---

## 2. Fuentes de recolección (0 API keys, 0 costo)

| Fuente | ¿Key? | Límite usado por nosotros |
| --- | --- | --- |
| GitHub Search API | No (opcional `GITHUB_TOKEN` para subir de 10 → 30 req/min) | 5 consultas × 1 req = 5 req/ciclo |
| Hugging Face Hub API | No (`HF_TOKEN` opcional para mayor cuota) | 2 req/ciclo |
| Hacker News Algolia API | No — pública, sin key | 4 req/ciclo |
| RSS (Google Trends CR/US, Delfino CR) | No | 3 req/ciclo |

Total ≈ **14 peticiones por ciclo**, muy por debajo de cualquier límite.

---

## 3. Arbitraje multi-modelo LLM (opcional, todos gratis sin tarjeta)

El cerebro funciona **sin ninguna key** (el arbitraje se salta). Con keys, votan solo las
top señales (`max_candidates_per_cycle: 5`), así que el consumo real es mínimo.

| Proveedor | Modelo(s) gratis vigentes | Límites gratis verificados | Tarjeta | Fuente |
| --- | --- | --- | --- | --- |
| **Groq** | `openai/gpt-oss-120b`, `openai/gpt-oss-20b`, `qwen3.8-27b` | **30 RPM, 1,000 req/día, 8K tokens/min, 200K tokens/día** por modelo | No | [1][2][3] |
| **OpenRouter** | modelos `:free` (19 disponibles: Nemotron 3, Gemma 4, etc.) + `openrouter/free` | **20 RPM, 50 req/día** (→ 1,000/día tras comprar $10 de créditos alguna vez) | No | [1][2][3][4] |
| **Google Gemini** | `gemini-3.5-flash-lite` (nuestro) está en la capa gratis, junto a Gemini 3.8/3.6 Flash | Límites por proyecto visibles en AI Studio; reset 00:00 Pacific | No | [1][2][3] |
| **Cloudflare Workers AI** | `@cf/openai/gpt-oss-20b` (confirmado vigente) | **10,000 neurons/día gratis**, reset 00:00 UTC; ≈379 req/día con gpt-oss-20b | No | [1][3][4] |

Advertencias verificadas:
- OpenRouter: usa **solo** modelos `:free` (si en el fallback hay un modelo de pago, se cobra) [1]. Un saldo negativo bloquea los `:free` con error 402 [1]. Los modelos `:free` rotan: los que eran gratis en junio 2026 ya no lo son en diciembre [4] — por eso el cerebro **tolera fallos y sigue** con los demás votos.
- Gemini free tier: el contenido **se usa para mejorar productos de Google** — no enviar datos sensibles en el prompt [1][2]. Nuestros prompts son solo señales públicas.
- Cloudflare: algunos modelos requieren plan de pago (removieron 24 modelos del free en nov 2026) [4] — por eso apuntamos a `gpt-oss-20b`, confirmado en la tabla de precios actual [3][4].
- Groq: límites **por organización**; los tokens en caché no cuentan [1].

**Matemática del arbitraje:** 5 candidatos × 4 proveedores = 20 llamadas teóricas por ciclo.
A 1 ciclo/hora: ~480 llamadas/día *máximo*, muy por debajo de 1,000/día de Groq y usando
25/día de las 50 de OpenRouter. **Costo: $0.**

---

## 4. Alertas webhook

- **Discord**: webhooks de servidor = gratis, sin límite práctico para nuestro volumen.
- **Slack**: Incoming Webhooks gratis en apps de trabajo.

---

## 5. Presupuesto final

| Componente | Costo |
| --- | --- |
| Nube 24/7 (GitHub Actions, repo público) | $0 (ilimitado) |
| Recolección (GitHub/HF/HN/RSS) | $0 |
| Arbitraje LLM (Groq + OpenRouter + Gemini + Cloudflare) | $0 |
| SQLite local + reportes | $0 |
| Alertas Discord/Slack | $0 |
| **TOTAL** | **$0/mes** |

---

## Fuentes (verificadas 18 dic 2026)

[1]: https://startupcredits.fyi/blog/free-llm-api/ — "Free LLM APIs (December 2026): 21 free AI APIs, limits checked"
[2]: https://flatkey.ai/blog/free-llm-apis-2026 — "Free LLM API (2026): 10 Options With Real Limits" (17 dic 2026)
[3]: https://klymentiev.com/blog/free-llm-api — "Free LLM APIs 2026: No Credit Card, Tested Every Night" (16 dic 2026)
[4]: https://superci.dev/blog/github-actions-free-minutes — "GitHub Actions free limits: minutes for each plan in 2026" (27 nov 2026) + https://dev.to/kalemi/is-github-actions-free-9g0 + https://cicdcalculator.com/github-actions-free-tier
[5]: https://developers.cloudflare.com/workers-ai/platform/pricing/ — "Pricing · Cloudflare Workers AI docs" (12 nov 2026)
[6]: https://imisofts.com/blog/cloudflare-workers-ai-pricing/ — "Cloudflare Workers AI Pricing: 10,000 Free Neurons a Day" (25 nov 2026)
[7]: https://metarix.io/free-llm-api — "Free LLM APIs in 2026" (15 dic 2026)
[8]: https://aiforgeguide.com/free-llm-api-free-tier/ — "Free LLM API 2026: Free Tier Providers and Real Limits" (7 dic 2026)
