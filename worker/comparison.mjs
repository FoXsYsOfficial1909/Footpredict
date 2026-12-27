import {MODEL_RELEASE,releaseStatus,eligibleRecipe} from './model-release.mjs';
import {freezeBothScoreCandidate,summarizeGoalMarkets} from './goal-market-quality.mjs';
import {qualityWindows} from './quality-windows.mjs';
import {scoreQuality,summarizeQuality} from './metrics.mjs';
import {predictEnsemble} from './model-v2.mjs';
import {validateTrainingReport,verifyNightlyArtifact,NIGHTLY_MAX_AGE_HOURS,NIGHTLY_SETTINGS_SHA} from './nightly-model.mjs';

export const COMPARISON_PROTOCOL='paired-live-1';
export const NIGHTLY_COMPARISON_PROTOCOL='nightly-live-1';
const V1='poisson-1.0.0',V2='ensemble-v2-experimental-0.1';
const HOUR=3600000,DAY=24*HOUR,iso=t=>new Date(t).toISOString();
const parse=value=>typeof value==='string'?JSON.parse(value):value;
const valid=p=>Array.isArray(p)&&p.length===3&&p.every(v=>typeof v==='number'&&Number.isFinite(v)&&v>=0&&v<=1)&&Math.abs(p.reduce((a,b)=>a+b,0)-1)<1e-8;
const error=(status,message)=>Object.assign(new Error(message),{status});
const SERIES={
  [COMPARISON_PROTOCOL]:{predictions:'comparison_predictions',results:'comparison_results',keys:['v1','v2','base']},
  [NIGHTLY_COMPARISON_PROTOCOL]:{predictions:'nightly_predictions',results:'nightly_results',keys:['v1','v2','base','candidate'],nightly:true}
};
function series(protocol){if(!Object.hasOwn(SERIES,protocol))throw error(422,'Неизвестный протокол сравнения.');return SERIES[protocol];}
function policy(config){return {minimumHorizonHours:24,sharedRegistrationTime:true,newsUsedInProbabilities:false,automaticPromotion:false,
  ...(config.nightly?{candidateSelection:'latest_verified_at_first_registration',maximumTrainingAgeHours:NIGHTLY_MAX_AGE_HOURS,
    settingsSha256:NIGHTLY_SETTINGS_SHA,metricsScope:'nightly_refresh_procedure',
    promotionProtocol:MODEL_RELEASE.protocol}:{})};}
function validNightlySnapshot(model,savedAt){
  const generated=Date.parse(model?.trainingGeneratedAt),saved=Date.parse(savedAt),asOf=Date.parse(model?.asOf+'T00:00:00Z'),cutoff=Date.parse(model?.trainingCutoffExclusive+'T00:00:00Z');
  return !!model&&/^ensemble-candidate-\d{4}-\d{2}-\d{2}-[0-9a-f]{12}$/.test(model.modelVersion)&&model.modelVersion.startsWith('ensemble-candidate-'+model.asOf+'-')&&
    /^[0-9a-f]{64}$/.test(model.modelSha256)&&model.settingsSha256===NIGHTLY_SETTINGS_SHA&&
    Number.isFinite(generated)&&generated<=saved&&saved-generated<=NIGHTLY_MAX_AGE_HOURS*HOUR&&
    Number.isFinite(asOf)&&cutoff===asOf-DAY&&Date.parse(model.latestTrainingMatch+'T00:00:00Z')<cutoff;
}

export function comparisonSchema(protocol=COMPARISON_PROTOCOL){const config=series(protocol);return [
  `CREATE TABLE IF NOT EXISTS ${config.predictions} (
    fixture_id INTEGER PRIMARY KEY,kickoff_at TEXT NOT NULL,saved_at TEXT NOT NULL,protocol TEXT NOT NULL,payload TEXT NOT NULL)`,
  `CREATE TABLE IF NOT EXISTS ${config.results} (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,fixture_id INTEGER NOT NULL,checked_at TEXT NOT NULL,payload TEXT NOT NULL)`,
  `CREATE INDEX IF NOT EXISTS ${config.results}_fixture ON ${config.results}(fixture_id,seq DESC)`,
  `CREATE TABLE IF NOT EXISTS ${config.results}_checks (
    fixture_id INTEGER PRIMARY KEY,last_checked_at TEXT NOT NULL)`
];}

