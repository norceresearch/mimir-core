//! Python utility functions used by generated mimir types.

use pyo3::prelude::*;
use serde::Deserialize;

/// Rewrite a Python value into a form that `pythonize::depythonize` can drive
/// serde over. Specifically:
/// - `datetime` becomes its ISO-8601 string (naive datetimes assume UTC).
/// - `date` becomes its ISO-8601 string.
/// - `#[mimir_enum]` instances become their variant-name string (detected via
///   the class-level `__mimir_enum__` marker attribute).
/// - `dict` and `list` are recursed into.
/// - Anything exposing `to_dict()` is converted via that method (covers nested
///   mimir type instances) and recursed.
/// - Other values pass through unchanged.
pub fn to_serde_compatible<'py>(py: Python<'py>, obj: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let datetime_mod = py.import("datetime")?;
    let datetime_cls = datetime_mod.getattr("datetime")?;
    let date_cls = datetime_mod.getattr("date")?;

    // Check if it's a datetime object (must come before date check since datetime is a subclass of date)
    if obj.is_instance(&datetime_cls)? {
        // If naive (no tzinfo), assume UTC by appending +00:00
        let has_tz = !obj.getattr("tzinfo")?.is_none();
        if has_tz {
            return obj.call_method0("isoformat");
        } else {
            let iso: String = obj.call_method0("isoformat")?.extract()?;
            return Ok(pyo3::types::PyString::new(py, &format!("{}+00:00", iso)).into_any());
        }
    }

    // Check if it's a date object (e.g. datetime.date -> "2024-01-15")
    if obj.is_instance(&date_cls)? {
        return obj.call_method0("isoformat");
    }

    // Check if it's a `#[mimir_enum]` instance via the class-level marker
    // attribute the macro emits. Cheaper than scanning MIMIR_ENUMS for each
    // value. Explicitly opt in by exposing `__mimir_enum__`).
    // Serialize through serde (`to_json`) rather than taking `name`: a
    // `#[serde(rename = "...")]` variant deserializes only from its renamed
    // value, while `name` is the identifier, so using `name` here would break
    // the round trip back through depythonize. Assumes every mimir_enum is
    // unit-variant-only and so serializes to a JSON string; mimir_enum
    // enforces that today, and a data-carrying variant would fail here.
    if obj.hasattr("__mimir_enum__")? {
        let json: String = obj.call_method0("to_json")?.extract()?;
        let value: String =
            serde_json::from_str(&json).map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?;
        return Ok(pyo3::types::PyString::new(py, &value).into_any());
    }

    // Check if it's a dict - recursively normalize values
    if let Ok(dict) = obj.cast::<pyo3::types::PyDict>() {
        let new_dict = pyo3::types::PyDict::new(py);
        for (key, value) in dict.iter() {
            let normalized_value = to_serde_compatible(py, &value)?;
            new_dict.set_item(key, normalized_value)?;
        }
        return Ok(new_dict.clone().into_any());
    }

    // Check if it's a list - recursively normalize elements
    if let Ok(list) = obj.cast::<pyo3::types::PyList>() {
        let new_list = pyo3::types::PyList::empty(py);
        for item in list.iter() {
            let normalized_item = to_serde_compatible(py, &item)?;
            new_list.append(normalized_item)?;
        }
        return Ok(new_list.into_any());
    }

    // Check if it has a to_dict method (e.g. nested mimir type instances)
    // so that __init__ can pass mimir type instances and they get converted to dicts
    // TODO: This is a bit hacky, many things have 'to_dict'. We should probably
    //       have all mimirtypes a inherit from some `MimirTypeBase`.
    if let Ok(dict_result) = obj.call_method0("to_dict") {
        return to_serde_compatible(py, &dict_result);
    }

    // Return as-is for other types
    Ok(obj.clone())
}

/// Deserialize a Python object with detailed path error reporting.
pub fn depythonize_with_path<'py, T>(
    obj: &Bound<'py, PyAny>,
) -> Result<T, serde_path_to_error::Error<pythonize::PythonizeError>>
where
    T: Deserialize<'py>,
{
    let mut deserializer = pythonize::Depythonizer::from_object(obj);
    serde_path_to_error::deserialize(&mut deserializer)
}
