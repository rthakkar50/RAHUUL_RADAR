import unittest
from datetime import date, datetime
from strategy.uts.nse_cash_reference_locator import nse_cash_security_filename


class NSECashLocatorTests(unittest.TestCase):
    def test_circular_filename(self):
        self.assertEqual(nse_cash_security_filename(date(2026, 12, 24)),
                         "NSE_CM_security_24122026.csv.gz")
        self.assertEqual(nse_cash_security_filename(date(2024, 2, 5)),
                         "NSE_CM_security_05022024.csv.gz")

    def test_implicit_or_datetime_dates_rejected(self):
        for value in (None, "24122026", datetime(2026, 12, 24)):
            with self.assertRaises(ValueError):
                nse_cash_security_filename(value)


if __name__ == "__main__":
    unittest.main()
