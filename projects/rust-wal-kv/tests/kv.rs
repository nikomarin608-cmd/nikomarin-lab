use rust_wal_kv::{crc32, Kv};
use std::io::Write;
use std::path::PathBuf;

fn tmp(name: &str) -> PathBuf {
    let p = std::env::temp_dir().join(format!("wal-kv-{}-{name}.log", std::process::id()));
    let _ = std::fs::remove_file(&p);
    p
}

#[test]
fn crc32_known_vector() {
    assert_eq!(crc32(b"123456789"), 0xCBF4_3926);
    assert_eq!(crc32(b""), 0);
}

#[test]
fn put_get_delete_survive_reopen() {
    let p = tmp("basic");
    {
        let mut kv = Kv::open(&p).unwrap();
        kv.put(b"a", b"1").unwrap();
        kv.put(b"b", b"2").unwrap();
        kv.put(b"a", b"3").unwrap(); // overwrite
        assert!(kv.delete(b"b").unwrap());
        assert!(!kv.delete(b"b").unwrap());
    }
    let kv = Kv::open(&p).unwrap();
    assert_eq!(kv.get(b"a"), Some(&b"3"[..]));
    assert_eq!(kv.get(b"b"), None);
    assert_eq!(kv.len(), 1);
}

#[test]
fn torn_tail_is_truncated_not_applied() {
    let p = tmp("torn");
    {
        let mut kv = Kv::open(&p).unwrap();
        kv.put(b"good", b"yes").unwrap();
    }
    // Simulate a crash mid-write: half a record appended raw.
    let mut f = std::fs::OpenOptions::new().append(true).open(&p).unwrap();
    f.write_all(&[40, 0, 0, 0, 1, 2, 3]).unwrap();
    drop(f);
    let mut kv = Kv::open(&p).unwrap();
    assert_eq!(kv.get(b"good"), Some(&b"yes"[..]));
    kv.put(b"after", b"recovery").unwrap(); // log still writable
    drop(kv);
    let kv = Kv::open(&p).unwrap();
    assert_eq!(kv.get(b"after"), Some(&b"recovery"[..]));
}

#[test]
fn corrupted_record_stops_replay() {
    let p = tmp("corrupt");
    {
        let mut kv = Kv::open(&p).unwrap();
        kv.put(b"first", b"1").unwrap();
        kv.put(b"second", b"2").unwrap();
    }
    let mut raw = std::fs::read(&p).unwrap();
    let last = raw.len() - 1;
    raw[last] ^= 0xFF; // flip a value byte -> CRC mismatch
    std::fs::write(&p, raw).unwrap();
    let kv = Kv::open(&p).unwrap();
    assert_eq!(kv.get(b"first"), Some(&b"1"[..]));
    assert_eq!(kv.get(b"second"), None);
}

#[test]
fn compaction_shrinks_and_preserves() {
    let p = tmp("compact");
    let mut kv = Kv::open(&p).unwrap();
    for i in 0..200 {
        kv.put(b"hot", format!("v{i}").as_bytes()).unwrap();
    }
    kv.put(b"cold", b"x").unwrap();
    let before = kv.log_bytes();
    kv.compact().unwrap();
    assert!(kv.log_bytes() < before / 10, "{} vs {before}", kv.log_bytes());
    assert_eq!(kv.get(b"hot"), Some(&b"v199"[..]));
    drop(kv);
    let kv = Kv::open(&p).unwrap();
    assert_eq!(kv.len(), 2);
    assert_eq!(kv.get(b"cold"), Some(&b"x"[..]));
}

#[test]
fn binary_keys_and_values() {
    let p = tmp("binary");
    let mut kv = Kv::open(&p).unwrap();
    kv.put(&[0, 1, 2, 255], &[0, 0, 10, 13]).unwrap();
    drop(kv);
    let kv = Kv::open(&p).unwrap();
    assert_eq!(kv.get(&[0, 1, 2, 255]), Some(&[0, 0, 10, 13][..]));
}
