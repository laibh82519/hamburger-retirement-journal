import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { TARGET, validateRows, mergeRows, parseJSON, parseCSV } from '../data.mjs';

// Synthetic fixtures are confined to tests and never written into website data.
const checkpoint = [{ day: 424, date: null, amount: 41434 }];
test('published data contains only the confirmed checkpoint, without an invented date', async () => {
  const data = parseJSON(await readFile(new URL('../data/records.json', import.meta.url), 'utf8'));
  assert.deepEqual(data, checkpoint);
  assert.equal((data[0].amount / TARGET * 100).toFixed(1), '82.9');
});
test('CSV handles BOM, CRLF, quoted values, arbitrary header order and missing dates', () => {
  assert.deepEqual(parseCSV('\uFEFFamount,day,date\r\n"41434",424,\r\n'), checkpoint);
});
test('empty templates and malformed CSV cannot become zero-valued records', () => {
  assert.throws(() => parseCSV('day,date,amount\n'), /沒有紀錄/);
  assert.throws(() => parseCSV('day,date,amount\n425,,\n'), /報酬金額/);
  assert.throws(() => parseCSV('day,date,amount\n425,,1,2'), /欄位數量/);
  assert.throws(() => parseCSV('day,date,amount\n425,,"1'), /引號/);
});
test('sensitive or unknown fields are refused in both formats', () => {
  assert.throws(() => parseJSON('[{"day":424,"amount":41434,"principal":100}]'), /僅接受/);
  assert.throws(() => parseCSV('day,date,amount,account\n424,,41434,private'), /標頭/);
  assert.throws(() => parseJSON('{"records":[],"account":"private"}'), /僅接受/);
});
test('invalid dates, booleans, decimals and duplicate days are rejected', () => {
  assert.throws(() => validateRows([{ day: 1, date: '2025-02-29', amount: 1 }]), /日期/);
  assert.throws(() => validateRows([{ day: 1, date: true, amount: 1 }]), /日期/);
  assert.throws(() => validateRows([{ day: true, amount: 1 }]), /天數/);
  assert.throws(() => validateRows([{ day: 1, amount: null }]), /金額/);
  assert.throws(() => validateRows([{ day: 1, amount: .5 }]), /整數/);
  assert.throws(() => validateRows([{ day: 1, amount: 1 }, { day: 1, amount: 1 }]), /重複/);
});
test('checkpoint cannot be overwritten and repeated imports are idempotent', () => {
  assert.throws(() => mergeRows(checkpoint, [{ day: 424, date: null, amount: 0 }]), /衝突/);
  assert.deepEqual(mergeRows(checkpoint, checkpoint), { records: checkpoint, added: 0, dated: 0 });
});
test('import preserves declines, gaps, losses and amounts above 100%', () => {
  const fixtures = validateRows([{ day: 430, amount: 52000 }, { day: 425, amount: 40000 }, { day: 426, amount: -100 }]);
  const merged = mergeRows(checkpoint, fixtures);
  assert.deepEqual(merged.records.map((r) => [r.day, r.amount]), [[424,41434],[425,40000],[426,-100],[430,52000]]);
  assert.equal(merged.added, 3);
  assert.equal(merged.records.at(-1).amount / TARGET * 100, 104);
  assert.deepEqual(checkpoint, [{ day: 424, date: null, amount: 41434 }]);
});
test('an unknown date can be supplemented, but conflicting dates are refused', () => {
  const dated = mergeRows(checkpoint, [{ day: 424, date: '2026-12-23', amount: 41434 }]);
  assert.equal(dated.dated, 1);
  assert.equal(checkpoint[0].date, null);
  assert.throws(() => mergeRows(dated.records, [{ day: 424, date: '2026-12-24', amount: 41434 }]), /衝突/);
});
test('duplicate or reversed dates cannot silently corrupt chronology', () => {
  const dated = [{ day: 424, date: '2026-12-23', amount: 41434 }];
  for (const date of ['2026-12-22', '2026-12-23']) {
    assert.throws(() => mergeRows(dated, [{ day: 425, date, amount: 1 }]), /日期/);
  }
});
test('JSON export shape round-trips losslessly and rejects changed target/version', () => {
  const data = { version: 1, target: TARGET, records: checkpoint };
  assert.deepEqual(parseJSON(JSON.stringify(data)), checkpoint);
  assert.throws(() => parseJSON(JSON.stringify({ ...data, target: 100 })), /target/);
  assert.throws(() => parseJSON(JSON.stringify({ ...data, version: 2 })), /版本/);
});

const { formatHoldingDecimal } = await import('../data.mjs');
test('holding numbers preserve fractional shares and broker decimal precision', () => {
  assert.equal(formatHoldingDecimal('0.00000012'), '0.00000012');
  assert.equal(formatHoldingDecimal('123456789012.345678'), '123,456,789,012.345678');
  assert.equal(formatHoldingDecimal('-1234.50', true), '−1,234.50');
  assert.equal(formatHoldingDecimal('6.78', true), '+6.78');
});
test('unknown holding values stay unknown and zero is not a loss', () => {
  assert.equal(formatHoldingDecimal(null), '—');
  assert.equal(formatHoldingDecimal(undefined), '—');
  assert.equal(formatHoldingDecimal('-0.00', true), '0.00');
});

const { getDailyNote } = await import('../quotes.mjs');
test('daily investment reflection follows Taipei midnight and stays the same within a date', () => {
  const before = getDailyNote(new Date('2026-12-25T15:59:59Z'));
  const after = getDailyNote(new Date('2026-12-25T16:00:00Z'));
  assert.equal(before.date, '2026-12-25');
  assert.equal(after.date, '2026-12-26');
  assert.notEqual(before.title, after.title);
  assert.deepEqual(after, getDailyNote(new Date('2026-12-26T15:59:59Z')));
});
test('daily reflections survive the year boundary and provide nonempty original text', () => {
  const seen = new Set();
  for (let day = 0; day < 60; day++) {
    const note = getDailyNote(new Date(Date.UTC(2026, 11, 20 + day, 8)));
    assert.ok(note.title.length > 8 && note.body.length > 8);
    seen.add(note.title);
  }
  assert.equal(seen.size, 60);
  assert.equal(getDailyNote(new Date('2026-12-31T16:00:00Z')).date, '2027-01-01');
});
