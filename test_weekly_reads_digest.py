"""Offline tests: neither public CI/network reads nor Telegram sends."""
import copy
import json
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import weekly_reads_digest as d
import weekly_spotlight as producer


WEEK = "2026-12-05"
SHA = "1" * 40


def cases(include_spot=True, **study_fields):
    ed = {"week": WEEK, "written_at": WEEK + "T03:10:00+00:00", "studies": [{
        "sym": "X_Y", "name": "X & Y", "sector": "Finance", "mcap_cr": 12000,
        "read_minutes": 4, "study": "## In one line\n\nAn example with *published* facts.\n\n## Other\n", **study_fields,
    }]}
    ed["edition_sha256"] = d.fingerprint(ed, "edition_sha256")
    spot = {"week": WEEK, "edition_sha256": ed["edition_sha256"], "published_at": WEEK,
            "sym": "NHPC", "title": "What changed in tariff approval?", "summary": "A provisional figure."}
    spot["evidence_sha256"] = d.fingerprint(spot, "evidence_sha256")
    feed = {"ok": True, "editions": [ed], "spotlights": [spot] if include_spot else []}
    return feed, ed, spot if include_spot else None


def html(ed, spot=None, week=WEEK):
    m = f'<nav data-weekly-edition="{week}" data-weekly-edition-sha="{ed["edition_sha256"]}"></nav>'
    return (m + (f'<article id="spotlight-{WEEK}" data-spotlight-edition="{spot["edition_sha256"]}" data-spotlight-evidence="{spot["evidence_sha256"]}"></article>' if spot else "")).encode()


class GitMemory:
    def __init__(self, fail_at=None):
        self.value = {"version": 1, "editions": {}}
        self.saves, self.fail_at = 0, fail_at

    def load(self):
        return copy.deepcopy(self.value)

    def save(self, expected, new):
        assert expected == self.value
        self.saves += 1
        if self.saves == self.fail_at:
            raise d.Held("simulated Git write failure")
        self.value = copy.deepcopy(new)


class TelegramMemory:
    def __init__(self, responses):
        self.responses, self.calls = iter(responses), []

    def send(self, content):
        self.calls.append(content)
        return next(self.responses)


