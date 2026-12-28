# Воспроизведение проверки ничьих

Исследовательская ветка `research/draw-calibration` в [PR #6](https://github.com/FoXsYsOfficial1909/Footpredict/pull/6) продолжает [PR #5](https://github.com/FoXsYsOfficial1909/Footpredict/pull/5) с [7b770b2](https://github.com/FoXsYsOfficial1909/Footpredict/commit/7b770b27b200de61edbd5e6795df3b5ed2c2c3c5). [PR #4](https://github.com/FoXsYsOfficial1909/Footpredict/pull/4) с отдельной логикой публичных долей не требуется. Результаты не попадают в сайт или Worker.

| Шаг | Сохранённая версия |
| --- | --- |
| Протокол до настройки и оценки | [3ab0eef](https://github.com/FoXsYsOfficial1909/Footpredict/commit/3ab0eefb78756d91617b064c58e855e204c0181b) |
| Поиск поздних источников до чтения новых счетов | [ae79ba5](https://github.com/FoXsYsOfficial1909/Footpredict/commit/ae79ba5d18987d0e82d2ff994f89358626876d58) |
| Замороженные поправки по двум источникам | [27bad7a](https://github.com/FoXsYsOfficial1909/Footpredict/commit/27bad7ab372aac361c0b8c5d0a1f8bba562204ee) |
| Оценка ранее просмотренных периодов | [94fcf46](https://github.com/FoXsYsOfficial1909/Footpredict/commit/94fcf4655bb79b6ff2a01c5020595f25ded1baee) |
| Идентичности клубов и открытый календарь | [e06cf7e](https://github.com/FoXsYsOfficial1909/Footpredict/commit/e06cf7ec71306da632f2d1d4192239f934f597fa), [0049dfe](https://github.com/FoXsYsOfficial1909/Footpredict/commit/0049dfe37bffaf5e739a3e01b22892827b46ef20) |
| Обнаруженное пересечение и пересчёт с исключением ранних дат | [6c2f0a9](https://github.com/FoXsYsOfficial1909/Footpredict/commit/6c2f0a9117597a0c4d668df0652c72318aab1445), [547008c](https://github.com/FoXsYsOfficial1909/Footpredict/commit/547008c9deec324887a3358be851992c65b602d2) |
| План дополнительной диагностики и проверка журнала | [7e57694](https://github.com/FoXsYsOfficial1909/Footpredict/commit/7e576943723e78a26601ae8a3965d9417fd23240) |
| Отчёты, тесты и охват всего позднего календаря | [bd68cab](https://github.com/FoXsYsOfficial1909/Footpredict/commit/bd68cab0ee7c11f8917a7b1b8f8be352eb49996d), [6f78891](https://github.com/FoXsYsOfficial1909/Footpredict/commit/6f78891b90cbeea34ba66e03ed9b1451a1490463) |

Команды выполняются в Bash из корня ветки. Использованы Linux, Python 3.12.14, NumPy 2.3.5, SciPy 1.17.0 и Node.js 24.19.0. Зависимости Python перечислены в [requirements-research.txt](../../../requirements-research.txt). Параллелизм численных библиотек ограничен одним потоком для повторяемости. Изменение версии библиотек, округления или сжатия может нарушить побайтовое совпадение.

## Без скачивания данных

```bash
set -eo pipefail
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
REPORT=docs/research/draw-calibration-2026-12-27
node --test tests/draw-late.test.mjs
python3 -m unittest discover -s tests -p 'test_draw*.py' -v
python3 -m research.draw_calibration.verify
python3 -m research.draw_calibration.tables --check
```

Проверяются контрольные суммы входов и архивов отчётов, знаменатели, калибровка, причины исключений, пороги по лигам и правило сохранения v1. Для варианта без прошлого сезона программа воспроизводит все 336 попыток прогноза через [точку входа Worker](../../../scripts/replay_draw_late.mjs) с `frozenV1Forecast`. Оригинальный расчёт и независимая реализация сетки Пуассона должны совпасть. Повторно сверяются точные наборы истории, 299 прогнозов, 37 исключений, все метрики и недельные интервалы.

## Повторение с двумя исходными архивами

Используйте каталоги с закреплёнными версиями из [инструкции PR #5](../league-calibration-2026-12-27/reproduce.md#получение-двух-закреплённых-открытых-срезов). В следующих командах `OUT` указывает на каталог с подкаталогами `football-results-dataset` и `football.json`. Если проверенные файлы `replay/charts` и `replay/openfootball` уже есть, повторять два вызова `league_audit.replay` не нужно. Для другого места хранения укажите путь к родительскому каталогу этих двух подкаталогов в `REPLAY`.

```bash
set -eo pipefail
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
REPORT=docs/research/draw-calibration-2026-12-27
CHARTS="$OUT/football-results-dataset"
OPENFOOTBALL="$OUT/football.json"
REPLAY="${REPLAY:-$OUT/replay}"
WORK="$(mktemp -d)"

if [ ! -f "$REPLAY/charts/manifest.json" ]; then
  python3 -m research.league_audit.replay --source charts --root "$CHARTS" --output "$REPLAY"
fi
if [ ! -f "$REPLAY/openfootball/manifest.json" ]; then
  python3 -m research.league_audit.replay --source openfootball --root "$OPENFOOTBALL" --output "$REPLAY"
fi

python3 -m research.league_audit.crosscheck --source charts --root "$CHARTS" --replay "$REPLAY"
python3 -m research.league_audit.crosscheck --source openfootball --root "$OPENFOOTBALL" --replay "$REPLAY"
python3 -m research.draw_calibration.prepare --charts "$CHARTS" --openfootball "$OPENFOOTBALL" \
  --replay "$REPLAY" --output "$WORK/clean"
cmp "$WORK/clean/inventory.json" "$REPORT/inventory.json"
python3 -m research.draw_calibration.models --input "$WORK/clean" --output "$WORK/frozen"
for f in charts-model.json openfootball-model.json; do
  cmp "$WORK/frozen/$f" "$REPORT/$f"
done

python3 -m research.draw_calibration.historical --input "$WORK/clean" --output "$WORK/results"
python3 -m research.draw_calibration.later --charts "$CHARTS" --openfootball "$OPENFOOTBALL" \
  --output "$WORK/results"
python3 -m research.draw_calibration.bin_check --charts "$CHARTS" --openfootball "$OPENFOOTBALL" \
  --clean "$WORK/clean" --output "$WORK/results"
python3 -m research.draw_calibration.tables --reports "$WORK/results"
for f in "$WORK/results"/*; do
  cmp "$f" "$REPORT/$(basename "$f")"
done
python3 -m research.draw_calibration.crosscheck --charts "$CHARTS" --openfootball "$OPENFOOTBALL" \
  --clean "$WORK/clean"
```

При повторном прогоне из другого рабочего каталога 28 декабря получены побайтово одинаковые [инвентарь](inventory.json), [параметры Football Charts](charts-model.json), [параметры OpenFootball](openfootball-model.json), три сжатых отчёта, диагностика и производные таблицы. Оценка загружает только закреплённые версии параметров, поэтому их сравнение с результатом обучения обязательно.

После удаления междивизионных копий и обеих сторон 184 конфликтов до построения истории осталось 76 560 результатов Football Charts и 21 382 OpenFootball. V1 воспроизводится для 70 834 и 19 376 соответственно. Это отдельные, частично пересекающиеся массивы за все годы, включая обучение. Исключения повторно сверяются с [результатами сверки архивов](../league-calibration-2026-12-27/source-check.json). Для затронутых лиг история строится заново, для остальных используется только проверенный по SHA-256 кэш. Совпадение результатов и идентичностей v1 во всех периодах сверяется с [анализом ничьих PR #5](../league-calibration-2026-12-27/draws.md).

[Второй расчёт](../../../research/draw_calibration/crosscheck.py) проверяет условие минимума регуляризованной функции потерь у замороженных параметров. По тем же входным данным и прогнозам Worker он отдельно нормирует шансы, считает ошибки по каждой игре и разбивает даты по ISO-неделям. Для проверки границ интервала он сортирует повторные оценки и линейно интерполирует соседние значения. Совпали 1 139 сравнений с v1 и 8 016 двусторонних интервалов разностей по 470 непустым группам. Сюда входят отдельные лиги, их общие итоги и пересекающиеся варианты истории. Числа описывают объём проверки реализации. Независимых данных этот расчёт не добавляет.

## Дополнительная проверка происхождения

Для воспроизведения метрик достаточно закреплённых версий двух архивов и включённой [открытой таблицы](openligadb/README.md). Следующие проверки используют только уже существующие локальные копии, не вызывают внешние сервисы и не требуются для расчёта метрик.

- При наличии двух исторических объектов Git из [overlap.json](overlap.json) команда `python3 -m research.draw_calibration.audit_history` проверяет 86 снимков гостевых метрик и 633 карточки из веток отчётов. При обычном поверхностном клонировании этих объектов может не быть.
- При наличии сохранённых ранее ответов гостевого режима в каталоге `GUEST` команда `python3 -m research.draw_calibration.audit_history --guest "$GUEST" --charts "$CHARTS"` дополнительно проверяет SHA-256 файлов `history.json` и `guest-quality.json`. Она сверяет 306 и 47 результатов по двум сезонам по идентичностям команд и времени. Сырые ответы в репозиторий не включены. Полнота журнала вне проверенных копий неизвестна.
- При наличии исходного локального кэша `CACHE` с ответами OpenLigaDB и национальными файлами OpenFootball можно проверить саму проекцию. Поставщик может исправить записи задним числом. Свежие ответы для этого не подходят.

```bash
python3 -m research.draw_calibration.archive --input "$CACHE" --output "$WORK/open-results"
for f in inputs.json regulation.csv late-window.json; do
  cmp "$WORK/open-results/$f" "$REPORT/openligadb/$f"
done
```

Сопоставление с ранним календарём OpenFootball дало 36 пар в первой Бундеслиге и 63 в Эредивизи. Различий в счёте нет. Для остальных четырёх лиг такой сверки нет. Для поздних целей нет второго сплошного источника. Неизвестная зона времени изменения OpenLigaDB трактуется с запасом +14 часов относительно числового времени как UTC. В историю допускается только результат, чьё обновление уже доступно за сутки до старта, при условии что от начала предыдущей игры прошло не менее четырёх часов. В отсутствие точного времени в старых архивах применяется запас в четыре календарных дня. Такие ограничения не восстанавливают версии записей, которых поставщик не сохранил.

## Общие тесты и гостевой экран

28 декабря прошли 395 тестов Python и 202 теста Node.js. Из них 33 и 6 соответственно относятся к проверке ничьих. Включены границы периода, расхождение даты с началом встречи, разделение сезонов, одновременные матчи, повторные записи, конфликт счёта, недостаточная история, границы групп и интервалы. Время исправления в долях миллисекунды округляется вверх, чтобы запись на одну микросекунду позже отсечения не становилась доступной преждевременно. Повторная проверка после добавления этого условия не изменила ни один агрегат.

```bash
python3 -m unittest discover -s tests
node --test tests/*.test.mjs
python3 scripts/build_site.py --check
python3 scripts/build_sources.py
git diff --exit-code -- worker/research-sources.mjs
git diff --exit-code 7b770b27b200de61edbd5e6795df3b5ed2c2c3c5 -- worker .github index.html product-v2.js forecast-markets.js forecast-display.js
git diff --check
```

Отдельная команда `python3 tests/browser_draw_isolation.py "$GUEST"` требует Playwright, Chromium и сохранённых ранее ответов `guest-quality.json`, `PL-2025.json`, `PL-2026.json` и `PL-2025.meta.json`, `PL-2026.meta.json`. Проверены 320, 390 и 1280 пикселей. На каждой ширине проверены три подписи вероятностей v1 у всех 20 карточек, открытие и закрытие каждой, вероятность ничьей внутри и отсутствие горизонтальной прокрутки. Страница `/app/` получена из локального Worker, все запросы перехватывались в браузере. Это проверка неизменности гостевого режима по реальным сохранённым данным. Текущая удалённая D1, развёртывание и новая публичная проекция PR #4 здесь не проверялись.

## Выходные файлы и источники

[Сводка JSON](summary.json) содержит границы, половины периодов, результаты при равном весе обеспеченных лиг и все условия решения. [Сравнения CSV](summary.csv), [метрики лиг](leagues.csv), [охват](coverage.csv), [поздняя выборка](late-coverage.csv), [частотные группы](reliability.csv) и [диагностика групп v1](bin-check.json) пересобираются из трёх сжатых отчётов и дополнительных расчётов. Вариант `priorOnCommon` ограничен теми же играми, на которых доступна история только текущего сезона. Его знаменатель условный. Пустые значения интервалов означают недостаток недель. [Контрольные суммы](output-checksums.json) привязаны к файлам отчёта.

- Damir Devetak, [Football Charts, Football Match Results and Goal Timing, 92 Leagues, 2026.12](https://github.com/ddevetak/football-results-dataset/tree/6c393d702874b64aaac22fd5927b10806cd5c84a), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Результаты отфильтрованы, сопоставлены и агрегированы.
- OpenFootball contributors, [football.json](https://github.com/openfootball/football.json/tree/d2e7f3a19cc33c927bc094a6206e6251475cfa20) и [11 национальных файлов](openfootball-files.json), [CC0](https://creativecommons.org/publicdomain/zero/1.0/). 28 декабря 2026 года головы веток по умолчанию обоих основных репозиториев и четырёх национальных совпадали с указанными версиями.
- Data from [OpenLigaDB](https://www.openligadb.de), licensed under [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/). Производная [таблица результатов](openligadb/regulation.csv) предоставляется на тех же условиях. [Состав данных и лицензия](openligadb/README.md).
