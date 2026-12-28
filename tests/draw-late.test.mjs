import assert from 'node:assert/strict';
import test from 'node:test';
import {replayLater} from '../scripts/replay_draw_late.mjs';

const day=86400000;
const anchor=Date.parse('2026-10-01T00:00:00Z');
const iso=ms=>new Date(ms).toISOString();
const window=['2026-10-01','2026-10-02'];

function fixture(id,time,season=2026) {
  return {id,season,kickoff:iso(time),updated:iso(time+6*3600000),
    home:id%2 ? 1:3,away:id%2 ? 2:4,result:[Math.abs(id)%3,(Math.abs(id)+1)%3]};
}

function group() {
  const current=Array.from({length:16},(_,i)=>fixture(i+1,anchor-(25-i)*day));
  current.push(fixture(101,anchor),fixture(102,anchor+day));
  const prior=Array.from({length:18},(_,i)=>fixture(-1-i,anchor-(300-i)*day,2025));
  return {current,prior};
}

test('current and future labels, late corrections and same-day matches cannot change a forecast',()=>{
  const games=group();
  games.current[2].updated=iso(anchor-day+1);
  games.current.push(fixture(103,anchor));
  const reference=replayLater(games,window);
  assert.equal(reference.length,2);
  assert.ok(!reference[0].inputIds.includes(3));
  assert.ok(!reference[0].inputIds.includes(103));
  assert.equal(reference[0].delayed,1);
  for (const r of games.current) if (r.id>=101 || r.id===3) r.result=[9,9];
  assert.deepEqual(replayLater(games,window),reference);
  games.current[2].updated=iso(anchor-day);
  const timely=replayLater(games,window);
  assert.ok(timely[0].inputIds.includes(3));
  assert.notDeepEqual(timely[0].v1,reference[0].v1);
});

test('24 hours before kickoff plus four hours before using a previous match, inclusive',()=>{
  const games=group();
  games.current.push({...fixture(97,anchor-28*3600000),updated:iso(anchor-day)},
                     {...fixture(98,anchor-28*3600000+1),updated:iso(anchor-day)});
  const [row]=replayLater(games,window);
  assert.ok(row.inputIds.includes(97));
  assert.ok(!row.inputIds.includes(98));
  assert.ok(!row.inputIds.includes(row.id));
  assert.ok(Math.abs(row.v1.reduce((x,y)=>x+y,0)-1)<1e-12);
});

test('a late correction cannot round down into the cutoff, even by one microsecond',()=>{
  const games=group();
  games.current[0].updated='2026-09-30T00:00:00.000001+00:00';
  assert.ok(!replayLater(games,window)[0].inputIds.includes(1));
  games.current[0].updated='2026-09-30T00:00:00.000000+00:00';
  assert.ok(replayLater(games,window)[0].inputIds.includes(1));
});

test('reject local dates, calendar rollover and wrong season assignments before replay',()=>{
  for (const change of [{kickoff:'2026-09-14'},{updated:'2026-09-25T12:13:14'},
                         {updated:'2026-09-31T11:00:00Z'},{season:2025}]) {
    const games=group();
    Object.assign(games.current[0],change);
    assert.throws(()=>replayLater(games,window),/Unverified event/);
  }
  const games=group();
  games.prior[0].kickoff=games.current[0].kickoff;
  assert.throws(()=>replayLater(games,window),/season overlap/);
});

test('removing prior season cannot silently replace missing histories',()=>{
  const games=group();
  for (const r of games.current.slice(0,16)) r.updated=iso(anchor+day);
  const [full]=replayLater(games,window);
  assert.equal(full.inputIds.length,18);
  assert.ok(full.v1);
  const [local]=replayLater(games,window,true);
  assert.equal(local.reason,'league_under_15');
  assert.equal(local.inputIds.length,0);
  assert.equal(local.v1,undefined);
});

test('malformed events stop replay instead of producing a low-data status',()=>{
  for (const change of [{id:1},{updated:null},{updated:'bad'},{result:[0,-1]},{home:4}]) {
    const games=group();
    Object.assign(games.current[1],change);
    assert.throws(()=>replayLater(games,window),/Unverified event/);
  }
});
