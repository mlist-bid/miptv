# HTTP API miptv v1

JSON отправляется с `Content-Type: application/json`. Ошибки содержат `detail`. Даты передаются как YYYY-MM-DD, машинное время как секунды от Unix epoch. Срок абонента включает последний указанный день в `TIMEZONE`, по умолчанию Europe/Berlin.

## Приложение

| Метод и путь | Данные и ответ |
| --- | --- |
| POST /api/app/login | `login`, `password`, необязательный `device`. Ответ `token`, `token_type`, `expires_at`. 401 для неверного входа, 403 для отключённого/истёкшего доступа, 429 при переборе. |
| GET /api/app/config | `Authorization: Bearer <token>`. Возвращает `login`, `access`, `expires`, `portal_url`, `playlist_url`, `portal_login`, `mac`, `serial`, `device_id`, `device_id2`, `epg_url`, `payment_message`, `update_version`, `update_url`. Недоступный по типу источник возвращается как null. |
| POST /api/app/logout | Отзывает текущий bearer-токен, 204. |

## Админка

`POST /api/admin/login` принимает `login` и `password`, устанавливает cookie `miptv_admin` и возвращает `login`, `expires_at`, `csrf`. Остальные пути требуют cookie. Для записывающих запросов укажите `X-CSRF-Token` из входа или GET /session. Ниже пути относительно `/api/admin`.

| Метод и путь | Назначение |
| --- | --- |
| GET /session | Логин, срок, CSRF. |
| POST /logout | Отзыв сессии и удаление cookie, 204. |
| POST /password | `current`, `new` (от 12 символов). Отзывает все сессии оператора. |
| GET /channels | Каналы, правила, `desired`, `state`, `current`, `next`, `seconds_left`, `error`. |
| POST /channels, PUT /channels/{id} | `id`, `name`, `position`, `mode=film_library`, `genres` (ID), `min_year`, `max_year`, `min_minutes`, `max_minutes`, `no_repeat_days`, `shuffle`, `allow_adult`. Правка сохраняет стабильный ID. |
| POST /channels/{id}/control/{action} | `start`, `stop`, `restart`. Ответ 202. |
| GET /channels/{id}/logs | Последние записи. Query `limit` (1–200). |
| GET /channels/{id}/schedule | Упорядоченная очередь, ID записи, фильм, начало/конец, длительность и ручной признак. |
| POST /channels/{id}/schedule | `action=add/add_next` с `film_id`, `next/remove` с `entry_id`, `reorder` с `order` (все ID в новом порядке), `fill`. Возвращает очередь. Если данные устарели, 409. |
| GET /channels/{id}/programme | Текущее серверное время `now`, статус `status`, программа `items` с историей и планом. |
| GET /catalog | Query `q`, `genre`, `year`, `min_minutes`, `max_minutes`, `include_missing`, `limit`, `offset`. |
| GET /catalog/info | Статистика, жанры, прогресс фоновой задачи. |
| POST /catalog/scan/{action} | `new` (вставка только новых), `full` (обновление карточек), `probe` (медленный ffprobe), `stop` (остановка). Статус 202. |
| GET /subscribers | Метаданные и поля устройства, пароли исключены. |
| POST /subscribers/suggest-mac | Предложение уникального MAC, проверяется повторно при записи. |
| POST /subscribers, PUT /subscribers/{id} | `login`, `access` (`portal/playlist/both`), `expires` (дата или null), `active`, `notes`, `portal_login`, `mac`, `serial`, `device_id`, `device_id2`, `reset_password`. Пароль возвращается один раз при создании/сбросе. Правка отзывает активные токены. |
| GET /settings, PUT /settings | Объект строковых настроек. `CATEGORIES` и `SERVICE_DEVICES` — строки с JSON-массивами. Поля и назначение описаны в .env.example и в форме админки. |
| POST /settings/rotate-live-secret | Выдаёт новый `secret`, старые ссылки перестают открываться. |

## Страницы, ЭПГ и эфир

| Метод и путь | Назначение |
| --- | --- |
| GET / | Переход в админку. |
| GET /admin, /admin/ | Форма входа или интерфейс оператора. |
| GET /admin/player | Плеер после входа оператора. |
| GET /admin/static/{asset} | Разрешённые локальные ресурсы интерфейса. |
| GET, HEAD /admin/stream/{id}/{file} | Предпросмотр HLS с cookie оператора. |
| GET, HEAD, OPTIONS /live/{secret}/{id}/{file} | `index.m3u8` и `seg_<номер>.ts`. IP/CIDR и CORS берутся из настроек. |
| GET /epg.xml, /epg.xml.gz | XMLTV всех каналов, UTF-8 или gzip, до 48 ч вперёд и 24 ч назад. |
| GET /api/health | `{"status":"ok"}` при доступной SQLite. |

