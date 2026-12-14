//! Stub file generator for a types crate.
//!
//! Generates Python stub files (.pyi) from the registered mimir types and functions.

use crate::registry::{self, MimirEnumEntry, MimirFunctionEntry, MimirTypeEntry};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};

/// Represents a Python module with its classes, enums, and functions.
#[derive(Default)]
struct ModuleInfo {
    classes: Vec<ClassInfo>,
    enums: Vec<EnumInfo>,
    functions: Vec<FunctionInfo>,
}

/// Represents a Python class with its fields and methods.
struct ClassInfo {
    name: String,
    fields: Vec<(String, String)>,
    /// Method stubs (from proc-macro's STUB_METHODS)
    stub_methods: String,
}

/// Represents a Python enum class.
struct EnumInfo {
    name: String,
    variants: Vec<String>,
    /// Optional class docstring sourced from the Rust enum's doc comment.
    description: Option<String>,
}

/// Represents a Python function.
struct FunctionInfo {
    /// Full stub signature, e.g. "def search_ted(query: str) -> list\[Tender\]: ..."
    stub_signature: String,
}

/// Generate Python stub files in the specified output directory.
///
/// This function iterates over all registered MIMIR_TYPES and MIMIR_FUNCTIONS
/// and generates corresponding .pyi stub files with proper type hints. `root`
/// is the types crate, which is also the name of its Python package.
pub fn generate_stubs(output_dir: &Path, root: &str) -> anyhow::Result<()> {
    let mut modules: BTreeMap<String, ModuleInfo> = BTreeMap::new();

    // Collect all type entries
    for entry in registry::types(root) {
        let py_module = entry.rust_module_path.replace("::", ".");
        let class_info = parse_type_entry(entry);
        modules.entry(py_module).or_default().classes.push(class_info);
    }

    // Collect all enum entries
    for entry in registry::enums(root) {
        let py_module = entry.rust_module_path.replace("::", ".");
        let enum_info = parse_enum_entry(entry);
        modules.entry(py_module).or_default().enums.push(enum_info);
    }

    // Collect all function entries
    for entry in registry::functions(root) {
        let py_module = entry.rust_module_path.replace("::", ".");
        let func_info = parse_function_entry(entry);
        modules.entry(py_module).or_default().functions.push(func_info);
    }

    let packages: BTreeSet<String> = modules
        .keys()
        .filter(|path| {
            let prefix = format!("{path}.");
            modules.keys().any(|other| other.starts_with(&prefix))
        })
        .cloned()
        .collect();

    let mut field_type_modules: BTreeMap<String, BTreeMap<String, String>> = BTreeMap::new();
    for entry in registry::types(root) {
        let py_module = entry.rust_module_path.replace("::", ".");
        let declared = field_type_modules.entry(py_module).or_default();
        for path in (entry.field_type_paths)() {
            for (type_name, type_module) in mimir_types_in(path, root) {
                declared.entry(type_name).or_insert(type_module);
            }
        }
    }

    let mut type_locations: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    for (type_name, rust_module_path) in registry::types(root)
        .map(|entry| (entry.type_name, entry.rust_module_path))
        .chain(registry::enums(root).map(|entry| (entry.type_name, entry.rust_module_path)))
    {
        type_locations
            .entry(type_name.to_string())
            .or_default()
            .insert(rust_module_path.replace("::", "."));
    }

    // Clear previously generated files only. This directory is also where an
    // editable maturin install puts `_native.cpython-*.so`, and wiping the whole
    // tree leaves every python venv pointing at a package it cannot import.
    if output_dir.exists() {
        for entry in fs::read_dir(output_dir)? {
            let path = entry?.path();
            if path.is_dir() {
                fs::remove_dir_all(&path)?;
            } else if path.extension().is_some_and(|ext| ext == "py" || ext == "pyi") {
                fs::remove_file(&path)?;
            }
        }
    }
    fs::create_dir_all(output_dir)?;

    for (module_path, module_info) in &modules {
        generate_module_stub(
            output_dir,
            root,
            module_path,
            module_info,
            packages.contains(module_path),
            field_type_modules.get(module_path).unwrap_or(&BTreeMap::new()),
            &type_locations,
        )?;
    }
    generate_init_files(output_dir, root, &modules, &packages)?;
    fs::write(output_dir.join("_fieldref.pyi"), FIELDREF_STUB)?;
    fs::write(output_dir.join("py.typed"), "")?;

    Ok(())
}

