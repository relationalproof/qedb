use std::sync::{Arc, Barrier};
use std::thread;
use std::time::Instant;
use turso_core::{Database, OpenOptions, PlatformIO, SqliteDialect, Value};

pub fn run() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = std::env::args().skip(2);
    let file = args.next().ok_or("missing path")?;
    let trace = std::fs::read(args.next().ok_or("missing trace")?)?;
    let workers = args.next().ok_or("missing workers")?.parse::<usize>()?;
    assert!(workers > 0 && !trace.is_empty() && trace.len() % (16 * workers) == 0);
    let db = Database::open(
        Arc::new(PlatformIO::new()?),
        &file,
        OpenOptions::new(Arc::new(SqliteDialect)),
    )?;
    let barrier = Arc::new(Barrier::new(workers + 1));
    let mut threads = Vec::new();
    for part in trace.chunks_exact(trace.len() / workers) {
        let mut keys = Vec::new();
        let mut expected = Vec::new();
        for row in part.chunks_exact(16) {
            keys.push(i64::from_le_bytes(row[..8].try_into()?));
            expected.push(i64::from_le_bytes(row[8..].try_into()?));
        }
        let conn = db.connect()?;
        conn.execute("BEGIN")?;
        let mut stmt = conn.prepare("SELECT value FROM kv WHERE id=?")?;
        let gate = barrier.clone();
        threads.push(thread::spawn(move || {
            let mut lookup = |key| {
                stmt.bind_at(1.try_into().unwrap(), Value::from_i64(key))
                    .unwrap();
                let mut value = i64::MIN;
                stmt.run_with_row_callback(|row| {
                    value = row.get::<i64>(0)?;
                    Ok(())
                })
                .unwrap();
                stmt.reset().unwrap();
                value
            };
            let mut results = vec![0i64; keys.len()];
            for i in 0..keys.len().min(1024) {
                if lookup(keys[i]) != expected[i] {
                    eprintln!("warmup mismatch for key {}", keys[i]);
                    std::process::exit(2);
                }
            }
            gate.wait();
            gate.wait();
            for (slot, key) in results.iter_mut().zip(keys.iter()) {
                *slot = lookup(*key);
            }
            gate.wait();
            gate.wait();
            if results != expected {
                eprintln!("point lookup mismatch after timing");
                std::process::exit(2);
            }
            drop(stmt);
            conn.execute("COMMIT").unwrap();
            conn.close().unwrap();
        }));
    }
    barrier.wait();
    let start = Instant::now();
    barrier.wait();
    barrier.wait();
    let elapsed = start.elapsed();
    barrier.wait();
    for handle in threads {
        handle.join().unwrap();
    }
    println!("{}", elapsed.as_nanos());
    Ok(())
}
