"""Offline guest test for Worker /app/. Optionally replay a complete captured GET /v1/quality."""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
from helpers.local_d1 import check_local, local_worker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.build_site import collect_assets

OUTPUT = Path(os.getenv('FOOTPREDICT_TEST_OUTPUT', ROOT / 'artifacts/home-accuracy'))
OUTPUT.mkdir(parents=True, exist_ok=True)
CAPTURE = os.getenv('FOOTPREDICT_QUALITY_FIXTURE')
CALENDAR = os.getenv('FOOTPREDICT_CALENDAR_DIR')
TOOLS = os.getenv('FOOTPREDICT_MINIFLARE_DIR')
EVIDENCE = os.getenv('FOOTPREDICT_EVIDENCE_DIR')
if EVIDENCE and not TOOLS:
    raise ValueError('FOOTPREDICT_EVIDENCE_DIR requires FOOTPREDICT_MINIFLARE_DIR')
ORIGIN = 'https://footpredict-api.wzjp5747md.workers.dev'
cmd = ['node', 'tests/helpers/home-quality.mjs'] + ([CAPTURE] if CAPTURE else [])
bundle = json.loads(subprocess.check_output(cmd, cwd=ROOT, text=True,
                    input=json.dumps(list(collect_assets()))))
cases = bundle['cases']


def independent_check(packet):
    """Separate Python recount on complete projections. No stored correct or top fields."""
    first = {}
    now = datetime.fromisoformat(packet['generatedAt'])
    for key in ('prospective', 'nightly', None):
        source = packet[key] if key else packet
        assert source['fixtureScope']['total'] == len(source['fixtures'])
        for row in source['fixtures']:
            f = row if key else row.get('v1')
            if not f or f['state'] != 'settled':
                continue
            m = f['models']['v1'] if key else f
            assert m['modelVersion'] == 'poisson-1.0.0'
            saved = datetime.fromisoformat(f['savedAt'])
            ident = f['fixtureId']
            if ident in first and first[ident][0] <= saved:
                continue
            score = f['latest']['score'] if key else f['score']
            p = m['probabilities']
            actual = 1 + (score['home'] < score['away']) - (score['home'] > score['away'])
            top = sorted(range(3), key=p.__getitem__, reverse=True)
            hit = None if p[top[0]] - p[top[1]] <= 1e-12 else top[0] == actual
            first[ident] = (saved, datetime.fromisoformat(f['kickoff']), hit)
    for period, days in [('last30Days', 30), ('lifetime', None)]:
        selected = [hit for _, start, hit in first.values()
                    if start <= now and (not days or start >= now - timedelta(days=days))]
        n = len(selected) - selected.count(None)
        hits = selected.count(True)
        assert packet['publicAccuracy'][period] == dict(numerator=hits, denominator=n, ties=selected.count(None),
            verified=len(selected), accuracy=hits/n if n else None)


if CAPTURE:
    independent_check(cases['projection'])


