"""Reconstruct the score-conflict exclusion set of PR #5, before any fit."""
import argparse
from collections import Counter
import gzip
import json
from pathlib import Path

from research.league_audit.agreement import compare, filtered, NAMES_FILE, NAMES_SHA
from research.league_audit.replay import SOURCES, read_manifest, write_gzip
from research.league_audit.report import write_json
from . import BASE, PLAN, PLAN_SHA, between, check_dates, digest, fixture_hash, verified


def reference():
    return json.loads(verified(BASE/'source-check.json', PLAN['conflictsSha256']))


def load_archives(charts, openfootball):
    original = {'charts': SOURCES['charts'][0](charts), 'openfootball': SOURCES['openfootball'][0](openfootball)}
    matches, removed = compare(original, json.loads(verified(NAMES_FILE, NAMES_SHA)))
    if matches != reference()['divisions']:
        raise ValueError('Conflict identities changed since PR #5')
    return original, removed


def check_rows(source, groups):
    prior = reference()[source]
    rows = [r for code in sorted(groups) for r in groups[code]]
    check_dates(rows)
    if any(r['league']!=code or ('v1' in r)==('reason' in r) or ('v1' in r)!=('actual' in r)
           for code,group in groups.items() for r in group):
        raise ValueError('Mislabeled historical fixture')
    valid = [r for r in rows if 'v1' in r]
    if (len(rows) != prior['accepted'] or len(valid) != prior['replayed']
            or len(set((r['league'], r['id']) for r in rows)) != len(rows)):
        raise ValueError('Wrong population')
    if any(r['date'] >= PLAN['periods']['oldTail'][1] for r in rows):
        raise ValueError('Later matches in previously seen data')
    for period, old in [('stability','stability'), ('oldHoldout','holdout'), ('oldTail','later')]:
        population = [r for r in valid if between(r, PLAN['periods'][period])]
        check = prior['periods'][old]['eligible']
        if len(population) != check['n'] or fixture_hash(population) != check['fixtureSha256']:
            raise ValueError('Evaluation fixture set changed: ' + source + '.' + period)
    return dict(results=len(rows), forecasts=len(valid), leagues=len(groups),
                unavailable=dict(Counter(r['reason'] for r in rows if 'v1' not in r)),
                firstDate=min(r['date'] for r in rows), lastDate=max(r['date'] for r in rows),
                fixtureSha256=fixture_hash(valid))


def prepare(charts, openfootball, replay, output):
    original, removed = load_archives(charts, openfootball)
    output.mkdir(parents=True, exist_ok=True)
    inventory = dict(planSha256=PLAN_SHA, sources={})
    for source, leagues in original.items():
        manifest = read_manifest(source, replay/source)
        pinned = json.loads((BASE/source/'coverage.json').read_bytes())
        if manifest != pinned:
            raise ValueError('Unverified replay manifest')
        # Recompute affected histories through the original Worker entry point.
        # Only unchanged, checksum-verified leagues come from the earlier replay.
        full, _ = filtered(source, leagues, removed[source], replay/source)
        groups = {code: [{k:r[k] for k in ('league','date','kickoff','id','actual','v1','reason') if k in r}
                         for r in rows] for code, rows in full.items()}
        info = check_rows(source, groups)
        info.update(conflicts={k:len(v) for k,v in removed[source].items() if v},
                    manifestSha256=digest(pinned), rowsSha256=write_gzip(output/(source+'.json.gz'), groups))
        inventory['sources'][source] = info
        print(source, info['results'], info['forecasts'], 'verified', flush=True)
        del full, groups
    write_json(output/'inventory.json', inventory)


def read_groups(source, path):
    inventory = json.loads((path/'inventory.json').read_bytes())
    if inventory['planSha256'] != PLAN_SHA:
        raise ValueError('Wrong draw plan')
    info = inventory['sources'][source]
    raw = verified(path/(source+'.json.gz'), info['rowsSha256'])
    groups = json.loads(gzip.decompress(raw))
    if any(v != info[k] for k,v in check_rows(source, groups).items()):
        raise ValueError('Unverified feature set')
    return groups


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('charts','openfootball','replay','output'):
        parser.add_argument('--'+key, type=Path, required=True)
    prepare(**vars(parser.parse_args()))
