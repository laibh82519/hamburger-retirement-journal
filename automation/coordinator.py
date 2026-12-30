"""Current-cycle/outbox coordinator. No raw inputs are stored in checkpoints."""
import copy
from datetime import datetime, date, timedelta, timezone
import hashlib
import json
from . import core
from .core import InvalidInput, parse_holdings, holding_changes, public_holdings, merge_progress
from .cycles import TZ, instant, timeline
from .pipeline import digest, validate_public, HOLDINGS_PROJECTION_VERSION
import uuid

SETTLE_SECONDS = 90
CHANGE_CLASSIFICATION_VERSION = 1


class WaitForBatch(InvalidInput):
    """Safe non-publication; a later backup may complete the batch."""


def checksum(item):
    result = item.get('md5Checksum', '')
    if not isinstance(result, str) or len(result) != 32 or any(c not in '0123456789abcdef' for c in result):
        raise WaitForBatch('WAIT_SOURCE_CHECKSUM')
    return result


def event_id(cycle, changes):
    normalized = []
    from decimal import Decimal
    for group in changes:
        for row in group['events']:
            normalized.append([group['market'], group['from'], group['to'], row['symbol'], row['name'], row['kind'],
                               (format(Decimal(row['quantityChange']), 'f').rstrip('0').rstrip('.') if '.' in format(Decimal(row['quantityChange']), 'f') else format(Decimal(row['quantityChange']), 'f'))])
    return digest(json.dumps([cycle, sorted(normalized, key=lambda r: json.dumps(r, ensure_ascii=False))],
                             ensure_ascii=False, separators=(',', ':')).encode())


def plan(active, batches, now, sessions=None):
    from .cycles import completed_day, session
    cutoff = completed_day(now)
    lookup = (lambda d: next(row for row in sessions if row['date'] == d.isoformat())) if sessions is not None else session
    state = (active or {}).get('tradingState', {})
    watermark = state.get('cycle')
    if not watermark and active:
        watermark = max(row['asOf'] for row in active['holdings'].values())
    for cycle, catalog in sorted(batches.items()):
        day = date.fromisoformat(cycle)
        if day > cutoff or (watermark and cycle < watermark):
            continue
        selected = lookup(day)
        if not selected['completedAt']:
            continue
        if selected['completedAt'] > now:
            raise WaitForBatch('WAIT_SESSION_CLOSE')
        opened = selected['open']
        if not active and not all(opened.values()):
            raise WaitForBatch('WAIT_INITIAL_BOTH_MARKET_BASELINES')
        relevant = ['screenshot'] + [m for m in ('TW', 'US') if opened[m]]
        if any(m not in catalog for m in relevant):
            raise WaitForBatch('WAIT_COMPLETE_DATED_BATCH')
        for m in relevant:
            checksum(catalog[m])
            if catalog[m].get('cycleDate') != cycle:
                raise WaitForBatch('WAIT_BATCH_DATE_MISMATCH')
            stamp = instant(catalog[m]['modifiedTime'])
            if (now - stamp).total_seconds() < SETTLE_SECONDS:
                raise WaitForBatch('WAIT_UPLOAD_SETTLING')
        if watermark and cycle > watermark:
            start = date.fromisoformat(watermark) + timedelta(days=1)
            if (day - start).days > 366:
                raise WaitForBatch('WAIT_LONG_GAP_REVIEW')
            while start < day:
                if lookup(start)['completedAt']:
                    # Do not overtake an absent older trading batch. Its dated files may arrive later.
                    raise WaitForBatch('WAIT_MISSING_EARLIER_CYCLE')
                start += timedelta(days=1)
        prior = (active or {}).get('sources', {})
        same = all(prior.get(m, {}).get('md5') == checksum(catalog[m]) for m in relevant)
        if watermark == cycle and same:
            if not state.get('cycle'):
                continue
            groups = active['public']['changes']
            # Recompute a prior uncertain classification once under the new rules.
            refresh_changes = (
                state.get('changeClassificationVersion', 0) < CHANGE_CLASSIFICATION_VERSION
                and any(row['kind'] == '待確認異動' for group in groups for row in group['events'])
            )
            # A closed position may no longer appear in either public holdings list.
            missing = [row['name'] for group in groups if group['market'] == 'TW'
                       for row in group['events'] if not row['symbol']]
            if not refresh_changes and not any(name in core.tw_symbol_map() for name in missing):
                continue
        if active and watermark != cycle and prior.get('screenshot', {}).get('md5') == checksum(catalog['screenshot']):
            raise WaitForBatch('WAIT_NEW_RETIREMENT_SCREENSHOT')
        return {'cycle': cycle, 'open': opened, 'completedAt': selected['completedAt'].isoformat(),
                'dateBasis': 'owner-labelled-cycle', 'catalog': {m: catalog[m] for m in relevant}}
    return None

