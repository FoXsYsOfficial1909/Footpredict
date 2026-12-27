// Test-only local Worker responses. No outbound requests or provider credentials.
import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';
import {buildQuality} from '../../worker/quality.mjs';
import {publicAccuracy} from '../../worker/quality-windows.mjs';
import {scoreQuality} from '../../worker/metrics.mjs';
import worker from '../../worker/index.mjs';

const V1 = 'poisson-1.0.0', DAY = 86400000;
const now = Date.parse('2026-12-25T00:00:00Z');
function example(id, days, mode, base = true) {
  const time = now - days * DAY, kickoff = new Date(time).toISOString();
  return {fixture_id: id, prediction_id: 'fd:' + id + ':' + V1, model_version: V1, league: 'PL',
    kickoff_at: kickoff, saved_at: new Date(time - DAY).toISOString(), home_id: 11, away_id: 12,
    provider: 'football-data.org', trust: 'server-recorded', market: '1X2_REGULATION',
    home_name: 'Home', away_name: 'Away', base_probabilities: base ? [5, 3, 2] : null,
    probabilities: mode === 'tie' ? [.4, .4, .2] : mode === 'miss' ? [.2, .3, .5] : [.5, .3, .2],
    latest: mode === 'pending' ? null : {status: 'settled', kickoffAt: kickoff,
      result: {home: 1, away: 0}, checkedAt: new Date(time + DAY / 4).toISOString()}};
}

// Permit a separate, explicitly labelled offline preview from a *complete*
// pre-upgrade public response. The old API lacks raw snapshot provenance.
// A projection cannot certify the unseen D1 fields or a production rollout.
function preview(file) {
  const report = JSON.parse(readFileSync(file, 'utf8'));
  const epoch = Date.parse(report.generatedAt);
  const records = [];
  for (const part of [report, report.prospective, report.nightly]) {
    assert.equal(part.fixtureScope.total, part.fixtures.length, 'truncated captured response');
    assert.equal(part.fixtureScope.returned, part.fixtures.length);
    if (part !== report) assert.equal(part.totals.excluded, 0, 'paired exclusions require original D1 records');
    for (const f of part.fixtures) {
      const r = part === report ? f.v1 : f;
      if (r?.state !== 'settled') continue;
      const p = part === report ? r : r.models.v1;
      const score = part === report ? r.score : r.latest.score;
      const checkedAt = Date.parse(part === report ? r.checkedAt : r.latest.checkedAt);
      const kickoff = Date.parse(r.kickoff);
      assert.equal(p.modelVersion, V1);
      assert.ok(kickoff - Date.parse(r.savedAt) >= (part === report ? 300000 : DAY));
      assert.ok(checkedAt >= kickoff + DAY / 6 && checkedAt <= epoch);
      if (part !== report) {
        assert.equal(r.latest.kickoff, r.kickoff);
        assert.equal(r.latest.providerStatus, 'FINISHED');
        assert.equal(r.latest.provider, 'football-data.org');
      }
      records.push({key: 'v1', state: 'settled', fixtureId: r.fixtureId, league: r.league,
        homeId: r.homeId, awayId: r.awayId, kickoff: r.kickoff, savedAt: r.savedAt,
        modelVersion: p.modelVersion, probabilities: p.probabilities, score,
        metrics: scoreQuality(p.probabilities, score)});
    }
  }
  const rates = publicAccuracy(records, V1, epoch);
  if (report.publicAccuracy) assert.deepEqual(report.publicAccuracy, rates);
  return {original: report, projection: {...report, publicAccuracy: rates}};
}

const samples = [example(1, 1, 'hit'), example(2, 2, 'miss', false), example(3, 3, 'tie'),
  example(4, 5, 'pending'), example(5, 35, 'hit')];
const standard = buildQuality(samples, [], now);
const altered = structuredClone(standard);
altered.publicAccuracy.last30Days.accuracy = 1;
const cases = {standard, altered, empty: buildQuality([], [], now),
  ties: buildQuality([samples[2]], [], now),
  legacy: {...standard, publicAccuracy: undefined, nightly: {models: {v1: {n: 1, accuracy: 1}}}},
  ...(process.argv[2] ? preview(process.argv[2]) : {})};

// Read the actual bundled assets through the Worker entry point.
const assets = {};
for (const name of JSON.parse(readFileSync(0, 'utf8'))) {
  const response = await worker.fetch(new Request('https://local.test' + name), {});
  assert.equal(response.status, 200, name);
  assets[name] = {body: await response.text(), contentType: response.headers.get('Content-Type')};
}
process.stdout.write(JSON.stringify({cases, assets}));
