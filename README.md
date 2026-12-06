# Mini-Agent

Персональный ИИ-ассистент для лабораторной № 1. CLI и Telegram используют общее
ядро, очередь и историю. Очередь, сессии, долговременная память и локальный учёт
вызовов хранятся в `data/mini-agent.sqlite3`.

## Запуск

Нужны Python 3.11+ и Docker с Compose. Установите приложение из корня проекта
в активное виртуальное окружение и проверьте интерфейс:

```bash
python -m pip install -e .
mini-agent --help
```

Скопируйте `.env.example` в `.env`. Впишите в `PROVIDER_API_KEY` ключ
OpenAI-совместимого сервиса моделей. По умолчанию выбран Cloud.ru Foundation Models.
Алиас `assistant` ведёт к `GigaChat/GigaChat-4-37B-A3`, а `assistant-embedding`
к `BAAI/bge-m3`. Для другого совместимого сервиса укажите его `PROVIDER_API_BASE`
и модель в формате LiteLLM `openai/<идентификатор провайдера>`.
[API Cloud.ru](https://cloud.ru/docs/foundation-models/ug/topics/api-ref) ·
[Модели Cloud.ru](https://cloud.ru/docs/foundation-models/ug/topics/overview__available__models)

В `.env` задайте отдельный случайный `LITELLM_MASTER_KEY` с префиксом `sk-` и
случайный буквенно-цифровой `POSTGRES_PASSWORD`. Запустите шлюз, БД и Jaeger:

```bash
docker compose up -d
docker compose logs -f gateway
```

После запуска откройте [LiteLLM Admin UI](http://127.0.0.1:4000/ui). В стандартной
конфигурации для входа используется логин `admin` и мастер-ключ как пароль.
Создайте виртуальный ключ с доступом к `assistant` и `assistant-embedding`,
с лимитами и `max_budget` в USD. Для модели, цены которой нет в LiteLLM, задайте
`input_cost_per_token` и `output_cost_per_token` в USD за один токен в
[`config/litellm.example.yaml`](config/litellm.example.yaml). После изменения
перезапустите `docker compose restart gateway`. Без цены платный вызов нельзя
корректно учитывать в денежном бюджете. [Бюджеты LiteLLM](https://docs.litellm.ai/docs/proxy/key_budgets)

Впишите виртуальный ключ в `MINI_AGENT_GATEWAY_KEY` в корневом `.env`.
`docker compose` берёт из него параметры шлюза и базы. Команда `mini-agent` также
читает `.env` из текущей папки. Для другого файла укажите `--env-file`.
Значения из окружения терминала имеют приоритет над файлом, пустые поля
шаблона пропускаются.

```bash
mini-agent --config config/example.toml doctor
mini-agent --config config/example.toml ask "Привет!"
mini-agent --config config/example.toml chat
mini-agent --config config/example.toml usage
```

`doctor` проверяет доступность прокси и разрешённые для ключа алиасы.
`ask` отправляет один запрос, `chat` открывает беседу. Выйти можно через `/exit`.
Без `--config` CLI загружает `config/local.toml`, если он есть, или настройки по умолчанию.
Пути в конфигурации считаются от текущей папки. `--workspace` выбирает рабочую папку.

Без ключа модели можно запустить [проверку с локальным провайдером](tests/README.md).

### Telegram и память

Создайте бота через BotFather. В терминале с тем же конфигом и ключом шлюза
задайте `MINI_AGENT_TELEGRAM_TOKEN` и числовой `MINI_AGENT_TELEGRAM_OWNER_ID`
в `.env` или окружении терминала, затем выполните:

```bash
mini-agent --config config/example.toml telegram
```

В личном чате с ботом отправьте `/start`, затем сообщение «Кодовое слово — Север».
После ответа откройте CLI из корня того же проекта с той же базой данных
и спросите кодовое слово. По умолчанию оба канала используют сессию `local`.
При смене `channels.telegram.session_id` укажите то же значение в CLI через `--session`.

В любом канале команда `/remember Я предпочитаю чёрный чай` сохраняет факт.
`/recall Какой напиток я люблю?` ищет его по смыслу, в том числе из новой сессии.
Подходящие факты также добавляются к обычному запросу модели.

JSON-логи идут в stderr. `mini-agent usage` показывает токены, известную стоимость
и идентификаторы вызовов для сверки с LiteLLM Admin UI. Трассы с именем сервиса
`mini-agent` доступны в [Jaeger](http://127.0.0.1:16686/).

### Пять базовых функций

Команды ниже запускаются из корня проекта и используют тот же шлюз, который
нужен для обычного чата. В Telegram можно отправить те же фразы.

| Функция | Что попросить | Настройки |
| --- | --- | --- |
| Поиск в интернете | «Найди информацию о Python и дай ссылки» | По умолчанию поиск идёт по Википедии. Для поиска по всему вебу задайте `MINI_AGENT_BRAVE_SEARCH_KEY`. |
| Напоминания | «Напомни мне завтра в 09:00 отправить отчёт» | Часовой пояс берётся из `integrations.timezone` или `MINI_AGENT_TIMEZONE`. Запущенный Telegram-бот доставляет уведомления владельцу. |
| Личный Google Calendar | «Какие события у меня завтра?» | Подключите OAuth с правом чтения событий по инструкции ниже. |
| Внешний календарь | «Покажи ближайшие события внешнего календаря» | В примере подключены «Праздники России». Укажите свой публичный ICS-URL в `integrations.external_calendar_url` или `MINI_AGENT_EXTERNAL_CALENDAR_URL`. |
| GitHub | «Найди три открытые задачи в python/cpython» | Публичные репозитории доступны без ключа. Для приватного репозитория укажите `MINI_AGENT_GITHUB_TOKEN` с правами чтения. |

Напоминания сохраняются в общей SQLite. Для проверки без модели и Telegram
задайте напоминание в одном PowerShell и запустите доставку в другом:

```powershell
$at = (Get-Date).AddMinutes(1).ToString("yyyy-MM-ddTHH:mm:sszzz")
mini-agent --config config/example.toml remind "Проверить Mini-Agent" --at $at
mini-agent --config config/example.toml reminders
```

`reminders` выводит уведомления в терминал. В обычной работе эту роль выполняет
`telegram`. На одну SQLite достаточно одного процесса доставки. Для `remind`
можно указать `--repeat daily` или `--repeat weekly`. В беседе доступны запросы
«покажи мои напоминания» и «отмени напоминание с таким ID».

#### Подключение личного календаря

Включите Google Calendar API для своего OAuth-клиента и получите токен доступа
со scope `https://www.googleapis.com/auth/calendar.events.readonly`. Для быстрой
проверки токен можно получить в OAuth 2.0 Playground. Затем в том же терминале
передайте его CLI или боту. [OAuth Playground](https://developers.google.com/oauthplayground/)

```powershell
$env:MINI_AGENT_GOOGLE_ACCESS_TOKEN = "токен-доступа-Google"
mini-agent --config config/example.toml ask "Покажи мои события на сегодня"
```

Для автоматического обновления токена укажите `MINI_AGENT_GOOGLE_CLIENT_ID`,
`MINI_AGENT_GOOGLE_CLIENT_SECRET` и `MINI_AGENT_GOOGLE_REFRESH_TOKEN`. По умолчанию
читается основной календарь `primary`. Выбрать другой можно в
`[integrations.calendar]` через `id`.
[Документация Google Calendar API](https://developers.google.com/workspace/calendar/api/v3/reference/events/list)

### Файлы, скиллы, MCP и команды

- Файловые инструменты работают с UTF-8 внутри рабочей папки. Для правки агент
  загружает правила из корневого и вложенных `AGENTS.md` по целевому пути.
  Каталог скиллов ищет `SKILL.md` среди встроенных скиллов, в `skills/` и
  `.agents/skills/` рабочей папки. Полный текст скилла загружается по запросу.
  [AGENTS.md](https://agents.md/) · [Agent Skills](https://agentskills.io/specification)
- Задайте MCP-серверы секциями `[[mcp]]` в TOML. Клиент подключается к указанному
  URL по Streamable HTTP, получает схемы инструментов и добавляет им префикс
  сервера. При наличии `tools` регистрируются только перечисленные инструменты.
  [Спецификация MCP Streamable HTTP](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)
- `shell` запускает команду в Docker с рабочей папкой на чтение. В режиме
  Linux-контейнеров Bash использует `sandbox.linux_image`. Для образца нужен
  локальный образ `ubuntu:24.04`, который можно подготовить командой
  `docker pull ubuntu:24.04`. Для нативного PowerShell 7+ под Windows укажите
  `sandbox.windows_image` с `pwsh`, совместимый с Windows-хостом и Hyper-V.
  Для PowerShell в Linux-контейнере образ в примере можно скачать командой
  `docker pull mcr.microsoft.com/powershell:7.4-ubuntu-22.04`.
  На macOS команды запускаются в Linux-контейнере через Docker.
- `context_budget` задаёт размер окна, а `reply_tokens` резервирует место для
  ответа модели. Размер входа оценивается по UTF-8; при переполнении старые
  сообщения сворачиваются через тот же шлюз. Сохранённые вызовы инструментов
  остаются в контексте со своими результатами.

Описание архитектуры, границы работы двух разработчиков и сценарий защиты
собраны в [docs/architecture](docs/architecture/README.md).
Пять компонентов harness, настройки и сценарии приёмки описаны
в [карте реализации harness](docs/architecture/harness.md).

## Структура по nanobot

Пути в правой колонке находятся внутри [`src/mini_agent/`](src/mini_agent).

| В nanobot | В «Mini-Agent» | Зона ответственности |
| --- | --- | --- |
| `agent/` | `agent/` | Собственный цикл, контекст, инструкции, каталог скиллов, долговременная память |
| `agent/tools/` | `agent/tools/` | Реестр нативных инструментов, файлы, shell, MCP |
| `cli/`, `channels/` | `cli/`, `channels/` | CLI и Telegram |
| `bus/`, `session/`, `cron/` | `bus/`, `session/`, `cron/` | Общая очередь, история сессий, напоминания |
| `execution/` | `execution/` | Контейнерное исполнение |
| `providers/`, `llm_usage/` | `gateway/`, `observability/` | Клиент единого LLM-шлюза, логи, трассы, расход |
| `config/`, `skills/` | `config/`, `skills/` | Загрузка настроек и декларации `SKILL.md` |

В `app.py` связываются зависимости, в `contracts.py` объявлены общие типы
и интерфейсы, в `integrations/` размещаются адаптеры поиска, календарей и GitHub.
Организация пакетов опирается на nanobot. Код ассистента команда пишет самостоятельно.

## Критерии лабораторной № 1

Пути к модулям указаны относительно `src/mini_agent/`. Последняя колонка описывает
сценарий приёмки. Каждый критерий ядра стоит 5 баллов, компонент
harness — 4 балла, базовая функция — 1 балл.

| Раздел | Критерий | Заготовка | Сценарий приёмки |
| --- | --- | --- | --- |
| Ядро, 30 баллов | Файловая система, `AGENTS.md`, `SKILL.md` | `agent/tools/filesystem.py`, `agent/instructions.py`, `agent/skills.py` | Показать дерево каталога, прочитать и отредактировать файл с учётом вложенного `AGENTS.md`, открыть выбранный `SKILL.md` |
| | Подключение к LLM-шлюзу и нативный tool calling | `agent/loop.py`, `agent/tools/registry.py`, `gateway/client.py` | Модель запрашивает инструмент по JSON Schema, цикл вызывает его и возвращает результат модели |
| | Подключение к MCP | `agent/tools/mcp.py` | Подключиться к настроенному серверу, обнаружить инструмент и вызвать его через реестр |
| | Shell и инструменты ОС | `agent/tools/shell.py`, `execution/sandbox.py` | Выполнить команды в Linux и в PowerShell 7+ под Windows, проверить запуск с macOS при наличии хоста |
| | Пользовательский интерфейс | `cli/entry.py`, `channels/telegram.py` | Принять запрос владельца и показать результат с названием «Mini-Agent» |
| | Context window и compaction | `agent/context.py`, `session/history.py` | Сжать длинный диалог, сохранив актуальный контекст и пары вызовов инструментов с результатами |
| Harness, 20 баллов | LLM-шлюз | `gateway/client.py`, `config/litellm.example.yaml` в корне проекта | Chat, embeddings и сводки идут через LiteLLM Proxy или аналог с маршрутизацией, учётом токенов, бюджетом и логированием |
| | Память | `session/history.py`, `agent/memory.py` | Восстановить историю сессии и найти сохранённый факт векторным поиском |
| | Два канала с общей памятью и очередью | `cli/`, `channels/telegram.py`, `bus/`, `session/` | Начать разговор в асинхронном Telegram-канале и продолжить в CLI в той же сессии |
| | Песочница | `execution/sandbox.py` | Исполнить shell-команду или код агента в контейнере с ограничениями |
| | Наблюдаемость | `observability/` | Связать задачу с JSON-логом, трассой OpenTelemetry, Langfuse или Phoenix и данными о расходах на дашборде |
| Функции, 10 баллов | Поиск в интернете | `skills/web-search/`, `integrations/search.py` | Получить ответ со ссылками на источники |
| | Напоминания | `skills/reminders/`, `cron/service.py` | Получить напоминание по заданному расписанию |
| | Личный календарь | `skills/personal-calendar/`, `integrations/calendar.py` | Получить события из подключённого календаря |
| | Внешний календарь | `skills/external-calendar/`, `integrations/external_calendar.py` | Прочитать события из внешнего расписания |
| | GitHub | `skills/github/`, `integrations/github.py` | Получить данные выбранного репозитория |

Поиск товаров по нескольким маркетплейсам и базовые команды умного дома —
дополнительные задачи на оставшиеся 5 баллов за функциональность.

## Точки стыковки для команды

- **Каналы и очередь.** CLI и Telegram отправляют задачи с общим `session_id`.
  `TaskWorker` получает задачи через `TaskQueue`, вызывает `Agent` и сохраняет
  результат. Идентификатор чата Telegram нужен для доставки, а `session_id` —
  для общей истории.
- **Модели и память.** `Agent`, подготовка контекста и векторная память используют
  `LLMGateway`. Ключи провайдеров, маршрутизация и бюджеты находятся на стороне прокси.
- **Инструменты и изоляция.** Реестр передаёт схемы модели и связывает её вызовы
  с нативными и MCP-инструментами. Shell делегирует исполнение `Sandbox`.
  Для нативных команд Windows нужен контейнер с Windows-окружением. PowerShell 7
  в Linux-контейнере поддерживает язык PowerShell и исполняется в Linux.
- **Файловые инструкции и скиллы.** `workspace/AGENTS.md` и
  `workspace/examples/AGENTS.md` дают пример вложенных правил. Встроенные
  декларации лежат в `skills/<имя>/SKILL.md` и включаются в пакет.

Задачи можно завести по [шаблону GitHub issue](.github/ISSUE_TEMPLATE/task.yml).
Соглашения команды описаны в [CONTRIBUTING.md](CONTRIBUTING.md).
Перед защитой каждый участник прикрепляет артефакт решения и записывается на защиту.
