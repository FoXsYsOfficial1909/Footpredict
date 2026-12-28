"""Enforce the post-hoc, uniformly shortened target window independently of scores."""
from datetime import datetime, timedelta
import json

from research.league_audit.crosscheck import require
from . import PLAN, REPORT, between, digest, verified

OVERLAP_SHA = 'f0ee55766892cd78c28dda8b66e4714c5c4fed110c48c3ce66cebc989b4cf19a'
REVIEW = json.loads(verified(REPORT/'overlap.json', OVERLAP_SHA))
BOUNDS = REVIEW['bounds']
OBSERVED = REVIEW['observed']
REVIEWED = frozenset(OBSERVED['openLigaDBIds'])


def check_window(review):
    start, end = review['bounds']
    anchor = datetime.fromisoformat(review['latestKnownCheck'])
    first_allowed = anchor.date() + timedelta(days=review['gapCalendarDays'])
    require(review['postHoc'] and not review['independentConfirmation'] and
            review['originalSearch']==PLAN['laterSearch'] and review['gapCalendarDays']==4 and
            PLAN['periods']['oldTail'][1]<PLAN['laterSearch'][0]<start<end==PLAN['laterSearch'][1] and
            anchor.utcoffset()==timedelta(0) and first_allowed.isoformat()==start,
            'Unregistered late window')


def target(row):
    if not between(row,BOUNDS):
        return False
    require(row['id'] not in REVIEWED, 'Previously reviewed late target')
    return True


def audit_overlap(groups):
    """Input must be the six calendars after duplicates and disputed games are removed."""
    check_window(REVIEW)
    known = []
    records = {}
    for code,group in groups.items():
        rows = group['current']
        found = [r for r in rows if r['id'] in REVIEWED]
        require(all(r['league']==code==OBSERVED['league'] and
                    r['kickoff']<REVIEW['latestKnownCheck'] for r in found),
                'Unexpected competition or date in prior log')
        known.extend(found)
        before = [r for r in rows if between(r,PLAN['laterSearch'])]
        accepted = [r for r in before if target(r)]
        records[code] = dict(before=len(before), excluded=len(before)-len(accepted),
                             reviewed=sum(r['id'] in REVIEWED for r in before), targets=len(accepted),
                             targetSha256=digest(sorted(r['id'] for r in accepted)))
    require(sorted(r['id'] for r in known)==OBSERVED['openLigaDBIds'] and
            len(REVIEWED)==OBSERVED['currentSeasonInputs']+OBSERVED['currentSeasonTargets'] and
            OBSERVED['openLigaDBTarget'] in REVIEWED and OBSERVED['scoreConflicts']==0 and
            sum(r['reviewed'] for r in records.values())==OBSERVED['initialSearchOverlap'],
            'Previously reviewed fixture inventory changed')
    return records
