import test from 'node:test';
import assert from 'node:assert/strict';
import worker from '../worker/index.mjs';

const path = '/fixtures?league=39&season=2024';
const archiveKey = 'fp:archive:af:39:2024';

function fixtures() {
  const response = [];
  for (let home = 1; home <= 20; home++) {
    for (let away = 1; away <= 20; away++) {
      if (away === home) continue;
      response.push({
        fixture: {id: response.length+1, date:'2025-01-05T13:00:00Z',status:{short:'FT'}},
        league:{id:39,season:2024}, goals:{home:1,away:0},
        teams:{home:{id:home,name:String(home)},away:{id:away,name:String(away)}}
      });
    }
  }
  return {get:'fixtures',errors:[],paging:{current:1,total:1},results:380,response};
}

function setup(t) {
  const entries = new Map(), budgets = [];
  const env = {
    API_FOOTBALL_KEY:'test',
    FOOTPREDICT_CACHE:{
      get:async k => entries.has(k) ? JSON.parse(entries.get(k)) : null,
      put:async (k,v) => {entries.set(k,v);}
    },
    FOOTPREDICT_DB:{prepare:() => ({bind:key => ({first:async () => {budgets.push(key);return {n:1};}})})}
  };
  const spy = t.mock.method(globalThis,'fetch',async () => Response.json(fixtures()));
  const get = (route=path) => worker.fetch(new Request('https://worker.test'+route),env);
  return {get,entries,spy,budgets};
}
test('verified archive survives expiry and recovery rechecks use normal provider budgets', async t => {
  const {get,entries,spy,budgets} = setup(t);
  assert.equal((await get()).headers.get('X-FootPredict-Source'),'UPSTREAM');
  assert.equal((await get()).headers.get('X-FootPredict-Source'),'KV_CACHE');
  assert.equal(spy.mock.callCount(),1);
  const old = JSON.parse(entries.get(archiveKey));old.fetchedAt='2025-06-01T12:00:00Z';
  const frozen = JSON.stringify(old);entries.set(archiveKey,frozen);
  spy.mock.mockImplementation(async () => new Response(null,{status:429}));
  const fallback=await get();
  assert.equal(fallback.status,200);
  assert.equal(fallback.headers.get('X-FootPredict-Source'),'ARCHIVE_FALLBACK');
  assert.equal(fallback.headers.get('X-FootPredict-Refresh-Status'),'429');
  assert.equal(fallback.headers.get('X-FootPredict-Fetched-At'),old.fetchedAt);
  assert.deepEqual(await fallback.json(),old.data);
  const broken=fixtures();broken.response[0].fixture.status.short='NS';
  spy.mock.mockImplementation(async () => Response.json(broken));
  assert.equal((await get()).headers.get('X-FootPredict-Refresh-Status'),'502');
  assert.equal(entries.get(archiveKey),frozen);
  for(const route of [path+'&next=15','/fixtures?league=39&season=2026','/fixtures?league=40&season=2024']){
    spy.mock.mockImplementation(async () => new Response(null,{status:429}));
    assert.equal((await get(route)).status,429);
  }
  spy.mock.mockImplementation(async () => Response.json(fixtures()));
  assert.equal((await get()).headers.get('X-FootPredict-Source'),'UPSTREAM');
  assert.equal(budgets.filter(k=>k.startsWith('af:day:')).length,spy.mock.callCount());
});
test('short, mixed or duplicate seasons never become the archive', async t => {
  const {get,entries,spy}=setup(t);
  for(const damage of [
    d=>d.response.pop(),d=>d.response[1].fixture.id=d.response[0].fixture.id,
    d=>d.response[0].league.season=2025,d=>d.response[0].goals.home=null,
    d=>d.response[0].fixture.date='2040-01-01',d=>d.response[0].teams.away=d.response[0].teams.home
  ]) {
    const data=fixtures();damage(data);spy.mock.mockImplementation(async()=>Response.json(data));
    assert.equal((await get()).status,502);assert.ok(!entries.has(archiveKey));
  }
  spy.mock.mockImplementation(async()=>new Response(null,{status:429}));
  for(const fetchedAt of [null,'n/a','2099-01-01','2020-01-01']){
    entries.set(archiveKey,JSON.stringify({data:fixtures(),fetchedAt}));
    assert.equal((await get()).status,429);
  }
});
test('a dated normal cache can seed the backup but an undated legacy entry cannot', async t=>{
  const {get,entries,spy}=setup(t);
  spy.mock.mockImplementation(async()=>new Response(null,{status:429}));
  entries.set('v4:data:/fixtures:league=39&season=2024',JSON.stringify(fixtures()));
  assert.equal((await get()).status,429);
  entries.set('fp10:cache:af:'+path,JSON.stringify({data:fixtures(),fetchedAt:new Date().toISOString()}));
  assert.equal((await get()).headers.get('X-FootPredict-Source'),'KV_CACHE');
  assert.ok(entries.has(archiveKey)); assert.equal(spy.mock.callCount(),1);
});
