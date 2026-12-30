"""Pure parsing and validation; only owner-approved holding fields are public."""
import csv
import io
import re
import unicodedata
import json
from urllib.request import urlopen
from functools import lru_cache
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


class InvalidInput(ValueError):
    """Safe, fixed errors only: do not put financial input or credentials in messages."""


SUMMARY_NAMES = {"總預估損益", "總預估現值", "總融資金額", "合計", "小計", "總計"}
SCHEMAS = {
    "TW": {"required": {"股票名稱", "股數", "現值", "幣別", "交易別", "預估損益", "報酬率"}, "quantity": "股數", "currency": {"台幣", "新台幣", "TWD", "NTD"}},
    "US": {"required": {"代號", "股票名稱", "目前庫存", "現值", "幣別", "市場", "投資損益", "報酬率"}, "quantity": "目前庫存", "currency": {"美元", "USD"}},
}


@lru_cache(maxsize=1)
def tw_symbol_map():
    result = {}
    urls = [
        "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
        "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes",
    ]
    for url in urls:
        try:
            with urlopen(url, timeout=15) as response:
                rows = json.load(response)
            for row in rows:
                code = str(row.get("Code") or row.get("SecuritiesCompanyCode") or "").strip()
                name = str(row.get("Name") or row.get("CompanyName") or "").strip()
                if code and name:
                    result.setdefault(name, set()).add(code)
        except (OSError, ValueError):
            continue
    return {
        name: next(iter(codes))
        for name, codes in result.items()
        if len(codes) == 1
    }


def number(value):
    value = unicodedata.normalize("NFKC", str(value)).strip().replace(",", "")
    if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", value):
        raise InvalidInput("INVALID_NUMBER")
    try:
        result = Decimal(value)
    except InvalidOperation:
        raise InvalidInput("INVALID_NUMBER") from None
    if not result.is_finite() or abs(result) > Decimal("1000000000000"):
        raise InvalidInput("NUMBER_OUT_OF_RANGE")
    return result


def broker_metric(value, percentage=False):
    value = unicodedata.normalize("NFKC", str(value)).strip()
    if value in ("", "—", "--", "N/A"):
        return None
    if percentage:
        if not value.endswith("%"):
            raise InvalidInput("INVALID_BROKER_RETURN")
        value = value[:-1].strip()
    return format(number(value), "f")


def text(value, max_length=100):
    result = unicodedata.normalize("NFKC", str(value)).strip()
    if not result or len(result) > max_length or any(ord(c) < 32 for c in result) or result[0] in "=+@":
        raise InvalidInput("INVALID_LABEL")
    return result


