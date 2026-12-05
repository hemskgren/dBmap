import unittest

from analyze_ws import analyze


def capture(rate=16_000):
    yield "WS_META,1,f00d,1.0.0,v5.4.4,sha,4,XTAL,1000000,32767,1024"
    for seq in range(3661):
        tick = (seq + 1) * 1_000_000
        edges = round(tick * rate / 1_000_000)
        while not 1024 <= edges % 32767 < 32767 - 1024:
            tick += 10_000
            edges = round(tick * rate / 1_000_000)
        yield f"WS,{seq},{tick - 5},{tick + 5},{edges},{edges // 32767},ok"
    yield "WS_END"


class AnalyzerTest(unittest.TestCase):
    def replace_field(self, row, field, value):
        rows = list(capture())
        fields = rows[row].split(",")
        fields[field] = str(value)
        rows[row] = ",".join(fields)
        return rows

    def test_normal_unqualified_and_qualified(self):
        result = analyze(capture())
        self.assertAlmostEqual(result["ws_hz"], 16_000, places=3)
        self.assertIsNone(result["absolute_hz_bounds_if_qualified"])
        qualified = analyze(capture(), timer_hz=1_000_000, timebase_ppm=50)
        lo, hi = qualified["absolute_hz_bounds_if_qualified"]
        self.assertLess(lo, 16_000)
        self.assertGreater(hi, 16_000)

    def test_known_deviation(self):
        result = analyze(capture(16_000 * (1 - 0.00810)))
        self.assertAlmostEqual(result["shortfall_pct_vs_16000"], 0.810, places=4)

    def test_missing_records(self):
        rows = list(capture())
        del rows[110]
        with self.assertRaisesRegex(ValueError, "missing"):
            analyze(rows)

    def test_reset(self):
        rows = list(capture())
        rows.insert(110, rows[0])
        with self.assertRaisesRegex(ValueError, "reset"):
            analyze(rows)
        rows = list(capture())
        rows[110] = "WS,109,110000000,110000010,2000,0,ok"
        with self.assertRaisesRegex(ValueError, "count progression"):
            analyze(rows)

    def test_nonmonotonic(self):
        rows = self.replace_field(110, 2, 100000000)
        fields = rows[110].split(",")
        fields[3] = "100000010"
        rows[110] = ",".join(fields)
        with self.assertRaisesRegex(ValueError, "non-monotonic"):
            analyze(rows)

    def test_wrap_mismatch(self):
        rows = self.replace_field(110, 5, 0)
        with self.assertRaisesRegex(ValueError, "ambiguous wrap"):
            analyze(rows)

    def test_coalesced_wrap_like_discontinuity(self):
        rows = list(capture())
        for i in range(110, len(rows) - 1):
            fields = rows[i].split(",")
            fields[4] = str(int(fields[4]) - 32767)
            fields[5] = str(int(fields[5]) - 1)
            rows[i] = ",".join(fields)
        with self.assertRaisesRegex(ValueError, "count progression"):
            analyze(rows)

    def test_invalid_intervals(self):
        with self.assertRaisesRegex(ValueError, "invalid measurement interval"):
            analyze(capture(), first=80, last=80)
        with self.assertRaisesRegex(ValueError, "ambiguous wrap"):
            analyze(self.replace_field(110, 6, "invalid"))
        with self.assertRaisesRegex(ValueError, "both"):
            analyze(capture(), timer_hz=1_000_000)


if __name__ == "__main__":
    unittest.main()
