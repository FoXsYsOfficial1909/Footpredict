"""Render the separate, per-source Russian tables from frozen aggregate files."""
import argparse
from collections import Counter
import csv
from datetime import date, timedelta
import io
import json
from pathlib import Path

from . import PLAN, PLAN_SHA
from .outcomes import ALL, BROAD, PERIODS
from .review import artifacts
from .scoring import CLASSES

TITLES = {'charts':'Football Charts','openfootball':'OpenFootball'}
NAMES = dict(v1='Poisson v1',base='Частоты лиги',common='Общая коррекция',partial='Частичное объединение',
             specialist='Коррекция одной лиги',learned='Обучаемый Poisson')
WINDOWS = {'stability':'Устойчивость','holdout':'Контроль','later':'Поздний фрагмент'}
COHORTS = {'eligible':'Все допустимые v1','matched':'Общие игры шести методов'}
EVENTS = dict(home='Победа хозяев',draw='Ничья',away='Победа гостей')
EVENTS.update({'home-draw':'Хозяева не проиграли','away-draw':'Гости не проиграли','not-draw':'Есть победитель',
               'both-yes':'Забили обе команды','both-no':'Хотя бы одна команда не забила'})
for prefix, title, count in [('total','Всего',4),('home-total','Хозяева',3),('away-total','Гости',3)]:
    for line in range(count):
        EVENTS[f'{prefix}-over-{line+.5}'] = f'{title} ≥ {line+1}'
        EVENTS[f'{prefix}-under-{line+.5}'] = f'{title} ≤ {line}'
for team, title in [('home','Разница хозяева − гости'),('away','Разница гости − хозяева')]:
    for line in [-1,0,1,2]:
        EVENTS[f'{team}-handicap-{.5-line}'] = f'{title} ≥ {line}'


def f(x):
    return '—' if x is None else f'{x:.6f}'.replace('.',',')


def ci(bounds):
    return '—' if bounds is None else f'[{f(bounds[0])} … {f(bounds[1])}]'


def change(pair, metric):
    return f"{f(pair[metric]['delta'])} {ci(pair[metric]['interval95'])}"


def table(columns, values):
    def line(row):
        if len(row) != len(columns):
            raise ValueError('Unexpected table width')
        return '| '+' | '.join(str(v).replace('|','·') for v in row)+' |'
    return '\n'.join([line(columns),line(['---']*len(columns)),*(line(r) for r in values)])


def header(source,title):
    meta = PLAN['sources'][source]
    return [f'# {title} · {TITLES[source]}',
            '[Протокол](../protocol.md) · [Охват](coverage.md) · [Исходы](outcomes.md) · '
            '[Калибровка](reliability.md) · [Голы](goals.md)',
            f"[Источник]({meta['repository']}/tree/{meta['commit']}) · [Лицензия]({meta['license']}). "
            +meta['attribution'],
            'Историческое воспроизведение. Источники пересекаются. Их объёмы не складываются.']


def window(period):
    left,right = PLAN[period]
    return f"## {WINDOWS[period]} · {left} — {date.fromisoformat(right)-timedelta(days=1)}"


def size(stats):
    if not stats['n']:
        return 'Доступных прогнозов нет.'
    macro = stats['macro']
    return (f"Матчи с {stats['first']} по {stats['last']}. Игр — {stats['n']}, игровых дат — {stats['days']}, "
            f"недель с матчами — {stats['weeks']}. Лиг — {macro['leagues']}, "
            f"из них с малой выборкой — {macro['limitedLeagues']}.")


def text(lines):
    return '\n\n'.join(lines)+'\n'


