"""Read-only acceptance. Never stages inputs, OCRs, publishes or writes checkpoints."""
import json
import urllib.request
import uuid
from . import run
from .core import InvalidInput
from .pipeline import validate_public
from .coordinator import plan, WaitForBatch
from datetime import datetime, timezone


def verify():
    config, drive = run.cloud_client()
    baseline = drive.load_state()
    if not baseline or not baseline.get('active') or baseline.get('pending'):
        raise InvalidInput('ACCEPTANCE_REQUIRES_FINALIZED_RELEASE')
    active = baseline['active']
    url = config['public_site_url'].rstrip('/') + '/data/live.json?acceptance=' + uuid.uuid4().hex
    with urllib.request.urlopen(url, timeout=30) as response:
        public = json.load(response)
    validate_public(public)
    if public != active['public'] or public['releaseId'] != active['releaseId']:
        raise InvalidInput('ACCEPTANCE_PUBLIC_CHECKPOINT_MISMATCH')
    status = 'NO_NEW_DATA'
    try:
        batch = plan(active, drive.list_batches(config['drive_folder_id'], config['selectors']), datetime.now(timezone.utc))
        if batch:
            status = 'COMPLETE_BATCH_PENDING_NORMAL_UPDATE'
    except WaitForBatch as error:
        status = str(error)
    if drive.load_state() != baseline or run.get_live_release(config['public_site_url']) != active['releaseId']:
        raise InvalidInput('ACCEPTANCE_PREVIOUS_VERSION_CHANGED')
    print(json.dumps({'acceptance': 'PASS', 'mode': 'READ_ONLY', 'publicSchemaPrivacy': 'PASS',
                      'checkpoint': 'MATCH', 'sourceMetadata': status, 'liveRelease': 'UNCHANGED',
                      'privateState': 'UNCHANGED', 'ocr': 'NOT_RUN', 'publication': 'NOT_RUN'}))


if __name__ == '__main__':
    try:
        verify()
    except Exception:
        print('CLOUD_ACCEPTANCE_FAILED: previous version retained; private details suppressed.')
        raise SystemExit(1)
