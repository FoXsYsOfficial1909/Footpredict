export function scoreQuality(probabilities,score){
  const actual=score.home>score.away?0:score.home===score.away?1:2;
  const max=Math.max(...probabilities),leaders=probabilities.map((p,i)=>Math.abs(p-max)<=1e-12?i:-1).filter(i=>i>=0);
  return {brier:probabilities.reduce((sum,p,i)=>sum+(p-Number(i===actual))**2,0),
    logLoss:-Math.log(Math.max(1e-12,probabilities[actual])),actual,actualProbability:probabilities[actual],
    top:leaders.length===1?leaders[0]:null,topProbability:max,correct:leaders.length===1?leaders[0]===actual:null};
}

// The only eligibility rule for a hit is a unique, unrounded 1X2 maximum.
// Probability losses still include every verified outcome, including ties.
export function summarizeOutcomes(scored){
  let numerator=0,denominator=0;
  for(const {metrics} of scored){
    if(typeof metrics.correct!=='boolean')continue;
    denominator++;
    numerator+=Number(metrics.correct);
  }
  return {verified:scored.length,numerator,denominator,ties:scored.length-denominator,
    accuracy:denominator?numerator/denominator:null};
}

export function summarizeQuality(records){
  const scored=records.filter(record=>record.metrics);
  const {verified,numerator,denominator,ties,accuracy}=summarizeOutcomes(scored);
  const average=key=>scored.length?scored.reduce((sum,row)=>sum+row.metrics[key],0)/scored.length:null;
  return {n:verified,brier:average('brier'),logLoss:average('logLoss'),
    correct:numerator,topEligible:denominator,ties,accuracy};
}