def outcomes(source, reports, review):
    lines = header(source,'Исходы основного времени')
    lines += ['Потери и ECE приведены в долях. Чем меньше значение, тем лучше. '
              'В столбцах «поровну» каждая лига имеет одинаковый вес. Доля совпадений учитывает '
              'только единственные максимумы. Равные лидеры участвуют в оценке вероятностей.',
              'Парные разности рассчитаны на тех же играх, что и сравниваемая база. Отрицательная '
              'разность означает меньшие потери первого метода. В скобках показаны 95% интервалы '
              'по календарным неделям. Прочерк означает отсутствие оценки или недостаток блоков. '
              'Выборки пересекаются. Их нельзя суммировать.']
    for period in PERIODS:
        total = reports[period]['total']
        lines.extend([window(period), f"Из {total['targets']} пригодных результатов прогноз v1 возможен для "
                       f"{total['availableV1']}. Все шесть методов доступны для {total['complete']}."])
        if not total['availableV1']:
            continue
        for cohort, methods in [('eligible',BROAD), ('matched',ALL)]:
            group = total[cohort]
            lines += ['### '+COHORTS[cohort],size(group)]
            if not group['n']:
                continue
            values = []
            for name in methods:
                m, avg = group['models'][name],group['macro']['models'][name]
                hits = f"{m['correct']}/{m['denominator']}" if m['denominator'] else '—'
                values.append([NAMES[name],f(m['brier']),f(m['logloss']),f(m['ece']),
                               f(avg['brier']),f(avg['logloss']),f(avg['ece']),hits,m['ties']])
            lines.append(table(['Метод','Brier','Log loss','ECE','Brier поровну','Log loss поровну',
                                'ECE поровну','Совпало','Без лидера'],values))
            comparisons = []
            for key,pair in sorted(group['paired'].items()):
                a,b = key.split('-')
                comparisons.append([NAMES[a]+' − '+NAMES[b], change(pair,'brier'),change(pair,'logloss')])
            lines.append(table(['Разность','Δ Brier [95%]','Δ log loss [95%]'],comparisons))
            if cohort == 'matched':
                leagues = [r['matched'] for r in reports[period]['byLeague'].values() if not r['matched']['limited']]
                lines.append('Для лиг с минимум 100 матчами и 20 датами показано количество лиг, '
                             'где обе потери меньше, обе больше или результат смешанный относительно v1. '
                             'Это описание устойчивости знака. Значимость по отдельным лигам не заявлена.')
                splits = []
                for name in methods:
                    if name=='v1':
                        continue
                    def directions(league):
                        return [league['models'][name][k]-league['models']['v1'][k] for k in PLAN['metrics']]
                    lower = sum(max(directions(q))<0 for q in leagues)
                    higher = sum(min(directions(q))>0 for q in leagues)
                    splits.append([NAMES[name],lower,higher,len(leagues)-lower-higher])
                lines.append(table(['Метод','Обе меньше','Обе больше','Смешанный или равный результат'],splits))
    lines += ['## Дополнительная проверка после основного расчёта',
              'Для оценки чувствительности к зависимости соседних недель они объединены в непересекающиеся '
              'группы по четыре с первого понедельника выборки. Нужны восемь непустых групп. '
              'Показаны только интервалы разностей против v1. Критерий исходного плана сохранён.']
    values = []
    for period in PERIODS:
        for cohort,method in [('eligible','partial'), ('matched','learned')]:
            result = review['sensitivity'][period][cohort]
            if result:
                check = result[method]['fourWeekVsV1']
                values.append([WINDOWS[period],COHORTS[cohort],NAMES[method],ci(check['brier']),ci(check['logloss'])])
    lines.append(table(['Период','Выборка','Метод','Δ Brier [95%]','Δ log loss [95%]'],values))
    return text(lines)


