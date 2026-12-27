import test from 'node:test';
import assert from 'node:assert/strict';
import {buildQuality, qualityReport} from '../worker/quality.mjs';
import {comparisonSchema, COMPARISON_PROTOCOL, NIGHTLY_COMPARISON_PROTOCOL} from '../worker/comparison.mjs';
import {memoryD1} from './helpers/d1.mjs';
import worker from '../worker/index.mjs';

const MODEL = 'poisson-1.0.0';
const NOW = Date.parse('2026-12-25T00:00:00Z');
const HOUR = 3600000, DAY = 24 * HOUR;
const iso = n => new Date(n).toISOString();
const win = [.6, .25, .15], miss = [.2, .3, .5], tie = [.4, .4, .2];

function row(id, kickoff = NOW - DAY, probabilities = win, extra = {}) {
  return {
    fixture_id: id, prediction_id: 'fd:' + id + ':' + MODEL, model_version: MODEL,
    provider: 'football-data.org', trust: 'server-recorded', market: '1X2_REGULATION',
    league: 'PL', home_id: 61, away_id: 66, home_name: 'Chelsea', away_name: 'United',
    kickoff_at: iso(kickoff), saved_at: iso(kickoff - DAY), probabilities, base_probabilities: [5, 3, 2],
    latest: {status: 'settled', result: {home: 2, away: 0}, kickoffAt: iso(kickoff),
      checkedAt: iso(kickoff + 4 * HOUR), providerStatus: 'FINISHED'}, ...extra
  };
}

function expected(numerator, denominator, ties = 0) {
  return {numerator, denominator, ties, verified: denominator + ties,
    accuracy: denominator ? numerator / denominator : null};
}

const standard = () => [
  row(1), row(2, NOW - 2 * DAY, miss, {base_probabilities: null, league: 'BL1'}),
  row(3, NOW - 3 * DAY, tie), row(4, NOW - 5 * DAY, win, {latest: {status: 'pending'}}),
  row(5, Date.parse('2026-11-20T00:00:00Z'))
];

test('public 30-day and lifetime v1 rates include missing baselines, paired reports stay paired', () => {
  const rows = standard(), original = structuredClone(rows);
  const q = buildQuality(rows, [], NOW);
  assert.deepEqual(q.publicAccuracy.last30Days, expected(1, 2, 1));
  assert.deepEqual(q.publicAccuracy.lifetime, expected(2, 3, 1));
  assert.equal(q.publicAccuracy.modelVersion, MODEL);
  assert.equal(q.publicAccuracy.from30Days, '2026-11-25T00:00:00.000Z');
  assert.equal(q.publicAccuracy.asOf, q.generatedAt);
  for (const [days, hits] of [[30, 1], [0, 2]]) {
    const group = q.windows.groups.all[days];
    assert.equal(group.models.v1.topEligible, hits);
    assert.equal(group.models.v1.correct, hits);
    assert.equal(group.models.v1.ties, 1);
    assert.equal(group.paired, hits + 1);
    assert.equal(group.models.base.n, group.paired);
  }
  assert.deepEqual(rows, original);
});

test('no percentage for empty or all-tied periods, and ties stay in probability losses', () => {
  for (const records of [[], [row(1, NOW - DAY, tie), row(2, NOW - DAY, [.5, 0, .5 - 5e-13])]]) {
    const q = buildQuality(records, [], NOW);
    assert.deepEqual(q.publicAccuracy.last30Days, expected(0, 0, records.length));
    assert.deepEqual(q.publicAccuracy.lifetime, expected(0, 0, records.length));
    assert.equal(q.cohorts.v1.metrics.n, records.length);
    if (records.length) assert.ok(q.cohorts.v1.metrics.brier > 0 && q.cohorts.v1.metrics.logLoss > 0);
  }
  assert.deepEqual(buildQuality([row(1, NOW - DAY, miss)], [], NOW).publicAccuracy.lifetime, expected(0, 1));
});

