// SPDX-License-Identifier: Apache-2.0
//! Shared links: `coperceive://open?scene=…&time_us=…&predictions=…&output=…&compare=…`.
//!
//! A link is text from another program, handed over by the operating system. It names a
//! place in the viewer (docs/viewer.md, "Link to a place") and nothing else: no file, no
//! server, no command. This module reads it; it has no side effects and never panics.
//!
//! A link is read only in the one form the viewer's "Copy link" writes: the five keys in
//! their fixed order, each at most once, every value percent-encoded in upper case with
//! only `A-Z a-z 0-9 - _ . ~` left as they are. Everything else is refused as a whole, so a
//! link that is read names exactly one place and its query can be handed on unchanged.
//! The rules for the values are those of `web/src/viewer/viewLocation.ts`;
//! `tests/fixtures/view_location/links.json` holds this module, `web/src/viewer/viewLink.ts`
//! and a reference reader in Python to the same accepted and refused links.
//!
//! [`receive`], [`Delivery`], [`Pending`] and [`Taken`] are the rest of the way to the main
//! window: what one hand-over from the operating system becomes, and where it waits until
//! the window takes it. The window gets the query of a place that was read, or the bare
//! fact that a link was refused; the text of a refused link goes nowhere.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, MutexGuard};

/// What every link starts with: the scheme, the one host and the start of the query.
pub const PREFIX: &str = "coperceive://open?";
/// The longest link that is read, in bytes (a link that is read is ASCII).
pub const MAX_LINK_BYTES: usize = 512;
/// The largest sample time the viewer can hold exactly (2^53 - 1 microseconds).
pub const MAX_TIME_US: u64 = 9_007_199_254_740_991;

/// Scene and run ids are directory names; none can be longer than this (UTF-16 units, as
/// the viewer counts them).
const MAX_ID_UNITS: usize = 255;
/// The keys of a link, in the order they must appear.
const KEYS: [&str; 5] = ["scene", "time_us", "predictions", "output", "compare"];

/// The place a link names. Only `scene` is always there.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ViewLink {
    pub scene: String,
    pub time_us: Option<u64>,
    pub predictions: Option<String>,
    pub output: Option<String>,
    pub compare: Option<String>,
}

/// Why a link was not read. The word of [`Refusal::code`] goes to the log, never the link.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Refusal {
    /// More than [`MAX_LINK_BYTES`].
    TooLong,
    /// Not `coperceive://open?…`: another scheme or host, a path, a port, credentials.
    NotALink,
    /// A character a link never holds: a space, `+`, `#`, `/`, a control character,
    /// anything that is not ASCII.
    Characters,
    /// A part that is not `key=value`.
    Shape,
    UnknownKey,
    RepeatedKey,
    /// Keys in another order than the fixed one.
    KeyOrder,
    /// A value that is empty, wrongly encoded or against the rule for its key.
    Value,
    NoScene,
    /// The operating system handed over no link, or several at once.
    NotOne,
}

impl Refusal {
    pub fn code(self) -> &'static str {
        match self {
            Refusal::TooLong => "too_long",
            Refusal::NotALink => "not_a_link",
            Refusal::Characters => "characters",
            Refusal::Shape => "shape",
            Refusal::UnknownKey => "unknown_key",
            Refusal::RepeatedKey => "repeated_key",
            Refusal::KeyOrder => "key_order",
            Refusal::Value => "value",
            Refusal::NoScene => "no_scene",
            Refusal::NotOne => "not_one_link",
        }
    }
}

fn unreserved(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.' | b'~')
}

/// The characters of a query in the form that is read.
fn in_query(byte: u8) -> bool {
    unreserved(byte) || matches!(byte, b'%' | b'&' | b'=')
}

/// Read a link, or say why not.
pub fn parse(text: &str) -> Result<ViewLink, Refusal> {
    if text.len() > MAX_LINK_BYTES {
        return Err(Refusal::TooLong);
    }
    let query = text.strip_prefix(PREFIX).ok_or(Refusal::NotALink)?;
    if !query.bytes().all(in_query) {
        return Err(Refusal::Characters);
    }
    let mut values: [Option<String>; 5] = Default::default();
    let mut time_us = None;
    let mut next = 0;
    for part in query.split('&') {
        let (key, value) = part.split_once('=').ok_or(Refusal::Shape)?;
        let at = KEYS
            .iter()
            .position(|known| *known == key)
            .ok_or(Refusal::UnknownKey)?;
        if values[at].is_some() {
            return Err(Refusal::RepeatedKey);
        }
        if at < next {
            return Err(Refusal::KeyOrder);
        }
        next = at + 1;
        let text = match KEYS[at] {
            "time_us" => {
                time_us = time(value);
                time_us.map(|_| value.to_string())
            }
            "scene" => decoded(value).filter(|id| is_scene_id(id)),
            "output" => decoded(value).filter(|key| is_output_key(key)),
            _ => decoded(value).filter(|id| is_run_id(id)),
        }
        .ok_or(Refusal::Value)?;
        values[at] = Some(text);
    }
    let [scene, _, predictions, output, compare] = values;
    Ok(ViewLink {
        scene: scene.ok_or(Refusal::NoScene)?,
        time_us,
        predictions,
        output,
        compare,
    })
}