def reliability(source, reports, review):
    lines = header(source,'Калибровка исходов')
    lines += ['Для каждого из трёх исходов отдельно показаны средняя вероятность, фактическая частота и '
              'число матчей. Интервалы Уилсона описывают частоту в группе. Они не учитывают зависимость '
              'матчей. Номер интервала определяется до округления вероятности, правая граница открыта, '
              'кроме последней группы. Пустые группы пропущены и сохранены в `outcomes.json.gz`.',
              'Смещение равно средней вероятности за вычетом частоты. Интервалы для смещения и разности '
              'ECE с v1 получены дополнительной парной проверкой по неделям. Для ECE использованы '
              'десять групп и равные веса П1, Х и П2. ECE зависит от объёма и границ групп, а '
              'его абсолютные отклонения дают смещение на малых выборках. Это описательная проверка.']
    for period in PERIODS:
        total = reports[period]['total']
        if not total['availableV1']:
            continue
        lines.append(window(period))
        for cohort, methods in [('matched',ALL),('eligible',BROAD)]:
            stats = total[cohort]
            if cohort == 'eligible' and stats['fixtureSha256']==total['matched']['fixtureSha256']:
                lines.append('Здесь выборка v1 совпадает с выборкой шести методов.')
                continue
            lines.extend(['### '+COHORTS[cohort],size(stats)])
            if not stats['n']:
                continue
            bias = []
            for name in methods:
                entry = review['sensitivity'][period][cohort][name]
                signed = entry['meanProbabilityMinusObserved']
                delta = entry.get('eceMinusV1')
                bias.append([NAMES[name],f(stats['models'][name]['ece']),
                             f(delta['delta'])+' '+ci(delta['interval95']) if delta else '—',
                             *[f(signed[k]['mean'])+' '+ci(signed[k]['interval95']) for k in CLASSES]])
            lines.append(table(['Метод','ECE','Δ ECE к v1 [95%]','П1 [95%]','Х [95%]','П2 [95%]'],bias))
            for label in CLASSES:
                lines.append('#### '+EVENTS[label])
                values = []
                for name in methods:
                    calibration = stats['models'][name]['calibration'][label]
                    for i,b in enumerate(calibration['bins']):
                        if b['n']:
                            values.append([NAMES[name],f'{10*i}–{10*(i+1)}%', b['n'],b['hits'],
                                           f(b['predicted']),f(b['observed']),ci(b['wilson95'])])
                lines.append(table(['Метод','Группа','Игр','Событий','Прогноз','Частота','Уилсон 95%'],values))
    return text(lines)


