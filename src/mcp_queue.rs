use std::collections::VecDeque;
use std::sync::{Arc, Condvar, Mutex, mpsc};
use std::sync::atomic::{AtomicU8, Ordering};

pub(crate) const CANCELLED: &str = "request cancelled";
const RUNNING: u8 = 0;
const CANCELLED_STATE: u8 = 1;
const COMMITTED: u8 = 2;

#[derive(Clone)]
pub(crate) struct Ticket(Arc<AtomicU8>);
impl Ticket {
    pub(crate) fn new() -> Self { Self(Arc::new(AtomicU8::new(RUNNING))) }

    pub(crate) fn check(&self) -> Result<(), &'static str> {
        if self.0.load(Ordering::Relaxed) == CANCELLED_STATE { Err(CANCELLED) } else { Ok(()) }
    }

    fn cancel(&self) {
        let _ = self.0.compare_exchange(RUNNING, CANCELLED_STATE, Ordering::AcqRel, Ordering::Acquire);
    }

    // Linearization point. A late cancel cannot undo a success or its files.
    pub(crate) fn commit(&self) -> Result<(), &'static str> {
        match self.0.compare_exchange(RUNNING, COMMITTED, Ordering::AcqRel, Ordering::Acquire) {
            Ok(_) | Err(COMMITTED) => Ok(()),
            _ => Err(CANCELLED),
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Class { Metadata, Render, Named, Barrier, PatternWrite }


pub(crate) struct Job {
    sequence: u64,
    pub(crate) id: String,
    pub(crate) line: Vec<u8>,
    pub(crate) ticket: Ticket,
    class: Class,
}


struct Active {
    sequence: u64,
    id: String,
    class: Class,
    ticket: Ticket,
}


struct State {
    sequence: u64,
    pending: VecDeque<Job>,
    active: Vec<Active>,
    eof: bool,
    failed: bool,
}


pub(crate) struct Queue {
    state: Mutex<State>,
    changed: Condvar,
}

pub(crate) enum Submit { Accepted, Duplicate, Busy }

// A raw queued frame is at most 96 KiB. Reserve separate metadata capacity.
// Each worker runs a single bounded request at a time; it does not fan out.
const RENDER_QUEUE: usize = 32;
const METADATA_QUEUE: usize = 16;

impl Queue {
    pub(crate) fn new() -> Self {
        Self { state: Mutex::new(State { sequence: 0, pending: VecDeque::new(),
            active: Vec::new(), eof: false, failed: false }), changed: Condvar::new() }
    }

    fn live(state: &State, id: &str) -> bool {
        state.pending.iter().any(|p| p.id.as_str() == id)
            || state.active.iter().any(|a| a.id.as_str() == id)
    }

    
    pub(crate) fn submit(&self, id: &str, line: &[u8], class: Class) -> Submit {
        let Ok(mut s) = self.state.lock() else { return Submit::Busy; };
        if Self::live(&s, id) { return Submit::Duplicate; }
        let metadata = class == Class::Metadata;
        let limit = if metadata { METADATA_QUEUE } else { RENDER_QUEUE };
        if s.failed || s.eof || s.pending.iter().filter(|p| (p.class == Class::Metadata) == metadata).count() >= limit {
            return Submit::Busy;
        }
        let sequence = s.sequence;
        let Some(next) = sequence.checked_add(1) else { return Submit::Busy; };
        s.sequence = next;
        s.pending.push_back(Job { sequence, id: id.to_string(), line: line.to_vec(), ticket: Ticket::new(), class });
        self.changed.notify_all();
        Submit::Accepted
    }

    
    pub(crate) fn cancel(&self, id: &str) {
        let Ok(mut s) = self.state.lock() else { return; };
        if let Some(index) = s.pending.iter().position(|p| p.id.as_str() == id) {
            let _ = s.pending.remove(index);
            self.changed.notify_all();
        } else if let Some(job) = s.active.iter().find(|a| a.id.as_str() == id) {
            job.ticket.cancel();
        }
    }

    // One metadata worker may bypass renders but cannot cross an exclusive
    // operation. Named WAV requests preserve their input order; output
    // inspection and collection/library mutations are exclusive barriers.
    fn ready(s: &State, metadata: bool) -> Option<usize> {
        if s.active.iter().any(|a| a.class == Class::Barrier) { return None; }
        // Pattern edits may overlap each other only in a contiguous run.
        // A recipe parse can read a pattern more than once, so no render
        // or metadata lookup may slip across a preceding same-stream edit.
        if s.active.iter().any(|a| a.class == Class::PatternWrite) {
            return if !metadata && s.pending.front().map_or(false, |p| p.class == Class::PatternWrite) {
                Some(0)
            } else { None };
        }
        for (i, job) in s.pending.iter().enumerate() {
            if job.class == Class::PatternWrite {
                return if !metadata && i == 0 && s.active.is_empty() { Some(i) } else { None };
            }
            if job.class == Class::Barrier {
                return if !metadata && i == 0 && s.active.is_empty() { Some(i) } else { None };
            }
            if metadata {
                if job.class == Class::Metadata { return Some(i); }
            } else if job.class != Class::Metadata {
                if job.class == Class::Named && s.active.iter().any(|a| a.class == Class::Named) {
                    // Do not delay independent, unnamed renders behind an alias.
                    continue;
                }
                return Some(i);
            }
        }
        None
    }

    
    pub(crate) fn take(&self, metadata: bool) -> Option<Job> {
        let mut s = self.state.lock().ok()?;
        loop {
            if s.failed { return None; }
            if let Some(index) = Self::ready(&s, metadata) {
                let job = s.pending.remove(index)?;
                s.active.push(Active { sequence: job.sequence, id: job.id.clone(),
                    class: job.class, ticket: job.ticket.clone() });
                return Some(job);
            }
            if s.eof && s.pending.is_empty() { return None; }
            s = self.changed.wait(s).ok()?;
        }
    }

    
    pub(crate) fn finish(&self, job: &Job) {
        let Ok(mut s) = self.state.lock() else { return; };
        if let Some(i) = s.active.iter().position(|a| a.sequence == job.sequence) { let _ = s.active.swap_remove(i); }
        self.changed.notify_all();
    }

    
    // The ingress reader must notice a failed writer even while stdin
    // remains open. A healthy input EOF still drains accepted work.
    pub(crate) fn transport_failed(&self) -> bool {
        self.state.lock().map_or(true, |s| s.failed)
    }

    pub(crate) fn close(&self, failed: bool) {
        let Ok(mut s) = self.state.lock() else { return; };
        s.eof = true;
        if failed {
            s.failed = true;
            s.pending.clear();
            for a in &s.active { a.ticket.cancel(); }
        }
        self.changed.notify_all();
    }
}

// Two inline PCM previews are the largest allowed successful tool reply
// (roughly 513 KiB). No unbounded backlog when a host stops reading.
pub(crate) const RESPONSE_QUEUE: usize = 32;
const MAX_RESPONSE: usize = 544 * 1024;

pub(crate) fn respond(q: &Queue, writer: &mpsc::SyncSender<String>, reply: String) -> Result<(), &'static str> {
    if reply.is_empty() { return Ok(()); }
    if reply.len() > MAX_RESPONSE || writer.try_send(reply).is_err() {
        q.close(true);
        return Err("MCP response capacity exhausted");
    }
    Ok(())
}