test('UTC kickoff bounds are inclusive, results must already be known and saved in advance', () => {
  const first = NOW - 30 * DAY, last = NOW - 4 * HOUR;
  const rows = [row(1, first, miss, {saved_at: iso(first - 300000)}), row(2, first - 1),
    row(3, last), row(4, last + 1), row(5, NOW + HOUR),
    row(6, first, win, {saved_at: iso(first - 299999)}),
    row(7, first, win, {saved_at: iso(NOW + DAY)}),
    row(8, first, win, {kickoff_at: '2026-11-25T03:00:00+03:00'})];
  const q = buildQuality(rows, [], NOW);
  assert.deepEqual(q.publicAccuracy.last30Days, expected(2, 3));
  assert.deepEqual(q.publicAccuracy.lifetime, expected(3, 4));
});

test('pending, review, excluded, moved, untrusted and other versions cannot increase public counts', () => {
  const changes = [{latest: null}, {latest: {status: 'pending'}}, {latest: {status: 'live'}},
    {latest: {status: 'review_required'}}, {latest: {status: 'postponed'}},
    {latest: {...row(1).latest, kickoffAt: iso(NOW - 2 * DAY)}},
    {latest: {...row(1).latest, providerStatus: 'CANCELLED'}},
    {latest: {...row(1).latest, result: {home: 1, away: -1}}},
    {latest: {...row(1).latest, checkedAt: iso(NOW + 1)}},
    {model_version: 'poisson-1.0.1'}, {prediction_id: 'wrong'}, {trust: 'browser-unverified'},
    {home_id: 66}, {market: 'EXTRA_TIME'}, {probabilities: [1, 1, 0]}];
  const records = changes.map((extra, i) => row(i + 1, NOW - DAY, win, extra));
  records.push(row(100, NOW - DAY, miss, {base_probabilities: [0, 0, 0]}));
  const q = buildQuality(records, [], NOW);
  assert.deepEqual(q.publicAccuracy.lifetime, expected(0, 1));
  assert.equal(q.windows.groups.all[0].paired, 0);
});

test('the response can omit 205 old losing forecasts without truncating either rate', () => {
  const records = Array.from({length: 405}, (_, i) => i < 200 ? row(i + 1) :
    row(i + 1, NOW - 22 * DAY, miss, {base_probabilities: null}));
  const q = buildQuality(records, [], NOW);
  assert.equal(q.fixtures.length, 200);
  assert.ok(q.fixtures.every(f => f.v1.metrics.correct));
  assert.deepEqual(q.publicAccuracy.last30Days, expected(200, 405));
  assert.deepEqual(q.publicAccuracy.lifetime, expected(200, 405));
});

function database() {
  const db = memoryD1();
  db.sqlite.exec(`CREATE TABLE predictions(id TEXT PRIMARY KEY,fixture_id INTEGER,model_version TEXT,kickoff_at TEXT,saved_at TEXT,snapshot TEXT);
    CREATE TABLE observations(seq INTEGER PRIMARY KEY,prediction_id TEXT,payload TEXT);
    CREATE TABLE automation_predictions(fixture_id INTEGER PRIMARY KEY,model_version TEXT,kickoff_at TEXT,saved_at TEXT,probabilities TEXT,metadata TEXT);
    CREATE TABLE automation_results(seq INTEGER PRIMARY KEY,fixture_id INTEGER,payload TEXT);`);
  for (const protocol of [COMPARISON_PROTOCOL, NIGHTLY_COMPARISON_PROTOCOL])
    for (const sql of comparisonSchema(protocol)) db.sqlite.exec(sql);
  return db;
}

function archive(db, r, overrides = {}) {
  const snapshot = {schemaVersion: 1, provider: r.provider, market: r.market, trust: r.trust,
    fixtureId: r.fixture_id, predictionId: r.prediction_id, kickoffAt: r.kickoff_at,
    homeId: r.home_id, awayId: r.away_id, league: r.league,
    modelVersion: r.model_version, probabilities: r.probabilities,
    stats: {baseCounts: r.base_probabilities}, ...overrides};
  db.sqlite.prepare('INSERT INTO predictions VALUES (?,?,?,?,?,?)').run(r.prediction_id, r.fixture_id,
    r.model_version, r.kickoff_at, r.saved_at, JSON.stringify(snapshot));
  db.sqlite.prepare('INSERT INTO observations(prediction_id,payload) VALUES (?,?)').run(r.prediction_id, JSON.stringify(r.latest));
}