/// Stub-only module defining the descriptor used to type struct fields.
///
/// `pyclass(get_all)` exposes each field as a CPython getset descriptor, so
/// class-level access (`Foo.bar`) yields the descriptor, which carries
/// `__name__`, while instance access (`foo.bar`) yields the field value. The
/// overloaded `__get__` models both so linters accept `Foo.bar.__name__`.
/// NOTE: This will miss any methods set using pyo3 `#[getter]`
const FIELDREF_STUB: &str = r#"from __future__ import annotations
from typing import Any, Generic, TypeVar, overload

_T = TypeVar("_T")

class FieldRef(Generic[_T]):
    __name__: str
    @overload
    def __get__(self, instance: None, owner: type[Any] | None = ...) -> FieldRef[_T]: ...
    @overload
    def __get__(self, instance: object, owner: type[Any] | None = ...) -> _T: ...
"#;

/// Parse a MimirTypeEntry into ClassInfo.
fn parse_type_entry(entry: &MimirTypeEntry) -> ClassInfo {
    let fields: Vec<(String, String)> = entry
        .stub_fields
        .split(';')
        .filter(|s| !s.is_empty())
        .filter_map(|field_def| {
            let parts: Vec<&str> = field_def.splitn(2, ':').collect();
            if parts.len() == 2 {
                Some((parts[0].to_string(), parts[1].to_string()))
            } else {
                None
            }
        })
        .collect();

    ClassInfo {
        name: entry.type_name.to_string(),
        fields,
        stub_methods: entry.stub_methods.to_string(),
    }
}

/// Parse a MimirFunctionEntry into FunctionInfo.
fn parse_function_entry(entry: &MimirFunctionEntry) -> FunctionInfo {
    FunctionInfo {
        stub_signature: entry.stub_signature.to_string(),
    }
}

/// Parse a MimirEnumEntry into EnumInfo.
fn parse_enum_entry(entry: &MimirEnumEntry) -> EnumInfo {
    EnumInfo {
        name: entry.type_name.to_string(),
        variants: entry.variants.iter().map(|s| s.to_string()).collect(),
        description: entry.description.map(|s| s.to_string()),
    }
}

/// Generate a stub file for a single module.
fn generate_module_stub(
    output_dir: &Path,
    root: &str,
    module_path: &str,
    module_info: &ModuleInfo,
    is_package: bool,
    field_type_modules: &BTreeMap<String, String>,
    type_locations: &BTreeMap<String, BTreeSet<String>>,
) -> anyhow::Result<()> {
    // module path to file path
    // "mimirtypes.datalake.raw.cristin.publication" -> "datalake/raw/cristin/publication.pyi"
    let relative_path = relative_to_root(module_path, root).replace('.', "/");

    let file_path = if is_package {
        output_dir.join(&relative_path).join("__init__.pyi")
    } else {
        output_dir.join(format!("{}.pyi", relative_path))
    };

    // parent directories
    if let Some(parent) = file_path.parent() {
        fs::create_dir_all(parent)?;
    }

    let imports = collect_imports(module_info);
    let custom_types = collect_custom_type_imports(module_info);
    let mut content = String::new();

    // imports
    content.push_str("from __future__ import annotations\n");
    // `Any` only appears in struct method stubs (to_dict, typesense_schema...);
    // pure-enum modules don't need it.
    if !module_info.classes.is_empty() {
        content.push_str("from typing import Any\n");
        content.push_str(&format!("from {root}._fieldref import FieldRef\n"));
    }
    if !module_info.enums.is_empty() {
        content.push_str("from typing import ClassVar\n");
    }
    if imports.contains("datetime") {
        content.push_str("from datetime import datetime\n");
    }
    if imports.contains("date") {
        content.push_str("from datetime import date\n");
    }

    // Import custom types from the module that declares them
    for type_name in &custom_types {
        let type_module = field_type_modules.get(type_name).or_else(|| {
            type_locations
                .get(type_name)
                .and_then(|candidates| nearest_module(candidates, module_path))
        });

        match type_module {
            Some(type_module) if type_module != module_path => {
                content.push_str(&format!("from {} import {}\n", type_module, type_name));
            }
            _ => {}
        }
    }

    content.push('\n');

    // enum definitions (rendered before structs so structs can reference them)
    for enum_info in &module_info.enums {
        content.push_str(&generate_enum_stub(enum_info));
        content.push('\n');
    }

    // class definitions
    for class_info in &module_info.classes {
        content.push_str(&generate_class_stub(class_info));
        content.push('\n');
    }

    // function definitions
    for func_info in &module_info.functions {
        content.push_str(&func_info.stub_signature);
        content.push('\n');
    }

    let mut file = fs::File::create(&file_path)?;
    file.write_all(content.as_bytes())?;

    Ok(())
}

