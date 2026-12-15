import re
import sqlite3
import threading
from pathlib import Path

from src.config import settings

# Any run of three or more angle brackets. build_memory_context fences facts
# between "<<<FACTS" and ">>>END FACTS", so a fact must never be able to spell
# either marker - matching the bracket run rather than the exact strings also
# covers near-misses the model would read the same way.
FENCE_MARKER = re.compile(r"[<>]{3,}")


class MemoryManager:
    def __init__(self, db_path: Path | str | None = None):
        self.db_path = Path(db_path or settings.MEMORY_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # One connection shared by the server's worker threads; sqlite3 objects
        # are not safe for concurrent use, so every access goes through the lock.
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._create_table()

    def _create_table(self):
        with self._lock, self.conn:
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    fact TEXT UNIQUE,
                    category TEXT
                )
            """)

    def add_memory(self, fact: str, category: str = "general"):
        fact = (fact or "").strip()
        if not fact or len(fact) > settings.MEMORY_MAX_FACT_LENGTH or FENCE_MARKER.search(fact):
            return False
        try:
            with self._lock, self.conn:
                self.conn.execute(
                    "INSERT OR IGNORE INTO memories (fact, category) VALUES (?, ?)",
                    (fact, category)
                )
                # Every stored fact is replayed into every system message, so
                # the store is capped rather than allowed to grow forever.
                self.conn.execute(
                    "DELETE FROM memories WHERE id NOT IN "
                    "(SELECT id FROM memories ORDER BY id DESC LIMIT ?)",
                    (settings.MEMORY_MAX_FACTS,)
                )
            return True
        except Exception as e:
            print(f"Memory Error: {e}")
            return False

    def remove_memory(self, keyword: str) -> int:
        """Remove every memory containing the keyword literally. Returns the count.

        % and _ are LIKE wildcards, so they are escaped: otherwise
        'forget: %' matches, and deletes, every stored fact.
        """
        escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        try:
            with self._lock, self.conn:
                cursor = self.conn.execute(
                    "DELETE FROM memories WHERE fact LIKE ? ESCAPE '\\'",
                    (f"%{escaped}%",)
                )
            return cursor.rowcount
        except Exception as e:
            print(f"Memory Error: {e}")
            return 0

    def list_memories(self) -> list[tuple[str, str]]:
        """(fact, category) pairs, oldest first."""
        with self._lock:
            return self.conn.execute("SELECT fact, category FROM memories ORDER BY id").fetchall()

    def get_all_memories(self) -> str:
        rows = self.list_memories()
        if not rows:
            return "No specific user memories stored yet."

        memory_text = "USER PROFILE MEMORY:\n"
        for fact, category in rows:
            memory_text += f"- [{category.upper()}] {fact}\n"
        return memory_text

    def clear_memories(self):
        with self._lock, self.conn:
            self.conn.execute("DELETE FROM memories")

# Singleton instance
memory = MemoryManager()
