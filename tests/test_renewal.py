"""续办失效查词、并发只出一份、签发回执重试与签发时见证复核。"""
import threading

from domain.seed import ACCESSION, SCOPE
from runtime import dispatch, storage
from tests import IntakeCase


class RenewalTests(IntakeCase):
    def renew(self, old="LOOKUP-FIRST", new="LOOKUP-RENEWED", **extra):
        return self.call("lookup.renew", {"lookup": old, "renewed_lookup": new, **extra})

    def test_renewal_reranks_latest_material_and_carries_permitted_manual_choice(self):
        first = self.search()
        self.assertEqual(first["selected_term"], "TERM-AIR")
        # The conservator explicitly confirms the reviewed term before the physical evidence changes.
        chosen = self.call("lookup.choose", {"lookup": "LOOKUP-FIRST", "term": "TERM-AIR"}, "operator")
        self.assertTrue(chosen["manual_selection"])
        # A new witness obligation makes the original lookup stale before it is satisfied.
        self.call("care.restrict", self.condition())
        self.denies("lookup.view", {"lookup": "LOOKUP-FIRST"}, "lookup_stale")
        self.denies("lookup.renew", {"lookup": "LOOKUP-FIRST", "renewed_lookup": "LOOKUP-RENEWED"},
                    "forbidden", role="viewer")
        self.call("care.witness", {
            "accession": ACCESSION, "expected_revision": 3, "constraint": "CARE-AIR",
            "receipt": "WITNESS-SIDE", "decision": "supported", "note": "侧面签样已记录",
        }, "operator")
        renewed = self.renew()
        self.assertFalse(renewed["already_renewed"])
        self.assertEqual(renewed["renewed_from"], "LOOKUP-FIRST")
        self.assertEqual(renewed["lookup"], "LOOKUP-RENEWED")
        self.assertNotEqual(renewed["version_digest"], first["version_digest"])
        self.assertEqual(renewed["selected_term"], "TERM-AIR")
        self.assertEqual(renewed["selection"], "carried")
        self.assertEqual(renewed["results"][0]["care_status"], "supported")
        detail = self.call("lookup.view", {"lookup": "LOOKUP-RENEWED"})
        self.assertEqual(detail["selected_term"], "TERM-AIR")
        self.assertEqual(detail["manual_selection"], 1)

    def test_changed_edition_drops_carried_choice_and_waits_for_reselection(self):
        self.search()
        self.call("lookup.choose", {"lookup": "LOOKUP-FIRST", "term": "TERM-AIR"}, "operator")
        self.call("glossary.draft", self.variant())
        self.publish()
        renewed = self.renew()
        self.assertEqual(renewed["selection"], "reselect")
        self.assertIsNone(renewed["selected_term"])
        self.assertEqual(renewed["status"], "choose_term")
        self.assertEqual(renewed["results"][0]["term"], "TERM-AIR")
        self.assertEqual(renewed["results"][0]["edition"], 2)
        chosen = self.call("lookup.choose", {"lookup": "LOOKUP-RENEWED", "term": "TERM-AIR"}, "operator")
        self.assertEqual(chosen["selected_term"], "TERM-AIR")

    def test_two_simultaneous_renewals_yield_one_new_lookup(self):
        self.search()
        self.call("care.restrict", self.condition())
        outcomes, errors = [], []

        def worker(new_code):
            try:
                outcomes.append(dispatch.invoke(
                    "lookup.renew", {"lookup": "LOOKUP-FIRST", "renewed_lookup": new_code},
                    "admin", self.path,
                ))
            except Exception as error:  # pragma: no cover - surfaced in the assertions below
                errors.append(error)

        threads = [threading.Thread(target=worker, args=(code,))
                   for code in ("LOOKUP-RENEWED", "LOOKUP-DUPLICATE")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertFalse(errors)
        created = {item["lookup"] for item in outcomes}
        self.assertEqual(len(created), 1)
        survivor = next(iter(created))
        self.assertEqual(len({item["version_digest"] for item in outcomes}), 1)
        self.assertEqual(sum(1 for item in outcomes if item["already_renewed"]), 1)
        # Repeating the same continuation later still returns the single existing new lookup.
        again = self.renew(new=survivor)
        self.assertTrue(again["already_renewed"])
        self.assertEqual(again["lookup"], survivor)
        with storage.transaction(self.path, write=False) as conn:
            sessions = conn.execute(
                "SELECT count(*) FROM lookup_sessions WHERE code IN ('LOOKUP-RENEWED','LOOKUP-DUPLICATE')"
            ).fetchone()[0]
            links = conn.execute("SELECT count(*) FROM lookup_renewals").fetchone()[0]
        self.assertEqual(sessions, 1)
        self.assertEqual(links, 1)

    def test_renewed_lookup_reference_cannot_link_two_prior_lookups(self):
        self.search()
        self.search("漂洗", code="LOOKUP-OTHER")
        self.renew()
        self.denies("lookup.renew", {"lookup": "LOOKUP-OTHER", "renewed_lookup": "LOOKUP-RENEWED"},
                    "renewal_conflict")

    def test_reissued_receipt_reuses_original_packet_without_new_data_packet(self):
        self.search()
        other = self.search("漂洗", code="LOOKUP-OTHER")
        self.assertEqual(other["selected_term"], "TERM-RINSE")
        issued = self.issue()
        self.assertFalse(issued["replayed"])
        retry = self.call("packet.issue", {
            "lookup": "LOOKUP-FIRST", "packet": "PACKET-ISSUE", "requested_for": "遗失回执后重试",
        })
        self.assertTrue(retry["replayed"])
        self.assertEqual(retry["digest"], issued["digest"])
        self.assertEqual(retry["content"]["term"]["code"], "TERM-AIR")
        with storage.transaction(self.path, write=False) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM care_packets").fetchone()[0], 1)
        # The original packet reference cannot be re-pointed at another lookup.
        self.denies("packet.issue", {
            "lookup": "LOOKUP-OTHER", "packet": "PACKET-ISSUE", "requested_for": "把原包挂到别的查词",
        }, "packet_conflict")
        # A second packet reference for the same already-served lookup is also refused.
        self.denies("packet.issue", {
            "lookup": "LOOKUP-FIRST", "packet": "PACKET-OTHER", "requested_for": "另取一个包",
        }, "packet_conflict")

    def test_stale_original_packet_reports_status_only_on_retry(self):
        self.search()
        issued = self.issue()
        self.call("glossary.draft", self.variant())
        self.publish()
        retry = self.call("packet.issue", {
            "lookup": "LOOKUP-FIRST", "packet": issued["packet"], "requested_for": "回执丢失再重试",
        })
        self.assertTrue(retry["replayed"])
        self.assertEqual(retry["status"], "stale")
        self.assertNotIn("content", retry)
        self.assertIn("reason", retry)
        with storage.transaction(self.path, write=False) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM care_packets").fetchone()[0], 1)

    def test_witness_change_at_issue_time_sends_packet_back_for_renewal(self):
        self.search()
        self.call("care.restrict", self.condition())
        self.call("care.witness", {
            "accession": ACCESSION, "expected_revision": 3, "constraint": "CARE-AIR",
            "receipt": "WITNESS-SIDE", "decision": "supported", "note": "首轮侧面见证通过",
        }, "operator")
        renewed = self.renew()
        # A newer observation rejects the witness after the lookup was continued.
        self.call("care.restrict", self.condition(constraint="CARE-AIR-2", action="air",
                                                  expected_revision=3, evidence_ref="PROOF-SECOND"))
        self.denies("lookup.view", {"lookup": renewed["lookup"]}, "lookup_stale")
        self.denies("packet.issue", {
            "lookup": renewed["lookup"], "packet": "PACKET-LATE", "requested_for": "见证变动当天签发",
        }, "lookup_stale")
        with storage.transaction(self.path, write=False) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM care_packets").fetchone()[0], 0)
