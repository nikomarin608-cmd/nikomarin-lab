//! Safe parser for untrusted `key=value` config: bounded, no panic, typed errors.
use std::collections::BTreeMap;
use std::fmt;

#[derive(Debug, PartialEq)]
pub enum ParseError { TooLarge, BadLine(usize), BadKey(usize), Duplicate(String) }
impl fmt::Display for ParseError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result { write!(f, "{self:?}") }
}
impl std::error::Error for ParseError {}

pub fn parse(input: &str) -> Result<BTreeMap<String, String>, ParseError> {
    if input.len() > 64 * 1024 { return Err(ParseError::TooLarge); }
    let mut out = BTreeMap::new();
    for (i, raw) in input.lines().enumerate() {
        let line = raw.trim();
        if line.is_empty() || line.starts_with('#') { continue; }
        let (k, v) = line.split_once('=').ok_or(ParseError::BadLine(i + 1))?;
        let k = k.trim();
        if k.is_empty() || !k.chars().all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-') {
            return Err(ParseError::BadKey(i + 1));
        }
        if out.insert(k.to_string(), v.trim().to_string()).is_some() {
            return Err(ParseError::Duplicate(k.to_string()));
        }
    }
    Ok(out)
}

fn main() {
    let arg = std::env::args().nth(1).unwrap_or_default();
    match parse(&arg) {
        Ok(m) => println!("{} keys", m.len()),
        Err(e) => { eprintln!("error: {e}"); std::process::exit(2); }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test] fn parses() { assert_eq!(parse("a=1\n# x\nb = hi ").unwrap()["b"], "hi"); }
    #[test] fn rejects_bad() { assert_eq!(parse("nope"), Err(ParseError::BadLine(1))); }
    #[test] fn rejects_dup() { assert!(matches!(parse("a=1\na=2"), Err(ParseError::Duplicate(_)))); }
    #[test] fn rejects_huge() { assert_eq!(parse(&"a=".repeat(40_000)), Err(ParseError::TooLarge)); }
    #[test] fn no_panic_on_unicode() { assert!(parse("کلید=مقدار").is_err()); }
}
