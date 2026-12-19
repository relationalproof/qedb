// Benchmark adapter only. This is the upstream embedded Turso engine.
use std::io::{self, Read, Write};
use std::sync::Arc;
use turso_core::{Database, IO, MemoryIO, OpenOptions, PlatformIO, SqliteDialect};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut sql = Vec::new();
    io::stdin().read_to_end(&mut sql)?;
    let path = std::env::args()
        .nth(1)
        .unwrap_or_else(|| ":memory:".to_string());
    let backend: Arc<dyn IO> = if path == ":memory:" {
        Arc::new(MemoryIO::new())
    } else {
        Arc::new(PlatformIO::new()?)
    };
    let db = Database::open(backend, &path, OpenOptions::new(Arc::new(SqliteDialect)))?;
    let conn = db.connect()?;
    let mut out = io::BufWriter::new(io::stdout());
    for item in conn.query_runner(&sql) {
        if let Some(mut statement) = item? {
            statement.run_with_row_callback(|row| {
                for (i, value) in row.get_values().enumerate() {
                    if i > 0 {
                        out.write_all(b"|").expect("stdout");
                    }
                    write!(out, "{value}").expect("stdout");
                }
                writeln!(out).expect("stdout");
                Ok(())
            })?;
        }
    }
    out.flush()?;
    conn.close()?;
    Ok(())
}
