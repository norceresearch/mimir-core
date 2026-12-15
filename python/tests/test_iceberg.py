import dataclasses
from datetime import UTC, datetime
from typing import ClassVar

import pandas as pd
import pyarrow as pa
import pytest
from fixturetypes.demo.greeting import Author, Greeting, Language
from pyiceberg.catalog.memory import InMemoryCatalog
from pyiceberg.exceptions import NoSuchTableError

from mimir_core import iceberg as ice
from mimir_core.iceberg import Iceberg, OutputFormat, Read

GREETINGS = "demo.greetings"


@pytest.fixture
def catalog(tmp_path):
    return InMemoryCatalog("test", warehouse=f"file://{tmp_path}")


@pytest.fixture
def iceberg(catalog):
    return Iceberg(catalog=lambda: catalog)


def greetings(prefix: str = "g") -> list[Greeting]:
    return [
        Greeting(
            id=f"{prefix}{n}",
            text="Hei",
            language=language,
            author=Author(name="Kari", languages=[language]) if n else None,
            sent_at=datetime(2026, 1, 2, tzinfo=UTC),
            reply_count=n or None,
        )
        for n, language in enumerate([Language.Norwegian, Language.English, Language.Norwegian])
    ]


def write(iceberg, items, **options):
    @iceberg(writes=Greeting, **options)
    def load(load_all: bool = False):
        return items

    return load


def read_all(iceberg, **options):
    @iceberg(reads=[Read(Greeting, **options)])
    def consume(rows):
        return rows if rows is None or isinstance(rows, pa.Table) else list(rows)

    return consume()


def ids(rows) -> list[str]:
    return sorted(row.id for row in rows)


# Generated classes, through the decorator


def test_write_then_read_round_trips(iceberg):
    written = greetings()
    write(iceberg, written)()
    assert sorted(read_all(iceberg), key=lambda g: g.id) == written


def test_write_replaces_the_table(iceberg):
    write(iceberg, greetings("first"))()
    write(iceberg, greetings("second")[:1])()
    assert ids(read_all(iceberg)) == ["second0"]


def test_write_accepts_dicts_and_generators(iceberg):
    write(iceberg, (g.to_dict() for g in greetings()))()
    assert len(read_all(iceberg)) == 3


def test_write_accepts_a_dataframe(iceberg):
    frame = pd.DataFrame([g.to_dict() for g in greetings()])
    frame["reply_count"] = float("nan")
    frame["not_in_the_type"] = 1
    write(iceberg, frame)()
    stored = read_all(iceberg)
    assert ids(stored) == ["g0", "g1", "g2"]
    assert all(g.reply_count is None for g in stored)


def test_a_dataframe_may_be_empty_or_lack_optional_columns(iceberg, catalog):
    write(iceberg, pd.DataFrame([]))()
    assert not catalog.table_exists(GREETINGS)

    frame = pd.DataFrame([g.to_dict() for g in greetings()]).drop(columns=["author", "reply_count"])
    write(iceberg, frame)()
    assert [(g.author, g.reply_count) for g in read_all(iceberg)] == [(None, None)] * 3


def test_empty_result_writes_nothing(iceberg, catalog):
    write(iceberg, [])()
    assert not catalog.table_exists(GREETINGS)


def test_read_as_arrow(iceberg):
    write(iceberg, greetings())()
    table = read_all(iceberg, output=OutputFormat.ARROW_TABLE)
    assert table.num_rows == 3
    assert set(table.column("language").to_pylist()) == {"Norwegian", "English"}


def test_missing_table_fails_unless_optional(iceberg):
    with pytest.raises(NoSuchTableError, match=GREETINGS):
        read_all(iceberg)
    assert read_all(iceberg, optional=True) is None


def test_upsert_on_identifier_fields(iceberg):
    original = greetings()
    write(iceberg, original, identifier_fields=["id", "language"])(load_all=True)

    changed = original[0].to_dict() | {"text": "changed"}
    write(iceberg, [changed], identifier_fields=["id", "language"])()

    rows = {g.id: g.text for g in read_all(iceberg)}
    assert rows == {"g0": "changed", "g1": "Hei", "g2": "Hei"}


def test_load_all_replaces_an_upserted_table(iceberg):
    write(iceberg, greetings("old"), identifier_fields=["id"])(load_all=True)
    write(iceberg, greetings("new")[:1], identifier_fields=["id"])(load_all=True)
    assert ids(read_all(iceberg)) == ["new0"]