def check(browser, case, width, local=None):
    opts = dict(viewport={'width': width, 'height': 844}, is_mobile=width < 700, has_touch=width < 700)
    page = browser.new_page(service_workers='block', **opts)
    if case in ('projection', 'original'):
        page.clock.set_fixed_time(datetime.fromisoformat(cases[case]['generatedAt']))
    if local and EVIDENCE:
        captured = json.loads((Path(EVIDENCE) / 'guest-quality.json').read_text())
        page.clock.set_fixed_time(datetime.fromisoformat(captured['generatedAt']))
    errors, requests, unexpected = [], [], []
    direct = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    response_case = [case]

    def intercept(route):
        r = route.request
        url = urlsplit(r.url)
        if r.method != 'GET':
            unexpected.append((r.method, r.url))
            return route.abort()
        if not r.url.startswith(ORIGIN + '/'):
            return route.abort()
        # Only the loopback Worker sees these GETs. No HTTP redirect, no
        # replacement of the bundled JS or the public response body.
        if local and (url.path in bundle['assets'] or url.path == '/v1/quality'):
            response = page.request.get(local + url.path, max_redirects=0)
            assert response.status == 200
            if url.path == '/v1/quality':
                requests.append(url.path)
                direct.append(response.json())
            return route.fulfill(response=response)
        if url.path in bundle['assets']:
            entry = bundle['assets'][url.path]
            return route.fulfill(content_type=entry['contentType'], body=entry['body'])
        requests.append(url.path)
        if url.path == '/v1/quality':
            if response_case[0] == 'outage':
                return route.fulfill(status=503, json={'error': 'unavailable'})
            return route.fulfill(json=cases[response_case[0]])
        if url.path == '/fd/competitions/PL/matches':
            if CALENDAR and (case in ('projection', 'original') or local and EVIDENCE):
                stem = Path(CALENDAR)/('PL-' + url.query.split('=')[-1])
                metadata = json.loads(stem.with_suffix('.meta.json').read_text())
                headers = {k: v for k, v in metadata.items() if k.startswith('X-') and v}
                return route.fulfill(body=stem.with_suffix('.json').read_bytes(),
                                     content_type='application/json', headers=headers)
            return route.fulfill(json={'matches': []})
        unexpected.append((r.method, url.path))
        return route.abort()

    page.route('**/*', intercept)
    page.goto(ORIGIN + '/app/', wait_until='load')
    page.wait_for_function("document.querySelector('#v2PublicAccuracy').dataset.state!=='loading' && !document.querySelector('#loadMatches').disabled")
    root = page.locator('#v2PublicAccuracy')
    assert page.get_by_role('tab').count() == 3 and page.locator('.owner-mode').count() == 0
    box = root.bounding_box()
    assert root.is_visible() and box['y'] + box['height'] <= 844, box
    if width < 700:
        assert box['y'] < 200, box
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    if width <= 700:
        assert not page.locator('#v2Overview').evaluate('e=>e.open')
    rates = cases.get(case, {}).get('publicAccuracy') if case not in ('altered', 'legacy', 'outage') else None
    if local:
        assert len(direct) == 1
        check_local(direct[0], EVIDENCE)
        rates = direct[0]['publicAccuracy']
    if not rates:
        assert root.get_attribute('data-state') == 'unavailable'
        assert '%' not in root.inner_text() and root.locator('[data-period]').count() == 0
        assert ('Не удалось' if case == 'outage' else 'Нет подтверждённой') in root.inner_text()
    else:
        assert root.get_attribute('data-state') == 'ready'
        for key, title in [('last30Days', 'Последние 30 дней'), ('lifetime', 'За всё время')]:
            m = rates[key]
            block = root.locator('[data-period="' + key + '"]')
            text = block.inner_text()
            assert block.is_visible() and title in text
            assert f"Проверено {m['verified']}" in text and f"Без лидера {m['ties']}" in text
            if m['denominator']:
                assert f"{m['numerator']} из {m['denominator']}" in text
                assert f"{100*m['accuracy']:.1f}%".replace('.', ',') in text
            else:
                assert '%' not in text
                assert ('Нет явного лидера' if m['verified'] else 'Нет результатов') in text
    if (case == 'projection' or local and EVIDENCE) and CALENDAR:
        assert page.locator('.v2-match').count() > 0
    assert requests.count('/v1/quality') == 1, requests
    page.screenshot(path=str(OUTPUT / f'{case}-{width}.png'))
    if case in ('projection', 'standard') or local:
        page.click('#v2Theme')
        assert page.evaluate("document.documentElement.dataset.theme === 'light'")
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.screenshot(path=str(OUTPUT / f'{case}-light-{width}.png'))
    if case == 'projection' and width == 390:
        page.click('#tab-quality')
        page.wait_for_selector('#v2AnalyticsBody table')
        assert page.locator('#v2AnalyticsBody table').first.is_visible()
        response_case[0] = 'outage'
        page.click('#refreshQualityPublic')
        page.wait_for_function("document.querySelector('#v2PublicAccuracy').dataset.state==='unavailable'")
        page.click('#tab-matches')
        assert '%' not in root.inner_text()
        response_case[0] = 'projection'
        page.click('#tab-quality')
        page.click('#refreshQualityPublic')
        page.wait_for_function("document.querySelector('#v2PublicAccuracy').dataset.state==='ready'")
        page.click('#tab-matches')
        assert root.locator('strong').count() == 2
    assert not errors, errors
    assert not unexpected, unexpected
    if local:
        print('D1_BROWSER_PASS', width, 'captured subset' if EVIDENCE else 'synthetic',
              'verified', rates['lifetime']['verified'], 'cards', page.locator('.v2-match').count())
    page.close()


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True, executable_path='/usr/bin/chromium', args=['--no-sandbox'])
    try:
        for case in [*cases, 'outage']:
            for width in ([320, 390, 1280] if case in ('standard', 'projection') else [390]):
                check(browser, case, width)
        if TOOLS:
            with local_worker(ROOT, TOOLS, EVIDENCE) as local:
                for width in (320, 390, 1280):
                    check(browser, 'd1-subset' if EVIDENCE else 'd1-synthetic', width, local)
    finally:
        browser.close()
print('HOME_ACCURACY_PASS', json.dumps({'cases': [*cases, 'outage'], 'widths': [320, 390, 1280],
      'capturedProjection': cases.get('projection', {}).get('publicAccuracy'), 'network': 'offline'}))
