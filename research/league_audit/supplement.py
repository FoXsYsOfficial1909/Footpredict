"""Render and verify the post-hoc checks, apart from the frozen primary tables."""
import argparse
import csv
import io
import json
from pathlib import Path

from . import PLAN_FILE, PLAN_SHA
from .agreement import NAMES_SHA
from .outcomes import ALL, BROAD, PERIODS
from .review import artifacts
from .tables import TITLES, NAMES, COHORTS, WINDOWS, f, ci, change, table, text


def versus_v1(pairs,method):
    if method=='v1':
        return ['—','—']
    if method=='base':
        # The primary table records v1-base. Reverse both endpoints as well as the sign.
        pair = {key:dict(delta=-v['delta'], interval95=[-x for x in reversed(v['interval95'])]
                         if v['interval95'] else None) for key,v in pairs['v1-base'].items()}
    else:
        pair = pairs[method+'-v1']
    return [change(pair,k) for k in ('brier','logloss')]


def render(folder):
    check,draws = [json.loads((folder/name).read_bytes()) for name in ('source-check.json','draws.json')]
    for report in (check,draws):
        if report['planSha256']!=PLAN_SHA or report['mappingSha256']!=NAMES_SHA or not report['exploratory']:
            raise ValueError('Unexpected sensitivity inputs')
    totals = check['totals']
    if any(totals[k]!=sum(r[k] for r in check['divisions'].values()) for k in totals):
        raise ValueError('Source comparison accounting mismatch')
    lines = ['# Отдельная проверка устойчивости к конфликтам источников',
             '[Основной отчёт](README.md) · [Правило до расширенного сопоставления](source-check-plan.md) · '
             '[Данные](source-check.json) · [CSV](source-check.csv) · [Ничьи](draws.md)',
             'Правило исключения конфликтов добавлено после исходного эксперимента. '
             'Эта проверка не изменяет основную выборку и не является новым независимым контролем.',
             f"В общих сезонах найдено {totals['pairs']} однозначных пар. Из них {totals['differentDays']} "
             f"различаются на сутки из-за возможной разницы календарных дат. Для {totals['differentScore']} "
             f"пар расходится счёт, для {totals['differentOutcome']} меняется и исход. Пары без расхождений "
             'не доказывают правильность обоих архивов. Игры без пары остаются без второй проверки.',
             'Для каждого конфликта исключены обе записи до формирования любых признаков, '
             'повторного обучения и проверки. В обеих версиях все шесть методов оцениваются на '
             'одних и тех же матчах внутри своего источника и периода. Архивы никогда не складываются.',
             table(['OpenFootball','Football Charts','Строк OF','Строк FC','Пар','Разные даты','Разный счёт','Разный исход'],
                   [[key,val['chartsCode'],val['openfootball'],val['charts'],val['pairs'],val['differentDays'],
                     val['differentScore'],val['differentOutcome']] for key,val in sorted(check['divisions'].items())]),
             'Расхождения сосредоточены в английских League One и League Two и в высшей лиге Египта. '
             'Две точечные проверки подтвердили вариант Football Charts. '
             '[Отчёт Leyton Orient](https://www.leytonorient.com/news/2025/december/20/match-report--leyton-orient-2-1-bradford-city/) '
             'и [отчёт Sky Sports](https://www.skysports.com/football/bristol-r-vs-notts-co/report/533421). '
             'Обе игры всё равно исключены в этом сценарии. На остальные расхождения эти проверки не распространяются.',
             'Δ вычислена против v1 на тех же играх с 95% интервалом по неделям. '
             'У строки v1 показаны абсолютные потери. Прочерк означает отсутствие разности или '
             'недостаток недель для построения интервала.']
    draw_lines = ['# Ничьи в основное время',
                  '[Основной отчёт](README.md) · [Проверка источников](source-check.md) · '
                  '[Агрегаты](draws.json) · [CSV](draws.csv)',
                  'Используется вероятность Х из тройки П1/Х/П2 каждого метода. Событие проверяется '
                  'на всех матчах соответствующей выборки, независимо от самого вероятного исхода. '
                  'Смещение равно средней вероятности за вычетом наблюдаемой частоты. '
                  'Отрицательное значение означает, что модель недооценивает ничьи в среднем.',
                  'Бинарный Brier учитывает оба класса и лежит между 0 и 2. Log loss рассчитан '
                  'с натуральным логарифмом. ECE взвешивает ошибки десяти интервалов по их объёму. '
                  'Для интервалов 95% использованы 2 000 повторных выборок недель. '
                  'Основные результаты и результаты после исключения конфликтов показаны отдельно. '
                  'Это дополнительные диагностические сравнения, они не изменяют критерий выбора модели.',
                  'Таблицы ниже включают общую выборку шести методов. Широкая выборка v1 также есть в CSV и JSON.']
    dc,sc = io.StringIO(),io.StringIO()
    dw,sw = csv.writer(dc,lineterminator='\n'),csv.writer(sc,lineterminator='\n')
    sw.writerow(['source','period','cohort','method','n','brier','logloss','ece','fixture_sha256'])
    dw.writerow(['source','analysis','period','cohort','method','n','draws','mean','observed','bias','bias_low',
                 'bias_high','brier','logloss','ece','fixture_sha256'])
    for source,title in TITLES.items():
        _,_,main,_goals = artifacts(folder/source,source)
        item = check[source]
        lines += ['## '+title,
                  f"Осталось {item['accepted']} результатов, из них {item['replayed']} допустимых v1, "
                  f"в том числе {item['trainingRows']} прогнозов для ранней настройки. "
                  f"Критерий частичного объединения {'выполнен' if item['screen']['passed'] else 'не выполнен'}."]
        draw_lines.append('## '+title)
        for analysis, heading in [('primary','Основной расчёт'), ('sensitivity','После исключения конфликтов')]:
            draw_lines.append('### '+heading)
            for period in PERIODS:
                is_extra = analysis=='sensitivity'
                source_period = item['periods'][period] if is_extra else main[period]['total']
                for population, methods in [('eligible',BROAD),('matched',ALL)]:
                    co = source_period[population]
                    d = draws[source][analysis][period][population]
                    if co['n'] != d['n'] or co['fixtureSha256'] != d['fixtureSha256']:
                        raise ValueError('Mismatched draw cohort')
                    if not co['n']:
                        continue
                    metrics, draw_rows = [],[]
                    for method in methods:
                        m = co['models'][method]
                        v = d['models'][method]
                        c = v['calibration']
                        if c['n'] != co['n'] or sum(b['hits'] for b in c['bins'])!=d['draws']:
                            raise ValueError('Inconsistent draw counts')
                        if not is_extra and c!=m['calibration']['draw']:
                            raise ValueError('Draw reliability changed')
                        if is_extra:
                            sw.writerow([source,period,population,method,co['n'],m['brier'],m['logloss'],m['ece'],
                                         co['fixtureSha256']])
                            diffs = versus_v1(co['paired'],method)
                            metrics.append([NAMES[method],f(m['brier']),f(m['logloss']),f(m['ece']),*diffs])
                        dw.writerow([source,analysis,period,population,method,d['n'],d['draws'],c['meanProbability'],
                                     c['observed'],v['bias'],*(v['biasInterval95'] or [None,None]),
                                     v['brier'],v['logloss'],c['ece'],d['fixtureSha256']])
                        diffs = (['—','—'] if method=='v1' else
                                 [change(d['paired'][method],k) for k in ('brier','logloss')])
                        draw_rows.append([NAMES[method], f(c['meanProbability']),f(v['bias'])+' '+ci(v['biasInterval95']),
                                          f(c['ece']),f(v['brier']),f(v['logloss']),*diffs])
                    if is_extra:
                        lines += [f"### {WINDOWS[period]} · {COHORTS[population]} · {co['n']}",
                                  table(['Метод','Brier','Log loss','ECE','Δ Brier','Δ log loss'],metrics)]
                    if population=='matched':
                        draw_lines += [f"#### {WINDOWS[period]} · ничьих {d['draws']} из {d['n']} "
                                       f"({f(d['draws']/d['n'])})",
                                       table(['Метод','Среднее Х','Смещение [95%]','ECE','Brier','Log loss',
                                              'Δ Brier к v1','Δ log loss к v1'],draw_rows)]
    return {'source-check.md':text(lines),'draws.md':text(draw_lines),
            'source-check.csv':sc.getvalue(),'draws.csv':dc.getvalue()}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reports', type=Path, default=PLAN_FILE.parent)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    for filename, content in render(args.reports).items():
        target = args.reports/filename
        if args.check:
            if target.read_bytes()!=content.encode():
                raise ValueError('Stale supplement: '+str(target))
        else:
            target.write_text(content,encoding='utf-8')
