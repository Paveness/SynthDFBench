"""Profile interface: one profile = one realistic SQLite-backed artifact type."""
from abc import ABC, abstractmethod
import random, sqlite3


class Profile(ABC):
    name: str = ""            # e.g. "chrome-history"
    db_filename: str = ""     # filename the real app uses, e.g. "History"
    page_size: int = 4096     # fixed so Member 3's page maths is predictable

    @abstractmethod
    def schema(self) -> list[str]:
        """DDL statements, copied from the real application."""

    @abstractmethod
    def generate_records(self, rng: random.Random, n: int, start_time) -> list[dict]:
        """Return n logical records (dicts). Must use ONLY rng, never global random/now()."""

    @abstractmethod
    def insert(self, conn: sqlite3.Connection, records: list[dict]) -> None:
        """Write records into the real tables (incl. child tables)."""

    @abstractmethod
    def to_ground_truth(self, record: dict) -> dict:
        """Normalised, tool-comparable view of a record (what Member 5 matches on)."""

    def validate(self, conn: sqlite3.Connection, records: list[dict]) -> list[str]:
        """Profile-specific checks; return list of error strings."""
        return []