impl ViewLink {
    /// The query of this place, as the viewer's `formatViewLocation` writes it. For a link
    /// that was read it is the link's own query, byte for byte.
    pub fn query(&self) -> String {
        let mut parts = vec![format!("scene={}", encoded(&self.scene))];
        if let Some(time_us) = self.time_us {
            parts.push(format!("time_us={time_us}"));
        }
        let rest = [
            ("predictions", &self.predictions),
            ("output", &self.output),
            ("compare", &self.compare),
        ];
        for (key, value) in rest {
            if let Some(value) = value {
                parts.push(format!("{key}={}", encoded(value)));
            }
        }
        parts.join("&")
    }
}

/// Digits only, no leading zero, at most [`MAX_TIME_US`].
fn time(value: &str) -> Option<u64> {
    let plain = value == "0" || (!value.starts_with('0') && !value.is_empty());
    if !plain || value.len() > 16 || !value.bytes().all(|byte| byte.is_ascii_digit()) {
        return None;
    }
    let time_us: u64 = value.parse().ok()?;
    (time_us <= MAX_TIME_US).then_some(time_us)
}

/// The text of a percent-encoded value, when it is written the one way `encoded` writes
/// it and is not empty: plain characters as they are, every other byte as `%XX` in upper
/// case, and the bytes together valid UTF-8.
fn decoded(value: &str) -> Option<String> {
    let bytes = value.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut at = 0;
    while at < bytes.len() {
        if unreserved(bytes[at]) {
            out.push(bytes[at]);
            at += 1;
            continue;
        }
        if bytes[at] != b'%' {
            return None;
        }
        let byte = hex(*bytes.get(at + 1)?)? * 16 + hex(*bytes.get(at + 2)?)?;
        if unreserved(byte) {
            return None;
        }
        out.push(byte);
        at += 3;
    }
    String::from_utf8(out).ok().filter(|text| !text.is_empty())
}

fn hex(byte: u8) -> Option<u8> {
    match byte {
        b'0'..=b'9' => Some(byte - b'0'),
        b'A'..=b'F' => Some(byte - b'A' + 10),
        _ => None,
    }
}

fn encoded(value: &str) -> String {
    value
        .bytes()
        .map(|byte| {
            if unreserved(byte) {
                char::from(byte).to_string()
            } else {
                format!("%{byte:02X}")
            }
        })
        .collect()
}

fn units(value: &str) -> usize {
    value.encode_utf16().count()
}

/// `isRunId` of the viewer: a directory name without control characters.
fn is_run_id(value: &str) -> bool {
    !value.is_empty()
        && units(value) <= MAX_ID_UNITS
        && !value.starts_with('.')
        && !value.contains(['/', '\\'])
        && !value.chars().any(char::is_control)
}

/// `isSceneId` of the viewer: a run id without `..` that does not end in `.partial`.
fn is_scene_id(value: &str) -> bool {
    is_run_id(value) && !value.contains("..") && !value.ends_with(".partial")
}

/// `isOutputKey` of the viewer: `agent_id|source`.
fn is_output_key(value: &str) -> bool {
    value.contains('|')
        && units(value) <= 2 * MAX_ID_UNITS + 1
        && !value.chars().any(char::is_control)
}

/// What the main window gets for one hand-over of the operating system.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Delivery {
    /// A link that was read: the query of its place, which `start_local` takes as it is.
    Open { query: String },
    /// A link that was not read. Why is in the log only.
    Refused,
}

/// Read what the operating system handed over in one go: exactly one link, or nothing is
/// opened. Two links at once cannot both be shown, and which one was meant is unknown.
pub fn deliver(urls: &[&str]) -> Result<ViewLink, Refusal> {
    match urls {
        [one] => parse(one),
        _ => Err(Refusal::NotOne),
    }
}

/// One hand-over, judged: what the main window gets and, for a refusal, the line for the
/// log. That line is fixed words and the word of the reason: no character of the link.
pub fn receive(urls: &[&str]) -> (Delivery, Option<String>) {
    match deliver(urls) {
        Ok(link) => {
            let query = link.query();
            (Delivery::Open { query }, None)
        }
        Err(why) => {
            let line = format!("[view-link] a link was not opened: {}", why.code());
            (Delivery::Refused, Some(line))
        }
    }
}

/// What `take_view_link` answers: the delivery, and whether a viewer window is open at
/// that moment. Over an open scene the main window asks before it opens the link's scene.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
pub struct Taken {
    pub delivery: Delivery,
    pub scene_open: bool,
}

/// The newest delivery the main window has not taken yet. A newer one replaces it: the
/// user followed another link since.
#[derive(Debug, Default)]
pub struct Pending {
    waiting: Mutex<Option<Delivery>>,
    arrived: AtomicBool,
}

impl Pending {
    fn slot(&self) -> MutexGuard<'_, Option<Delivery>> {
        self.waiting.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn put(&self, delivery: Delivery) {
        self.arrived.store(true, Ordering::SeqCst);
        *self.slot() = Some(delivery);
    }

    /// The waiting delivery, once: a second call gives nothing until another link comes.
    pub fn take(&self) -> Option<Delivery> {
        self.slot().take()
    }

    /// Whether any link has come since the app started, read or refused, taken or not.
    pub fn arrived(&self) -> bool {
        self.arrived.load(Ordering::SeqCst)
    }
}
