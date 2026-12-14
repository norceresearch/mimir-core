//! Runtime and code generation behind a MIMIR types crate.
//!
//! A types crate holds records as Rust structs marked [`mimir_type`]; from
//! them come Python classes, TypeScript bindings, Arrow schemas and dbt
//! sources and contracts. The crate itself is `setup!()`, its modules, and
//! `[package.metadata.mimir]` in its `Cargo.toml`: see the repository README.
use serde::{Deserialize, Serialize};

pub use mimirtypes_pm::{mimir_enum, mimir_function, mimir_type};

// Generated code names its dependencies through this crate, so a types crate
// depends on mimir-core alone.
pub use {arrow_schema, chrono, linkme, schemars, serde, serde_arrow, serde_json, ts_rs};
#[cfg(feature = "pyo3")]
pub use {pyo3, pyo3_arrow, pythonize, tokio};

// Public only for `setup!` and the code the macros generate
#[cfg(feature = "pyo3")]
#[doc(hidden)]
pub mod codegen;
#[cfg(feature = "pyo3")]
mod dbt_gen;
#[cfg(feature = "pyo3")]
#[doc(hidden)]
pub mod py_module;
#[cfg(feature = "pyo3")]
#[doc(hidden)]
pub mod pyutil;
#[cfg(feature = "pyo3")]
mod registry;
#[cfg(feature = "pyo3")]
mod stub_gen;

#[cfg(feature = "pyo3")]
#[doc(hidden)]
pub use registry::{MIMIR_ENUMS, MIMIR_FUNCTIONS, MIMIR_TYPES, MimirEnumEntry, MimirFunctionEntry, MimirTypeEntry};

/// Core trait for mimir types providing JSON serialization/deserialization.
///
/// This trait is automatically implemented for all `#[mimir_type]` structs.
pub trait TypeBehavior: Sized + Serialize + for<'de> Deserialize<'de> {
    fn from_json(json: String) -> anyhow::Result<Self> {
        let jd = &mut serde_json::Deserializer::from_str(&json);
        let slf = serde_path_to_error::deserialize(jd)?;
        Ok(slf)
    }
    fn to_json(&self) -> anyhow::Result<String> {
        let json = serde_json::to_string(self)?;
        Ok(json)
    }
}

/// Maps a mimir type to its Arrow `DataType`.
///
/// Implemented automatically by `#[mimir_type]` (returns `Struct` of fields).
/// The struct macro uses this trait to resolve nested type references when
/// generating Arrow schemas, so a struct containing a nested mimir-typed
/// field gets the right Arrow `DataType` without the macro needing to know
/// whether the nested type is itself a struct or some future variant.
pub trait MimirArrowType {
    fn arrow_data_type() -> arrow_schema::DataType;
}

/// If `dt` is a `Struct`, return a `Struct` with all immediate fields marked
/// nullable, otherwise return `dt` unchanged. Used by generated code when a
/// nested mimir type appears inside `Option<...>`: in Arrow, a nullable struct
/// requires its inner fields to be nullable since `serde_arrow` writes nulls
/// for every inner field when the outer `Option` is `None`. Non-struct types
/// (like primitives) pass through unchanged; nullability is recorded on the
/// containing field, not the data type.
#[doc(hidden)]
pub fn _struct_fields_nullable(dt: arrow_schema::DataType) -> arrow_schema::DataType {
    match dt {
        arrow_schema::DataType::Struct(fields) => arrow_schema::DataType::Struct(arrow_schema::Fields::from(
            fields
                .iter()
                .map(|f| arrow_schema::Field::new(f.name(), f.data_type().clone(), true))
                .collect::<Vec<_>>(),
        )),
        other => other,
    }
}

/// What a types crate needs besides its types; call once, at the crate root.
///
/// Defines the native Python module `<crate>._native`, and a test that makes
/// `cargo test` regenerate the Python stubs and dbt files and drop TypeScript
/// bindings of types that no longer exist.
#[macro_export]
macro_rules! setup {
    () => {
        #[cfg(feature = "pyo3")]
        #[doc(hidden)]
        #[$crate::pyo3::pymodule(crate = "::mimir_core::pyo3")]
        pub fn _native(m: &$crate::pyo3::Bound<'_, $crate::pyo3::types::PyModule>) -> $crate::pyo3::PyResult<()> {
            $crate::py_module::register(m, env!("CARGO_CRATE_NAME"))
        }

        #[cfg(all(test, feature = "pyo3"))]
        mod __mimir_codegen {
            #[test]
            fn generate() {
                $crate::codegen::generate(env!("CARGO_MANIFEST_DIR"), env!("CARGO_CRATE_NAME")).unwrap();
            }
        }
    };
}
