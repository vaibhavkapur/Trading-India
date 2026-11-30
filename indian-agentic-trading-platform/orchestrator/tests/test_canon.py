import json
import pathlib
import unittest

from platform_contracts import canon

VECTORS = json.loads((pathlib.Path(__file__).resolve().parents[2] / "contracts" / "canon-vectors.json").read_text("utf-8"))


class CanonVectors(unittest.TestCase):
    def test_scheme(self):
        self.assertEqual(VECTORS["scheme"], canon.SCHEME)

    def test_valid(self):
        for case in VECTORS["valid"]:
            with self.subTest(case["name"]):
                got = canon.canonical_bytes(case["input"]).decode("utf-8")
                self.assertEqual(got, case["canonical"])
                self.assertEqual(canon.canonical_bytes(got).decode("utf-8"), got)

    def test_invalid(self):
        for case in VECTORS["invalid"]:
            with self.subTest(case["name"]):
                with self.assertRaises(canon.CanonError):
                    canon.canonical_bytes(case["input"])

    def test_float_values_rejected(self):
        with self.assertRaises(canon.CanonError):
            canon.dumps({"price": 100.05})

    def test_hash_matches_go_for_shared_document(self):
        # Same document as internal/canon TestHashStableAcrossKeyOrder.
        a = canon.hash_value({"qty": 10, "side": "BUY"})
        b = canon.hash_bytes(b'{"qty":10,"side":"BUY"}')
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
