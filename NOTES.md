# Build log — BriefBot (Cortensor Hackathon #5)

## 1 Dec 2026 — setup

- Official SDK: OpenMinion repo https://github.com/OpenMinion/openminion,
  package `openminion` 0.1.24 on PyPI, Python 3.11+. VM has Python 3.12.3.
  Installed in `.venv` with `pip install openminion`.
- Hackathon docs: https://docs-v2.cortensor.network/ecosystem/hackathon-5/
  (last updated 2026-10-07). Objective: small working agent on the OpenMinion
  0.1 Python SDK, one useful repeatable workflow, real model-backed run,
  Building Blocks Tested + What We Learned notes. Prizes $1,150 total in $COR
  (1st $500, 2nd $300, 3rd $200, 4th $100, 5th $50; half liquid, half
  1-month staking lock). Submission via PR to a dedicated repo + 1–5 min
  demo video. Deadline per task brief: 18 Dec 2026 (docs page says TBD).
- Idea picked: research brief agent (explicitly listed in the docs as an
  idea). Reuses our Delphi evidence-mining strengths: search, read, cite.
- Model access: NO API key is set in this VM and no paid account is used.
  Providers available in the SDK: OpenAI, Anthropic, OpenRouter, Ollama
  (no credential), Groq, Cerebras, Cortensor Portal/Router, custom endpoint.
  Chose local Ollama — the only no-signup, no-key path. Fallback if local
  proves too weak: a free OpenRouter API key, which the builder would need to
  create (free account at openrouter.ai) — NOT done, no signup made.

## What broke so far

1. `ollama pull` fails from this VM: `tls: first record does not look like
   a TLS handshake`. The egress proxy breaks Go's TLS client (curl works).
   Workaround: download the GGUF from Hugging Face with curl, then
   `ollama create qwen2.5:1.5b -f Modelfile`.
2. DuckDuckGo HTML + lite endpoints return a bot-check page (HTTP 202).
   Mojeek 403, Qwant API 403, Yahoo 500, searx.be non-JSON. Working
   keyless search found: Bing HTML (common topics OK, niche queries get
   filler) + Wikipedia opensearch API (always works). `search_web`
   combines both, dedupes by URL.
3. Bing HTML result blocks contain nested `<li>` elements, so regex
   parsing cut blocks early. Switched to `html.parser.HTMLParser`.
4. Ollama install script needed `zstd` (`apt-get update` first — one
   index fetch failed but the install still succeeded). Ollama 0.40.19.
   No systemd in this VM, so `ollama serve` runs via nohup.
5. RAM is tight (~900 MB available of 8 GB host). Using qwen2.5:1.5b
   Q4_K_M (~1 GB) instead of a 3B model.
6. First `ollama create` seemed to succeed but the model vanished after
   restarting `ollama serve`: the first server had been started with
   HOME=/usr/share/ollama, so its models lived in
   /usr/share/ollama/.ollama/models, not ~/.ollama/models. Fix: keep
   models in the project — start the server with
   `OLLAMA_MODELS=~/workspace/cortensor-hackathon-5/ollama-models`
   and `OLLAMA_KEEP_ALIVE=1h`, and create the model with the same env.
   (Note: `pkill -f "ollama serve"` matches the shell running the
   command itself — kill by PID instead.)
