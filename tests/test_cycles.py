import copy
from datetime import datetime, date, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from automation import coordinator as c, cycles, run
from automation.core import parse_holdings, public_holdings, parse_ocr
from automation.pipeline import recover, commit_pending, digest, validate_public
from test_automation import csv_bytes, ocr_observations


def at(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def sessions(start='2026-12-20', end='2027-01-10', tw_closed=(), us_closed=()):
    rows=[];d=date.fromisoformat(start)
    while d<=date.fromisoformat(end):
        rows.append(cycles.session(d,lambda d:d.weekday()<5 and d.isoformat() not in tw_closed,
                                   lambda d:d.weekday()<5 and d.isoformat() not in us_closed))
        d+=timedelta(days=1)
    return rows


def base():
    holdings={m:parse_holdings(csv_bytes(m),m,'2026-12-25') for m in ('TW','US')}
    public={'version':1,'releaseId':'legacy','updatedOn':'2026-12-25','target':50000,
            'records':[{'day':426,'date':'2026-12-25','amount':41445}],
            'countdown':{'months':2,'days':20,'sourceDay':426,'asOf':'2026-12-25'},
            'holdings':[public_holdings(holdings[m]) for m in ('TW','US')],'cashPct':None,'changes':[]}
    raw={m:csv_bytes(m) for m in ('TW','US')};raw['screenshot']=b'old image'
    return {'releaseId':'legacy','holdings':holdings,'public':public,'sources':{
        m:{'hash':digest(b),'md5':hashlib.md5(b).hexdigest(),'asOf':'2026-12-25'} for m,b in raw.items()}}


def uploaded(cycle='2026-12-28', stamp='2026-12-28T21:40:00Z', tw='11', us='21', image=b'new image'):
    raw={'TW':csv_bytes('TW',[('AAA','Example A',tw,'100'),('BBB','Example B','20','200')]),
         'US':csv_bytes('US',[('AAA','Example A',us,'100'),('BBB','Example B','20','200')]),'screenshot':image}
    meta={m:{'id':'synthetic-'+m,'name':cycle+'_'+m,'cycleDate':cycle,'modifiedTime':stamp,'version':'1',
             'md5Checksum':hashlib.md5(b).hexdigest()} for m,b in raw.items()}
    return {cycle:meta},raw


def build(active=None, cycle='2026-12-28', stamp='2026-12-28T21:40:00Z', now='2026-12-28T22:00:00Z',
          day=430, tw='11', us='21', image=b'new image', table=None, note=None):
    active=base() if active is None else active
    catalog,raw=uploaded(cycle,stamp,tw,us,image)
    batch=c.plan(active,catalog,at(now),sessions=table or sessions())
    return c.candidate(active,batch,raw,parse_ocr(ocr_observations(day=day)),{'target':50000,'records':[]},at(now),note)


class JointCycleTests(unittest.TestCase):
    def setUp(self):
        self.symbols=patch('automation.core.tw_symbol_map',return_value={'Example A':'AAA','Example B':'BBB'});self.symbols.start()
    def tearDown(self): self.symbols.stop()

    def test_completed_cycles_for_every_weekday_both_timezones(self):
        for i in range(7):
            now=at('2026-12-28T22:00:00Z')+timedelta(days=i)
            self.assertEqual(cycles.completed_day(now),now.astimezone(cycles.TZ).date()-timedelta(days=1))
        self.assertEqual(cycles.completed_day(at('2026-12-27T22:00:00Z')).isoformat(),'2026-12-27')
        self.assertEqual(cycles.completed_day(at('2026-12-28T22:00:00Z')).isoformat(),'2026-12-28')

    def test_monday_sunday_and_both_closed_without_new_batches_skip(self):
        for now in ('2026-12-27T22:00:00Z','2027-01-02T22:00:00Z','2026-12-25T22:00:00Z'):
            self.assertIsNone(c.plan(base(),{},at(now),sessions=sessions()))

    def test_tuesday_owns_monday_not_upload_date(self):
        result=build();self.assertEqual(result['tradingState']['cycle'],'2026-12-28')
        self.assertEqual(result['public']['updatedOn'],'2026-12-29')
        self.assertEqual([h['asOf'] for h in result['public']['holdings']],['2026-12-28']*2)
        self.assertEqual(result['public']['records'][-1]['date'],'2026-12-29')
        self.assertTrue(all(m['snapshotDate'] is None for m in result['public']['trading']['latest']['markets']))

    def test_saturday_retains_friday_and_dst(self):
        for day in ('2026-12-18','2026-07-10'):
            row=cycles.session(date.fromisoformat(day),lambda d:True,lambda d:True)
            self.assertEqual(row['closes']['US'].hour,21 if day.startswith('2026-12') else 20)
        row=cycles.session(date(2026,12,24),lambda d:True,lambda d:True)
        self.assertEqual(row['closes']['US'].hour,18) # official 13:00 ET early close

    def test_one_market_closed_carries_inventory_without_new_events(self):
        for market in ('TW','US'):
            table=sessions(tw_closed=('2026-12-28',) if market=='TW' else (),us_closed=('2026-12-28',) if market=='US' else ())
            catalog,raw=uploaded();del catalog['2026-12-28'][market]
            batch=c.plan(base(),catalog,at('2026-12-28T22:00:00Z'),sessions=table)
            result=c.candidate(base(),batch,raw,parse_ocr(ocr_observations(day=430)),{},at('2026-12-28T22:00:00Z'))
            change=next(g for g in result['public']['changes'] if g['market']==market)
            self.assertEqual(change['status'],'closed');self.assertEqual(change['events'],[])
            self.assertEqual(result['holdings'][market],base()['holdings'][market])

    def test_both_closed_dated_batch_is_not_published(self):
        catalog,_=uploaded('2026-12-27','2026-12-27T21:40:00Z')
        self.assertIsNone(c.plan(base(),catalog,at('2026-12-27T22:00:00Z'),sessions=sessions()))

    def test_split_uploads_and_half_old_batches_wait_before_ocr(self):
        catalog,_=uploaded();del catalog['2026-12-28']['US']
        with self.assertRaisesRegex(c.WaitForBatch,'COMPLETE_DATED_BATCH'):
            c.plan(base(),catalog,at('2026-12-28T22:00:00Z'),sessions=sessions())

    def test_after_0600_upload_works_at_backup(self):
        r=build(stamp='2026-12-28T23:30:00Z',now='2026-12-29T00:00:00Z')
        self.assertEqual(r['tradingState']['cycle'],'2026-12-28')

    def test_still_uploading_waits(self):
        catalog,_=uploaded(stamp='2026-12-28T21:59:30Z')
        with self.assertRaisesRegex(c.WaitForBatch,'SETTLING'):
            c.plan(base(),catalog,at('2026-12-28T22:00:00Z'),sessions=sessions())

    def test_same_content_renamed_or_reuploaded_skips(self):
        active=build();catalog,_=uploaded(stamp='2026-12-28T23:40:00Z')
        for m in catalog['2026-12-28'].values():m['id']='renamed-'+m['id']
        self.assertIsNone(c.plan(active,catalog,at('2026-12-29T00:00:00Z'),sessions=sessions()))

    def test_same_cycle_revision_preserves_other_market_against_original_baseline(self):
        first=build();second=build(first,stamp='2026-12-28T23:40:00Z',now='2026-12-29T00:00:00Z',us='22')
        self.assertEqual({g['market']:g['events'][0]['quantityChange'] for g in second['public']['changes']},{'TW':'1','US':'12'})
        self.assertEqual(len(second['tradingState']['outbox']),1)
        self.assertEqual(first['public']['records'],second['public']['records'])

    def test_no_quantity_changes_does_not_queue_a_note(self):
        r=build(tw='10',us='10')
        self.assertEqual(r['tradingState']['outbox'],[])

    def test_failed_publish_keeps_old_state_until_exact_live_release(self):
        pending=build();envelope={'version':1,'active':base(),'pending':pending}
        self.assertEqual(recover(envelope,'legacy')['active']['releaseId'],'legacy')
        with self.assertRaises(Exception):commit_pending(envelope,'legacy')
        self.assertEqual(recover(envelope,pending['releaseId'])['active']['releaseId'],pending['releaseId'])

    def test_backups_reuse_validated_pending_without_ocr(self):
        pending=build();catalog,_=uploaded();batch=c.plan(base(),catalog,at('2026-12-28T22:00:00Z'),sessions=sessions())
        class Drive:
            def save_state(self,state): self.saved=state
        drive=Drive()
        with tempfile.TemporaryDirectory() as temp,patch.object(run,'inspect_batch',return_value=({},drive,{'version':1,'active':base(),'pending':pending},batch)),patch.object(run,'ocr',side_effect=AssertionError('OCR must not repeat')):
            run.stage_cloud(Path(temp)/'dist')
            self.assertEqual(drive.saved['pending']['releaseId'],pending['releaseId'])

    def test_missing_older_cycle_is_not_overtaken(self):
        catalog,_=uploaded('2026-12-29','2026-12-29T21:40:00Z')
        with self.assertRaisesRegex(c.WaitForBatch,'MISSING_EARLIER'):
            c.plan(base(),catalog,at('2026-12-29T22:00:00Z'),sessions=sessions())

    def test_delayed_batch_keeps_label_and_retirement_day_anchor(self):
        r=build(stamp='2026-12-30T21:40:00Z',now='2026-12-30T22:00:00Z')
        self.assertEqual(r['tradingState']['cycle'],'2026-12-28')
        self.assertEqual(r['public']['records'][-1]['date'],'2026-12-29')
        self.assertEqual(r['public']['records'][0],base()['public']['records'][0])

    def test_unreviewed_cycles_are_retained_until_exact_public_acknowledgement(self):
        first=build()
        second=build(first,cycle='2026-12-29',stamp='2026-12-29T21:40:00Z',now='2026-12-29T22:00:00Z',day=431,tw='12',us='22',image=b'next image')
        self.assertEqual([x['cycleDate'] for x in second['tradingState']['outbox']],['2026-12-28','2026-12-29'])
        item=first['tradingState']['outbox'][0]
        note={'cycleDate':item['cycleDate'],'sourceChangeId':item['changeId'],'rows':[{**r,'market':g['market'],'from':g['from'],'to':g['to']} for g in item['changes'] for r in g['events']]}
        self.assertEqual(len(c.acknowledge(second['tradingState']['outbox'],note)),1)
        note['rows'][0]['quantityChange']='999';self.assertEqual(len(c.acknowledge(second['tradingState']['outbox'],note)),2)

    def test_queued_events_share_public_privacy_allowlist(self):
        r=build();r['public']['trading']['pendingCycles'][0]['changes'][0]['events'][0]['privateCost']='CANARY'
        with self.assertRaises(Exception):validate_public(r['public'])

    def test_output_can_be_consumed_by_other_project_without_private_fields(self):
        r=build();validate_public(r['public'])
        raw=json.dumps(r['public'],ensure_ascii=False)
        self.assertNotIn('PRIVATE_COST_CANARY',raw);self.assertNotIn('synthetic-TW',raw)
        Path('/tmp/hamburger-joint-fixture.json').write_text(raw)

    def test_cross_year_cycle_is_previous_day(self):
        self.assertEqual(cycles.completed_day(at('2026-12-31T22:00:00Z')).isoformat(),'2026-12-31')

class AdditionalSafetyTests(unittest.TestCase):
    def test_prior_uncertain_change_is_rebuilt_once_without_new_upload(self):
        catalog, raw = uploaded(tw='1')
        now = at('2026-12-28T22:00:00Z')
        baseline = base()
        baseline['holdings']['TW']['positions'][0]['quantity'] = '600'
        batch = c.plan(baseline, catalog, now, sessions())
        first = c.candidate(baseline, batch, raw, parse_ocr(ocr_observations(430)), {}, now)
        first['tradingState'].pop('changeClassificationVersion')
        for groups in (first['public']['changes'], first['tradingState']['outbox'][0]['changes']):
            next(row for row in groups[0]['events'] if row['symbol'] == 'AAA')['kind'] = '待確認異動'

        change_id = c.event_id(batch['cycle'], first['public']['changes'])
        first['public']['trading']['latest']['changeId'] = change_id
        first['tradingState']['outbox'][0]['changeId'] = change_id

        batch = c.plan(first, catalog, now, sessions())
        updated = c.candidate(first, batch, {}, None, {}, now)
        event = next(row for row in updated['public']['changes'][0]['events'] if row['symbol'] == 'AAA')
        self.assertEqual((event['kind'], event['quantityChange']), ('減碼', '-599'))
        self.assertEqual(updated['public']['records'], first['public']['records'])
        self.assertIsNone(c.plan(updated, catalog, now, sessions()))

    def test_missing_exit_symbol_can_be_resolved_without_new_upload(self):
        catalog, raw = uploaded()
        raw['TW'] = csv_bytes('TW', [('AAA', 'Example A', '11', '100')])
        catalog['2026-12-28']['TW']['md5Checksum'] = hashlib.md5(raw['TW']).hexdigest()
        now = at('2026-12-28T22:00:00Z')
        with patch('automation.core.tw_symbol_map', return_value={}):
            active = base()
            batch = c.plan(active, catalog, now, sessions())
            first = c.candidate(active, batch, raw, parse_ocr(ocr_observations(430)), {}, now)
            self.assertIsNone(c.plan(first, catalog, now, sessions()))
        batch = c.plan(first, catalog, now, sessions())
        updated = c.candidate(first, batch, {}, None, {}, now)
        events = updated['public']['changes'][0]['events']
        self.assertEqual([e['symbol'] for e in events if e['kind'] == '清倉'], ['BBB'])
        self.assertIsNone(c.plan(updated, catalog, now, sessions()))

    def test_retry_requires_one_common_reading(self):
        readings = {'amount': {'$41963': .9, '$41563': .8}, 'chart_amount': {'$41563': .9}}
        self.assertEqual(run.corroborate_amounts(readings), '$41563')
        for values in ({'$41963': .9, '$41563': .9}, {'$41562': .9}):
            with self.assertRaises(run.InvalidInput):
                run.corroborate_amounts({**readings, 'chart_amount': values})

    def test_revision_requires_newer_screenshot_and_preserves_history(self):
        first = build()
        original = copy.deepcopy(first['public']['records'])
        observed = parse_ocr(ocr_observations(430, 41563, '83.1'))
        now = at('2026-12-29T22:00:00Z')
        for stamp in ('2026-12-28T21:40:00Z', '2026-12-28T21:39:00Z', '2026-12-29T21:40:00Z'):
            files, raw = uploaded('2026-12-29', stamp, image=b'revised')
            batch = c.plan(first, files, now, sessions())
            if at(stamp) <= at(first['sources']['screenshot']['modifiedTime']):
                with self.assertRaisesRegex(c.WaitForBatch, 'WAIT_NEWER'):
                    c.candidate(first, batch, raw, observed, {}, now)
                continue
            revised = c.candidate(first, batch, raw, observed, {}, now)
            self.assertEqual(revised['public']['records'], original[:-1] + [{**original[-1], 'amount': 41563}])
            self.assertEqual(first['public']['records'], original)

    def test_preflight_does_not_log_exception_content(self):
        import io
        with patch('sys.argv', ['run', 'preflight']), patch('sys.stderr', new_callable=io.StringIO) as log, \
                patch.object(run, 'cloud_client', side_effect=TimeoutError('private-data')):
            self.assertEqual(run.main(), 1)
            self.assertIn('TimeoutError', log.getvalue())
            self.assertIn('inspect_batch', log.getvalue())
            self.assertNotIn('private-data', log.getvalue())

    def setUp(self):
        self.symbols=patch('automation.core.tw_symbol_map',return_value={'Example A':'AAA','Example B':'BBB'});self.symbols.start()
    def tearDown(self): self.symbols.stop()

    def test_publication_failure_keeps_original_checkpoints_byte_for_byte(self):
        original=base();before=json.dumps(original,sort_keys=True)
        catalog,raw=uploaded();raw['US']=b'corrupted'
        batch=c.plan(original,catalog,at('2026-12-28T22:00:00Z'),sessions=sessions())
        with self.assertRaises(Exception): c.candidate(original,batch,raw,parse_ocr(ocr_observations(day=430)),{},at('2026-12-28T22:00:00Z'))
        self.assertEqual(json.dumps(original,sort_keys=True),before)

    def test_unchanged_backup_performs_no_ocr_build_or_private_write(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(run,'inspect_batch',return_value=({},object(),{},None)),patch.object(run,'ocr',side_effect=AssertionError('no OCR')):
            output=Path(temp)/'dist';run.stage_cloud(output);self.assertFalse(output.exists())

    def test_intraday_split_uploads_and_eighth_cycle(self):
        active=base()
        for i,day in enumerate(('12-28','12-29','12-30','12-31','01-01','01-04','01-05','01-06')):
            cycle=('2026-' if day.startswith('12') else '2027-')+day
            catalog,raw=uploaded(cycle,cycle+'T15:20:00Z',str(11+i),str(21+i),str(i).encode())
            catalog[cycle]['TW']['modifiedTime']=cycle+'T03:00:00Z'
            catalog[cycle]['screenshot']['modifiedTime']=cycle+'T15:50:00Z'
            now=at(cycle+'T22:00:00Z')
            batch=c.plan(active,catalog,now,sessions=sessions())
            offset=(date.fromisoformat(cycle)-date(2026,12,25)).days
            active=c.candidate(active,batch,raw,parse_ocr(ocr_observations(day=426+offset)),{},now)
        queue=active['public']['trading']['pendingCycles']
        self.assertEqual(len(queue),8)
        self.assertEqual(queue[0]['cycleDate'],'2026-12-28')

    def test_closed_calendar_does_not_drop_a_delayed_unprocessed_cycle(self):
        old=base()
        for m in old['holdings'].values():m['asOf']='2026-12-23'
        old['public']['records']=[{'day':424,'date':'2026-12-23','amount':41434}]
        catalog,raw=uploaded('2026-12-24','2026-12-26T21:40:00Z')
        table=sessions(tw_closed=('2026-12-25',),us_closed=('2026-12-25',))
        batch=c.plan(old,catalog,at('2026-12-26T22:00:00Z'),sessions=table)
        self.assertEqual(batch['cycle'],'2026-12-24')

    def test_older_incomplete_batch_is_not_skipped_for_newer_complete_batch(self):
        first,_=uploaded();del first['2026-12-28']['US']
        second,_=uploaded('2026-12-29','2026-12-29T21:40:00Z')
        with self.assertRaisesRegex(c.WaitForBatch,'COMPLETE_DATED_BATCH'):
            c.plan(base(),{**first,**second},at('2026-12-29T22:00:00Z'),sessions=sessions())

    def test_source_changes_during_read_are_rejected_before_ocr(self):
        catalog,raw=uploaded();batch=c.plan(base(),catalog,at('2026-12-28T22:00:00Z'),sessions=sessions())
        class Drive:
            writes=0
            def download(self,file_id,**kwargs):return raw[file_id.split('-')[-1]]
            def list_batches(self,*args):
                changed=copy.deepcopy(catalog);changed['2026-12-28']['US']['version']='2';return changed
            def save_state(self,state):self.writes+=1
        drive=Drive()
        with tempfile.TemporaryDirectory() as temp,patch.object(run,'inspect_batch',return_value=({'drive_folder_id':'synthetic','selectors':{}},drive,{'version':1,'active':base(),'pending':None},batch)),patch.object(run,'ocr',side_effect=AssertionError('must not OCR mixed batch')):
            output=Path(temp)/'dist';run.stage_cloud(output);self.assertFalse(output.exists());self.assertEqual(drive.writes,0)

    def test_dated_catalog_requires_identical_explicit_cycle_prefix(self):
        from automation.drive import Drive
        drive=object.__new__(Drive)
        config=json.loads((Path(__file__).parents[1]/'automation/config.example.json').read_text())
        catalog,_=uploaded();items=list(catalog['2026-12-28'].values())
        for m, item in zip(('TW','US','screenshot'),items):
            item['name']='2026-12-28_'+{'TW':'台股庫存.csv','US':'美股庫存.csv','screenshot':'離職倒數.png'}[m]
        items.append({**items[0],'id':'ignored-undated','name':'台股庫存.csv'})
        drive._list=lambda **kwargs:items
        result=drive.list_batches('synthetic',config['selectors'])
        self.assertEqual(set(result),{'2026-12-28'});self.assertEqual(set(result['2026-12-28']),{'TW','US','screenshot'})

    def test_ambiguous_duplicate_dated_files_are_rejected(self):
        from automation.drive import Drive
        drive=object.__new__(Drive)
        config=json.loads((Path(__file__).parents[1]/'automation/config.example.json').read_text())
        item={'id':'one','name':'2026-12-28_台股庫存.csv','modifiedTime':'2026-12-28T21:40:00Z','size':'10'}
        drive._list=lambda **kwargs:[item,{**item,'id':'two'}]
        with self.assertRaisesRegex(Exception,'AMBIGUOUS_DATED_BATCH'):drive.list_batches('synthetic',config['selectors'])

    def test_official_calendar_archive_handles_rolled_off_2026(self):
        from automation import market_calendar as m
        m.nyse_calendar.cache_clear()
        with patch.object(m,'read_url',return_value=b'<table><tr><th>Holiday</th><th>2027</th></tr></table>'):
            self.assertIn(date(2026,12,25),m.nyse_calendar(2026))
        m.nyse_calendar.cache_clear()

    def test_pending_retry_survives_deleted_originals(self):
        pending=build();envelope={'version':1,'active':base(),'pending':pending}
        class Drive:
            def load_state(self):return copy.deepcopy(envelope)
            def list_batches(self,*args):return {}
            def save_state(self,state):raise AssertionError('no premature checkpoint write')
        with patch.object(run,'cloud_client',return_value=({'public_site_url':'https://example.github.io/site','drive_folder_id':'synthetic','selectors':{}},Drive())),patch.object(run,'get_live_release',return_value='legacy'):
            _,_,_,batch=run.inspect_batch(at('2026-12-28T22:00:00Z'))
            self.assertEqual(batch['cycle'],'2026-12-28')
            self.assertTrue(all(pending['sources'][m]['md5']==meta['md5Checksum'] for m,meta in batch['catalog'].items()))

    def test_bounded_receipts_ack_multiple_notes_between_source_updates(self):
        first=build();second=build(first,cycle='2026-12-29',stamp='2026-12-29T21:40:00Z',now='2026-12-29T22:00:00Z',day=431,tw='12',us='22',image=b'next image')
        queue=second['tradingState']['outbox'];latest=queue[-1]
        note={'cycleDate':latest['cycleDate'],'sourceChangeId':latest['changeId'],
              'rows':[{**r,'market':g['market'],'from':g['from'],'to':g['to']} for g in latest['changes'] for r in g['events']],
              'acknowledgedCycles':[{'cycleDate':i['cycleDate'],'changeId':i['changeId']} for i in queue]}
        self.assertEqual(c.acknowledge(queue,note),[])
        note['rows'][0]['quantityChange']='999'
        self.assertEqual(len(c.acknowledge(queue,note)),2)
