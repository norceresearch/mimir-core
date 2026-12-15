# mimir-core

[![CI](https://github.com/norceresearch/mimir-core/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/norceresearch/mimir-core/actions/workflows/ci.yml)
[![crates.io](https://img.shields.io/crates/v/norce-mimir-core.svg)](https://crates.io/crates/norce-mimir-core)
[![docs.rs](https://img.shields.io/docsrs/norce-mimir-core)](https://docs.rs/norce-mimir-core)
[![PyPI](https://img.shields.io/pypi/v/norce-mimir-core.svg)](https://pypi.org/project/norce-mimir-core)
[![Downloads](https://pepy.tech/badge/norce-mimir-core/month)](https://pepy.tech/project/norce-mimir-core)
[![License](https://img.shields.io/github/license/norceresearch/mimir-core.svg)](https://github.com/norceresearch/mimir-core/blob/main/LICENSE)

One definition of each record a data platform holds, and what reads and writes
it as an Iceberg table.

A types crate holds a platform's records as Rust structs. From each struct
come a Python class, a TypeScript binding, an Arrow schema, and the dbt source
or model contract of its Iceberg table. This repository is everything such
crates share, so that a new one is a dependency and some settings. The Python
package beside it takes those classes to and from their tables.

## What it is for

A platform that wants one source of truth for its types and keeps its data in
Iceberg. Beyond that it asks for little:

- **Orchestrator: none.** `@iceberg` wraps a plain Python function, which runs
  the same as an Argo Workflows step, as an Airflow task or from a shell.
  Nothing here schedules, retries or passes data between steps.
- **Catalog: any that pyiceberg loads.** A connection for Lakekeeper is
  included, and optional.
- **dbt: optional.** Sources and model contracts are written only for types
  marked for it.
- **TypeScript and Typesense: optional.** The bindings are generated to be used
  or not; Typesense schemas are a feature.
- **The Python package: optional too.** A types crate alone gives the classes,
  their Arrow schemas and the dbt files.

What belongs to one source or one cluster (a feed's quirks, addresses,
warehouse names, how a type is named as a table) stays in the project and is
passed in.

| Path | Package | What |
| --- | --- | --- |
| `core/` | `norce-mimir-core` | the runtime generated code calls into, the Python module builder, the stub and dbt generators. Re-exports the macros. The only crate to depend on |
| `macros/` | `mimirtypes-pm` | `#[mimir_type]`, `#[mimir_enum]`, `#[mimir_function]` |
| `fixture/` | `fixturetypes` | a complete types crate, as small as one gets. CI builds it, generates from it and imports it in Python |
| `python/` | `norce-mimir-core` (Python) | `@iceberg`: tables read into a function's arguments, and what it returns written back. A catalog connection for Lakekeeper |

`mimir-core` was taken on crates.io and on PyPI, so both are published as
`norce-mimir-core`. In code it is `mimir_core` either way.

## A new types crate

Four things, none of them copied code. `fixture/` is a working example.

`Cargo.toml`:

```toml
[package]
name = "footypes"
version = "0.1.0"
edition = "2024"

[lib]
crate-type = ["cdylib", "rlib"]

[features]
default = ["pyo3"]
pyo3 = ["norce-mimir-core/pyo3"]

[dependencies]
norce-mimir-core = "0.1"
```

`pyproject.toml`, so maturin builds the Python package. 1.9.4 is the first
maturin to tell pyo3 it is building an extension module, which older setups did
with an `extension-module` cargo feature:

```toml
[project]
name = "footypes"
version = "0.1.0"
requires-python = ">=3.10"

[build-system]
requires = ["maturin>=1.9.4"]
build-backend = "maturin"

[tool.maturin]
python-source = "src"
module-name = "footypes._native"
```

`src/lib.rs`:

```rust
mimir_core::setup!();

pub mod raw;
```

And the types, one module per table, e.g. `src/raw/fish.rs`:

```rust
use mimir_core::mimir_type;

/// A fish, as the source reports it.
#[mimir_type(dbt_source = "fish")]
pub struct Fish {
    /// Its id at the source.
    pub id: String,
    pub weight_grams: Option<i64>,
}
```

`cargo test` then writes the Python package and its stubs to `src/footypes/`,
the TypeScript bindings to `bindings/`, and the dbt files to the dbt project.
Commit what it writes. Those directories are the generators': anything else
under `src/footypes/` (apart from the compiled extension) or
`bindings/footypes/` is removed on the next run.

The crate name is the Python package name and the root of every path.
The crates generated code needs (pyo3, serde, arrow and so on) come through
`norce-mimir-core`; add only what the types name themselves, or take those from
`mimir_core::` as well (`mimir_core::chrono::DateTime`). Generated code names
the dependency as `::mimir_core`, so it cannot be renamed in `Cargo.toml`.

Field attributes pass through to serde, so a source's quirks are handled by
the crate's own functions (`#[serde(deserialize_with = "crate::...")]`), not
by anything here.

A types crate exports and generates for its own types alone. One may depend on
another and use its types as fields, but each is its own Python package: the
dependency's classes are not importable from the dependent's package, and its
stubs name them without an import.

## Tables and dbt

A type's namespace is its module path without the crate and without its own
module: `footypes::raw::fish` is in `raw`. That is the Iceberg schema of its
table.

| Marker | Table | dbt gets |
| --- | --- | --- |
| `dbt_source = "fish"` | `raw.fish`, written from Python | the source `source('raw', 'fish')` |
| `dbt_model = "raw.fish_weights"` | `raw.fish_weights`, built by dbt | the model `raw.fish_weights` and its contract: columns, types, `not_null` |
| `dbt_primary_key = "id"`, with `dbt_model` | | `unique` and `not_null` tests on that column |
| `fetched_from = "https://..."`, with `dbt_source` | | `meta.fetched_from` on the source table |

A model is named as dbt knows it; the part after the last dot is its table.
Doc comments become descriptions. `Type.iceberg_table()` in Python returns the
table of a marked type.

## Settings

Under `[package.metadata.mimir.dbt]` in the types crate's `Cargo.toml`. An
unknown key fails `cargo test`, and so does a type marked for dbt without
`project`.

| Key | Default | What |
| --- | --- | --- |
| `project` | none | the dbt project, relative to the crate. Required once a type is marked for dbt |
| `namespace_root` | none | leading part of every namespace that stays in the Iceberg schema but is left out of source names and file paths |
| `sources` | `models/{namespace}/_sources.yml` | file the sources are written to. Without `{namespace}` they all share one |
| `models` | `models/{namespace}/_models.yml` | file the model contracts are written to |

A crate that keeps its tables under `datalake` and its sources in one file:

```toml
[package.metadata.mimir.dbt]
project = "../../apps/dbt"
namespace_root = "datalake"
sources = "models/sources/_sources.yml"
```

so `footypes::datalake::raw::fish::catch` is the source `raw_fish` with schema
`datalake.raw.fish`. `sources` and `models` are paths under `models/`.

## Reading and writing the tables

The Python package `norce-mimir-core` (`python/`, imported as `mimir_core`) takes the
classes of a types crate to and from their Iceberg tables with pyiceberg. A
project binds the decorator once, to how it connects to its catalog:

```python
from pathlib import Path

from mimir_core import lakekeeper
from mimir_core.iceberg import Iceberg

def get_catalog():
    return lakekeeper.catalog("https://lakekeeper.example.org", "warehouse", dotenv=Path(".env"))

iceberg = Iceberg(catalog=get_catalog)
```

and its functions use that, whatever runs them:

```python
@iceberg(writes=Fish)
def load():
    yield Fish(id="1", weight_grams=None)

@iceberg(writes=FishWeights, reads=[Fish])
def weigh(fish):
    ...
```

What a function returns or yields (instances, dicts or a pandas DataFrame) replaces
the table in one transaction, with the table's schema evolved to the type's.
`identifier_fields` upserts instead, `Read(Fish, optional=True)` and
`Read(Fish, output=OutputFormat.ARROW_TABLE)` change how a table is read;
`Iceberg.__call__` documents the rest.

Three things are the project's to supply, all as plain functions:

| Argument | Default | What |
| --- | --- | --- |
| `Iceberg(catalog=...)` | none | returns a pyiceberg `Catalog`; called when a function has something to read or write |
| `Iceberg(table_id=...)` | the table the type's `dbt_source` or `dbt_model` names | the table of a type, for a project whose unmarked types are tables too |
| `@iceberg(after_write=...)` | none | called with the table id once a write has committed, e.g. to expire snapshots |

`lakekeeper.catalog` is one way to get a catalog, for a Lakekeeper warehouse:
on a cluster as a Microsoft Entra ID machine user, from
`LAKEKEEPER_MACHINE_CLIENT_ID`, `LAKEKEEPER_MACHINE_CLIENT_SECRET`,
`LAKEKEEPER_MACHINE_TENANT_ID` and `LAKEKEEPER_CLIENT_ID`; elsewhere with a
person's own `LAKEKEEPER_TOKEN` and S3 keys, asked for once and kept in the
`.env` file it is given. Any other function returning a `Catalog` does as
well.

Depend on the same version as the types crate does:

```toml
dependencies = ["norce-mimir-core>=0.1,<0.2"]
```

with `norce-mimir-core[local]` among the development dependencies, for the `.env`
file of a local run.

## Features

| Feature | What |
| --- | --- |
| `pyo3` | Python bindings, and with them the registry and the generators. A types crate forwards its own `pyo3` feature to it, since generated code is gated on `feature = "pyo3"` of the types crate; a Rust-only consumer builds that crate without it |
| `typesense` | derives `typesense::Typesense` on every `#[mimir_type]` and adds `Type.typesense_schema()`. The types crate must then depend on `typesense` and `serde` itself, as that derive cannot name them through `mimir_core`. It is a feature of the macro crate, so it is on for every types crate in one build |

## Working on it

```bash
cargo test --workspace --features norce-mimir-core/pyo3   # also regenerates fixture/
cd fixture && uv sync && uv run pytest
cd python && uv sync && uv run pytest               # builds fixture/ to test against
```

CI fails when the fixture's committed output is not what the generators
produce. The `typesense` feature is not exercised here.

To try a change against a types crate before pushing, point its dependency at
this checkout:

```toml
norce-mimir-core = { path = "../../../mimir-core/core" }
```

and likewise for the Python package, under `[tool.uv.sources]`:

```toml
norce-mimir-core = { path = "../../../mimir-core/python", editable = true }
```

## Releasing

Both crates and the Python package share one version. Set it in `Cargo.toml`
(`[workspace.package]`), in `core/Cargo.toml` (the exact `mimirtypes-pm`
requirement) and in `python/pyproject.toml`, then publish a GitHub release
tagged `v<version>`. CI checks the tag against the versions and uploads to
crates.io and PyPI by trusted publishing; nothing reaches a types crate until
it raises its requirement and regenerates.
