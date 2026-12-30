import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from annotation_status import accepted_status


class StatusTests(unittest.TestCase):
    def test_minor_and_major_coverage(self):
        for severity, expected in [('minor','complete_with_limitations'), ('major','partial')]:
            finding=dict(kind='coverage',severity=severity,comment='Missing export')
            review=dict(core_covered=True,decision='approve',findings=[finding])
            self.assertEqual(accepted_status({},review)[0],expected)

    def test_core_decision_overrides_gap_count(self):
        for covered, expected in [(False,'partial'), (True,'complete_with_limitations')]:
            review=dict(core_covered=covered,decision='approve')
            self.assertEqual(accepted_status(dict(unresolved=[{}]*30),review)[0],expected)
        self.assertEqual(accepted_status({},dict(core_covered=True,decision='partial'))[0],'partial')

    def test_legacy_missing_operation_and_output(self):
        f=dict(id='F01',claims=[dict(role='output.data')])
        p=dict(generic_functions=[f])
        review=dict(decision='approve')
        self.assertIn('operation',accepted_status(p,review)[1])
        p['annotations']=[dict(generic_function_id='F01',pointer='/function/0/operation/0')]
        self.assertIn('output',accepted_status(p,review)[1])
        f['merged_into']='F02'
        self.assertEqual(accepted_status(p,review)[0],'complete')