7. SDK provider call failed with `InvalidURL: Invalid port: ':1]'`.
   Root cause: OpenMinion's HTTP client builds
   `httpx.Client(trust_env=True)`, and httpx parses the VM's `NO_PROXY`
   env var (which contains IPv6 entries like `[::1]`) as URL patterns
   at client construction — `[::1]` is not a valid httpx URL pattern.
   Fix: unset all proxy env vars (`http_proxy`, `https_proxy`,
   `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `all_proxy`, `no_proxy`,
   `NO_PROXY`) before running any OpenMinion code. This is an
   OpenMinion/httpx bug worth reporting as feedback: a localhost
   provider should not crash because of the host's NO_PROXY value.
8. Default turn timeout is 90 s (`chat_turn_timeout_seconds`), far too
   short for a local CPU model. Raised in `.openminion/agents.json`:
   `runtime.chat_turn_timeout_seconds` 90 -> 600,
   `runtime.brain_turn_timeout_seconds` 300 -> 600, and Ollama
   provider `timeout_seconds` 60 -> 300.

## Speed (measured 1 Dec 2026, this VM, 1.5 shared CPU cores)

- Direct Ollama `/api/chat`: prompt eval ~30 tok/s, generation
  ~3 tok/s. A 3,046-token prompt took 101 s to evaluate; a 21-token
  reply took 7.6 s to generate. The SDK's built-in system prompt is
  ~17k chars (~4-5k tokens), so ONE SDK LLM call costs ~2-3 min of
  prompt eval alone, and a turn makes several calls. The SDK example
  (tool_agent.py, one forced tool call) did NOT finish within 500 s.
  A no-tool single-turn baseline is being measured (session
  proc_9bff410b3f1d). If the full BriefBot turn takes 10-15 min, that
  is acceptable for a one-off demo run (backgrounded, video sped up),
  but a hosted model would be far better. Fallback: free OpenRouter
  key — needs the builder to create a free account; NOT done.

## What the live runs actually showed (1 Dec 2026, all real model runs)

- Baseline (no tools, "What is 2+2?"): 150 s, correct answer ("4",
  prefixed with "briefbot: "). Single-call SDK turns work.
- SDK example tool_agent.py with a forced tool: works. Proved with a
  marker: the tool returned "ready (code ZX-9981)" and the answer
  contained ZX-9981 — the tool really was called. Run took ~80-245 s.
- Single-run BriefBot (all 3 tools, one Agent.run) does NOT work with
  qwen2.5:1.5b: the model answers from memory and never calls a tool
  when the prompt demands a JSON reply (decide phase routes straight
  to answering). 4 runs (Python, OpenMinion, Cortensor, Cortensor
  Network) all produced hallucinated briefs with zero tool calls;
  e.g. "OpenMinion is a decentralized blockchain platform" and
  "Cortensor was founded in 2018, headquartered in Bangalore" —
  invented, from weights, not sources. Lesson: a prompt that demands
  JSON output pre-empts tool use in this model.
- `output_type` + tools are mutually exclusive in the Ollama adapter:
  with output_type set, the adapter sends `format` and NO tools
  (schema-only mode). So BriefBot does NOT pass output_type; the
  schema hint lives in the instructions and main() parses + validates
  the reply JSON with pydantic (parse_brief_json).
- `forced_tools` does NOT work for custom @tool functions: the SDK's
  build_forced_tool_command only builds commands for built-in tool
  families (time/weather/location/...) and returns None for custom
  tools, so forcing silently does nothing.
- Multi-tool single run: after the first search, the decide phase
  keeps re-choosing search_web with the same query and never advances
  to fetch_page (Rust + Go runs: 2-3 identical searches, 20+ min, no
  fetch). Redesign: THREE single-tool phases (search -> fetch ->
  write), one Agent.run per phase, prompts carry the data. Phase 1
  still flakes: the model often skips the tool on the first attempt
  (retry + direct-call fallback added, documented in code).
- The model often calls a tool but then fails to echo its result in
  the reply. Fix: tools log their RESULTS to briefs/tool-trace.jsonl
  and the orchestrator reads results back from the trace instead of
  trusting the model's echo. Phase 2 falls back to raw fetched text
  if its reply carries no source URL.
- fetch_page on Wikipedia HTML returned ~6k chars of navigation
  chrome, so the model concluded the fetch had failed. Fix: Wikipedia
  article URLs go through the REST summary API (clean extract).
  fetch_page also strips trailing JSON punctuation the model appends
  to URLs ("...}}]}").
- A `str.format()` crash: PHASE3_INSTRUCTIONS contains JSON braces
  from the schema hint, so `.format(slug=...)` raised KeyError.
  Use `.replace("{slug}", slug)`.
- Auto fact extraction is ON by default and costs an extra LLM call
  per turn. Disabled via top-level `"brain":
  {"auto_fact_extraction": {"enabled": false}}` in
  `.openminion/agents.json` (unknown top-level keys become
  module_configs; config still validates).
- Full 3-phase Go run (1 Dec 2026, ~25 min, stopped by hand): phase 1
  produced REAL search results (go.dev, Wikipedia, GeeksforGeeks,
  W3Schools, TechTarget) after a retry + direct-call fallback; phase 2
  did NOT call fetch_page — the model summarized from memory/snippets
  instead (mostly right, but mixed in a wrong sentence about the
  unrelated "Go!" logic language); phase 3 called save_brief THREE
  times (approval callback fired each time, file written) and then
  looped instead of replying with the JSON brief, so no validated
  .json exists. The .md is in examples/ with an honest note. The
  1.5B local model cannot reliably finish the chain — a capable
  hosted model is the remaining step (free OpenRouter key, the builder's
  call). TurnTimeoutError is now caught in run_phase (returns ""
  instead of crashing) and the trace is cleared at the start of each
  run so stale results cannot leak across runs.

## Environment gotchas (VM restarts wipe these)

- A VM restart (01:2x WITA, 1 Dec 2026) killed the running Rust
  3-phase run mid-phase-2 AND wiped the Ollama install
  (/usr/local/bin is ephemeral). Reinstalled from the GitHub release
  asset `ollama-linux-amd64.tar.zst` v0.40.19 (1.65 GB) into
  `ollama-bin/` inside the workspace so it survives restarts;
  decompressed with Python `zstandard` (pip-installed into .venv)
  because the VM has no `zstd` binary and `apt-get update` hangs for
  10+ min behind the proxy. Model blobs + GGUF survived in the
  workspace; `ollama list` still shows qwen2.5:1.5b. Start the server
  from the workspace binary with OLLAMA_MODELS pointed at the
  workspace models dir (see README).
- Proxy env: the SDK's httpx client crashes on the VM's NO_PROXY
  (it contains `[::1]`, which httpx cannot parse as a URL pattern).
  But unsetting ALL proxy vars breaks the tools: urllib then
  connects directly and HTTPS fails with SSL WRONG_VERSION_NUMBER
  (traffic must go through the egress proxy). Correct setup: keep
  http_proxy/https_proxy/ALL_PROXY, set
  `no_proxy=localhost,127.0.0.1` / `NO_PROXY=localhost,127.0.0.1`
  (no bracketed IPv6 entries). Run briefbot with that env.

## Tests

- `test_tools.py`: 5 offline tests pass (fetch strips tags/scripts,
  Bing parser, search merge, save_brief write, Brief model validation).
