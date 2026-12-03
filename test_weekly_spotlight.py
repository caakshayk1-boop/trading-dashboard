"""Offline publication gate; all names, numbers, evidence and clocks below are fixtures."""
import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

import weekly_reads
import weekly_spotlight as W

NOW = datetime(2026, 12, 5, 5, tzinfo=timezone.utc)
WEEK = "2026-12-05"
FILING = {"title": "Fictional quarterly filing", "url": "https://issuer.site/research/filing.pdf#page=4"}
DOCKET = {"title": "Fictional regulator docket", "url": "https://regulator.site/register/docket-19"}


def studies(week, *, moment="2026-12-05T03:27:00Z"):
    return {"week": week, "written_at": moment,
            "studies": [{"sym": "LONGFORM", "study": "Completed editorial study.", "review": {"status": "machine_checked"}},
                        {"sym": "HELD", "study": "Keep this existing text.", "review": {"status": "under_review", "editorial_hold": True}}]}


def archive():
    return {"ok": True, "editions": [studies(WEEK)], "corrections": [{"week": WEEK, "sym": "HELD", "issue": "Review pending."}],
            "other_metadata": {"retain": True}}


def attest(row, *, mode="owner-approved"):
    row["proof"] = {"kind": mode, "attested_by": "Fixture reviewer", "checked_at": "2026-12-04T06:15:30Z",
                    "content_sha256": W.digest({"case": row["case"], "primary_sources": row["primary_sources"]})}
    return row


def dossier(sym="FICT"):
    return attest({"case": {
        "week": WEEK, "sym": sym, "name": "Fictional Company", "sector": "Industrial",
        "title": "What changed in the quarter?", "summary": "An educational company case with reported figures.",
        "metrics": [
            {"figure": "₹43 cr", "context": "Revenue in the quarter ended 30 September", "source": FILING.copy()},
            {"figure": "+5%", "context": "Reported year-on-year revenue growth in that quarter", "source": FILING.copy()},
            {"figure": "₹9 cr", "context": "Reported half-year cash flow from operations", "source": FILING.copy()},
        ],
        "evidence": "The quarterly filing gives the revenue and cash-flow bases separately.",
        "counterpoint": "A higher invoiced value is not proof of better cash collections.",
        "checkpoint": {"text": "Check the next filing and the regulator's published order when available.", "source": DOCKET.copy()},
    }, "primary_sources": [
        {**FILING, "kind": "issuer-filing", "locator": "Page 4, reported consolidated figures"},
        {**DOCKET, "kind": "regulator-document", "locator": "Docket 19, as shown in the official register"},
    ]})


def box(*rows):
    return {"schema": W.SCHEMA, "candidates": list(rows)}


