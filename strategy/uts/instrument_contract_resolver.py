"""Fail-closed instrument resolution; no broker or execution side effects."""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, Protocol, Tuple

from strategy.uts.market_profiles import InstrumentContractSpec, UTSMarketProfileRegistry


@dataclass(frozen=True)
class ContractIdentity:
    market_id: str
    exchange_segment: str
    instrument_type: str
    instrument_token: str
    symbol: str
    product: str
    expiry: Optional[str] = None


@dataclass(frozen=True)
class RouteBinding:
    route_id: str
    exchange_segment: str
    product: str


@dataclass(frozen=True)
class CatalogEvidence:
    """Attestation supplied by the injected catalog, not by an API caller."""
    contract: InstrumentContractSpec
    record_id: str
    version: str
    digest: str
    verified: bool
    active: bool


class TrustedInstrumentCatalog(Protocol):
    def lookup(self, identity: ContractIdentity) -> Optional[CatalogEvidence]:
        """Return a current authenticated record; check revocation on every lookup."""
        ...


@dataclass(frozen=True)
class ContractResolution:
    status: str
    contract: Optional[InstrumentContractSpec]
    record_id: Optional[str]
    version: Optional[str]
    digest: Optional[str]
    reasons: Tuple[str, ...]


def _canonical(identity: ContractIdentity) -> bool:
    if not isinstance(identity, ContractIdentity):
        return False
    fields = (identity.market_id, identity.exchange_segment, identity.instrument_type,
              identity.instrument_token, identity.symbol, identity.product)
    return (all(isinstance(x, str) and x == x.strip().upper() for x in fields)
            and all(fields[:-1])
            and (identity.expiry is None or
                 isinstance(identity.expiry, str) and bool(identity.expiry)))


class UTSInstrumentContractResolver:
    """Resolve exact identities against an injected, independently trusted catalog.

    The catalog adapter is the trust boundary: it must authenticate source
    records, integrity and revocation. This module cannot authenticate an
    arbitrary Python object or a malicious injected adapter.
    """
    def __init__(self, catalog: TrustedInstrumentCatalog):
        if not callable(getattr(catalog, "lookup", None)):
            raise ValueError("A trusted catalog lookup is required.")
        self._catalog = catalog

    @staticmethod
    def _reject(reason: str) -> ContractResolution:
        return ContractResolution("REJECTED", None, None, None, None, (reason,))

    def resolve(self, *, identity: ContractIdentity, route: RouteBinding,
                now_dt: Optional[datetime] = None) -> ContractResolution:
        if not _canonical(identity):
            return self._reject("Invalid canonical instrument identity.")
        if (not isinstance(route, RouteBinding)
                or not isinstance(route.route_id, str)
                or not route.route_id.strip()
                or route.exchange_segment != identity.exchange_segment
                or route.product != identity.product):
            return self._reject("Broker route does not match contract identity.")
        if now_dt is None:
            now_dt = datetime.now(timezone.utc)
        if (not isinstance(now_dt, datetime) or now_dt.tzinfo is None
                or now_dt.utcoffset() is None):
            return self._reject("A timezone-aware clock is required.")
        try:
            evidence = self._catalog.lookup(identity)
        except Exception:
            return self._reject("Trusted catalog lookup failed.")
        if not isinstance(evidence, CatalogEvidence):
            return self._reject("Trusted catalog record is unavailable.")
        if evidence.verified is not True or evidence.active is not True:
            return self._reject("Catalog record is unverified, inactive or revoked.")
        if (not all(isinstance(x, str) and x and x == x.strip()
                    for x in (evidence.record_id, evidence.version))
                or not isinstance(evidence.digest, str)
                or len(evidence.digest) != 64
                or any(c not in "0123456789abcdef" for c in evidence.digest)):
            return self._reject("Catalog integrity evidence is malformed.")
        contract = evidence.contract
        if not isinstance(contract, InstrumentContractSpec):
            return self._reject("Catalog contract has an invalid type.")
        actual = ContractIdentity(contract.market_id, contract.exchange_segment,
                                  contract.instrument_type, contract.instrument_token,
                                  contract.symbol, contract.product, contract.expiry)
        if actual != identity:
            return self._reject("Catalog record identity does not match requested identity.")
        try:
            valid, reasons = UTSMarketProfileRegistry.validate_contract_spec(
                market_id=identity.market_id, contract=contract, now_dt=now_dt)
        except Exception:
            return self._reject("Catalog contract validation failed.")
        if not valid:
            return ContractResolution("REJECTED", None, None, None, None, tuple(reasons))
        return ContractResolution("RESOLVED", contract, evidence.record_id,
                                  evidence.version, evidence.digest, ())
