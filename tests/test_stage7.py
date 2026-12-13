"""Offline checks for durable execution and authorized spending."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from agent.provider import ModelError
from checkpoints import Checkpoints
from scored import pilot_checks
from scored_providers import MEDIA_ATTEMPT_RESERVATION


class ScoredCheckpointTests(TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.path = Path(self.directory) / "run.sqlite"
        self.identity = {"release": "fixture", "model": "fixture"}
        self.db = Checkpoints(self.path, self.identity, Decimal("2"))
        self.addCleanup(self.db.db.close)

    def test_success_reused_failed_case_retried_once_and_original_kept(self):
        self.assertEqual(self.db.claim("case_1", False), 1)
        self.db.finish("case_1", 1, {"status": "REVIEW"})
        self.assertIsNone(self.db.claim("case_1", True))
        self.assertEqual(self.db.claim("case_2", False), 1)
        self.db.finish("case_2", 1, {"status": "FAIL"})
        self.assertIsNone(self.db.claim("case_2", False))
        self.assertEqual(self.db.claim("case_2", True), 2)
        self.db.finish("case_2", 2, {"status": "PASS"})
        self.assertEqual([result["status"] for case, _, result in self.db.records() if case == "case_2"],
                         ["FAIL", "PASS"])
        self.assertIsNone(self.db.claim("case_2", True))

    def test_resume_reserves_unknown_request_and_checks_release(self):
        self.db.claim("case_1", False)
        self.db.charge("case_1", 1, "gemini", MEDIA_ATTEMPT_RESERVATION)
        with self.assertRaisesRegex(ValueError, "Checkpoint release"):
            Checkpoints(self.path, {"release": "different"}, Decimal("2"))
        second = Checkpoints(self.path, self.identity, Decimal("2"))
        try:
            self.assertEqual(second.claim("case_1", False), 2)
            self.assertEqual(second.spending(), (Decimal(0), MEDIA_ATTEMPT_RESERVATION))
            with self.assertRaisesRegex(ModelError, "authorized_cost_limit"):
                second.charge("case_1", 2, "gemini", MEDIA_ATTEMPT_RESERVATION)
        finally:
            second.db.close()

    def test_parallel_reservations_never_oversubscribe(self):
        def reserve(index):
            try:
                return self.db.charge(f"case_{index}", 1, "gemini", MEDIA_ATTEMPT_RESERVATION)
            except ModelError:
                return None

        with ThreadPoolExecutor(max_workers=4) as pool:
            charges = [charge for charge in pool.map(reserve, range(5)) if charge is not None]
        self.assertEqual(len(charges), 1)
        self.db.settle(charges[0], Decimal("0.01"))
        self.assertEqual(self.db.spending(), (Decimal("0.01"), Decimal(0)))
        self.assertIsInstance(reserve(7), int)

    def test_pilot_cannot_be_satisfied_without_recorded_results(self):
        self.assertFalse(any(pilot_checks({}).values()))

    def test_original_plan_is_preserved_if_replacement_fails(self):
        from scored import best_records

        self.db.claim("case_1", False)
        self.db.finish("case_1", 1, {"status": "FAIL", "row": {"case_id": "case_1"}})
        self.db.claim("case_1", True)
        self.db.finish("case_1", 2, {"status": "FAIL", "row": None})
        self.db.record_audit("case_1", 1, {"status": "REVIEW", "row": {"case_id": "case_1"}})
        selected, superseded = best_records(self.db)
        self.assertEqual(selected["case_1"]["status"], "REVIEW")
        self.assertEqual(superseded, [{"status": "FAIL", "row": None}])
        self.assertEqual(self.db.records(original=True)[0][2]["status"], "FAIL")

    def test_gemini_nonbillable_http_error_does_not_release_uncertain_charge(self):
        for case, error in (("case_1", "provider_http_429"), ("case_2", "provider_network_error")):
            self.db.claim(case, False)
            self.db.charge(case, 1, "gemini", Decimal("0.5"))
            self.db.finish(case, 1, {"status": "FAIL", "wire": {"run": {"events": [
                {"provider_attempts": [{"error": error}]}
            ]}}})
        self.assertEqual(self.db.reconcile_gemini_http_rejections(), 1)
        self.assertEqual(self.db.spending(), (Decimal(0), Decimal("0.5")))
        self.assertEqual(self.db.reconcile_gemini_http_rejections(), 0)
