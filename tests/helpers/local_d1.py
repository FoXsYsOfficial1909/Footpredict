"""Local D1 browser support. Only a loopback URL printed by our child is accepted."""
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import subprocess


@contextmanager
def local_worker(root, tools, captures):
    args = ['node', 'tests/helpers/local-d1.mjs', str(Path(tools).resolve())]
    if captures:
        args.append(str(Path(captures).resolve()))
    # Do not forward credentials, remote bindings, proxies or wrangler settings.
    env = {k: os.environ[k] for k in ('PATH', 'HOME', 'LANG', 'TMPDIR') if k in os.environ}
    with subprocess.Popen([*args, '--serve'], cwd=root, text=True, env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        try:
            for line in process.stdout:
                if line.startswith('LOCAL_D1 '):
                    url = line.split()[1]
                    if not re.fullmatch(r'http://127\.0\.0\.1:[1-9]\d{0,4}', url):
                        raise ValueError('expected local D1 on loopback')
                    yield url
                    break
            else:
                raise RuntimeError('local Worker failed to start')
        finally:
            process.stdin.close()
            try:
                code = process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                raise
            if code:
                raise RuntimeError(f'local Worker exited with status {code}')


def check_local(packet, captures):
    """Independent recount from input files. Never use a Worker fixture list or its hit flags."""
    counts = packet['publicAccuracy']
    assert packet['version'] == 'quality-2.1.0'
    assert counts['asOf'] == packet['generatedAt']
    assert counts['modelVersion'] == 'poisson-1.0.0'
    if not captures:
        assert len(packet['fixtures']) == 200 < packet['fixtureScope']['total']
        for key, hits, total in [('last30Days', 201, 407), ('lifetime', 202, 408)]:
            assert counts[key] == dict(numerator=hits, denominator=total, verified=total+1,
                                       ties=1, accuracy=hits/total)
        return
    path = Path(captures)
    now = datetime.fromisoformat(packet['generatedAt'])
    first_day = now - timedelta(days=30)
    assert datetime.fromisoformat(counts['from30Days']) == first_day
    original = json.loads((path / 'guest-quality.json').read_text())
    records = defaultdict(list)

    def append(f, obs, joint):
        if obs['status'] != 'settled':
            return
        kickoff = datetime.fromisoformat(f['kickoff' if joint else 'kickoffAt'])
        saved = datetime.fromisoformat(f['savedAt'])
        checked = datetime.fromisoformat(obs['checkedAt'])
        assert saved <= kickoff - (timedelta(days=1) if joint else timedelta(minutes=5))
        assert kickoff + timedelta(hours=4) <= checked <= now
        assert obs['providerStatus'] == 'FINISHED'
        assert datetime.fromisoformat(obs['kickoff' if joint else 'kickoffAt']) == kickoff
        if joint:
            assert obs['provider'] == 'football-data.org'
        model = f['models']['v1'] if joint else f
        assert model['modelVersion'] == 'poisson-1.0.0'
        p = model['probabilities']
        assert len(p) == 3 and all(0 <= x <= 1 for x in p) and abs(sum(p)-1) < 1e-8
        score = obs['score' if joint else 'result']
        identity = (f['league'], f['homeId'], f['awayId'], kickoff, score['home'], score['away'])
        records[f['fixtureId']].append((saved, identity, tuple(p)))

    for item in json.loads((path / 'history.json').read_text())['items']:
        append(item['prediction'], item['latest'], False)
    for prefix, series in [('comparison', 'prospective'), ('candidate-comparison', 'nightly')]:
        for f in original[series]['fixtures']:
            file = path / f"{prefix}-{f['fixtureId']}.json"
            if file.is_file():
                append(json.loads(file.read_text()), f['latest'], True)

    results = []
    for group in records.values():
        saved, identity, p = min(group)
        if len({ident for _, ident, _ in group}) > 1 or len({v for s, _, v in group if s == saved}) > 1:
            continue
        kickoff, home, away = identity[-3:]
        actual = 0 if home > away else 2 if home < away else 1
        leaders = [i for i, v in enumerate(p) if max(p)-v <= 1e-12]
        results.append((kickoff, None if len(leaders) > 1 else actual in leaders))

    assert counts['conflictingFixtures'] == len(records)-len(results)
    for key, cutoff in [('last30Days', first_day), ('lifetime', None)]:
        hits = [hit for start, hit in results if cutoff is None or start >= cutoff]
        num = hits.count(True)
        den = num + hits.count(False)
        assert counts[key] == dict(numerator=num, denominator=den, verified=len(hits),
                                   ties=hits.count(None), accuracy=num/den if den else None)
