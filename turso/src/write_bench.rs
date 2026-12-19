use std::sync::Arc;
use std::time::Instant;
use turso_core::{Database, OpenOptions, PlatformIO, SqliteDialect, Value};

pub fn run() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = std::env::args().skip(2);
    let path = args.next().ok_or("missing path")?;
    let trace = std::fs::read(args.next().ok_or("missing trace")?)?;
    let batch = args.next().ok_or("missing batch")?.parse::<usize>()?;
    assert!(batch > 0 && !trace.is_empty() && trace.len() % 8 == 0 && trace.len() / 8 % batch == 0);
    let keys: Vec<_> = trace
        .chunks_exact(8)
        .map(|b| i64::from_le_bytes(b.try_into().unwrap()))
        .collect();
    let db = Database::open(
        Arc::new(PlatformIO::new()?),
        &path,
        OpenOptions::new(Arc::new(SqliteDialect)),
    )?;
    let conn = db.connect()?;
    conn.execute("PRAGMA journal_mode=WAL")?;
    conn.execute("PRAGMA synchronous=FULL")?;
    let mut sync = None;
    conn.prepare("PRAGMA synchronous")?
        .run_with_row_callback(|row| {
            sync = Some(row.get::<i64>(0)?);
            Ok(())
        })?;
    assert_eq!(sync, Some(2));
    let mut begin = conn.prepare("BEGIN")?;
    let mut update = conn.prepare("UPDATE kv SET value=value+1 WHERE id=?")?;
    let mut commit = conn.prepare("COMMIT")?;
    conn.execute("UPDATE kv SET value=value+1 WHERE id=0")?;
    let wal = format!("{path}-wal");
    let before = std::fs::metadata(&wal)?.len();
    let start = Instant::now();
    for group in keys.chunks_exact(batch) {
        begin.run_ignore_rows()?;
        begin.reset()?;
        for &key in group {
            update.bind_at(1.try_into()?, Value::from_i64(key))?;
            update.run_ignore_rows()?;
            update.reset()?;
        }
        commit.run_ignore_rows()?;
        commit.reset()?;
    }
    let elapsed = start.elapsed();
    let size = std::fs::metadata(&wal)?.len();
    println!(
        "{} {}",
        elapsed.as_nanos(),
        size.checked_sub(before).ok_or("WAL shrank")?
    );
    drop((begin, update, commit));
    conn.close()?;
    Ok(())
}
