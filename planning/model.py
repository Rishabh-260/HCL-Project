from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

import pandas as pd

Key = tuple[str, str]


@dataclass(frozen=True)
class Issue:
    source: str
    detail: str
    key: Key | None = None


@dataclass(frozen=True)
class Document:
    id: str
    kind: str
    title: str
    effective: date
    tags: tuple[str, ...]
    body: str
    source: str


@dataclass(frozen=True)
class Receipt:
    id: str
    supplier: str
    key: Key
    ordered: date
    promised: date | None
    actual: date | None
    units: int | None
    delivered: int | None
    price: float | None
    status: str
    notice: str
    source: str

    @property
    def remaining(self) -> int | None:
        if self.units is None or (self.actual and self.delivered is None):
            return None
        return self.units - (self.delivered or 0)


@dataclass(frozen=True)
class Dataset:
    cutoff: date
    raw: dict[str, pd.DataFrame]
    history: dict[Key, pd.DataFrame]
    receipts: tuple[Receipt, ...]
    documents: tuple[Document, ...]
    issues: tuple[Issue, ...]


@dataclass(frozen=True)
class Snapshot:
    data: Dataset
    scope: tuple[Key, ...]
    reserve: int | None = None

    @property
    def cutoff(self):
        return self.data.cutoff

    @property
    def days(self):
        return tuple(self.cutoff + timedelta(days=i) for i in range(1, 8))

    def __post_init__(self):
        if not self.scope or not set(self.scope) <= self.data.history.keys():
            raise ValueError("Select at least one known product and warehouse.")
        if len(set(self.scope)) != len(self.scope):
            raise ValueError(
                "Each product and warehouse may only appear once in scope."
            )
        if self.reserve is not None and self.reserve < 0:
            raise ValueError("A reserve must be non-negative.")


@dataclass(frozen=True)
class Commitment:
    key: Key
    due: date
    quantity: int
    treatment: Literal["included", "additional"] = "additional"


@dataclass(frozen=True)
class Scenario:
    supply: Literal["confirmed", "promise", "early", "late"] = "confirmed"
    order: Commitment | None = None
