"""Teacher-only assessment work. Persist completed versions between paid item jobs."""
from copy import deepcopy
from dataclasses import asdict

from generation.assessment import item_plan, is_duplicate
from generation.budget import EXHAUSTED, NO_PRICE
from generation_candidate import CandidateError, CandidateVersion


def progress(plan):
    return [dict(spec, number=i, status="pending") for i,spec in enumerate(item_plan(plan),1)]


def public_rows(rows):
    return [{key: row[key] for key in ("number","type","difficulty","status","error") if key in row}
            for row in rows]


def retry_rows(previous, number):
    rows = deepcopy(previous)
    if (not 1 <= number <= len(rows) or rows[number-1]["status"] != "failed"
            or any(row["status"] not in ("succeeded", "failed") for row in rows)):
        raise ValueError("只能重试已明确失败的题目")
    rows[number-1].pop("error", None)
    rows[number-1]["status"] = "pending"
    return rows


async def collect(rows, generate, save):
    for index, row in enumerate(rows):
        if row["status"] != "pending":
            continue
        prior = [r["version"]["content"]["questions"][0]["prompt"]
                 for r in rows if r["status"] == "succeeded"]
        row["status"] = "running"
        await save()
        try:
            version = await generate(index, prior)
            if is_duplicate(version.content["questions"][0]["prompt"], prior):
                raise CandidateError("DUPLICATE_QUESTION")
            row.update(status="succeeded", version=asdict(version))
        except CandidateError as exc:
            code = str(exc)
            if "UNKNOWN" in code or "TIMEOUT" in code:
                row.update(status="unknown", error=code)
            else:
                row.update(status="failed", error=code)
            if row["status"] == "unknown" or code in (EXHAUSTED, NO_PRICE):
                for remaining in rows[index+1:]:
                    if remaining["status"] == "pending":
                        remaining.update(status="failed", error="GENERATION_NOT_ATTEMPTED")
                await save()
                return None
        await save()
    if all(r["status"] == "succeeded" for r in rows):
        return [CandidateVersion(**r["version"]) for r in rows]
    return None