function upcoming(game,now){
  return game?.competition?.code==='PL'&&['TIMED','SCHEDULED'].includes(game.status)&&
    [game.id,game.homeTeam?.id,game.awayTeam?.id].every(n=>Number.isSafeInteger(n)&&n>0)&&
    game.homeTeam.id!==game.awayTeam.id&&Date.parse(game.utcDate)-now>=DAY;
}

export async function registerComparison(db,services,{fixtureId,kickoff},protocol=COMPARISON_PROTOCOL){
  const config=series(protocol);
  if(await db.prepare(`SELECT fixture_id FROM ${config.predictions} WHERE fixture_id=?1`).bind(fixtureId).first())return {complete:true,result:{fixtureId,reason:'already_registered'}};
  const now=services.now();
  if(Date.parse(kickoff)-now<DAY)return {complete:true,result:{fixtureId,reason:'prediction_window_closed'}};
  if(await services.budgetUsage('fd:minute:'+iso(now).slice(0,16))>2)return {nextAt:now+30*60000,result:{deferred:true,reason:'provider_minute_budget'}};
  const loaded=config.nightly?await services.loadNightly():null;
  const bundle=loaded?{...loaded,model:await verifyNightlyArtifact(loaded.report,loaded.modelJson,services.now())}:null;
  if(config.nightly&&!bundle)throw error(503,'Ночной кандидат пока недоступен.');
  const year=Number(kickoff.slice(0,4))-(Number(kickoff.slice(5,7))<7?1:0);
  const current=await services.upstream('fd',`/competitions/PL/matches?season=${year}`);
  if(!Array.isArray(current.data?.matches))throw error(502,'Нет календаря для совместной проверки.');
  const game=current.data.matches.find(g=>g.id===fixtureId);
  if(!upcoming(game,services.now()))return {complete:true,result:{fixtureId,reason:'fixture_not_eligible'}};
  const sources=[{path:`/competitions/PL/matches?season=${year}`,fetchedAt:current.fetchedAt}],notices=[];
  let previous=[];
  try{
    const old=await services.upstream('fd',`/competitions/PL/matches?season=${year-1}`,{ttl:3600});
    if(!Array.isArray(old.data?.matches))throw error(502,'Нет предыдущего сезона.');
    previous=old.data.matches;sources.push({path:`/competitions/PL/matches?season=${year-1}`,fetchedAt:old.fetchedAt});
  }catch(e){if(e.status!==403)throw e;notices.push('Предыдущий сезон недоступен по тарифу; v1 и база используют текущий.');}
  if(!services.predictV1)throw error(503,'Не подключён расчёт v1 для совместной проверки.');
  const v1=services.predictV1(current.data.matches,previous,game,year);
  const v2=services.predictCandidate(game.homeTeam.name,game.awayTeam.name,game.utcDate);
  const nightly=bundle?predictEnsemble(bundle.model,game.homeTeam.name,game.awayTeam.name,game.utcDate):null;
  if(v1.modelVersion!==V1||v2.modelVersion!==V2)throw error(422,'Версии моделей не совпадают с протоколом совместной проверки.');
  const final=await services.upstream('fd','/matches/'+fixtureId,{fresh:true});
  sources.push({path:'/matches/'+fixtureId,fetchedAt:final.fetchedAt});
  const savedAt=iso(services.now()),g=final.data;
  if(!upcoming(g,services.now())||g.id!==game.id||g.utcDate!==game.utcDate||g.homeTeam.id!==game.homeTeam.id||g.awayTeam.id!==game.awayTeam.id)
    throw error(409,'Матч изменился во время совместного расчёта.');
  if(![v1.probabilities,v2.probabilities,v1.baseline].every(valid))throw error(422,'Некорректные вероятности совместной проверки.');
  if(bundle){
    validateTrainingReport(bundle.report,Date.parse(savedAt));
    if(!valid(nightly.probabilities))throw error(422,'Некорректные вероятности ночного кандидата.');
    if([bundle.reportFetchedAt,bundle.modelFetchedAt].some(t=>!Number.isFinite(Date.parse(t))||Date.parse(t)>Date.parse(savedAt)))
      throw error(422,'Не подтверждено время получения ночного кандидата.');
  }
  if(!Array.isArray(v1.inputs)||v1.inputs.some(g=>g.id===fixtureId||!Number.isFinite(Date.parse(g.utcDate))||Date.parse(g.utcDate)>Date.parse(savedAt)-4*HOUR))
    throw error(422,'Входы v1 нарушают предматчевый срез.');
  if(sources.some(s=>!Number.isFinite(Date.parse(s.fetchedAt))||Date.parse(s.fetchedAt)>Date.parse(savedAt)))throw error(502,'Не подтверждено время источника.');
  if(!Number.isFinite(Date.parse(v2.asOf+'T00:00:00Z'))||Date.parse(v2.asOf+'T00:00:00Z')>Date.parse(savedAt))throw error(422,'Не подтверждён срез обучения v2.');
  const packet={schemaVersion:1,protocol,market:'1X2_REGULATION',fixtureId,kickoff:g.utcDate,savedAt,
    home:g.homeTeam.name,away:g.awayTeam.name,homeId:g.homeTeam.id,awayId:g.awayTeam.id,league:'PL',year,
    models:{v1:{modelVersion:v1.modelVersion,probabilities:v1.probabilities},
      v2:{modelVersion:v2.modelVersion,probabilities:v2.probabilities,trainingCutoff:v2.asOf,unseenTeams:v2.unseenTeams||[]},
      base:{modelVersion:'league-frequencies-v1',probabilities:v1.baseline},
      ...(bundle?{candidate:{modelVersion:nightly.modelVersion,probabilities:nightly.probabilities,asOf:bundle.report.asOf,
        trainingCutoffExclusive:bundle.report.trainingCutoffExclusive,latestTrainingMatch:bundle.report.latestTrainingMatch,
        trainingGeneratedAt:bundle.report.generatedAt,modelSha256:bundle.report.modelSha256,settingsSha256:bundle.report.settingsSha256,
        dataSha256:bundle.report.dataSha256,codeSha256:bundle.report.codeSha256,sourceCommit:bundle.report.sourceCommit,
        trainingRunId:bundle.report.runId,unseenTeams:nightly.unseenTeams}}:{})},
    inputs:v1.inputs,stats:v1.stats,parameters:v1.parameters,sources,notices,
    ...(config.nightly&&v1.goalMarkets?{goalMarkets:freezeBothScoreCandidate(v1.goalMarkets,savedAt)}:{}),
    ...(bundle?{candidateArtifact:{modelJson:bundle.modelJson,modelSha256:bundle.report.modelSha256,trainingReport:bundle.report,
      modelUrl:bundle.modelUrl,modelFetchedAt:bundle.modelFetchedAt,reportUrl:bundle.reportUrl,reportFetchedAt:bundle.reportFetchedAt}}:{}),
    policy:policy(config)};
  if(config.nightly && eligibleRecipe(packet.models.candidate) && services.publishedModel)
    packet.primaryModel=await services.publishedModel(packet.models.candidate);
  if(!upcoming(g,services.now()))throw error(409,'Закрылось время регистрации совместного прогноза.');
  const payload=JSON.stringify(packet);
  if(payload.length>200000)throw error(422,'Снимок совместного расчёта слишком большой.');
  // One row freezes the entire comparison atomically. SQL-time guard prevents a
  // slow or terminated worker from committing inside the 24-hour deadline.
  const inserted=await db.prepare(`INSERT INTO ${config.predictions} (fixture_id,kickoff_at,saved_at,protocol,payload)
    SELECT ?1,?2,?3,?4,?5 WHERE unixepoch('now')<?6 ON CONFLICT(fixture_id) DO NOTHING`)
    .bind(fixtureId,g.utcDate,savedAt,protocol,payload,Math.floor((Date.parse(g.utcDate)-DAY)/1000)).run();
  return {complete:true,result:{fixtureId,registered:inserted.meta.changes>0,savedAt,protocol,
    ...(bundle?{candidateVersion:nightly.modelVersion,modelSha256:bundle.report.modelSha256}:{})}};
}

