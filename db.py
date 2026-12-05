import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv


def connect(timeout=10):
    load_dotenv(Path(__file__).resolve().parent / ".env", override=False)
    return psycopg.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "5432")),
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        dbname=os.environ["DB_NAME"],
        connect_timeout=timeout,
    )
