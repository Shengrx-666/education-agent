import sys
import unittest
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root), str(root.parents[2])]
from item_jobs import progress, public_rows, collect, retry_rows
from generation_candidate import CandidateVersion, CandidateError


class ItemJobs(unittest.IsolatedAsyncioTestCase):
    async def test_retry_keeps_other_items_private(self):
        rows = progress(dict(kind="exercise", difficulty="standard", sections=[
            dict(type="short_answer", count=3, points=5)]))
        calls = []
        async def save():
            pass
        async def generate(index, prior):
            calls.append(index)
            if index == 1 and len(calls) == 2:
                raise CandidateError("GENERATION_REJECTED")
            if len(calls) == 4:
                self.assertEqual(prior, ["甲", "丙"])
            return CandidateVersion({"questions":[{"prompt":"甲乙丙"[index]}]}, {"answers":["secret"]}, "hash", {})
        self.assertIsNone(await collect(rows, generate, save))
        self.assertNotIn("secret", str(public_rows(rows)))
        with self.assertRaises(ValueError):
            retry_rows(rows, 1)
        versions = await collect(retry_rows(rows, 2), generate, save)
        self.assertEqual(calls,[0,1,2,1])
        self.assertEqual(len(versions),3)
        self.assertEqual(rows[1]["status"],"failed")

    async def test_unknown_outcome_cannot_be_retried(self):
        rows = progress(dict(kind="exercise", difficulty="standard", sections=[
            dict(type="boolean", count=1, points=5)]))
        async def save():
            pass
        async def uncertain(index, prior):
            raise CandidateError("JOB_OUTCOME_UNKNOWN")
        self.assertIsNone(await collect(rows, uncertain, save))
        self.assertEqual(rows[0]["status"], "unknown")
        with self.assertRaises(ValueError):
            retry_rows(rows, 1)
