"""Optional offline test of the guest draw labels against saved v1 observations."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.build_site import collect_assets

ORIGIN = 'https://footpredict-api.wzjp5747md.workers.dev'
BUNDLE = """
import worker from './worker/index.mjs';
import {readFileSync} from 'node:fs';
const output = {};
for (const name of JSON.parse(readFileSync(0,'utf8'))) {
  const r = await worker.fetch(new Request('https://local.test'+name),{});
  if (!r.ok) throw new Error(name);
  output[name] = {body:await r.text(),contentType:r.headers.get('Content-Type')};
}
console.log(JSON.stringify(output));
"""


def rounded(values):
    raw = [1000*p/sum(values) for p in values]
    pieces = list(map(int,raw))
    for i in sorted(range(3),key=lambda k: pieces[k]-raw[k])[:1000-sum(pieces)]:
        pieces[i] += 1
    return [f'{n/10:.1f}%'.replace('.',',') for n in pieces]


def run(directory):
    assets = json.loads(subprocess.check_output(['node','--input-type=module','-e',BUNDLE],
                        input=json.dumps(list(collect_assets())),text=True,cwd=ROOT))
    quality = json.loads((directory/'guest-quality.json').read_bytes())
    v1 = {str(f['fixtureId']):f['models']['v1']['probabilities']
          for f in quality['nightly']['fixtures'] if f['primaryModel']=='v1'
          and f['models']['v1']['modelVersion']=='poisson-1.0.0' and f['state']=='pending'}
    assert v1
    with sync_playwright() as driver:
        browser = driver.chromium.launch(executable_path='/usr/bin/chromium',headless=True,args=['--no-sandbox'])
        try:
            for width in (320,390,1280):
                page = browser.new_page(viewport=dict(width=width,height=844),is_mobile=width<700,
                                        has_touch=width<700, service_workers='block')
                errors, reads = [], []
                page.clock.set_fixed_time(datetime.fromisoformat(quality['generatedAt']))
                page.on('pageerror',lambda e:errors.append(str(e)))

                def local(route):
                    request = route.request
                    parsed = urlsplit(request.url)
                    if request.method!='GET' or not request.url.startswith(ORIGIN+'/'):
                        if request.method!='GET':
                            errors.append(request.method)
                        return route.abort()
                    if parsed.path in assets:
                        item = assets[parsed.path]
                        return route.fulfill(body=item['body'],content_type=item['contentType'])
                    reads.append(parsed.path)
                    if parsed.path=='/v1/quality':
                        return route.fulfill(json=quality)
                    if parsed.path=='/fd/competitions/PL/matches':
                        year = int(parse_qs(parsed.query)['season'][0])
                        meta = json.loads((directory/f'PL-{year}.meta.json').read_bytes())
                        return route.fulfill(content_type='application/json',
                            body=(directory/f'PL-{year}.json').read_bytes(),
                            headers={k:v for k,v in meta.items() if k.startswith('X-') and v})
                    errors.append(parsed.path)
                    return route.abort()

                page.route('**/*',local)
                page.goto(ORIGIN+'/app/',wait_until='load')
                page.wait_for_selector('.v2-match')
                page.wait_for_function("!document.querySelector('#loadMatches').disabled")
                assert page.get_by_role('tab').count()==3 and not page.locator('.owner-mode').count()
                cards = page.locator('.v2-match')
                audited = set()
                for i in range(cards.count()):
                    card = cards.nth(i)
                    identity = card.get_attribute('data-fixture-id')
                    if identity not in v1:
                        continue
                    assert card.locator('.v2-prob-labels strong').all_text_contents()==rounded(v1[identity])
                    assert identity not in audited
                    audited.add(identity)
                    card.get_by_role('button',name='Показать прогноз').click()
                    assert card.get_attribute('data-fixture-id')==identity
                    detail = card.locator('#v2MatchDetail [data-market="draw"] .v2-market-chance')
                    assert detail.inner_text()==f'{100*v1[identity][1]:.1f}%'.replace('.',',')
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                    card.get_by_role('button',name='Свернуть прогноз').click()
                    assert page.locator('#v2MatchDetail').count()==0
                assert audited==v1.keys(), 'The saved set must match the guest fixtures'
                assert reads.count('/v1/quality')==1 and not errors, (reads,errors)
                print('PASS guest draw, offline',width,'cards',cards.count(),'saved v1 checked',len(audited))
                page.close()
        finally:
            browser.close()


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path)
    run(parser.parse_args().directory)
