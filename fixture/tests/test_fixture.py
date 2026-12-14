"""The fixture crate imported as a Python package: what `setup!` and the macros give a types crate."""

from datetime import datetime, timezone

import pyarrow as pa

from fixturetypes.demo.greeting import Author, Greeting, Language, greet
from fixturetypes.demo.summary import GreetingSummary


def greeting() -> Greeting:
    return Greeting(
        id="1",
        text="Hei",
        language=Language.Norwegian,
        author=Author(name="Kari", languages=[Language.Norwegian, Language.English]),
        sent_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
        reply_count=None,
    )


def test_classes_know_their_module():
    assert Greeting.__module__ == "fixturetypes.demo.greeting"
    assert Language.__module__ == "fixturetypes.demo.greeting"


def test_iceberg_table_is_the_namespace_and_the_dbt_name():
    assert Greeting.iceberg_table() == "demo.greetings"
    # the model's dotted prefix is its dbt name, not part of the table
    assert GreetingSummary.iceberg_table() == "demo.greeting_summary"
    assert Author.iceberg_table() is None
    assert Greeting.fetched_from() == "https://example.org/greetings/{id}"


def test_round_trips():
    original = greeting()
    assert Greeting.from_dict(original.to_dict()) == original
    assert Greeting.from_json(original.to_json()) == original
    assert Greeting.from_dict({"id": "1", "text": "Hi", "language": "English", "sentAt": "2026-01-02T00:00:00Z"}).author is None

    batch = Greeting.to_record_batch([original])
    assert isinstance(batch, pa.RecordBatch)
    assert batch.schema == Greeting.arrow_schema()
    assert Greeting.from_record_batch(batch) == [original]


def test_function():
    assert greet("Kari", Language.Norwegian).text == "Hei, Kari"
