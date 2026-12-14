"""Post-commit, zero-cost recommendation for an explicitly selected synthetic course."""
import json
import logging
import os
from decimal import Decimal
from pathlib import Path
import subprocess
import sys

from sqlalchemy.ext.asyncio import async_sessionmaker

from research_adapter import AdapterError, ResearchAdapter
from src.education import business as b
from src.education import recommendation_import as ri
from src.education.recommendation_grades import PROFILE_READY_EVENT, register_profile


class OfflineDecision:
    """Supply one deterministic local response. The normal B validators still run."""

    def __init__(self, profile, targets):
        by_code = {}
        for obs in profile["observations"]:
            if obs["status"] == "Bad" and (obs["concept_id"], obs["evidence_id"]) in targets:
                by_code[obs["concept_id"]] = obs
        # Each target must refer to the latest effective answer, even after a correction.
        self.observations = list(by_code.values())

    def complete_validated(self, stage, prompt, validate):
        if stage != "recommend_direct":
            raise AdapterError("UNSUPPORTED_OPERATION")
        selected = self.observations
        result = {
            "decision": "recommend" if selected else "insufficient_evidence",
            "selected_candidate_id": None,
            "concept_ids": [obs["concept_id"] for obs in selected],
            "evidence_ids": list(dict.fromkeys(obs["evidence_id"] for obs in selected)),
            "relation_ids": [], "uncertainties": [],
            "reason": ("离线演示，根据最近一次有效作答安排针对性练习。"
                       + " ".join(o["description"] for o in selected))[:850]
                      if selected else "最近的作答没有明确的待巩固问题，可继续完成课程作业。",
        }
        validate(result)
        return result


def offline_adapter(storage, current, *, targets):
    from profiling.run_store import RunStore, fingerprint
    from recommendation.context import prepare_context
    from recommendation.runner import run_recommendation

    def local_response(argv, *, cwd, timeout):
        # This transport has no credentials and never launches a subprocess.
        def argument(key):
            return argv[argv.index(key) + 1]

        profile = json.loads(Path(argument("--profile")).read_text(encoding="utf-8"))
        catalog = json.loads(Path(argument("--catalog")).read_text(encoding="utf-8"))
        if profile.get("provenance") != "demo" or profile.get("method_kind") != "research_prototype":
            raise AdapterError("FIXTURE_SCOPE_MISMATCH")
        scope = []
        for code in argv[argv.index("--scope")+1:]:
            if code.startswith("--"):
                break
            scope.append(code)
        context = prepare_context(catalog, student_id=argument("--student"), profile=profile,
                                  allowed_concept_ids=scope, requirements=[
                                      x.split("=", 1)[1] for x in argv if x.startswith("--requirement=")])
        identity = dict(model="offline-observation-demo-v1", strategy="B",
                        context_sha256=fingerprint(context), targets=sorted(targets))
        with RunStore(Path(argument("--output")), identity, 1) as store:
            run_recommendation(store, OfflineDecision(profile, targets), context)
        return subprocess.CompletedProcess(argv, 0)

    return ResearchAdapter(storage, current, transport=local_response, fixture_transport=True,
                           interpreter=Path(sys.executable))


async def after_grade(engine, org, course, grade_id):
    """Consume only this grade's committed event. Failure cannot undo teacher grading."""
    if not (grade_id and b.demo_profile_autorun(course)):
        return
    from src.education.recommendation_worker import run_one
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        inputs = Path(os.environ["EA_RECOMMENDATION_INPUT_STORE"]).expanduser()
        store = Path(os.environ["EA_RECOMMENDATION_STORE"]).expanduser()
        async with sessions() as db:
            event = await b.one(db, """
                SELECT o.* FROM ea.outbox_event o JOIN ea.profile_version p ON p.id=o.aggregate_id
                WHERE o.org_id=:org AND o.course_id=:course AND o.event_type=:kind
                  AND p.org_id=o.org_id AND p.course_id=o.course_id AND p.trigger_grade_id=:grade
                  AND p.provenance='demo' AND p.research_fields->'profiling_mode'->>'mode'='fixture'
                  AND o.published_at IS NULL AND o.dead_letter_at IS NULL
                FOR UPDATE OF o SKIP LOCKED""", org=org, course=course, grade=grade_id, kind=PROFILE_READY_EVENT)
            if not event:
                return
            job = await register_profile(db, event, Decimal(0), inputs, allow_demo=True)
            profile = await b.one(db, "SELECT * FROM ea.profile_version WHERE id=:id", id=event["aggregate_id"])
            points = await ri.observed_practice_points(db, profile)
            records = {row["evidence_id"]: row["record_id"] for row in profile["evidence_manifest"]}
            targets = {(p["code"], records[str(p["evidence_id"])]) for p in points}
            await b.execute(db, """UPDATE ea.outbox_event SET published_at=now(),
                delivery_attempts=delivery_attempts+1 WHERE id=:id""", id=event["id"])
            await db.commit()
        await run_one(sessions, job, Decimal(0), 1, inputs, store, None,
                      allow_demo_grades=True, offline_targets=targets)
    except Exception as exc:
        logging.getLogger(__name__).warning("Local recommendation unavailable (%s)", getattr(exc, "code", type(exc).__name__))