export function observeComparison(packet,game,checkedAt){
  const base={checkedAt,kickoff:game?.utcDate||null,provider:'football-data.org',providerStatus:game?.status};
  if(!game||game.id!==packet.fixtureId||game.homeTeam?.id!==packet.homeId||game.awayTeam?.id!==packet.awayId||game.utcDate!==packet.kickoff||
    Date.parse(packet.kickoff)-Date.parse(packet.savedAt)<DAY)return {...base,status:'review_required',reason:'fixture_identity_or_time_changed'};
  if(game.status==='CANCELLED')return {...base,status:'cancelled'};
  if(game.status!=='FINISHED')return {...base,status:game.status==='POSTPONED'?'postponed':'pending'};
  const score=game.score?.duration==='REGULAR'?game.score.fullTime:game.score?.regularTime;
  if(!score||![score.home,score.away].every(v=>Number.isInteger(v)&&v>=0)||Date.parse(checkedAt)<Date.parse(packet.kickoff)+4*HOUR)
    return {...base,status:'review_required',reason:'unverified_regular_time_score'};
  return {...base,status:'settled',score};
}

export async function settleComparisons(db,services,protocol=COMPARISON_PROTOCOL){
  const now=services.now(),config=series(protocol);
  const rows=await db.prepare(`WITH checks AS (
    SELECT p.fixture_id,p.payload,p.kickoff_at,r.payload AS latest,
      COALESCE(c.last_checked_at,r.checked_at,'') AS last_checked,
      COALESCE(json_extract(r.payload,'$.status'),'pending')='pending' AS pending
    FROM ${config.predictions} p
    LEFT JOIN ${config.results} r ON r.seq=(
      SELECT seq FROM ${config.results} WHERE fixture_id=p.fixture_id ORDER BY seq DESC LIMIT 1)
    LEFT JOIN ${config.results}_checks c ON c.fixture_id=p.fixture_id
    WHERE p.kickoff_at<=?1 AND p.kickoff_at>=?2
  )
  SELECT fixture_id,payload,latest FROM checks
  WHERE last_checked<=CASE WHEN pending THEN ?3 ELSE ?4 END
  ORDER BY pending DESC,last_checked,kickoff_at,fixture_id LIMIT 20`)
    .bind(iso(now-4*HOUR),iso(now-30*DAY),iso(now-2*HOUR),iso(now-DAY)).all();
  if(!rows.results.length)return {selected:0,checked:0};
  const seasons=new Map(),fixtureIds=[],observations=[];
  for(const row of rows.results){
    const packet=parse(row.payload);
    if(!seasons.has(packet.year))seasons.set(packet.year,await services.upstream('fd',`/competitions/PL/matches?season=${packet.year}`));
    const source=seasons.get(packet.year);
    if(!Array.isArray(source.data?.matches))throw error(502,'Нет массива результатов совместной проверки.');
    const game=source.data.matches.find(g=>g.id===packet.fixtureId);
    const observation=observeComparison(packet,game,source.fetchedAt),before=parse(row.latest);
    const state={...observation};delete state.checkedAt;
    const old=before?{...before}:null;if(old)delete old.checkedAt;
    if(JSON.stringify(state)!==JSON.stringify(old))observations.push({fixtureId:row.fixture_id,observation});
    fixtureIds.push(row.fixture_id);
  }
  // Record successful checks even when the score is unchanged, without
  // adding result versions or changing the time a score became known.
  const writes=[];
  if(observations.length)writes.push(db.prepare(`INSERT INTO ${config.results} (fixture_id,checked_at,payload)
    SELECT json_extract(value,'$.fixtureId'),json_extract(value,'$.observation.checkedAt'),json_extract(value,'$.observation')
    FROM json_each(?1)`).bind(JSON.stringify(observations)));
  writes.push(db.prepare(`INSERT INTO ${config.results}_checks (fixture_id,last_checked_at)
    SELECT value,?2 FROM json_each(?1) WHERE true
    ON CONFLICT(fixture_id) DO UPDATE SET last_checked_at=MAX(last_checked_at,excluded.last_checked_at)`)
    .bind(JSON.stringify(fixtureIds),iso(now)));
  await db.batch(writes);
  return {selected:rows.results.length,checked:fixtureIds.length};
}

