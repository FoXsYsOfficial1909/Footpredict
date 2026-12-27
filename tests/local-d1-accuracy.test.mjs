import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,rmSync,writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import worker from '../worker/index.mjs';
import {memoryD1} from './helpers/d1.mjs';
import {exercise,loadEvidence} from './helpers/local-d1.mjs';
import {COMPARISON_PROTOCOL,NIGHTLY_COMPARISON_PROTOCOL} from '../worker/comparison.mjs';

const version = 'poisson-1.0.0';
async function run(t,path) {
  const db = memoryD1();
  t.after(()=>db.close());
  return exercise(db,async url=>{
    const before = db.sqlite.prepare('SELECT total_changes() AS n').get().n;
    const response = await worker.fetch(new Request(url),{FOOTPREDICT_DB:db});
    assert.equal(db.sqlite.prepare('SELECT total_changes() AS n').get().n,before,'GET must not write');
    return response;
  },path);
}

test('the offline D1 scenario also runs in CI with the real Worker and SQLite',async t=>{
  const report = await run(t);
  assert.equal(report.fixtureScope.total,411);
  assert.equal(report.publicAccuracy.lifetime.verified,409);
});

function captures(t) {
  const path = mkdtempSync(join(tmpdir(),'fp-test-'));
  t.after(()=>rmSync(path,{recursive:true,force:true}));
  const save = (name,data)=>writeFileSync(join(path,name+'.json'),JSON.stringify(data));
  const kickoff = '2025-11-01T12:00:00Z', savedAt = '2025-10-28T12:00:00Z';
  const common = {schemaVersion:1,market:'1X2_REGULATION',homeId:1,awayId:2,league:'PL',savedAt,inputs:[{}]};
  const model = {modelVersion:version,probabilities:[.6,.3,.1]};
  const p = {...common,...model,fixtureId:1,predictionId:'fd:1:'+version,kickoffAt:kickoff,
    trust:'server-recorded',provider:'football-data.org'};
  const result = {home:1,away:0}, checkedAt = '2025-11-01T19:00:00Z';
  const latest = {status:'settled',checkedAt,kickoffAt:kickoff,result,providerStatus:'FINISHED'};
  const history = {items:[{prediction:p,latest}],nextCursor:null};
  const q = {cohorts:{v1:{total:1}},fixtures:[{fixtureId:1,v1:{...p,kickoff,checkedAt,
    score:result,sourceStatus:'settled'}}]};
  const series = (protocol,v1,time) => {
    const evidence = {...common,fixtureId:2,kickoff,protocol,savedAt:time,models:{v1}};
    const latest = {status:'settled',checkedAt,kickoff,score:result,providerStatus:'FINISHED',provider:'football-data.org'};
    return {protocol,fixtures:[{...evidence,latest}],evidence,fixtureScope:{total:1,returned:1},
      totals:{registered:1}};
  };
  q.prospective = series(COMPARISON_PROTOCOL,{...model,probabilities:[.2,.3,.5]},savedAt);
  q.nightly = series(NIGHTLY_COMPARISON_PROTOCOL,model,'2025-10-29T12:00:00Z');
  save('history',history);
  save('comparison-2',q.prospective.evidence);
  save('candidate-comparison-2',q.nightly.evidence);
  save('guest-quality',q);
  return {path,save,history,q};
}

test('raw joint records do not require a paired baseline and an earlier miss beats a later hit',async t=>{
  const report = await run(t,captures(t).path);
  assert.equal(report.prospective.totals.excluded,1);
  assert.equal(report.nightly.totals.excluded,1);
  assert.deepEqual(report.publicAccuracy.lifetime,{numerator:1,denominator:2,ties:0,verified:2,accuracy:.5});
});

test('a valid local subset cannot certify an incomplete or truncated public series',t=>{
  const {path,save,q} = captures(t);
  assert.equal(loadEvidence(path).complete,true);
  q.prospective.totals.registered = q.prospective.fixtureScope.total = 2;
  save('guest-quality',q);
  assert.equal(loadEvidence(path).complete,false);
  assert.deepEqual(loadEvidence(path).coverage.prospective,{raw:1,registered:2});
  q.prospective.fixtures.push({fixtureId:3});
  q.prospective.fixtureScope.returned++;
  save('guest-quality',q);
  assert.equal(loadEvidence(path).complete,false);
});

test('capture replay rejects incomplete or mismatched files before calculating a rate',t=>{
  const {path,save,history,q} = captures(t);
  save('history',{...history,nextCursor:'more'});
  assert.throws(()=>loadEvidence(path),/complete archive/);
  save('history',history);
  save('guest-quality',{...q,cohorts:{v1:{total:2}}});
  assert.throws(()=>loadEvidence(path),/incomplete v1/);
  save('guest-quality',q);
  const raw = q.prospective.evidence;
  save('comparison-2',{...raw,inputs:undefined});
  assert.throws(()=>loadEvidence(path),/raw evidence/);
  save('comparison-2',{...raw,kickoff:'2025-11-02T12:00:00Z'});
  assert.throws(()=>loadEvidence(path),/kickoff/);
  save('comparison-2',{...raw,models:q.nightly.evidence.models});
  assert.throws(()=>loadEvidence(path),/models/);
});
