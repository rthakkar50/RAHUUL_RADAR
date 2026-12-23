import unittest
from backtest.historical_data_provider import HistoricalDataProvider

class _ConcreteHistoricalProvider(HistoricalDataProvider):
    def get_historical(self, *args, **kwargs):
        return []

    def get_intraday(self, *args, **kwargs):
        return []

    def get_quote(self, *args, **kwargs):
        return {}

    def health(self):
        return {"status": "ok"}

    def latency(self):
        return 0.0


class TestHistoricalDataProvider(unittest.TestCase):
    def test_initialization(self):
        provider = _ConcreteHistoricalProvider("2025-01-01", "2025-06-30")
        self.assertEqual(provider.start_date, "2025-01-01")
        self.assertTrue(provider.is_connected())

if __name__ == '__main__':
    unittest.main()
