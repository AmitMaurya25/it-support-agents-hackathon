"""python -m scripts.init_db  -> create all tables."""
from app.db import init_db
from app.config import settings

if __name__ == "__main__":
    init_db()
    print(f"DB ready at {settings.db_path}")
