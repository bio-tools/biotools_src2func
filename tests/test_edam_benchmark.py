import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from edam_benchmark import score_terms


class BenchmarkTests(unittest.TestCase):
    terms = {
        'data_2': {'ancestors': ['http://edamontology.org/data_1']},
        'data_3': {'ancestors': ['data_2', 'data_1', 'data_4', 'format_1']},
        'data_5': {'ancestors': ['data_1']},
    }

    def test_descendants_and_multiple_inheritance(self):
        result = score_terms(['data_2', 'data_3', 'data_3'], ['data_1', 'data_4'], self.terms)
        self.assertEqual(len(result['pairs']), 3)
        self.assertEqual(result['f1'], 1)
        self.assertEqual(score_terms(['data_3'], ['data_1'])['f1'], 0)

    def test_ignore_broader_sibling_and_cross_branch(self):
        result = score_terms(['data_1', 'data_3'], ['data_5', 'format_1'], self.terms)
        self.assertEqual(result['f1'], 0)

    def test_distinct_counts_and_empty_output(self):
        result = score_terms(['data_1', 'data_2', 'data_5'], ['data_1', 'data_4'], self.terms)
        self.assertEqual(result['precision'], 1)
        self.assertEqual(result['recall'], .5)
        self.assertAlmostEqual(result['f1'], 2/3)
        self.assertEqual(score_terms([], ['data_1'], self.terms)['f1'], 0)
