# gigasbom

Скрипт создаёт инвентарный SBOM CycloneDX 1.6 в JSON. Корень графа — группа GitLab, каждый доступный проект в ней и её подгруппах — компонент типа `application`. Полный путь пространства имён попадает в `group`, путь проекта внутри него — в `name`. Архивные проекты включаются. Проекты, предоставленные группе через общий доступ, исключаются.

## Запуск

Нужны Python 3.10+ и доступ к GitLab REST API v4.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

В `config.yaml` укажите адрес GitLab Self-Managed в формате `https://git.example.com` и полный путь группы (например, `org/team`) или её числовой ID. Параметр `timeout` задаёт тайм-аут сетевых операций в секундах. Путь `output` отсчитывается от каталога конфигурации.

Для закрытой группы передайте токен с правом `read_api` через переменную окружения, указанную в `token_env`. Для анонимного доступа к публичным проектам задайте `token_env: null`.

```bash
read -rs -p 'GitLab token: ' GITLAB_TOKEN
export GITLAB_TOKEN
.venv/bin/python gigasbom.py --config config.yaml
unset GITLAB_TOKEN
```

Видимость проектов зависит от прав токена. Перед обходом группы скрипт очищает выходной файл. При ошибке или остановке файл может остаться пустым или неполным.

Прогресс выводится в stderr. Для остановки нажмите Ctrl+C (SIGINT) или Ctrl+\ (SIGQUIT). Скрипт также обрабатывает SIGTERM.

## Свойства компонента

| Имя | Содержимое |
| --- | --- |
| `gitlab:url` | Веб-адрес проекта, также записанный в `externalReferences` типа `vcs` |
| `gitlab:tags` | Отсортированные имена Git-тегов в виде строки с JSON-массивом, включая `[]` |
| `gitlab:merge_requests_count` | Число доступных входящих MR всех статусов в проекте |
| `gitlab:default_branch` | Имя ветки по умолчанию или пустая строка, если ветка отсутствует |

Каждая запись описывает весь репозиторий. Связи корня с проектами отражают состав группы, зависимости между репозиториями скрипт не выводит.

## Данные из ветки по умолчанию

Скрипт запрашивает через GitLab API файлы `debian/changelog` и `debian/control`. Если GitLab не указал ветку, используется `HEAD`. Из верхней записи changelog берутся версия пакета (включая эпоху и ревизию) и подписант. Они попадают в `version` и `authors` компонента, а также в свойства `debian:changelog:version` и `debian:changelog:author`.

Все 11 полей control из [списка FIELDS](debian_metadata.py) сохраняются под исходными именами с префиксом `debian:`, например `debian:XB-Private-Security-Function` и `debian:XBS-Private-Compiler`. Значения собираются по всему файлу. Для `XB-Private-Security-Function` и `XB-Private-Attack-Surface` выводится по одному значению на репозиторий. Любое `true`, `yes` или `1` даёт `true` независимо от регистра и порядка секций. Если все указанные значения равны `false`, `no` или `0`, результат равен `false`. В остальных случаях результат равен `unknown`.

Для остальных полей одинаковые значения объединяются, а для разных значений одного поля добавляются суффиксы `:2`, `:3` и далее. Это позволяет различать значения в Dependency-Track. Поле считается отсутствующим, если ни одна секция его не содержит.

Если файл вернул HTTP 404, каждое его свойство получает значение `file-not-found`. Для пропущенного или пустого поля используется `unknown`. Эти маркеры остаются в свойствах. В стандартные поля версии и автора попадают только извлечённые данные.

Информация о лицензии берётся из ответа GitLab на запрос проекта с `license=true`. Если GitLab не вернул сведений о лицензии, поле `licenses` опускается.

## Политики Dependency-Track

Для каждого файла создайте отдельное условие `Expression` с типом `Operational`. Для выборок используйте уровень `Inform`. Условие срабатывает на репозиторий, если найдено хотя бы одно совпадение.

| Файл | Условие |
| --- | --- |
| [security-function.cel](policies/security-function.cel) | `XB-Private-Security-Function` имеет значение `true` |
| [attack-surface.cel](policies/attack-surface.cel) | То же для `XB-Private-Attack-Surface` |
| [debian-unknown.cel](policies/debian-unknown.cel) | В свойствах Debian встречается `unknown` |
| [debian-file-not-found.cel](policies/debian-file-not-found.cel) | В свойствах Debian встречается `file-not-found` |

Для локальной проверки выполните `.venv/bin/python -m unittest -v`.
