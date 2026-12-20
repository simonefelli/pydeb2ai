import unittest
from pydeb2ai.debver import compare_versions, split_version, version_sort_key


class TestDebVer(unittest.TestCase):
    def test_epoch_priority(self):
        self.assertGreater(compare_versions("1:3.44.16+18trixie", "3.40.6+dfsg-1"), 0)
        self.assertEqual(split_version("1:3.44.16+18trixie"), (1, "3.44.16+18trixie", ""))

    def test_tilde_sorts_before_release(self):
        self.assertLess(compare_versions("3.5.10-1~deb13u1", "3.5.10-1"), 0)
        self.assertLess(compare_versions("1.0~rc1", "1.0"), 0)
        self.assertLess(compare_versions("1.0~", "1.0"), 0)

    def test_numeric_and_suffix_ordering(self):
        versions = [
            "2.10.0-1",
            "2.2.0-1",
            "2.10.0-1~bpo13+1",
            "1:1.0-1",
            "2.10.0-1+deb13u1",
        ]
        ordered = sorted(versions, key=version_sort_key)
        self.assertEqual(
            ordered,
            [
                "2.2.0-1",
                "2.10.0-1~bpo13+1",
                "2.10.0-1",
                "2.10.0-1+deb13u1",
                "1:1.0-1",
            ],
        )


if __name__ == "__main__":
    unittest.main()
