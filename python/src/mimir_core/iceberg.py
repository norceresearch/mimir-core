"""Read and write the records of a types crate as Iceberg tables.

A project binds the decorator once to how it reaches its catalog and how its
types name their tables, then uses it on every task:

    iceberg = Iceberg(catalog=get_catalog)

    @iceberg(writes=Publication)
    def load():
        yield Publication(...)

    @iceberg(writes=Person, reads=[Publication])
    def people(publications):
        ...
"""

import itertools
import sys
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from enum import Enum
from functools import wraps
from inspect import signature
from typing import Any, Protocol, Self

import pyarrow as pa
from loguru import logger
from pyiceberg.catalog import Catalog
from pyiceberg.exceptions import NoSuchNamespaceError, NoSuchTableError
from pyiceberg.table import Transaction

# Rows per batch on the way to Arrow are sized so a batch holds about this much.
# It bounds the Python objects held per `to_record_batch` call, not the data
# files: pyiceberg groups the batches into files of the table's
# write.target-file-size-bytes (512MB of Arrow by default), which is also the
# peak memory of a write. The Arrow buffers measured are smaller than the real
# footprint, so this sits well under the memory there is to spend.
BATCH_TARGET_BYTES = 64 * 1024 * 1024
BATCH_SAMPLE_ROWS = 100
BATCH_SIZE_MIN = 10_000
BATCH_SIZE_MAX = 1_000_000


class MimirType(Protocol):
    """What every class of a types crate provides."""

    @classmethod
    def arrow_schema(cls) -> pa.Schema: ...

    @classmethod
    def from_dict(cls, obj: dict[str, Any] | Self) -> Self: ...

    @classmethod
    def from_record_batch(cls, batch: pa.RecordBatch) -> list[Self]: ...

    @classmethod
    def to_record_batch(cls, items: list[Self]) -> pa.RecordBatch: ...

    @classmethod
    def iceberg_table(cls) -> str | None: ...

    @classmethod
    def fetched_from(cls) -> str | None: ...


class OutputFormat(str, Enum):
    """How a table that is read reaches the function."""

    MODELS = "models"
    ARROW_TABLE = "arrow"


@dataclass
class Read:
    """A table for `@iceberg` to read and pass to the function."""

    model: type[MimirType]
    output: OutputFormat = OutputFormat.MODELS
    # Pass None instead of failing when the table does not exist
    optional: bool = False
    # Instead of the table the project's `table_id` gives the model
    table: str | None = None


def marked_table(model: type[MimirType]) -> str:
    """The table a type's `dbt_source` or `dbt_model` marker names."""
    if (table := model.iceberg_table()) is None:
        raise ValueError(
            f"{model.__name__} has no iceberg table configured (iceberg_table() returned None). "
            "Set 'dbt_model' or 'dbt_source' for this type and rebuild."
        )
    return table


@dataclass(frozen=True)
class Iceberg:
    """A project's `@iceberg` decorator.

    `catalog` is called for a connection each time a decorated function runs.
    `table_id` names the table of a type; the default is the one its dbt
    marker names, and a project whose types are tables without a marker passes
    its own rule.
    """

    catalog: Callable[[], Catalog]
    table_id: Callable[[type[MimirType]], str] = marked_table

    def __call__(
        self,
        writes: type[MimirType] | None = None,
        reads: list[type[MimirType] | Read] | None = None,
        *,
        batch_size: int | None = None,
        identifier_fields: list[str] | None = None,
        after_write: Callable[[str], None] | None = None,
    ) -> Callable:
        """Read tables into a function's arguments and write what it returns.

        Each entry in `reads` is passed as a positional argument, in order: an
        iterable of model instances, or a pyarrow Table with
        `Read(model, output=OutputFormat.ARROW_TABLE)`.

        With `writes`, what the function returns or yields (model instances,
        dicts or a pandas DataFrame) replaces the type's table in one
        transaction, evolving its schema to match the type. Returning None
        skips the write, and an empty result leaves the table as it was. With
        `identifier_fields` the rows are upserted on those fields instead; the
        function must then take a `load_all` argument, and `load_all=True`
        replaces the table.

        `batch_size` fixes the rows per batch, which is otherwise sized from
        the data. `after_write` is called with the table id once a write has
        committed, and also when there was nothing to write to an existing
        table.
        """
        if batch_size is not None and batch_size < 1:
            raise ValueError(f"batch_size must be at least 1, got {batch_size}")
        resolved = [r if isinstance(r, Read) else Read(model=r) for r in reads or []]
        read_ids = [r.table or self.table_id(r.model) for r in resolved]
        write_id = self.table_id(writes) if writes else None

        def wrapper(f):
            if identifier_fields and "load_all" not in signature(f).parameters:
                raise ValueError(f"{f.__name__} uses identifier_fields but has no 'load_all' parameter")

            @wraps(f)
            def inner(*args, **kwargs):
                injected = []
                if resolved:
                    catalog = self.catalog()
                    for entry, tid in zip(resolved, read_ids):
                        try:
                            injected.append(read(catalog, tid, entry.model, entry.output))
                        except NoSuchTableError:
                            if not entry.optional:
                                raise
                            logger.warning(f"Table '{tid}' not found, optional=True, passing None")
                            injected.append(None)

                result = f(*injected, *args, **kwargs)
                if writes is None or write_id is None or result is None:
                    return result

                bound = signature(f).bind(*injected, *args, **kwargs)
                bound.apply_defaults()
                load_all = bound.arguments.get("load_all", False)
                if not isinstance(load_all, bool):
                    raise TypeError(f"{f.__name__} has load_all of type {type(load_all)}, expected bool")

                exists = write(
                    # A new connection: the function can run past the life of the token the reads used
                    self.catalog(),
                    write_id,
                    writes,
                    result,
                    batch_size=batch_size,
                    identifier_fields=identifier_fields,
                    load_all=load_all,
                )
                if exists and after_write:
                    after_write(write_id)

            # The tables a task touches, for whatever checks a project's DAGs or
            # pipelines against its code. setattr, as a wrapped function's type
            # declares no such attributes.
            setattr(inner, "iceberg_reads", read_ids)  # noqa: B010
            setattr(inner, "iceberg_writes", [write_id] if write_id else [])  # noqa: B010
            return inner

        return wrapper