/// Collect import requirements from module classes and functions
fn collect_imports(module_info: &ModuleInfo) -> BTreeSet<String> {
    let mut imports = BTreeSet::new();

    // Check class fields
    for class_info in &module_info.classes {
        for (_, type_hint) in &class_info.fields {
            check_type_for_imports(type_hint, &mut imports);
        }
    }

    // Check function signatures
    for func_info in &module_info.functions {
        check_type_for_imports(&func_info.stub_signature, &mut imports);
    }

    imports
}

/// Collect custom types referenced in function signatures that need imports
/// Split every `<root>::` path out of a `std::any::type_name` string into
/// (type name, python module), ignoring wrappers such as `Vec` and `Option`.
fn mimir_types_in(type_path: &str, root: &str) -> Vec<(String, String)> {
    let prefix = format!("{root}::");
    type_path
        .split(|c: char| !c.is_alphanumeric() && c != '_' && c != ':')
        .filter_map(|token| {
            let rust_path = token.strip_prefix(&prefix)?;
            let (module, type_name) = rust_path.rsplit_once("::")?;
            Some((type_name.to_string(), format!("{root}.{}", module.replace("::", "."))))
        })
        .collect()
}

/// Pick the module declaring `type_name` that is nearest to `module_path`.
///
/// Type names are not unique across the tree (`Project` is declared in seven
/// modules), so the candidate sharing the longest module prefix with the
/// importing module wins.
fn nearest_module<'a>(candidates: &'a BTreeSet<String>, module_path: &str) -> Option<&'a String> {
    candidates.iter().max_by_key(|candidate| {
        candidate
            .split('.')
            .zip(module_path.split('.'))
            .take_while(|(a, b)| a == b)
            .count()
    })
}

fn collect_custom_type_imports(module_info: &ModuleInfo) -> BTreeSet<String> {
    let mut custom_types = BTreeSet::new();

    // Classes and enums defined in this module don't need imports
    let local_classes: BTreeSet<_> = module_info
        .classes
        .iter()
        .map(|c| c.name.clone())
        .chain(module_info.enums.iter().map(|e| e.name.clone()))
        .collect();

    // Check function signatures for custom types
    for func_info in &module_info.functions {
        for type_name in extract_custom_types(&func_info.stub_signature) {
            if !local_classes.contains(&type_name) {
                custom_types.insert(type_name);
            }
        }
    }

    // Check class fields for custom types
    for class_info in &module_info.classes {
        for (_, type_hint) in &class_info.fields {
            for type_name in extract_custom_types(type_hint) {
                if !local_classes.contains(&type_name) {
                    custom_types.insert(type_name);
                }
            }
        }
    }

    custom_types
}

