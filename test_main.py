import unittest, os
from main import Database, GrantSystem, User, uid

class Flow(unittest.TestCase):

    def setUp(self):
        self.db = Database(':memory:')
        self.s = GrantSystem(self.db)
        users = self.s.demoUsers()
        self.a = next((u for u in users if u.role == 'APPLICANT'))
        self.h = next((u for u in users if u.role == 'HOLDER'))

    def tearDown(self):
        self.db.close()

    def test_flow(self):
        s = self.s
        a = s.submitApplication(self.a.id, 'Project', 'IT')
        xs = s._assignments.findByApplication(a.id)
        self.assertEqual(len(xs), 3)
        self.assertEqual(len(s._assignments.findByApplication(a.id)), 3)
        with self.assertRaises(ValueError):
            s.submitScore(self.a.id, a.id, 9)
        for x, v in zip(xs, [7, 8, 9]):
            s.submitScore(x.expert_id, a.id, v)
        self.assertEqual(s.getApplication(self.a.id, a.id).final_score, 8)
        with self.assertRaises(ValueError):
            s.submitScore(xs[0].expert_id, a.id, 9)
        s.approveApplication(self.h.id, a.id)
        s.submitReport(self.a.id, a.id, 'Done')
        self.assertEqual(s.readReport(self.h.id, a.id).status, 'READ')

    def test_shortage(self):
        a = self.s.submitApplication(self.a.id, 'Project', 'unknown')
        self.assertEqual(self.s._assignments.findByApplication(a.id), [])

    def test_replacement(self):
        s = self.s
        a = s.submitApplication(self.a.id, 'Project', 'it')
        xs = s._assignments.findByApplication(a.id)
        s.submitScore(xs[0].expert_id, a.id, 8)
        s.expireAssignment(self.h.id, a.id, xs[1].expert_id)
        ys = s._assignments.findByApplication(a.id)
        self.assertEqual(len(ys), 4)
        self.assertEqual(sum((x.status in ('ASSIGNED', 'SCORED') for x in ys)), 3)

    def test_load(self):
        s = self.s
        a = s.submitApplication(self.a.id, 'A', 'it')
        other = User(uid(), 'Борис', 'boris@demo.local', '', 'APPLICANT')
        s._users.save(other)
        b = s.submitApplication(other.id, 'B', 'it')
        loads = s._assignments.countActiveByExpertIds([e.user_id for e in s._experts.findAvailableByArea('it')])
        self.assertEqual(sorted(loads.values()), [1, 1, 2, 2])

    def test_auto_distribution_and_visibility(self):
        s = self.s
        a = s.submitApplication(self.a.id, 'Auto', 'IT')
        self.assertEqual(a.status, 'DISTRIBUTED')
        directory = s.expertDirectory()
        assigned = [i for i in directory if a.id in [x.id for x in s.listApplications(i)]]
        self.assertEqual(len(assigned), 3)
        self.assertTrue(all((directory[i][0] == 'it' and directory[i][1] == 1 for i in assigned)))

    def test_approval_guards(self):
        s = self.s
        a = s.submitApplication(self.a.id, 'Auto', 'it')
        xs = s._assignments.findByApplication(a.id)
        for i in range(3):
            with self.assertRaises(ValueError):
                s.approveApplication(self.h.id, a.id)
            s.submitScore(xs[i].expert_id, a.id, 8)
        self.assertEqual(s._apps.findById(a.id).status, 'IN_TOP_N')
        s.approveApplication(self.h.id, a.id)
        self.assertEqual(s._apps.findById(a.id).status, 'APPROVED')

    def test_threshold_rejection(self):
        s = self.s
        a = s.submitApplication(self.a.id, 'Low', 'it')
        for x in s._assignments.findByApplication(a.id):
            s.submitScore(x.expert_id, a.id, 3)
        with self.assertRaises(ValueError):
            s.approveApplication(self.h.id, a.id)
        self.assertEqual(s._apps.findById(a.id).status, 'REJECTED')

    def test_single_application(self):
        s = self.s
        a = s.submitApplication(self.a.id, 'First', 'economics')
        with self.assertRaisesRegex(ValueError, 'только одна'):
            s.submitApplication(self.a.id, 'Second', 'it')
        self.assertEqual(len(s.listApplications(self.a.id)), 1)
        self.assertEqual(s._apps.findById(a.id).description, 'First')

    def test_no_edit(self):
        s = self.s
        a = s.submitApplication(self.a.id, 'Original', 'economics')
        self.assertFalse(hasattr(s, 'editApplication'))
        self.assertFalse(hasattr(s._applicationService, 'editApplication'))
        a.description = 'Changed'
        a.area = 'it'
        s._apps.update(a)
        self.assertEqual(s._apps.findById(a.id).description, 'Original')
        self.assertEqual(s._apps.findById(a.id).area, 'economics')

    def test_edit_score(self):
        s = self.s
        a = s.submitApplication(self.a.id, 'Edit', 'it')
        x, y, z = s._assignments.findByApplication(a.id)
        s.submitScore(x.expert_id, a.id, 2)
        s.submitScore(x.expert_id, a.id, 8)
        self.assertEqual(s.ownScore(x.expert_id, a.id).value, 8)
        s.submitScore(y.expert_id, a.id, 7)
        s.submitScore(z.expert_id, a.id, 9)
        self.assertEqual(s._apps.findById(a.id).final_score, 8)
        self.assertEqual(s._apps.findById(a.id).status, 'IN_TOP_N')
        with self.assertRaises(ValueError):
            s.submitScore(x.expert_id, a.id, 1)
        with self.assertRaises(ValueError):
            s.submitReport(self.a.id, a.id, 'report')
        s.approveApplication(self.h.id, a.id)
        s.submitReport(self.a.id, a.id, 'report')

    def test_internal_coordination(self):
        s = self.s
        self.assertFalse(hasattr(s, 'runDistribution'))
        self.assertFalse(hasattr(s, 'formFinalRating'))
        a = s.submitApplication(self.a.id, 'Economics', 'economics')
        self.assertEqual(a.status, 'DISTRIBUTED')
        for x in s._assignments.findByApplication(a.id):
            s.submitScore(x.expert_id, a.id, 7)
        self.assertEqual(s.getApplication(self.a.id, a.id).status, 'IN_TOP_N')
if __name__ == '__main__':
    unittest.main()
