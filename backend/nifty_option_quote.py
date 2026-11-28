"""Resolve a NIFTY 50 option contract and read its last traded price from Upstox."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from math import isfinite
from zoneinfo import ZoneInfo

import requests

UNDERLYING = "NSE_INDEX|Nifty 50"
BASE_URL = "https://api.upstox.com/v2"
IST = ZoneInfo("Asia/Kolkata")


class OptionQuoteError(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status = status
        self.code = code


def _get(token, path, params):
    try:
        response = requests.get(
            BASE_URL + path, params=params,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=(2, 3), allow_redirects=False,
        )
        if response.status_code in (401, 403):
            raise OptionQuoteError(503, "UPSTOX_TOKEN_REJECTED")
        if response.status_code == 429:
            raise OptionQuoteError(503, "UPSTOX_RATE_LIMIT")
        if response.status_code != 200:
            raise OptionQuoteError(502, "UPSTOX_REQUEST_FAILED")
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("status") != "success":
            raise OptionQuoteError(502, "UPSTOX_REQUEST_FAILED")
        return payload.get("data")
    except (requests.RequestException, ValueError) as exc:
        raise OptionQuoteError(502, "UPSTOX_RESPONSE_UNAVAILABLE") from exc


def _validate_selection(expiry, strike, side, now):
    try:
        expiry_date = date.fromisoformat(expiry)
        strike_price = Decimal(strike)
        if (expiry_date.isoformat() != expiry or not strike_price.is_finite()
                or strike_price <= 0 or side not in ("CE", "PE")):
            raise ValueError
    except (TypeError, ValueError, InvalidOperation) as exc:
        raise OptionQuoteError(400, "INVALID_EXPIRY_STRIKE_OR_SIDE") from exc
    if expiry_date < now.astimezone(IST).date():
        raise OptionQuoteError(400, "EXPIRED_CONTRACT")
    return strike_price


def _same_strike(value, strike):
    try:
        return Decimal(str(value)) == strike
    except InvalidOperation:
        return False


def _trade_time(value, now):
    try:
        if type(value) not in (str, int) or not str(value).isdigit():
            return None
        stamp = datetime.fromtimestamp(int(value) / 1000, timezone.utc)
        if stamp.timestamp() > 0 and stamp <= now + timedelta(seconds=5):
            return stamp
    except (ValueError, OverflowError, OSError):
        pass
    return None


def fetch_nifty_option_quote(token, *, expiry, strike, side, now=None):
    strike_price = _validate_selection(expiry, strike, side, now or datetime.now(timezone.utc))
    if not token:
        raise OptionQuoteError(503, "UPSTOX_ACCESS_TOKEN_MISSING")

    contracts = _get(token, "/option/contract", {"instrument_key": UNDERLYING, "expiry_date": expiry})
    if not isinstance(contracts, list):
        raise OptionQuoteError(502, "UPSTOX_INVALID_CONTRACTS")
    matches = [
        row for row in contracts if isinstance(row, dict)
        and row.get("underlying_key") == UNDERLYING and row.get("segment") == "NSE_FO"
        and row.get("expiry") == expiry and row.get("instrument_type") == side
        and _same_strike(row.get("strike_price"), strike_price)
    ]
    if len(matches) != 1:
        raise OptionQuoteError(404 if not matches else 502,
                               "OPTION_CONTRACT_NOT_FOUND" if not matches else "OPTION_CONTRACT_AMBIGUOUS")
    contract = matches[0]
    key = contract.get("instrument_key")
    if not isinstance(key, str) or not key.startswith("NSE_FO|") or not key[7:].isdigit():
        raise OptionQuoteError(502, "UPSTOX_INVALID_CONTRACT_KEY")

    quotes = _get(token, "/market-quote/quotes", {"instrument_key": key})
    if not isinstance(quotes, dict):
        raise OptionQuoteError(502, "UPSTOX_INVALID_QUOTE")
    exact = [row for row in quotes.values() if isinstance(row, dict) and row.get("instrument_token") == key]
    if len(exact) != 1:
        raise OptionQuoteError(502, "UPSTOX_EXACT_CONTRACT_QUOTE_UNAVAILABLE")
    quote = exact[0]
    lot_size = contract.get("lot_size")
    lot_size = lot_size if type(lot_size) is int and lot_size > 0 else None
    received = now if now is not None else datetime.now(timezone.utc)
    trade_time = _trade_time(quote.get("last_trade_time"), received)
    price = quote.get("last_price")
    available = type(price) in (int, float) and isfinite(price) and price > 0 and trade_time is not None
    if not available:
        price, status = None, "LTP_UNAVAILABLE"
    elif received - trade_time <= timedelta(seconds=60):
        status = "RECENT_TRADE"
    else:
        status = "LAST_RECORDED_TRADE"

    return {
        "provider": "Upstox", "underlying": UNDERLYING, "instrument_key": key,
        "trading_symbol": contract.get("trading_symbol"),
        "contract_expiry": expiry, "strike": str(strike_price), "side": side,
        "ltp": price, "lot_size": lot_size,
        "one_lot_at_ltp": round(price * lot_size, 2) if price is not None and lot_size else None,
        "last_trade_at": trade_time.isoformat() if trade_time else None,
        "status": status, "analysis_only": True,
    }
