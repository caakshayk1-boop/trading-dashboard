"""Append a verified one-page company case to a completed Weekly Reads edition.

This publishes only an exact, version-reviewed dossier from the checked-in public
evidence inbox. It never fetches, drafts with a model, changes reviews or sends.
Independent primary-source verification and review identity are supplied by the
protected repository's editorial process, not inferred by this validator.
"""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

ROOT = Path(__file__).resolve().parent
ARCHIVE = ROOT / "docs" / "weekly_reads.json"
INBOX = ROOT / "editorial" / "weekly_spotlight_candidates.json"
SCHEMA = "alpha-spotlight-evidence/1"
SHA = re.compile(r"[a-f0-9]{64}\Z")
SYM = re.compile(r"[A-Z0-9][A-Z0-9&-]{0,19}\Z")
SOURCE_KINDS = {"issuer-filing", "exchange-disclosure", "regulator-document", "issuer-statement", "industry-primary-data"}
SAFE_ACTION = re.compile(
    r"\b(?:strong (?:buy|sell)|(?:buy|sell|short|accumulate)\s+(?:this (?:stock|share)|the (?:stock|share)|now)|"
    r"go\s+(?:long|short)|(?:price\s+target|target\s+price|stop[-\s]loss|entry price|fair value|stock price prediction)|"
    r"(?:will|guaranteed to)\s+(?:rise|fall|rally|drop|double)|"
    r"(?:revenue|earnings|profits?|shares?)\s+(?:will|is guaranteed to)\s+(?:rise|fall|grow|jump|double))\b",
    re.I,
)
BOUNDED = {"name": 84, "sector": 48, "title": 130, "summary": 340, "evidence": 550, "counterpoint": 550}
PUBLIC = {"week", "sym", *BOUNDED, "metrics", "checkpoint"}


def parse_utc(value: object) -> datetime | None:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)", value):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def week_for(today: date) -> str:
    return (today - timedelta(days=(today.weekday() - 5) % 7)).isoformat()


def read_json(path: Path) -> object:
    def unique(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise ValueError(f"duplicate JSON key: {k}")
            out[k] = v
        return out
    def invalid(value):
        raise ValueError(f"non-JSON number: {value}")
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique, parse_constant=invalid)


def digest(value: object) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def text(value: object, limit: int, *, content: bool = False) -> bool:
    return (
        isinstance(value, str) and 0 < len(value) <= limit and value == value.strip()
        and not any(ord(c) < 32 or 127 <= ord(c) <= 159 or c in "<>\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069" for c in value)
        and (not content or not SAFE_ACTION.search(value))
    )


def https(value: object) -> bool:
    if not text(value, 512) or chr(92) in value or any(c.isspace() for c in value):
        return False
    try:
        u = urlsplit(value)
        host = u.hostname
        if not (u.scheme == "https" and host and "." in host and u.netloc == host and u.path not in ("", "/")):
            return False
        if any(re.search(r"token|secret|signature|credential|(?:^|[-_])key(?:$|[-_])", k, re.I) for k, _ in parse_qsl(u.query)):
            return False
        if host.endswith((".localhost", ".local", ".internal", ".onion", ".test", ".invalid", ".example")):
            return False
        try:
            ipaddress.ip_address(host)
            return False
        except ValueError:
            return bool(re.fullmatch(r"[a-z][a-z0-9.-]*\.[a-z]{2,63}", host))
    except ValueError:
        return False


def public_source(value: object, primary: dict[str, dict]) -> bool:
    return (
        isinstance(value, dict) and set(value) == {"title", "url"}
        and text(value.get("title"), 110) and https(value.get("url"))
        and value["url"] in primary and primary[value["url"]]["title"] == value["title"]
    )


def validate_dossier(row: object, week: str, now: datetime, allow_verified: bool) -> dict | None:
    """A hash gate, not a claim of semantic or independent source verification."""
    if not isinstance(row, dict) or set(row) != {"case", "primary_sources", "proof"}:
        return None
    case, links, proof = row["case"], row["primary_sources"], row["proof"]
    if not isinstance(case, dict) or set(case) != PUBLIC or case["week"] != week or not isinstance(case["sym"], str) or not SYM.fullmatch(case["sym"]):
        return None
    if not all(text(case[k], size, content=True) for k, size in BOUNDED.items()):
        return None
    if not isinstance(links, list) or not 1 <= len(links) <= 8:
        return None
    primary = {}
    for item in links:
        if not isinstance(item, dict) or set(item) != {"title", "url", "kind", "locator"}:
            return None
        if not text(item["title"], 110) or not https(item["url"]) or item["url"] in primary or not text(item["locator"], 150):
            return None
        if not isinstance(item["kind"], str) or item["kind"] not in SOURCE_KINDS:
            return None
        primary[item["url"]] = item
    metrics = case["metrics"]
    if not isinstance(metrics, list) or len(metrics) != 3:
        return None
    for metric in metrics:
        if not isinstance(metric, dict) or set(metric) != {"figure", "context", "source"}:
            return None
        if not all(text(metric[k], size, content=True) for k, size in (("figure", 35), ("context", 130))):
            return None
        if not re.search(r"\d", metric["figure"]) or not public_source(metric["source"], primary):
            return None
    if len({m["context"].casefold() for m in metrics}) != 3:
        return None
    cp = case["checkpoint"]
    if not isinstance(cp, dict) or set(cp) != {"text", "source"} or not text(cp["text"], 330, content=True) or not public_source(cp["source"], primary):
        return None
    if not isinstance(proof, dict) or set(proof) != {"kind", "attested_by", "checked_at", "content_sha256"}:
        return None
    modes = {"owner-approved", "editorial-verified", "source-verified"} if allow_verified else {"owner-approved"}
    checked, sha = parse_utc(proof["checked_at"]), proof["content_sha256"]
    if not isinstance(proof["kind"], str) or proof["kind"] not in modes or not text(proof["attested_by"], 80) or checked is None or checked > now:
        return None
    if (now - checked > timedelta(days=14)) or not isinstance(sha, str) or not SHA.fullmatch(sha):
        return None
    if sha != digest({"case": case, "primary_sources": links}):
        return None
    return case


