"""Two-phase state: only promote a candidate after its release is actually live."""
import copy
import hashlib
import json
import shutil
import uuid
from pathlib import Path
from .core import InvalidInput, holding_changes, merge_progress, number, parse_holdings, public_holdings

HOLDINGS_PROJECTION_VERSION = 3

PUBLIC_FILES = ("index.html", "styles.css", "app.js", "data.mjs", "quotes.mjs", ".nojekyll")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def recover(envelope, live_release):
    state = copy.deepcopy(envelope or {"version": 1, "active": None, "pending": None})
    if state.get("version") != 1:
        raise InvalidInput("STATE_VERSION_UNSUPPORTED")
    active, pending = state.get("active"), state.get("pending")
    if pending and pending["releaseId"] == live_release:
        state["active"], state["pending"] = pending, None
    elif (active and active["releaseId"] != live_release) or (not active and live_release):
        raise InvalidInput("STATE_AND_LIVE_RELEASE_MISMATCH")
    return state


def candidate(active, sources, ocr_result, seed, allow_empty_markets=()):
    if set(sources) != {"TW", "US", "screenshot"}:
        raise InvalidInput("MISSING_REQUIRED_SOURCE")
    old_sources = active["sources"] if active else {}
    changed = {key for key in sources if not old_sources.get(key) or old_sources[key]["hash"] != digest(sources[key]["raw"])}
    refresh_projection = bool(active and active.get("holdingsProjectionVersion", 1) != HOLDINGS_PROJECTION_VERSION)
    if not changed and not refresh_projection:
        return None
    holdings = copy.deepcopy(active["holdings"]) if active else {}
    changes = []
    for market in ("TW", "US"):
        if market in changed or refresh_projection:
            source = sources[market]
            snapshot = parse_holdings(source["raw"], market, source["asOf"], market in allow_empty_markets)
            if market in changed:
                changes.append(holding_changes(holdings.get(market), snapshot))
            holdings[market] = snapshot
    history = copy.deepcopy(active["public"]["records"] if active else seed["records"])
    target = active["public"]["target"] if active else seed["target"]
    countdown = copy.deepcopy(active["public"]["countdown"]) if active else None
    if "screenshot" in changed:
        if ocr_result is None:
            raise InvalidInput("OCR_REQUIRED")
        history = merge_progress(history, ocr_result, sources["screenshot"]["asOf"], target)
        countdown = {**ocr_result["countdown"], "sourceDay": ocr_result["day"], "asOf": sources["screenshot"]["asOf"]}
    if not changes and active:
        changes = copy.deepcopy(active["public"]["changes"])
    release = uuid.uuid4().hex
    public = {"version": 1, "releaseId": release, "updatedOn": max(s["asOf"] for s in sources.values()), "target": target,
              "records": history, "countdown": countdown, "holdings": [public_holdings(holdings[m]) for m in ("TW", "US")],
              "cashPct": None, "changes": changes}
    validate_public(public)
    return {"releaseId": release, "holdingsProjectionVersion": HOLDINGS_PROJECTION_VERSION, "holdings": holdings, "public": public,
            "sources": {key: {"id": source.get("id"), "hash": digest(source["raw"]), "asOf": source["asOf"]} for key, source in sources.items()}}


