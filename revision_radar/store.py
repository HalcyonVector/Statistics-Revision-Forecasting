"""Parquet vintage store with content-addressed raw inputs and immutable captures."""

import calendar
import hashlib
import json
import os
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

import pyarrow as pa
import pyarrow.parquet as pq


@dataclass(frozen=True)
class Series:
    source: str
    native_id: str
    country: str
    indicator: str
    step: int
    transform: str
    precision: str
    seasonal: bool
    verified_first_release: bool = False
    predictor_only: bool = False


@dataclass(frozen=True)
class Vintage:
    period: date
    available: date
    value: float | None
    verified_release: bool = False
    publication_url: str | None = None


def canonical(value):
    return json.dumps(value, default=str, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def shift_months(day: date, months: int) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def month_end(day: date) -> date:
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])


def write_table(path: Path, table: pa.Table):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        pq.write_table(table, temporary, compression="zstd")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


VINTAGE_SCHEMA = pa.schema(
    [
        ("period", pa.date32()),
        ("available", pa.date32()),
        ("value", pa.float64()),
        ("verified_release", pa.bool_()),
        ("publication_url", pa.string()),
    ]
)


class Store:
    def __init__(self, root: Path):
        self.root = root

    def archive(self, body: bytes) -> str:
        key = hashlib.sha256(body).hexdigest()
        path = self.root / "raw" / key
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
                handle.write(body)
                temporary = Path(handle.name)
            os.replace(temporary, path)
        return key

    def save(self, series: Series, fetched: datetime, origin: str, raw: list[str], rows: list[Vintage]):
        if not rows:
            raise ValueError(f"{series.native_id}: no vintage rows")
        by_key = {}
        for row in sorted(rows, key=lambda row: (row.period, row.available)):
            key = row.period, row.available
            if key in by_key and by_key[key] != row:
                raise ValueError(f"{series.native_id}: conflicting records for {key}")
            by_key[key] = row
        meta = {
            "series": asdict(series),
            "origin": origin,
            "raw": raw,
            "fetched": fetched.isoformat(),
        }
        directory = self.root / "vintages" / series.source / series.native_id
        path = directory / f"{fetched:%Y%m%dT%H%M%S%f}-{digest(meta)[:12]}.parquet"
        table = pa.Table.from_pylist([asdict(row) for row in by_key.values()], schema=VINTAGE_SCHEMA)
        write_table(path, table.replace_schema_metadata({b"capture": canonical(meta).encode()}))

    def captures(self, source=None):
        pattern = f"vintages/{source}/*" if source is not None else "vintages/*/*"
        for directory in sorted(self.root.glob(pattern)):
            files = sorted(directory.glob("*.parquet"))
            if not files:
                continue
            table = pq.read_table(files[-1])
            meta = json.loads(table.schema.metadata[b"capture"])
            yield Series(**meta["series"]), meta, [Vintage(**row) for row in table.to_pylist()]
