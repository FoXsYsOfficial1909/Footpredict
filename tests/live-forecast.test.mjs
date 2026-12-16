import test from 'node:test';
import assert from 'node:assert/strict';
import {liveProbabilities} from '../product-v2.js';
const game=(minute,home,away,status='IN_PLAY',duration='REGULAR')=>({minute,status,score:{duration,fullTime:{home,away}}});
test('confirmed lead later in match is more likely to hold',()=>{
  const early=liveProbabilities(game(30,1,0),[1.4,1.4]);
  const late=liveProbabilities(game(80,1,0),[1.4,1.4]);
  assert.ok(late[0]>early[0]);
  assert.ok(Math.abs(late.reduce((a,b)=>a+b)-1)<1e-12);
});
test('tied score and equal teams give symmetric chances at confirmed half time',()=>{
  const p=liveProbabilities(game(45,0,0,'PAUSED'),[1,1]);
  assert.ok(Math.abs(p[0]-p[2])<1e-12);
});
test('missing minute or score, regulation endpoint, and non-live states return no forecast',()=>{
  for(const match of [game(undefined,0,0),game(90,1,0),game(12,1,0,'FINISHED'),game(89,1,0,'IN_PLAY','EXTRA_TIME'),game(15,null,0)])
    assert.equal(liveProbabilities(match,[1,1]),null);
  assert.equal(liveProbabilities(game(15,1,0),[1,undefined]),null);
});