def test_load_all_must_be_a_bool(iceberg):
    with pytest.raises(TypeError, match="expected bool"):
        write(iceberg, greetings(), identifier_fields=["id"])(load_all="yes")


def test_batch_size_must_be_positive(iceberg):
    with pytest.raises(ValueError, match="batch_size"):
        iceberg(writes=Greeting, batch_size=0)


def test_read_can_name_another_table(iceberg, catalog):
    elsewhere = Iceberg(catalog=lambda: catalog, table_id=lambda model: "other.greetings")
    elsewhere(writes=Greeting)(lambda: greetings("o"))()

    assert ids(read_all(iceberg, table="other.greetings")) == ["o0", "o1", "o2"]


def test_upsert_needs_a_load_all_parameter(iceberg):
    with pytest.raises(ValueError, match="load_all"):

        @iceberg(writes=Greeting, identifier_fields=["id"])
        def load():
            return []


def test_columns_the_type_no_longer_has_are_dropped(iceberg, catalog):
    stale = pa.schema(list(Greeting.arrow_schema()) + [pa.field("old", pa.large_string())])
    catalog.create_namespace("demo")
    catalog.create_table(GREETINGS, schema=stale)

    write(iceberg, greetings())()

    columns = [field.name for field in catalog.load_table(GREETINGS).schema().fields]
    assert columns == [field.name for field in Greeting.arrow_schema()]
    assert len(read_all(iceberg)) == 3


# What a project binds the decorator to


def test_a_type_without_a_marker_needs_the_projects_own_table_rule(catalog):
    with pytest.raises(ValueError, match="Author has no iceberg table"):
        Iceberg(catalog=lambda: catalog)(writes=Author)

    by_module = Iceberg(catalog=lambda: catalog, table_id=lambda model: model.__module__.split(".", 1)[1])

    @by_module(writes=Author)
    def load():
        return [Author(name="Kari", languages=[])]

    load()
    assert catalog.table_exists("demo.greeting")


def test_tasks_carry_the_tables_they_touch(iceberg):
    @iceberg(writes=Greeting, reads=[Greeting, Read(Greeting, table="other.greetings")])
    def task(a, b): ...

    assert task.iceberg_reads == [GREETINGS, "other.greetings"]
    assert task.iceberg_writes == [GREETINGS]


def test_after_write_runs_once_the_table_exists(iceberg):
    seen = []

    def load(items):
        @iceberg(writes=Greeting, after_write=seen.append)
        def _load():
            return items

        _load()

    load([])
    assert seen == []
    load(greetings())
    assert seen == [GREETINGS]
    # Nothing new to write, but the table is there to be looked after
    load([])
    assert seen == [GREETINGS, GREETINGS]


def test_no_connection_is_made_when_there_is_nothing_to_read_or_write():
    def unreachable():
        raise AssertionError("connected")

    @Iceberg(catalog=unreachable)(writes=Greeting)
    def load():
        return None

    load()


def test_ensure_namespaces_creates_the_parents(catalog):
    ice.ensure_namespaces(catalog, "datalake.raw.fish")
    assert [".".join(ns) for ns in catalog.list_namespaces()] == ["datalake"]
    assert catalog.list_namespaces("datalake.raw") == [("datalake", "raw", "fish")]
    ice.ensure_namespaces(catalog, "datalake.raw.fish")


# Batch sizing


def _batch_of_width(bytes_per_row: int, rows: int = 100):
    return pa.record_batch({"blob": pa.array([b"x" * bytes_per_row] * rows)})


@pytest.mark.parametrize(
    "bytes_per_row,expected",
    [(1, ice.BATCH_SIZE_MAX), (10_000, ice.BATCH_SIZE_MIN), (1_000_000, ice.BATCH_SIZE_MIN)],
)
def test_measured_batch_size_is_clamped(bytes_per_row, expected):
    assert ice._measured_batch_size(_batch_of_width(bytes_per_row)) == expected


def test_measured_batch_size_tracks_the_memory_target():
    batch = _batch_of_width(1_000)
    rows = ice._measured_batch_size(batch)

    assert ice.BATCH_SIZE_MIN < rows < ice.BATCH_SIZE_MAX
    assert rows * batch.nbytes / batch.num_rows == pytest.approx(ice.BATCH_TARGET_BYTES, rel=0.05)


