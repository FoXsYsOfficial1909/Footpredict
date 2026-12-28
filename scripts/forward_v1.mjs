// Local only. Never fetch source data or create a production prediction.
import {readFileSync} from 'node:fs';
import {frozenV1Forecast} from '../worker/index.mjs';

const {inputs, targets, season, calculatedAt} = JSON.parse(readFileSync(0,'utf8'));
const now = Date.parse(calculatedAt);
const used = new Set();
const validId = id => Number.isSafeInteger(id) && id>0;
if (!Number.isFinite(now) || !calculatedAt.endsWith('Z') || ![2026,2027].includes(season) || inputs.some(g => {
  if (!validId(g.id) || used.has(g.id)) return true;
  used.add(g.id);
  return g.__year!==season || !g.utcDate.endsWith('Z') || !(Date.parse(g.utcDate)<=now-4*3600000);
})) throw new Error('Unverified forward input set');

const output = targets.map(g => {
  const game = {id:g.id,utcDate:g.kickoff,status:'TIMED',homeTeam:{id:g.homeId},awayTeam:{id:g.awayId}};
  if (!validId(g.id) || !validId(g.homeId) || !validId(g.awayId) || g.homeId===g.awayId ||
      used.has(g.id) || g.status!=='TIMED' || g.score!=null || g.issues.length ||
      !g.kickoff.startsWith('2027-') || !g.kickoff.endsWith('Z') ||
      !(Date.parse(g.kickoff)-now>=24*3600000 && Date.parse(g.kickoff)-now<=168*3600000))
    throw new Error('Unverified forward target');
  used.add(g.id);
  try {
    const p = frozenV1Forecast(inputs,[],game,season,now);
    if (p.modelVersion!=='poisson-1.0.0' || p.inputs.length!==inputs.length ||
        p.inputs.some((row,i)=>row.id!==inputs[i].id)) throw new Error('Forward history changed');
    return {id:g.id,modelVersion:p.modelVersion,probabilities:p.probabilities,
      parameters:p.parameters,expectedGoals:p.expectedGoals};
  } catch (error) {
    if (error.message.startsWith('Мало прошлых матчей')) return {id:g.id,reason:'insufficient_history'};
    if (error.message.startsWith('Недостаточная суммарная')) return {id:g.id,reason:'insufficient_weight'};
    if (error.message.startsWith('Слишком низкие средние')) return {id:g.id,reason:'low_goal_mean'};
    throw error;
  }
});
process.stdout.write(JSON.stringify(output));
