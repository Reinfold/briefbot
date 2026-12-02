# BriefBot — a research brief agent on OpenMinion 0.1

A small, working agent for **Cortensor Hackathon #5**. Given a topic, BriefBot
searches the web, fetches the best sources, and writes a short, sourced
research brief as Markdown — with every claim tied to a tool result, never
invented by the model.

> **Honest status (1 Dec 2026):** the agent, tools, tests and local-model
> setup all work, and real model-backed runs were done — but the full
> 3-step chain does not yet complete cleanly with the small local model
> (qwen2.5:1.5b): it skips/repeats tools and mixes facts. See
> `examples/README.md` for the real run and exactly what went wrong.
>
> **OpenRouter update (1 Dec 2026):** the builder made a free OpenRouter key
> (stored in Muse's Secure Vault, never in this repo). A local proxy
> (`proxy.py`) forwards OpenMinion's calls to OpenRouter with a fresh
> surrogate per request — no key anywhere in code or config. Attempts
> 2-4 stalled (SDK re-sent the same request every ~2-5 min, then died
> with `ReadTimeout`) — that turned out to be a BUG IN OUR PROXY, not
> the SDK: it streamed responses with no `Content-Length`, so the
> client's HTTP reader waited for end-of-body until the provider
> timeout. Fixed in `proxy.py` (`_relay` now buffers the body and
> sends `Content-Length`); a timed curl went from hanging 20 s to
> answering in 0.9 s. Attempt 5 (topic "What is the Rust programming
> language?", model `nvidia/nemotron-3-ultra-550b-a55b:free`, cost $0)
> then ran CLEAN in ~5.5 min: real search (8 results), 3 sources
> fetched with accurate summaries, brief saved to
> `briefs/what-is-the-rust-programming-language.md` (verified: every
> claim traces to a fetched page). Only the validated JSON brief is
> missing — the run hit OpenRouter's free daily limit (50 requests/day,
> shared across free models) on the final follow-up call. The limit
> resets 2 Dec 00:00 UTC (08:00 WITA); re-run then and the JSON should
> complete. See "Building Blocks Tested" and "What We Learned" below.
>
> **TokenHarbor update (1 Dec 2026): DONE — full clean end-to-end run.**
> the builder had a TokenHarbor key (stored in Muse's Secure Vault as
> `custom.tokenharbor`, never in this repo). Same proxy pattern as
> OpenRouter: `proxy_tokenharbor.py` (port 18081) forwards OpenMinion's
> calls to `https://tokenharbor.ai/v1` with a fresh surrogate per request.
> Model `deepseek-v4.1-flash:free`, cost $0 — free-models consent was
> already on in the dashboard, no 403. Topic "What is the Python
> programming language?" ran clean in ~5 min: real search (8 results),
> 3 sources fetched, brief saved to
> `briefs/what-is-the-python-programming-language.md`, AND the validated
> JSON brief saved to
> `briefs/what-is-the-python-programming-language.json` (6 findings, 3
> open questions, re-validated against the pydantic `Brief` model).
> Every claim traces to a fetched page. One honest gap: the Wikipedia
> fetch failed with an HTTP error on both attempts, so the brief flags
> the missing definition/creator facts as open questions instead of
> inventing them. Log: `runs/tokenharbor-run-python.log`. The
> OpenRouter config is backed up at
> `.openminion/agents.json.openrouter-bak`; the live config now points
> at the TokenHarbor proxy. Both proxies are running (OpenRouter on
> 18080, TokenHarbor on 18081).

## The workflow

```
topic
  -> Phase 1 search_web  (Bing HTML + Wikipedia opensearch, no API key)
  -> Phase 2 fetch_page  (2-3 best sources, text only; Wikipedia via REST summary API)
  -> Phase 3 save_brief  (writes briefs/<topic>.md — approval required)
  -> JSON brief          (pydantic-validated, saved as briefs/<topic>.json)
```

Three single-tool phases, one `Agent.run` per phase — the small local
model cannot follow a multi-tool plan in a single run (it re-searches
forever and never fetches), so each phase gets exactly one tool and the
prompts carry the data between phases. Tools log their calls AND results
to `briefs/tool-trace.jsonl`; the orchestrator reads results back from
the trace because the model often fails to echo them. If the model skips
a tool, the phase retries once, then the orchestrator calls the same
tool function directly (documented fallback — the search/fetch is real,
only the invocation path differs).

The model reasons over facts the tools collected; the tools have offline
regression tests (`test_tools.py`).

## Setup

Requirements: Python 3.11+, Ollama running locally (no API key, no paid
account). Any OpenAI-compatible provider works by changing the OpenMinion
config instead (`openminion setup --provider openrouter --model <id>`).

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 1. Ollama. The binary lives in ollama-bin/ INSIDE this repo because a
#    VM restart wipes /usr/local/bin (learned the hard way). If the
#    server is not running:
#      OLLAMA_MODELS=$PWD/ollama-models OLLAMA_KEEP_ALIVE=1h \
#        ./ollama-bin/bin/ollama serve
#    (models are kept in ollama-models/ so they survive restarts too)

# 2. Get a small local model (Ollama's registry is blocked from some
#    networks — if `ollama pull` fails with a TLS error, download the
#    GGUF directly and create the model from the file):
curl -L -o models/qwen2.5-1.5b-instruct-q4_k_m.gguf \
  https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf
OLLAMA_MODELS=$PWD/ollama-models ./ollama-bin/bin/ollama create qwen2.5:1.5b -f Modelfile

# 3. Point OpenMinion at the local model:
.venv/bin/openminion setup --provider ollama --model qwen2.5:1.5b --agent briefbot --no-focus
#    Then raise the timeouts in .openminion/agents.json for a slow CPU
#    model (chat_turn_timeout_seconds 90 -> 1800, ollama provider
#    timeout_seconds 60 -> 900) and disable auto fact extraction
#    ("brain": {"auto_fact_extraction": {"enabled": false}}) — see NOTES.md.

# 4. Run the offline tests (no model needed):
.venv/bin/python -m unittest test_tools -v   # 5 tests, all pass
```

**Environment quirk — proxy vars.** Run BriefBot with the proxy vars
KEPT but `no_proxy` sanitized, or the run breaks both ways:

```bash
env no_proxy=localhost,127.0.0.1 NO_PROXY=localhost,127.0.0.1 \
  .venv/bin/python briefbot.py "Go programming language" --auto-approve --agent briefbot
```

Why: OpenMinion's httpx client crashes on the VM's `NO_PROXY` (it
contains `[::1]`, which httpx cannot parse as a URL pattern), but
unsetting the proxy vars entirely makes the tools' HTTPS fail
(`SSL: WRONG_VERSION_NUMBER` — direct egress is blocked, traffic must
go through the proxy).

## Hosted free models (OpenRouter / TokenHarbor) via local proxy

The clean end-to-end runs used a capable hosted model instead of the
small local one — free, no card, no payment. OpenMinion cannot hold a
key that lives in a secrets vault, so a ~200-line stdlib proxy on
localhost receives OpenMinion's OpenAI-compatible requests, swaps in
the real key per request, and forwards to the provider. **No key ever
appears in code, config, or logs** — the config carries only the
placeholder `"via-local-proxy"`.

```bash
# 1. Get a free key: OpenRouter (openrouter.ai, free account) or
#    TokenHarbor (tokenharbor.ai/dashboard/api-keys). Keep it in your
#    own secrets store — never paste it into any file here.
#    TokenHarbor free models need the free-models consent switched on
#    in the dashboard first (a 403 free_models_disabled means it is off).

# 2. Start the proxy for your provider. As shipped, the proxy gets the
#    key from Muse's Secure Vault (a per-request surrogate via authd) —
#    that is how WE run it, and it is why no key ever touches disk here.
#    If you are not running under Muse, replace the surrogate step with
#    your own key: the public copies of proxy.py / proxy_tokenharbor.py
#    already do this — they try the Vault surrogate first and fall back
#    to OPENROUTER_API_KEY / TOKENHARBOR_API_KEY from the environment.
#    Either way, never commit a key to the repo.
python3 proxy_tokenharbor.py            # TokenHarbor -> http://127.0.0.1:18081
# python3 proxy.py                      # OpenRouter  -> http://127.0.0.1:18080

# 3. Point OpenMinion at the proxy. In .openminion/agents.json the
#    provider-level and agent-level base_url are both the proxy URL,
#    api_key is "via-local-proxy", and the model is a free one:
#      TokenHarbor: deepseek-v4.1-flash:free  (also free: deepseek-v4-flash:free,
#                   mimo-v2.5:free, mimo-v2.6-flash:free)
#      OpenRouter:  nvidia/nemotron-3-ultra-550b-a55b:free
#    (OpenRouter free tier is 50 requests/day, shared across free models.)

# 4. Run exactly as above, with the same env quirk:
env no_proxy=localhost,127.0.0.1 NO_PROXY=localhost,127.0.0.1 \
  .venv/bin/python -u briefbot.py "What is the Python programming language?" --auto-approve --agent briefbot
```

A full run with a hosted free model takes ~5 minutes and completes
all three phases plus the validated JSON brief. See the verified runs
in `briefs/what-is-the-python-programming-language.md` (+ `.json`) and
`briefs/what-is-the-rust-programming-language.md`.

## Run

```bash
env no_proxy=localhost,127.0.0.1 NO_PROXY=localhost,127.0.0.1 \
  .venv/bin/python -u briefbot.py "What is the Cortensor Hackathon #5?" --auto-approve --agent briefbot
```

You will be asked to approve the `save_brief` write (`[y/N]`) unless
`--auto-approve` is passed — it is the only write in the workflow and
is marked `dangerous=True` in OpenMinion. A full run with the local
1.5B model takes 20-40 minutes on a CPU-only VM; runs print their
progress per phase and a `briefs/tool-trace.jsonl` of every tool call.

## Example

See `examples/` — a real run ("Go programming language", 1 Dec 2026)
with an honest note about what the agent did and did not do.

## OpenMinion SDK workflow (short version)

`Agent` is constructed with `instructions`, a list of `@tool` functions
and a `session_id`. `agent.run(prompt, approval_callback=...)` executes
the turn: the model calls tools, the runtime routes any `dangerous`
tool through the approval callback, and the final reply is returned as
text. Two things the SDK does differently from what you might expect:

- **`output_type` and tools are mutually exclusive** in the Ollama
  adapter: with `output_type` set, the adapter sends `format` and NO
  tools (schema-only mode). So BriefBot does NOT pass `output_type`;
  the JSON schema hint lives in the instructions and `main()` parses +
  validates the reply JSON with pydantic (`parse_brief_json`).
- **`forced_tools` does not work for custom `@tool` functions**: the
  SDK only builds forced commands for its built-in tool families
  (time/weather/location/…), and returns None for custom tools — so
  forcing silently does nothing. Tool use has to be won through the
  instructions and a plain task prompt.

Sessions persist under the OpenMinion runtime; each phase uses its own
session id (`briefbot-<slug>-search|fetch|write`), so runs are
inspectable and resumable per phase.

## Building Blocks Tested

| Block | Used | Result |
| --- | --- | --- |
| Agent execution + tools | `Agent`, `@tool` (3 tools), 3 single-tool phases | Works: tool calls proven with a marker test (tool returned "ready (code ZX-9981)", answer contained ZX-9981). But the 1.5B model skips/repeats tools; retries + direct-call fallback + trace-result capture compensate. |
| Permissions / approval | `save_brief` `dangerous=True`, approval callback | Works: phase 3 called `save_brief`, approval callback fired, file written. Read-only tools run without prompting. |
| Structured output | pydantic `Brief`, parsed + validated locally (NOT `output_type`) | Works for single-call answers; full-chain JSON not yet produced because phase 3 looped on save instead of replying. |
| Sessions | stable `session_id` per topic + phase | Works: sessions persist; resuming a session continues its history (a stale session can confuse a re-run — use a fresh topic or clear sessions). |
| Memory (auto fact extraction) | disabled via `"brain": {"auto_fact_extraction": {"enabled": false}}` in `.openminion/agents.json` | Config validates; removes one extra LLM call per turn. |
| Provider switching | Ollama local (qwen2.5:1.5b); OpenRouter free tier via local proxy (`proxy.py`, `nvidia/nemotron-3-ultra-550b-a55b:free`, cost $0); TokenHarbor free tier via local proxy (`proxy_tokenharbor.py`, port 18081, `deepseek-v4.1-flash:free`, cost $0) | Ollama works. OpenRouter works end-to-end after the proxy `Content-Length` fix (see "What We Learned" 7): attempt 5 ran clean in ~5.5 min — search, 3 fetches, brief saved. Only the validated JSON is missing, blocked by OpenRouter's free daily limit (50/day, resets 2 Dec 00:00 UTC). TokenHarbor works end-to-end too, same proxy pattern: the Python run (1 Dec 2026, `runs/tokenharbor-run-python.log`) completed the FULL chain in ~5 min — search, 3 fetches, brief saved AND validated JSON saved (6 findings, 3 open questions). Free-models consent was already on; no 403, no payment. |
| Search backends | Bing HTML + Wikipedia opensearch | Work keyless; DuckDuckGo/Mojeek/Qwant/Yahoo all blocked here. |

## What We Learned

1. **A 1.5B local model is too weak for a multi-step agentic loop.**
   It answers from memory, skips tools, repeats the same tool call,
   and mixes facts (e.g. describing "Go!" the logic language inside a
   Go brief). Single-tool phases + retries + fallbacks get the tools
   to fire, but the outputs stay low-quality. A capable hosted model
   is the real fix — a free OpenRouter key + a free model (e.g. the
   `nvidia/nemotron-3-ultra-550b-a55b:free` used by another Hackathon
   #5 builder) would make the same code run in seconds per call.
2. **Prompt shape decides whether tools are used at all.** A prompt
   that demands a JSON reply routes the decide phase straight to
   answering from memory. Plain task prompts + instructions win tool
   use.
3. **Small-model runs need long timeouts.** Default turn timeout is
   90 s; one SDK call costs ~2-3 min of prompt eval alone on CPU
   (~30 tok/s prompt eval, ~3 tok/s generation). We raised turn
   timeout to 1800 s and provider timeout to 900 s.
4. **Do not put the Ollama binary or models outside the repo.**
   A VM restart wiped `/usr/local/bin/ollama` and the default model
   store. Everything now lives under this project
   (`ollama-bin/`, `ollama-models/`, `models/`).
5. **Reportable SDK bugs (feedback for the $250 bounties):**
   `httpx.Client(trust_env=True)` crashes on a `NO_PROXY` containing
   `[::1]`; `forced_tools` silently does nothing for custom tools;
   `output_type` silently drops tools on the Ollama adapter.
6. **OpenRouter without a readable key is doable — a local proxy works.**
   The key lives in Muse's Secure Vault and is never readable, so
   OpenMinion can't carry it. A ~200-line stdlib proxy on localhost
   (`proxy.py`) receives OpenMinion's OpenAI-compatible requests,
   swaps in a fresh surrogate per request (authd), and forwards to
   `https://openrouter.ai/api/v1`. Three adapter bugs found on the way:
   (a) the OpenRouter adapter's `_resolve_api_key` reads only
   `config.api_key`, never the env var — a placeholder in config fixes
   it; (b) per-connection `provider_config_overrides.base_url` only
   applies when a run explicitly selects that connection — the Agent
   path needs the AGENT-level override; (c) the proxy must force
   `Accept-Encoding: identity`, or OpenRouter gzips the reply and the
   SDK fails to parse it and retries with ~5-minute backoffs.
7. **The "5-minute stall" was our proxy, not the SDK — always send
   `Content-Length`.** Attempts 2-4 with Nemotron stalled: the SDK
   re-sent the same request every ~2-5 min, then died with
   `PROVIDER_ERROR ... ReadTimeout`. We chased the SDK's brain/decide
   code for hours (the retry message "Your previous unified entry
   response was invalid" is real, but it is just the generic retry
   feedback after a failed entry call). The actual cause: `proxy.py`
   streamed upstream bytes with NO `Content-Length` and no chunked
   encoding on an HTTP/1.1 keep-alive connection, so the client's HTTP
   reader could not tell where the body ended and waited for
   end-of-body until the provider timeout (300 s, then 120 s) — the
   proxy log's "2-3 s" only measured the write, not the client's read.
   Proof: a plain curl to the proxy hung the full 20 s `--max-time`;
   the one tool execution in attempt 2 happened one second after a
   proxy restart closed the sockets mid-read. Fix: `_relay` buffers
   the whole body and sends `Content-Length` (see the comment there).
   After the fix a timed curl answers in 0.9 s and attempt 5 ran
   clean in ~5.5 min. Lesson: when a proxy relays HTTP, framing
   (Content-Length or chunked) is not optional — a missing length
   looks exactly like a slow/broken provider.
8. **OpenRouter's free tier is 50 requests/day, shared across free
   models, resetting 00:00 UTC.** Attempts 2-4's retry loops plus
   curl tests burned the day's allowance; attempt 5 hit
   `429 free-models-per-day` (`X-RateLimit-Remaining: 0`,
   reset `1796169600000` = 2 Dec 00:00 UTC) on its final call. A
   different free model (Gemma) 429s identically — the limit is
   account-wide, not per-model. Never pay to raise it; just re-run
   after the reset, and keep retry loops tight so a stall cannot eat
   the whole day's budget again.
9. **Bing is useless for niche topics.** "Cortensor Hackathon #5"
   returns Microsoft filler pages; query variants return unrelated
   junk (ZIP codes, clothing, BandLab). The tool works as designed —
   the search engine has almost no results for the query (one
   `b_algo` block in the raw page). A demo topic must be well-indexed
   (Go/Rust/Python work); a niche topic needs a different search
   backend or a known-source fallback.
10. **TokenHarbor is a second free OpenAI-compatible backend, same
    proxy pattern, and it finished the job OpenRouter's daily limit
    blocked.** `proxy_tokenharbor.py` is a copy of `proxy.py` with the
    upstream swapped to `https://tokenharbor.ai/v1`, the connector to
    `custom.tokenharbor`, and the port to 18081; the OpenMinion config
    just points its base_url at the new proxy and names the free model
    (`deepseek-v4.1-flash:free`). Free routes need the free-models
    consent switched on in the TokenHarbor dashboard — it was already
    on here (a 403 `free_models_disabled` would mean asking the builder to
    flip it, never working around it). The Python run (1 Dec 2026,
    ~5 min, cost $0) completed the full chain the OpenRouter run
    could not: search, 3 fetches, brief saved AND validated JSON saved
    (6 findings, 3 open questions, re-validated against pydantic
    `Brief`). Two honest behaviours worth noting: (a) the Wikipedia
    fetch failed with an HTTP error on both attempts and the model
    flagged the missing definition/creator facts as open questions
    instead of inventing them — the gap is in the brief, not hidden;
    (b) `grep` over the project finds no surrogate (`hsurr`) and no
    key pattern in any file or log — the Vault key never touched disk.

## What did not work (so far)

- **Ollama registry pull fails from this network.** `ollama pull` dies
  with `tls: first record does not look like a TLS handshake` (the
  egress proxy breaks Go's TLS client; `curl` works fine). Workaround:
  download the GGUF from Hugging Face with `curl` and `ollama create`
  from a Modelfile. The full Ollama bundle itself had to be
  re-downloaded after a restart from the GitHub release
  (`ollama-linux-amd64.tar.zst`, 1.65 GB) and decompressed with Python
  `zstandard` because the VM has no `zstd` and `apt-get update` hangs.
- **DuckDuckGo HTML/lite search is bot-gated here** (HTTP 202
  interstitial), Mojeek returns 403, Qwant API 403, Yahoo 500, SearXNG
  returns non-JSON. `search_web` therefore combines Bing HTML (works
  for common topics; returns filler for very niche queries) with
  Wikipedia opensearch (always works, structured JSON).
- **OpenRouter attempts 2-4 stalled and died — OUR PROXY's fault, not
  the SDK's (corrected 1 Dec 2026).** Attempt 2 (topic "What is the
  Cortensor Hackathon #5?", model `nvidia/nemotron-3-ultra-550b-a55b:free`,
  cost $0) died after ~26 min with `provider failed: PROVIDER_ERROR:
  ... ReadTimeout`; attempts 3-4 (Rust topic, hybrid then fallback
  strategy) stalled identically. The cause was `proxy.py` streaming
  responses with no `Content-Length` (see "What We Learned" 7); the
  SDK was fine the whole time — proven by direct adapter tests (native
  and fallback tool calls both resolve correctly) and by attempt 5
  running clean once the proxy was fixed. Logs:
  `runs/openrouter-run-attempt1-gzip-bug.log` (attempt 1),
  `runs/openrouter-run.log` (attempt 2),
  `runs/openrouter-run-rust.log` (attempt 3),
  `runs/openrouter-run-rust-fallback.log` (attempt 4).
- **OpenRouter free daily limit (50/day) blocks the final JSON.**
  Attempt 5 (`runs/openrouter-run-rust2.log`) ran clean through phases
  1-3 — search, 3 fetches, brief saved — then hit `429
  free-models-per-day` on the follow-up call that returns the validated
  JSON. Limit resets 2 Dec 00:00 UTC (08:00 WITA); re-run then. Do not
  pay for credits. (Resolved another way on 1 Dec 2026: the TokenHarbor
  run on the same code completed the full chain including the validated
  JSON — see "What We Learned" 10.)
- **Bing HTML scraping is fragile** — result blocks contain nested
  `<li>` elements, so regex parsing cuts blocks early. The parser uses
  `html.parser.HTMLParser` instead. For niche queries Bing returns
  filler, not results (see "What We Learned" 9).
- **Wikipedia HTML is mostly navigation chrome** (~6k chars before the
  article), which made the model conclude a fetch had failed.
  `fetch_page` uses the Wikipedia REST summary API for article URLs.
- **The model appends JSON punctuation to URLs** it copies
  (`.../Go_(programming_language)}}]}`); `fetch_page` strips trailing
  `}])"'` characters.

## Submission

- [x] Working code + README (this file) + offline tests (5/5 pass)
- [x] Real model-backed runs (local Ollama, no keys) — see `examples/`
- [x] Free OpenRouter key (the builder made it 1 Dec 2026; stored in Muse's
  Secure Vault, never in this repo) + local proxy (`proxy.py`) so
  OpenMinion can use it without ever holding the key value
- [x] Clean end-to-end run with a capable model — DONE via TokenHarbor
  (1 Dec 2026): topic "What is the Python programming language?",
  model `deepseek-v4.1-flash:free`, cost $0, ~5 min, log
  `runs/tokenharbor-run-python.log`. Full chain completed: real search
  (8 results), 3 sources fetched, brief saved
  (`briefs/what-is-the-python-programming-language.md`) AND validated
  JSON saved (`briefs/what-is-the-python-programming-language.json`,
  6 findings, 3 open questions, re-validated against pydantic `Brief`).
  Every claim verified against the fetched pages. The earlier OpenRouter
  attempt 5 (Rust, `runs/openrouter-run-rust2.log`) also ran clean
  through phases 1-3 but hit OpenRouter's free daily limit (50/day) on
  the last call, so its JSON is missing; the TokenHarbor run is the
  completed one. (The OpenRouter reset is 2 Dec 00:00 UTC = 08:00 WITA
  if a second clean run is ever wanted — no code change needed.)
- [x] Demo video (1–5 min) — DONE 1 Dec 2026: `demo/briefbot-demo.mp4`,
  2:06, 1.2 MB. A fresh real run on "What is JavaScript?" via TokenHarbor
  (`deepseek-v4.1-flash:free`, $0), recorded with `script`
  (`demo/demo-run-javascript.typescript`, raw capture) and rendered by
  `demo/render_demo.py` from the verbatim run log — every terminal line
  is the real output, in order, unedited; only the pacing was set for
  readability (the log carries no timing). Full chain in ~2 min: 8 search
  results, 3 sources fetched, brief saved with approval, validated JSON
  (8 findings).
- [~] Public repo + PR submission — clean copy prepared in `public-repo/`
  (see below); publish to GitHub + PR still to do (the builder's connected
  account). BLOCKER: the dedicated Hackathon #5 submission repo URL is
  NOT published anywhere findable — the Cortensor docs and the DoraHacks
  page both still say "The repository URL will be added before kickoff"
  (checked 1 Dec 2026; github.com/cortensor/hackathon-5 is 404). The PR
  target must be confirmed from the Cortensor Discord or the DoraHacks
  BUIDL page before the PR can be opened.
- Hackathon #5 docs: https://docs-v2.cortensor.network/ecosystem/hackathon-5/
- DoraHacks: https://dorahacks.io/hackathon/2418/detail

## Public repo copy (`public-repo/`)

Ready to publish as the public project repo. It contains the BriefBot
agent only (the separate Evidence Checker experiment is NOT included):

- `briefbot.py`, `test_tools.py`, `requirements.txt`, `Modelfile`
- `README.md` (this file), `NOTES.md`, `LICENSE` (MIT), `.gitignore`
- `proxy.py` / `proxy_tokenharbor.py` — adapted for public use: they use
  the Muse Secure Vault surrogate when run under Muse, and otherwise
  fall back to `OPENROUTER_API_KEY` / `TOKENHARBOR_API_KEY` from the
  environment (fallback unit-tested; a missing key fails loudly instead
  of sending an unauthenticated request).
- `.openminion/agents.json` — sanitized copy (local DB password and
  local paths removed; `api_key` is only the placeholder
  `"via-local-proxy"`).
- `briefs/` — the three verified clean runs only (Python + Rust + the
  JavaScript demo-run briefs, and the Python + JavaScript validated
  JSONs). The three early local-model JSONs
  (`cortensor.json`, `cortensor-network.json`, `openminion.json`) are
  EXCLUDED on purpose: the 1.5B model hallucinated them (e.g. "Cortensor
  founded 2018 in India", "OpenMinion is a blockchain dApp platform").
- `examples/` — the honest Go run (brief + notes; the raw log is not
  included).
- `demo/briefbot-demo.mp4` — the demo video (see above).

Excluded: `.venv/`, `ollama-bin/`, `ollama-models/`, `models/`, all
`*.log` files, `evidence-checker/`, `sdk-reference/`, run logs.
Secret check (1 Dec 2026): `grep -rE "sk-or-|thk_|hsurr:[A-Za-z0-9]"` over
the copy returns nothing except the literal scheme name `hsurr` in code
comments explaining the surrogate mechanism — no real surrogate or key
value anywhere, and no local file paths or personal identifiers remain.