def test_measured_batch_size_shrinks_as_rows_widen():
    sizes = [ice._measured_batch_size(_batch_of_width(w)) for w in (100, 500, 2_000)]
    assert sizes == sorted(sizes, reverse=True)


def test_measured_batch_size_survives_an_empty_batch():
    assert ice._measured_batch_size(_batch_of_width(10, rows=0)) == ice.BATCH_SIZE_MIN


class _WidthModel:
    """A stand-in type whose rows are a fixed number of bytes."""

    def __init__(self, blob):
        self.blob = blob

    @classmethod
    def from_dict(cls, obj):
        return cls(obj["blob"])

    @classmethod
    def to_record_batch(cls, items):
        return pa.record_batch({"blob": pa.array([i.blob for i in items])})


def _dicts(n, bytes_per_row=1_000):
    return ({"blob": b"x" * bytes_per_row} for _ in range(n))


@pytest.mark.parametrize("n", [250, 10, 0])
def test_sampled_batch_size_restores_every_row(n):
    restored, size = ice._sampled_batch_size(_dicts(n), _WidthModel)
    assert len(list(restored)) == n
    assert n or size == ice.BATCH_SIZE_MIN


def test_sampled_batch_size_agrees_with_a_full_measurement():
    restored, sampled = ice._sampled_batch_size(_dicts(10_000), _WidthModel)
    # The sampled rows come back as models, the rest as the dicts they were
    rows = ice._collect_batch(restored, _WidthModel, 10_000)
    whole = ice._measured_batch_size(_WidthModel.to_record_batch(rows))

    assert len(rows) == 10_000
    assert sampled == pytest.approx(whole, rel=0.05)


# One transaction per write


@dataclasses.dataclass
class _Row:
    id: int
    name: str

    SCHEMA: ClassVar[pa.Schema] = pa.schema(
        [pa.field("id", pa.int64(), nullable=False), pa.field("name", pa.large_utf8())]
    )

    @classmethod
    def from_dict(cls, obj):
        return obj if isinstance(obj, cls) else cls(**obj)

    @classmethod
    def from_record_batch(cls, batch):
        return [cls(**row) for row in batch.to_pylist()]

    @classmethod
    def to_record_batch(cls, items):
        return pa.RecordBatch.from_pylist([dataclasses.asdict(i) for i in items], schema=cls.SCHEMA)

    @classmethod
    def iceberg_table(cls):
        return "test.rows"


def _rows(catalog) -> list[tuple]:
    rows = catalog.load_table("test.rows").scan().to_arrow().to_pylist()
    return sorted((row["id"], row["name"]) for row in rows)


def _then_fail(*rows):
    yield from rows
    raise RuntimeError("source went away")


def _upsert(iceberg, rows):
    @iceberg(writes=_Row, identifier_fields=["id"], batch_size=1)
    def _load(load_all: bool = False):
        return rows

    _load()


def _overwrite(iceberg, rows, model=_Row):
    @iceberg(writes=model, batch_size=1)
    def _load():
        return rows

    _load()


def test_failed_upsert_into_empty_table_keeps_the_table(iceberg, catalog):
    ice.ensure_namespaces(catalog, "test")
    table = catalog.create_table("test.rows", schema=_Row.SCHEMA)
    with table.update_schema() as update:
        update.set_identifier_fields("id")

    with pytest.raises(RuntimeError, match="source went away"):
        _upsert(iceberg, _then_fail(_Row(1, "a"), _Row(2, "b")))

    assert _rows(catalog) == []


def test_upsert_updates_rows_staged_by_earlier_batches(iceberg, catalog):
    _upsert(iceberg, [_Row(1, "a")])
    _upsert(iceberg, [_Row(2, "b"), _Row(2, "c"), _Row(1, "z")])
    assert _rows(catalog) == [(1, "z"), (2, "c")]


def test_failed_overwrite_keeps_the_previous_rows(iceberg, catalog):
    _overwrite(iceberg, [_Row(1, "a"), _Row(2, "b")])

    with pytest.raises(RuntimeError, match="source went away"):
        _overwrite(iceberg, _then_fail(_Row(3, "c")))

    assert _rows(catalog) == [(1, "a"), (2, "b")]


def test_failed_create_leaves_no_table(iceberg, catalog):
    with pytest.raises(RuntimeError, match="source went away"):
        _overwrite(iceberg, _then_fail(_Row(1, "a")))

    assert not catalog.table_exists("test.rows")


