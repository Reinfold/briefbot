"""BriefBot — a research brief agent built on the OpenMinion 0.1 Python SDK.

Workflow (one useful, repeatable job):
    Given a topic, the agent searches the web, fetches the best sources,
    and writes a short, sourced research brief as Markdown. The workflow
    runs as THREE single-tool phases (search -> fetch -> write), one
    Agent.run per phase, because the small local model cannot reliably
    follow a multi-tool plan in a single run (see the note at the phase
    instructions). Prompts carry the data between phases.

Building blocks exercised:
    - Agent execution with tools (OpenMinion `Agent` + `@tool`)
    - Permissions: read-only tools run free; the file write is
      `dangerous=True` and goes through an approval callback
    - Structured output: a pydantic `Brief` model. The schema hint is in
      the prompt and the reply JSON is parsed + validated locally — the
      Ollama adapter does not send tools when `output_type` is set, so
      `output_type` is deliberately NOT used (see parse_brief_json).
    - Sessions: a stable session id per topic, so runs are inspectable
      and resumable

Model: local Ollama (no API key, no paid account). The default model is
`qwen2.5:1.5b` — small enough to run on a CPU-only VM. Any
OpenAI-compatible provider works by changing the OpenMinion config
(`openminion setup --provider openrouter --model <id>`).

Usage:
    python briefbot.py "What is the Cortensor Hackathon #5?"
    python briefbot.py "topic" --auto-approve   # non-interactive: approve the save
    python briefbot.py "topic" --out briefs     # where the .md brief goes
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

from pydantic import BaseModel, Field

from openminion import Agent, ProviderError, TurnTimeoutError, tool

BRIEF_SCHEMA_HINT = """When you have saved the brief, reply with ONLY one JSON object
matching this schema, no prose:
{"topic": "string", "summary": "2-3 sentences",
 "findings": [{"claim": "one dated fact", "source_title": "string",
               "source_url": "string"}],
 "open_questions": ["string"]}
