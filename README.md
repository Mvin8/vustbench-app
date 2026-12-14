# VUStBench

Полигон для сравнения проектов развития территорий. Приложение рассчитывает показатели и шесть групп риска, показывает исходное и проектное состояния на карте и выгружает результат в JSON.

## Запуск

Нужны Docker с Compose и исходные слои в `data/`.

```sh
docker compose up --build -d
```

[Приложение](http://localhost:8080/) · [Документация API](http://localhost:8000/api/docs)

Во вкладке «Загрузка данных» нажмите «Посмотреть расчёт» в карточке «Готовый сценарий». Для примера достаточно `data/blocks.geojson`. Чтобы пропустить предварительный расчёт городских показателей, задайте `VUSTBENCH_PREPARE_BASELINE=0`.

## Данные и код

- `data/` хранит исходные слои, нормативы сервисов и графы. `synthetic-data/` содержит дополнительные тестовые входы. Обе папки локальные и игнорируются Git.
- `config/` содержит каталог показателей и версии методик. [Контракт сценарных файлов](openspec/changes/scenario-risk-mvp/scenario-input.md)
- Расчётное ядро находится в `packages/vustbench-core/`, API в `backend/`, веб-интерфейс в `frontend/`.

## Проверка

Команды для окружения с установленными зависимостями.

```sh
.venv/bin/python -m pytest packages/vustbench-core/tests backend/tests -q
npm --prefix frontend run build
openspec validate scenario-risk-mvp --strict
```

[Приёмка контрольного сценария](openspec/changes/scenario-risk-mvp/acceptance.md)
