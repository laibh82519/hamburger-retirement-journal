"""Manual acceptance against real Drive inputs and live Pages, without source edits.

No raw input/state/credential is printed or uploaded. Faults exist only in memory.
"""
import copy
import json
import tempfile
import urllib.request
import uuid
from pathlib import Path
from unittest.mock import patch
from . import run
from .core import InvalidInput, parse_holdings, public_holdings
from .pipeline import candidate, validate_public


def verify():
    config, drive = run.cloud_client()
    baseline = drive.load_state()
    if not baseline or not baseline.get('active') or baseline.get('pending'):
        raise InvalidInput('ACCEPTANCE_REQUIRES_FINALIZED_RELEASE')
    active = baseline['active']
    live_id = run.get_live_release(config['public_site_url'])
    if live_id != active['releaseId']:
        raise InvalidInput('ACCEPTANCE_RELEASE_MISMATCH')
    url = config['public_site_url'].rstrip('/') + '/data/live.json?acceptance=' + uuid.uuid4().hex
    with urllib.request.urlopen(url, timeout=30) as response:
        public = json.load(response)
    validate_public(public)
    if public != active['public']:
        raise InvalidInput('ACCEPTANCE_PUBLIC_PAYLOAD_MISMATCH')
    sources = drive.list_inputs(config['drive_folder_id'], config['selectors'])
    counts = {}
    for market in ('TW', 'US'):
        parsed = parse_holdings(sources[market]['raw'], market, sources[market]['asOf'])
        if public_holdings(parsed) != next(row for row in public['holdings'] if row['market'] == market):
            raise InvalidInput(f'ACCEPTANCE_HOLDINGS_MISMATCH_{market}')
        counts[market] = len(parsed['positions'])
    observed = run.ocr(sources['screenshot']['raw'])
    latest = public['records'][-1]
    if observed['day'] != latest['day'] or observed['amount'] != latest['amount'] or observed['target'] != public['target']:
        raise InvalidInput('ACCEPTANCE_OCR_MISMATCH')
    if any(observed['countdown'][key] != public['countdown'][key] for key in ('months', 'days')):
        raise InvalidInput('ACCEPTANCE_COUNTDOWN_MISMATCH')
    seed = run.read_json(run.ROOT / 'data/records.json')
    if candidate(active, sources, None, seed) is not None:
        raise InvalidInput('ACCEPTANCE_NEW_SOURCE_DURING_TEST')
    # Two real stage executions must independently skip with the same source data.
    with tempfile.TemporaryDirectory(prefix='retirement-acceptance-') as temp:
        for _ in range(2):
            output = Path(temp) / 'dist'
            run.stage_cloud(output)
            if output.exists():
                raise InvalidInput('ACCEPTANCE_REPLAY_BUILT_OUTPUT')
        # Exercise the same production stage entry point with a corrupt latest CSV.
        # This proxy refuses every attempted state write; real Drive files are untouched.
        class FaultDrive:
            writes = 0
            def load_state(self):
                return copy.deepcopy(baseline)
            def list_inputs(self, *args):
                corrupted = copy.deepcopy(sources)
                corrupted['US']['raw'] = b'INVALID_CSV_ACCEPTANCE_TEST'
                return corrupted
            def save_state(self, value):
                self.writes += 1
                raise InvalidInput('ACCEPTANCE_UNEXPECTED_WRITE')
        fault = FaultDrive()
        rejected = False
        with patch.object(run, 'cloud_client', return_value=(config, fault)):
            try:
                run.stage_cloud(Path(temp) / 'failed-dist')
            except InvalidInput:
                rejected = True
        if not rejected or fault.writes or (Path(temp) / 'failed-dist').exists():
            raise InvalidInput('ACCEPTANCE_FAULT_NOT_CONTAINED')
    if drive.load_state() != baseline or run.get_live_release(config['public_site_url']) != live_id:
        raise InvalidInput('ACCEPTANCE_PREVIOUS_VERSION_CHANGED')
    print(json.dumps({'acceptance': 'PASS', 'holdings': counts, 'brokerHoldingMetrics': 'MATCH', 'ocr': 'MATCH', 'countdown': 'MATCH',
                      'historyRecords': len(public['records']), 'replays': 2, 'noNewData': 'SKIP',
                      'invalidLatestCsv': 'REJECTED', 'privateBaseline': 'UNCHANGED', 'liveRelease': 'UNCHANGED',
                      'publicSchemaPrivacy': 'PASS'}, ensure_ascii=False))


if __name__ == '__main__':
    try:
        verify()
    except Exception as error:
        code = str(error)
        if isinstance(error, InvalidInput) and code.isascii() and code.isupper() and code.replace('_', '').isalnum() and len(code) <= 80:
            print('CLOUD_ACCEPTANCE_FAILED: ' + code)
        else:
            print('CLOUD_ACCEPTANCE_FAILED: ' + type(error).__name__)
        raise SystemExit(1)