## Плейлисты

Префикс `/api/admin/playlists`. Все маршруты требуют сессию оператора. На POST, PUT и DELETE нужен `X-CSRF-Token`, включая поиск с JSON-телом. Так поисковый запрос с ключом плейлиста находится в теле запроса.

| Метод и путь | Назначение |
| --- | --- |
| GET /status | `configured` показывает, заполнены ли параметры соединения. |
| GET /summary | Глобальные счётчики и топ-10 по запросам каналов. При выключенной интеграции возвращает null. |
| GET /groups | Группы каналов с ID и количеством каналов. |
| POST /{table}/search | `table` = users/channels/portals/session. JSON: `q`, `sort`, `desc`, `offset`, `limit` (1–100). Для users: `status` = active/3/7/30/expired/blocked. Для channels: `group` и булевы `hd`, `adult`, `enable_tv_archive`, `hide`, `geo`. Для session: `user_id`. Ответ `items`, `total`. |
| POST /key | Свободный семизначный ключ. Уникальность повторно проверяется при записи. |
| GET /{table}/{id} | `row` и `revision`. Для users в карточке есть `playlist_url`. |
| POST /{table} | Создание users/channels/portals. Тело содержит редактируемые поля таблицы. |
| PUT /{table}/{id} | `fields` с изменёнными полями и `revision` из карточки. Конфликт или устаревшая карточка дают 409. |
| DELETE /{table}/{id} | `confirm` с точным логином или названием и `revision` из карточки. Для session удаляется одна строка подключения. Ответ 204. |
| GET /users/{id}/qr | Локально созданный QR-код в поле `image` (data URL). |
| POST /users/{id}/rotate | Новый ключ с проверкой точного логина в `confirm` и версии `revision`. |
| POST /channels/{id}/probe | Проверка публичного HTTP(S) потока. Ответ `ok`, `message`, сетевая операция ограничена 5 секундами для оператора. |
| POST /{table}/bulk | users/channels, до 50 записей. `ids`, `action`, `value`, `token`. См. ниже. |
| GET /audit?offset=0 | Локальный журнал, `items`, `more`. Секретные поля скрыты, ключи маскированы. |

Для массового предпросмотра отправьте пустой `token`. Сервер вернёт `changes` и токен подтверждения на пять минут. Повторите тот же запрос с полученным токеном. При изменении записи нужен новый предпросмотр. Для users действия `extend` (1, 3, 6 или 12 месяцев), `block`, `unblock`, `device` (целое от 1), `csv`. Для channels действия `hide`, `show`, `group` (объект с `group_name`, `id_group`). CSV возвращается в поле `csv` и содержит чувствительные данные абонентов. Остальные действия возвращают `changed`. Интеграция возвращает 503 при недоступной MariaDB.

В `POST /api/admin/subscribers` и `PUT /api/admin/subscribers/{id}` можно передать `mlist_user_id` для типов `playlist` и `both`. При настроенной интеграции поле обязательно для сохранения этих типов. `GET /api/admin/subscribers` возвращает ID связи. Для связанной записи вход и конфигурация приложения проверяют актуальные срок и блокировку из `users`. Ссылка берётся из текущего ключа, поэтому перевыпуск ключа применяется при следующем запросе конфигурации. `expires` в конфигурации сохраняет формат YYYY-MM-DD. Для прежних записей без связи действует прежняя конфигурация до назначения записи из базы плейлистов.


## EPG KIT (1.109)

Админ (`/api/admin/kit`, авторизация как у остальных): `GET/POST /packs`, `GET/PATCH/DELETE /packs/{id}` (поля: title, slug, tz, schedule_hours, enabled, stalker_prefix), `POST /packs/{id}/build`, `POST /packs/{id}/sources`, `PATCH/DELETE /sources/{id}`, `POST /sources/{id}/run`, `POST /sources/{id}/discover` (каналы с сайта по channels.ini), `POST /sources/{id}/channels` (канал вручную), `GET /packs/{id}/channels`, `PATCH/DELETE /channels/{id}`, `GET /channels/{id}/guide?day=YYYY-MM-DD`, `POST /import` (ZIP или JSON `{"path": ...}`), `GET /providers`, `GET /runs?pack=`.

Публично: `GET /kit/<slug>.xml`, `GET /kit/<slug>.xml.gz`. Данные: `data/epgkit.db`, файлы `data/kit/`.
