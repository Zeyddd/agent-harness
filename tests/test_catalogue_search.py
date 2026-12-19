import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import catalogue

TOP_N = 5


class SearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.entries = catalogue.catalog_index(ROOT)
        cls.queries = json.loads((ROOT / "tests" / "search_queries.json").read_text(encoding="utf-8"))

    def test_realistic_queries_find_their_skills_in_the_top_results(self):
        failures = []
        for case in self.queries:
            names = [entry["name"] for entry in catalogue.search(self.entries, case["query"], TOP_N, ROOT)]
            missing = [name for name in case["expect"] if name not in names]
            if missing:
                failures.append(f"{case['query']!r} missed {missing}; got {names}")
        passed = len(self.queries) - len(failures)
        print(f"\nsearch queries passing: {passed}/{len(self.queries)}")
        self.assertGreaterEqual(len(self.queries), 30)
        self.assertEqual([], failures)

    def test_search_results_carry_their_category(self):
        result = catalogue.search(self.entries, "postgres slow query", 1, ROOT)
        self.assertEqual("Data", catalogue.brief(result[0])["category"])

    def test_browsing_words_do_not_hide_the_topic(self):
        names = [entry["name"] for entry in catalogue.search(self.entries, "find skills", 3, ROOT)]
        self.assertIn("skill-library", names)


class ListingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.entries = catalogue.catalog_index(ROOT)

    def test_listing_includes_every_routing_policy(self):
        listed = catalogue.listing(self.entries)
        self.assertEqual(len(self.entries), len(listed))
        self.assertEqual({entry["routing_policy"] for entry in self.entries.values()},
                         {entry["routing_policy"] for entry in listed})
        self.assertEqual({"name", "category", "purpose", "routing_policy"}, set(listed[0]))

    def test_category_filter_is_case_insensitive_and_rejects_unknown_names(self):
        security = catalogue.listing(self.entries, "security")
        self.assertTrue(security)
        self.assertEqual({"Security"}, {entry["category"] for entry in security})
        with self.assertRaisesRegex(ValueError, "Unknown category"):
            catalogue.listing(self.entries, "nonsense")

    def test_category_counts_add_up(self):
        self.assertEqual(len(self.entries), sum(catalogue.categories(self.entries).values()))


if __name__ == "__main__":
    unittest.main()
