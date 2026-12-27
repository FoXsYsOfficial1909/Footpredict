"""Write reproducible aggregate results, never the underlying fixtures or public rates."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from . import PLAN, PLAN_SHA, digest
from .outcomes import evaluate
from .replay import SOURCES, read_league, read_manifest, write_gzip
from .secondary import evaluate_secondary


def write_json(path, data):
    path.write_text(json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, indent=2)+'\n')
    return sha256(path.read_bytes()).hexdigest()


def run(source, replay, output):
    directory = replay/source
    manifest = read_manifest(source, directory)
    groups = {code: read_league(directory, code, info) for code,info in manifest['leagues'].items()}
    models, periods, screen = evaluate(groups, source)
    print(source, 'Training rows:', models['common']['trainingRows'], 'Screen:', screen['passed'], flush=True)
    for name, report in periods.items():
        for cohort in ('eligible','matched'):
            summary = report['total'][cohort]
            print(name, cohort, summary['n'], 'rows,', summary['macro']['leagues'], 'leagues', flush=True)
            for method, scores in summary['models'].items():
                print(f"{method:12} {scores['brier']:.8f} {scores['logloss']:.8f} {scores['ece']:.8f}", flush=True)
    secondary = evaluate_secondary(groups, manifest['eventIds'], periods)
    output.mkdir(parents=True, exist_ok=True)
    header = dict(protocol=PLAN['protocol'], planSha256=PLAN_SHA, attribution=PLAN['sources'][source],
                  source=source, retrospective=True, replayManifestSha256=digest(manifest))
    artifacts = {
        'calibrators.json': write_json(output/'calibrators.json', models),
        'coverage.json': write_json(output/'coverage.json', manifest),
        'outcomes.json.gz': write_gzip(output/'outcomes.json.gz', dict(**header, periods=periods, screen=screen)),
        'secondary.json.gz': write_gzip(output/'secondary.json.gz', dict(**header, periods=secondary))
    }
    write_json(output/'artifacts.json', dict(**header, artifacts=artifacts, screen=screen))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', choices=SOURCES, required=True)
    parser.add_argument('--replay', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    run(args.source, args.replay, args.output/args.source)
