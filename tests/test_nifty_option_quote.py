from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from backend.nifty_option_quote import (
    UNDERLYING, OptionQuoteError, fetch_nifty_option_ladder, fetch_nifty_option_quote,
)

NOW = datetime(2026, 11, 27, 6, 0, tzinfo=timezone.utc)
EXPIRY = "2026-12-01"
CALL = "NSE_FO|123"
PUT = "NSE_FO|456"


def provider(monkeypatch, *, key=CALL, age=10, price=115.25, first_status=200):
    calls = []
    base = {
        "underlying_key": UNDERLYING, "segment": "NSE_FO", "expiry": EXPIRY,
        "strike_price": 25600, "lot_size": 65,
    }
    contracts = [
        {**base, "instrument_type": "PE", "instrument_key": PUT},
        {**base, "expiry": "2026-12-08", "instrument_type": "CE", "instrument_key": "NSE_FO|789"},
        {**base, "instrument_type": "CE", "instrument_key": CALL, "trading_symbol": "NIFTY 25600 CE"},
    ]
    quotes = {
        "NSE_FO:provider_response_key": {
            "instrument_token": key, "last_price": price,
            "last_trade_time": str(int((NOW.timestamp() - age) * 1000))
        }
    }

    def get(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("/option/contract"):
            return SimpleNamespace(status_code=first_status, json=lambda: {"status": "success", "data": contracts})
        return SimpleNamespace(status_code=200, json=lambda: {"status": "success", "data": quotes})

    monkeypatch.setattr("backend.nifty_option_quote.requests.get", get)
    return calls


def quote():
    return fetch_nifty_option_quote("test-token", expiry=EXPIRY, strike="25600", side="CE", now=NOW)


def test_exact_contract_ltp_lot_and_last_trade(monkeypatch):
    calls = provider(monkeypatch)
    result = quote()
    assert result["instrument_key"] == CALL
    assert result["ltp"] == 115.25
    assert result["lot_size"] == 65
    assert result["one_lot_at_ltp"] == 7491.25
    assert result["last_trade_at"] == "2026-11-27T05:59:50+00:00"
    assert result["status"] == "RECENT_TRADE"
    assert calls[0][1]["params"] == {"instrument_key": UNDERLYING, "expiry_date": EXPIRY}
    assert calls[1][1]["params"] == {"instrument_key": CALL}
    assert all(not options["allow_redirects"] for _, options in calls)


def test_quote_for_different_contract_rejected(monkeypatch):
    provider(monkeypatch, key=PUT)
    with pytest.raises(OptionQuoteError, match="EXACT_CONTRACT"):
        quote()


@pytest.mark.parametrize(("age", "price", "expected", "status"), [
    (3600, 115.25, 115.25, "LAST_RECORDED_TRADE"),
    (-15, 115.25, None, "LTP_UNAVAILABLE"),
    (10, 0, None, "LTP_UNAVAILABLE"),
])
def test_last_trade_freshness_and_invalid_prices(monkeypatch, age, price, expected, status):
    provider(monkeypatch, age=age, price=price)
    result = quote()
    assert result["ltp"] == expected
    assert result["status"] == status


def test_token_rejection_is_reported_without_switching_to_spot(monkeypatch):
    calls = provider(monkeypatch, first_status=401)
    with pytest.raises(OptionQuoteError, match="UPSTOX_TOKEN_REJECTED"):
        quote()
    assert len(calls) == 1



def test_ladder_batches_ce_pe_and_preserves_missing_quotes(monkeypatch):
    calls = provider(monkeypatch, price=115.25)
    ladder = fetch_nifty_option_ladder(
        "test-token", expiry=EXPIRY, strikes=["25600", "25700", "25600"], now=NOW
    )
    assert len(calls) == 2
    assert calls[1][1]["params"]["instrument_key"] == f"{CALL},{PUT}"
    call, put = ladder["rows"][0]["CE"], ladder["rows"][0]["PE"]
    assert call["ltp"] == 115.25
    assert call["one_lot_at_ltp"] == 7491.25
    assert put["instrument_key"] == PUT
    assert put["ltp"] is None
    assert put["status"] == "LTP_UNAVAILABLE"
    assert ladder["rows"][1] == {"strike": "25700", "CE": None, "PE": None}
