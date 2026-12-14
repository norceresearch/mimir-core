//! Everything a types crate's `cargo test` generates, run by the test `setup!` defines.

use crate::dbt_gen::{self, DbtConfig};
use crate::registry;
use crate::stub_gen;
use anyhow::Context;
use serde::Deserialize;
use std::collections::BTreeSet;
use std::fs;
use std::path::{Path, PathBuf};

/// `[package.metadata.mimir]` of a types crate's `Cargo.toml`.
#[derive(Debug, Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
struct Config {
    dbt: DbtConfig,
}

impl Config {
    /// The defaults, where the crate sets nothing.
    fn load(crate_dir: &Path) -> anyhow::Result<Self> {
        let manifest = crate_dir.join("Cargo.toml");
        let text = fs::read_to_string(&manifest).with_context(|| format!("reading {}", manifest.display()))?;
        Self::parse(&text).with_context(|| format!("[package.metadata.mimir] in {}", manifest.display()))
    }

    fn parse(manifest: &str) -> anyhow::Result<Self> {
        let table: toml::Table = manifest.parse()?;
        let section = table
            .get("package")
            .and_then(|p| p.get("metadata"))
            .and_then(|m| m.get("mimir"));
        Ok(match section {
            Some(section) => section.clone().try_into()?,
            None => Self::default(),
        })
    }
}

/// Write the Python stubs to `src/<root>/` and the dbt files to the dbt
/// project, and remove TypeScript bindings no type stands behind.
///
/// `crate_dir` and `root` are the types crate's `CARGO_MANIFEST_DIR` and
/// `CARGO_CRATE_NAME`.
pub fn generate(crate_dir: &str, root: &str) -> anyhow::Result<()> {
    let crate_dir = Path::new(crate_dir);
    let config = Config::load(crate_dir)?;
    stub_gen::generate_stubs(&crate_dir.join("src").join(root), root)?;
    dbt_gen::generate(registry::types(root), &config.dbt, crate_dir, root)?;

    // Where ts-rs exports to; its tests write the bindings themselves
    let bindings = std::env::var("TS_RS_EXPORT_DIR").unwrap_or_else(|_| "bindings".into());
    prune_bindings(&crate_dir.join(bindings), root)
}

/// ts-rs writes one file per type and never removes one, so a deleted or
/// renamed type would leave its binding behind. Its export tests run
/// concurrently with this, hence removing only what is unexpected, and leaving
/// directories alone: one that looks empty may be a moment from being written to.
fn prune_bindings(export_dir: &Path, root: &str) -> anyhow::Result<()> {
    let expected: BTreeSet<PathBuf> = registry::types(root)
        .map(|entry| (entry.rust_module_path, entry.type_name))
        .chain(registry::enums(root).map(|entry| (entry.rust_module_path, entry.type_name)))
        .map(|(module, name)| export_dir.join(module.replace("::", "/")).join(format!("{name}.ts")))
        .collect();
    prune(&export_dir.join(root), &expected)
}

/// Remove every `.ts` under `dir` that is not in `expected`.
fn prune(dir: &Path, expected: &BTreeSet<PathBuf>) -> anyhow::Result<()> {
    if !dir.is_dir() {
        return Ok(());
    }
    for entry in fs::read_dir(dir)? {
        let entry = entry?;
        let path = entry.path();
        if entry.file_type()?.is_dir() {
            prune(&path, expected)?;
        } else if path.extension().is_some_and(|ext| ext == "ts") && !expected.contains(&path) {
            fs::remove_file(&path)?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn config_defaults_when_unset() {
        let config = Config::parse("[package]\nname = \"x\"\n").unwrap();
        assert_eq!(config.dbt.project, None);
        assert_eq!(config.dbt.namespace_root, None);
    }

    #[test]
    fn config_reads_metadata() {
        let config = Config::parse(
            "[package.metadata.mimir.dbt]\nproject = \"../dbt\"\nnamespace_root = \"datalake\"\nsources = \"models/sources/_sources.yml\"\n",
        )
        .unwrap();
        assert_eq!(config.dbt.project.as_deref(), Some(Path::new("../dbt")));
        assert_eq!(config.dbt.namespace_root.as_deref(), Some("datalake"));
        assert_eq!(config.dbt.sources, "models/sources/_sources.yml");
        assert_eq!(config.dbt.models, "models/{namespace}/_models.yml");
    }

    #[test]
    fn config_rejects_unknown_keys() {
        assert!(Config::parse("[package.metadata.mimir.dbt]\nnamespce_root = \"datalake\"\n").is_err());
        assert!(Config::parse("[package.metadata.mimir]\ndbtt = {}\n").is_err());
    }

    #[test]
    fn prune_removes_only_unexpected_bindings() {
        let root = std::env::temp_dir().join(format!("mimir-core-prune-{}", std::process::id()));
        fs::create_dir_all(root.join("demo")).unwrap();
        fs::write(root.join("demo/Old.ts"), "").unwrap();
        fs::write(root.join("demo/New.ts"), "").unwrap();
        fs::write(root.join("demo/notes.md"), "").unwrap();

        prune(&root, &BTreeSet::from([root.join("demo/New.ts")])).unwrap();

        assert!(!root.join("demo/Old.ts").exists());
        assert!(root.join("demo/New.ts").exists());
        assert!(root.join("demo/notes.md").exists());
        fs::remove_dir_all(root).unwrap();
    }
}