def ensure_namespaces(catalog: Catalog, *namespaces: str) -> None:
    """Create each dotted namespace and its parents where missing.

    Also for use ahead of dbt: Trino cannot create a nested Iceberg namespace
    with CREATE SCHEMA.
    """
    for namespace in namespaces:
        parts = tuple(namespace.split("."))
        for depth in range(1, len(parts) + 1):
            try:
                catalog.load_namespace_properties(parts[:depth])
            except NoSuchNamespaceError:
                catalog.create_namespace(parts[:depth])


def read(
    catalog: Catalog,
    table_id: str,
    model: type[MimirType],
    output: OutputFormat = OutputFormat.MODELS,
) -> pa.Table | Iterator[MimirType]:
    """The rows of `table_id`: `model` instances, streamed, or one pyarrow Table."""
    try:
        table = catalog.load_table(table_id)
    except NoSuchTableError as e:
        # pyiceberg's message does not name the table
        raise NoSuchTableError(f"Table '{table_id}' not found") from e

    scan = table.scan()
    if output == OutputFormat.ARROW_TABLE:
        return scan.to_arrow()
    return (record for batch in scan.to_arrow_batch_reader() for record in model.from_record_batch(batch))


def write(
    catalog: Catalog,
    table_id: str,
    model: type[MimirType],
    data: Iterable,
    *,
    batch_size: int | None = None,
    identifier_fields: list[str] | None = None,
    load_all: bool = False,
) -> bool:
    """Write `data` to `table_id` in one transaction and say whether the table exists afterwards.

    One transaction, so readers never see a partial write and a failure
    commits nothing. Replaces the table, or with `identifier_fields` and
    without `load_all` upserts on those fields.
    """
    items = _from_dataframe(model, data) if _is_dataframe(data) else iter(data)
    ensure_namespaces(catalog, table_id.rsplit(".", 1)[0])

    try:
        existing = catalog.load_table(table_id)
    except NoSuchTableError:
        existing = None

    if batch_size is None:
        items, rows_per_batch = _sampled_batch_size(items, model)
    else:
        rows_per_batch = batch_size
    rows = 0

    def batches() -> Iterator[pa.RecordBatch]:
        nonlocal rows, rows_per_batch
        while chunk := _collect_batch(items, model, rows_per_batch):
            batch = model.to_record_batch(chunk)
            if batch_size is None:
                rows_per_batch = _measured_batch_size(batch)
            rows += batch.num_rows
            yield batch

    txn: Transaction | None = None
    if existing and identifier_fields and not load_all:
        # pyiceberg only upserts a materialised table, so this stages one
        # upsert (and its snapshots) per batch inside the commit
        for batch in batches():
            txn = txn or existing.transaction()
            try:
                txn.upsert(pa.Table.from_batches([batch]))
            except ValueError as e:
                if not is_schema_mismatch(e):
                    raise
                raise ValueError(
                    f"Upsert into '{table_id}' failed, likely a schema change. "
                    "Incremental runs do not evolve the schema: rows not in this delta "
                    "would keep nulls for the new field(s) until the next full reload. "
                    "Re-run with load_all=True to overwrite and evolve the schema."
                ) from e
    else:
        stream = batches()
        if (first := next(stream, None)) is not None:
            reader = pa.RecordBatchReader.from_batches(first.schema, itertools.chain([first], stream))
            if existing:
                logger.info(f"Table '{table_id}' found, overwriting.")
                txn = existing.transaction()
                overwrite_with_schema_evolution(txn, table_id, reader)
            else:
                logger.info(f"Table '{table_id}' not found, creating.")
                txn = create_table_transaction(catalog, table_id, reader, identifier_fields)

    if txn is None:
        logger.info(f"Nothing to write to '{table_id}'.")
    else:
        txn.commit_transaction()
        logger.info(f"Committed {rows} rows to '{table_id}'.")
    return existing is not None or txn is not None


