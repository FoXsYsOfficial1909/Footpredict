"""Exhaustive calendar accounting and matched, non-promoting research scores."""
from collections import Counter
from math import isclose, log, fsum

from research.draw_calibration.metrics import evaluate
from . import (DESIGN, DIVISIONS, FD, MAX_LEAD, MIN_LEAD, MODEL, OL, OPEN, PLAN, PLAN_HASH, SERVER,
               check, digest, provider, seasons, timestamp, utc)
from .journal import CLOSE
from .study import in_scope


def status(match,now):
    if match.review:
        return 'excluded',sorted(match.review)[0]
    if match.missing:
        return 'missing','missing_from_calendar'
    if match.prediction:
        if match.result is not None:
            return 'scored',None
        return 'pending',match.pending
    lead = timestamp(match.game['kickoff'])-now
    if lead>MAX_LEAD:
        return 'future','window_not_open'
    if lead>=MIN_LEAD:
        return 'waiting',match.reason or 'no_timely_import_yet'
    return 'missed',match.reason or 'missed_registration_window'


def coverage(matches,now):
    rows = [m for m in matches if m.scoped]
    counts,reasons,reviews = Counter(),Counter(),Counter()
    for m in rows:
        state,reason = status(m,now)
        counts[state] += 1
        if reason:
            reasons[reason] += 1
        reviews.update(m.review)
    n = len(rows)
    registered = sum(m.prediction is not None for m in rows)
    in_window = sum(m.observed_in_window for m in rows)
    # Show how many observable, adjudicated outcomes were missed. This can
    # expose selection by availability without imputing predictions for them.
    known = [m for m in rows if m.result is not None and not m.review and not m.missing]
    missed = [m for m in known if not m.prediction]
    deadlines = [m for m in rows if m.game['kickoff'] and timestamp(m.game['kickoff'])-now<MIN_LEAD]
    check(n==sum(counts.values())==sum(reasons.values())+counts['scored'],'unbalanced_coverage')
    check(len(known)==len(missed)+counts['scored'],'unbalanced_results')
    return dict(observed=n,undated=sum(m.undated for m in matches),opportunities=in_window,
                registered=registered,registeredFraction=registered/n if n else None,
                scoredFraction=counts['scored']/n if n else None,
                pastDeadline=len(deadlines),pastDeadlineWithRegistration=sum(bool(m.prediction) for m in deadlines),
                verifiedOutcomes=len(known),unforecastedOutcomes=len(missed),
                unforecastedDraws=sum(m.result[0]==m.result[1] for m in missed),
                scoredOfVerified=counts['scored']/len(known) if known else None,
                states={k:counts[k] for k in ('future','waiting','missed','pending','missing','excluded','scored')},
                reasons=dict(reasons),allReviewFlags=dict(reviews))


def calendar_summary(cal):
    """Check the latest projection against a double round robin, never infer full provenance."""
    teams,legs = set(),set()
    for g in cal.rows.values():
        if g['homeId'] is not None and g['awayId'] is not None:
            teams.update((g['homeId'],g['awayId']))
            legs.add((g['homeId'],g['awayId']))
    missing = len(teams)*(len(teams)-1)-len(legs)
    absent = len(cal.ever-cal.rows.keys())
    issues = Counter(x for g in cal.rows.values() for x in g['issues'])
    outside = cal.unmatched-cal.ever
    if not cal.imports:
        state = 'no_calendar'
    elif not cal.rows:
        state = 'empty_calendar'
    elif cal.reconfirm:
        state = 'stale_calendar'
    elif issues or absent or outside or missing or len(legs)!=len(cal.rows):
        state = 'needs_review'
    else:
        state = 'structurally_consistent'
    return dict(state=state,imports=cal.imports,fresh=cal.fresh,stale=cal.stale,
                metadataTimes=cal.with_metadata,declaredTimes=cal.imports-cal.with_metadata,
                lastSeen=utc(cal.observed) if cal.observed else None,
                lastFresh=utc(cal.last_fresh) if cal.last_fresh else None,
                currentRows=len(cal.rows),currentTargets=sum(in_scope(g) for g in cal.rows.values()),
                peakFreshRows=cal.peak,unionRows=len(cal.ever),currentlyMissing=absent,
                removalEvents=cal.dropped,teams=len(teams),missingLegs=missing if teams else None,
                integrityFlags=dict(issues),unmatchedHistoryIds=len(outside),
                everUnmatchedHistoryIds=len(cal.unmatched),technicalErrors=dict(cal.errors))


def score_row(m):
    p = m.prediction
    home,away = m.result
    return dict(id=m.game['id'],league=DIVISIONS[m.code],kickoff=p['kickoff'],date=p['kickoff'][:10],
                actual=0 if home>away else 1 if home==away else 2,
                v1=p['models']['v1'],stored=p['models'],receipt=p['receipt'])


