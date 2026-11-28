# miptv

Сервер оператора для собственных линейных каналов из видеоклуба Stalker. Сканирование каталога, эфир HLS, расписание XMLTV, учётные записи приложения и русскоязычная админка с плеером.

- [Установка и проверка](docs/DEPLOY.md)
- [HTTP API](docs/API.md)

## Тесты

Требуется Python 3.12. Из корня пакета:

```bash
python -m pip install -r requirements-test.txt
python -m pytest -q
```

Запросы портала, ffmpeg/ffprobe и Telegram подменяются в тестах.