class Tests(unittest.TestCase):
    def test_pinned_artifact_and_live_anchor_have_same_exact_version(self):
        artifact, ed, spot = cases()
        get = Mock(side_effect=[json.dumps(artifact).encode(), html(ed, spot)])
        self.assertEqual(d.verified_content(get, SHA, WEEK, 0), (ed, spot))
        self.assertEqual(get.call_args_list[0].args[0], d.PINNED_FEED.format(sha=SHA))
        self.assertEqual(get.call_args_list[1].args[0], d.ALPHA_READS)

    def test_stale_edition_stale_spotlight_wrong_anchor_or_duplicate_are_not_public_proof(self):
        artifact, ed, spot = cases()
        good = html(ed, spot)
        stale = [html(ed, spot, week="2026-11-28"), html(ed, None),
                 good.replace(b"spotlight-2026-12-05", b"spotlight-2026-11-28"),
                 good.replace(spot["evidence_sha256"].encode(), b"0" * 64),
                 good + html(ed, spot)]
        for page in stale:
            get = Mock(side_effect=[json.dumps(artifact).encode(), page])
            with self.assertRaisesRegex(d.Held, "did not render"):
                d.verified_content(get, SHA, WEEK, 0)

    def test_wait_rechecks_until_exact_edition_then_stops(self):
        artifact, ed, spot = cases()
        starts = list()
        get = Mock(side_effect=[json.dumps(artifact).encode(), b"old edition", html(ed, spot)])
        self.assertEqual(d.verified_content(get, SHA, WEEK, 31, monotonic=lambda: 0, sleep=starts.append), (ed, spot))
        self.assertEqual(starts, [30])

    def test_same_week_only_and_regular_digest_still_works_without_a_spotlight(self):
        artifact, ed, _ = cases(False)
        artifact["spotlights"] = [{"week": "2026-11-28", "title": "stale do not include"}]
        regular, spot = d.selected(artifact, WEEK)
        self.assertIsNone(spot)
        self.assertTrue(d.public_matches(html(ed).decode(), regular, spot))
        msg = d.format_digest(regular, spot)[0]
        self.assertIn("Weekly reads", msg)
        self.assertIn("An example with published facts", msg)
        self.assertNotIn("stale do not include", msg)
        self.assertNotIn("Research Spotlight", msg)

    def test_bad_bound_revision_does_not_become_a_regular_digest(self):
        artifact, ed, spot = cases()
        spot["edition_sha256"] = "a" * 64
        with self.assertRaisesRegex(d.Held, "Spotlight fingerprint"):
            d.selected(artifact, WEEK)
        spot["edition_sha256"] = ed["edition_sha256"]
        ed["studies"][0]["name"] = "unverified mutation"
        with self.assertRaisesRegex(d.Held, "edition fingerprint"):
            d.selected(artifact, WEEK)

    def test_one_spotlight_and_regular_studies_escaped_with_every_part_bounded(self):
        _, ed, spot = cases(name="A" * 240, study="!" * 235)
        ed["studies"] *= 12
        msg = d.format_digest(ed, spot)
        self.assertGreater(len(msg), 1)
        self.assertTrue(all(d.tg_length(x) <= d.MAX_MESSAGE for x in msg))
        self.assertEqual("\n".join(msg).count("Research Spotlight"), 1)
        self.assertTrue(any(r"X\_Y" in m for m in msg))
        self.assertIn("](https://alpha.askakshay.com/reads/#spotlight-" + WEEK + ")", msg[0])
        self.assertIn("Read them: https://alpha\\.askakshay\\.com/reads/", msg[-1])

    def test_reserve_before_post_and_no_duplicates_on_repeated_same_week(self):
        _, ed, _ = cases(False)
        store = GitMemory()
        tg = TelegramMemory([("accepted", 81), ("accepted", 82)])
        msgs = ["part one", "part two"]
        d.deliver(WEEK, SHA, ed["edition_sha256"], msgs, store, tg, sleep=lambda _: None)
        self.assertEqual(tg.calls, msgs)
        self.assertEqual(store.saves, 4)
        d.deliver(WEEK, SHA, ed["edition_sha256"], msgs, store, tg, sleep=lambda _: None)
        self.assertEqual(tg.calls, msgs)
        self.assertEqual(list(store.value["editions"].values())[0]["parts"]["2"], {"status": "accepted", "receipt_verified": True})
        self.assertNotIn("part two", json.dumps(store.value))
        self.assertNotIn("message_id", json.dumps(store.value))
        with self.assertRaisesRegex(d.Held, "content changed"):
            d.deliver(WEEK, "2" * 40, "b" * 64, ["different copy"], store, tg)

    def test_failed_reservation_sends_nothing(self):
        tg = TelegramMemory([("accepted", 82)])
        store = GitMemory(fail_at=1)
        with self.assertRaises(d.Held):
            d.deliver(WEEK, SHA, "a" * 64, ["a"], store, tg)
        self.assertEqual(tg.calls, [])

    def test_timeout_or_ack_commit_failure_never_reposts_and_never_sends_next(self):
        for store, answer in [(GitMemory(), ("unknown", None)), (GitMemory(fail_at=2), ("accepted", 82))]:
            tg = TelegramMemory([answer])
            with self.assertRaises(d.Held):
                d.deliver(WEEK, SHA, "a" * 64, ["one", "two"], store, tg)
            self.assertEqual(tg.calls, ["one"])
            with self.assertRaisesRegex(d.Held, "no automatic retry"):
                d.deliver(WEEK, SHA, "a" * 64, ["one", "two"], store, tg)
            self.assertEqual(tg.calls, ["one"])

    def test_explicit_rejection_allows_retry_only_of_that_part(self):
        store = GitMemory()
        tg = TelegramMemory([("accepted", 1), ("rejected", None), ("accepted", 2)])
        with self.assertRaisesRegex(d.Held, "explicitly rejected part 2"):
            d.deliver(WEEK, SHA, "a" * 64, ["one", "two"], store, tg, sleep=lambda _: None)
        d.deliver(WEEK, SHA, "a" * 64, ["one", "two"], store, tg)
        self.assertEqual(tg.calls, ["one", "two", "two"])

    def test_fresh_main_must_still_match_public_version_and_not_be_on_hold(self):
        artifact, ed, spot = cases()
        d.assert_same_current(artifact, WEEK, ed["edition_sha256"], spot["evidence_sha256"])
        with self.assertRaisesRegex(d.Held, "unique current edition"):
            d.assert_same_current({**artifact, "editions": [ed, copy.deepcopy(ed)]}, WEEK, ed["edition_sha256"], spot["evidence_sha256"])
        with self.assertRaisesRegex(d.Held, "no longer carries"):
            d.assert_same_current(artifact, WEEK, ed["edition_sha256"], "b" * 64)
        ed["studies"][0]["review"] = {"status": "under_review", "editorial_hold": True}
        with self.assertRaisesRegex(d.Held, "editorial hold"):
            d.assert_same_current(artifact, WEEK, ed["edition_sha256"], spot["evidence_sha256"])

    def test_correction_between_reservation_and_post_never_sends(self):
        store, tg = GitMemory(), TelegramMemory([("accepted", 1)])
        proof = Mock(side_effect=[None, d.Held("latest publication changed")])
        with self.assertRaisesRegex(d.Held, "latest publication changed"):
            d.deliver(WEEK, SHA, "a" * 64, ["one"], store, tg, assert_current=proof)
        self.assertEqual(tg.calls, [])
        self.assertEqual(list(store.value["editions"].values())[0]["parts"]["1"]["status"], "reserved")
        with self.assertRaisesRegex(d.Held, "no automatic retry"):
            d.deliver(WEEK, SHA, "a" * 64, ["one"], store, tg)
        self.assertEqual(tg.calls, [])

    def test_git_receipt_write_is_nonforce_and_stopped_by_changed_remote_state(self):
        expected, written = {"version": 1, "editions": {}}, {"version": 1, "editions": {"test-key": {}}}
        store = d.GitReceipts()
        store.path, store.git = Mock(), Mock()
        with patch.object(store, "load", return_value=expected):
            store.save(expected, written)
        self.assertEqual(store.git.call_args_list[-1].args, ("push", "origin", "HEAD:refs/heads/main"))
        self.assertTrue(all("--force" not in call.args for call in store.git.call_args_list))
        store.git.reset_mock()
        store.path.reset_mock()
        with patch.object(store, "load", return_value=written), self.assertRaisesRegex(d.Held, "another delivery attempt"):
            store.save(expected, written)
        store.path.write_text.assert_not_called()
        store.git.assert_not_called()

    def test_producer_to_public_alpha_to_delivery_is_compatible_offline(self):
        previous, ed, _ = cases(False)
        ed["studies"][0]["sym"] = "LONGFORM"
        ed["studies"][0]["review"] = {"status": "machine_checked"}
        ed["edition_sha256"] = producer.digest({k: v for k, v in ed.items() if k != "edition_sha256"})
        filing = {"title": "Fictional issuer filing", "url": "https://issuer.site/research/filing.pdf#page=4"}
        sources = [{**filing, "kind": "issuer-filing", "locator": "Page 4, consolidated statements"}]
        story = {"week": WEEK, "sym": "FICT", "name": "Fictional Company", "sector": "Industrial",
                 "title": "What changed in the filing?", "summary": "Compare the company’s revenue and cash receipts.",
                 "metrics": [{"figure": figure, "context": context, "source": filing}
                             for figure, context in [("₹43 cr", "Quarterly revenue"), ("+5%", "Quarterly year-on-year growth"),
                                                     ("₹9 cr", "Half-year operating cash flow")]],
                 "evidence": "The filing reports the two periods separately.",
                 "counterpoint": "The balance sheet does not allocate receivables by product.",
                 "checkpoint": {"text": "Check the next regulatory filing.", "source": filing}}
        row = {"case": story, "primary_sources": sources,
               "proof": {"kind": "owner-approved", "attested_by": "Fictional QA reviewer",
                         "checked_at": "2026-12-04T12:00:00Z",
                         "content_sha256": producer.digest({"case": story, "primary_sources": sources})}}
        status, archive = producer.plan(previous, {"schema": producer.SCHEMA, "candidates": [row]},
                                        datetime(2026, 12, 5, 5, tzinfo=timezone.utc))
        self.assertEqual(status, "staged for publication")
        card, = archive["spotlights"]
        self.assertEqual(card["evidence_sha256"], producer.digest(row))  # Opaque published identity, not recomputed over display fields.
        source = Mock(side_effect=[json.dumps(archive).encode(), html(ed, card)])
        live_ed, live_card = d.verified_content(source, SHA, WEEK, 0)
        self.assertEqual(live_card, card)
        d.assert_same_current(archive, WEEK, live_ed["edition_sha256"], live_card["evidence_sha256"])
        receipt_store, sender = GitMemory(), TelegramMemory([("accepted", 91)])
        d.deliver(WEEK, SHA, live_ed["edition_sha256"], d.format_digest(live_ed, live_card), receipt_store, sender)
        self.assertIn("spotlight-" + WEEK, sender.calls[0])
        self.assertIn("LONGFORM", sender.calls[0])
        self.assertEqual(len(sender.calls), 1)

    def test_telegram_ack_must_be_explicit_and_bound_to_existing_recipient(self):
        tg = d.Telegram("test", "-123")
        examples = [
            (200, {"ok": True, "result": {"message_id": 24, "chat": {"id": -123}}}, ("accepted", 24)),
            (200, {"ok": True, "result": {"message_id": 24, "chat": {"id": -999}}}, ("unknown", None)),
            (200, {"ok": True, "result": {"message_id": True, "chat": {"id": -123}}}, ("unknown", None)),
            (429, {"ok": False, "error_code": 429}, ("rejected", None)),
            (502, {"ok": False, "error_code": 502}, ("unknown", None)),
        ]
        for status, body, expected in examples:
            response = Mock(status=status, read=lambda _: json.dumps(body).encode())
            stream = Mock()
            stream.__enter__ = Mock(return_value=response)
            stream.__exit__ = Mock(return_value=False)
            with patch.object(d, "http_open", return_value=stream) as send:
                self.assertEqual(tg.send("message"), expected)
                self.assertEqual(send.call_args.args[0].get_method(), "POST")
                self.assertEqual(json.loads(send.call_args.args[0].data)["chat_id"], "-123")
        with patch.object(d, "http_open", side_effect=TimeoutError):
            self.assertEqual(tg.send("message"), ("unknown", None))


if __name__ == "__main__":
    unittest.main()
