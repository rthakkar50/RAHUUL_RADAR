"""Offline locator for the official NSE daily CM security reference."""
from datetime import date

NSE_REPORTS_URL = "https://www.nseindia.com/all-reports"


def nse_cash_security_filename(trade_date):
    """Return the circular-defined filename; does not fetch or authenticate bytes."""
    if type(trade_date) is not date:
        raise ValueError("Explicit calendar trade date required")
    return "NSE_CM_security_" + trade_date.strftime("%d%m%Y") + ".csv.gz"