def acknowledge(queue, note):
    if not isinstance(note, dict) or not note.get('cycleDate') or not note.get('sourceChangeId') or not isinstance(note.get('rows'), list):
        return copy.deepcopy(queue)
    keep = []
    # Prior receipts come only from the same public notes repository's successful source/draft checks.
    receipts = note.get('acknowledgedCycles', [])
    if not isinstance(receipts, list):
        receipts = []
    current_matches = False
    current_item = next((i for i in queue if i['cycleDate'] == note['cycleDate'] and i['changeId'] == note['sourceChangeId']), None)
    if current_item:
        try:
            groups = []
            for group in current_item['changes']:
                rows = [r for r in note['rows'] if r['market'] == group['market']]
                if any(r['from'] != group['from'] or r['to'] != group['to'] for r in rows):
                    raise ValueError()
                groups.append({**group, 'events': [{k: r[k] for k in ('symbol', 'name', 'kind', 'quantityChange')} for r in rows]})
            current_matches = event_id(current_item['cycleDate'], groups) == current_item['changeId']
        except (KeyError, ValueError, TypeError):
            pass
    for item in queue:
        matched = current_matches and item is current_item
        if current_matches and any(isinstance(r, dict) and r.get('cycleDate') == item['cycleDate'] and
                                   r.get('changeId') == item['changeId'] for r in receipts):
            matched = True
        if not matched:
            keep.append(copy.deepcopy(item))
    return keep