def coverage_tables(source, meta, review, reports):
    lines = header(source,'Доступность истории и прогнозов по лигам')
    counts = review['total']
    raw = sum(l['raw'] for l in meta['leagues'].values())
    rejected = sum((Counter(l['excluded']) for l in meta['leagues'].values()),Counter())
    reasons = {
        'cross_division_fixture':'Обе копии переходного матча в разных лигах',
        'missing_or_inconsistent_utc':'Нет надёжного времени начала UTC',
        'future':'Дата в будущем относительно среза',
        'outside_season':'Дата за пределами указанного сезона',
        'unscored':'Нет счёта основного времени',
        'invalid_teams':'Не определены разные участники',
        'extra_time_or_penalties':'Дополнительное время или пенальти'}
    lines += [f"В архиве {raw} записей. После проверки сохранено {counts['accepted']} результатов, "
              f"прогнозы v1 воспроизведены для {counts['v1']}. Для обучения поправок доступны "
              f"{counts['training']} прогнозов. В трёхдневный промежуток между обучением и проверкой "
              f"попали ещё {counts['embargo']} прогнозов. Они исключены из настройки и оценки.",
              table(['Почему строка исключена до расчёта','Строк'],
                    [[reasons[k],v] for k,v in sorted(rejected.items())]),
              'В разбивке по лигам показан весь архив. Нехватка истории подсчитана единожды для каждой '
              'игры. Сначала проверяется минимум 15 игр лиги, затем минимум две домашние игры хозяев '
              'и две гостевые игры гостей. Дата отражает последнюю пригодную игру в архиве. '
              'Ни один архив не удостоверяет свежесть данных для текущего матча.',
              'Идентификаторы PR #3 и приложения служат для сопоставления дивизионов. Совпадение кода '
              'не означает совпадения охвата сезонов или команд. В столбце «Принято» оставлены только '
              'валидные результаты. Столбец «Повторы» входит в исключения до расчёта. '
              'См. [правило идентичности](../identity-correction.md) и [реестр](coverage.json).']
    values = []
    for code,league in meta['leagues'].items():
        inv = review['byLeague'][code]
        skipped = inv['unavailableV1']
        values.append([code, (league['country']+' · ' if league['country'] else '')+league['name'],
                       league['archiveCode'] or '—',league['appCode'] or '—',league['lastDate'] or '—',
                       league['raw'],league['excluded'].get('cross_division_fixture',0),
                       inv['accepted'],inv['v1'],inv['training'],inv['embargo'],
                       *[skipped.get(k,0) for k in ('league_under_15','home_under_2','away_under_2','both_sides_under_2')]])
    lines.append(table(['Код','Соревнование','PR #3','Приложение','До','Вход','Повторы','Принято','v1','Обучение',
                        'Зазор','Лига <15','Дом <2','Выезд <2','Обе <2'],values))
    lines.extend(['## По периодам',
                  '«Игры» обозначают принятые результаты периода. Brier, log loss и ECE v1 рассчитаны '
                  'по всем доступным v1. Изменение Brier при частичном объединении относится к той же '
                  'выборке. Для обучаемого Poisson разности с v1 относятся только к пересечению шести '
                  'методов. Все интервалы вычислены по неделям, прочерк означает недостаток данных. '
                  'Звёздочка у объёма отмечает менее 100 игр или 20 дат. Строки без результатов отражают '
                  'пробел в календаре источника. Данные всех шести методов, включая оба вида потерь, '
                  'доступны в [таблице по лигам](league-scores.csv).'])
    for period in PERIODS:
        if not reports[period]['total']['targets']:
            continue
        lines.append(window(period))
        values = []
        for code,report in sorted(reports[period]['byLeague'].items()):
            wide, match = report['eligible'],report['matched']
            def n(group):
                return str(group['n'])+('⁎' if group['n'] and group['limited'] else '')
            v1 = wide['models'].get('v1',{})
            values.append([code, report['targets'],n(wide), n(match),wide['weeks'],match['weeks'],
                           *[f(v1.get(k)) for k in ('brier','logloss','ece')],
                           change(wide['paired']['partial-v1'],'brier') if wide['n'] else '—',
                           *[change(match['paired']['learned-v1'], k) if match['n'] else '—' for k in PLAN['metrics']]])
        lines.append(table(['Код','Игры','v1','Шесть','Недели v1','Недели шести','Brier v1','Log loss v1',
                            'ECE v1','Δ Brier частичная','Δ Brier обучаемый','Δ log loss обучаемый'],values))
    return text(lines)


def csv_scores(source, reports):
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\n')
    writer.writerow(['source','period','league','cohort','model','source_targets','n','matchdays','weeks','limited',
                     'brier','logloss','ece','eligible_top','correct','ties','comparison','delta_brier',
                     'brier_low','brier_high','delta_logloss','logloss_low','logloss_high','fixture_sha256'])
    for period in PERIODS:
        for code,report in sorted(reports[period]['byLeague'].items()):
            for cohort,methods in [('eligible',BROAD),('matched',ALL)]:
                stats = report[cohort]
                for name in methods:
                    if not stats['n']:
                        continue
                    m = stats['models'][name]
                    key = 'v1-base' if name=='v1' else name+'-v1'
                    delta = []
                    for metric in PLAN['metrics']:
                        if name == 'base':
                            # Keep one orientation only. v1-base is reported on the v1 row.
                            delta.extend([None]*3)
                        else:
                            pair = stats['paired'][key][metric]
                            delta.extend([pair['delta'],*(pair['interval95'] or [None,None])])
                    writer.writerow([source,period,code,cohort,name,report['targets'],stats['n'],stats['days'],
                                     stats['weeks'],stats['limited'],m['brier'],m['logloss'],m['ece'],
                                     m['denominator'],m['correct'],m['ties'],key if name!='base' else None,
                                     *delta,stats['fixtureSha256']])
    return buf.getvalue()


