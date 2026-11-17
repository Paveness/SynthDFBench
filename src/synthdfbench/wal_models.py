"""Versioned expectation contract for the bounded synthetic WAL URL task."""
from typing import Literal, Self
from pydantic import Field, model_validator
from .models import CaseID, Contract, Sha256

TASK_ID = "SQLITE-WAL-URLS-001"
DERIVATION_ID = "wal-committed-prefix-v1"

class WalURLRecord(Contract):
    record_id: int = Field(strict=True, ge=1)
    url: str
    title: str
    visit_count: int = Field(strict=True, ge=0)
    timestamp: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")

class WalTransaction(Contract):
    transaction_number: int = Field(strict=True, ge=1)
    record_id: int = Field(strict=True, ge=1)
    old_title: str
    new_title: str
    first_frame: int = Field(strict=True, ge=1)
    commit_frame: int = Field(strict=True, ge=1)

class WalPairHashes(Contract):
    database_sha256: Sha256
    wal_sha256: Sha256

class WalFixtureMetadata(Contract):
    baseline_records: list[WalURLRecord] = Field(min_length=1)
    transactions: list[WalTransaction] = Field(min_length=1, max_length=999)

class WalExpectedResults(WalFixtureMetadata):
    schema_version: Literal["1.0"] = "1.0"
    task_id: Literal["SQLITE-WAL-URLS-001"] = TASK_ID
    derivation_id: Literal["wal-committed-prefix-v1"] = DERIVATION_ID
    case_id: CaseID
    original_truth_sha256: Sha256
    clean_pair: WalPairHashes
    mutated_pair: WalPairHashes
    total_commits: int = Field(strict=True, ge=1, le=999)
    retained_commits: int = Field(strict=True, ge=0, le=999)
    expected_records: list[WalURLRecord] = Field(min_length=1)

    @model_validator(mode="after")
    def check_structure(self) -> Self:
        ids = [record.record_id for record in self.baseline_records]
        expected = [record.record_id for record in self.expected_records]
        if len(set(ids)) != len(ids) or len(set(expected)) != len(expected) or set(ids) != set(expected):
            raise ValueError("WAL records must have identical unique IDs")
        if len(self.transactions) != self.total_commits or self.retained_commits > self.total_commits:
            raise ValueError("WAL commit counts disagree with the ledger")
        known = set(ids)
        seen = set()
        last = 0
        for number, transaction in enumerate(self.transactions, 1):
            if (transaction.transaction_number != number or transaction.record_id not in known
                    or transaction.record_id in seen or transaction.first_frame != last + 1
                    or transaction.commit_frame < transaction.first_frame
                    or transaction.old_title == transaction.new_title):
                raise ValueError("invalid WAL transaction ledger")
            seen.add(transaction.record_id)
            last = transaction.commit_frame
        return self
