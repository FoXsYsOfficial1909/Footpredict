"""Render internal reproducible comparison tables from the validated offline artifacts."""
import argparse
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path

from . import BASE, PLAN_SHA, REPORT
from .bin_check import RESULT, checked_groups
from .historical import FROZEN, frozen
from .metrics import BROAD, MATCHED, METRICS
from .models import shifts
from .overlap import OVERLAP_SHA
from .verify import read_reports, ORDER, scheduled

SOURCES = {'charts':'Football Charts','openfootball':'OpenFootball','openligadb':'OpenLigaDB'}
TITLES = dict(stability='Январь–июнь 2025', oldHoldout='Июль 2025 — июль 2026',
              oldTail='Август–сентябрь 2026', withPrior='Поздний период с прошлым сезоном',
              currentOnly='Только текущий сезон', priorOnCommon='С прошлым сезоном на пересечении')
METHOD = dict(v1='Poisson v1',common='Общая',partial='Частичное объединение',league='По лиге')
SCOPE = {'broad':'Все доступные v1','matched':'Пересечение четырёх методов'}
REASONS = ('league_under_15','home_under_2','away_under_2','both_sides_under_2','low_weight','low_goal_mean')


def csv_text(rows):
    output = StringIO()
    writer = csv.DictWriter(output,fieldnames=list(rows[0]),lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


def numbers(value):
    return '—' if value is None else f'{value:.6f}'.replace('.',',')


def ci(pair):
    return (numbers(pair['delta'])+' ['+' … '.join(map(numbers,pair['interval95']))+']'
            if pair['interval95'] else numbers(pair['delta'])+' [—]')


def score_row(tags,scope,stats,method):
    m = stats['models'][method]
    selected = dict(**tags, cohort=scope, method=method, n=stats['n'], draws=stats['draws'],
                    days=stats['days'], weeks=stats['weeks'], leagues=stats['leagues'],
                    fixture_sha256=stats['fixtureSha256'], observed=m['calibration']['draw']['observed'],
                    predicted=m['calibration']['draw']['meanProbability'],
                    **{metric:m[metric] for metric in METRICS})
    low,high = m['drawBiasInterval95'] or [None,None]
    selected.update(drawBiasLo=low,drawBiasHi=high)
    for metric in METRICS:
        pair = stats['paired'].get(method,{}).get(metric,{})
        low,high = pair.get('interval95') or [None,None]
        selected['delta_'+metric] = pair.get('delta')
        selected['lo_'+metric] = low
        selected['hi_'+metric] = high
    return selected


def coverage(tags,league,summary,model):
    fit = shifts(model,league)
    training = model['leagues'].get(league,{}).get('sample',{})
    row = dict(**tags, league=league, training=training.get('n',0), trained_draws=training.get('draws',0),
               local_partial=fit['localPartial'], specialist=fit['league'] is not None,
               results=summary['results'], v1=summary['broad']['n'], matched=summary['matched']['n'],
               fallback=summary['broad']['fallback'], days=summary['broad']['days'],
               weeks=summary['broad']['weeks'], draws=summary['broad']['draws'],
               supported=summary['broad']['sufficient'])
    for key in REASONS:
        row[key] = summary['missingV1'].get(key,0)
    if row['results']!=row['v1']+sum(row[k] for k in REASONS):
        raise ValueError('Unexplained missing forecasts')
    return row


def division(code,metadata):
    record = metadata[code]
    return dict(league=code,country=record['country'],division=record['name'])


def late_coverage(report):
    entries = []
    schedule = scheduled()
    for code,v in report['coverage'].items():
        checks = v['sourceCheck']
        early = report['overlap'][code]
        prior,current = v['withPrior'],v['currentOnly']
        phases = report['periods']
        entries.append(dict(league=code, season_recorded=v['recorded'], **schedule[code],duplicates=v['duplicates'],
            cross_checked=checks['pairs'], disputed=v['disputed'], prior=v['prior'],
            before_embargo=early['before'], known=early['reviewed'], excluded=early['excluded'],
            targets=early['targets'], delayed_targets=prior['delayedTargets'],
            delayed_inputs=prior['delayedUses'], no_current_history=prior['noCurrentHistory'],
            prior_only=prior['priorOnlyForecasts'], min_current=current['minCurrent'],
            max_current=current['maxCurrent'],
            v1=phases['withPrior']['byLeague'][code]['broad']['n'],
            current_v1=phases['currentOnly']['byLeague'][code]['broad']['n'],
            all_methods=phases['withPrior']['byLeague'][code]['matched']['n']))
    return entries


def reliability_rows(tags,scope,stats,method):
    for outcome,cal in stats['models'][method]['calibration'].items():
        for i,b in enumerate(cal['bins']):
            low,high = b['wilson95'] or [None,None]
            yield dict(**tags, cohort=scope, method=method, outcome=outcome, bin=i, lower=i/10,
                       upper=(i+1)/10, n=b['n'], hits=b['hits'], predicted=b['predicted'],
                       observed=b['observed'], wilsonLo=low, wilsonHi=high)


def compact(g):
    models = {key:{metric:value for metric,value in model.items() if metric!='calibration'}
              for key,model in g['models'].items()}
    return {**g,'models':models}


def md_table(lines,stats):
    lines.extend(['| Метод | P(Х) | Смещение Х | ECE Х | Brier Х | Log loss Х | Brier 1X2 | Log loss 1X2 | ECE 1X2 |',
                  '| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |'])
    for method,title in METHOD.items():
        m = stats['models'].get(method)
        if m is None:
            continue
        keys = ('drawBias','drawECE','drawBrier','drawLogLoss','brier','logLoss','ece')
        values = [m['calibration']['draw']['meanProbability']]+[m[k] for k in keys]
        lines.append('| '+title+' | '+' | '.join(map(numbers,values))+' |')
    lines.extend(['','| Против v1 | Δ Brier Х | Δ log loss Х и 1X2 | Δ Brier 1X2 | Δ ECE Х |',
                  '| --- | --- | --- | --- | --- |'])
    for key in METHOD:
        if key in stats['paired']:
            pairs = stats['paired'][key]
            lines.append('| '+METHOD[key]+' | '+' | '.join(ci(pairs[k]) for k in
                ('drawBrier','drawLogLoss','brier','drawECE'))+' |')
    lines.append('')


def grouping_tables(diagnostics):
    rows = []
    lines = ['# Ничьи при неизменном составе групп v1','',
        '[Описание проверки](bin-check.md) · [Основные метрики](comparison.md) · '
        '[Группы v1](fixed-bins.csv) · [Собственные группы](reliability.csv)','',
        'Дополнительная проверка после просмотра результатов. Её нет в критерии выбора модели. '
        'Столбец ECE использует собственные группы каждого метода. В следующем столбце все методы оцениваются '
        'в исходных группах v1. Указано, сколько матчей перешло в группу выше или ниже по вероятности ничьей. '
        'Δ сравнивает ошибку в исходных группах с v1. Интервалы 95% рассчитаны по неделям при наличии минимум восьми недель. '
        'Все значения в долях единицы.','']
    for source,periods in ORDER.items():
        lines.extend(['## '+SOURCES[source],''])
        for name in periods:
            groups = diagnostics[source][name]
            if not groups['broad']['n']:
                continue
            lines.extend(['### '+TITLES[name],'',
                          '| Игры | Метод | Выше | Ниже | ECE | Ошибка в группах v1 | Δ в группах v1 |',
                          '| ---: | --- | ---: | ---: | ---: | ---: | --- |'])
            for scope,methods in (('broad',BROAD),('matched',MATCHED)):
                group = groups[scope]
                if not group['n']:
                    continue
                for method in methods:
                    item = group['methods'][method]
                    delta = '—' if method=='v1' else ci(dict(delta=item['deltaFixed'],interval95=item['interval95']))
                    lines.append(f"| {group['n']} | {METHOD[method]} | {item['up']} | {item['down']} | "
                                 f"{numbers(item['own'])} | {numbers(item['fixed'])} | {delta} |")
                    for i,b in enumerate(item['bins']):
                        rows.append(dict(source=source,period=name,cohort=scope,method=method,
                            bin=i,lower=i/10,upper=(i+1)/10,**b))
            lines.append('')
    lines.extend(['Сначала идут три метода на всех доступных матчах v1, затем четыре на пересечении. '
                  'Выборки не суммируются. [Версии и лицензии](reproduce.md). Data from '
                  '[OpenLigaDB](https://www.openligadb.de), licensed under '
                  '[ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/). '
                  'Damir Devetak, [Football Charts](https://github.com/ddevetak/football-results-dataset), '
                  '[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). OpenFootball contributors, CC0.',''])
    return {'fixed-bins.csv':csv_text(rows),'grouping.md':'\n'.join(lines)}


def render(reports):
    all_scores, league_scores, support, bins = [], [], [], []
    result = dict(planSha256=PLAN_SHA, modelSha256=FROZEN, overlapSha256=OVERLAP_SHA, retrospective=True,
                  previouslyReviewed=True, postHoc=['project-overlap-1','priorOnCommon','fixed-bin-check'],
                  automaticPromotion=False, independentConfirmation=False, sources={})
    lines = ['# Исходы и ничьи на одинаковых матчах','',
        '[Выводы](README.md) · [План](protocol.md) · [Группы вероятностей](reliability.csv) · [Лиги](leagues.csv) · [Охват](coverage.csv)','',
        'Исторические оценки. Архивы и варианты истории не суммируются. Х означает ничью. '
        'Смещение равно средней вероятности минус доля ничьих. ECE 1X2 — среднее ECE трёх исходов. '
        'Бинарный Brier включает оба класса. Все значения приведены в долях единицы.','',
        'В каждой группе методов использованы одни и те же игры. Δ равна оценке метода минус v1. '
        'В скобках — парные интервалы 95% по календарным неделям. При менее восьми неделях интервала нет. '
        'Из-за неизменного отношения вероятностей двух побед разности log loss для исходов и для ничьей совпадают. '
        'Это одна и та же информация. Критерии решения приведены в [протоколе](protocol.md).','',
        'В прежних периодах исключены спорные счета. Для позднего отрезка основной вариант учитывает предыдущий сезон. '
        'У всех поздних вариантов [отсечены даты до 27 октября](overlap.md). '
        'Последняя таблица на пересечении добавлена после просмотра размеров выборок. '
        '[Отдельно проверено влияние состава групп](grouping.md).','']
    for source,order in ORDER.items():
        parent = 'charts' if source=='openligadb' else source
        model = frozen(parent)
        metadata = json.loads((BASE/parent/'coverage.json').read_bytes())['leagues']
        lines.extend(['## '+SOURCES[source],''])
        summary = result['sources'][source] = {}
        for name in order:
            p = reports[source]['periods'][name]
            total = p['total']
            tags = dict(source=source,period=name)
            summary[name] = dict(bounds=p['bounds'],results=total['results'], exclusions=total['missingV1'],
                halves=p['halves'], decision=p['screen'], broad=compact(total['broad']),
                matched=compact(total['matched']))
            lines.extend(['### '+TITLES[name],''])
            if not total['broad']['n']:
                lines.extend(['Нет доступных прогнозов.',''])
            for code,group in p['byLeague'].items():
                support.append({**coverage(tags,code,group,model),**division(code,metadata)})
            for scope,methods in [('broad',BROAD),('matched',MATCHED)]:
                stats = total[scope]
                if not stats['n']:
                    continue
                rate = numbers(stats['draws']/stats['n'])
                lines.extend(['#### '+SCOPE[scope],'',
                    f"Игры с {stats['first']} по {stats['last']}. Лиг — {stats['leagues']}, недель — {stats['weeks']}. "
                    f"Ничьих — {stats['draws']} из {stats['n']} ({rate}). Общая поправка вместо локальной "
                    f"при частичном объединении использована в {stats['fallback']} случаях.",''])
                md_table(lines,stats)
                for method in methods:
                    all_scores.append(score_row(tags,scope,stats,method))
                    bins.extend(reliability_rows(tags,scope,stats,method))
                    for league,entry in p['byLeague'].items():
                        g = entry[scope]
                        if g['n']:
                            league_scores.append(score_row(dict(**tags,**division(league,metadata),
                                supported=g['sufficient'],fallback=g['fallback']),scope,g,method))
    lines.extend(['[Условия и версии](reproduce.md) · Data from [OpenLigaDB](https://www.openligadb.de), '
                  'licensed under [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/). '
                  'Damir Devetak, [Football Charts 2026.12](https://github.com/ddevetak/football-results-dataset), '
                  '[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). OpenFootball contributors, '
                  '[CC0](https://creativecommons.org/publicdomain/zero/1.0/). Оценки получены после фильтрации и расчёта по лигам.',''])
    return {'comparison.md':'\n'.join(lines),'summary.csv':csv_text(all_scores),
            'coverage.csv':csv_text(support),'leagues.csv':csv_text(league_scores),
            'late-coverage.csv':csv_text(late_coverage(reports['openligadb'])),
            'reliability.csv':csv_text(bins),
            'summary.json':json.dumps(result,ensure_ascii=False,sort_keys=True,indent=2,allow_nan=False)+'\n'}


def build(root,check=False):
    reports = read_reports(root)
    tables = render(reports)
    tables.update(grouping_tables(checked_groups(reports,root)))
    hashes = {f'{s}.json.gz':sha256((root/f'{s}.json.gz').read_bytes()).hexdigest() for s in ORDER}
    hashes['bin-check.json'] = RESULT
    hashes.update({k:sha256(v.encode()).hexdigest() for k,v in tables.items()})
    tables['output-checksums.json'] = json.dumps(hashes,indent=2,sort_keys=True)+'\n'
    for name,text in tables.items():
        path = root/name
        if check:
            if path.read_bytes()!=text.encode():
                raise ValueError('Changed output: '+name)
        else:
            path.write_bytes(text.encode())


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reports',type=Path,default=REPORT)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    build(args.reports,args.check)