function joint(db, r, table = 'comparison', extra = {}) {
  const protocol = table === 'nightly' ? NIGHTLY_COMPARISON_PROTOCOL : COMPARISON_PROTOCOL;
  // Deliberately omit base and other models. This v1 can never enter a paired score.
  const payload = {schemaVersion: 1, protocol, market: r.market, league: 'PL', fixtureId: r.fixture_id,
    savedAt: r.saved_at, kickoff: r.kickoff_at, homeId: r.home_id, awayId: r.away_id,
    models: {v1: {modelVersion: r.model_version, probabilities: r.probabilities}}, ...extra};
  const latest = {status: r.latest.status, provider: r.provider, providerStatus: r.latest.providerStatus,
    kickoff: r.latest.kickoffAt, checkedAt: r.latest.checkedAt, score: r.latest.result};
  db.sqlite.prepare(`INSERT INTO ${table}_predictions VALUES (?,?,?,?,?)`).run(r.fixture_id, r.kickoff_at,
    r.saved_at, protocol, JSON.stringify(payload));
  db.sqlite.prepare(`INSERT INTO ${table}_results(fixture_id,checked_at,payload) VALUES (?,?,?)`).run(
    r.fixture_id, latest.checkedAt, JSON.stringify(latest));
}

test('all three full ledgers contribute once per fixture before pairing or response limits', async t => {
  const db = database(); t.after(() => db.close());
  for (const r of standard()) archive(db, r);
  for (let i = 1; i <= 210; i++) {
    joint(db, row(i + 50, NOW - 6 * DAY, miss, {saved_at: iso(NOW - 8 * DAY)}));
    joint(db, row(i + 50, NOW - 6 * DAY, win), 'nightly');
  }
  joint(db, row(1, NOW - DAY, miss, {saved_at: iso(NOW - 4 * DAY)}), 'nightly');
  // A standalone entry beyond the first 100 rows of the nightly report.
  joint(db, row(400, NOW - 10 * DAY), 'nightly');
  const before = db.sqlite.prepare('SELECT total_changes() AS n').get().n;
  const q = await qualityReport(db, NOW);
  assert.equal(q.prospective.totals.settled, 0);
  assert.equal(q.prospective.fixtures.length, 100);
  assert.equal(q.nightly.fixtures.length, 100);
  assert.deepEqual(q.publicAccuracy.last30Days, expected(1, 213, 1));
  assert.deepEqual(q.publicAccuracy.lifetime, expected(2, 214, 1));
  assert.equal(db.sqlite.prepare('SELECT total_changes() AS n').get().n, before);
});

test('conflicting identities, scores or simultaneous forecasts cannot select a flattering copy', async t => {
  const db = database(); t.after(() => db.close());
  for (const id of [1, 2, 3, 4]) archive(db, row(id));
  joint(db, row(1, NOW - DAY, win, {home_id: 98}));
  joint(db, row(2, NOW - DAY, win, {latest: {...row(2).latest, result: {home: 0, away: 1}}}));
  joint(db, row(3, NOW - DAY, miss));
  joint(db, row(4));
  const q = await qualityReport(db, NOW);
  assert.deepEqual(q.publicAccuracy.lifetime, expected(1, 1));
  assert.equal(q.publicAccuracy.conflictingFixtures, 3);
});

test('version and provenance checks apply before deduplication and a later correction cannot leak', async t => {
  const db = database(); t.after(() => db.close());
  archive(db, row(1, NOW - DAY, miss));
  archive(db, row(2), {modelVersion: 'v1-other'});
  archive(db, row(3), {fixtureId: 9});
  db.sqlite.prepare('INSERT INTO observations(prediction_id,payload) VALUES (?,?)').run(row(1).prediction_id,
    JSON.stringify({...row(1).latest, checkedAt: iso(NOW + HOUR), result: {home: 0, away: 1}}));
  joint(db, row(5, NOW - DAY, win, {model_version: 'other'}));
  joint(db, row(6), 'comparison', {market: 'EXTRA_TIME'});
  joint(db, row(7), 'comparison', {fixtureId: 99});
  joint(db, row(8, NOW - DAY, win, {saved_at: iso(NOW - 12 * HOUR)}));
  joint(db, row(9, NOW - DAY, win, {latest: {...row(9).latest, providerStatus: 'CANCELLED'}}));
  joint(db, row(10), 'comparison', {savedAt: iso(NOW - 3 * DAY)});
  assert.deepEqual((await qualityReport(db, NOW)).publicAccuracy.lifetime, expected(0, 1));
  assert.deepEqual((await qualityReport(db, NOW + HOUR)).publicAccuracy.lifetime, expected(1, 1));
});