/// Check a type hint string for datetime imports
fn check_type_for_imports(type_hint: &str, imports: &mut BTreeSet<String>) {
    if type_hint.contains("datetime") {
        imports.insert("datetime".to_string());
    }
    if type_hint.contains("date") && !type_hint.contains("datetime") {
        imports.insert("date".to_string());
    }
}

/// Extract custom type names from a type hint string.
/// These are capitalized words that aren't builtin Python types.
fn extract_custom_types(type_hint: &str) -> Vec<String> {
    let builtins = [
        "str", "int", "float", "bool", "None", "Any", "list", "dict", "tuple", "set", "Self", "datetime", "date",
        "Callable", "Optional", "Union",
    ];

    let mut types = Vec::new();

    // Find words that look like type names (start with uppercase)
    for word in type_hint.split(|c: char| !c.is_alphanumeric() && c != '_') {
        let word = word.trim();
        if !word.is_empty()
            && word.chars().next().map(|c| c.is_uppercase()).unwrap_or(false)
            && !builtins.contains(&word)
        {
            types.push(word.to_string());
        }
    }

    types.sort();
    types.dedup();
    types
}

/// Generate stub content for a single enum class.
///
/// Mirrors the surface exposed by `#[mimir_enum]`: class-level `ClassVar`
/// constants for each variant, the `name`/`value` getters, equality/hash/int
/// dunders (from `eq_int` + `hash`), and the JSON helpers.
fn generate_enum_stub(enum_info: &EnumInfo) -> String {
    let mut content = String::new();
    let n = &enum_info.name;

    content.push_str(&format!("class {}:\n", n));
    if let Some(desc) = &enum_info.description {
        content.push_str(&format!("    \"\"\"{}\"\"\"\n", desc.replace('"', "\\\"")));
    }
    for variant in &enum_info.variants {
        content.push_str(&format!("    {}: ClassVar[{}]\n", variant, n));
    }
    content.push_str("    @property\n");
    content.push_str("    def name(self) -> str: ...\n");
    content.push_str("    def __str__(self) -> str: ...\n");
    content.push_str("    def __repr__(self) -> str: ...\n");
    content.push_str("    def __int__(self) -> int: ...\n");
    content.push_str("    def __eq__(self, other: object) -> bool: ...\n");
    content.push_str("    def __hash__(self) -> int: ...\n");
    content.push_str("    @classmethod\n");
    content.push_str(&format!("    def values(cls) -> list[{}]: ...\n", n));
    content.push_str("    @classmethod\n");
    content.push_str(&format!("    def from_str(cls, s: str) -> {}: ...\n", n));
    content.push_str("    def to_json(self) -> str: ...\n");
    content.push_str("    @classmethod\n");
    content.push_str(&format!("    def from_json(cls, json: str) -> {}: ...\n", n));

    content
}

/// Generate stub content for a single class.
/// Reserved words that cannot appear as an identifier in Python source.
/// Soft keywords (`match`, `case`, `type`, `_`) are valid identifiers and stay.
fn is_python_keyword(name: &str) -> bool {
    const KEYWORDS: [&str; 35] = [
        "False", "None", "True", "and", "as", "assert", "async", "await", "break", "class", "continue", "def", "del",
        "elif", "else", "except", "finally", "for", "from", "global", "if", "import", "in", "is", "lambda", "nonlocal",
        "not", "or", "pass", "raise", "return", "try", "while", "with", "yield",
    ];

    KEYWORDS.contains(&name)
}

