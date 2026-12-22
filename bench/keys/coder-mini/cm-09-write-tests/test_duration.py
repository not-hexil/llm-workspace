import unittest
from duration import parse_duration as p
class T(unittest.TestCase):
    def test_ok(self):
        for s, v in {"1h30m": 5400, "2d": 172800, "45s": 45, "-1m30s": -90, "90m": 5400, " 5s\n": 5, "1d2h3m4s": 93784, "0s": 0, "-2h": -7200, "100h": 360000}.items():
            self.assertEqual(p(s), v, s)
    def test_bad(self):
        for s in ("", " ", "-", "5", "1m1h", "+5s", "1H", "1h 30m", "1m1m", "5s!", "1h5", "1.5h", "--1s", "- 1s", "h", "x"):
            with self.assertRaises(ValueError, msg=s): p(s)