def test_failed_upsert_keeps_the_previous_rows(iceberg, catalog):
    _upsert(iceberg, [_Row(1, "a")])

    with pytest.raises(RuntimeError, match="source went away"):
        _upsert(iceberg, _then_fail(_Row(1, "z"), _Row(2, "b")))

    assert _rows(catalog) == [(1, "a")]


def test_after_write_is_skipped_when_the_write_fails(iceberg):
    seen = []

    @iceberg(writes=_Row, after_write=seen.append)
    def _load():
        return _then_fail(_Row(1, "a"))

    with pytest.raises(RuntimeError, match="source went away"):
        _load()

    assert seen == []


def test_many_batches_commit_once_as_one_snapshot(iceberg, catalog, monkeypatch):
    commits = []
    commit_table = catalog.commit_table
    monkeypatch.setattr(catalog, "commit_table", lambda *a, **kw: commits.append(1) or commit_table(*a, **kw))

    _overwrite(iceberg, [_Row(i, "a") for i in range(3)])
    assert len(commits) == 1
    assert len(catalog.load_table("test.rows").metadata.snapshots) == 1

    _overwrite(iceberg, [_Row(i, "b") for i in range(3)])
    assert len(commits) == 2
    assert _rows(catalog) == [(0, "b"), (1, "b"), (2, "b")]


# Schema evolution


@dataclasses.dataclass
class _RowWithListName(_Row):
    name: list[str]
    email: str

    SCHEMA: ClassVar[pa.Schema] = pa.schema(
        [
            pa.field("id", pa.int64(), nullable=False),
            pa.field("name", pa.list_(pa.large_utf8())),
            pa.field("email", pa.large_utf8()),
        ]
    )


@dataclasses.dataclass
class _RowWithStrId(_Row):
    id: str

    SCHEMA: ClassVar[pa.Schema] = pa.schema(
        [pa.field("id", pa.large_utf8(), nullable=False), pa.field("name", pa.large_utf8())]
    )


def test_unevolvable_schema_change_says_how_to_recover(iceberg, catalog):
    _overwrite(iceberg, [_Row(1, "a")])

    with pytest.raises(ValueError, match=r"'test\.rows'.*[Dd]rop the table"):
        _overwrite(iceberg, [_RowWithListName(1, ["a"], "a@example.com")], _RowWithListName)

    assert _rows(catalog) == [(1, "a")]


def test_upsert_with_a_changed_schema_says_to_reload(iceberg, catalog):
    _upsert(iceberg, [_Row(1, "a")])

    @iceberg(writes=_RowWithListName, identifier_fields=["id"])
    def _load(load_all: bool = False):
        return [_RowWithListName(1, ["a"], "a@example.com")]

    with pytest.raises(ValueError, match=r"'test\.rows'.*load_all=True"):
        _load()

    assert _rows(catalog) == [(1, "a")]


def test_type_change_evolves_the_schema(iceberg, catalog):
    # pyiceberg words a changed column type differently from an added column;
    # both must reach union_by_name instead of surfacing as a raw field dump
    _overwrite(iceberg, [_Row(1, "a")])
    _overwrite(iceberg, [_RowWithStrId("1", "a")], _RowWithStrId)
    assert _rows(catalog) == [("1", "a")]


def _evolve(catalog, before: pa.Schema, after: pa.Schema, stored: dict, incoming: dict):
    """Create `test.t` as `before` holding `stored`, then overwrite it with `incoming` as `after`."""
    catalog.create_namespace("test")
    table = catalog.create_table("test.t", schema=before)
    if not before.field(0).nullable:
        with table.update_schema() as update:
            update.set_identifier_fields(before.field(0).name)
    table.append(pa.table(stored, schema=before))

    evolved = pa.table(incoming, schema=after)
    txn = table.transaction()
    ice.overwrite_with_schema_evolution(txn, "test.t", evolved)
    txn.commit_transaction()
    return catalog.load_table("test.t"), evolved


def _strings(*names: str) -> pa.Schema:
    return pa.schema([pa.field(name, pa.large_utf8(), nullable=name != "person_id") for name in names])


