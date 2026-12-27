// Offline research. Run the unmodified Worker forecast and the card calculations.
// Input contains exactly one league in chronological order. Only history crosses
// into the model. Outcome and event targets are attached after each prediction.
import {readFileSync} from 'node:fs';
import {pathToFileURL} from 'node:url';
import {frozenV1Forecast} from '../worker/index.mjs';
import {forecastMarkets, predictScore} from '../forecast-markets.js';

const plan = JSON.parse(readFileSync(new URL('../docs/research/league-calibration-2026-12-27/plan.json', import.meta.url)));
const day = 86400000;
const hour = day / 24;

// Evaluate exactly the events displayed by the card, including complementary
// events. Their scores are descriptive, not independent tests.
const tests = {
  home: (h,a) => h > a, draw: (h,a) => h === a, away: (h,a) => h < a,
  'home-draw': (h,a) => h >= a, 'away-draw': (h,a) => a >= h, 'not-draw': (h,a) => h !== a,
  'both-yes': (h,a) => h > 0 && a > 0, 'both-no': (h,a) => h === 0 || a === 0
};
for (const [prefix, value, lines] of [
  ['total', (h,a) => h+a, [.5,1.5,2.5,3.5]],
  ['home-total', h => h, [.5,1.5,2.5]],
  ['away-total', (_,a) => a, [.5,1.5,2.5]]
]) {
  for (const line of lines) {
    tests[prefix+'-over-'+line] = (h,a) => value(h,a) > line;
    tests[prefix+'-under-'+line] = (h,a) => value(h,a) < line;
  }
}
for (const line of [-1.5,-.5,.5,1.5]) {
  tests['home-handicap-'+line] = (h,a) => h+line > a;
  tests['away-handicap-'+line] = (h,a) => a+line > h;
}
export const eventIds = Object.keys(tests);
const predicates = Object.values(tests);
const events = (h,a) => predicates.map(test => Number(test(h,a)));

function binaryBase(forecast, labels, kickoff, season) {
  const p = Array(eventIds.length).fill(1);
  let n = 2;
  for (const g of forecast.inputs) {
    const age = (kickoff-Date.parse(g.utcDate))/day;
    const w = Math.exp(-Math.LN2*age/forecast.parameters.halfLifeDays)
      * (g.__year === season ? 1 : forecast.parameters.priorSeasonWeight);
    const y = labels.get(g.id);
    n += w;
    for (let i=0; i<p.length; i++) p[i] += w*y[i];
  }
  return p.map(x => x/n);
}

function scoreEvaluation({scores, total}, home, away) {
  // Full multiclass scores, not a distribution renormalised to the top seven.
  let squared = 0, truth = 0, maximum = 0;
  for (const s of scores) {
    const p = s.mass/total;
    squared += p*p;
    maximum = Math.max(maximum,p);
    if (s.home === home && s.away === away) truth = p;
  }
  const ties = scores.filter(s => maximum-s.mass/total <= plan.tieTolerance).length;
  return {brier: 1-2*truth+squared, logloss:-Math.log(Math.max(plan.probabilityFloor,truth)),
    topP:maximum, topHit:ties === 1 ? Number(maximum-truth <= plan.tieTolerance) : null};
}

function assess(forecast, labels, kickoff, game) {
  const {leagueHome, leagueAway} = forecast.stats;
  const model = predictScore(forecast.stats);
  const gridBase = predictScore({leagueHome, leagueAway, homeScored:leagueHome, awayConceded:leagueHome,
    awayScored:leagueAway, homeConceded:leagueAway});
  const markets = forecastMarkets(forecast.probabilities, forecast.stats, model);
  const byId = new Map(markets.all.filter(e => !e.id.startsWith('score-')).map(e => [e.id, e.p]));
  if (byId.size !== eventIds.length || eventIds.some(id => !Number.isFinite(byId.get(id))))
    throw new Error('Event definitions changed or goal grid no longer matches Worker');
  const binary = eventIds.map(id => byId.get(id));
  const baseBinary = binaryBase(forecast, labels, kickoff, game.season);
  for (const [id,key] of [['total-over-2.5','over25'],['both-yes','bothScore']]) {
    const index = eventIds.indexOf(id);
    if (Math.abs(binary[index]-forecast.goalMarkets.model[key]) > 1e-10 ||
        Math.abs(baseBinary[index]-forecast.goalMarkets.base[key]) > 1e-10)
      throw new Error('Goal baseline or probability disagrees with frozen Worker');
  }
  return {binary, baseBinary, observed:events(...game.result),
    goals:forecast.expectedGoals, baseGoals:[leagueHome,leagueAway],
    score:scoreEvaluation(model,...game.result), baseScore:scoreEvaluation(gridBase,...game.result)};
}