def goals(source,reports,secondary):
    lines = header(source,'Ожидаемые голы, события и счёт')
    lines += ['Для каждой строки используются все матчи с допустимой v1 в соответствующем периоде. '
              'Сравнение охватывает проверяемые выходы существующей модели по основному времени. '
              'Ожидаемое число голов модели не равнозначно метрике качества ударов xG.',
              'Для средних голов и полной сетки счёта контроль использует средние лиги с весами v1. '
              'Для отдельных событий контроль — взвешенная частота события с одной добавкой к каждому '
              'бинарному исходу. Поэтому контроль для отдельного П1 может отличаться от П1 '
              'в трёхклассовой частотной модели. У бинарного Brier учитываются оба класса, диапазон от 0 до 2.',
              'Δ означает потерю v1 за вычетом контрольной потери. Интервалы 95% построены по неделям. '
              'Взаимодополняющие события дают одинаковые потери. Интервалы описательные, без поправки '
              'за множественные сравнения.']
    for period in PERIODS:
        t = secondary[period]['total']
        if not t['n']:
            continue
        if set(t['events']) != set(EVENTS):
            raise ValueError('An event is missing')
        lines.extend([window(period),size(reports[period]['total']['eligible']),'### Ожидаемые голы'])
        values = []
        for side, title in [('home','Хозяева'),('away','Гости'),('total','Сумма')]:
            for method in ('v1','base'):
                x = t['expectedGoals'][side][method]
                values.append([title,'v1' if method=='v1' else 'Лига',
                               *[f(x[k]) for k in ('predicted','observed','bias','mae','rmse','poissonDeviance')]])
        lines.append(table(['Голы','Метод','Прогноз','Факт','Смещение','MAE','RMSE','Девианс Пуассона'], values))
        lines.extend(['### Точный счёт',
                      'Потери используют всю сетку от 0 до 20 голов каждой команды. Для частоты '
                      'совпадения самого вероятного счёта исключены только ничьи между модами распределения.'])
        values = []
        for method in ('v1','base'):
            x = t['score'][method]
            mode = x['topScore']
            values.append(['v1' if method=='v1' else 'Лига', f(x['brier']), f(x['logloss']),
                           mode['n'], x['tiedModes'], f(mode['meanProbability']),f(mode['observed']),f(mode['ece'])])
        lines.append(table(['Метод','Brier','Log loss','Одна мода','Несколько мод','Вероятность моды',
                            'Частота совпадения','ECE моды'],values))
        lines.append('Δ Brier '+change(t['score']['paired'],'brier')+'. Δ log loss '+change(t['score']['paired'],'logloss')+'.')
        lines.append('### События основного времени')
        values = []
        for key,title in EVENTS.items():
            e = t['events'][key]
            v,b = e['v1'],e['base']
            values.append([title, f(v['calibration']['meanProbability']),f(v['calibration']['observed']),
                           f(v['calibration']['ece']),f(b['calibration']['ece']),
                           f(v['brier']),f(b['brier']),change(e['paired'],'brier'),
                           f(v['logloss']),f(b['logloss']),change(e['paired'],'logloss')])
        lines.append(table(['Событие','Прогноз v1','Частота','ECE v1','ECE базы','Brier v1','Brier базы',
                            'Δ Brier [95%]','Log loss v1','Log loss базы','Δ log loss [95%]'],values))
    return text(lines)


def render(source,path):
    meta,_,reports,secondary = artifacts(path,source)
    review = json.loads((path/'review.json').read_bytes())
    if review['source'] != source or review['planSha256'] != PLAN_SHA:
        raise ValueError('Unexpected review identity')
    return {'outcomes.md':outcomes(source,reports,review),
            'reliability.md':reliability(source,reports,review),
            'goals.md':goals(source,reports,secondary),
            'coverage.md':coverage_tables(source,meta,review,reports),
            'league-scores.csv':csv_scores(source,reports)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reports', type=Path, required=True)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    for source in TITLES:
        folder = args.reports/source
        for name,contents in render(source,folder).items():
            if args.check:
                if (folder/name).read_bytes() != contents.encode():
                    raise ValueError('Table does not match its report: '+str(folder/name))
            else:
                (folder/name).write_text(contents,encoding='utf-8')
