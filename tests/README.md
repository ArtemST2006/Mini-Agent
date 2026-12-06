# Тесты

Из установленного окружения запустите:

```bash
python -m pytest
```

`test_core.py` проверяет нативный цикл, файловые операции, наследование
`AGENTS.md`, `SKILL.md`, compaction и передачу shell-команд в контейнерный адаптер.
`test_protocols.py` проверяет CLI, формат вызовов шлюза и обмен с MCP на
подставном HTTP-транспорте. Для этих тестов внешние ключи и Docker не нужны.

Для проверки с реальными сервисами запустите шлюз и MCP-сервер, затем проведите
диалог из CLI. Команды `pwd` в Linux-контейнере и `Get-Location` в Windows-образе
с PowerShell 7+ проверяют доступность Docker и выбранных образов на хосте.

`test_harness.py` проверяет атомарную очередь, восстановление после прерванной
задачи, историю и векторную память между CLI и Telegram, корреляцию логов
и локальный журнал расхода. В тестах протокол Telegram и ответы моделей
подставляются, поэтому реальные ключи не требуются.

## Проверка с LiteLLM без ключа модели

Из корня проекта в активном окружении с установленным Mini-Agent запустите
отдельный Compose-проект. Тест использует Docker с Linux-контейнерами и локальные
порты 4000, 4318, 8090 и 16686.

```bash
docker pull ubuntu:24.04
docker pull mcr.microsoft.com/powershell:7.4-ubuntu-22.04
docker compose -p mini-agent-smoke --env-file tests/smoke.env -f compose.yaml -f tests/compose.smoke.yaml up -d
python tests/smoke_gateway.py check
docker compose -p mini-agent-smoke --env-file tests/smoke.env -f compose.yaml -f tests/compose.smoke.yaml down
```

Контейнер `provider` даёт фиксированные тестовые ответы. CLI проходит через
LiteLLM и исполняет команды в Bash и PowerShell 7 в контейнерах. Проверяются дерево
файлов, вложенные `AGENTS.md`, `SKILL.md`, редактирование и вызов локального MCP
по HTTP. CLI сохраняет факт, находит его из новой сессии и продолжает диалог
после compaction. Проверка сверяет токены и стоимость в SQLite с трассами Jaeger и
дожидается отказа LiteLLM после исчерпания бюджета тестового ключа.
Файл `tests/smoke.env` содержит только параметры локальной проверки.

`test_assistant_tools.py` проверяет поиск и ссылки, запросы GitHub, обновление
Google OAuth, повторяющиеся события ICS и сохранение напоминаний после перезапуска.
В тестах используются подставные HTTP-ответы. Для ручной проверки есть команды
в разделе [Пять базовых функций](../README.md#пять-базовых-функций).
