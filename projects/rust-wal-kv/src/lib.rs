//! Append-only write-ahead-log key-value store.
//!
//! Record format (all integers little-endian):
//! `[len: u32][crc32: u32][kind: u8][key_len: u16][key][value]`
//! where `len` counts everything after itself and `crc32` covers
//! `kind..value`. On open, records are replayed until the first
//! incomplete or CRC-mismatched record: that torn tail (a crash
//! mid-write) is truncated, never applied.

use std::collections::HashMap;
use std::fs::{File, OpenOptions};
use std::io::{self, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

const PUT: u8 = 1;
const DEL: u8 = 2;
const MAX_RECORD: u32 = 16 * 1024 * 1024;

// CRC-32 (IEEE), table built at compile time.
const TABLE: [u32; 256] = {
    let mut t = [0u32; 256];
    let mut i = 0;
    while i < 256 {
        let mut c = i as u32;
        let mut k = 0;
        while k < 8 {
            c = if c & 1 != 0 { 0xEDB8_8320 ^ (c >> 1) } else { c >> 1 };
            k += 1;
        }
        t[i] = c;
        i += 1;
    }
    t
};

pub fn crc32(data: &[u8]) -> u32 {
    let mut c = !0u32;
    for &b in data {
        c = TABLE[((c ^ b as u32) & 0xFF) as usize] ^ (c >> 8);
    }
    !c
}

pub struct Kv {
    path: PathBuf,
    file: File,
    map: HashMap<Vec<u8>, Vec<u8>>,
    log_bytes: u64,
}

fn encode(kind: u8, key: &[u8], value: &[u8]) -> Vec<u8> {
    let mut body = Vec::with_capacity(1 + 2 + key.len() + value.len());
    body.push(kind);
    body.extend_from_slice(&(key.len() as u16).to_le_bytes());
    body.extend_from_slice(key);
    body.extend_from_slice(value);
    let mut out = Vec::with_capacity(8 + body.len());
    out.extend_from_slice(&((4 + body.len()) as u32).to_le_bytes());
    out.extend_from_slice(&crc32(&body).to_le_bytes());
    out.extend_from_slice(&body);
    out
}

impl Kv {
    pub fn open(path: impl AsRef<Path>) -> io::Result<Self> {
        let path = path.as_ref().to_path_buf();
        let mut file = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(&path)?;
        let mut raw = Vec::new();
        file.read_to_end(&mut raw)?;

        let mut map = HashMap::new();
        let mut off = 0usize;
        while off + 4 <= raw.len() {
            let len = u32::from_le_bytes(raw[off..off + 4].try_into().unwrap());
            if !(4 + 3..=MAX_RECORD).contains(&len) || off + 4 + len as usize > raw.len() {
                break; // torn or corrupt tail
            }
            let rec = &raw[off + 4..off + 4 + len as usize];
            let crc = u32::from_le_bytes(rec[..4].try_into().unwrap());
            let body = &rec[4..];
            if crc32(body) != crc {
                break;
            }
            let (kind, rest) = (body[0], &body[1..]);
            let klen = u16::from_le_bytes(rest[..2].try_into().unwrap()) as usize;
            if 2 + klen > rest.len() {
                break;
            }
            let (key, value) = (&rest[2..2 + klen], &rest[2 + klen..]);
            match kind {
                PUT => {
                    map.insert(key.to_vec(), value.to_vec());
                }
                DEL => {
                    map.remove(key);
                }
                _ => break,
            }
            off += 4 + len as usize;
        }
        if off < raw.len() {
            file.set_len(off as u64)?; // drop torn tail
        }
        file.seek(SeekFrom::End(0))?;
        Ok(Self {
            path,
            file,
            map,
            log_bytes: off as u64,
        })
    }

    fn append(&mut self, rec: &[u8]) -> io::Result<()> {
        self.file.write_all(rec)?;
        self.file.sync_data()?;
        self.log_bytes += rec.len() as u64;
        Ok(())
    }

    pub fn put(&mut self, key: &[u8], value: &[u8]) -> io::Result<()> {
        assert!(!key.is_empty() && key.len() <= u16::MAX as usize);
        self.append(&encode(PUT, key, value))?;
        self.map.insert(key.to_vec(), value.to_vec());
        Ok(())
    }

    pub fn delete(&mut self, key: &[u8]) -> io::Result<bool> {
        if !self.map.contains_key(key) {
            return Ok(false);
        }
        self.append(&encode(DEL, key, &[]))?;
        self.map.remove(key);
        Ok(true)
    }

    pub fn get(&self, key: &[u8]) -> Option<&[u8]> {
        self.map.get(key).map(Vec::as_slice)
    }

    pub fn len(&self) -> usize {
        self.map.len()
    }

    pub fn is_empty(&self) -> bool {
        self.map.is_empty()
    }

    pub fn log_bytes(&self) -> u64 {
        self.log_bytes
    }

    /// Rewrite only live entries to a temp file, fsync, then atomically
    /// rename over the log. A crash before the rename keeps the old log.
    pub fn compact(&mut self) -> io::Result<()> {
        let tmp = self.path.with_extension("compact.tmp");
        {
            let mut f = File::create(&tmp)?;
            let mut entries: Vec<_> = self.map.iter().collect();
            entries.sort();
            for (k, v) in entries {
                f.write_all(&encode(PUT, k, v))?;
            }
            f.sync_all()?;
        }
        std::fs::rename(&tmp, &self.path)?;
        self.file = OpenOptions::new().read(true).write(true).open(&self.path)?;
        self.log_bytes = self.file.seek(SeekFrom::End(0))?;
        Ok(())
    }
}