def parse_holdings(raw, market, as_of, allow_empty=False):
    if market not in SCHEMAS or len(raw) > 2_000_000:
        raise InvalidInput("INVALID_CSV_INPUT")
    date.fromisoformat(as_of)
    decoded = None
    for encoding in ("utf-8-sig", "cp950", "utf-16"):
        try:
            decoded = raw.decode(encoding)
            break
        except UnicodeError:
            continue
    if decoded is None:
        raise InvalidInput("UNSUPPORTED_CSV_ENCODING")
    reader = csv.DictReader(io.StringIO(decoded), strict=True)
    schema = SCHEMAS[market]
    if not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames)) or not schema["required"].issubset(reader.fieldnames):
        raise InvalidInput("CSV_HEADERS_CHANGED")
    positions, observed, summaries = [], set(), {}
    try:
        for index, row in enumerate(reader):
            if index > 5000 or None in row:
                raise InvalidInput("CSV_ROW_INCOMPLETE")
            name = text(row["股票名稱"])
            if name in SUMMARY_NAMES:
                # Broker summary rows put their value in the quantity column.
                summaries[name] = number(row[schema["quantity"]])
                continue
            if any(value is None for value in row.values()):
                raise InvalidInput("CSV_ROW_INCOMPLETE")
            quantity, value = number(row[schema["quantity"]]), number(row["現值"])
            if quantity < 0 or value < 0 or (quantity == 0 and value != 0):
                raise InvalidInput("UNSUPPORTED_POSITION")
            if row["幣別"].strip() not in schema["currency"]:
                raise InvalidInput("UNEXPECTED_CURRENCY")
            if market == "TW" and row["交易別"].strip() != "現股":
                raise InvalidInput("MARGIN_OR_SHORT_REQUIRES_REVIEW")
            if market == "US" and row["市場"].strip() not in ("美國", "US", "USA"):
                raise InvalidInput("UNEXPECTED_MARKET")
            symbol = text(row["代號"], 24).upper() if market == "US" else None
            if symbol and not re.fullmatch(r"[A-Z0-9][A-Z0-9./\-^]{0,23}", symbol):
                raise InvalidInput("INVALID_SYMBOL")
            identity = symbol or name
            if identity in observed:
                raise InvalidInput("DUPLICATE_POSITION")
            observed.add(identity)
            if quantity > 0:
                positions.append({"identity": identity, "symbol": symbol, "name": name, "quantity": format(quantity, "f"), "value": str(value),
                                  "unrealizedPnl": broker_metric(row["預估損益" if market == "TW" else "投資損益"]),
                                  "returnPct": broker_metric(row["報酬率"], percentage=True)})
    except csv.Error:
        raise InvalidInput("INVALID_CSV") from None
    if not positions and not allow_empty:
        raise InvalidInput("EMPTY_HOLDINGS_REQUIRES_APPROVAL")
    if summaries.get("總融資金額", Decimal(0)) != 0:
        raise InvalidInput("MARGIN_REQUIRES_REVIEW")
    total = sum((Decimal(p["value"]) for p in positions), Decimal(0))
    if total <= 0 and positions:
        raise InvalidInput("ZERO_TOTAL_VALUE")
    if "總預估現值" in summaries and abs(summaries["總預估現值"] - total) > Decimal(max(2, len(positions))):
        raise InvalidInput("CSV_TOTAL_MISMATCH")
    return {"asOf": as_of, "market": market, "positions": sorted(positions, key=lambda p: p["identity"])}


def public_holdings(snapshot):
    total = sum((Decimal(p["value"]) for p in snapshot["positions"]), Decimal(0))
    return {"market": snapshot["market"], "asOf": snapshot["asOf"], "positions": [
        {"symbol": p["symbol"] or (tw_symbol_map().get(p["name"]) if snapshot["market"] == "TW" else None), "name": p["name"], "quantity": p["quantity"],
         "unrealizedPnl": p["unrealizedPnl"], "returnPct": p["returnPct"], "weightPct": float((Decimal(p["value"]) / total * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))}
        for p in snapshot["positions"]
    ]}


def holding_changes(previous, current):
    if previous is None:
        return {"market": current["market"], "from": None, "to": current["asOf"], "status": "baseline", "events": []}
    if previous["market"] != current["market"] or current["asOf"] < previous["asOf"]:
        raise InvalidInput("SNAPSHOT_ORDER_ERROR")
    old = {p["identity"]: p for p in previous["positions"]}
    new = {p["identity"]: p for p in current["positions"]}
    events = []
    # A TW export contains no ticker. A simultaneous name removal/addition could be a rename.
    possible_rename = current["market"] == "TW" and bool(old.keys() - new.keys()) and bool(new.keys() - old.keys())
    for identity in sorted(old.keys() | new.keys()):
        before, after = old.get(identity), new.get(identity)
        prior = Decimal(before["quantity"]) if before else Decimal(0)
        latest = Decimal(after["quantity"]) if after else Decimal(0)
        if prior == latest:
            continue
        kind = "新建倉" if before is None else "清倉" if after is None else "加碼" if latest > prior else "減碼"
        suspect = possible_rename and (before is None or after is None)
        if prior > 0 and latest > 0:
            ratio = max(prior, latest) / min(prior, latest)
            # Splits/merges are observationally ambiguous. Do not report them as ordinary trades.
            suspect = suspect or (ratio >= 2 and abs(ratio - ratio.to_integral_value()) < Decimal("0.000001"))
        p = after or before
        events.append({"symbol": p["symbol"], "name": p["name"], "kind": "待確認異動" if suspect else kind,
                       "quantityChange": format(latest - prior, "f")})
    return {"market": current["market"], "from": previous["asOf"], "to": current["asOf"], "status": "compared", "events": events}