@pytest.mark.parametrize(
    "before",
    [
        ("person_id", "status", "last_updated"),
        # union_by_name never removes, so a field dropped from the type lingers;
        # it must not stop a field added mid-type from being placed correctly
        ("person_id", "status", "obsolete", "last_updated"),
    ],
)
def test_a_field_added_mid_type_leaves_the_table_upsertable(catalog, before):
    # union_by_name appends, so without a reorder the table keeps the new column
    # last while the type has it in the middle, and every later upsert fails
    after = ("person_id", "status", "contact_points", "last_updated")
    table, evolved = _evolve(
        catalog,
        _strings(*before),
        _strings(*after),
        {name: ["1"] for name in before},
        {name: ["1", "2"] for name in after},
    )

    assert [field.name for field in table.schema().fields] == list(after)
    table.upsert(evolved)


def test_a_field_added_inside_a_struct_evolves(catalog):
    def schema(*inner: str) -> pa.Schema:
        address = pa.struct([pa.field(name, pa.large_utf8()) for name in inner])
        return pa.schema([pa.field("id", pa.int64()), pa.field("address", address)])

    table, _ = _evolve(
        catalog,
        schema("street", "city"),
        schema("street", "city", "zip_code"),
        {"id": [1], "address": [{"street": "Foo St", "city": "Oslo"}]},
        {"id": [2], "address": [{"street": "Bar St", "city": "Bergen", "zip_code": "5020"}]},
    )

    nested = table.schema().find_field("address").field_type.fields
    assert [field.name for field in nested] == ["street", "city", "zip_code"]


def test_create_is_invisible_until_committed(catalog):
    catalog.create_namespace("test")
    data = pa.table({"id": [1, 2], "name": ["a", "b"]}, schema=_Row.SCHEMA)

    txn = ice.create_table_transaction(catalog, "test.rows", data)
    assert not catalog.table_exists("test.rows")

    txn.commit_transaction()
    assert _rows(catalog) == [(1, "a"), (2, "b")]


class _FakeUpdate:
    def __init__(self, calls):
        self.calls = calls

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def union_by_name(self, schema):
        self.calls.append(("union", tuple(f.name for f in schema)))

    def delete_column(self, name):
        self.calls.append(("delete", name))

    def move_first(self, name):
        self.calls.append(("first", name))

    def move_after(self, name, after):
        self.calls.append(("after", name, after))


class _FakeTransaction:
    """Carries a column order and records how it was asked to change it."""

    def __init__(self, names):
        fields = [pa.field(n, pa.int64()) for n in names]
        schema = type("S", (), {"fields": fields})()
        self.table_metadata = type("M", (), {"schema": lambda self: schema})()
        self.calls: list[tuple] = []

    def update_schema(self, allow_incompatible_changes=False):
        return _FakeUpdate(self.calls)


def _aligned(stored: list[str], incoming: list[str], **options) -> list[tuple]:
    txn = _FakeTransaction(stored)
    ice._align_columns(txn, pa.schema([pa.field(n, pa.int64()) for n in incoming]), **options)
    return txn.calls


def test_a_matching_table_is_left_alone():
    assert _aligned(["a", "b", "c"], ["a", "b", "c"]) == []


def test_columns_are_pinned_to_their_predecessor():
    calls = _aligned(
        ["person_id", "status", "last_updated", "contact_points"],
        ["person_id", "status", "contact_points", "last_updated"],
    )
    assert calls == [
        ("first", "person_id"),
        ("after", "status", "person_id"),
        ("after", "contact_points", "status"),
        ("after", "last_updated", "contact_points"),
    ]


def test_a_dropped_column_does_not_disable_reordering():
    # Requiring both sets to be equal meant one stale column switched
    # reordering off for the whole table, permanently
    calls = _aligned(["person_id", "obsolete", "last_updated", "status"], ["person_id", "status", "last_updated"])

    assert ("delete", "obsolete") in calls
    assert [c for c in calls if c[0] != "delete"] == [
        ("first", "person_id"),
        ("after", "status", "person_id"),
        ("after", "last_updated", "status"),
    ]


def test_a_column_not_yet_added_is_ordered_around_only_when_evolving():
    stored = ["person_id", "last_updated", "status"]
    incoming = ["person_id", "status", "contact_points", "last_updated"]

    # Without evolve, union_by_name has not run, so it cannot be moved
    assert ("after", "contact_points", "status") not in _aligned(stored, incoming)

    calls = _aligned(stored, incoming, evolve=True)
    assert calls[0][0] == "union"
    assert ("after", "contact_points", "status") in calls
