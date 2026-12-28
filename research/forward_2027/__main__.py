"""Local prospective check. Reads files only. Never downloads, publishes, or sets a test clock."""
import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys

from . import DIVISIONS, SERVER, check, checksum, timestamp, utc
from . import journal
from .forecasts import history_pages, server_record
from .report import report, summary, trace
from .sources import calendar, source_time
from .study import ERRORS, failure, in_scope, unique_games


def inspect(code,year,observed,raw,pages):
    """Read-only format checks. Do not write predictions or evaluate past outcomes."""
    check(observed<=journal.clock(),'future_calendar')
    check(not pages or code in SERVER,'history_for_local_league')
    data = calendar(raw,code,year,observed)
    rows = dict(unique_games(data['games'],observed))
    counts = Counter()
    for identity,items in history_pages(pages).items():
        for item in items:
            p = item['prediction']
            if p.get('league')!=code or p.get('year')!=year:
                counts['other_calendar'] += 1
            elif identity not in rows:
                counts['missing_in_calendar'] += 1
            elif len(items)>1:
                counts['multiple_records'] += 1
            else:
                try:
                    check(timestamp(p['savedAt'])<=journal.clock(),'future_prediction')
                    server_record(p,rows[identity],code,year,timestamp(p['savedAt']))
                    counts['schema_and_replay_ok'] += 1
                except (ValueError,KeyError,TypeError,ArithmeticError,AttributeError,IndexError) as exc:
                    reason = str(exc) if type(exc) is ValueError else ''
                    counts[reason if reason.isidentifier() else 'invalid_server_record'] += 1
    return dict(mode='read-only-format-check',registrations=0,league=code,season=year,
                observedAt=utc(observed),calendarSha256=data['calendarSha256'],
                rows=len(data['games']),unique=len(rows),datedTargets=sum(in_scope(g) for g in rows.values()),
                issues=dict(Counter(reason for g in rows.values() for reason in g['issues'])),
                historyByRecord=dict(counts))


def parser():
    cli = argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    sub = cli.add_subparsers(dest='command',required=True)
    for name in ('init','inspect','ingest','unavailable','verify','report'):
        p = sub.add_parser(name,allow_abbrev=False)
        if name!='inspect':
            p.add_argument('--store',type=Path,required=True)
            if name!='init':
                p.add_argument('--expect-head',help='Require the last externally retained receipt digest')
        if name in ('ingest','inspect','unavailable'):
            p.add_argument('--league',choices=sorted(DIVISIONS),required=True)
            p.add_argument('--season',type=int,required=True)
        if name in ('ingest','inspect'):
            p.add_argument('--calendar',type=Path,required=True)
            stamp = p.add_mutually_exclusive_group(required=True)
            stamp.add_argument('--observed-at',help='Original calendar fetch time in UTC')
            stamp.add_argument('--metadata',type=Path,help='Local provider fetch metadata JSON')
            p.add_argument('--history',action='append',type=Path,default=[],help='Repeat in server cursor order')
        if name=='unavailable':
            p.add_argument('--reason',required=True,choices=ERRORS)
        if name in ('verify','report'):
            p.add_argument('--original',action='append',type=Path,help='Supply every original for source replay')
        if name=='verify':
            p.add_argument('--fixture',help='Inspect one original local registration, LEAGUE/ID')
    return cli


def execute(args):
    if args.command=='init':
        return summary(journal.initialize(args.store))
    change,archive = None,None
    if args.command in ('inspect','ingest'):
        raw = args.calendar.read_bytes()
        meta = args.metadata.read_bytes() if args.metadata else None
        observed = source_time(args.league,args.season,raw,meta) if meta is not None else timestamp(args.observed_at)
        values = (args.league,args.season,observed,raw,
                  [path.read_bytes() for path in args.history])
        if args.command=='inspect':
            return dict(**inspect(*values),timeSource='metadata' if meta is not None else 'declared')
        def change(study,now):
            return study.prepare(*values,now,meta)
    elif args.command=='unavailable':
        def change(study,now):
            return failure(args.league,args.season,args.reason,now)
    elif args.original:
        archive = {checksum(path.read_bytes()):path for path in args.original}
    study = journal.access(args.store,expect_head=args.expect_head,change=change,archive=archive)
    if args.command=='report':
        return report(study)
    if args.command=='verify' and args.fixture:
        return dict(**summary(study),fixture=trace(study,args.fixture))
    return summary(study)


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        output = execute(args)
        print(json.dumps(output,ensure_ascii=False,allow_nan=False,sort_keys=True,indent=2))
        return 0
    except (ValueError,TypeError,KeyError,OSError,IndexError,ArithmeticError,AttributeError,
            subprocess.CalledProcessError) as exc:
        # No raw provider content, paths or server credentials in error messages.
        reason = str(exc) if type(exc) is ValueError and str(exc).isidentifier() else type(exc).__name__
        print(json.dumps(dict(error=reason,command=args.command)),file=sys.stderr)
        return 2


if __name__=='__main__':
    sys.exit(main())
