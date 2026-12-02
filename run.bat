@echo off
cd /d %~dp0
if not exist .venv (
  py -m venv .venv
)
call .venv\Scripts\activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if not exist .env copy .env.example .env
echo.
echo Проверьте файл .env: заполните TELEGRAM_API_ID и TELEGRAM_API_HASH.
echo Если редактируете файл сейчас, сохраните его и нажмите любую клавишу.
pause
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
pause
