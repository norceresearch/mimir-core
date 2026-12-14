use super::greeting::Language;
use mimir_core::mimir_type;

/// Greetings counted per language, built by dbt.
#[mimir_type(dbt_model = "demo.greeting_summary", dbt_primary_key = "language")]
pub struct GreetingSummary {
    pub language: Language,
    /// How many greetings are in this language.
    pub greetings: i64,
}
