"""Tests for the isolated Paytm typed-identity value objects."""

from dataclasses import FrozenInstanceError

import pytest

from market.paytm_identity import (
    PaytmSecurityIdentity,
    PaytmWebSocketPreference,
)


def test_equity_and_index_reference_with_same_id_have_distinct_keys():
    abb = PaytmSecurityIdentity(
        exchange="NSE", segment="E", instrument_type="ES", security_id="13"
    )
    nifty = PaytmSecurityIdentity(
        exchange="NSE", segment="", instrument_type="I", security_id="13"
    )

    assert abb.identity_key == ("NSE", "E", "ES", "13")
    assert nifty.identity_key == ("NSE", "", "I", "13")
    assert abb.identity_key != nifty.identity_key
    assert not abb.is_index_reference
    assert nifty.is_index_reference
    assert not hasattr(abb, "is_orderable")


def test_adani_and_banknifty_with_same_id_have_distinct_keys():
    adanient = PaytmSecurityIdentity(
        exchange="NSE", segment="E", instrument_type="ES", security_id="25"
    )
    banknifty = PaytmSecurityIdentity(
        exchange="NSE", segment="", instrument_type="I", security_id="25"
    )

    assert adanient.identity_key != banknifty.identity_key


def test_identity_preserves_security_id_as_raw_string_including_leading_zeroes():
    identity = PaytmSecurityIdentity(
        exchange="NSE", segment="E", instrument_type="ES", security_id="00123"
    )

    assert identity.security_id == "00123"
    assert identity.identity_key[-1] == "00123"


def test_index_reference_may_have_blank_segment_but_equity_may_not():
    index = PaytmSecurityIdentity(
        exchange="NSE", segment="", instrument_type="I", security_id="13"
    )
    assert index.is_index_reference

    with pytest.raises(ValueError, match="segment must be non-empty"):
        PaytmSecurityIdentity(
            exchange="NSE", segment="", instrument_type="ES", security_id="13"
        )


def test_identity_rejects_non_string_and_blank_components():
    with pytest.raises(TypeError, match="security_id must be a string"):
        PaytmSecurityIdentity(
            exchange="NSE", segment="E", instrument_type="ES", security_id=13
        )

    with pytest.raises(ValueError, match="exchange must be a non-empty string"):
        PaytmSecurityIdentity(
            exchange=" ", segment="E", instrument_type="ES", security_id="13"
        )

    with pytest.raises(ValueError, match="surrounding whitespace"):
        PaytmSecurityIdentity(
            exchange="NSE", segment=" E", instrument_type="ES", security_id="13"
        )



def test_identity_rejects_exchange_outside_reviewed_paytm_scope():
    with pytest.raises(ValueError, match="Unsupported Paytm exchange"):
        PaytmSecurityIdentity(
            exchange="MCX", segment="E", instrument_type="ES", security_id="123"
        )



def test_identity_rejects_unreviewed_segment_and_instrument_type_combinations():
    with pytest.raises(ValueError, match="Unsupported Paytm segment"):
        PaytmSecurityIdentity(
            exchange="NSE", segment="X", instrument_type="ES", security_id="13"
        )

    with pytest.raises(ValueError, match="Unsupported Paytm instrument_type"):
        PaytmSecurityIdentity(
            exchange="NSE", segment="D", instrument_type="UNKNOWN", security_id="13"
        )

    with pytest.raises(ValueError, match="must have a blank segment"):
        PaytmSecurityIdentity(
            exchange="NSE", segment="D", instrument_type="I", security_id="13"
        )


def test_identity_is_immutable():
    identity = PaytmSecurityIdentity(
        exchange="NSE", segment="E", instrument_type="ES", security_id="13"
    )

    with pytest.raises(FrozenInstanceError):
        identity.security_id = "999"  # type: ignore[misc]


def test_explicit_preference_serializes_only_official_wire_fields():
    identity = PaytmSecurityIdentity(
        exchange="NSE", segment="E", instrument_type="ES", security_id="13"
    )
    preference = PaytmWebSocketPreference(
        identity=identity,
        exchange_type="nse",
        scrip_type="equity",
        mode_type="ltp",
    )

    assert preference.to_payload() == {
        "actionType": "ADD",
        "modeType": "LTP",
        "scripType": "EQUITY",
        "exchangeType": "NSE",
        "scripId": "13",
    }
    assert preference.to_payload("REMOVE")["actionType"] == "REMOVE"
    assert preference.preference_key == ("NSE", "E", "ES", "13", "EQUITY", "LTP")


def test_equity_and_index_preferences_sharing_id_do_not_collapse():
    abb = PaytmSecurityIdentity(
        exchange="NSE", segment="E", instrument_type="ES", security_id="13"
    )
    nifty = PaytmSecurityIdentity(
        exchange="NSE", segment="", instrument_type="I", security_id="13"
    )
    equity_pref = PaytmWebSocketPreference(abb, "NSE", "EQUITY")
    index_pref = PaytmWebSocketPreference(nifty, "NSE", "INDEX")

    assert equity_pref.to_payload() != index_pref.to_payload()
    assert equity_pref.preference_key != index_pref.preference_key


def test_preference_requires_matching_explicit_exchange():
    identity = PaytmSecurityIdentity(
        exchange="NSE", segment="E", instrument_type="ES", security_id="13"
    )

    with pytest.raises(ValueError, match="must match the Security Master identity"):
        PaytmWebSocketPreference(identity, "BSE", "EQUITY")


def test_preference_rejects_unknown_exchange_scrip_mode_and_action():
    identity = PaytmSecurityIdentity(
        exchange="NSE", segment="E", instrument_type="ES", security_id="13"
    )

    with pytest.raises(ValueError, match="Unsupported Paytm scrip_type"):
        PaytmWebSocketPreference(identity, "NSE", "UNKNOWN")

    with pytest.raises(ValueError, match="Unsupported Paytm mode_type"):
        PaytmWebSocketPreference(identity, "NSE", "EQUITY", "DEPTH")

    with pytest.raises(ValueError, match="Unsupported Paytm action_type"):
        PaytmWebSocketPreference(identity, "NSE", "EQUITY").to_payload("SUBSCRIBE")

    bse_identity = PaytmSecurityIdentity(
        exchange="BSE", segment="E", instrument_type="ES", security_id="500570"
    )
    with pytest.raises(ValueError, match="Unsupported Paytm exchange_type"):
        PaytmWebSocketPreference(bse_identity, "MCX", "EQUITY")


def test_preference_requires_explicit_scrip_type_without_an_automatic_mapping():
    option_record = PaytmSecurityIdentity(
        exchange="NSE", segment="D", instrument_type="OPTIDX", security_id="12345"
    )

    # Instrument type alone is not enough to construct a wire preference.
    # The vendor-confirmed adapter must supply the SDK scrip type explicitly.
    with pytest.raises(TypeError):
        PaytmWebSocketPreference(  # type: ignore[call-arg]
            identity=option_record,
            exchange_type="NSE",
        )
    assert not hasattr(option_record, "scrip_type")
