//! PyO3 module building for a types crate.
//!
//! This module handles the runtime creation of Python submodules based on
//! the registered mimir types and functions. It creates the full module hierarchy
//! (e.g., mimirtypes.datalake.raw.cristin) and registers each class and function
//! in its appropriate module.

use pyo3::prelude::*;
use std::collections::HashMap;

use crate::registry;

/// Helper to add submodules and update sys.modules to work as a subpackage.
/// xref: <https://github.com/PyO3/pyo3/issues/759>
fn add_submodule<'py>(
    py: Python<'py>,
    name: &str,
    parent: &Bound<'py, PyModule>,
    path: &str,
) -> PyResult<Bound<'py, PyModule>> {
    let submodule = PyModule::new(py, name)?;
    parent.add_submodule(&submodule)?;
    py.import("sys")?.getattr("modules")?.set_item(path, &submodule)?;
    Ok(submodule)
}

/// Ensures all modules in a dotted path exist, creating them if needed.
/// For path "mimirtypes.datalake.raw.cristin", ensures all subpackages exist:
///   - mimirtypes.datalake
///   - mimirtypes.datalake.raw
///   - mimirtypes.datalake.raw.cristin
fn ensure_module_hierarchy<'py>(
    py: Python<'py>,
    modules: &mut HashMap<String, Bound<'py, PyModule>>,
    full_path: &str,
) -> PyResult<()> {
    let parts: Vec<&str> = full_path.split('.').collect();

    // index 1 since the root package is index 0, and already exists
    for i in 1..parts.len() {
        let current_path = parts[..=i].join(".");
        if modules.contains_key(&current_path) {
            continue;
        }

        let parent_path = parts[..i].join(".");
        let name = parts[i];

        let parent = modules.get(&parent_path).expect("parent module should exist").clone();

        let submodule = add_submodule(py, name, &parent, &current_path)?;
        modules.insert(current_path, submodule);
    }

    Ok(())
}

/// Point a class's `__module__` at where it is registered, for Python code
/// that reads a type's path from it; pyo3 defaults it to "builtins".
fn set_module(module: &Bound<'_, PyModule>, name: &str, py_path: &str) -> PyResult<()> {
    module.getattr(name)?.setattr("__module__", py_path)
}

/// Body of a types crate's native module, which `setup!` defines as `<root>._native`.
///
/// 1. Gets the parent `<root>` package from sys.modules
/// 2. Creates all submodule hierarchies based on registered types and functions
/// 3. Registers each mimir type, enum and function in its module
pub fn register(native: &Bound<'_, PyModule>, root: &str) -> PyResult<()> {
    let py = native.py();
    // already loaded, since _native is imported from the package's __init__.py
    let sys_modules = py.import("sys")?.getattr("modules")?;
    let root_pkg: Bound<'_, PyModule> = sys_modules.call_method1("__getitem__", (root,))?.cast_into()?;

    let mut modules: HashMap<String, Bound<'_, PyModule>> = HashMap::new();
    modules.insert(root.to_string(), root_pkg);

    // Collect all module paths from types, enums, and functions
    let mut all_paths: Vec<&str> = Vec::new();
    for entry in registry::types(root) {
        all_paths.push(entry.rust_module_path);
    }
    for entry in registry::enums(root) {
        all_paths.push(entry.rust_module_path);
    }
    for entry in registry::functions(root) {
        all_paths.push(entry.rust_module_path);
    }
    all_paths.sort();
    all_paths.dedup();

    // Ensure all module hierarchies exist
    for path in &all_paths {
        let py_path = path.replace("::", ".");
        ensure_module_hierarchy(py, &mut modules, &py_path)?;
    }

    // Register all type classes
    let mut type_entries: Vec<_> = registry::types(root).collect();
    type_entries.sort_by_key(|e| e.rust_module_path);

    for entry in type_entries {
        let py_path = entry.rust_module_path.replace("::", ".");
        let module = modules
            .get(&py_path)
            .expect("module should exist after ensuring hierarchy");
        (entry.register)(module)?;
        set_module(module, entry.type_name, &py_path)?;
    }

    // Register all enum classes
    let mut enum_entries: Vec<_> = registry::enums(root).collect();
    enum_entries.sort_by_key(|e| e.rust_module_path);

    for entry in enum_entries {
        let py_path = entry.rust_module_path.replace("::", ".");
        let module = modules
            .get(&py_path)
            .expect("module should exist after ensuring hierarchy");
        (entry.register)(module)?;
        set_module(module, entry.type_name, &py_path)?;
    }

    // Register all functions
    let mut func_entries: Vec<_> = registry::functions(root).collect();
    func_entries.sort_by_key(|e| e.rust_module_path);

    for entry in func_entries {
        let py_path = entry.rust_module_path.replace("::", ".");
        let module = modules
            .get(&py_path)
            .expect("module should exist after ensuring hierarchy");
        (entry.register)(module)?;
    }

    Ok(())
}
