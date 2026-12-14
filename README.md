# VUStBench

Полигон для сравнения проектов развития территорий. Приложение рассчитывает показатели и шесть групп риска, показывает исходное и проектное состояния на карте и выгружает результат в JSON.

В [основной ветке](https://github.com/Mvin8/vustbench-app/tree/main) сохранён исходный снимок проекта. Разработка и расчёты Петербурга находятся в [dev](https://github.com/Mvin8/vustbench-app/tree/dev).

## Запуск

Нужны Docker с Compose и исходные слои в локальном каталоге `data/`. Каталоги `data/`, `synthetic-data/`, `artifacts/` и файлы модели исключены из Git.

```sh
git clone --branch dev https://github.com/Mvin8/vustbench-app.git
cd vustbench-app
# После размещения локальных данных
docker compose up --build -d
```

[Приложение](http://localhost:8080/) · [Документация API](http://localhost:8000/api/docs)

По умолчанию результаты хранятся в томе Docker. Для работы с файлами на компьютере создайте каталог `artifacts/` с правами записи для контейнера и задайте `VUSTBENCH_ARTIFACTS_HOST=./artifacts` в `.env`. Параметр `VUSTBENCH_PREPARE_BASELINE=0` пропускает подготовку при старте. Для демонстрационного сценария во вкладке «Загрузка данных» достаточно локального `data/blocks.geojson`.

## Петербург

Для городского расчёта нужны `blocks.geojson`, `buildings.geojson`, `bn_service_types.json`, слои `services/*.geojson` и пешеходная сеть `walk.urbangraph` в `data/`. Каталог показателей и версии методик находятся в `config/`. Численность берётся из `population_balanced`. Здания привязываются к фиксированным кварталам по внутренней точке. В общую численность города входят и здания вне кварталов. Плотность относится к площади и жителям кварталов.

Для прогноза дополнительно нужны следующие файлы в `data/`.

- `functional_zones.geojson` и `land_use_rules.json` для функциональных зон.
- `models/catboost_land_value_no_services.cbm` для прогноза по 101 признаку без сервисов. Файл модели и набор кварталов проверяются по SHA-256 из [паспорта](config/land_value.json).
- `public_transport.urbangraph` с общественным транспортом либо доступ к OpenStreetMap через IduEdu. При подготовке IduEdu использует готовую пешеходную сеть, добавляет маршруты и переходы, сохраняет граф и матрицу времени в `artifacts/intermodal/`. Источник маршрутов © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright).

Для модели земли BlocksNet восстанавливает неизвестную этажность одним этажом, неизвестную жилую площадь жилого здания принимает равной 90% поэтажной. Население сохраняется. Оценки помечены в выгрузке. Площадь меньше 1 м² исключается из прогноза по пилотному правилу. Фрагменты до 10 м² с прогнозом отмечаются для проверки. Участки без интермодальной доступности не получают цену. Цена за м² для территории равна суммарной стоимости участков с прогнозом, делённой на их суммарную площадь.

В проекте Петербурга инвестиционный риск зависит только от капитализации. Для суммы до проекта B и после проекта S риск равен `min(1, max(0, (B - S) / B))`. При нулевой исходной стоимости или неполном покрытии риск неизвестен. Для проекта, соседей и объединённой зоны до 3 км результаты показаны отдельно. Методика использует четыре радиуса между центроидами кварталов. Для контрольного примера сохранена прежняя версия методики.

[Спецификация расчёта](openspec/changes/spb-land-value-and-indicators/design.md) · [Формат проекта](openspec/changes/scenario-risk-mvp/scenario-input.md)

## Результаты

- `artifacts/indicators.csv` и `artifacts/indicators.json` содержат 114 строк с причинами пропусков. Дополнительные метрики застройки находятся в разделе `block_metrics` файла JSON.
- `artifacts/block_statistics.csv` содержит площадь, население, плотность и показатели застройки каждого квартала по исходным данным.
- `artifacts/land/<версия>/` содержит `summary.json`, прогнозы с признаками в `blocks.csv` и `blocks.parquet`, а также список объектов для проверки в `review.csv`.
- `GET /api/indicators` возвращает каталог в `items`, дополнительные показатели в `derived`. Карта использует `GET /api/indicators/{id}/layers/blocks`. Состояния сценария доступны по `GET /api/scenarios/{id}/layers/blocks?metric=land_value&state=delta`.

## Локальная разработка

Расчётное ядро находится в `packages/vustbench-core/`, FastAPI в `backend/`, веб-интерфейс в `frontend/`. Для Python 3.12, Git и Node.js выполните команды из корня проекта.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -c constraints.txt -e './packages/vustbench-core[test]' -e './backend[test]'
.venv/bin/python scripts/install_urbanomy.py
.venv/bin/python -m pip check
.venv/bin/python -m vustbench_app prepare
.venv/bin/python -m pytest packages/vustbench-core/tests backend/tests -q
VUSTBENCH_TEST_CITY=1 .venv/bin/python -m pytest backend/tests/test_land.py -q
npm --prefix frontend ci
npm --prefix frontend run build
openspec validate spb-land-value-and-indicators --strict
```

[Установщик Urbanomy](scripts/install_urbanomy.py) берёт закреплённый коммит ветки dev и согласует требование к BlocksNet с ревизией ядра во временной копии метаданных. Дополнительный тест с `VUSTBENCH_TEST_CITY=1` требует подготовленных данных Петербурга и создаёт локальные контрольные сценарии с явной отметкой о синтетическом проекте.
