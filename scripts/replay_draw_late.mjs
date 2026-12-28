// Only invoked by the offline draw study. No Worker binding or network needed.
import {readFileSync} from 'node:fs';
import {pathToFileURL} from 'node:url';
import {frozenV1Forecast} from '../worker/index.mjs';

const hour = 3600000;

function utcTime(value, update = false) {
  const parsed = typeof value === 'string' &&
    /^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,6}))?(?:Z|\+00:00)$/.exec(value);
  if (!parsed) throw new Error('Unverified event time');
  const seconds = Date.parse(parsed[1]+'Z');
  const micros = Number((parsed[2] || '').padEnd(6,'0'));
  if (!Number.isFinite(seconds) || new Date(seconds).toISOString().slice(0,19)!==parsed[1] ||
      (!update && micros%1000)) throw new Error('Unverified event time');
  // Worker time is in milliseconds. Rounding an update down could let a
  // correction a microsecond after the prediction enter its history.
  return seconds + Math.ceil(micros/1000);
}

export function replayLater({prior, current}, bounds, currentOnly = false) {
  if (prior.some(r=>r.season!==2025) || current.some(r=>r.season!==2026))
    throw new Error('Unverified event season');
  const clubs = new Map(), fixtures = new Map();
  const team = id => {
    if (!clubs.has(id)) clubs.set(id, clubs.size+1);
    return {id:clubs.get(id)};
  };
  const events = [...(currentOnly ? [] : prior), ...current].map((r, i) => {
    const time = utcTime(r.kickoff);
    const changed = r.season===2026 ? utcTime(r.updated,true) : null;
    if ((r.season===2026 && changed<time) || r.home===r.away ||
        ![r.home,r.away,r.id].every(v=>Number.isSafeInteger(v) && v!==0) ||
        fixtures.has(r.id) || !Array.isArray(r.result) || r.result.length!==2 ||
        r.result.some(x=>!Number.isInteger(x) || x<0 || x>30))
      throw new Error('Unverified event');
    fixtures.set(r.id,i+1);
    const fixture = {id:i+1, homeTeam:team(r.home), awayTeam:team(r.away), utcDate:r.kickoff};
    const [home,away] = r.result;
    return {time, changed, fixture, key:r.id, season:r.season,
      finished:{...fixture,status:'FINISHED',score:{duration:'REGULAR',fullTime:{home,away}}}};
  });
  if (!currentOnly && prior.length && current.length &&
      Math.max(...events.slice(0,prior.length).map(e=>e.time)) >=
      Math.min(...events.slice(prior.length).map(e=>e.time)))
    throw new Error('Unverified event season overlap');

  const output = [];
  for (const event of events) {
    const date = event.fixture.utcDate.slice(0,10);
    if (event.season!==2026 || date<bounds[0] || date>=bounds[1]) continue;
    const now = event.time - 24*hour, limit = now - 4*hour;
    const target = {...event.fixture,status:'TIMED'}; // no result, no observation, no changed time
    const past = events.filter(e=>e.time<=limit);
    const permitted = past.filter(e=>e.changed===null || e.changed<=now);
    const select = season=>permitted.filter(e=>e.season===season).map(e=>e.finished);
    const inputs = select(2026), previous = select(2025);
    const row = {id:event.key, inputIds:permitted.map(e=>e.key), delayed:past.length-permitted.length};
    try {
      const f = frozenV1Forecast(inputs,previous,target,2026,now);
      const accepted = new Set(f.inputs.map(g=>g.id));
      if (f.modelVersion!=='poisson-1.0.0' || f.parameters.finishSafetyHours!==4 ||
          accepted.size!==permitted.length || accepted.has(target.id) ||
          permitted.some(e=>!accepted.has(e.fixture.id)))
        throw new Error('Unexpected Worker input set');
      row.v1 = f.probabilities;
    } catch (error) {
      if (error.message.startsWith('Мало прошлых матчей')) {
        const home = permitted.filter(e=>e.fixture.homeTeam.id===target.homeTeam.id).length<2;
        const away = permitted.filter(e=>e.fixture.awayTeam.id===target.awayTeam.id).length<2;
        row.reason = permitted.length<15 ? 'league_under_15' : home && away ? 'both_sides_under_2' :
          home ? 'home_under_2' : away ? 'away_under_2' : null;
      } else if (error.message.startsWith('Недостаточная суммарная')) row.reason='low_weight';
      else if (error.message.startsWith('Слишком низкие средние')) row.reason='low_goal_mean';
      if (!row.reason) throw error;
    }
    output.push(row);
  }
  return output;
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  const {groups,bounds} = JSON.parse(readFileSync(0,'utf8'));
  const result = {};
  for (const [code,group] of Object.entries(groups)) {
    result[code] = {withPrior:replayLater(group,bounds),currentOnly:replayLater(group,bounds,true)};
  }
  process.stdout.write(JSON.stringify(result));
}