fn generate_class_stub(class_info: &ClassInfo) -> String {
    let mut content = String::new();

    content.push_str(&format!("class {}:\n", class_info.name));

    // A field named after a Python keyword (`Time.from`) is legal in Rust and
    // reachable at runtime through getattr, but no Python source can spell it -
    // not as a parameter, not as an annotated attribute. Such a class gets an
    // untyped __init__ and drops those attributes, since the alternative is a
    // stub file that does not parse at all.
    let has_keyword_field = class_info.fields.iter().any(|(name, _)| is_python_keyword(name));

    if class_info.fields.is_empty() {
        content.push_str("    def __init__(self) -> None: ...\n");
    } else if has_keyword_field {
        content.push_str("    def __init__(self, *args: Any, **kwargs: Any) -> None: ...\n");
    } else {
        content.push_str("    def __init__(\n");
        content.push_str("        self,\n");
        for (name, type_hint) in &class_info.fields {
            content.push_str(&format!("        {}: {},\n", name, type_hint));
        }
        content.push_str("    ) -> None: ...\n");
    }

    // field properties, for pyo3 pyclass(get_all)
    for (name, type_hint) in &class_info.fields {
        if is_python_keyword(name) {
            continue;
        }
        content.push_str(&format!("    {}: FieldRef[{}]\n", name, type_hint));
    }

    // common methods added from proc-macro
    content.push_str(&class_info.stub_methods);
    content.push('\n');

    content
}

/// Generate __init__.py and __init__.pyi files for intermediate modules, but not
/// for the leaf modules.
/// The .py files are needed for Python to recognize directories as packages.
/// The .pyi files provide type hints to type checkers.
fn generate_init_files(
    output_dir: &Path,
    root: &str,
    modules: &BTreeMap<String, ModuleInfo>,
    packages: &BTreeSet<String>,
) -> anyhow::Result<()> {
    // collect all parent directory paths that need __init__ files
    let mut dirs: BTreeSet<PathBuf> = BTreeSet::new();
    dirs.insert(output_dir.to_path_buf());

    let package_dirs: BTreeSet<PathBuf> = packages
        .iter()
        .map(|path| output_dir.join(relative_to_root(path, root).replace('.', "/")))
        .collect();

    for module_path in modules.keys() {
        let relative_path = relative_to_root(module_path, root).replace('.', "/");

        let parts: Vec<&str> = relative_path.split('/').collect();
        for i in 0..parts.len().saturating_sub(1) {
            let dir_path: PathBuf = output_dir.join(parts[..=i].join("/"));
            dirs.insert(dir_path);
        }
    }

    // __init__.py and __init__.pyi for each directory
    for dir in &dirs {
        fs::create_dir_all(dir)?;

        let init_py_path = dir.join("__init__.py");
        let init_pyi_path = dir.join("__init__.pyi");

        if dir == output_dir {
            // root __init__.py - import the native module to trigger submodule registration
            // the native module registers all submodules under the root package in sys.modules
            fs::write(
                &init_py_path,
                format!(
                    "# Import native module to trigger registration of all submodules in sys.modules\n\
                     from {root} import _native as _native  # noqa: F401\n"
                ),
            )?;
            fs::write(
                &init_pyi_path,
                "from __future__ import annotations\n\n# Re-exports happen in submodules\n",
            )?;
        } else {
            // intermediate __init__.py and __init__.pyi - just mark as package
            fs::write(&init_py_path, "# Package marker\n")?;
            if !package_dirs.contains(dir) {
                fs::write(&init_pyi_path, "from __future__ import annotations\n")?;
            }
        }
    }

    Ok(())
}

/// "mimirtypes.datalake.raw.cristin" -> "datalake.raw.cristin"
fn relative_to_root<'a>(module_path: &'a str, root: &str) -> &'a str {
    module_path
        .strip_prefix(root)
        .and_then(|rest| rest.strip_prefix('.'))
        .unwrap_or(module_path)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn regenerating_clears_stale_stubs_and_keeps_the_extension() {
        let package = std::env::temp_dir().join(format!("mimir-core-stubs-{}", std::process::id()));
        fs::create_dir_all(package.join("old")).unwrap();
        fs::write(package.join("old/gone.pyi"), "").unwrap();
        fs::write(package.join("gone.pyi"), "").unwrap();
        fs::write(package.join("_native.cpython-313-x86_64-linux-gnu.so"), "").unwrap();

        generate_stubs(&package, "nothing_registered").unwrap();

        assert!(!package.join("old").exists());
        assert!(!package.join("gone.pyi").exists());
        assert!(package.join("_native.cpython-313-x86_64-linux-gnu.so").exists());
        fs::remove_dir_all(package).unwrap();
    }
}