export async function comparisonReport(db,now=Date.now(),protocol=COMPARISON_PROTOCOL,{paused=false,includeRelease=false,onV1}={}){
  const config=series(protocol);
  const exists=await db.prepare("SELECT name FROM sqlite_master WHERE type='table' AND name=?1").bind(config.predictions).first();
  const records=exists?(await db.prepare(`SELECT fixture_id,kickoff_at,saved_at,protocol,
    ${onV1?`CASE WHEN json_extract(payload,'$.schemaVersion')=1 AND json_extract(payload,'$.protocol')=p.protocol
      AND json_extract(payload,'$.fixtureId')=p.fixture_id AND json_extract(payload,'$.market')='1X2_REGULATION'
      AND json_extract(payload,'$.kickoff')=p.kickoff_at AND json_extract(payload,'$.savedAt')=p.saved_at
      THEN 1 ELSE 0 END AS snapshot_verified,`:''}
    json_extract(payload,'$.home') AS home,json_extract(payload,'$.away') AS away,
    json_extract(payload,'$.stats') AS stats,json_extract(payload,'$.year') AS year,json_extract(payload,'$.models') AS models,json_extract(payload,'$.league') AS league,
    ${config.nightly&&includeRelease?"json_extract(payload,'$.goalMarkets') AS goal_markets,":""}
    json_extract(payload,'$.primaryModel') AS primary_model,json_extract(payload,'$.homeId') AS home_id,json_extract(payload,'$.awayId') AS away_id,
    (SELECT payload FROM ${config.results} WHERE fixture_id=p.fixture_id AND checked_at<=?2 ORDER BY seq DESC LIMIT 1) AS latest
    FROM ${config.predictions} p WHERE protocol=?1 AND saved_at<=?2 ORDER BY kickoff_at DESC,fixture_id DESC`).bind(protocol,iso(now)).all()).results:[];
  const totals={registered:records.length,pending:0,settled:0,review:0,excluded:0},scored=Object.fromEntries(config.keys.map(k=>[k,[]])),versions=new Map();
  const fixtures=[],windowRows=[],releaseRows=[],goalRows=[];
  for(const row of records){
    const models=parse(row.models),latest=parse(row.latest)||{status:'pending'};
    // Stream only the v1 projection into the public audit before any paired
    // model checks or response limits. No second D1 scan or extra API payload.
    if(onV1 && row.snapshot_verified===1 && row.league==='PL' && models?.v1?.modelVersion===V1)
      onV1(row,models.v1,latest);
    let state=latest.status==='settled'?'settled':latest.status==='pending'?'pending':'review';
    if(!config.keys.every(key=>valid(models?.[key]?.probabilities))||models.v1.modelVersion!==V1||models.v2.modelVersion!==V2||
      (config.nightly&&!validNightlySnapshot(models.candidate,row.saved_at))||
      !Number.isFinite(Date.parse(row.kickoff_at))||!Number.isFinite(Date.parse(row.saved_at))||Date.parse(row.kickoff_at)-Date.parse(row.saved_at)<DAY||Date.parse(row.saved_at)>now)state='excluded';
    if(state==='settled'&&(!latest.score||![latest.score.home,latest.score.away].every(n=>Number.isInteger(n)&&n>=0&&n<=30)||
      !Number.isFinite(Date.parse(latest.checkedAt))||Date.parse(latest.checkedAt)<Date.parse(row.kickoff_at)+4*HOUR||Date.parse(latest.checkedAt)>now))state='excluded';
    totals[state]++;
    if(state==='settled')for(const key of Object.keys(scored))scored[key].push({metrics:scoreQuality(models[key].probabilities,latest.score)});
    if(config.nightly){
      const candidate=models?.candidate,id=(candidate?.modelVersion||'invalid')+':'+(candidate?.modelSha256||'invalid');
      if(!versions.has(id))versions.set(id,{modelVersion:candidate?.modelVersion||null,modelSha256:candidate?.modelSha256||null,
        trainingCutoffExclusive:candidate?.trainingCutoffExclusive||null,trainingGeneratedAt:candidate?.trainingGeneratedAt||null,
        totals:{registered:0,pending:0,settled:0,review:0,excluded:0},scored:Object.fromEntries(config.keys.map(k=>[k,[]]))});
      const version=versions.get(id);version.totals.registered++;version.totals[state]++;
      if(state==='settled')for(const key of config.keys)version.scored[key].push({metrics:scoreQuality(models[key].probabilities,latest.score)});
    }
    if(config.nightly&&includeRelease){
      const matchesResult=latest.kickoff===row.kickoff_at&&latest.providerStatus==='FINISHED';
      goalRows.push({forecast:parse(row.goal_markets),state:state==='settled'&&!matchesResult?'review':state,
        result:latest.score,savedAt:row.saved_at});
      windowRows.push({kickoff:row.kickoff_at,league:row.league||'PL',state,score:latest.score,
        models:{v1:models?.v1?.probabilities,candidate:models?.candidate?.probabilities,base:models?.base?.probabilities}});
      releaseRows.push({fixtureId:row.fixture_id,kickoff:row.kickoff_at,savedAt:row.saved_at,state,models,league:row.league,
        season:row.year,checkedAt:latest.checkedAt,observedKickoff:latest.kickoff,score:latest.score});
    }
    if(fixtures.length<100)fixtures.push({fixtureId:row.fixture_id,league:row.league,homeId:row.home_id,awayId:row.away_id,year:row.year,stats:parse(row.stats)||null,
      primaryModel:config.nightly&&state!=='excluded'&&row.primary_model==='candidate'&&eligibleRecipe(models?.candidate)?'candidate':'v1',home:row.home,away:row.away,kickoff:row.kickoff_at,savedAt:row.saved_at,state,models,latest});
  }
  return {protocol,generatedAt:iso(now),status:exists?'active':'not_started',totals,
    models:Object.fromEntries(Object.entries(scored).map(([key,rows])=>[key,summarizeQuality(rows)])),fixtures,
    fixtureScope:{total:records.length,returned:fixtures.length,limit:100},
    ...(config.nightly?{versions:[...versions.values()].map(({scored,...version})=>({...version,
      models:Object.fromEntries(Object.entries(scored).map(([key,rows])=>[key,summarizeQuality(rows)]))}))}:{}),
    ...(config.nightly&&includeRelease?{goalMarkets:summarizeGoalMarkets(goalRows,{includeBothScoreTrial:true}),windows:qualityWindows(windowRows,['v1','candidate','base'],now),release:await releaseStatus(db,releaseRows,now,paused)}:{}),
    policy:policy(config)};
}

export async function comparisonEvidence(db,fixtureId,protocol=COMPARISON_PROTOCOL){
  const config=series(protocol);
  const exists=await db.prepare("SELECT name FROM sqlite_master WHERE type='table' AND name=?1").bind(config.predictions).first();
  const row=exists?await db.prepare(`SELECT payload FROM ${config.predictions} WHERE fixture_id=?1`).bind(fixtureId).first():null;
  if(!row)throw error(404,'Для этого матча ещё нет совместного прогноза.');
  return parse(row.payload);
}