def plan(archive: object, inbox: object, now: datetime, *, allow_verified: bool = False) -> tuple[str, dict | None]:
    if now.tzinfo is None:
        raise ValueError("UTC-aware clock required")
    now = now.astimezone(timezone.utc)
    week = week_for(now.date())
    if not isinstance(archive, dict) or not isinstance(archive.get("editions"), list):
        raise ValueError("invalid weekly archive")
    past = archive.get("spotlights", [])
    if not isinstance(past, list) or any(not isinstance(item, dict) or not isinstance(item.get("week"), str) for item in past):
        raise ValueError("invalid Spotlight history")
    known_weeks = {item["week"] for item in past}
    if len(known_weeks) != len(past):
        raise ValueError("duplicate Spotlight weeks in existing history")
    if week in known_weeks:
        return "already published", None
    latest = [e for e in archive["editions"] if isinstance(e, dict) and e.get("week") == week]
    if archive.get("ok") is not True or len(latest) != 1:
        return "unique completed current edition not available", None
    edition = latest[0]
    edition_hash = digest({k: v for k, v in edition.items() if k != "edition_sha256"})
    if "edition_sha256" in edition and edition["edition_sha256"] != edition_hash:
        return "edition no longer matches its publication version", None
    written, studies = parse_utc(edition.get("written_at")), edition.get("studies")
    if written is None or written > now or week_for(written.date()) != week or not isinstance(studies, list) or not studies:
        return "edition not complete", None
    if any(not isinstance(s, dict) or not isinstance(s.get("sym"), str) or not SYM.fullmatch(s["sym"])
           or not isinstance(s.get("study"), str) or not s["study"].strip() for s in studies):
        return "edition contains an incomplete study", None
    if not isinstance(inbox, dict) or set(inbox) != {"schema", "candidates"} or inbox["schema"] != SCHEMA or not isinstance(inbox["candidates"], list):
        return "qualified evidence inbox missing or invalid", None
    holds = set()
    for study in studies:
        review = study.get("review")
        if (not isinstance(review, dict) or review.get("editorial_hold") or
                review.get("status") not in {"machine_checked", "human_checked"}):
            holds.add(study["sym"])
    seen = set()
    written_cases = {digest({k: item.get(k) for k in PUBLIC - {"week"}}) for item in past}
    qualified = []
    for row in inbox["candidates"]:
        try:
            case = validate_dossier(row, week, now, allow_verified)
        except (TypeError, ValueError):
            continue
        if case is None or case["sym"] in holds or digest({k: case[k] for k in PUBLIC - {"week"}}) in written_cases:
            continue
        if case["sym"] in seen:
            return "ambiguous duplicate approved dossier for a company", None
        seen.add(case["sym"])
        qualified.append((case, digest(row)))
    if not qualified:
        return "no qualified primary-source dossier for this edition", None
    # Inbox ordering expresses editorial priority. Validation cannot invent or promote any new dossier.
    case, proof_hash = qualified[0]
    out = {**case, "published_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
           "edition_sha256": edition_hash, "evidence_sha256": proof_hash}
    return "staged for publication", {**archive, "spotlights": [*past, out]}


def write_atomic(path: Path, value: object) -> None:
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, indent=2, allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(name, path.stat().st_mode & 0o777)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-independent-verification", action="store_true",
                        help="Enable exact editorial/source-verified dossiers as well as owner-approved ones")
    args = parser.parse_args()
    try:
        archive = read_json(ARCHIVE)
        try:
            inbox = read_json(INBOX)
        except (FileNotFoundError, ValueError):
            inbox = None
        status, changed = plan(archive, inbox, datetime.now(timezone.utc), allow_verified=args.allow_independent_verification)
        if changed is not None:
            write_atomic(ARCHIVE, changed)
        print(f"Research Spotlight: {status}.")
        if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a", encoding="utf-8") as f:
                f.write(f"Research Spotlight: {status}.\n")
        return 0
    except (OSError, ValueError) as e:
        print(f"Research Spotlight not written: {e}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
