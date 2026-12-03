"""Deliver the Saturday company digest only after the exact edition renders on Alpha.

This is a separate post-publish job. It does not write a study, invoke an
external deployment, choose a recipient, or attempt to reconcile Telegram
history. A durable reservation before each POST makes an ambiguous send (or
a runner crash) a hold, never an automatic duplicate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


ALPHA_READS = "https://alpha.askakshay.com/reads/"
PINNED_FEED = "https://raw.githubusercontent.com/caakshayk1-boop/trading-dashboard/{sha}/docs/weekly_reads.json"
RECEIPT_FILE = ".github/state/weekly_reads_digest.json"
MAX_MESSAGE = 3800
MAX_WAIT = 6000
HASH = re.compile(r"^[0-9a-f]{64}$")
COMMIT = re.compile(r"^[0-9a-f]{40}$")
ESCAPE = str.maketrans({c: "\\" + c for c in "\\_*[]()~" + chr(96) + ">#+-=|{}.!"})


class Held(RuntimeError):
    """No send, or no automatic retry when delivery is uncertain."""


def fingerprint(value: dict, field: str) -> str:
    raw = json.dumps(
        {k: v for k, v in value.items() if k != field},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def valid_hash(value) -> bool:
    return isinstance(value, str) and HASH.fullmatch(value) is not None


def current_week() -> str:
    today = datetime.now(timezone.utc).date()
    return (today - timedelta(days=(today.weekday() - 5) % 7)).isoformat()


def selected(archive: dict, week: str):
    if not isinstance(archive, dict):
        raise Held("published archive is invalid")
    editions = archive.get("editions")
    if archive.get("ok") is not True or not isinstance(editions, list) or not editions:
        raise Held("published archive has no current edition")
    if sum(isinstance(e, dict) and e.get("week") == week for e in editions) != 1:
        raise Held("published archive does not identify one unique current edition")
    edition = editions[0]
    if not isinstance(edition, dict) or edition.get("week") != week or not edition.get("studies"):
        raise Held("immutable archive does not name the current Saturday edition")
    studies = edition.get("studies")
    if not isinstance(studies, list) or not all(isinstance(s, dict) for s in studies):
        raise Held("the current edition has no valid study list")
    if any(isinstance(s.get("review"), dict) and (
        s["review"].get("editorial_hold") is True or s["review"].get("status") == "under_review"
    ) for s in studies):
        raise Held("the current edition contains a study on editorial hold")
    digest_hash = edition.get("edition_sha256")
    if not valid_hash(digest_hash) or digest_hash != fingerprint(edition, "edition_sha256"):
        raise Held("published edition fingerprint does not match")
    spotlights = archive.get("spotlights", [])
    if not isinstance(spotlights, list):
        raise Held("published Spotlight archive is invalid")
    matches = [s for s in spotlights if isinstance(s, dict) and s.get("week") == week]
    if len(matches) > 1:
        raise Held("published archive has more than one Spotlight this week")
    spotlight = matches[0] if matches else None
    if spotlight:
        evidence = spotlight.get("evidence_sha256")
        if spotlight.get("edition_sha256") != digest_hash or not valid_hash(evidence):
            raise Held("published Spotlight fingerprint does not match")
        if any(not isinstance(spotlight.get(k), str) or not spotlight[k].strip() for k in ("sym", "title", "summary")):
            raise Held("published Spotlight would be misleading in Telegram")
    return edition, spotlight


class Markers(HTMLParser):
    def __init__(self, week: str):
        super().__init__()
        self.anchor = "spotlight-" + week
        self.editions: list[dict] = []
        self.spotlights: list[dict] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "data-weekly-edition" in a:
            self.editions.append(a)
        if tag == "article" and a.get("id") == self.anchor:
            self.spotlights.append(a)


def public_matches(html: str, edition: dict, spotlight: dict | None) -> bool:
    p = Markers(edition["week"])
    p.feed(html)
    if len(p.editions) != 1:
        return False
    e = p.editions[0]
    if e.get("data-weekly-edition") != edition["week"] or e.get("data-weekly-edition-sha") != edition["edition_sha256"]:
        return False
    if not spotlight:
        # A newer or hand-written item for this particular week is not the
        # version we were told to digest. Older anchors do not match this key.
        return not p.spotlights
    if len(p.spotlights) != 1:
        return False
    s = p.spotlights[0]
    return s.get("data-spotlight-edition") == spotlight["edition_sha256"] and s.get("data-spotlight-evidence") == spotlight["evidence_sha256"]


def verified_content(get: Callable, sha: str, week: str, wait: int, *, monotonic=time.monotonic, sleep=time.sleep):
    if not COMMIT.fullmatch(sha or ""):
        raise Held("a full published commit SHA is required")
    fixed = get(PINNED_FEED.format(sha=sha), limit=20_000_000)
    if not fixed:
        raise Held("the exact pushed archive was not publicly readable")
    edition, spotlight = selected(json.loads(fixed), week)
    stop = monotonic() + wait
    # Revalidate the canonical URL readers will actually land on, not a
    # query-string variant that could be ahead of an edge-cached public page.
    while True:
        html = get(ALPHA_READS, limit=3_000_000)
        if html and public_matches(html.decode("utf-8", errors="strict"), edition, spotlight):
            return edition, spotlight
        delay = min(30, stop - monotonic())
        if delay <= 0:
            raise Held("Alpha did not render the exact edition and Spotlight version before the wait ended")
        sleep(delay)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_open(request: Request, timeout: int):
    return build_opener(NoRedirect()).open(request, timeout=timeout)


def fetch_public(url: str, *, limit: int):
    try:
        with http_open(Request(url, headers={"Cache-Control": "no-cache"}), timeout=15) as response:
            if response.status != 200:
                return None
            data = response.read(limit + 1)
            return data if len(data) <= limit else None
    except (URLError, OSError, HTTPException):
        return None


def md(value) -> str:
    return str(value if value is not None else "").translate(ESCAPE)


def line(text, cap: int) -> str:
    return re.sub(r"\s+", " ", str(text if text is not None else "")).strip()[:cap]


def first_line(study: str) -> str:
    match = re.search(r"##\s*In one line\s*\n+(.+?)(?:\n\s*\n|\n##)", study, re.S)
    return line(re.sub(r"[*_#" + chr(96) + r"]+", "", match.group(1) if match else study), 240)


def tg_length(text: str) -> int:
    # Conservative bound; Telegram expects UTF-16 offsets for formatting.
    return len(text.encode("utf-16-le")) // 2


def format_digest(edition: dict, spotlight: dict | None) -> list[str]:
    studies = edition.get("studies") or []
    if not isinstance(studies, list) or not all(isinstance(s, dict) for s in studies) or not studies:
        raise Held("published weekend studies are missing")
    mins = sum(s.get("read_minutes") for s in studies if type(s.get("read_minutes")) is int and s["read_minutes"] > 0)
    wk = edition["week"]
    head = f"📚 *Weekly reads* — Saturday {md(wk)}\n_{len(studies)} companies, one per sector · {mins} min in total_\n"
    later_head = f"📚 *Weekly reads* — Saturday {md(wk)} · continued\n"
    tail = f"\nRead them: {md(ALPHA_READS)}\n_{md('No entry, stop or target; these are about the businesses, not trades.')}_"
    parts = []
    if spotlight:
        # Exactly one same-week article, already checked against LIVE HTML.
        url = ALPHA_READS + "#spotlight-" + wk
        parts.append(f"\n🔎 *Research Spotlight* · {md(line(spotlight['sym'], 32))}\n"
                     f"{md(line(spotlight['title'], 180))}\n{md(line(spotlight['summary'], 260))}\n"
                     f"[Read the Spotlight]({url})\n")
    for i, s in enumerate(studies, 1):
        cap = s.get("mcap_cr")
        capital = f" · ₹{cap:,.0f}cr" if type(cap) in (int, float) and math.isfinite(cap) and cap > 0 else ""
        time_ = s.get("read_minutes")
        time_ = time_ if type(time_) is int and time_ > 0 else 0
        parts.append(f"\n*{i}\\. {md(line(s.get('sym'), 32))}* — {md(line(s.get('sector'), 100) + capital)}\n"
                     f"{md(line(s.get('name'), 160))}\n{md(first_line(str(s.get('study') or '')))}\n_{time_} min read_\n")
    results, body = [], head
    for part in parts:
        if tg_length(body + part + tail) > MAX_MESSAGE:
            results.append(body + tail)
            body = later_head
        if tg_length(body + part + tail) > MAX_MESSAGE:
            raise Held("digest contains an oversize block")
        body += part
    results.append(body + tail)
    return results


def assert_same_current(archive: dict, week: str, edition_sha: str, evidence_sha: str | None):
    edition, spotlight = selected(archive, week)
    visible_evidence = spotlight["evidence_sha256"] if spotlight else None
    if edition["edition_sha256"] != edition_sha or visible_evidence != evidence_sha:
        raise Held("repository main no longer carries the exact publicly verified edition")


class GitReceipts:
    """Workflow workspace, existing main, non-force pushes; never a secret store."""

    def __init__(self, root: Path = Path.cwd()):
        self.root = root
        self.path = root / RECEIPT_FILE

    def git(self, *args: str) -> str:
        try:
            proc = subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True, check=False, timeout=120)
        except subprocess.TimeoutExpired as exc:
            raise Held("durable Git receipt changed or timed out; no automatic retry") from exc
        if proc.returncode != 0:
            # Do not include remote auth output in a public CI log.
            raise Held("durable receipt could not be confirmed (" + args[0] + ")")
        return proc.stdout

    def load(self) -> dict:
        if self.git("status", "--porcelain", "--untracked-files=no").strip():
            raise Held("receipt workspace is not clean")
        self.git("fetch", "origin", "main")
        self.git("merge", "--ff-only", "FETCH_HEAD")
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("version") != 1 or not isinstance(data.get("editions"), dict):
                raise Held("durable receipt file is invalid")
            return data
        return {"version": 1, "editions": {}}

    def assert_current(self, week: str, edition_sha: str, evidence_sha: str | None):
        self.load()  # fetch and fast-forward the current main, never a mutable CDN response
        archive = json.loads(self.git("show", "HEAD:docs/weekly_reads.json"))
        assert_same_current(archive, week, edition_sha, evidence_sha)

    def save(self, expected: dict, new: dict):
        if self.load() != expected:
            raise Held("another delivery attempt changed the receipt file")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(new, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.git("add", "--", RECEIPT_FILE)
        self.git("commit", "-m", "data: weekly reads delivery state [skip ci]", "--", RECEIPT_FILE)
        self.git("push", "origin", "HEAD:refs/heads/main")


class Telegram:
    def __init__(self, token: str, chat: str):
        self.token, self.chat = token, chat

    def send(self, message: str):
        request = Request(
            f"https://api.telegram.org/bot{self.token}/sendMessage",
            data=json.dumps({"chat_id": self.chat, "text": message, "parse_mode": "MarkdownV2", "disable_web_page_preview": True}).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            try:
                response = http_open(request, timeout=25)
            except HTTPError as e:
                response = e      # May be an explicit Telegram rejection; never follow redirects.
            with response as reply:
                code, raw = reply.status, reply.read(65537)
            if len(raw) > 65536:
                return "unknown", None
            body = json.loads(raw)
        except (URLError, OSError, HTTPException, ValueError, TypeError):
            return "unknown", None
        if not isinstance(body, dict):
            return "unknown", None
        if body.get("ok") is False and type(body.get("error_code")) is int and code in (400, 401, 403, 429) and body["error_code"] == code:
            return "rejected", None   # The provider affirmatively says a message was not created.
        result = body.get("result")
        if code != 200 or body.get("ok") is not True or not isinstance(result, dict):
            return "unknown", None
        where, message_id = result.get("chat"), result.get("message_id")
        if not isinstance(where, dict) or type(message_id) is not int or message_id <= 0:
            return "unknown", None
        if self.chat.startswith("@"):
            correct_chat = str(where.get("username") or "").casefold() == self.chat[1:].casefold()
        else:
            correct_chat = str(where.get("id", "")) == self.chat
        return ("accepted", message_id) if correct_chat else ("unknown", None)


def deliver(week: str, sha: str, edition_sha: str, messages: list[str], store, telegram, *, assert_current=lambda: None, sleep=time.sleep):
    """One stable edition key per week, one durable reservation per chunk."""
    if not valid_hash(edition_sha) or not COMMIT.fullmatch(sha or ""):
        raise Held("digest publication identity is not valid")
    if not messages or any(tg_length(m) > MAX_MESSAGE for m in messages):
        raise Held("digest size is not valid")
    stamp = hashlib.sha256(json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    key = "weekly-reads-v1:" + week
    for i, message in enumerate(messages, 1):
        assert_current()
        old = store.load()
        new = json.loads(json.dumps(old))
        state = new["editions"].setdefault(key, {
            "edition_sha256": edition_sha, "archive_commit": sha, "payload_sha256": stamp,
            "parts": {},
        })
        if state.get("edition_sha256") != edition_sha or state.get("payload_sha256") != stamp:
            raise Held("this week's digest content changed after reservation")
        parts, part = state["parts"], str(i)
        last = parts.get(part, {})
        if last.get("status") == "accepted" and last.get("receipt_verified") is True:
            continue
        if part in parts and last.get("status") != "rejected":
            raise Held(f"part {i} is reserved or ambiguous; no automatic retry")
        parts[part] = {"status": "reserved"}
        store.save(old, new)   # If this fails or its push is uncertain, never POST.
        assert_current()     # Surprise correction/hold after reservation? Never POST.
        result, message_id = telegram.send(message)
        if result not in ("accepted", "rejected") or (result == "accepted" and (type(message_id) is not int or message_id <= 0)):
            raise Held(f"part {i} has no verified receipt; left reserved and will not auto-retry")
        ack = json.loads(json.dumps(new))
        receipt = {"status": result}
        if result == "accepted":
            receipt["receipt_verified"] = True  # validated in memory; never publish the private message ID
        ack["editions"][key]["parts"][part] = receipt
        store.save(new, ack)   # If this fails, the durable reservation still blocks duplicates.
        if result == "rejected":
            raise Held(f"Telegram explicitly rejected part {i}; no subsequent parts were sent")
        if i < len(messages):
            sleep(1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--week", required=True)
    parser.add_argument("--published-sha", required=True)
    parser.add_argument("--wait-seconds", type=int, default=MAX_WAIT)
    args = parser.parse_args()
    if args.week != current_week() or not 0 <= args.wait_seconds <= MAX_WAIT:
        print("No delivery: requested edition or wait is outside the current Saturday window.")
        return 1
    token, chat = os.environ.get("TELEGRAM_TOKEN", ""), os.environ.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat:
        print("No delivery: the existing Telegram credentials are not set.")
        return 1
    try:
        edition, spotlight = verified_content(fetch_public, args.published_sha, args.week, args.wait_seconds)
        parts = format_digest(edition, spotlight)
        receipts = GitReceipts()
        guard = lambda: receipts.assert_current(args.week, edition["edition_sha256"], spotlight["evidence_sha256"] if spotlight else None)
        deliver(args.week, args.published_sha, edition["edition_sha256"], parts, receipts, Telegram(token, chat), assert_current=guard)
    except (Held, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        safe = str(exc) if isinstance(exc, Held) else "publication or delivery evidence was invalid"
        print("Weekly digest held: " + safe)
        return 1
    print(f"Weekly digest verified for {args.week}: {len(parts)} confirmed part(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
