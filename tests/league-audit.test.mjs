import test from 'node:test';
import assert from 'node:assert/strict';
import {replay, eventIds} from '../scripts/replay_league_audit.mjs';
import {frozenV1Forecast} from '../worker/index.mjs';

const start = Date.UTC(2025,0,1,12);
function games() {
  return Array.from({length:30}, (_,i) => ({
    season:2025, kickoff:new Date(start+i*86400000).toISOString(),
    home:'A',away:'B',result:[i%3, 1+i%2]
  }));
}

test('Worker forecast parity and 28-hour input embargo at the exact boundary', () => {
  const data = games();
  data[28].kickoff = '2025-01-29T08:00:00.000Z';
  const row = replay(data).rows.at(-1);
  const inputs = data.slice(0,29).map((g,i) => ({
    id:i+1, utcDate:g.kickoff, status:'FINISHED', homeTeam:{id:1}, awayTeam:{id:2},
    score:{duration:'REGULAR',fullTime:{home:g.result[0],away:g.result[1]}}
  }));
  const target = {id:30,utcDate:data[29].kickoff,homeTeam:{id:1},awayTeam:{id:2}};
  const reference = frozenV1Forecast(inputs,[],target,2025,Date.parse(target.utcDate)-86400000);
  assert.equal(row.n,29);
  assert.equal(row.latest,29);
  assert.deepEqual(row.v1,reference.probabilities);
  assert.deepEqual(row.base,reference.baseline);
  assert.deepEqual(row.secondary.goals,reference.expectedGoals);
  for (const [id,key] of [['total-over-2.5','over25'],['both-yes','bothScore']]) {
    const i = eventIds.indexOf(id);
    assert.ok(Math.abs(row.secondary.binary[i]-reference.goalMarkets.model[key]) < 1e-12);
    assert.ok(Math.abs(row.secondary.baseBinary[i]-reference.goalMarkets.base[key]) < 1e-12);
  }
  data[28].kickoff = '2025-01-29T08:00:00.001Z';
  assert.equal(replay(data).rows.at(-1).n,28);
});

test('changing recent, simultaneous, current and future scores cannot change a prediction', () => {
  const data = games();
  data[28].kickoff = data[27].kickoff;
  const before = replay(data).rows;
  for (let i=26; i<30; i++) data[i].result = [17,0];
  const after = replay(data).rows;
  assert.deepEqual(before.slice(0,26),after.slice(0,26));
  for (const i of [27,28]) {
    for (const key of ['v1','base','n','latest']) assert.deepEqual(before[i][key],after[i][key]);
    for (const key of ['goals','baseGoals','binary','baseBinary'])
      assert.deepEqual(before[i].secondary[key],after[i].secondary[key]);
    assert.notDeepEqual(before[i].secondary.observed,after[i].secondary.observed);
  }
});

test('dates without zones use conservative four-day lag and preserve explicit zero scores', () => {
  const data = games().map(g => ({...g,kickoff:g.kickoff.slice(0,10)}));
  data[29].result = [0,0];
  const {rows} = replay(data,{dateOnly:true});
  assert.equal(rows[0].reason,'league_under_15');
  assert.equal(rows[17].reason,'league_under_15');
  assert.equal(rows[18].n,15);
  assert.equal(rows[29].latest,26);
  const {observed,binary,baseBinary,score} = rows.at(-1).secondary;
  assert.equal(eventIds.length,36);
  assert.equal(observed[eventIds.indexOf('draw')],1);
  assert.equal(observed[eventIds.indexOf('both-yes')],0);
  assert.equal(observed[eventIds.indexOf('total-under-0.5')],1);
  for (const values of [observed,binary,baseBinary]) {
    for (const [a,b] of [['home','away-draw'],['total-over-2.5','total-under-2.5'],
                         ['home-handicap--1.5','away-handicap-1.5'],['both-no','both-yes']])
      assert.ok(Math.abs(values[eventIds.indexOf(a)]+values[eventIds.indexOf(b)]-1) < 1e-12);
  }
  assert.ok(score.logloss > 0 && score.brier > 0 && score.brier <= 2);
  assert.throws(() => replay(data), /Invalid replay input/);
  assert.throws(() => replay(games().reverse()), /chronological/);
});
