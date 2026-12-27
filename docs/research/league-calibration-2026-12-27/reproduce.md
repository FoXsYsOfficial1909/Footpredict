# Как воспроизвести исследование

Ветка `research/league-calibration-audit` в [PR #5](https://github.com/FoXsYsOfficial1909/Footpredict/pull/5) продолжает `feature/archive-league-coverage` из [PR #3](https://github.com/FoXsYsOfficial1909/Footpredict/pull/3). Базовый коммит — `e755a8be740a8cf17e4ba98fa1c74b9be549877e`. Ветка отделена от изменений сайта в PR #4.

| Этап | Коммит |
| --- | --- |
| План до просмотра результатов эксперимента | [0f58061](https://github.com/FoXsYsOfficial1909/Footpredict/commit/0f5806173da631c4c6b70abeb4101bdeb1350cdb) |
| Чтение локальных источников, воспроизведение, сравнение | [bc1dd32](https://github.com/FoXsYsOfficial1909/Footpredict/commit/bc1dd32a6030f4916e19849aa93390c11a166d59) |
| Сохранённые агрегаты, параметры и контрольные суммы | [cda6d08](https://github.com/FoXsYsOfficial1909/Footpredict/commit/cda6d08b2c2fbaba70d58295e11200568140e98d) |
| Проверка времени, границ, совпадения выборок и неопределённости | [bed1b09](https://github.com/FoXsYsOfficial1909/Footpredict/commit/bed1b09782118be664196858090eabda5006e2a0) |
| Независимое численное воспроизведение v1 | [605279e](https://github.com/FoXsYsOfficial1909/Footpredict/commit/605279e3821ddab3cda381a781f5fd32a71cadd5) |
| Отчёты, дополнительные проверки и CSV по лигам | [8b85887](https://github.com/FoXsYsOfficial1909/Footpredict/commit/8b858874c28d3963d5092869d11e566ceef0d439) |

Использованы Linux, Python 3.12.14, NumPy 2.3.5, SciPy 1.17.0 и Node.js 24.19.0. Команды выполняются из корня исследовательской ветки в Bash. Для чистого окружения установите зависимости из `requirements-research.txt` в отдельное окружение Python 3.12. Существующий каталог с исходниками можно использовать повторно. Программа сверяет SHA-256 файлов. Изменённые версии отклоняются до расчёта.

## Проверка сохранённых результатов без скачивания исходников

```bash
set -e
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
REPORT=docs/research/league-calibration-2026-12-27
node --test tests/league-audit.test.mjs
python3 -m unittest discover -s tests -p 'test_league_audit*.py' -v
python3 -m research.league_audit.tables --reports "$REPORT" --check
```

Проверяются целостность агрегатов, списки лиг и размеры выборок, совпадение идентификаторов внутри сравнения, расчёт средних, интервалы, все частотные группы и соответствие читаемых таблиц данным. Малые примеры проверяют отсечение по времени с точностью до миллисекунды, отсутствие влияния будущего счёта на v1 и обучаемую модель, разделение настройки и оценки, равенство лидеров и пустые выборки.

## Получение двух закреплённых открытых срезов

При наличии этих двух локальных каталогов пропустите загрузку. Сетевой доступ нужен только для получения публичных версий Git. Не требуются ключи, доступ к D1 или запросы к футбольному API. Старый загрузчик дивизионов из PR #3 в этом исследовании не вызывается.

```bash
OUT="$(mktemp -d)"
git init -q "$OUT/football-results-dataset"
git -C "$OUT/football-results-dataset" fetch --no-tags --depth=1 \
  https://github.com/ddevetak/football-results-dataset.git \
  6c393d702874b64aaac22fd5927b10806cd5c84a
git -C "$OUT/football-results-dataset" switch --detach FETCH_HEAD

git init -q "$OUT/football.json"
git -C "$OUT/football.json" fetch --no-tags --depth=1 \
  https://github.com/openfootball/football.json.git \
  d2e7f3a19cc33c927bc094a6206e6251475cfa20
git -C "$OUT/football.json" switch --detach FETCH_HEAD
```

Берётся редакция Football Charts 2026.12, которая содержит исправления более раннего выпуска. Для OpenFootball проверяется список из 81 основного файла лиг. Контрольная сумма списка считается по строкам из SHA-256 содержимого, двух пробелов, относительного пути и перевода строки, отсортированным по пути. Сведения о лицензиях и происхождении приведены в [протоколе](protocol.md) и [плане](plan.json). Сырые данные не включены в репозиторий.

## Полный расчёт в отдельном каталоге

```bash
set -e
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
REPORT=docs/research/league-calibration-2026-12-27
python3 -m research.league_audit.replay --source charts \
  --root "$OUT/football-results-dataset" --output "$OUT/replay"
python3 -m research.league_audit.replay --source openfootball \
  --root "$OUT/football.json" --output "$OUT/replay"

python3 -m research.league_audit.crosscheck --source charts \
  --root "$OUT/football-results-dataset" --replay "$OUT/replay"
python3 -m research.league_audit.crosscheck --source openfootball \
  --root "$OUT/football.json" --replay "$OUT/replay"

for source in charts openfootball; do
  python3 -m research.league_audit.report --source "$source" \
    --replay "$OUT/replay" --output "$OUT/summary"
done
python3 -m research.league_audit.review --replay "$OUT/replay" --reports "$OUT/summary"
python3 -m research.league_audit.tables --reports "$OUT/summary"
python3 -m research.league_audit.tables --reports "$OUT/summary" --check
for source in charts openfootball; do
  diff -qr "$REPORT/$source" "$OUT/summary/$source"
done
```

Входная точка `replay` вызывает `scripts/replay_league_audit.mjs`, который передаёт только допустимую историю и будущую фикстуру в `frozenV1Forecast` из `worker/index.mjs`. События рассчитываются через `forecastMarkets` из `forecast-markets.js`. Для разности логарифмических потерь используется натуральный логарифм с нижним ограничением вероятности 10⁻¹². Ничьи между лидерами определяются с допуском 10⁻¹². Формулы и пороги кандидатов зафиксированы в плане.

`crosscheck` независимо пересчитывает допущенную историю, веса, частоты лиги, голевые средние и распределение счёта по формуле с логарифмом факториала. Численная погрешность для проверки вероятностей должна быть меньше 10⁻¹⁰. Проверяются также граница и число обучающих матчей для модели атаки и защиты. Оптимизатор этой модели повторно запускается основным расчётом. В независимой проверке он заново не реализован.

Выполнены два полных расчёта в отдельных каталогах. Команда `diff -qr` подтвердила побайтовое совпадение промежуточных файлов по лигам, манифестов и конечных таблиц в указанной среде. На другом процессоре или с другими библиотеками последние разряды результатов оптимизатора и хеши бинарных файлов могут отличаться. При расхождении следует проверить версии и сопоставить численные результаты до выводов.

## Состав отчётов

В каждом из каталогов [charts](charts) и [openfootball](openfootball) находятся следующие файлы.

| Файл | Содержание |
| --- | --- |
| `artifacts.json` | Контрольные суммы четырёх основных артефактов и результат заранее заданного критерия |
| `coverage.json` | Данные источника, исключения, коды лиг, даты, сезоны и хеш каждого воспроизведения |
| `calibrators.json` | Ранние параметры, объёмы, последние даты и хеш обучающей выборки |
| `outcomes.json.gz` | Исходы, парные разности, агрегаты и калибровка каждой лиги за каждый период |
| `secondary.json.gz` | Бинарные события, счёт, ожидаемые голы и надёжность по каждой лиге |
| `review.json` | Учёт всех игр, смещения вероятностей, чувствительность к размеру временного блока |
| `coverage.md`, `outcomes.md`, `reliability.md`, `goals.md` | Читаемые отчёты |
| `league-scores.csv` | Обе выборки, методы, ошибки, доли, объёмы и парные интервалы по лигам |

В таблицах `eligible` означает все допустимые v1 с частотной базой и общими поправками. `matched` означает пересечение шести методов. Для каждой лиги и периода `fixture_sha256` внутри такой группы одинаков. Нулевое покрытие видно в `coverage.md`. В CSV отсутствуют строки без оценок. Столбец `comparison` задаёт направление разности. Пустые границы означают, что недель недостаточно или строка представляет саму базу.

## Междивизионные повторы и дополнительная проверка

Уточнение к плану сохранено в [bd398aa](https://github.com/FoXsYsOfficial1909/Footpredict/commit/bd398aa0aac9ec0a816d562a336a2d0d05a0c7b8). Реализация [d9ec3ca](https://github.com/FoXsYsOfficial1909/Footpredict/commit/d9ec3ca) исключает обе копии междивизионных матчей. [4edb589](https://github.com/FoXsYsOfficial1909/Footpredict/commit/4edb589be7c57d33e5b3e1b2c3792f4b49f37e89) фиксирует соответствия названий без учёта результатов. [17ce82b](https://github.com/FoXsYsOfficial1909/Footpredict/commit/17ce82b1b61e1f4d352616c39d255fe7b27462ac) заменяет таблицы исходного прохода. Используйте актуальную вершину ветки для воспроизведения всех файлов.

Следующие команды используют локальные каталоги из полного расчёта выше. При проверке гипотезы чувствительности на каждом из трёх затронутых дивизионов в каждом источнике сначала исключаются все спорные записи. Заново строится история, переобучаются локальные модели и все поправки. Для неизменённых лиг читаются проверенные файлы воспроизведения. Архивы не смешиваются. Состав выборок для анализа ничьих сверяется по хешу с соответствующей оценкой исходов.

```bash
python3 -m research.league_audit.agreement \
  --charts "$OUT/football-results-dataset" --openfootball "$OUT/football.json" \
  --replay "$OUT/replay" --reports "$OUT/summary" \
  --output "$OUT/summary/source-check.json" --draw-output "$OUT/summary/draws.json"
python3 -m research.league_audit.supplement --reports "$OUT/summary"
for name in source-check draws; do
  for ext in md csv json; do
    cmp "$REPORT/$name.$ext" "$OUT/summary/$name.$ext"
  done
done
python3 -m research.league_audit.supplement --check
```

При отсутствии исходных архивов последняя команда работает по сохранённым агрегатам. Два запуска анализа с исключением конфликтов дали идентичный файл `source-check.json`. В нём хранятся отдельные интервалы, число совпадений по лигам и контрольные суммы исключений. Файл `draws.json` содержит объёмы, суммы, калибровку по группам и парные потери для всех методов в обоих сценариях.

## Полная проверка проекта

```bash
node --test tests/*.test.mjs
python3 -m unittest discover -s tests
python3 scripts/build_site.py --check
python3 scripts/build_sources.py
git diff --exit-code -- worker/research-sources.mjs
git diff --check
```

На исследовательской ветке прошли 196 тестов Node и 362 Python. Проверки сборки и реестра прошли без изменений. Отдельно проверены 71 018 прогнозов v1 Football Charts и 19 560 OpenFootball. Проверки дополнительных показателей охватили 35 414 и 9 972 прогноза после 1 января 2025 года включительно. Сравнение не обращается к рабочему сервису и не подтверждает качество будущих предматчевых записей.