def _is_dataframe(data: object) -> bool:
    # Without importing pandas: whoever hands over a DataFrame has it loaded
    pandas = sys.modules.get("pandas")
    return pandas is not None and isinstance(data, pandas.DataFrame)


def _from_dataframe(model: type[MimirType], frame) -> Iterator[MimirType]:
    """The rows of `frame` as `model`s.

    Columns the type lacks are ignored, and optional fields the frame lacks are None.
    """
    # A frame built from no rows has no columns to match the schema against
    if frame.empty:
        return iter(())
    schema = model.arrow_schema()
    frame = frame.assign(**{f.name: None for f in schema if f.nullable and f.name not in frame.columns})
    # Arrow casts each column to the type's, and stores NaN and NaT as missing
    table = pa.Table.from_pandas(frame, schema=schema, preserve_index=False)
    return (record for batch in table.to_batches() for record in model.from_record_batch(batch))


def _collect_batch(items: Iterator, model: type[MimirType], n: int) -> list:
    """Up to `n` items as model instances."""
    return [model.from_dict(item) if isinstance(item, dict) else item for item in itertools.islice(items, n)]


def _measured_batch_size(batch: pa.RecordBatch) -> int:
    """How many rows of this width fit in BATCH_TARGET_BYTES."""
    if not batch.num_rows:
        return BATCH_SIZE_MIN
    per_row = max(batch.nbytes / batch.num_rows, 1)
    return min(max(int(BATCH_TARGET_BYTES / per_row), BATCH_SIZE_MIN), BATCH_SIZE_MAX)


def _sampled_batch_size(items: Iterator, model: type[MimirType]) -> tuple[Iterator, int]:
    """Size the first batch from the head of the stream, then put the head back.

    Returns the restored iterator, since the sample cannot be pushed back into
    the original one.
    """
    sample = _collect_batch(items, model, BATCH_SAMPLE_ROWS)
    if not sample:
        return iter(()), BATCH_SIZE_MIN
    return itertools.chain(sample, items), _measured_batch_size(model.to_record_batch(sample))


def is_schema_mismatch(e: ValueError) -> bool:
    # pyiceberg words it as an "update the schema first" hint for extra columns,
    # and a "Mismatch in fields" table for a changed type
    msg = str(e).lower()
    return "schema" in msg or "mismatch in fields" in msg


def _align_columns(txn: Transaction, schema: pa.Schema, evolve: bool = False) -> None:
    """Stage making the table's columns match the type's.

    Drops what the type no longer has and puts the rest in the type's order.
    With `evolve` the type's new columns are added first (`union_by_name`
    appends them last). Staged on `txn`, so a dropped column, which cannot be
    undone, never commits without the write that justifies it.
    """
    stored = [field.name for field in txn.table_metadata.schema().fields]
    incoming = [field.name for field in schema]
    stale = [name for name in stored if name not in incoming]
    # Without evolve, only what the table already has can be moved
    wanted = incoming if evolve else [name for name in incoming if name in stored]

    if not (evolve or stale or stored != wanted):
        return
    with txn.update_schema(allow_incompatible_changes=evolve) as update:
        if evolve:
            update.union_by_name(schema)
        for name in stale:
            update.delete_column(name)
        if wanted:
            update.move_first(wanted[0])
            for previous, name in itertools.pairwise(wanted):
                update.move_after(name, previous)
    if stale:
        logger.info(f"Dropping columns the type no longer has: {stale}")


def overwrite_with_schema_evolution(txn: Transaction, table_id: str, data: pa.Table | pa.RecordBatchReader) -> None:
    """Stage an overwrite of the transaction's table, evolving its schema if the type changed.

    First a direct overwrite, which works when the table already holds the
    type's columns; then `union_by_name`, for added columns, type promotions
    and nested struct changes. A reader survives the first attempt because
    pyiceberg checks the schema before consuming anything. A struct field
    changing type, such as `Vec<String>` to `Vec<Struct>`, cannot evolve.
    """
    try:
        _align_columns(txn, data.schema)
        txn.overwrite(data)
        return
    except ValueError as e:
        if not is_schema_mismatch(e):
            raise
        logger.warning(f"Schema mismatch on '{table_id}': {e}")

    try:
        _align_columns(txn, data.schema, evolve=True)
    except ValueError as e:
        raise ValueError(
            f"Cannot evolve '{table_id}' to the new schema. Drop the table to have the next run recreate it.\n{e}"
        ) from e
    txn.overwrite(data)
    logger.info(f"Schema evolved for '{table_id}' via union_by_name")


def create_table_transaction(
    catalog: Catalog,
    table_id: str,
    data: pa.Table | pa.RecordBatchReader,
    identifier_fields: list[str] | None = None,
) -> Transaction:
    """Stage creating `table_id` with `data` as its first rows; it does not exist until the transaction commits."""
    txn = catalog.create_table_transaction(identifier=table_id, schema=data.schema)
    if identifier_fields:
        with txn.update_schema() as update:
            update.set_identifier_fields(*identifier_fields)
    txn.append(data)
    return txn