def check_scores(cohort,rows):
    """Audit arithmetic against the actual pre-match vectors, without refitting."""
    check(cohort['n']==len(rows),'cohort_changed')
    cohort['evidenceSha256'] = digest([(r['receipt'],r['id'],r['stored'],r['actual']) for r in rows])
    for method,stats in cohort['models'].items():
        p = [r['stored'][method] for r in rows]
        outcomes = [r['actual'] for r in rows]
        floor = DESIGN['probabilityFloor']
        losses = dict(
            brier=fsum((x-(i==y))**2 for q,y in zip(p,outcomes) for i,x in enumerate(q)),
            logLoss=-fsum(log(max(floor,q[y])) for q,y in zip(p,outcomes)),
            drawBrier=fsum(2*(q[1]-(y==1))**2 for q,y in zip(p,outcomes)),
            drawLogLoss=-fsum(log(max(floor,q[1] if y==1 else 1-q[1])) for q,y in zip(p,outcomes)))
        check(all(isclose(stats[k],v/len(rows),rel_tol=0,abs_tol=1e-11) for k,v in losses.items()),
              'stored_vector_score_mismatch')
        for j,name in enumerate(PLAN['order']):
            bins = DESIGN['bins']
            assigned = Counter((min(bins-1,int(q[j]*bins)),y==j) for q,y in zip(p,outcomes))
            for i,stats_bin in enumerate(stats['calibration'][name]['bins']):
                check((stats_bin['hits'],stats_bin['n']-stats_bin['hits'])==
                      (assigned[i,True],assigned[i,False]),'stored_reliability_mismatch')


def scores(groups):
    report = evaluate(groups,MODEL,PLAN['window'])
    rows = [r for code in sorted(groups) for r in groups[code]]
    for part,subset in [(report['total'],rows),*((report['byLeague'][k],v) for k,v in groups.items())]:
        check_scores(part['broad'],subset)
        check_scores(part['matched'],[r for r in subset if 'league' in r['stored']])
    return report


def summary(study):
    return dict(protocol=PLAN['protocol'],planSha256=PLAN_HASH,modelVersion=PLAN['model'],
                calibrationSha256=PLAN['chartsModelSha256'],createdAt=utc(study.created),
                lastRegistration=utc(study.at),asOf=utc(study.as_of),head=study.head,
                observations=study.seq,orphanBodies=study.orphan_count,originalsReplayed=study.replayed,
                trust='local-unattested',independent=False,automaticPromotion=False)


def trace(study,identity):
    """Private audit of one original registration, including subsequent vetoes."""
    code,separator,raw = identity.partition('/')
    check(separator and code in DIVISIONS and raw.isascii() and raw.isdigit(),'invalid_fixture_reference')
    m = study.get(code,int(raw))
    check(m and m.code==code and (m.scoped or m.undated),'fixture_not_found')
    state,reason = status(m,study.as_of)
    return dict(league=m.code,season=m.year,fixtureId=m.game['id'],firstSeen=utc(m.first_seen),
                initialKickoff=m.game['kickoff'],state=state,reason=reason,review=sorted(m.review),
                firstRegistration=m.prediction,verifiedScore=m.result if not m.review and not m.missing else None)


def report(study):
    now = study.as_of
    matches = sorted(study.matches.values(),key=lambda m:(m.code,m.game['kickoff'] or '',m.game['id']))
    all_counts = coverage(matches,now)
    calendars,by_league,groups = {},{},{}
    for code,division in DIVISIONS.items():
        local = [m for m in matches if m.code==code]
        for year in seasons(code):
            key = f'{code}/{year}'
            calendars[key] = calendar_summary(study.catalog[code,year])
            calendars[key]['coverage'] = coverage([m for m in local if m.year==year],now)
        by_league[code] = dict(provider=provider(code),division=division,**coverage(local,now))
        groups[division] = [score_row(m) for m in local if m.scoped and status(m,now)[0]=='scored']
    total = scores(groups)
    check(total['total']['broad']['n']==all_counts['states']['scored'],'inconsistent_total')
    providers = {}
    for source,leagues in [(FD,SERVER),(OL,OPEN)]:
        result = scores({division:groups[division] for division in leagues.values()})
        providers[source] = dict(coverage=coverage([m for m in matches if m.code in leagues],now),
                                 total=result['total'],halves=result['halves'],screen=result['screen'])
    structural = sum(v['state']=='structurally_consistent' for v in calendars.values())
    checks = total['screen']['checks']
    gates = dict(windowClosed=now>=CLOSE,allCalendarsConsistent=structural==len(calendars),
                 noUndated=all_counts['undated']==0,noOrphans=study.orphan_count==0,
                 registeredBeforeFirstDeadline=study.created<=timestamp(PLAN['window'][0]+'T00:00:00Z')-MIN_LEAD,
                 sampleSufficient=checks['sample'],
                 numericalCriteria=all(v for k,v in checks.items() if k!='independent'),
                 independentlyTimestamped=False,fullCalendarAudited=False)
    return dict(**summary(study),window=PLAN['window'],closeAt=PLAN['closeAt'],
                phase='closed' if now>=CLOSE else 'interim',primary=PLAN['primary'],
                descriptive=PLAN['descriptive'],required=DESIGN['minimum'],bootstrap=DESIGN['bootstrap'],
                expectedSeasonCalendars=len(calendars),consistentSeasonCalendars=structural,
                gates=gates,confirmed=False,decision='retain_poisson_v1',coverage=all_counts,
                calendars=calendars,coverageByLeague=by_league,byProvider=providers,paired=total)
