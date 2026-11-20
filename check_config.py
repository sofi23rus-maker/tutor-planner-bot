from dotenv import load_dotenv
import os

load_dotenv(dotenv_path=".env")

token = os.getenv("BOT_TOKEN")

if token:
    print("Токен найден.")
else:
    print("Токен не найден. Проверь файл .env.")
