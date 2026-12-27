"""Independent numerical cross-check of every forecast against the pinned input files.

This is verification code only. The official replay always uses the Worker.
"""
import argparse
from collections import Counter
from datetime import datetime
import math
from pathlib import Path

import numpy as np

from . import PLAN
from .replay import SOURCES, read_manifest, read_league


def require(condition, message):
    if not condition:
        raise ValueError(message)


def same(a, b, message):
    x, y = np.asarray(a), np.asarray(b)
    require(x.shape == y.shape and (np.abs(x-y) < 1e-10).all(), message)


def event_indicators(h, a, ids):
    # Independent, integer-threshold definitions for every event on the card.
    values = {'home':h > a, 'draw':h == a, 'away':h < a, 'home-draw':h >= a, 'away-draw':h <= a,
              'not-draw':h != a, 'both-yes':np.minimum(h,a) > 0, 'both-no':np.minimum(h,a) == 0}
    for prefix, goals, count in [('total', h+a, 4), ('home-total',h,3), ('away-total',a,3)]:
        for minimum in range(1,count+1):
            values[f'{prefix}-over-{minimum-.5}'] = goals >= minimum
            values[f'{prefix}-under-{minimum-.5}'] = goals < minimum
    for prefix, difference in [('home',h-a), ('away',a-h)]:
        for minimum in [-1,0,1,2]:
            values[f'{prefix}-handicap-{.5-minimum}'] = difference >= minimum
    require(set(values) == set(ids) and len(values) == len(ids), 'Unexpected card definitions')
    return np.stack([values[k] for k in ids], axis=-1).astype(float)


AXIS = np.arange(21)
HOME, AWAY = (x.ravel() for x in np.meshgrid(AXIS, AXIS, indexing='ij'))
OUTCOMES = np.stack([HOME > AWAY, HOME == AWAY, HOME < AWAY], axis=1).astype(float)
LOG_FACTORIAL = np.array([math.lgamma(i+1) for i in AXIS])


def distribution(goals):
    rates = np.asarray(goals)[:,None]
    p = np.exp(AXIS*np.log(rates)-rates-LOG_FACTORIAL)
    grid = np.outer(*p).ravel()
    return grid / grid.sum()


def check_score(grid, game, summary):
    probability = grid[(HOME == game.home_goals) & (AWAY == game.away_goals)].sum()
    same(summary['brier'], 1-2*probability+np.dot(grid,grid), 'Score Brier')
    same(summary['logloss'], -math.log(max(1e-12, probability)), 'Score log loss')
    same(summary['topP'], grid.max(), 'Top score mass')
    modes = np.flatnonzero(grid.max()-grid <= 1e-12)
    hit = int(grid.max()-probability <= 1e-12) if len(modes) == 1 else None
    require(summary['topHit'] == hit, 'Score mode ambiguity')


def check_league(games, rows, ids, date_only):
    # Integer seconds preserve the inclusive 28-hour cutoff. Local match dates
    # for OpenFootball instead have a whole-day embargo and day-granular ages.
    zero = datetime(1970,1,1).date()
    clocks = np.array([(g.day-zero).days*86400 if date_only else int(datetime.fromisoformat(g.kickoff).timestamp())
                       for g in games], dtype=np.int64)
    season = np.array([g.season for g in games])
    home, away = (np.array([getattr(g,key) for g in games]) for key in ('home','away'))
    hg, ag = (np.array([getattr(g,key) for g in games]) for key in ('home_goals','away_goals'))
    labels = event_indicators(hg,ag,ids)
    grid_events = event_indicators(HOME,AWAY,ids)
    outcomes = np.eye(3)[np.where(hg > ag,0,np.where(hg == ag,1,2))]
    counts = Counter()
    for i,(g,r) in enumerate(zip(games, rows, strict=True)):
        require(r['id']==i+1 and r['date']==g.day.isoformat() and r['kickoff']==g.kickoff, 'Fixture identity')
        past = clocks <= clocks[i] - (96 if date_only else 28)*3600
        allowed = past & ((season==g.season) | (season==g.season-1))
        home_mask, away_mask = allowed & (home==g.home), allowed & (away==g.away)
        size = int(allowed.sum())
        low_h, low_a = home_mask.sum()<2, away_mask.sum()<2
        reason = ('league_under_15' if size<15 else 'both_sides_under_2' if low_h and low_a
                  else 'home_under_2' if low_h else 'away_under_2' if low_a else None)
        if reason:
            require(r.get('reason')==reason and 'v1' not in r, 'Coverage disagreement')
            counts[reason] += 1
            continue
        weights = np.exp2((clocks-clocks[i])/(86400*120)) * np.where(season==g.season, 1.,.35) * allowed
        mass = weights.sum()
        require(mass >= .01, 'Unanticipated low sample weight')
        lh, la = np.dot(weights,hg)/mass, np.dot(weights,ag)/mass
        require(min(lh,la) >= .25, 'Unanticipated low league mean')
        require(r['n']==size and r['latest']==np.flatnonzero(allowed)[-1]+1, 'Wrong historical population')
        require(g.outcome==r['actual'] and r['result']==[g.home_goals,g.away_goals], 'Incorrect label')
        same(r['base'], (1+weights@outcomes)/(mass+3), 'League outcome baseline')

        def rate(goals, mean):
            h = (weights[home_mask]@goals[home_mask]+5*mean)/(weights[home_mask].sum()+5)
            a = (weights[away_mask]@goals[away_mask]+5*mean)/(weights[away_mask].sum()+5)
            return min(5.,max(.05,h*a/mean))

        goals = [rate(hg,lh),rate(ag,la)]
        grid = distribution(goals)
        same(r['v1'], grid@OUTCOMES, 'Worker probabilities')
        counts['v1'] += 1
        if r['date']<PLAN['stability'][0]:
            continue
        days = clocks[i]//86400-clocks//86400
        learned = past & (days <= 1095)
        if learned.sum() >= 100:
            require(r['learnedTraining']==learned.sum() and r['learnedLatest']==np.flatnonzero(learned)[-1]+1,
                    'Wrong LearnedPoisson training cutoff')
        else:
            require(r.get('learnedReason')=='learned_under_100' and 'learned' not in r, 'LearnedPoisson coverage')
        m = r['secondary']
        same(m['goals'],goals,'Goal expectation')
        same(m['baseGoals'],[lh,la],'League goal means')
        same(m['observed'],labels[i],'Observed events')
        same(m['baseBinary'], (1+weights@labels)/(mass+2), 'Binary event baseline')
        same(m['binary'],grid@grid_events,'Card probabilities')
        check_score(grid,g,m['score'])
        check_score(distribution([lh,la]),g,m['baseScore'])
        counts['secondary'] += 1
    return counts


def check(source, root, replay):
    loader, mapping = SOURCES[source]
    original = loader(root)
    directory = replay/source
    manifest = read_manifest(source, directory)
    require(original.keys() == manifest['leagues'].keys(), 'Incomplete league set')
    totals = Counter()
    for code,league in original.items():
        info = manifest['leagues'][code]
        require(info == dict(league.describe(mapping), replaySha256=info['replaySha256']), 'Source identity')
        rows = read_league(directory, code, info)
        totals.update(check_league(league.results, rows, manifest['eventIds'], source=='openfootball'))
    print(source, len(original), 'leagues verified', dict(totals))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', choices=SOURCES, required=True)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--replay', type=Path, required=True)
    args = parser.parse_args()
    check(args.source, args.root, args.replay)
