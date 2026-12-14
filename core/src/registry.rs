//! Registration infrastructure for mimir types and functions.
//!
//! This module provides the auto-registration mechanism using linkme's distributed slice.
//! Each `#[mimir_type]` struct and `#[mimir_function]` function automatically registers
//! itself at link time, enabling zero-configuration module building and stub generation.

use pyo3::prelude::*;

/// Registration entry for mimir types - used for automatic PyO3 module building.
/// Each `#[mimir_type]` struct automatically registers itself via linkme.
pub struct MimirTypeEntry {
    /// Rust module path, e.g. "mimirtypes::datalake::raw::cristin::publication"
    pub rust_module_path: &'static str,
    /// Type name, e.g. "Publication"
    pub type_name: &'static str,
    /// Stub field info for .pyi generation, format: "field:type;field2:type2"
    pub stub_fields: &'static str,
    /// Fully-qualified Rust type path of each field, in declaration order, e.g.
    /// "alloc::vec::Vec<mimirtypes::datalake::raw::nva::person::Person>"
    pub field_type_paths: fn() -> Vec<&'static str>,
    /// Stub method signatures for .pyi generation (newline-separated method stubs)
    pub stub_methods: &'static str,
    /// dbt model name if this type maps to a dbt model, e.g. Some("profiles")
    pub dbt_model: Option<&'static str>,
    /// Primary key field name for dbt tests, e.g. Some("id")
    pub dbt_primary_key: Option<&'static str>,
    /// dbt source table name if this type maps to a raw source, e.g. Some("profiles")
    pub dbt_source: Option<&'static str>,
    /// Upstream URL a raw type is read from, e.g. `Some("https://api.example.org/projects/{projectId}")`,
    /// emitted as dbt source `meta` so consumers can check a caller may read the origin
    pub fetched_from: Option<&'static str>,
    /// Function to get the Arrow schema for this type
    pub get_schema: fn() -> arrow_schema::Schema,
    /// Function to register the class with a PyModule
    pub register: fn(&Bound<'_, PyModule>) -> PyResult<()>,
}

/// Distributed slice collecting all mimir type registrations at link time.
/// See linkme crate for more detailed use: <https://crates.io/crates/linkme>
#[linkme::distributed_slice]
pub static MIMIR_TYPES: [MimirTypeEntry];

/// Registration entry for mimir functions - used for automatic PyO3 module building.
/// Each `#[mimir_function]` function automatically registers itself via linkme.
pub struct MimirFunctionEntry {
    /// Rust module path, e.g. "mimirtypes::datalake::raw::ted"
    pub rust_module_path: &'static str,
    /// Function name, e.g. "search_ted"
    pub function_name: &'static str,
    /// Stub signature for .pyi generation, e.g. "def search_ted(query: str) -> list\[Tender\]: ..."
    pub stub_signature: &'static str,
    /// Function to register the function with a PyModule
    pub register: fn(&Bound<'_, PyModule>) -> PyResult<()>,
}

/// Distributed slice collecting all mimir function registrations at link time.
/// See linkme crate for more detailed use: <https://crates.io/crates/linkme>
#[linkme::distributed_slice]
pub static MIMIR_FUNCTIONS: [MimirFunctionEntry];

/// Registration entry for mimir enums - used for automatic PyO3 module building
/// and stub generation. Each `#[mimir_enum]` enum auto-registers w/ linkme.
///
/// NOTE: enum-instance detection in `pyutil::to_serde_compatible` does NOT use
///       this registry; the macro emits a class-level `__mimir_enum__` marker
///       attribute so the check stays quck, regardless of how many enums are registered.
pub struct MimirEnumEntry {
    /// Rust module path, e.g. "mimirtypes::datalake::raw::nva::person"
    pub rust_module_path: &'static str,
    /// Enum name, e.g. "PersonStatus"
    pub type_name: &'static str,
    /// Variant names in declaration order
    pub variants: &'static [&'static str],
    /// Doc comment from `///` attributes on the enum, used as a class docstring
    /// in generated stubs.
    pub description: Option<&'static str>,
    /// Function to register the enum class with a PyModule
    pub register: fn(&Bound<'_, PyModule>) -> PyResult<()>,
}

/// Distributed slice collecting all mimir enum registrations at link time.
#[linkme::distributed_slice]
pub static MIMIR_ENUMS: [MimirEnumEntry];

/// Whether `module_path` is in the crate `root`. The slices hold every types
/// crate linked into the binary, and one that is a dependency has its own
/// Python package and generated files: its entries are not `root`'s to
/// register or write.
fn in_crate(module_path: &str, root: &str) -> bool {
    module_path
        .strip_prefix(root)
        .is_some_and(|rest| rest.is_empty() || rest.starts_with("::"))
}

pub fn types(root: &str) -> impl Iterator<Item = &'static MimirTypeEntry> {
    MIMIR_TYPES
        .iter()
        .filter(move |entry| in_crate(entry.rust_module_path, root))
}

pub fn enums(root: &str) -> impl Iterator<Item = &'static MimirEnumEntry> {
    MIMIR_ENUMS
        .iter()
        .filter(move |entry| in_crate(entry.rust_module_path, root))
}

pub fn functions(root: &str) -> impl Iterator<Item = &'static MimirFunctionEntry> {
    MIMIR_FUNCTIONS
        .iter()
        .filter(move |entry| in_crate(entry.rust_module_path, root))
}

#[cfg(test)]
mod tests {
    #[test]
    fn a_crate_owns_its_own_paths_only() {
        assert!(super::in_crate("footypes::raw::fish", "footypes"));
        assert!(super::in_crate("footypes", "footypes"));
        assert!(!super::in_crate("footypes_extra::raw::fish", "footypes"));
        assert!(!super::in_crate("other::footypes::fish", "footypes"));
    }
}