def candidate(active, batch, downloads, observed, seed, now, note=None):
    cycle, opened = batch['cycle'], batch['open']
    state = (active or {}).get('tradingState', {})
    same_cycle = state.get('cycle') == cycle
    # Freeze the preceding cycle's holdings: subsequent TW/US revisions recompute the full net interval.
    before = copy.deepcopy(state['beforeHoldings'] if same_cycle else (active or {}).get('holdings', {}))
    holdings = copy.deepcopy((active or {}).get('holdings', {}))
    sources = copy.deepcopy((active or {}).get('sources', {}))
    changes, market_meta = [], []
    for market in ('TW', 'US'):
        if opened[market]:
            meta = batch['catalog'][market]
            raw = downloads.get(market)
            old_source = sources.get(market, {})
            if raw is not None:
                if hashlib.md5(raw).hexdigest() != checksum(meta):
                    raise WaitForBatch('WAIT_SOURCE_CHANGED_DURING_READ')
                snapshot = parse_holdings(raw, market, cycle)
            elif old_source.get('md5') == checksum(meta) and market in holdings:
                snapshot = copy.deepcopy(holdings[market]); snapshot['asOf'] = cycle
            else:
                raise WaitForBatch('WAIT_MISSING_VERIFIED_INPUT')
            changes.append(holding_changes(before.get(market), snapshot))
            holdings[market] = snapshot
            sources[market] = {'id': meta['id'], 'hash': digest(raw) if raw is not None else old_source['hash'],
                               'md5': checksum(meta), 'asOf': cycle, 'modifiedTime': meta['modifiedTime']}
        else:
            if market not in holdings:
                raise WaitForBatch('WAIT_CLOSED_MARKET_BASELINE')
            changes.append({'market': market, 'from': holdings[market]['asOf'], 'to': holdings[market]['asOf'],
                            'status': 'closed', 'events': []})
        market_meta.append({'market': market, 'sessionDate': cycle if opened[market] else None,
                            'isOpen': opened[market], 'snapshotDate': None,
                            'intervalFrom': changes[-1]['from'], 'intervalTo': changes[-1]['to'],
                            'dateBasis': batch.get('dateBasis', 'completed-session-window') if opened[market] else 'last-valid-closed-market'})
    history = copy.deepcopy(active['public']['records'] if active else seed['records'])
    target = active['public']['target'] if active else seed['target']
    countdown = copy.deepcopy(active['public']['countdown'] if active else None)
    image_meta = batch['catalog']['screenshot']
    image_changed = not active or sources.get('screenshot', {}).get('md5') != checksum(image_meta)
    if image_changed:
        raw = downloads.get('screenshot')
        if raw is None or hashlib.md5(raw).hexdigest() != checksum(image_meta) or observed is None:
            raise WaitForBatch('WAIT_VERIFIED_SCREENSHOT')
        # Preserve existing retirement upload-date semantics, never rewrite older history.
        uploaded_on = instant(image_meta['modifiedTime']).astimezone(TZ).date()
        if history and observed['day'] < history[-1]['day']:
            raise WaitForBatch('WAIT_STALE_RETIREMENT_SCREENSHOT')
        dated = [r for r in history if r['date']]
        if dated:
            anchor = dated[-1]
            as_of = (date.fromisoformat(anchor['date']) + timedelta(days=observed['day'] - anchor['day'])).isoformat()
            if date.fromisoformat(as_of) > uploaded_on:
                raise WaitForBatch('WAIT_RETIREMENT_DAY_CONFIRMATION')
        else:
            as_of = uploaded_on.isoformat()
        revision = bool(history and observed['day'] == history[-1]['day'] and
                        history[-1]['amount'] != observed['amount'])
        if revision:
            prior = sources.get('screenshot', {})
            if (prior.get('asOf') != as_of or not prior.get('modifiedTime') or
                    instant(image_meta['modifiedTime']) <= instant(prior['modifiedTime'])):
                raise WaitForBatch('WAIT_NEWER_RETIREMENT_SCREENSHOT')
        history = merge_progress(history, observed, as_of, target, revise_latest=revision)
        countdown = {**observed['countdown'], 'sourceDay': observed['day'], 'asOf': as_of}
        sources['screenshot'] = {'id': image_meta['id'], 'hash': digest(raw), 'md5': checksum(image_meta),
                                 'asOf': as_of, 'modifiedTime': image_meta['modifiedTime']}
    projected = [public_holdings(holdings[m]) for m in ('TW', 'US')]
    known = {(g['market'], p['name']): p['symbol'] for g in projected for p in g['positions']}
    if active:
        known.update({(g['market'], p['name']): p['symbol'] for g in active['public']['holdings'] for p in g['positions'] if p['symbol']})
    if same_cycle:
        known.update({(g['market'], r['name']): r['symbol'] for g in active['public']['changes']
                      for r in g['events'] if r['symbol']})
    for group in changes:
        for row in group['events']:
            row['symbol'] = row['symbol'] or known.get((group['market'], row['name']))
            if group['market'] == 'TW' and not row['symbol']:
                row['symbol'] = core.tw_symbol_map().get(row['name'])
    queue = acknowledge(state.get('outbox', []), note)
    queue = [item for item in queue if item['cycleDate'] != cycle]
    release = uuid.uuid4().hex
    cycle_data = {'cycleDate': cycle, 'complete': True, 'changeId': event_id(cycle, changes),
                  'sourceRelease': release, 'completedAt': batch['completedAt'], 'markets': market_meta, 'changes': changes}
    if any(g['events'] for g in changes):
        queue.append(cycle_data)
    public = {'version': 1, 'releaseId': release, 'updatedOn': now.astimezone(TZ).date().isoformat(), 'target': target,
              'records': history, 'countdown': countdown,
              'holdings': projected, 'cashPct': None, 'changes': changes,
              'trading': {'schemaVersion': 1, 'publishedAt': now.isoformat(), 'latest': cycle_data, 'pendingCycles': queue}}
    validate_public(public)
    return {'releaseId': release, 'holdingsProjectionVersion': HOLDINGS_PROJECTION_VERSION, 'holdings': holdings,
            'sources': sources, 'public': public,
            'tradingState': {'cycle': cycle, 'beforeHoldings': before, 'outbox': queue,
                             'changeClassificationVersion': CHANGE_CLASSIFICATION_VERSION}}
