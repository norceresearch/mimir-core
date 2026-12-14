# mimir-core

What a MIMIR types crate is made of, apart from its types.

A types crate holds a platform's records as Rust structs. From each struct
come a Python class, a TypeScript binding, an Arrow schema, and the dbt source
or model contract of its Iceberg table. This repository is everything such
crates share, so that a new one is a dependency and some settings.

| Path | Crate | What |
| --- | --- | --- |
| `core/` | `mimir-core` | the runtime generated code calls into, the Python module builder, the stub and dbt generators. Re-exports the macros. The only crate to depend on |
| `macros/` | `mimirtypes-pm` | `#[mimir_type]`, `#[mimir_enum]`, `#[mimir_function]` |
| `fixture/` | `fixturetypes` | a complete types crate, as small as one gets. CI builds it, generates from it and imports it in Python |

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
pyo3 = ["mimir-core/pyo3"]

[dependencies]
mimir-core = { git = "https://github.com/norceresearch/mimir-core", rev = "<commit>" }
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
`mimir-core`; add only what the types name themselves, or take those from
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
| `dbt_source = "fish"` | `raw.fish`, written by workflows | the source `source('raw', 'fish')` |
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

## Features

| Feature | What |
| --- | --- |
| `pyo3` | Python bindings, and with them the registry and the generators. A types crate forwards its own `pyo3` feature to it, since generated code is gated on `feature = "pyo3"` of the types crate; a Rust-only consumer builds that crate without it |
| `typesense` | derives `typesense::Typesense` on every `#[mimir_type]` and adds `Type.typesense_schema()`. The types crate must then depend on `typesense` and `serde` itself, as that derive cannot name them through `mimir-core`. It is a feature of the macro crate, so it is on for every types crate in one build |

## Working on it

```bash
cargo test --workspace --features mimir-core/pyo3   # also regenerates fixture/
cd fixture && uv sync && uv run pytest
```

CI fails when the fixture's committed output is not what the generators
produce. The `typesense` feature is not exercised here.

To try a change against a types crate before pushing, point its dependency at
this checkout:

```toml
mimir-core = { path = "../../../mimir-core/core" }
```

Types crates pin a commit, so nothing reaches them until they bump `rev` and
regenerate.
