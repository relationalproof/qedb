// Benchmark adapter only. This is the upstream embedded Turso engine.
use std::io::{self, BufRead, Read, Write};
use std::sync::Arc;
use turso_core::{
    Database, IO, MemoryIO, OpenOptions, PlatformIO, SqliteDialect, Statement, Value,
};

mod point_bench;
mod write_bench;
#[cfg(feature = "rusqlite")]
mod mixed;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut sql = Vec::new();
    let mut args = std::env::args().skip(1).peekable();
    #[cfg(feature = "rusqlite")]
    if args.peek().is_some_and(|arg| arg == "--mixed") {
        return mixed::run();
    }
    if args.peek().is_some_and(|arg| arg == "--write-bench") {
        return write_bench::run();
    }
    if args.peek().is_some_and(|arg| arg == "--point-bench") {
        return point_bench::run();
    }
    let prepared = args.peek().is_some_and(|arg| arg == "--prepared");
    let stream = args.peek().is_some_and(|arg| arg == "--stream");
    if prepared || stream {
        args.next();
    }
    if !stream {
        io::stdin().read_to_end(&mut sql)?;
    }
    let path = args.next().unwrap_or_else(|| ":memory:".to_string());
    let backend: Arc<dyn IO> = if path == ":memory:" {
        Arc::new(MemoryIO::new())
    } else {
        Arc::new(PlatformIO::new()?)
    };
    let db = Database::open(backend, &path, OpenOptions::new(Arc::new(SqliteDialect)))?;
    let conn = db.connect()?;
    let mut out = io::BufWriter::new(io::stdout());
    let execute = |statement: &mut Statement, out: &mut dyn Write| {
        statement.run_with_row_callback(|row| {
            for (i, value) in row.get_values().enumerate() {
                if i > 0 {
                    out.write_all(b"|").expect("stdout");
                }
                write!(out, "{value}").expect("stdout");
            }
            writeln!(out).expect("stdout");
            Ok(())
        })
    };
    if prepared {
        let mut plans: [Option<Statement>; 256] = std::array::from_fn(|_| None);
        for line in std::str::from_utf8(&sql)?.lines() {
            if let Some(rest) = line.strip_prefix("prepare ") {
                let (slot, template) = rest.split_once(' ').ok_or("missing template")?;
                plans[slot.parse::<u8>()? as usize] = Some(conn.prepare(template)?);
            } else {
                let mut fields = line
                    .strip_prefix("run ")
                    .ok_or("invalid command")?
                    .split_ascii_whitespace();
                let slot = fields.next().ok_or("missing slot")?.parse::<u8>()? as usize;
                let statement = plans[slot].as_mut().ok_or("unknown slot")?;
                let mut n = 0usize;
                for field in fields {
                    n += 1;
                    statement.bind_at(n.try_into()?, Value::from_i64(field.parse()?))?;
                }
                if n != statement.parameters_count() {
                    return Err("wrong parameter count".into());
                }
                execute(statement, &mut out)?;
                statement.reset()?;
            }
        }
    } else {
        let run = |sql: &[u8], out: &mut dyn Write| -> Result<(), Box<dyn std::error::Error>> {
            for item in conn.query_runner(sql) {
                if let Some(mut statement) = item? {
                    execute(&mut statement, out)?;
                }
            }
            Ok(())
        };
        if stream {
            // One line per benchmark batch, including its COMMIT. Never
            // acknowledge a failed statement or wait for EOF to reply.
            for line in io::stdin().lock().lines() {
                run(line?.as_bytes(), &mut out)?;
                writeln!(out, "OK")?;
                out.flush()?;
            }
        } else {
            run(&sql, &mut out)?;
        }
    }
    out.flush()?;
    conn.close()?;
    Ok(())
}
