# Example run — "Go programming language", 1 Dec 2026

Real model-backed run (local Ollama, qwen2.5:1.5b, OpenMinion 0.1.24).
Full transcript: `go-run.log`. Tool-call trace: `briefs/tool-trace.jsonl`
in the project root (not copied here).

## What actually happened (honest version)

- **Phase 1 (search):** the model skipped the tool on the first attempt,
  called `search_web` on the retry, and the orchestrator's direct-call
  fallback ran the same function. The search results were REAL
  (go.dev, Wikipedia, GeeksforGeeks, W3Schools, TechTarget) — see
  `go-run.log`, "phase 1 search results".
- **Phase 2 (fetch):** the model did NOT call `fetch_page` in this run.
  It summarized from memory + the search snippets instead. The summary
  is mostly right (Go, Google, 2009) but it also mixed in a wrong
  sentence from the unrelated "Go!" language ("agent-based programming
  language … like Prolog"). That wrong sentence is IN the .md below —
  left in on purpose as evidence of the local model's limits.
- **Phase 3 (write):** the model called `save_brief` (dangerous tool,
  approval callback auto-approved with `--auto-approve`) and wrote
  `go-programming-language.md`. Then it looped: it called `save_brief`
  three times instead of replying with the JSON brief, so the run was
  stopped before a validated `.json` was produced. There is NO
  validated JSON for this run — the `.md` is the artifact.

## Why it is like this

The 1.5B local model on this CPU cannot reliably complete the full
chain: it skips tools, repeats them, and mixes facts. The workflow
compensates with retries, a direct-call fallback, and a tool-result
trace (see `briefbot.py` and `NOTES.md`), but a clean end-to-end run
needs a more capable model — the recommended next step is a free
OpenRouter key (the builder creates a free account) with a capable free
model, which the SDK already supports via
`openminion setup --provider openrouter`. No key, signup, or payment
was done for this build.
