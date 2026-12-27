// Offline-only integration test. Miniflare owns a disposable D1 instance.
// A local fixture directory is optional. Never infer snapshot provenance from
// the public quality list or turn its truncated projections into predictions.
import assert from 'node:assert/strict';
import {readFileSync, readdirSync} from 'node:fs';
import {createRequire} from 'node:module';
import {join, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {once} from 'node:events';
import {automationStorage} from '../../worker/automation.mjs';
import {COMPARISON_PROTOCOL,NIGHTLY_COMPARISON_PROTOCOL} from '../../worker/comparison.mjs';

const directory = fileURLToPath(new URL('../../worker/',import.meta.url));
const V1 = 'poisson-1.0.0', DAY = 86400000;
// The two legacy tables have no installer in this repo. Create only
// the fields read by /v1/quality. All other tables use the Worker installer.
const legacy = [
  'CREATE TABLE predictions(id TEXT PRIMARY KEY,fixture_id INTEGER,model_version TEXT,kickoff_at TEXT,saved_at TEXT,snapshot TEXT)',
  'CREATE TABLE observations(seq INTEGER PRIMARY KEY,prediction_id TEXT,payload TEXT)',
  'CREATE INDEX observation_id ON observations(prediction_id,seq DESC)'
];
const read = (path,name) => JSON.parse(readFileSync(join(path,name),'utf8'));
const iso = ms => new Date(ms).toISOString();

function sample(id,days,p,hasBase=true) {
  const kickoff = Date.now()-days*DAY;
  return {prediction:{schemaVersion:1,predictionId:'fd:'+id+':'+V1,modelVersion:V1,fixtureId:id,
    savedAt:iso(kickoff-DAY),kickoffAt:iso(kickoff),provider:'football-data.org',trust:'server-recorded',
    market:'1X2_REGULATION',league:'PL',homeId:1,awayId:2,homeName:'Home',awayName:'Away',
    probabilities:p,stats:hasBase ? {baseCounts:[5,3,2]} : {}},
  latest:{status:'settled',checkedAt:iso(kickoff+DAY/4),kickoffAt:iso(kickoff),
    providerStatus:'FINISHED',result:{home:1,away:0}}};
}

export function loadEvidence(path) {
  const {items,nextCursor} = read(path,'history.json');
  const quality = read(path,'guest-quality.json');
  assert.equal(nextCursor,null,'use a complete archive capture');
  assert.ok(items.length>0);
  assert.equal(new Set(items.map(i=>i.prediction.fixtureId)).size,items.length,'duplicate archive entry');
  assert.equal(items.length,quality.cohorts.v1.total,'incomplete v1 history');
  function requireSnapshot(p) {
    assert.equal(p.schemaVersion,1,'missing raw snapshot version');
    assert.equal(p.market,'1X2_REGULATION','unexpected market');
    assert.ok(Array.isArray(p.inputs) && p.inputs.length>0,'use raw evidence, not quality projections');
  }
  for (const {prediction:p,latest} of items) {
    requireSnapshot(p);
    assert.equal(p.provider,'football-data.org');
    assert.equal(p.trust,'server-recorded');
    assert.equal(p.predictionId,'fd:'+p.fixtureId+':'+V1);
    const record = quality.fixtures.find(f => f.fixtureId===p.fixtureId)?.v1;
    assert.ok(record,'archive entry missing from reference capture');
    for (const field of ['probabilities','modelVersion','savedAt','homeId','awayId','league'])
      assert.deepEqual(p[field],record[field],field);
    assert.equal(p.kickoffAt,record.kickoff);
    assert.equal(latest.status,record.sourceStatus);
    assert.equal(latest.checkedAt,record.checkedAt);
    if (latest.status==='settled') assert.deepEqual(latest.result,record.score);
  }
  const joint = [];
  for (const file of readdirSync(path).sort()) {
    const id = /^(candidate-)?comparison-(\d+)\.json$/.exec(file);
    if (!id) continue;
    const series = id[1] ? quality.nightly : quality.prospective;
    const table = id[1] ? 'nightly' : 'comparison';
    const evidence = read(path,file);
    requireSnapshot(evidence);
    const fixture = series.fixtures.find(f => f.fixtureId===Number(id[2]));
    assert.ok(fixture,'missing public observation for '+file);
    assert.equal(evidence.protocol,series.protocol);
    for (const key of ['fixtureId','kickoff','savedAt','homeId','awayId','league','models'])
      assert.deepEqual(evidence[key],fixture[key],file+' / '+key);
    joint.push({table,evidence,latest:fixture.latest});
  }
  const coverage = {history:{raw:items.length,registered:quality.cohorts.v1.total}};
  for (const [key,table,protocol] of [['prospective','comparison',COMPARISON_PROTOCOL],
    ['nightly','nightly',NIGHTLY_COMPARISON_PROTOCOL]]) {
    const {fixtureScope,totals,fixtures} = quality[key];
    assert.equal(quality[key].protocol,protocol,'unexpected series');
    assert.equal(fixtureScope.total,totals.registered);
    assert.equal(fixtureScope.returned,fixtures.length);
    assert.ok(fixtures.length<=totals.registered);
    assert.equal(new Set(fixtures.map(f=>f.fixtureId)).size,fixtures.length,'duplicate reported fixture');
    const ids = joint.filter(r=>r.table===table).map(r=>r.evidence.fixtureId);
    assert.equal(new Set(ids).size,ids.length,'duplicate evidence');
    coverage[key] = {raw:ids.length,registered:totals.registered};
  }
  return {items,joint,coverage,complete:Object.values(coverage).every(c=>c.raw===c.registered)};
}

async function seed(db, {items,joint=[]}) {
  const queries = [];
  for (const {prediction,latest} of items) {
    const {savedAt,...p} = prediction;
    queries.push(db.prepare('INSERT INTO predictions VALUES(?,?,?,?,?,?)').bind(
      p.predictionId,p.fixtureId,p.modelVersion,p.kickoffAt,savedAt,JSON.stringify(p)));
    if (latest) queries.push(db.prepare('INSERT INTO observations(prediction_id,payload) VALUES(?,?)')
      .bind(p.predictionId,JSON.stringify(latest)));
  }
  for (const {table,evidence:p,latest} of joint) {
    assert.ok(['comparison','nightly'].includes(table));
    queries.push(db.prepare('INSERT INTO '+table+'_predictions VALUES(?,?,?,?,?)')
      .bind(p.fixtureId,p.kickoff,p.savedAt,p.protocol,JSON.stringify(p)));
    if (latest?.checkedAt) queries.push(db.prepare('INSERT INTO '+table+'_results(fixture_id,checked_at,payload) VALUES(?,?,?)')
      .bind(p.fixtureId,latest.checkedAt,JSON.stringify(latest)));
  }
  // Bound both the statement count and the size of full evidence batches.
  for (let i=0; i<queries.length; i+=12) await db.batch(queries.slice(i,i+12));
}

async function get(mf) {
  const response = await mf.dispatchFetch('http://localhost/v1/quality');
  const q = await response.json();
  assert.equal(response.status,200,JSON.stringify(q.error));
  assert.equal(q.publicAccuracy.asOf,q.generatedAt);
  assert.equal(q.publicAccuracy.modelVersion,V1);
  assert.equal(q.version,'quality-2.1.0');
  assert.ok(!JSON.stringify(q).includes('"inputs":'));
  return q;
}

function counts(period,correct,n,ties=0) {
  assert.deepEqual(period,{numerator:correct,denominator:n,verified:n+ties,ties,accuracy:n ? correct/n : null});
}

async function synthetic(mf,db) {
  counts((await get(mf)).publicAccuracy.lifetime,0,0);
  const win = [.5,.3,.2],miss = [.2,.3,.5];
  await seed(db,{items:[sample(3,3,[.4,.4,.2])]});
  counts((await get(mf)).publicAccuracy.lifetime,0,0,1);
  const pending = sample(4,5,win), invalid = sample(6,3,win), old = sample(7,2,win);
  pending.latest = {status:'pending'};
  invalid.prediction.trust = 'unverified';
  old.prediction.modelVersion = 'poisson-0';
  await seed(db,{items:[sample(1,1,win),sample(2,2,miss,false),pending,sample(5,35,win),invalid,old]});
  const q = await get(mf);
  counts(q.publicAccuracy.last30Days,1,2,1);
  counts(q.publicAccuracy.lifetime,2,3,1);
  assert.equal(q.windows.groups.all[30].models.v1.topEligible,1);
  assert.equal(q.windows.groups.all[0].models.v1.topEligible,2);
  await seed(db,{items:Array.from({length:405},(_,i)=>sample(100+i,i<200 ? 1 : 22,i<200 ? win : miss,false))});
  const page = await get(mf);
  assert.equal(page.fixtures.length,200);
  counts(page.publicAccuracy.last30Days,201,407,1);
  counts(page.publicAccuracy.lifetime,202,408,1);
  return page;
}

export async function exercise(db,dispatchFetch,capture) {
  await db.batch(legacy.map(sql=>db.prepare(sql)));
  await automationStorage({FOOTPREDICT_DB:db});
  const mf = {dispatchFetch};
  if (!capture) return synthetic(mf,db);
  const records = loadEvidence(capture);
  await seed(db,records);
  const result = await get(mf);
  assert.equal(result.cohorts.v1.total,records.items.length);
  for (const [key,table] of [['prospective','comparison'],['nightly','nightly']])
    assert.equal(result[key].totals.registered,records.joint.filter(r=>r.table===table).length);
  return result;
}

async function main() {
  const args = process.argv.slice(2);
  if (args[0]==='--check-evidence') {
    if (args.length!==2) throw new Error('Expected a capture directory');
    const {coverage,complete} = loadEvidence(args[1]);
    console.log(JSON.stringify({coverage,complete}));
    // A partial replay can exercise the Worker but cannot sign off the whole report.
    if (!complete) process.exitCode = 2;
    return;
  }
  const serve = args.at(-1)==='--serve';
  if (serve) args.pop();
  const [tools,capture] = args;
  if (!tools || args.length>2) throw new Error('Expected local tool directory [capture directory] [--serve]');
  const require = createRequire(resolve(tools,'package.json'));
  const {Miniflare,convertV4MiniflareOptions} = require('miniflare');
  const modules = ['index.mjs',...readdirSync(directory).filter(n=>n.endsWith('.mjs') && n!=='index.mjs')];
  let requests = 0;
  const mf = new Miniflare(convertV4MiniflareOptions({
    host:'127.0.0.1',port:0,workers:[{
      name:'footpredict-local-test',compatibilityDate:'2026-10-01',modulesRoot:directory,
      modules:modules.map(name=>({type:'ESModule',path:join(directory,name),contents:readFileSync(join(directory,name),'utf8')})),
      d1Databases:['FOOTPREDICT_DB'],outboundService(){requests++; throw new Error('Outbound requests disabled');}
    }]
  }));
  try {
    const db = await mf.getD1Database('FOOTPREDICT_DB');
    const result = await exercise(db,url=>mf.dispatchFetch(url),capture);
    if (capture) console.log('PASS captured subset in local D1',JSON.stringify({archive:result.cohorts.v1.total,
      joint:result.prospective.totals.registered+result.nightly.totals.registered}));
    else console.log('PASS local D1 regression, missing baseline, times, ties, exclusions and pagination');
    if (serve) {
      console.log('LOCAL_D1 '+(await mf.ready).origin);
      process.stdin.resume();
      await once(process.stdin,'end');
    }
    assert.equal(requests,0);
  } finally {
    await mf.dispose();
  }
}

if (process.argv[1] && resolve(process.argv[1])===fileURLToPath(import.meta.url)) await main();
