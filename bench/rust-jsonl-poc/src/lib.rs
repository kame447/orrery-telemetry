use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyModule};
use pyo3::IntoPyObjectExt;
use serde_json::Value;

fn convert(py: Python<'_>, value: Value) -> PyResult<Py<PyAny>> {
    match value {
        Value::Null => Ok(py.None()),
        Value::Bool(value) => value.into_py_any(py),
        Value::String(value) => value.into_py_any(py),
        Value::Number(number) => {
            if let Some(value) = number.as_i64() {
                return value.into_py_any(py);
            }
            if let Some(value) = number.as_u64() {
                return value.into_py_any(py);
            }
            let literal = number.as_str();
            if literal.contains(['.', 'e', 'E']) {
                let value = literal
                    .parse::<f64>()
                    .map_err(|_| PyValueError::new_err("invalid JSON number"))?;
                return value.into_py_any(py);
            }
            Ok(py.import("builtins")?.getattr("int")?.call1((literal,))?.unbind())
        }
        Value::Array(values) => {
            let list = PyList::empty(py);
            for item in values {
                list.append(convert(py, item)?)?;
            }
            Ok(list.into_any().unbind())
        }
        Value::Object(values) => {
            let dict = PyDict::new(py);
            for (key, item) in values {
                dict.set_item(key, convert(py, item)?)?;
            }
            Ok(dict.into_any().unbind())
        }
    }
}

#[pyfunction]
fn rows<'py>(py: Python<'py>, data: &str) -> PyResult<Bound<'py, PyList>> {
    let result = PyList::empty(py);
    let loads = py.import("json")?.getattr("loads")?;
    // Python str.splitlines recognizes more separators than Rust str::lines.
    for line in data.split([
        '\n', '\r', '\u{000b}', '\u{000c}', '\u{001c}', '\u{001d}', '\u{001e}', '\u{0085}',
        '\u{2028}', '\u{2029}',
    ]) {
        if line.is_empty() {
            continue;
        }
        // serde_json arbitrary_precision reserves this decoded object key. Its
        // literal spelling and possible escaped spellings use the Python path.
        let reserved = line.contains("$serde_json::private::Number") || line.contains(r"\u");
        let value = match (!reserved).then(|| serde_json::from_str::<Value>(line)) {
            Some(Ok(value @ Value::Object(_))) => convert(py, value),
            Some(Ok(_)) => continue,
            _ => loads.call1((line,)).map(Bound::unbind),
        };
        match value {
            Ok(value) if value.bind(py).is_instance_of::<PyDict>() => result.append(value)?,
            Ok(_) => (),
            Err(error) if error.is_instance_of::<PyValueError>(py)
                       || error.is_instance_of::<PyRecursionError>(py) => (),
            Err(error) => return Err(error),
        }
    }
    Ok(result)
}

#[pymodule(gil_used = true)]
fn orrery_jsonl_poc(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(rows, module)?)?;
    Ok(())
}
