// Shared import validation for the browser and offline checks.
export const TARGET = 50000;

function validateRows(rows) {
  if (!Array.isArray(rows) || !rows.length) throw new Error('檔案中沒有紀錄。請填入真實數據後再匯入。');
  if (rows.length > 10000) throw new Error('每次最多匯入 10,000 筆紀錄。');
  const seen = new Set();
  return rows.map((row, index) => {
    const prefix = `第 ${index + 1} 筆：`;
    if (!row || typeof row !== 'object' || Array.isArray(row)) throw new Error(prefix + '格式應為 day、date、amount。');
    if (Object.keys(row).some((key) => !['day', 'date', 'amount'].includes(key))) throw new Error(prefix + '僅接受 day、date、amount 欄位，請移除其他資訊。');
    if (!['number', 'string'].includes(typeof row.day) || String(row.day).trim() === '') throw new Error(prefix + '請填寫投資天數。');
    if (!['number', 'string'].includes(typeof row.amount) || String(row.amount).trim() === '') throw new Error(prefix + '請填寫報酬金額。');
    const day = Number(row.day), amount = Number(row.amount);
    if (!Number.isSafeInteger(day) || day < 1 || day > 1000000) throw new Error(prefix + '投資天數必須是 1–1,000,000 的整數。');
    if (!Number.isSafeInteger(amount) || Math.abs(amount) > 1000000000) throw new Error(prefix + '金額必須是整數，且絕對值不超過 10 億。');
    if (seen.has(day)) throw new Error(prefix + `第 ${day} 天重複，請先確認原始紀錄。`);
    seen.add(day);
    const date = row.date === null || row.date === undefined || row.date === '' ? null : row.date;
    if (date !== null && (typeof date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(date) || !Number.isFinite(Date.parse(date)) || new Date(date).toISOString().slice(0, 10) !== date)) throw new Error(prefix + '日期必須是有效的 YYYY-MM-DD，或留白。');
    return { day, date, amount };
  }).sort((a, b) => a.day - b.day);
}

function mergeRows(existing, incoming) {
  const merged = new Map(existing.map((row) => [row.day, { ...row }]));
  let added = 0, dated = 0;
  incoming.forEach((row) => {
    const previous = merged.get(row.day);
    if (previous) {
      if (previous.amount !== row.amount || (previous.date && row.date && previous.date !== row.date)) throw new Error(`第 ${row.day} 天與既有紀錄衝突。為保留歷史，本機匯入不會覆蓋既有數據。`);
      if (!previous.date && row.date) { previous.date = row.date; dated++; }
    } else { merged.set(row.day, { ...row }); added++; }
  });
  const result = [...merged.values()].sort((a, b) => a.day - b.day);
  let lastDated = null;
  result.forEach((row) => {
    if (row.date) {
      if (lastDated && row.date <= lastDated.date) throw new Error(`第 ${row.day} 天的日期與其他紀錄重複或順序相反，請確認。`);
      lastDated = row;
    }
  });
  return { records: result, added, dated };
}

function parseJSON(value) {
  const parsed = JSON.parse(value);
  if (Array.isArray(parsed)) return validateRows(parsed);
  if (!parsed || typeof parsed !== 'object' || Object.keys(parsed).some((k) => !['version', 'target', 'records'].includes(k))) throw new Error('JSON 僅接受紀錄陣列，或包含 version、target、records 的物件。');
  if (parsed.target !== undefined && parsed.target !== TARGET) throw new Error('此網站每月目標為 50,000 元，檔案中的 target 不符。');
  if (parsed.version !== undefined && parsed.version !== 1) throw new Error('不支援此資料版本，請使用 version: 1。');
  return validateRows(parsed.records);
}

function parseCSV(text) {
  // Three public scalar fields only: quoted fields are supported; embedded lines are rejected.
  const lines = text.replace(/^\uFEFF/, '').split(/\r?\n/).filter((line) => line.trim());
  const split = (line) => {
    const cells = []; let cell = '', quoted = false;
    for (let i = 0; i < line.length; i++) {
      const char = line[i];
      if (char === '"') {
        if (quoted && line[i + 1] === '"') { cell += '"'; i++; } else quoted = !quoted;
      } else if (char === ',' && !quoted) { cells.push(cell.trim()); cell = ''; } else cell += char;
    }
    if (quoted) throw new Error('CSV 引號未成對，或包含不支援的跨行欄位。');
    cells.push(cell.trim()); return cells;
  };
  if (!lines.length) throw new Error('CSV 檔案是空的。');
  const keys = split(lines[0]);
  if (keys.length !== 3 || new Set(keys).size !== 3 || !['day', 'date', 'amount'].every((key) => keys.includes(key))) throw new Error('CSV 標頭需包含 day,date,amount 三個欄位。');
  return validateRows(lines.slice(1).map((line, index) => {
    const cells = split(line);
    if (cells.length !== 3) throw new Error(`CSV 第 ${index + 2} 行的欄位數量不正確。`);
    return Object.fromEntries(keys.map((key, i) => [key, cells[i]]));
  }));
}


export { validateRows, mergeRows, parseJSON, parseCSV };

// Format broker decimal strings without converting fractional shares to binary floats.
export function formatHoldingDecimal(value, signed = false) {
  if (typeof value !== 'string' || !/^[+-]?\d+(?:\.\d+)?$/.test(value)) return '—';
  const negative = value.startsWith('-');
  const unsigned = value.replace(/^[+-]/, '');
  const [whole, fraction] = unsigned.split('.');
  const nonzero = /[1-9]/.test(unsigned);
  const sign = negative && nonzero ? '−' : signed && nonzero ? '+' : '';
  return sign + whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',') + (fraction ? '.' + fraction : '');
}