def validate_public(public):
    """Allowlisted contract: only approved quantities, broker P/L and returns; no cost, value, IDs or accounts."""
    def exact(obj, keys):
        if not isinstance(obj, dict) or set(obj) != set(keys):
            raise InvalidInput("PUBLIC_SCHEMA_REJECTED")
    public_keys = ("version", "releaseId", "updatedOn", "target", "records", "countdown", "holdings", "cashPct", "changes")
    exact(public, public_keys + (("trading",) if "trading" in public else ()))
    if public["version"] != 1 or public["target"] != 50000 or public["cashPct"] is not None:
        raise InvalidInput("PUBLIC_SCHEMA_REJECTED")
    if public["countdown"]:
        exact(public["countdown"], ("months", "days", "sourceDay", "asOf"))
    for row in public["records"]:
        exact(row, ("day", "date", "amount"))
    for group in public["holdings"]:
        exact(group, ("market", "asOf", "positions"))
        for row in group["positions"]:
            exact(row, ("symbol", "name", "weightPct", "quantity", "unrealizedPnl", "returnPct"))
            if not isinstance(row["quantity"], str) or number(row["quantity"]) <= 0:
                raise InvalidInput("PUBLIC_SCHEMA_REJECTED")
            for field in ("unrealizedPnl", "returnPct"):
                if row[field] is not None:
                    if not isinstance(row[field], str):
                        raise InvalidInput("PUBLIC_SCHEMA_REJECTED")
                    number(row[field])
    for group in public["changes"]:
        exact(group, ("market", "from", "to", "status", "events"))
        for row in group["events"]:
            keys = {"symbol", "name", "kind"}
            if "quantityChange" in row:
                keys.add("quantityChange")
                if row["quantityChange"] is not None:
                    if not isinstance(row["quantityChange"], str) or number(row["quantityChange"]) == 0:
                        raise InvalidInput("PUBLIC_SCHEMA_REJECTED")
            exact(row, keys)
    if 'trading' in public:
        from datetime import date, datetime
        trading = public['trading']
        exact(trading, ('schemaVersion', 'publishedAt', 'latest', 'pendingCycles'))
        if trading['schemaVersion'] != 1 or not isinstance(trading['pendingCycles'], list):
            raise InvalidInput('PUBLIC_CYCLE_SCHEMA_REJECTED')
        if datetime.fromisoformat(trading['publishedAt']).tzinfo is None:
            raise InvalidInput('PUBLIC_CYCLE_SCHEMA_REJECTED')
        if trading['latest']['changes'] != public['changes'] or trading['latest']['sourceRelease'] != public['releaseId']:
            raise InvalidInput('PUBLIC_CYCLE_LATEST_MISMATCH')
        seen_cycles = []
        for item in [trading['latest']] + trading['pendingCycles']:
            exact(item, ('cycleDate', 'complete', 'changeId', 'sourceRelease', 'completedAt', 'markets', 'changes'))
            date.fromisoformat(item['cycleDate'])
            if item['complete'] is not True or not isinstance(item['changeId'], str) or len(item['changeId']) != 64:
                raise InvalidInput('PUBLIC_CYCLE_SCHEMA_REJECTED')
            if datetime.fromisoformat(item['completedAt']).tzinfo is None:
                raise InvalidInput('PUBLIC_CYCLE_SCHEMA_REJECTED')
            if sorted(g['market'] for g in item['changes']) != ['TW', 'US'] or sorted(m['market'] for m in item['markets']) != ['TW', 'US']:
                raise InvalidInput('PUBLIC_CYCLE_MARKETS_INCOMPLETE')
            for meta in item['markets']:
                exact(meta, ('market', 'sessionDate', 'isOpen', 'snapshotDate', 'intervalFrom', 'intervalTo', 'dateBasis'))
                if meta['snapshotDate'] is not None or type(meta['isOpen']) is not bool or meta['dateBasis'] not in ('owner-labelled-cycle', 'last-valid-closed-market'):
                    raise InvalidInput('PUBLIC_CYCLE_SCHEMA_REJECTED')
                group = next(g for g in item['changes'] if g['market'] == meta['market'])
                if meta['intervalFrom'] != group['from'] or meta['intervalTo'] != group['to']:
                    raise InvalidInput('PUBLIC_CYCLE_SCHEMA_REJECTED')
                if meta['isOpen']:
                    if meta['sessionDate'] != item['cycleDate'] or group['to'] != item['cycleDate'] or group['status'] not in ('baseline', 'compared'):
                        raise InvalidInput('PUBLIC_CYCLE_SCHEMA_REJECTED')
                elif meta['sessionDate'] is not None or group['status'] != 'closed' or group['events']:
                    raise InvalidInput('PUBLIC_CYCLE_SCHEMA_REJECTED')
            from .coordinator import event_id
            if event_id(item['cycleDate'], item['changes']) != item['changeId']:
                raise InvalidInput('PUBLIC_CYCLE_FINGERPRINT_MISMATCH')
            # Reuse the complete public-event allowlist for queued cycles as well.
            projection = {key: public[key] for key in public_keys}
            projection['changes'] = item['changes']
            validate_public(projection)
        seen_cycles = [item['cycleDate'] for item in trading['pendingCycles']]
        if seen_cycles != sorted(set(seen_cycles)):
            raise InvalidInput('PUBLIC_CYCLE_SCHEMA_REJECTED')
    json.dumps(public, allow_nan=False)


def build_public(root, output, public):
    validate_public(public)
    root, output = Path(root).resolve(), Path(output).resolve()
    if output == root or root.is_relative_to(output):
        raise InvalidInput("INVALID_BUILD_DIRECTORY")
    if output.exists():
        shutil.rmtree(output)
    (output / "data").mkdir(parents=True)
    for filename in PUBLIC_FILES:
        shutil.copyfile(root / filename, output / filename)
    (output / "data/live.json").write_text(json.dumps(public, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    (output / "data/records.json").write_text(json.dumps({"version": 1, "target": public["target"], "records": public["records"]}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def commit_pending(envelope, live_release):
    if not envelope.get("pending") or envelope["pending"]["releaseId"] != live_release:
        raise InvalidInput("PENDING_RELEASE_NOT_LIVE")
    return {"version": 1, "active": envelope["pending"], "pending": None}
