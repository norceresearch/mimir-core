use mimir_core::chrono::{DateTime, Utc};
use mimir_core::{mimir_enum, mimir_function, mimir_type};

/// Language a greeting is written in.
#[mimir_enum]
pub enum Language {
    English,
    Norwegian,
}

/// Who wrote a greeting.
#[mimir_type]
pub struct Author {
    /// Their full name.
    pub name: String,
    pub languages: Vec<Language>,
}

/// A greeting, as the service returns it.
#[mimir_type(dbt_source = "greetings", fetched_from = "https://example.org/greetings/{id}")]
pub struct Greeting {
    /// Its id at the service.
    pub id: String,
    pub text: String,
    pub language: Language,
    /// Absent for greetings nobody claims.
    pub author: Option<Author>,
    pub sent_at: DateTime<Utc>,
    pub reply_count: Option<i64>,
}

#[mimir_function]
pub fn greet(name: String, language: Language) -> Greeting {
    let text = match language {
        Language::English => format!("Hello, {name}"),
        Language::Norwegian => format!("Hei, {name}"),
    };
    Greeting::new("1".into(), text, language, None, DateTime::UNIX_EPOCH, None)
}