function reason(error, history, target) {
  if (error.message.startsWith('Мало прошлых матчей')) {
    if (history.length < 15) return 'league_under_15';
    const home = history.filter(g => g.homeTeam.id === target.homeTeam.id).length < 2;
    const away = history.filter(g => g.awayTeam.id === target.awayTeam.id).length < 2;
    if (home || away) return home && away ? 'both_sides_under_2' : home ? 'home_under_2' : 'away_under_2';
  }
  if (error.message.startsWith('Недостаточная суммарная')) return 'low_weight';
  if (error.message.startsWith('Слишком низкие средние')) return 'low_goal_mean';
  throw error; // Technical failures must not be mistaken for data coverage.
}

export function replay(games, {dateOnly = false} = {}) {
  const teams = new Map(), labels = new Map(), seasons = new Map();
  const team = name => {
    if (!teams.has(name)) teams.set(name, {id:teams.size+1});
    return teams.get(name);
  };
  const prepared = games.map(({kickoff, season, home, away, result}, i) => {
    if ((kickoff.length === 10) !== dateOnly || !home || !away || home === away ||
        !Number.isInteger(season) || !Array.isArray(result) || result.length !== 2 ||
        result.some(x => !Number.isInteger(x) || x<0 || x>30))
      throw new TypeError('Invalid replay input');
    const utcDate = dateOnly ? kickoff+'T12:00:00Z' : kickoff;
    const time = Date.parse(utcDate);
    if (!Number.isFinite(time)) throw new TypeError('Missing kickoff');
    return {time, season, result, target:{id:i+1, utcDate, status:'TIMED', homeTeam:team(home), awayTeam:team(away)}};
  });
  let firstUnavailable = 0, previousTime = -Infinity;
  const rows = [];
  for (const game of prepared) {
    const {time, target, season} = game;
    if (time < previousTime) throw new Error('Non-chronological fixtures');
    previousTime = time;
    const now = time - plan.hoursBeforeKickoff*hour;
    const cutoff = dateOnly ? time - plan.dateOnlyMinimumGapDays*day : now - plan.finishSafetyHours*hour;
    while (firstUnavailable < prepared.length && prepared[firstUnavailable].time <= cutoff) {
      const past = prepared[firstUnavailable++];
      const [home, away] = past.result;
      if (!seasons.has(past.season)) seasons.set(past.season, []);
      seasons.get(past.season).push({...past.target, status:'FINISHED', score:{duration:'REGULAR', fullTime:{home,away}}});
      labels.set(past.target.id,events(home,away));
    }
    const current = seasons.get(season) || [], previous = seasons.get(season-1) || [];
    let f;
    try {
      f = frozenV1Forecast(current, previous, target, season, now);
    } catch (error) {
      rows.push({id:target.id, reason:reason(error,current.concat(previous),target)});
      continue;
    }
    const latest = Math.max(...f.inputs.map(g => Date.parse(g.utcDate)));
    if (f.modelVersion !== plan.modelVersion || f.parameters.finishSafetyHours !== plan.finishSafetyHours ||
        latest > cutoff || f.inputs.some(g => g.id >= target.id) || f.inputs.length !== current.length+previous.length)
      throw new Error('Version or history cutoff violated');
    const result = {id:target.id, v1:f.probabilities, base:f.baseline, n:f.inputs.length,
      latest:f.inputs.reduce((id,g) => Math.max(id,g.id),0)};
    if (target.utcDate.slice(0,10) >= plan.stability[0])
      result.secondary = assess(f,labels,time,game);
    rows.push(result);
  }
  return {eventIds, rows};
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  const {games,dateOnly} = JSON.parse(readFileSync(0,'utf8'));
  process.stdout.write(JSON.stringify(replay(games,{dateOnly})));
}
