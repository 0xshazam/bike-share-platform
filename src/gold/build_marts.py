"""Create/refresh Gold layer star schema views and mission Data Marts."""

import logging

from src.config import SQL_DIR
from src.db import run_sql_file

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def main() -> None:
    run_sql_file(SQL_DIR / "transformations.sql")
    logger.info("Gold layer views and Data Marts built successfully.")


if __name__ == "__main__":
    main()
