# VUStBench

Полигон для сравнения проектов развития территорий. Приложение рассчитывает показатели, шесть групп критериев и итоговую эффективность, показывает исходное и проектное состояния на карте и выгружает результат в JSON.

В [основной ветке](https://github.com/Mvin8/vustbench-app/tree/main) сохранён исходный снимок проекта. Разработка и расчёты Петербурга находятся в [dev](https://github.com/Mvin8/vustbench-app/tree/dev).

## Запуск

Нужны Docker с Compose и исходные слои в локальном каталоге `data/`. Каталоги `data/`, `synthetic-data/`, `artifacts/` и файлы модели исключены из Git.

```sh
git clone --branch dev https://github.com/Mvin8/vustbench-app.git
cd vustbench-app
# После размещения локальных данных
docker compose up --build -d
```
