"""NSE CM MII market-state interpretation without live-order authorization.

Status/eligibility meanings follow NSE's Oct-2026 CM pre-open FAQ. The
MII PrtdToTrad value 2 is identified by NSE circular NSE/MSD/67344 (2025)
as BSE-listed, tradeable only when the alternative venue is invoked.
Values 0/1 are preserved but deliberately not interpreted here: the uploaded
NSE MII sample plus these references are insufficient to approve their live
order semantics for a production routing decision.
"""
from dataclasses import dataclass


_NORMAL_MARKET_STATUS = {
    "1": "PREOPEN_ONLY",
    "2": "OPEN",
    "3": "SUSPENDED",
    "4": "PREOPEN_EXTENDED",
    "5": "STOCK_OPEN_WITH_MARKET",
    "6": "PRICE_DISCOVERY_PREOPEN_ELIGIBLE",
}
_NORMAL_MARKET_ELIGIBILITY = {
    "0": "NOT_ELIGIBLE",
    "1": "ELIGIBLE",
}


@dataclass(frozen=True)
class NSECMMarketStateSnapshot:
    permitted_to_trade_raw: str
    normal_market_status_raw: str
    normal_market_status: str
    normal_market_eligibility_raw: str
    normal_market_eligibility: str
    venue_restriction: str
    snapshot_open_state: bool
    live_order_authorized: bool = False


def classify_nse_cm_market_state(
    *,
    permitted_to_trade_raw,
    normal_market_status_raw,
    normal_market_eligibility_raw,
):
    """Interpret documented market-state flags; never grant live order access.

    The daily MII master is a reference snapshot. Current broker/exchange
    trading permissions, invocation notices, session state, and account-level
    rights must be validated independently before any order can be routed.
    """
    if permitted_to_trade_raw not in ("0", "1", "2"):
        raise ValueError("Unknown NSE MII PrtdToTrad value")
    status = _NORMAL_MARKET_STATUS.get(normal_market_status_raw)
    if status is None:
        raise ValueError("Unknown NSE MII normal-market status")
    eligibility = _NORMAL_MARKET_ELIGIBILITY.get(normal_market_eligibility_raw)
    if eligibility is None:
        raise ValueError("Unknown NSE MII normal-market eligibility")

    if permitted_to_trade_raw == "2":
        venue_restriction = "BSE_EXCLUSIVE_REQUIRES_ALTERNATE_VENUE_INVOCATION"
    else:
        venue_restriction = "PERMITTED_TO_TRADE_SEMANTICS_NOT_APPROVED_FOR_ROUTING"

    return NSECMMarketStateSnapshot(
        permitted_to_trade_raw=permitted_to_trade_raw,
        normal_market_status_raw=normal_market_status_raw,
        normal_market_status=status,
        normal_market_eligibility_raw=normal_market_eligibility_raw,
        normal_market_eligibility=eligibility,
        venue_restriction=venue_restriction,
        snapshot_open_state=status in ("OPEN", "STOCK_OPEN_WITH_MARKET"),
        live_order_authorized=False,
    )
