import {MODEL} from './v2-evidence.js';

export const API = 'https://footpredict-api.wzjp5747md.workers.dev';
let packet = null;
let receivedAt = 0;
let pending = null;

export function peekQuality() { return packet; }

const count = n => Number.isSafeInteger(n) && n >= 0;
function validPeriod(period) {
  if (!period) return false;
  const {numerator, denominator, verified, ties, accuracy} = period;
  return [numerator, denominator, verified, ties].every(count) &&
    numerator <= denominator && denominator + ties === verified &&
    (denominator === 0 ? accuracy === null : Number.isFinite(accuracy) &&
      accuracy >= 0 && accuracy <= 1 && Math.abs(accuracy - numerator / denominator) < 1e-12);
}

// A lagging Worker can still serve the research reports. Never reconstruct
// home-page counts from those paired cohorts or the capped fixtures arrays.
export function publicAccuracyView(data) {
  const a = data?.publicAccuracy;
  if (data?.schemaVersion !== 1 || a?.schemaVersion !== 1 || a.modelVersion !== MODEL ||
      data.cohorts?.v1?.modelVersion !== MODEL || a.asOf !== data.generatedAt ||
      Date.parse(a.asOf) - Date.parse(a.from30Days) !== 30 * 86400000 ||
      !count(a.conflictingFixtures) || !validPeriod(a.last30Days) || !validPeriod(a.lifetime)) return null;
  const recent = a.last30Days, all = a.lifetime;
  if (recent.numerator > all.numerator || recent.ties > all.ties ||
      recent.denominator - recent.numerator > all.denominator - all.numerator) return null;
  return a;
}

export async function loadQuality({refresh = false} = {}) {
  if (pending) return pending;
  if (!refresh && packet && Date.now() - receivedAt < 5 * 60000) return packet;
  pending = (async () => {
    const response = await fetch(API + '/v1/quality', {
      cache: 'no-store', credentials: 'omit', signal: AbortSignal.timeout(20000)
    });
    if (!response.ok) throw new Error('HTTP ' + response.status);
    const data = await response.json();
    if (data.schemaVersion !== 1 || !Number.isFinite(Date.parse(data.generatedAt)) ||
        !data.cohorts?.v1 || !data.cohorts?.v2 || !data.paired ||
        !Array.isArray(data.fixtures) || data.fixtureScope?.returned !== data.fixtures.length)
      throw new Error('Неполный отчёт о качестве');
    packet = data;
    receivedAt = Date.now();
    window.dispatchEvent(new CustomEvent('footpredict:quality-loaded', {detail: data}));
    return data;
  })().catch(error => {
    window.dispatchEvent(new CustomEvent('footpredict:quality-failed'));
    throw error;
  }).finally(() => { pending = null; });
  return pending;
}
