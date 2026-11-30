from unittest import TestCase

from .benchmark import run_examples


class BenchmarkTests(TestCase):
    def test_contrasting_cases_pass_revalidation_and_account_for_all_crates(self):
        cases = run_examples()
        self.assertEqual([[(r["placed"], r["remaining"], r["containers"]) for r in c["results"]]
                          for c in cases],
                         [[(9,1,2),(10,0,2)],[(7,3,2),(6,4,2)],[(8,0,2),(8,0,2)]])
        for case in cases:
            for row in case["results"]:
                self.assertEqual(row["placed"] + row["remaining"], case["total"])
                self.assertGreater(row["checks"], 0)
                self.assertLessEqual(row["checks"], 100000)
                self.assertGreaterEqual(row["packing_ms"], 0)

    def test_search_counts_are_reproducible(self):
        counts = lambda: [[r["checks"] for r in c["results"]] for c in run_examples()]
        self.assertEqual(counts(), counts())
