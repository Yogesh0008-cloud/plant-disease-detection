"""Initialize the Plant Disease Detection SQLite database.

Run with: python database.py
Existing user accounts are preserved. Legacy plaintext passwords are upgraded
to secure hashes when the account successfully logs in through app.py.
"""
from pathlib import Path
import sqlite3

BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "predictions.db"


def init_db():
    with sqlite3.connect(DATABASE_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS predictions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                disease TEXT,
                confidence REAL,
                time TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE,
                password TEXT
            )
        """)

        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(predictions)")
        }
        if "user_id" not in columns:
            conn.execute("ALTER TABLE predictions ADD COLUMN user_id INTEGER")
        if "image" not in columns:
            conn.execute("ALTER TABLE predictions ADD COLUMN image TEXT")

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_predictions_user_id "
            "ON predictions(user_id)"
        )


if __name__ == "__main__":
    init_db()
    print("Database initialized successfully.")
