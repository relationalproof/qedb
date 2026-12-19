#[path = "../../embedded/src/mixed_driver.rt"]
mod driver;

use driver::Worker;
use std::sync::{
    Arc,
    mpsc::{self, Receiver, Sender, SyncSender},
};
use std::thread;
use turso_core::{Database, OpenOptions, PlatformIO, SqliteDialect, Value};

enum Keys {
    One(i64),
    Round(Vec<i64>),
}

impl Keys {
    fn slice(&self) -> &[i64] {
        match self {
            Self::One(key) => std::slice::from_ref(key),
            Self::Round(keys) => keys,
        }
    }
}

type Request = (Keys, Sender<()>);
type Queue = SyncSender<Request>;
const GET: &str = "SELECT value FROM kv WHERE id=?";
const ADD: &str = "UPDATE kv SET value=value+1 WHERE id=?";
const WARM: &str = "UPDATE kv SET value=value+1 WHERE id=0";

fn submit(queue: &Queue, keys: Keys) -> i64 {
    let (reply, result) = mpsc::channel();
    queue.send((keys, reply)).unwrap();
    result.recv().unwrap();
    0
}

fn producer(worker: Worker, tx: Queue, width: usize, gap_us: u64) -> thread::JoinHandle<Vec<u64>> {
    thread::spawn(move || {
        worker.run_rounds(width, gap_us, |updates| {
            let keys = updates.iter().map(|&(key, _)| key).collect();
            submit(&tx, Keys::Round(keys));
        })
    })
}

// Both controls may merge queued increments in a single SQL transaction.
fn publish(rx: Receiver<Request>, limit: usize, mut commit: impl FnMut(&[Request])) {
    let mut group = Vec::new();
    let mut count = 0;
    while let Ok(first) = rx.recv() {
        group.push(first);
        while group.len() < limit {
            let Ok(req) = rx.try_recv() else { break };
            group.push(req);
        }
        commit(&group);
        count += 1;
        for (_, reply) in group.drain(..) {
            reply.send(()).unwrap();
        }
    }
    println!("{count}");
}

fn sqlite_reader(path: &str, worker: Worker, tx: Queue) -> thread::JoinHandle<Vec<u64>> {
    let conn = rusqlite::Connection::open(path).unwrap();
    thread::spawn(move || {
        let mut read = conn.prepare(GET).unwrap();
        worker.run(|key, write| {
            if write {
                submit(&tx, Keys::One(key))
            } else {
                read.query_row([key], |r| r.get(0)).unwrap()
            }
        })
    })
}

pub fn run() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = std::env::args().skip(2);
    let mode = args.next().unwrap();
    if mode == "version" {
        println!("{}", rusqlite::version());
        return Ok(());
    }
    let path = args.next().unwrap();
    let trace = args.next().unwrap();
    let action = args.next().unwrap();
    if action == "verify" {
        const SCAN: &str = "SELECT id,value FROM kv ORDER BY id";
        let mut oracle = driver::Oracle::open(&trace);
        if mode == "sqlite" {
            let conn = rusqlite::Connection::open(&path)?;
            let mut stmt = conn.prepare(SCAN)?;
            let mut rows = stmt.query([])?;
            while let Some(row) = rows.next()? {
                oracle.row(row.get(0)?, row.get(1)?);
            }
        } else {
            assert_eq!(mode, "turso");
            let db = Database::open(
                Arc::new(PlatformIO::new()?),
                &path,
                OpenOptions::new(Arc::new(SqliteDialect)),
            )?;
            let conn = db.connect()?;
            conn.prepare(SCAN)?.run_with_row_callback(|row| {
                oracle.row(row.get::<i64>(0)?, row.get::<i64>(1)?);
                Ok(())
            })?;
            conn.close()?;
        }
        oracle.finish(args.next().unwrap().parse()?);
        return Ok(());
    }
    let workers = action.parse::<usize>()?;
    let limit = args.next().unwrap().parse::<usize>()?;
    // A producer round is indivisible. Bound the queue and the SQL
    // transaction in whole rounds, just as QEDB does for submit_group.
    let width = args.next().map(|n| n.parse::<usize>()).transpose()?;
    let gap_us = args.next().map(|n| n.parse::<u64>()).transpose()?.unwrap_or(0);
    let limit = if let Some(n) = width {
        assert!(n > 0 && n <= limit);
        limit / n
    } else {
        limit
    };
    let (tx, rx) = mpsc::sync_channel(limit);
    if mode == "sqlite" {
        let conn = rusqlite::Connection::open(&path)?;
        conn.execute_batch("PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;")?;
        assert_eq!(
            conn.query_row("PRAGMA synchronous", [], |r| r.get::<_, i64>(0))?,
            2
        );
        conn.execute(WARM, [])?;
        let writer = thread::spawn(move || {
            let mut begin = conn.prepare("BEGIN").unwrap();
            let mut add = conn.prepare(ADD).unwrap();
            let mut end = conn.prepare("COMMIT").unwrap();
            publish(rx, limit, |group| {
                begin.execute([]).unwrap();
                for key in group.iter().flat_map(|(keys, _)| keys.slice()) {
                    add.execute([key]).unwrap();
                }
                end.execute([]).unwrap();
            });
        });
        driver::measure(&trace, workers, |w| match width {
            Some(n) => producer(w, tx.clone(), n, gap_us),
            None => sqlite_reader(&path, w, tx.clone()),
        });
        drop(tx);
        writer.join().unwrap();
    } else {
        assert_eq!(mode, "turso");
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
        conn.execute(WARM)?;
        let writer = thread::spawn(move || {
            let mut begin = conn.prepare("BEGIN").unwrap();
            let mut add = conn.prepare(ADD).unwrap();
            let mut end = conn.prepare("COMMIT").unwrap();
            publish(rx, limit, |group| {
                begin.run_ignore_rows().unwrap();
                begin.reset().unwrap();
                for key in group.iter().flat_map(|(keys, _)| keys.slice()) {
                    add.bind_at(1.try_into().unwrap(), Value::from_i64(*key))
                        .unwrap();
                    add.run_ignore_rows().unwrap();
                    add.reset().unwrap();
                }
                end.run_ignore_rows().unwrap();
                end.reset().unwrap();
            });
            drop((begin, add, end));
            conn.close().unwrap();
        });
        driver::measure(&trace, workers, |w| {
            if let Some(n) = width {
                return producer(w, tx.clone(), n, gap_us);
            }
            let mut read = db.connect().unwrap().prepare(GET).unwrap();
            let queue = tx.clone();
            thread::spawn(move || {
                w.run(|key, write| {
                    if write {
                        return submit(&queue, Keys::One(key));
                    }
                    read.bind_at(1.try_into().unwrap(), Value::from_i64(key))
                        .unwrap();
                    let mut value = None;
                    read.run_with_row_callback(|row| {
                        value = Some(row.get::<i64>(0)?);
                        Ok(())
                    })
                    .unwrap();
                    read.reset().unwrap();
                    value.unwrap()
                })
            })
        });
        drop(tx);
        writer.join().unwrap();
    }
    Ok(())
}