Include at least 3 findings. Every finding must come from a tool result.
Do not invent sources."""


class Finding(BaseModel):
    claim: str
    source_title: str
    source_url: str


class Brief(BaseModel):
    topic: str
    summary: str
    findings: list[Finding] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- tools
def _trace(tool_name: str, detail: str, result: str | None = None) -> None:
    """Append one line to the local tool-call trace (debugging aid).

    Tool RESULTS are logged too: the small local model often calls a
    tool but then fails to echo its result in the reply, so the
    orchestrator reads results back from this trace instead of trusting
    the model's echo.
    """
    try:
        Path("briefs").mkdir(parents=True, exist_ok=True)
        with open("briefs/tool-trace.jsonl", "a", encoding="utf-8") as fh:
            entry: dict[str, str] = {"tool": tool_name, "detail": detail[:200]}
            if result is not None:
                entry["result"] = result[:6000]
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _http_get(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(
        url, headers={"User-Agent": "BriefBot/0.1 (research brief agent)"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return raw


def _bing_results(query: str) -> list[str]:
    """Bing HTML results via a small stdlib parser (no API key).

    Works for common topics. For very niche queries this network's Bing
    sometimes returns filler instead of organic results, so callers should
    combine this with the Wikipedia backend below.
    """
    from html.parser import HTMLParser

    class _BingParser(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.in_algo = False
            self.depth = 0
            self.in_h2 = False
            self.in_a = False
            self.in_p = False
            self.cur: dict[str, str] = {}
            self.out: list[dict[str, str]] = []

        def handle_starttag(self, tag: str, attrs: list) -> None:
            d = dict(attrs)
            if tag == "li" and "b_algo" in d.get("class", ""):
                self.in_algo = True
                self.depth = 1
                self.cur = {"title": "", "href": "", "snip": ""}
            elif self.in_algo:
                if tag == "li":
                    self.depth += 1
                if tag == "h2":
                    self.in_h2 = True
                if tag == "a" and self.in_h2:
                    self.in_a = True
                    self.cur["href"] = d.get("href", "")
                if tag == "p":
                    self.in_p = True

        def handle_endtag(self, tag: str) -> None:
            if self.in_algo and tag == "li":
                self.depth -= 1
                if self.depth == 0:
                    self.in_algo = False
                    if self.cur.get("title"):
                        self.out.append(self.cur)
            if tag == "h2":
                self.in_h2 = False
            if tag == "a":
                self.in_a = False
            if tag == "p":
                self.in_p = False

        def handle_data(self, data: str) -> None:
            if self.in_algo and self.in_a:
                self.cur["title"] += data
            elif self.in_algo and self.in_p:
                self.cur["snip"] += data

    url = "https://www.bing.com/search?q=" + urllib.parse.quote(query)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "Chrome/120 Safari/537.36"
            )
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        page = resp.read().decode("utf-8", errors="replace")
    parser = _BingParser()
    parser.feed(page)
    out = []
    for r in parser.out[:8]:
        href = html.unescape(r["href"])
        # Bing wraps real URLs in /ck/a?...&u=a1aHR0... (base64). Unwrap them.
        m = re.search(r"[?&]u=a1([A-Za-z0-9_=-]+)", href)
        if m:
            try:
                import base64

                href = base64.urlsafe_b64decode(m.group(1) + "==").decode()
            except Exception:
                pass
        if href.startswith("https://www.bing.com"):
            continue
        out.append(f"- {r['title'].strip()} | {href} | {r['snip'].strip()}")
    return out


def _wikipedia_results(query: str) -> list[str]:
    """Wikipedia opensearch API — keyless, structured, always available."""
    url = (
        "https://en.wikipedia.org/w/api.php?action=opensearch&search="
        + urllib.parse.quote(query)
        + "&limit=5&format=json"
    )
    raw = _http_get(url)
    try:
        _q, titles, _descs, links = json.loads(raw)
    except Exception:
        return []
    return [f"- {t} | {u} | Wikipedia article" for t, u in zip(titles, links)]


@tool(min_scope="READ_ONLY", idempotent=True)
def search_web(query: str) -> str:
    """Search the web and return the top results (title, URL, snippet).

    Combines Bing HTML results with Wikipedia opensearch, deduplicated by
    URL. No API key is needed for either backend. (DuckDuckGo, Mojeek,
    Qwant and Yahoo all block or fail from this network.)
    """
    _trace("search_web", query)
    seen: set[str] = set()
    out: list[str] = []
    for backend in (_bing_results, _wikipedia_results):
        try:
            for line in backend(query):
                url = line.split(" | ")[1] if " | " in line else line
                if url in seen:
                    continue
                seen.add(url)
                out.append(line)
        except Exception as exc:  # one backend failing must not kill the search
            out.append(f"(search backend {backend.__name__} failed: {exc})")
        if len(out) >= 8:
            break
    result = "\n".join(out[:8]) if out else "No results found."
    _trace("search_web", query, result)
    return result


@tool(min_scope="READ_ONLY", idempotent=True)
def fetch_page(url: str) -> str:
    """Fetch a web page and return its readable text (truncated).

    Wikipedia article pages are fetched through the REST summary API
    instead: the raw HTML of a Wikipedia page starts with ~6k chars of
    navigation chrome, which drowns the article text in the truncation
    window and made the model conclude the fetch had failed.
    """
    _trace("fetch_page", url)
    # The small model sometimes appends JSON punctuation to URLs it
    # invents or copies (e.g. ".../Go_(programming_language)}}]}").
    url = url.strip().rstrip("}])\"'").strip()
    if "en.wikipedia.org/wiki/" in url:
        title = url.split("/wiki/", 1)[1]
        api = (
            "https://en.wikipedia.org/api/rest_v1/page/summary/"
            + urllib.parse.quote(title)
        )
        try:
            data = json.loads(_http_get(api))
            extract = (data.get("extract") or "").strip()
            if extract:
                text = extract[:6000]
                _trace("fetch_page", url, text)
                return text
        except Exception:
            pass  # fall through to the plain HTML fetch
    raw = _http_get(url)
    # Drop scripts/styles, then tags.
    raw = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
    text = re.sub(r"<[^>]+>", " ", raw)
    text = html.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    text = text.strip()[:6000] or "Page had no readable text."
    _trace("fetch_page", url, text)
    return text


@tool(dangerous=True)
def save_brief(filename: str, content: str) -> str:
    """Save the finished brief as a Markdown file under the briefs folder.

    This is the only write in the workflow, so it is marked dangerous and
    OpenMinion routes it through the approval callback.
    """
    _trace("save_brief", filename)
    safe = Path(filename).name
    if not safe.endswith(".md"):
        safe += ".md"
    path = Path("briefs") / safe
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return f"Saved brief to {path}"


# ---------------------------------------------------------------- agent
# One tool per phase. A single Agent.run with all three tools does NOT
# work with the small local model (qwen2.5:1.5b): after the first search
# the decide phase keeps re-choosing search_web with the same query and
# never advances to fetch_page — seen on the "Rust programming language"
# and "Go programming language" runs (2-3 identical searches, 20+ min,
# no fetch). Giving each phase exactly one tool removes the choice the
# weak model keeps getting wrong; the prompts carry the data between
# phases explicitly instead of relying on session memory.

PHASE1_INSTRUCTIONS = (
    "You are BriefBot, a research brief agent. Your ONLY job in this step "
    "is to search the web. Call search_web once with the topic as the "
    "query. Then reply with the search results exactly as the tool "
    "returned them, one result per line. Do not add facts of your own."
)

PHASE2_INSTRUCTIONS = (
    "You are BriefBot, a research brief agent. Your ONLY job in this step "
    "is to read sources. Call fetch_page for the 2-3 most relevant URLs "
    "from the search results below. Then reply with a short summary (2-4 "
    "sentences) of what each page says, with its URL. Do not add facts "
    "of your own."
)

PHASE3_INSTRUCTIONS = (
    "You are BriefBot, a research brief agent. Your ONLY job in this step "
    "is to write the brief. Call save_brief with filename '{slug}.md' and "
    "content a short Markdown brief (title, 2-3 sentence summary, a "
    "findings list with one dated fact per line and its source link, and "
    "open questions). Base every claim on the page summaries — never "
    "invent a source or a date. "
    + BRIEF_SCHEMA_HINT
)


def make_brief_markdown(brief: Brief) -> str:
    lines = [f"# Research brief: {brief.topic}", "", brief.summary, "", "## Findings"]
    for f in brief.findings:
        lines.append(f"- {f.claim} ([{f.source_title}]({f.source_url}))")
    if brief.open_questions:
        lines.append("")
        lines.append("## Open questions")
        for q in brief.open_questions:
            lines.append(f"- {q}")
    lines.append("")
    lines.append(f"_Brief generated {date.today().isoformat()} by BriefBot on OpenMinion 0.1._")
    return "\n".join(lines)


def parse_brief_json(text: str) -> Brief:
    """Recover the first balanced JSON object from the reply and validate it.

    NOTE: OpenMinion's Ollama adapter sends tools and output_type
    exclusively — with output_type set, the model never receives the
    tools (schema-only mode), so we do NOT pass output_type to the
    Agent. Instead the schema hint lives in the prompt and we parse +
    validate the JSON here. (This matches the experience of another
    Hackathon #5 builder: output_type is not enforced on the model.)
    """
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in reply")
    obj, _ = json.JSONDecoder().raw_decode(text[start:])
    return Brief.model_validate(obj)


def slugify(topic: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")
    return slug[:60] or "brief"


def latest_traced_result(tool_name: str) -> str | None:
    """Return the latest logged result for a tool, or None."""
    results = all_traced_results(tool_name)
    return results[-1] if results else None


def all_traced_results(tool_name: str) -> list[str]:
    """Return every logged result for a tool, oldest first."""
    return [result for _detail, result in all_traced_calls(tool_name)]


def all_traced_calls(tool_name: str) -> list[tuple[str, str]]:
    """Return every logged (detail, result) pair for a tool, oldest first."""
    try:
        lines = Path("briefs/tool-trace.jsonl").read_text(encoding="utf-8").splitlines()
    except Exception:
        return []
    out: list[tuple[str, str]] = []
    for line in lines:
        try:
            entry = json.loads(line)
        except Exception:
            continue
        if entry.get("tool") == tool_name and entry.get("result"):
            out.append((str(entry.get("detail", "")), str(entry["result"])))
    return out


def run_phase(
    *,
    instructions: str,
    tools: list,
    prompt: str,
    session_id: str,
    agent_id: str | None,
    approval,
) -> str:
    """One Agent.run with a single tool; returns the agent's reply text.

    A turn that times out (the small local model can take 20+ min on a
    single run) returns "" instead of raising, so the caller can fall
    back to the tool results captured in the trace.
    """
    try:
        with Agent(
            agent_id=agent_id,
            instructions=instructions,
            tools=tools,
            session_id=session_id,
        ) as agent:
            result = agent.run(
                prompt, approval_callback=approval, timeout_seconds=1800
            )
    except TurnTimeoutError:
        print(f"[run_phase {session_id}] turn timed out after 1800 s")
        return ""
    return result.text


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("topic", help="Topic to research")
    parser.add_argument("--out", default="briefs", help="Brief output folder")
    parser.add_argument(
        "--auto-approve",
        action="store_true",
        help="Approve the save_brief write without asking (non-interactive runs)",
    )
    parser.add_argument("--agent", default=None, help="Configured agent id")
    args = parser.parse_args()

    def approval(tool_name: str, tool_args: dict, approval_id: str) -> bool:
        if args.auto_approve:
            print(f"[approval] auto-approved {tool_name} ({approval_id})")
            return True
        answer = input(f"Approve {tool_name} {tool_args}? [y/N] ").strip().lower()
        return answer in ("y", "yes")

    slug = slugify(args.topic)
    # Fresh trace for this run: phase fallbacks read tool results back
    # from it, so stale results from an earlier run must not leak in.
    try:
        Path("briefs/tool-trace.jsonl").unlink()
    except FileNotFoundError:
        pass
    try:
        # Phase 1 — search. The small local model often calls the tool
        # but then fails to echo its result in the reply, so prefer the
        # result captured in the tool trace. Retry once with a firmer
        # prompt if the tool was never called; if it still was not
        # called, call the same tool function directly so the workflow
        # keeps running on live results (documented fallback, not a
        # fake: the search is real, only the invocation path differs).
        search_results = run_phase(
            instructions=PHASE1_INSTRUCTIONS,
            tools=[search_web],
            prompt=f"Search the web for this topic: {args.topic}",
            session_id=f"briefbot-{slug}-search",
            agent_id=args.agent,
            approval=approval,
        )
        traced = latest_traced_result("search_web")
        if traced:
            search_results = traced
        elif "http" not in search_results:
            print("[phase 1] no URLs in reply — retrying with a firmer prompt")
            search_results = run_phase(
                instructions=PHASE1_INSTRUCTIONS,
                tools=[search_web],
                prompt=(
                    f"Call the search_web tool now with the query "
                    f"'{args.topic}'. Do not answer in words — use the tool."
                ),
                session_id=f"briefbot-{slug}-search2",
                agent_id=args.agent,
                approval=approval,
            )
            traced = latest_traced_result("search_web")
            if traced:
                search_results = traced
        if "http" not in search_results:
            print("[phase 1] model skipped the tool — calling search_web directly")
            search_results = search_web(args.topic)
        print("--- phase 1 search results ---")
        print(search_results)
        # Phase 2 — fetch the best sources.
        page_summaries = run_phase(
            instructions=PHASE2_INSTRUCTIONS,
            tools=[fetch_page],
            prompt=(
                f"Read the most relevant sources for this topic: {args.topic}\n\n"
                f"Search results:\n{search_results}"
            ),
            session_id=f"briefbot-{slug}-fetch",
            agent_id=args.agent,
            approval=approval,
        )
        print("--- phase 2 page summaries ---")
        print(page_summaries)
        if "http" not in page_summaries:
            # The model fetched but its reply carries no source — fall
            # back to the fetched text itself so phase 3 still works
            # from real page content.
            fetched = all_traced_calls("fetch_page")
            if fetched:
                print("[phase 2] reply had no sources — using fetched text directly")
                page_summaries = "\n\n".join(
                    f"Source: {url}\n{text[:1500]}" for url, text in fetched
                )
        # Phase 3 — write the brief and return the JSON.
        # NOTE: .replace, not .format — the schema hint contains JSON
        # braces that .format would try to interpolate (KeyError).
        reply = run_phase(
            instructions=PHASE3_INSTRUCTIONS.replace("{slug}", slug),
            tools=[save_brief],
            prompt=(
                f"Write a research brief about this topic: {args.topic}\n\n"
                f"Page summaries:\n{page_summaries}"
            ),
            session_id=f"briefbot-{slug}-write",
            agent_id=args.agent,
            approval=approval,
        )
    except ProviderError as exc:
        print(f"provider failed: {exc.code}: {exc.message}", file=sys.stderr)
        return 1

    try:
        brief = parse_brief_json(reply)
    except Exception as exc:
        print(f"could not parse a valid brief from the reply: {exc}", file=sys.stderr)
        print("--- raw reply ---", file=sys.stderr)
        print(reply, file=sys.stderr)
        return 1
    print(json.dumps(brief.model_dump(), indent=2))
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{slugify(args.topic)}.json").write_text(
        brief.model_dump_json(indent=2), encoding="utf-8"
    )
    print(f"session=briefbot-{slug}-{{search,fetch,write}}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