test('public GET /v1/quality returns accurate full counts without writes or raw inputs', async t => {
  const db = database(); t.after(() => db.close());
  const anchor = Date.now() - DAY;
  for (let i = 0; i < 206; i++) archive(db, row(i + 1, anchor, i < 200 ? win : miss,
    {base_probabilities: i < 200 ? [4, 3, 3] : null}), {inputs: ['private sentinel']});
  const before = db.sqlite.prepare('SELECT total_changes() AS n').get().n;
  const origin = 'https://foxsysofficial1909.github.io';
  const response = await worker.fetch(new Request('https://worker.test/v1/quality', {headers: {Origin: origin}}),
    {FOOTPREDICT_DB: db, ALLOWED_ORIGIN: origin});
  assert.equal(response.status, 200);
  const q = await response.json();
  assert.equal(q.fixtures.length, 200);
  assert.equal(q.windows.groups.all[30].paired, 200);
  assert.deepEqual(q.publicAccuracy.last30Days, expected(200, 206));
  assert.deepEqual(q.publicAccuracy.lifetime, expected(200, 206));
  assert.equal(db.sqlite.prepare('SELECT total_changes() AS n').get().n, before);
  assert.ok(!JSON.stringify(q).includes('private sentinel'));
});

test('client accepts only consistent server counters for this model and exact UTC periods', async () => {
  const {publicAccuracyView} = await import('../quality-data-v2.js');
  const packet = buildQuality(standard(), [], NOW);
  const before = structuredClone(packet);
  assert.deepEqual(publicAccuracyView(packet), packet.publicAccuracy);
  assert.deepEqual(packet, before);
  for (const change of [
    q => {delete q.publicAccuracy;}, q => q.publicAccuracy.schemaVersion++,
    q => q.cohorts.v1.modelVersion = 'poisson-other', q => q.publicAccuracy.modelVersion = 'other',
    q => q.publicAccuracy.asOf = iso(NOW - 1), q => q.publicAccuracy.from30Days = iso(NOW - 7 * DAY),
    q => q.publicAccuracy.last30Days.verified++, q => q.publicAccuracy.lifetime.ties = -1,
    q => q.publicAccuracy.last30Days.accuracy = 1, q => q.publicAccuracy.last30Days.numerator = '1',
    q => q.publicAccuracy.last30Days = expected(3, 3), q => q.publicAccuracy.last30Days = expected(0, 2),
    q => q.publicAccuracy.lifetime = {...expected(0, 0), accuracy: 0},
    q => q.publicAccuracy.conflictingFixtures = 1.1, q => q.publicAccuracy.lifetime = null
  ]) {
    const corrupted = structuredClone(packet);
    change(corrupted);
    assert.equal(publicAccuracyView(corrupted), null, String(change));
  }
  assert.equal(publicAccuracyView(null), null);
  const zero = buildQuality([], [], NOW);
  assert.deepEqual(publicAccuracyView(zero), zero.publicAccuracy);
  const allTies = buildQuality([row(1, NOW - DAY, tie)], [], NOW);
  assert.deepEqual(publicAccuracyView(allTies), allTies.publicAccuracy);
});

test('client renders neither capped fixtures nor unlabelled or unrelated comparison values as public hits', async () => {
  const {publicAccuracyView} = await import('../quality-data-v2.js');
  const q = buildQuality(standard(), [], NOW);
  q.fixtures = [];
  q.nightly = {models: {v1: {accuracy: 1}}};
  q.cohorts.v1.metrics.accuracy = 0;
  q.windows.groups.all[30].models.v1.accuracy = .9;
  assert.deepEqual(publicAccuracyView(q).last30Days, expected(1, 2, 1));
  delete q.publicAccuracy;
  assert.equal(publicAccuracyView(q), null);
});
