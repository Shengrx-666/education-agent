"""Personal practice links the latest marks to the original concept and diagnosed item."""
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import unittest


API = Path(__file__).resolve().parents[2] / 'upstream/learnhouse/apps/api/src/education'
spec = spec_from_file_location('practice_outcome', API / 'practice_outcome.py')
module = module_from_spec(spec)
spec.loader.exec_module(module)


class PracticeOutcomeTests(unittest.TestCase):
    def setUp(self):
        self.origin = dict(submission_id='source', item_id='q4', grade_revision_id='g1',
                           knowledge_point_id='kp', concept_code='java.condition',
                           error_subtype='boundary_omission')
        self.practice = dict(knowledge_point_id='kp', concept_id='java.condition', item_id='q2',
                             strategy='targeted', matched_errors=['boundary_omission'],
                             origin_issues=[self.origin])
        self.initial = dict(id='g1', submission_id='source', submitted_at=1, provenance='demo',
                            score=16, maximum_score=20, outcome_scores=[dict(item_id='q4', score=6)])
        self.latest = dict(id='g2', submission_id='follow', submitted_at=2, provenance='demo',
                           score=5, maximum_score=5, outcome_scores=[dict(item_id='q2', score=5)],
                           personal_practice=self.practice)
        self.before = dict(self.origin, status='Bad', evidence_id='original-evidence',
                           item_grade=dict(score=6, max_score=10))
        self.after = dict(self.before, status='Good', item_id='q2', submission_id='follow',
                          grade_revision_id='g2', evidence_id='followup-evidence',
                          item_grade=dict(score=5, max_score=5), error_subtype='none')
        self.observations = [self.before, self.after]
        self.profile = dict(research_fields=dict(observations=dict(items=self.observations)),
                            evidence_manifest=[dict(evidence_id=obs['evidence_id']) for obs in self.observations])
        self.grades = [self.latest, self.initial]

    def view(self, teacher=False):
        return module.practice_outcomes(self.grades, self.profile, teacher=teacher)

    def test_target_and_current_assessment_required_for_improvement(self):
        student, = self.view()
        self.assertEqual(student['status'], 'improved')
        self.assertEqual(set(student), {'status', 'label', 'summary', 'suggestion', 'knowledge_point_id'})
        self.assertNotIn('evidence', json.dumps(student))
        teacher, = self.view(teacher=True)
        self.assertEqual(teacher['before'], dict(evidence_id='original-evidence', item_id='q4',
                                                 score=6, maximum_score=10))
        self.assertEqual(teacher['after']['score'], 5)
        self.assertEqual(teacher['after']['evidence_id'], 'followup-evidence')
        self.practice['matched_errors'] = []
        self.assertEqual(self.view()[0]['status'], 'inconclusive')
        self.practice['matched_errors'] = ['boundary_condition']
        self.assertEqual(self.view()[0]['status'], 'improved')

    def test_regrade_keeps_one_round_and_rechecks_original_problem(self):
        self.latest.update(id='g3', score=4, outcome_scores=[dict(item_id='q2', score=4)])
        self.assertEqual(self.view()[0]['status'], 'inconclusive')
        self.after.update(grade_revision_id='g3', status='Bad', error_subtype='boundary_omission',
                          item_grade=dict(score=4, max_score=5))
        self.assertEqual([r['status'] for r in self.view()], ['recurring'])
        self.after['error_subtype'] = 'syntax_error'
        self.assertEqual(self.view()[0]['status'], 'inconclusive')
        self.initial.update(id='g4', score=20, outcome_scores=[dict(item_id='q4', score=10)])
        self.before.update(grade_revision_id='g4', status='Good', error_subtype='none',
                           item_grade=dict(score=10, max_score=10))
        self.assertEqual(self.view()[0]['status'], 'not_comparable')

    def test_total_or_wrong_concept_cannot_establish_progress(self):
        for key, value in [('knowledge_point_id', 'other'), ('concept_code', 'other'),
                           ('item_id', 'q1'), ('status', 'Unknown'), ('evidence_id', 'revoked'),
                           ('item_grade', dict(score=0, max_score=5))]:
            with self.subTest(field=key):
                changed = dict(self.after)
                self.after[key] = value
                self.assertEqual(self.view()[0]['status'], 'inconclusive')
                self.after.update(changed)
        self.latest['outcome_scores'] = []
        self.assertEqual(self.view()[0]['status'], 'inconclusive')
        self.assertNotIn('after', self.view(teacher=True)[0])

    def test_contradictory_grade_and_observation_require_review(self):
        self.after.update(status='Bad', error_subtype='boundary_omission')
        self.assertEqual(self.view()[0]['status'], 'inconclusive')
        self.after.update(status='Good', error_subtype='none')
        self.latest['outcome_scores'][0]['maximum_score'] = 10
        self.assertEqual(self.view()[0]['status'], 'inconclusive')

    def test_mismatched_scope_and_missing_original_grade(self):
        self.initial['submitted_at'] = self.latest['submitted_at']
        self.assertEqual(self.view()[0]['status'], 'not_comparable')
        self.initial.update(submitted_at=1, provenance='real')
        self.assertEqual(self.view()[0]['status'], 'not_comparable')
        self.grades.remove(self.initial)
        self.assertEqual(self.view(teacher=True), [])
        self.grades.append(self.initial)
        self.origin['knowledge_point_id'] = 'other'
        self.assertEqual(self.view(), [])

    def test_extension_is_not_an_improvement_claim(self):
        self.practice.update(origin_issues=[], strategy='extension')
        self.assertEqual(self.view()[0]['status'], 'no_baseline')
        self.assertNotIn('before', self.view(teacher=True)[0])
        self.latest['personal_practice'] = None
        self.assertEqual(self.view(), [])

    def test_latest_practice_for_same_target_replaces_previous_result(self):
        newer = dict(self.latest, id='g4', submitted_at=3, submission_id='later',
                     score=3, outcome_scores=[dict(item_id='q2', score=3)])
        self.grades.insert(0, newer)
        self.observations.append(dict(self.after, status='Bad', error_subtype='boundary_omission',
                                      submission_id='later', grade_revision_id='g4',
                                      evidence_id='latest-evidence', item_grade=dict(score=3, max_score=5)))
        self.profile['evidence_manifest'].append(dict(evidence_id='latest-evidence'))
        result, = self.view(teacher=True)
        self.assertEqual(result['status'], 'recurring')
        self.assertEqual(result['after']['evidence_id'], 'latest-evidence')


if __name__ == '__main__':
    unittest.main()