def parse_ocr(observations):
    if not isinstance(observations, list) or not observations:
        raise InvalidInput("OCR_EMPTY")
    rows = []
    for row in observations:
        if not isinstance(row, dict) or not {"text", "confidence", "x", "y", "width", "height"}.issubset(row):
            raise InvalidInput("OCR_INVALID_RESULT")
        if row["confidence"] < .25:
            continue
        normalized = unicodedata.normalize("NFKC", row["text"])
        normalized = re.sub(r"\s+", "", normalized).replace("，", ",").replace("＄", "$")
        rows.append({**row, "text": normalized})
    joined = "\n".join(row["text"] for row in rows)
    if not all(label in joined for label in ("月初提領報酬", "達成進度", "目標")) or not (
            "離職" in joined or "裸辭倒數" in joined):
        raise InvalidInput("OCR_LAYOUT_NOT_RECOGNIZED")

    def unique_int(pattern, selected):
        values = {int(m.group(1).replace(",", "")) for r in selected for m in re.finditer(pattern, r["text"])}
        if len(values) != 1:
            raise InvalidInput("OCR_MISSING_OR_AMBIGUOUS_FIELD")
        return values.pop()

    top = [r for r in rows if .15 < r["y"] < .40]
    countdown_text = "".join(r["text"] for r in sorted(top, key=lambda r: r["x"]))
    countdown = re.search(r"(\d+)月(\d+)[日天]", countdown_text)
    if not countdown:
        raise InvalidInput("OCR_COUNTDOWN_MISSING")
    months, days = map(int, countdown.groups())
    if not 0 <= months <= 1200 or not 0 <= days <= 31:
        raise InvalidInput("OCR_COUNTDOWN_INVALID")
    day = unique_int(r"第(\d+)天", rows)
    if not 1 <= day <= 1000000:
        raise InvalidInput("OCR_DAY_INVALID")
    amount_rows = [r for r in rows if r["x"] > .40 and .53 < r["y"] < .85 and "$" in r["text"]]
    amount = unique_int(r"\$([\d,]+)(?![\d.,])", amount_rows)
    # The screenshot repeats amount and target in two independent UI areas.
    if len(amount_rows) < 2:
        raise InvalidInput("OCR_AMOUNT_NOT_CORROBORATED")
    target_rows = [r for r in rows if ("每月" in r["text"] or "目標" in r["text"]) and "$" in r["text"]]
    target = unique_int(r"\$([\d,]+)(?![\d.,])", target_rows)
    if len(target_rows) < 2 or target <= 0 or amount < 0:
        raise InvalidInput("OCR_TARGET_NOT_CORROBORATED")
    matches = [m.group(1) for r in rows if "達成進度" in r["text"] for m in re.finditer(r"(\d+(?:\.\d+)?)%", r["text"])]
    if len(matches) != 1:
        raise InvalidInput("OCR_PERCENT_MISSING")
    percent = Decimal(matches[0])
    expected = (Decimal(amount) * 100 / target).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    if percent != expected:
        raise InvalidInput("OCR_PERCENT_AMOUNT_MISMATCH")
    return {"day": day, "amount": amount, "target": target, "percentage": float(percent), "countdown": {"months": months, "days": days}}


def merge_progress(history, result, as_of, target, *, revise_latest=False):
    if result["target"] != target:
        raise InvalidInput("TARGET_CHANGE_REQUIRES_APPROVAL")
    result_date = date.fromisoformat(as_of)
    record = {"day": result["day"], "date": as_of, "amount": result["amount"]}
    rows = [dict(r) for r in history]
    same = next((r for r in rows if r["day"] == record["day"]), None)
    if same:
        if same["date"] and same["date"] != as_of:
            raise InvalidInput("EXISTING_DAY_CONFLICT")
        if same["amount"] != record["amount"] and not (
                revise_latest and same is rows[-1] and same["date"] == as_of):
            raise InvalidInput("EXISTING_DAY_CONFLICT")
        same.update(record)
    else:
        if rows and result["day"] <= rows[-1]["day"]:
            raise InvalidInput("STALE_SCREENSHOT")
        rows.append(record)
    dated = [r for r in rows if r["date"]]
    for before, after in zip(dated, dated[1:]):
        elapsed = (date.fromisoformat(after["date"]) - date.fromisoformat(before["date"])).days
        if elapsed <= 0 or elapsed != after["day"] - before["day"]:
            raise InvalidInput("SCREENSHOT_DAY_DATE_MISMATCH")
    return rows