class SpotlightTests(unittest.TestCase):
    def test_exact_one_with_hashes_and_no_changes_to_editions_or_holds(self):
        before = archive()
        first, second = dossier(), dossier("SECOND")
        status, changed = W.plan(before, box(first, second), NOW)
        self.assertEqual(status, "staged for publication")
        prior = {k: v for k, v in changed.items() if k != "spotlights"}
        self.assertEqual(prior, before)
        self.assertNotIn("spotlights", before)
        item, = changed["spotlights"]
        self.assertEqual(item["sym"], "FICT")
        self.assertEqual(item["week"], WEEK)
        self.assertEqual(item["published_at"], "2026-12-05T05:00:00Z")
        self.assertEqual(len(item["metrics"]), 3)
        self.assertEqual(item["edition_sha256"], W.digest(before["editions"][0]))
        self.assertEqual(item["evidence_sha256"], W.digest(first))
        self.assertNotIn("proof", item)

    def test_rerun_immutable_and_old_cases_preserved_indefinitely(self):
        old = {"week": "2025-12-06", "sym": "EARLY", "title": "An older published case", "edition_sha256": "d" * 64}
        before = {**archive(), "spotlights": [old]}
        _, changed = W.plan(before, box(dossier()), NOW)
        self.assertEqual(changed["spotlights"][0], old)
        after = copy.deepcopy(changed)
        after["editions"][0]["studies"][0]["study"] = "A later version."
        self.assertEqual(W.plan(after, box(dossier("NEW")), NOW), ("already published", None))
        _, done = W.plan(archive(), box(dossier()), NOW)
        later = {"ok": True, "editions": [studies("2026-12-12", moment="2026-12-12T03:00:00Z")], "spotlights": done["spotlights"]}
        repeated = dossier()
        repeated["case"]["week"] = "2026-12-12"
        new_clock = datetime(2026, 12, 12, 5, tzinfo=timezone.utc)
        self.assertIsNone(W.plan(later, box(attest(repeated)), new_clock)[1])

    def test_duplicate_inbox_is_ambiguous(self):
        self.assertIn("duplicate", W.plan(archive(), box(dossier(), dossier()), NOW)[0])
        self.assertIsNone(W.plan(archive(), box(dossier(), dossier()), NOW)[1])

    def test_current_completed_unique_week_required(self):
        bads = [[], [studies("2026-11-28")], [studies(WEEK), studies(WEEK)],
                [studies(WEEK, moment="2026-12-06T00:00:00Z")],
                [{**studies(WEEK), "studies": []}]]
        for sub in bads:
            with self.subTest(editions=sub):
                self.assertIsNone(W.plan({**archive(), "editions": sub}, box(dossier()), NOW)[1])

    def test_existing_edition_commitment_pin_is_shared_and_rejects_changed_content(self):
        data = archive()
        e = data["editions"][0]
        e["edition_sha256"] = W.digest(e)
        _, out = W.plan(data, box(dossier()), NOW)
        self.assertEqual(out["spotlights"][0]["edition_sha256"], e["edition_sha256"])
        e["studies"][0]["study"] = "This version was not in the original commitment."
        self.assertEqual(W.plan(data, box(dossier()), NOW), ("edition no longer matches its publication version", None))

    def test_malformed_archive_rejected_instead_of_silently_replacing_history(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "archive.json"
            for malformed in ('{"spotlights":[], "spotlights":[]}', '{"generated_at":NaN}'):
                raw = malformed.encode()
                target.write_bytes(raw)
                with patch.object(W, "ARCHIVE", target), patch("sys.argv", ["weekly_spotlight.py"]), redirect_stdout(io.StringIO()):
                    self.assertEqual(W.main(), 1)
                self.assertEqual(target.read_bytes(), raw)

    def test_held_candidate_skips_without_moving_or_overwriting_holds(self):
        old = archive()
        before = copy.deepcopy(old)
        self.assertIsNone(W.plan(old, box(dossier("HELD")), NOW)[1])
        _, after = W.plan(old, box(dossier("HELD"), dossier()), NOW)
        self.assertEqual(after["spotlights"][0]["sym"], "FICT")
        self.assertEqual(before, old)

    def test_evidence_opt_in_and_exact_hash(self):
        candidate = attest(dossier(), mode="source-verified")
        self.assertIsNone(W.plan(archive(), box(candidate), NOW)[1])
        self.assertIsNotNone(W.plan(archive(), box(candidate), NOW, allow_verified=True)[1])
        candidate["case"]["summary"] = "Edited without re-verification."
        self.assertIsNone(W.plan(archive(), box(candidate), NOW, allow_verified=True)[1])
        candidate = dossier()
        candidate["proof"]["checked_at"] = "2026-12-06T06:00:00Z"
        self.assertIsNone(W.plan(archive(), box(candidate), NOW)[1])
        candidate["proof"]["checked_at"] = "2026-11-01T06:00:00Z"
        self.assertIsNone(W.plan(archive(), box(candidate), NOW)[1])

    def test_metrics_fully_sourced_and_distinct(self):
        variants = []
        row = dossier()
        row["case"]["metrics"].pop()
        variants.append(row)
        row = dossier()
        row["case"]["metrics"][2]["context"] = row["case"]["metrics"][1]["context"]
        variants.append(row)
        row = dossier()
        row["case"]["metrics"][2]["source"] = {"title": "No trace", "url": "https://issuer.site/other.pdf"}
        variants.append(row)
        row = dossier()
        row["primary_sources"][0]["locator"] = ""
        variants.append(row)
        for variant in variants:
            self.assertIsNone(W.plan(archive(), box(attest(variant)), NOW)[1])

    def test_untrusted_sources_and_advice_rejected(self):
        for url in ("http://issuer.site/report", "https://me@issuer.site/report",
                    "https://issuer.site:443/report", "https://issuer.site/report?access_token=X",
                    "https://192.168.0.1/report", "https://issuer.site/", "https://corp.local/filing"):
            row = dossier()
            for item in row["case"]["metrics"]:
                item["source"]["url"] = url
            row["primary_sources"][0]["url"] = url
            with self.subTest(url=url):
                self.assertIsNone(W.plan(archive(), box(attest(row)), NOW)[1])
        for text in ("Buy the stock today.", "Price target: ₹100.", "Profits will grow quickly.", "<script>inline markup</script>"):
            row = dossier()
            row["case"]["evidence"] = text
            self.assertIsNone(W.plan(archive(), box(attest(row)), NOW)[1])

    def test_industry_primary_tables_are_allowed_but_not_media_reprints(self):
        row = dossier()
        row["primary_sources"][0]["kind"] = "industry-primary-data"
        self.assertIsNotNone(W.plan(archive(), box(attest(row)), NOW)[1])
        row["primary_sources"][0]["kind"] = "secondary-article"
        self.assertIsNone(W.plan(archive(), box(attest(row)), NOW)[1])

    def test_missing_evidence_is_byte_stable_and_reports_skip(self):
        with tempfile.TemporaryDirectory() as d:
            target, inbox = Path(d) / "work.json", Path(d) / "missing.json"
            raw = json.dumps(archive(), ensure_ascii=False).encode()
            target.write_bytes(raw)
            with patch.object(W, "ARCHIVE", target), patch.object(W, "INBOX", inbox), patch.object(W, "datetime", wraps=datetime) as clock,                     patch("sys.argv", ["weekly_spotlight.py"]), redirect_stdout(io.StringIO()) as out:
                clock.now.return_value = NOW
                self.assertEqual(W.main(), 0)
            self.assertIn("missing or invalid", out.getvalue())
            self.assertEqual(target.read_bytes(), raw)
            self.assertFalse(inbox.exists())

    def test_write_then_skip_on_actual_disposable_files(self):
        with tempfile.TemporaryDirectory() as d:
            target, inbox = Path(d) / "work.json", Path(d) / "inbox.json"
            target.write_text(json.dumps(archive()), encoding="utf-8")
            inbox.write_text(json.dumps(box(dossier())), encoding="utf-8")
            with patch.object(W, "ARCHIVE", target), patch.object(W, "INBOX", inbox), patch.object(W, "datetime", wraps=datetime) as clock,                     patch("sys.argv", ["weekly_spotlight.py"]), redirect_stdout(io.StringIO()):
                clock.now.return_value = NOW
                self.assertEqual(W.main(), 0)
                first = target.read_bytes()
                self.assertEqual(W.main(), 0)
                self.assertEqual(target.read_bytes(), first)
            self.assertEqual(len(json.loads(first)["spotlights"]), 1)
            self.assertEqual(set(Path(d).iterdir()), {target, inbox})

    def test_existing_writer_retains_spotlights_no_force_and_does_not_send(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            target, screen = root / "archive.json", root / "screen.json"
            previous = {**archive(), "spotlights": [{"week": WEEK, "title": "Pinned historical case"}]}
            target.write_text(json.dumps(previous))
            screen.write_text(json.dumps({"rows": [{"sym": "NEW"}]}))
            with patch.multiple(weekly_reads, OUT=target, SCREEN=screen, pick=lambda rows, _, seed: rows,
                                study_for=lambda r: {"sym": r["sym"], "words": 3, "read_minutes": 1},                                 saturday_of=lambda _: date(2026, 12, 12)),                     patch("weekly_reads.time.sleep"), patch("weekly_reads.send_to_telegram") as sender:
                self.assertEqual(weekly_reads.main(), 0)
                latest = json.loads(target.read_text())
                self.assertEqual(latest["spotlights"], previous["spotlights"])
                self.assertEqual(latest["editions"][1:], previous["editions"])
                sender.assert_not_called()
                after = target.read_bytes()
                with patch.dict("os.environ", {"FORCE_REWRITE": "1"}):
                    self.assertEqual(weekly_reads.main(), 0)
                    self.assertEqual(target.read_bytes(), after)
                target.write_text("{broken")
                self.assertEqual(weekly_reads.main(), 1)
                self.assertEqual(target.read_text(), "{broken")


if __name__ == "__main__":
    unittest.main()
