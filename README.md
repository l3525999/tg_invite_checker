# Telegram Invite Checker — Render

Для установки с телефона нужен только файл **telegram-invite-checker-render.zip** в корне этого репозитория.

1. Загрузите ZIP через GitHub: **Add file → Upload files → Commit changes**.
2. Откройте Render → New → Blueprint, выберите этот репозиторий.
3. Render автоматически распакует архив через Python и установит зависимости.
4. В настройках окружения задайте APP_USERNAME, APP_PASSWORD, TELEGRAM_API_ID, TELEGRAM_API_HASH.
5. Откройте предоставленный HTTPS-адрес, войдите на сайт и затем в Telegram.

**Нельзя** добавлять в GitHub коды Telegram, .env с секретами, файлы *.session или пароли.

**Ограничения Render Free:** после простоя приложение засыпает; файлы, база результатов и сеанс Telegram могут быть утрачены. Обработка 1000–10000 ссылок не гарантируется. Начинайте с 5–10.
