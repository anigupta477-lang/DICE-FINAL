//! Voice: command parsing, microphone capture, WAV encoding, backend STT/TTS/explain
//! calls and speech playback.
//!
//! Ports the old TS services (`voiceCommands`, `silenceDetector`, `audioRecorder`,
//! `voiceClient`, `audioLevelMeter`) to native Rust.
//!
//! # Integration
//! * Add [`subscription`] to the app's subscriptions; it yields every [`VoiceEvent`]
//!   from both the [`Recorder`] and the [`Speaker`] (single shared channel).
//! * Start recording with [`Recorder::start`]. On [`VoiceEvent::AutoStopped`] (or when the
//!   user stops manually) call [`Recorder::stop`], then [`encode_wav`] and run the blocking
//!   [`transcribe`] on a worker (`tokio::task::spawn_blocking`).
//! * Feed the transcript to [`parse_command`].
//! * Speak replies with [`Speaker::speak`]; watch for [`VoiceEvent::SpeakingStarted`] /
//!   [`VoiceEvent::SpeakingFinished`].
//!
//! All blocking HTTP functions must be called off the UI thread. Every failure is a
//! readable `String`; nothing in here panics on missing hardware or permissions.

use futures::channel::mpsc;
use futures::StreamExt;
use iced::Subscription;
use rodio::Source;
use std::io::{Cursor, Read};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, LazyLock, Mutex};
use std::time::Duration;

use crate::protocol::ResearchState;

// ---------------------------------------------------------------------------
// Constants (ported from the TS services)
// ---------------------------------------------------------------------------

/// Sample rate sent to the STT backend.
pub const TARGET_SAMPLE_RATE: u32 = 16_000;
/// Length of one analysis window; the TS meter polled every 50 ms (`LEVEL_POLL_MS`).
pub const WINDOW_MS: u64 = 50;
/// TS `transcribeMs`.
pub const TRANSCRIBE_TIMEOUT: Duration = Duration::from_millis(20_000);
/// TS `explainMs`.
pub const EXPLAIN_TIMEOUT: Duration = Duration::from_millis(20_000);
/// Status check timeout.
pub const STATUS_TIMEOUT: Duration = Duration::from_millis(5_000);
/// TS `speakMs` was 15 s to first byte; here it bounds the whole download, so it is wider.
pub const SPEAK_TIMEOUT: Duration = Duration::from_millis(30_000);

const MIC_HINT: &str = "On macOS allow microphone access for DICE (or your terminal) in \
System Settings > Privacy & Security > Microphone.";

// ---------------------------------------------------------------------------
// Events + subscription
// ---------------------------------------------------------------------------

/// Smoothed 0..1 audio level for the orb animation.
#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct LevelSample {
    /// Overall level, 0..1.
    pub level: f32,
    /// Low / mid / high band levels, each 0..1.
    pub bands: [f32; 3],
}

/// Event emitted by the [`Recorder`] and the [`Speaker`].
#[derive(Debug, Clone, PartialEq)]
pub enum VoiceEvent {
    /// Microphone or playback level (about every 50 ms).
    Level(LevelSample),
    /// Recorder stopped itself (speech end, no speech or max duration). Call [`Recorder::stop`].
    AutoStopped,
    /// Readable error text.
    Error(String),
    /// Playback began.
    SpeakingStarted(u64),
    /// Playback ended (completed, stopped, or failed after an `Error`).
    SpeakingFinished(u64),
}

struct Channel {
    tx: mpsc::UnboundedSender<VoiceEvent>,
    rx: Mutex<Option<mpsc::UnboundedReceiver<VoiceEvent>>>,
}

static CHANNEL: LazyLock<Channel> = LazyLock::new(|| {
    let (tx, rx) = mpsc::unbounded();
    Channel { tx, rx: Mutex::new(Some(rx)) }
});

fn emit(event: VoiceEvent) {
    let _ = CHANNEL.tx.unbounded_send(event);
}

/// Stream of all [`VoiceEvent`]s. Only the first active subscription receives events.
pub fn subscription() -> Subscription<VoiceEvent> {
    Subscription::run(|| {
        let rx = CHANNEL.rx.lock().ok().and_then(|mut g| g.take());
        futures::stream::iter(rx).flatten()
    })
}

/// Run `f`, turning a panic into an `Err` with a readable message.
fn guarded<T>(what: &str, f: impl FnOnce() -> Result<T, String>) -> Result<T, String> {
    match catch_unwind(AssertUnwindSafe(f)) {
        Ok(r) => r,
        Err(_) => Err(format!("{what} failed unexpectedly (audio driver error).")),
    }
}

// ---------------------------------------------------------------------------
// Command parsing
// ---------------------------------------------------------------------------

/// A parsed spoken command. Mirrors the TS `ParsedVoiceCommand`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum VoiceCommand {
    /// "research <topic>".
    Research(String),
    /// "save highlight".
    SaveHighlight,
    /// "next" / "next source".
    NextSource,
    /// "skip" / "skip this source".
    SkipSource,
    /// "stop research".
    StopResearch,
    /// Bare "stop": silences speech if playing, otherwise stops research.
    Stop,
    /// "stop speaking" / "stop reading": silences the current speech only.
    StopSpeaking,
    /// "explain this"; carries the cleaned original prompt.
    Explain(String),
    /// "note <text>" / "take a note <text>".
    Note(String),
    /// Anything else: a research query / question.
    Query(String),
    /// "open it" / "show me this page".
    OpenSource,
    /// "go back" / "previous".
    PreviousSource,
    /// "where are we" / "how many left".
    Status,
    /// "read my highlights".
    ReadHighlights,
    /// "say that again" / "repeat".
    Repeat,
    /// "help" / "what can I say".
    Help,
    /// "cancel" / "never mind": stop listening or speaking, research keeps running.
    Cancel,
    /// "be quiet" / "stop talking": no speech for the rest of the session.
    Mute,
    /// "you can talk again".
    Unmute,
    /// "copy" / "copy summary" / "copy report" / "copy notes".
    CopySummary,
    /// "copy highlights" / "copy quotes" / "copy all highlights".
    CopyHighlights,
    /// "paste highlight" / "save clipboard" / "add highlight from clipboard".
    PasteHighlight,
    /// "export docx" / "export word" / "save docx".
    ExportDocx,
    /// "export" / "export markdown" / "export md".
    ExportMarkdown,
    /// "highlight the paragraph about pricing tiers" / "highlight paragraph 2".
    HighlightMatch(String),
    /// "open source 2" / "open the Forbes article".
    OpenSourceTarget(String),
    /// "go to source 3" / "switch to the Verge article".
    JumpToSource(String),
    /// "skip source 2" / "remove the Forbes source".
    SkipSourceTarget(String),
    /// "read my notes" / "show notes".
    ReadNotes,
    /// "check validation" / "is this verified".
    ReadValidation,
    /// "show history" / "open past sessions".
    ToggleHistory,
    /// "turn on hands-free" / "disable hands-free".
    SetHandsFree(bool),
    /// "summarize everything" / "what did we find so far".
    SummarizeSession,
    /// "analyse tab" / "analyze this tab" / "inspect current browser tab".
    AnalyseTab,
    /// A plain question while sources are still being discovered (a spoken hint, no action).
    StillSearching,
    /// Nothing intelligible was said.
    Empty,
}

const NOUNS: [&str; 14] = [
    "source", "one", "page", "result", "article", "link", "item",
    "queue", "tab", "site", "website", "url", "document", "paper",
];

fn is_filler(w: &str) -> bool {
    let all = |s: &str, c: char| !s.is_empty() && s.chars().all(|x| x == c);
    if matches!(w, "please" | "just") {
        return true;
    }
    // u+m+, u+h+, e+r+m*, h+m+
    let split = |a: char, b: char| {
        let n = w.chars().take_while(|&c| c == a).count();
        n > 0 && all(&w[n..], b)
    };
    if split('u', 'm') || split('u', 'h') || split('h', 'm') {
        return true;
    }
    let n = w.chars().take_while(|&c| c == 'e').count();
    if n > 0 {
        let rest = &w[n..];
        let r = rest.chars().take_while(|&c| c == 'r').count();
        return r > 0 && all(&rest[r..], 'm') || r > 0 && rest[r..].is_empty();
    }
    false
}

const LEADING: [&[&str]; 18] = [
    &["okay"], &["ok"], &["alright"], &["all", "right"], &["hey"], &["hi"], &["dice"],
    &["so"], &["now"], &["well"], &["and"], &["yeah"], &["yes"], &["actually"],
    &["can", "you"], &["could", "you"], &["would", "you"], &["will", "you"],
];
const LEADING_LONG: [&[&str]; 3] =
    [&["i", "want", "you", "to"], &["i'd", "like", "you", "to"], &["go", "ahead", "and"]];
const TRAILING: [&[&str]; 7] =
    [&["thanks"], &["thank", "you"], &["now"], &["for", "me"], &["dice"], &["okay"], &["ok"]];

fn strip_leading<'a>(w: &'a [&'a str]) -> &'a [&'a str] {
    if w.first() == Some(&"let's") {
        return &w[1..];
    }
    for p in LEADING.iter().chain(LEADING_LONG.iter()) {
        if w.starts_with(p) {
            return &w[p.len()..];
        }
    }
    w
}

fn strip_trailing<'a>(w: &'a [&'a str]) -> &'a [&'a str] {
    for p in TRAILING {
        if w.ends_with(p) {
            return &w[..w.len() - p.len()];
        }
    }
    w
}

/// Lower-cased words without punctuation, fillers and politeness (matching only).
fn normalize_words(text: &str) -> Vec<String> {
    let lowered = text.to_lowercase().replace('\u{2019}', "'");
    let cleaned: String = lowered
        .chars()
        .map(|c| if matches!(c, '.' | ',' | '!' | '?' | ';' | ':' | '"' | '\u{201c}' | '\u{201d}' | '\u{2026}' | '`' | '-') { ' ' } else { c })
        .collect();
    let words: Vec<&str> = cleaned.split_whitespace().filter(|w| !is_filler(w)).collect();
    let mut cur: &[&str] = &words;
    loop {
        let next = strip_trailing(strip_leading(cur));
        if next.len() == cur.len() {
            break;
        }
        cur = next;
    }
    cur.iter().map(|s| (*s).to_string()).collect()
}

fn is_save_highlight(w: &[&str]) -> bool {
    match w {
        ["highlight"] | ["capture"] => true,
        ["save" | "highlight" | "capture", "this" | "that" | "it"] => true,
        ["bookmark", "this" | "it"] => true,
        ["bookmark", "this" | "it", noun] if NOUNS.contains(noun) => true,
        ["save" | "keep" | "bookmark" | "capture" | "add", mid @ .., "highlight" | "quote"] => {
            mid.iter().all(|m| matches!(*m, "this" | "that" | "the" | "a" | "as"))
        }
        ["highlight" | "capture", mid @ .., noun]
            if (NOUNS.contains(noun)
                || matches!(*noun, "quote" | "passage" | "text" | "selection" | "paragraph" | "section"))
                && mid.iter().all(|m| matches!(*m, "this" | "that" | "the" | "current")) =>
        {
            true
        }
        _ => false,
    }
}

fn is_next(w: &[&str]) -> bool {
    if matches!(
        w,
        ["move", "on"]
            | ["continue"]
            | ["i", "read", "this" | "it" | "that"]
            | ["i've", "read", "this" | "it" | "that"]
            | ["done", "with", "this" | "it" | "that"]
            | ["i'm", "done", "with", "this" | "it" | "that"]
            | ["done", "reading"]
            | ["finished", "reading"]
            | ["i", "finished", "reading"]
            | ["i'm", "finished", "reading"]
            | ["next", "in", "queue"]
            | ["next", "in", "the", "queue"]
    ) {
        return true;
    }
    if let ["i" | "i've", "read", "this" | "the", noun] = w {
        if NOUNS.contains(noun) {
            return true;
        }
    }
    if let ["done" | "finished" | "through", "with", "this" | "the", noun] = w {
        if NOUNS.contains(noun) {
            return true;
        }
    }
    if let ["i'm", "done" | "finished", "with", "this" | "the", noun] = w {
        if NOUNS.contains(noun) {
            return true;
        }
    }
    let mut i = 0;
    match w.first() {
        Some(&("go" | "move" | "skip" | "switch" | "jump" | "continue")) => {
            i = 1;
            if w.get(i) == Some(&"on") {
                i += 1;
            }
            if w.get(i) == Some(&"to") {
                i += 1;
            }
        }
        Some(&("open" | "show" | "load")) => {
            i = 1;
            if w.get(i) == Some(&"me") {
                i += 1;
            }
        }
        _ => {}
    }
    if w.get(i) == Some(&"the") {
        i += 1;
    }
    if w.get(i) != Some(&"next") {
        return false;
    }
    i += 1;
    if i < w.len() && NOUNS.contains(&w[i]) {
        i += 1;
    }
    i == w.len()
}

fn is_skip(w: &[&str]) -> bool {
    match w {
        ["skip"]
        | ["skip", "it" | "this" | "that"]
        | ["pass"]
        | ["pass", "on", "this" | "that" | "it"]
        | ["not", "relevant"]
        | ["this" | "that" | "it" | "it's" | "that's", "not", "relevant"]
        | ["this" | "that" | "it", "is", "not", "relevant"]
        | ["irrelevant"]
        | ["ignore"]
        | ["ignore", "it" | "this" | "that"] => true,
        ["skip" | "ignore", mid @ .., noun] => {
            NOUNS.contains(noun)
                && mid.iter().all(|m| matches!(*m, "this" | "that" | "the" | "current"))
        }
        _ => false,
    }
}

fn is_stop_research(w: &[&str]) -> bool {
    match w {
        ["abort"] | ["abort", "it" | "this" | "that"] => true,
        ["stop" | "cancel" | "end" | "abort", mid @ .., "research" | "researching" | "search" | "searching" | "session"] => {
            mid.iter().all(|m| matches!(*m, "the" | "this" | "that" | "my" | "current"))
        }
        _ => false,
    }
}

fn is_stop_speaking(w: &[&str]) -> bool {
    matches!(w, ["stop", "speaking" | "reading"] | ["hush"])
}

fn is_cancel(w: &[&str]) -> bool {
    matches!(w, ["cancel"] | ["never", "mind"] | ["nevermind"] | ["forget", "it"])
}

fn is_mute(w: &[&str]) -> bool {
    matches!(
        w,
        ["stop", "talking"] | ["be", "quiet"] | ["quiet"] | ["mute"] | ["shut", "up"] | ["mute", "yourself"]
    )
}

fn is_unmute(w: &[&str]) -> bool {
    matches!(
        w,
        ["unmute"]
            | ["you", "can", "talk" | "speak", "again"]
            | ["talk" | "speak", "again"]
            | ["start", "talking" | "speaking"]
            | ["you", "can", "talk" | "speak"]
    )
}

fn is_status(w: &[&str]) -> bool {
    matches!(
        w,
        ["where", "are", "we"]
            | ["where", "am", "i"]
            | ["status"]
            | ["status", "update"]
            | ["progress"]
            | ["what's" | "whats", "the", "status" | "progress"]
            | ["what", "is", "the", "status" | "progress"]
            | ["how", "far", "along", "are", "we"]
            | ["how", "many", "to", "go"]
            | ["what's" | "whats", "left"]
    ) || matches!(w, ["how", "many", .., "left" | "remaining" | "more"])
}

fn is_read_highlights(w: &[&str]) -> bool {
    matches!(w, ["what", "are", "my", "highlights"] | ["what", "did", "i", "save"] | ["my", "highlights"])
        || matches!(
            w,
            ["read" | "list", mid @ .., "highlights" | "highlight"]
                if mid.iter().all(|m| matches!(*m, "my" | "the" | "back" | "me" | "all" | "saved" | "out"))
        )
}

fn is_repeat(w: &[&str]) -> bool {
    matches!(
        w,
        ["repeat"]
            | ["repeat", "that" | "it"]
            | ["say", "that" | "it", "again"]
            | ["say", "again"]
            | ["what", "did", "you", "say"]
            | ["pardon"]
            | ["come", "again"]
    )
}

fn is_help(w: &[&str]) -> bool {
    matches!(
        w,
        ["help"]
            | ["help", "me"]
            | ["commands"]
            | ["options"]
            | ["what", "can", "i", "say" | "do"]
            | ["what", "do", "i", "say"]
            | ["what", "can", "you", "do"]
            | ["what", "are", "my", "options"]
            | ["what", "are", "the", "commands"]
    )
}

fn is_previous(w: &[&str]) -> bool {
    if matches!(w, ["back"] | ["go", "back"] | ["go", "back", "one"] | ["previous"] | ["prior"]) {
        return true;
    }
    let mut i = 0;
    if matches!(w.first(), Some(&("go" | "move" | "switch" | "jump" | "open" | "show" | "take"))) {
        i = 1;
        if w.get(i) == Some(&"me") {
            i += 1;
        }
        if w.get(i) == Some(&"back") {
            i += 1;
        }
        if w.get(i) == Some(&"to") {
            i += 1;
        }
    }
    if w.get(i) == Some(&"the") {
        i += 1;
    }
    if !matches!(w.get(i), Some(&("previous" | "prior"))) {
        return false;
    }
    i += 1;
    if i < w.len() && NOUNS.contains(&w[i]) {
        i += 1;
    }
    i == w.len()
}

fn is_open_source(w: &[&str]) -> bool {
    let [verb, rest @ ..] = w else { return false };
    if !matches!(*verb, "open" | "show" | "load") {
        return false;
    }
    let rest = rest.strip_prefix(&["me"]).unwrap_or(rest);
    match rest {
        ["it" | "this" | "that"] | ["source"] => true,
        [det @ .., noun] => {
            !det.is_empty()
                && NOUNS.contains(noun)
                && det.iter().all(|d| matches!(*d, "this" | "that" | "the" | "current" | "active"))
        }
        [] => false,
    }
}

/// `allow_bare` accepts a tail with no target ("explain again"); "tell me about again" is nonsense.
fn is_deictic_target(w: &[&str], allow_bare: bool) -> bool {
    const EXPLAIN_NOUNS: [&str; 11] = [
        "source", "page", "article", "paragraph", "highlight", "passage", "section", "part",
        "quote", "text", "selection",
    ];
    let mut i = 0;
    if matches!(w.get(i), Some(&("this" | "that" | "it"))) {
        i += 1;
    }
    let mut j = i;
    while j < w.len() && matches!(w[j], "the" | "this" | "that" | "current" | "active" | "focused" | "my" | "browser" | "latest" | "last" | "saved") {
        j += 1;
    }
    if j < w.len() && (EXPLAIN_NOUNS.contains(&w[j]) || NOUNS.contains(&w[j])) {
        i = j + 1;
    }
    let consumed = i > 0;
    if w[i..].starts_with(&["to", "me"]) {
        i += 2;
    }
    let tail = &w[i..];
    match tail {
        [] => consumed,
        ["again" | "briefly" | "simply" | "more"] | ["in", "simple", "terms"] | ["in", "plain", "english"] => {
            consumed || allow_bare
        }
        _ => false,
    }
}

fn is_analyse_tab(w: &[&str]) -> bool {
    match w {
        [verb, mid @ .., "tab"]
            if matches!(
                *verb,
                "analyse" | "analyze" | "scan" | "inspect" | "check" | "review" | "read" | "explain" | "summarize" | "summarise"
            ) && mid.iter().all(|m| {
                matches!(
                    *m,
                    "the" | "this" | "that" | "my" | "current" | "active" | "focused" | "browser" | "open"
                )
            }) =>
        {
            true
        }
        ["look" | "check", "at", mid @ .., "tab"]
            if mid.iter().all(|m| {
                matches!(
                    *m,
                    "the" | "this" | "that" | "my" | "current" | "active" | "focused" | "browser" | "open"
                )
            }) =>
        {
            true
        }
        _ => false,
    }
}

fn is_explain(w: &[&str]) -> bool {
    if matches!(
        w,
        ["what", "does", "this" | "that", "mean"]
            | ["what", "is", "this" | "that"]
            | ["what's", "this" | "that"]
            | ["what", "is", "this", "about"]
            | ["what's", "this", "about"]
            | ["what", "am", "i", "looking", "at"]
            | ["what's" | "whats", "on", "my", "screen" | "tab" | "browser"]
            | ["summarize" | "summarise" | "analyse" | "analyze"]
            | ["give", "me", "a", "summary"]
            | ["tell", "me", "more"]
    ) {
        return true;
    }
    if let Some(rest) = w
        .strip_prefix(&["explain"])
        .or_else(|| w.strip_prefix(&["summarize"]))
        .or_else(|| w.strip_prefix(&["summarise"]))
        .or_else(|| w.strip_prefix(&["analyse"]))
        .or_else(|| w.strip_prefix(&["analyze"]))
        .or_else(|| w.strip_prefix(&["read"]))
    {
        return is_deictic_target(rest, true);
    }
    if let Some(rest) = w.strip_prefix(&["tell", "me", "about"]) {
        return is_deictic_target(rest, false);
    }
    // why/how questions are routed by `parse_conversational_command` (they need a session).
    false
}

/// Remove "(background noise)" / "[music]" annotations and collapse whitespace.
fn strip_audio_tags(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut i = 0;
    while i < chars.len() {
        let c = chars[i];
        if (c == '(' || c == '[') && (i == 0 || chars[i - 1].is_whitespace()) {
            let close = if c == '(' { ')' } else { ']' };
            if let Some(off) = chars[i + 1..].iter().position(|&x| x == close) {
                let inner = &chars[i + 1..i + 1 + off];
                let valid = inner.first().is_some_and(|f| f.is_ascii_alphabetic())
                    && inner.iter().all(|x| x.is_ascii_alphabetic() || matches!(x, '\'' | ' ' | '-'));
                let end = i + off + 2;
                let after_ok = end >= chars.len() || chars[end].is_whitespace() || matches!(chars[end], '.' | ',' | '!' | '?');
                if valid && after_ok {
                    i = end;
                    continue;
                }
            }
        }
        out.push(c);
        i += 1;
    }
    out.split_whitespace().collect::<Vec<_>>().join(" ")
}

fn is_polite_word(w: &str) -> bool {
    let w = w.to_lowercase();
    matches!(w.as_str(), "okay" | "ok" | "hey" | "so" | "dice" | "please" | "yeah" | "yes" | "well" | "alright" | "wait") || {
        let rep = |s: &str, c: char| !s.is_empty() && s.chars().all(|x| x == c);
        let n = w.chars().take_while(|&c| c == 'u').count();
        n > 0 && (rep(&w[n..], 'm') || rep(&w[n..], 'h'))
    }
}

/// Strip leading polite words ("um, okay, can you ...") from the original text.
fn strip_polite(text: &str) -> &str {
    let sep = |c: char| c.is_whitespace() || c == ',';
    let mut rest = text;
    loop {
        let end = rest.find(sep).unwrap_or(rest.len());
        let w1 = &rest[..end];
        let after1 = rest[end..].trim_start_matches(sep);
        if end == rest.len() {
            return rest;
        }
        if is_polite_word(w1) {
            rest = after1;
            continue;
        }
        if matches!(w1.to_lowercase().as_str(), "can" | "could" | "would") {
            let e2 = after1.find(sep).unwrap_or(after1.len());
            if e2 < after1.len() && after1[..e2].eq_ignore_ascii_case("you") {
                rest = after1[e2..].trim_start_matches(sep);
                continue;
            }
        }
        return rest;
    }
}

fn strip_prefix_ci<'a>(text: &'a str, prefix: &str) -> Option<&'a str> {
    let n = prefix.len();
    (text.len() >= n && text.is_char_boundary(n) && text[..n].eq_ignore_ascii_case(prefix)).then(|| &text[n..])
}

fn strip_edge_punctuation(text: &str) -> String {
    let t = text
        .trim()
        .trim_matches(|c: char| c.is_whitespace() || matches!(c, '"' | '\'' | '`'));
    t.trim_end_matches(['.', '!', '?']).trim().to_string()
}

/// Spoken prefixes that start a new research job, longest first within a shared stem.
const RESEARCH_PREFIXES: [&str; 13] = [
    "research",
    "new search for",
    "new search on",
    "new search",
    "search for",
    "search on",
    "search",
    "find sources on",
    "find sources about",
    "find sources for",
    "find sources",
    "look up",
    "investigate",
];

const NOTE_PREFIXES: [&str; 8] = [
    "take a note",
    "make a note",
    "add a note",
    "add note",
    "write a note",
    "write down",
    "jot down",
    "note",
];

fn parse_research(raw: &str) -> Option<VoiceCommand> {
    let unprefixed = strip_polite(raw);
    let rest = RESEARCH_PREFIXES
        .iter()
        .find_map(|p| strip_prefix_ci(unprefixed, p).filter(|r| r.starts_with(char::is_whitespace)))?;
    if rest.trim().is_empty() {
        return None;
    }
    // "Research shows X, is that true?" is a question about research.
    if unprefixed.len() == raw.len() && raw.ends_with('?') {
        return None;
    }
    let mut topic = strip_edge_punctuation(rest);
    let lower = topic.to_lowercase();
    for tail in ["please", "thanks", "thank you"] {
        if let Some(head) = lower.strip_suffix(tail) {
            let trimmed = head.trim_end_matches(|c: char| c.is_whitespace() || c == ',');
            if trimmed.len() < head.len() {
                topic = topic[..trimmed.len()].to_string();
                break;
            }
        }
    }
    let topic = strip_edge_punctuation(&topic);
    let first = topic
        .split(|c: char| !c.is_alphanumeric())
        .next()
        .unwrap_or("")
        .to_lowercase();
    if topic.is_empty()
        || matches!(
            first.as_str(),
            "is" | "are" | "was" | "were" | "show" | "shows" | "say" | "says" | "suggest" | "suggests" | "has" | "have" | "does" | "do"
        )
    {
        return None;
    }
    Some(VoiceCommand::Research(topic))
}

fn parse_note(raw: &str) -> Option<VoiceCommand> {
    let unprefixed = strip_polite(raw);
    for prefix in NOTE_PREFIXES {
        if let Some(rest) = strip_prefix_ci(unprefixed, prefix) {
            if rest.starts_with(|c: char| c.is_whitespace() || c == ':' || c == ',') {
                let body = rest.trim_start_matches(|c: char| c.is_whitespace() || c == ':' || c == ',');
                let body = body
                    .strip_prefix("that ")
                    .filter(|_| prefix != "note")
                    .unwrap_or(body);
                let body = strip_edge_punctuation(body);
                if !body.is_empty() {
                    return Some(VoiceCommand::Note(body));
                }
            }
        }
    }
    None
}

fn is_hesitation_word(word: &str) -> bool {
    let lower = word.to_lowercase();
    let trimmed = lower.trim_matches(|c: char| !c.is_alphanumeric());
    if matches!(trimmed, "wait" | "actually") {
        return true;
    }
    let all = |s: &str, c: char| !s.is_empty() && s.chars().all(|x| x == c);
    let split = |a: char, b: char| {
        let n = trimmed.chars().take_while(|&c| c == a).count();
        n > 0 && all(&trimmed[n..], b)
    };
    split('u', 'm') || split('u', 'h')
}

/// True when the words gathered so far already start a research or note body; hesitation
/// words inside such a body ("research how to wait for locks") are content, not noise.
fn starts_body(buf: &[&str]) -> bool {
    let joined = buf.join(" ");
    let un = strip_polite(&joined);
    RESEARCH_PREFIXES.iter().chain(NOTE_PREFIXES.iter()).any(|p| {
        strip_prefix_ci(un, p)
            .is_some_and(|rest| rest.is_empty() || rest.starts_with(|c: char| c.is_whitespace() || c == ',' || c == ':'))
    })
}

/// Splits on sentence punctuation that is followed by whitespace or end of input
/// ("Node.js" and "3.5" stay whole), then on hesitation words at clause start.
fn split_clauses(raw: &str) -> Vec<String> {
    let chars: Vec<char> = raw.chars().collect();
    let mut sentences = Vec::new();
    let mut start = 0;
    for i in 0..chars.len() {
        let boundary = matches!(chars[i], '.' | '!' | '?' | ';')
            && (i + 1 == chars.len() || chars[i + 1].is_whitespace());
        if boundary {
            let seg: String = chars[start..i].iter().collect();
            if !seg.trim().is_empty() {
                sentences.push(seg);
            }
            start = i + 1;
        }
    }
    if start < chars.len() {
        let seg: String = chars[start..].iter().collect();
        if !seg.trim().is_empty() {
            sentences.push(seg);
        }
    }

    let mut clauses = Vec::new();
    for seg in sentences {
        let tokens: Vec<&str> = seg.split_whitespace().collect();
        let mut buf: Vec<&str> = Vec::new();
        let mut at_start = true;
        let mut i = 0;
        while i < tokens.len() {
            let tok = tokens[i];
            if at_start && !starts_body(&buf) {
                let i_mean = tok.eq_ignore_ascii_case("i")
                    && tokens
                        .get(i + 1)
                        .is_some_and(|n| n.trim_matches(|c: char| !c.is_alphanumeric()).eq_ignore_ascii_case("mean"));
                if i_mean || is_hesitation_word(tok) {
                    if !buf.is_empty() {
                        clauses.push(buf.join(" "));
                        buf.clear();
                    }
                    i += if i_mean { 2 } else { 1 };
                    continue;
                }
            }
            buf.push(tok);
            at_start = tok.ends_with(',');
            i += 1;
        }
        if !buf.is_empty() {
            clauses.push(buf.join(" "));
        }
    }
    clauses
}

fn is_copy_highlights(w: &[&str]) -> bool {
    matches!(
        w,
        ["copy", "highlights" | "quotes"]
            | ["copy", "all" | "my" | "the", "highlights" | "quotes"]
    )
}

fn is_copy_summary(w: &[&str]) -> bool {
    matches!(
        w,
        ["copy"]
            | ["copy", "summary" | "report" | "notes"]
            | ["copy", "the" | "my", "summary" | "report" | "notes"]
            | ["copy", "to", "clipboard"]
    )
}

fn is_paste_highlight(w: &[&str]) -> bool {
    matches!(
        w,
        ["paste", "highlight"]
            | ["paste", "a", "highlight"]
            | ["save", "clipboard"]
            | ["save", "from", "clipboard"]
            | ["highlight", "clipboard"]
            | ["paste", "from", "clipboard"]
            | ["add", "highlight", "from", "clipboard"]
    )
}

fn is_export_docx(w: &[&str]) -> bool {
    matches!(
        w,
        ["export" | "save", "docx" | "word"]
            | ["export" | "save", "as" | "to", "docx" | "word"]
            | ["export" | "save", "word", "doc" | "document"]
            | ["export" | "save", "as" | "to", "word", "doc" | "document"]
    )
}

fn is_export_markdown(w: &[&str]) -> bool {
    matches!(
        w,
        ["export"]
            | ["export" | "save", "markdown" | "md"]
            | ["export" | "save", "as" | "to", "markdown" | "md"]
    )
}

fn strip_trailing_polite(text: &str) -> String {
    let mut s = strip_edge_punctuation(text);
    loop {
        let lower = s.to_lowercase();
        let mut stripped = false;
        for tail in ["for me", "please", "thanks", "thank you", "now"] {
            if let Some(head) = lower.strip_suffix(tail) {
                let trimmed = head.trim_end_matches(|c: char| c.is_whitespace() || c == ',');
                if trimmed.len() < head.len() {
                    s = s[..trimmed.len()].to_string();
                    stripped = true;
                    break;
                }
            }
        }
        if !stripped {
            break;
        }
    }
    strip_edge_punctuation(&s)
}

fn is_ordinal(w: &str) -> bool {
    matches!(
        w,
        "first" | "1st" | "second" | "2nd" | "third" | "3rd" | "fourth" | "4th"
            | "fifth" | "5th" | "sixth" | "6th" | "seventh" | "7th" | "eighth" | "8th"
            | "ninth" | "9th" | "tenth" | "10th" | "last" | "final"
    )
}

fn parse_highlight_match(raw: &str) -> Option<VoiceCommand> {
    let cleaned = strip_trailing_polite(strip_polite(raw));
    let mut rest = None;
    for verb in ["highlight", "save", "quote", "capture", "bookmark"] {
        if let Some(r) = strip_prefix_ci(&cleaned, verb) {
            if r.starts_with(char::is_whitespace) {
                rest = Some(r.trim_start());
                break;
            }
        }
    }
    let mut rest = rest?;
    for art in ["the ", "this ", "that ", "a "] {
        if let Some(r) = strip_prefix_ci(rest, art) {
            rest = r.trim_start();
            break;
        }
    }
    const TARGET_NOUNS: [&str; 7] = [
        "paragraph", "section", "part", "passage", "quote", "line", "sentence",
    ];
    let first_word_end = rest.find(char::is_whitespace).unwrap_or(rest.len());
    let first_word = &rest[..first_word_end];
    if is_ordinal(&first_word.to_lowercase()) {
        let after_ord = rest[first_word_end..].trim_start();
        let second_end = after_ord.find(char::is_whitespace).unwrap_or(after_ord.len());
        let second = after_ord[..second_end].to_lowercase();
        if TARGET_NOUNS.contains(&second.as_str()) {
            let after_noun = after_ord[second_end..].trim_start();
            if after_noun.is_empty() {
                return Some(VoiceCommand::HighlightMatch(rest.to_string()));
            }
            rest = after_ord;
        }
    }
    let mut matched_noun = false;
    for noun in TARGET_NOUNS {
        if let Some(r) = strip_prefix_ci(rest, noun) {
            if r.is_empty() || r.starts_with(char::is_whitespace) {
                rest = r.trim_start();
                matched_noun = true;
                if noun == "paragraph" && !rest.is_empty() {
                    let num_tok = rest.split_whitespace().next().unwrap_or("");
                    if num_tok.chars().all(|c| c.is_ascii_digit()) {
                        return Some(VoiceCommand::HighlightMatch(format!("paragraph {num_tok}")));
                    }
                }
                break;
            }
        }
    }
    if !matched_noun {
        return None;
    }
    for rel in [
        "that talks about ",
        "talking about ",
        "that mentions ",
        "mentioning ",
        "that discusses ",
        "discussing ",
        "regarding ",
        "about ",
        "with ",
        "on ",
    ] {
        if let Some(topic) = strip_prefix_ci(rest, rel) {
            let q = strip_edge_punctuation(topic);
            if !q.is_empty() {
                return Some(VoiceCommand::HighlightMatch(q));
            }
        }
    }
    None
}

fn clean_source_target(rest: &str) -> Option<String> {
    let mut t = strip_trailing_polite(rest);
    if let Some(r) = strip_prefix_ci(&t, "the ") {
        t = r.trim_start().to_string();
    }
    let lower = t.to_lowercase();
    if t.is_empty() || matches!(lower.as_str(), "this" | "that" | "it" | "this page" | "this source" | "source" | "page" | "next" | "next source" | "next one") {
        return None;
    }
    Some(t)
}

fn parse_open_source_target(raw: &str) -> Option<VoiceCommand> {
    let cleaned = strip_trailing_polite(strip_polite(raw));
    for prefix in ["open", "show me", "show", "load"] {
        if let Some(r) = strip_prefix_ci(&cleaned, prefix) {
            if r.starts_with(char::is_whitespace) {
                let raw_arg = r.trim_start();
                let had_the = strip_prefix_ci(raw_arg, "the ").is_some();
                if let Some(target) = clean_source_target(raw_arg) {
                    let lower = target.to_lowercase();
                    let has_num_or_ord = lower
                        .split_whitespace()
                        .any(|w| is_ordinal(w) || w.chars().all(|c| c.is_ascii_digit()));
                    let has_named_source =
                        had_the && TARGET_SOURCE_WORDS.iter().any(|w| lower.contains(w));
                    if has_num_or_ord || has_named_source {
                        return Some(VoiceCommand::OpenSourceTarget(target));
                    }
                }
            }
        }
    }
    None
}

const TARGET_SOURCE_WORDS: [&str; 8] = [
    "source", "result", "article", "page", "site", "website", "paper", "document",
];

fn parse_jump_to_source(raw: &str) -> Option<VoiceCommand> {
    let cleaned = strip_trailing_polite(strip_polite(raw));
    for prefix in [
        "go to",
        "jump to",
        "switch to",
        "move to",
        "navigate to",
    ] {
        if let Some(r) = strip_prefix_ci(&cleaned, prefix) {
            if r.starts_with(char::is_whitespace) {
                if let Some(target) = clean_source_target(r.trim_start()) {
                    let lower = target.to_lowercase();
                    let has_source_hint = TARGET_SOURCE_WORDS.iter().any(|w| lower.contains(w))
                        || lower.split_whitespace().any(|w| is_ordinal(w) || w.chars().all(|c| c.is_ascii_digit()));
                    if has_source_hint {
                        return Some(VoiceCommand::JumpToSource(target));
                    }
                }
            }
        }
    }
    None
}

fn parse_skip_source_target(raw: &str) -> Option<VoiceCommand> {
    let cleaned = strip_trailing_polite(strip_polite(raw));
    for prefix in ["skip", "drop", "remove"] {
        if let Some(r) = strip_prefix_ci(&cleaned, prefix) {
            if r.starts_with(char::is_whitespace) {
                if let Some(target) = clean_source_target(r.trim_start()) {
                    let lower = target.to_lowercase();
                    let has_source_hint = TARGET_SOURCE_WORDS.iter().any(|w| lower.contains(w))
                        || lower.split_whitespace().any(|w| is_ordinal(w) || w.chars().all(|c| c.is_ascii_digit()));
                    if has_source_hint {
                        return Some(VoiceCommand::SkipSourceTarget(target));
                    }
                }
            }
        }
    }
    None
}

fn is_read_notes(w: &[&str]) -> bool {
    matches!(
        w,
        ["read", "notes"]
            | ["read", "my" | "the" | "all", "notes"]
            | ["show", "notes"]
            | ["show", "my" | "the" | "all", "notes"]
            | ["list", "notes"]
            | ["list", "my" | "the" | "all", "notes"]
            | ["what", "notes", "did", "i", "take"]
            | ["what", "are", "my", "notes"]
    )
}

fn is_read_validation(w: &[&str]) -> bool {
    matches!(
        w,
        ["check", "validation"]
            | ["validation", "status"]
            | ["is", "this", "verified"]
            | ["is", "it", "verified"]
            | ["check", "if", "verified"]
            | ["any", "contradictions"]
            | ["any", "contradictions", "or", "issues"]
            | ["any", "issues"]
            | ["did", "it", "pass", "validation"]
    )
}

fn is_toggle_history(w: &[&str]) -> bool {
    matches!(
        w,
        ["show", "history"]
            | ["open", "history"]
            | ["toggle", "history"]
            | ["past", "sessions"]
            | ["previous", "sessions"]
            | ["open", "past", "sessions"]
            | ["show", "past", "sessions"]
            | ["open", "previous", "sessions"]
            | ["show", "previous", "sessions"]
    )
}

fn parse_hands_free(w: &[&str]) -> Option<bool> {
    match w {
        ["turn", "on", "hands", "free"]
        | ["enable", "hands", "free"]
        | ["start", "hands", "free"]
        | ["hands", "free", "on"]
        | ["enable", "conversation", "mode"]
        | ["turn", "on", "conversation", "mode"] => Some(true),
        ["turn", "off", "hands", "free"]
        | ["disable", "hands", "free"]
        | ["stop", "hands", "free"]
        | ["hands", "free", "off"]
        | ["disable", "conversation", "mode"]
        | ["turn", "off", "conversation", "mode"] => Some(false),
        _ => None,
    }
}

fn is_summarize_session(w: &[&str]) -> bool {
    matches!(
        w,
        ["summarize", "everything"]
            | ["summarise", "everything"]
            | ["summarize", "my" | "the" | "all", "highlights"]
            | ["summarise", "my" | "the" | "all", "highlights"]
            | ["summarize", "the" | "this", "session"]
            | ["summarise", "the" | "this", "session"]
            | ["what", "did", "we", "find", "so", "far"]
            | ["what", "have", "we", "found", "so", "far"]
    )
}

fn parse_clause(raw: &str) -> VoiceCommand {
    let owned = normalize_words(raw);
    let w: Vec<&str> = owned.iter().map(String::as_str).collect();
    if w.is_empty() {
        return VoiceCommand::Empty;
    }
    if is_copy_highlights(&w) {
        return VoiceCommand::CopyHighlights;
    }
    if is_copy_summary(&w) {
        return VoiceCommand::CopySummary;
    }
    if is_paste_highlight(&w) {
        return VoiceCommand::PasteHighlight;
    }
    if is_export_docx(&w) {
        return VoiceCommand::ExportDocx;
    }
    if is_export_markdown(&w) {
        return VoiceCommand::ExportMarkdown;
    }
    if let Some(enabled) = parse_hands_free(&w) {
        return VoiceCommand::SetHandsFree(enabled);
    }
    if is_toggle_history(&w) {
        return VoiceCommand::ToggleHistory;
    }
    if is_read_notes(&w) {
        return VoiceCommand::ReadNotes;
    }
    if is_read_validation(&w) {
        return VoiceCommand::ReadValidation;
    }
    if is_summarize_session(&w) {
        return VoiceCommand::SummarizeSession;
    }
    if is_analyse_tab(&w) {
        return VoiceCommand::AnalyseTab;
    }
    if let Some(hm) = parse_highlight_match(raw) {
        return hm;
    }
    if is_save_highlight(&w) {
        return VoiceCommand::SaveHighlight;
    }
    if is_next(&w) {
        return VoiceCommand::NextSource;
    }
    if let Some(jump) = parse_jump_to_source(raw) {
        return jump;
    }
    if is_previous(&w) {
        return VoiceCommand::PreviousSource;
    }
    if is_open_source(&w) {
        return VoiceCommand::OpenSource;
    }
    if let Some(open_t) = parse_open_source_target(raw) {
        return open_t;
    }
    if is_skip(&w) {
        return VoiceCommand::SkipSource;
    }
    if let Some(skip_t) = parse_skip_source_target(raw) {
        return skip_t;
    }
    if is_stop_research(&w) {
        return VoiceCommand::StopResearch;
    }
    if matches!(w.as_slice(), ["stop"] | ["stop", "it" | "that" | "this"]) {
        return VoiceCommand::Stop;
    }
    if is_cancel(&w) {
        return VoiceCommand::Cancel;
    }
    if is_unmute(&w) {
        return VoiceCommand::Unmute;
    }
    if is_mute(&w) {
        return VoiceCommand::Mute;
    }
    if is_stop_speaking(&w) {
        return VoiceCommand::StopSpeaking;
    }
    if is_status(&w) {
        return VoiceCommand::Status;
    }
    if is_read_highlights(&w) {
        return VoiceCommand::ReadHighlights;
    }
    if is_repeat(&w) {
        return VoiceCommand::Repeat;
    }
    if is_help(&w) {
        return VoiceCommand::Help;
    }
    if is_explain(&w) {
        return VoiceCommand::Explain(strip_edge_punctuation(raw));
    }
    if let Some(n) = parse_note(raw) {
        return n;
    }
    parse_research(raw).unwrap_or_else(|| VoiceCommand::Query(strip_edge_punctuation(raw)))
}

/// Deterministic voice command router. Known commands map to actions; unknown speech
/// becomes a [`VoiceCommand::Query`]. The decision is made on the FINAL non-empty clause,
/// so "Skip this. Why is the sky blue?" is a question, not a skip. Pure.
///
/// ```
/// use dice::voice::{parse_command, VoiceCommand};
/// assert_eq!(parse_command("Next source."), VoiceCommand::NextSource);
/// assert_eq!(parse_command("note buy milk"), VoiceCommand::Note("buy milk".into()));
/// ```
pub fn parse_command(transcript: &str) -> VoiceCommand {
    let raw = strip_audio_tags(transcript);
    let parsed: Vec<VoiceCommand> = split_clauses(&raw)
        .iter()
        .map(|c| parse_clause(c))
        .filter(|c| *c != VoiceCommand::Empty)
        .collect();
    let Some(last) = parsed.last() else {
        return VoiceCommand::Empty;
    };
    if parsed.iter().all(|c| matches!(c, VoiceCommand::Query(_))) {
        let full = strip_edge_punctuation(&raw);
        return if full.is_empty() { VoiceCommand::Empty } else { VoiceCommand::Query(full) };
    }
    last.clone()
}

fn is_session_contextual_query(q: &str) -> bool {
    let lower = q.to_lowercase().replace('\u{2019}', "'");
    const PHRASES: [&str; 23] = [
        "this page",
        "this tab",
        "current tab",
        "my tab",
        "browser tab",
        "focused tab",
        "looking at",
        "this source",
        "this article",
        "this site",
        "this document",
        "tl dr",
        "tldr",
        "key points",
        "what does it say",
        "what is this",
        "what's this",
        "what did we find",
        "compare these",
        "why is that",
        "how does that",
        "current source",
        "current page",
    ];
    if PHRASES.iter().any(|p| lower.contains(p)) {
        return true;
    }
    const WORDS: [&str; 16] = [
        "this", "these", "it", "it's", "its", "above", "summarize", "summarise",
        "analyse", "analyze", "explain", "highlights", "notes", "elaborate", "clarify", "tab",
    ];
    lower
        .split(|c: char| !c.is_alphanumeric() && c != '\'')
        .any(|w| WORDS.contains(&w))
}

fn is_discovering_status_query(q: &str) -> bool {
    let lower = q.to_lowercase();
    const PHRASES: [&str; 6] = [
        "status",
        "progress",
        "are you done",
        "still searching",
        "how long",
        "done yet",
    ];
    PHRASES.iter().any(|p| lower.contains(p))
}

/// Session-aware conversational command parser. Explicit commands (including "research X",
/// "find sources on X", "look up X", "new search X") always win. During `Reviewing` or
/// `AwaitingReview`, queries that reference the current page/source/session go to
/// [`VoiceCommand::Explain`], while new-topic questions stay [`VoiceCommand::Query`] so
/// the app can start a new research session automatically. During `Discovering`, explicit
/// status checks return [`VoiceCommand::StillSearching`] and new topics return
/// [`VoiceCommand::Research`].
pub fn parse_conversational_command(text: &str, state: ResearchState) -> VoiceCommand {
    match parse_command(text) {
        VoiceCommand::Query(q) => match state {
            ResearchState::Reviewing | ResearchState::AwaitingReview => {
                if is_session_contextual_query(&q) {
                    VoiceCommand::Explain(q)
                } else {
                    VoiceCommand::Query(q)
                }
            }
            ResearchState::Discovering => {
                if is_discovering_status_query(&q) {
                    VoiceCommand::StillSearching
                } else {
                    VoiceCommand::Research(q)
                }
            }
            _ => VoiceCommand::Query(q),
        },
        other => other,
    }
}

// ---------------------------------------------------------------------------
// DSP: resampling, bands, smoothing, silence detection
// ---------------------------------------------------------------------------

/// Linear-interpolation resampler for mono audio.
pub fn resample_linear(input: &[f32], from: u32, to: u32) -> Vec<f32> {
    if input.is_empty() || from == 0 || to == 0 {
        return Vec::new();
    }
    if from == to {
        return input.to_vec();
    }
    let out_len = (input.len() as u64 * u64::from(to) / u64::from(from)) as usize;
    let step = f64::from(from) / f64::from(to);
    (0..out_len)
        .map(|i| {
            let pos = i as f64 * step;
            let idx = pos as usize;
            let frac = (pos - idx as f64) as f32;
            let a = input[idx.min(input.len() - 1)];
            let b = input[(idx + 1).min(input.len() - 1)];
            a + (b - a) * frac
        })
        .collect()
}

/// Convert float samples to clamped 16-bit PCM.
pub fn to_i16(samples: &[f32]) -> Vec<i16> {
    samples.iter().map(|s| (s.clamp(-1.0, 1.0) * f32::from(i16::MAX)).round() as i16).collect()
}

fn rms(x: &[f32]) -> f32 {
    if x.is_empty() {
        0.0
    } else {
        (x.iter().map(|s| s * s).sum::<f32>() / x.len() as f32).sqrt()
    }
}

/// Splits audio into low / mid / high energy with one-pole filters (about 300 Hz / 2 kHz).
struct BandAnalyzer {
    a_low: f32,
    a_mid: f32,
    lp_low: f32,
    lp_mid: f32,
}

impl BandAnalyzer {
    fn new(rate: u32) -> Self {
        let alpha = |fc: f32| 1.0 - (-2.0 * std::f32::consts::PI * fc / rate.max(1) as f32).exp();
        Self { a_low: alpha(300.0), a_mid: alpha(2000.0), lp_low: 0.0, lp_mid: 0.0 }
    }

    /// Returns `(overall rms, [low, mid, high] rms)` for one window.
    fn process(&mut self, window: &[f32]) -> (f32, [f32; 3]) {
        let (mut lo, mut mi, mut hi) = (0.0f32, 0.0f32, 0.0f32);
        for &x in window {
            self.lp_low += self.a_low * (x - self.lp_low);
            self.lp_mid += self.a_mid * (x - self.lp_mid);
            let (l, m, h) = (self.lp_low, self.lp_mid - self.lp_low, x - self.lp_mid);
            lo += l * l;
            mi += m * m;
            hi += h * h;
        }
        let n = window.len().max(1) as f32;
        (rms(window), [(lo / n).sqrt(), (mi / n).sqrt(), (hi / n).sqrt()])
    }
}

/// Asymmetric (fast attack, slow release) smoother turning raw RMS into [`LevelSample`]s.
#[derive(Debug, Clone)]
pub struct LevelSmoother {
    gain: f32,
    cur: LevelSample,
}

impl LevelSmoother {
    const ATTACK: f32 = 0.6;
    const RELEASE: f32 = 0.15;

    /// `gain` scales raw RMS (typically 0.02..0.3) into the 0..1 display range.
    pub fn new(gain: f32) -> Self {
        Self { gain, cur: LevelSample::default() }
    }

    /// Feed raw RMS values for one window; returns the smoothed sample, clamped to 0..1.
    pub fn update(&mut self, level: f32, bands: [f32; 3]) -> LevelSample {
        let step = |cur: f32, raw: f32| {
            let target = (raw * self.gain).clamp(0.0, 1.0);
            let k = if target > cur { Self::ATTACK } else { Self::RELEASE };
            (cur + (target - cur) * k).clamp(0.0, 1.0)
        };
        self.cur = LevelSample {
            level: step(self.cur.level, level),
            bands: [step(self.cur.bands[0], bands[0]), step(self.cur.bands[1], bands[1]), step(self.cur.bands[2], bands[2])],
        };
        self.cur
    }
}

/// Silence detector tuning. Defaults are the TS `DEFAULT_SILENCE_OPTIONS`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SilenceConfig {
    /// Silence after speech that ends the recording.
    pub silence_ms: u64,
    /// No speech at all for this long ends the recording.
    pub no_speech_ms: u64,
    /// Hard maximum duration.
    pub max_ms: u64,
    /// Continuous voiced time needed to count as speech (rejects clicks).
    pub min_speech_ms: u64,
    /// Lower bound of the adaptive speech threshold.
    pub min_threshold: f32,
    /// Upper bound of the adaptive speech threshold.
    pub max_threshold: f32,
}

impl Default for SilenceConfig {
    fn default() -> Self {
        Self { silence_ms: 1000, no_speech_ms: 6000, max_ms: 30_000, min_speech_ms: 150, min_threshold: 0.012, max_threshold: 0.06 }
    }
}

/// Why the detector asked to stop.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SilenceVerdict {
    /// Speech was heard and then silence lasted `silence_ms`.
    SpeechEnd,
    /// No speech within `no_speech_ms`.
    NoSpeech,
    /// `max_ms` reached.
    MaxDuration,
}

/// Adaptive-threshold silence detector (port of the TS `SilenceDetector`).
/// Time is supplied by the caller in milliseconds, so it is deterministic.
#[derive(Debug, Clone)]
pub struct SilenceDetector {
    cfg: SilenceConfig,
    started_at: u64,
    last_at: u64,
    meter_started_at: Option<u64>,
    noise_floor: f32,
    peak: f32,
    voiced_ms: u64,
    heard_speech: bool,
    silent_since: Option<u64>,
}

impl SilenceDetector {
    /// Create a detector whose clock starts at `started_at` ms.
    pub fn new(started_at: u64, cfg: SilenceConfig) -> Self {
        Self {
            cfg,
            started_at,
            last_at: started_at,
            meter_started_at: None,
            noise_floor: f32::INFINITY,
            peak: 0.0,
            voiced_ms: 0,
            heard_speech: false,
            silent_since: None,
        }
    }

    /// Feed one RMS level reading at time `now` (ms).
    pub fn sample(&mut self, level: f32, now: u64) -> Option<SilenceVerdict> {
        let c = self.cfg;
        let elapsed = now.saturating_sub(self.last_at);
        self.last_at = now;
        if now.saturating_sub(self.started_at) >= c.max_ms {
            return Some(SilenceVerdict::MaxDuration);
        }
        if !level.is_finite() {
            return None;
        }
        let meter_started = match self.meter_started_at {
            Some(t) => t,
            None => {
                if level <= 0.0 {
                    if now.saturating_sub(self.started_at) >= c.no_speech_ms {
                        return Some(SilenceVerdict::NoSpeech);
                    }
                    return None;
                }
                self.meter_started_at = Some(now);
                now
            }
        };
        if level > 0.0 {
            self.noise_floor = self.noise_floor.min(level);
        }
        let threshold = (self.noise_floor * 3.0).max(c.min_threshold).min(c.max_threshold);
        let voiced = if self.heard_speech {
            level >= (threshold * 0.7).max((self.peak * 0.1).min(c.max_threshold))
        } else {
            level >= threshold
        };
        if voiced {
            self.silent_since = None;
            self.peak = self.peak.max(level);
            self.voiced_ms += elapsed;
            if self.voiced_ms >= c.min_speech_ms {
                self.heard_speech = true;
            }
            return None;
        }
        if !self.heard_speech {
            self.voiced_ms = 0;
            return (now - meter_started >= c.no_speech_ms).then_some(SilenceVerdict::NoSpeech);
        }
        let since = *self.silent_since.get_or_insert(now);
        (now - since >= c.silence_ms).then_some(SilenceVerdict::SpeechEnd)
    }
}

// ---------------------------------------------------------------------------
// WAV
// ---------------------------------------------------------------------------

/// Encode mono 16-bit PCM as a WAV file (44-byte header).
pub fn encode_wav(samples: &[i16], rate: u32) -> Vec<u8> {
    let data_len = (samples.len() * 2) as u32;
    let mut out = Vec::with_capacity(44 + samples.len() * 2);
    out.extend_from_slice(b"RIFF");
    out.extend_from_slice(&(36 + data_len).to_le_bytes());
    out.extend_from_slice(b"WAVEfmt ");
    out.extend_from_slice(&16u32.to_le_bytes());
    out.extend_from_slice(&1u16.to_le_bytes()); // PCM
    out.extend_from_slice(&1u16.to_le_bytes()); // mono
    out.extend_from_slice(&rate.to_le_bytes());
    out.extend_from_slice(&(rate * 2).to_le_bytes()); // byte rate
    out.extend_from_slice(&2u16.to_le_bytes()); // block align
    out.extend_from_slice(&16u16.to_le_bytes()); // bits
    out.extend_from_slice(b"data");
    out.extend_from_slice(&data_len.to_le_bytes());
    for s in samples {
        out.extend_from_slice(&s.to_le_bytes());
    }
    out
}

// ---------------------------------------------------------------------------
// Recorder
// ---------------------------------------------------------------------------

#[derive(Default)]
struct Captured {
    samples: Vec<f32>,
    rate: u32,
}

/// Captures the default microphone on a background thread.
///
/// Emits [`VoiceEvent::Level`] about every 50 ms and [`VoiceEvent::AutoStopped`] on
/// silence after speech, no speech, or the 30 s cap. Dropping it stops capture.
pub struct Recorder {
    stop: Arc<AtomicBool>,
    captured: Arc<Mutex<Captured>>,
}

impl Recorder {
    /// Start capturing with the default [`SilenceConfig`].
    pub fn start() -> Result<Self, String> {
        Self::start_with(SilenceConfig::default())
    }

    /// Start capturing with a custom silence configuration.
    ///
    /// Returns a readable error if no microphone can be opened (missing device or
    /// macOS permission).
    pub fn start_with(cfg: SilenceConfig) -> Result<Self, String> {
        let stop = Arc::new(AtomicBool::new(false));
        let captured = Arc::new(Mutex::new(Captured::default()));
        let (ready_tx, ready_rx) = std::sync::mpsc::channel::<Result<(), String>>();
        let (t_stop, t_cap) = (stop.clone(), captured.clone());
        std::thread::Builder::new()
            .name("dice-mic".into())
            .spawn(move || {
                let r = catch_unwind(AssertUnwindSafe(|| capture_loop(cfg, &t_stop, &t_cap, &ready_tx)));
                if r.is_err() {
                    let _ = ready_tx.send(Err("Microphone capture crashed (audio driver error).".into()));
                    emit(VoiceEvent::Error("Microphone capture crashed (audio driver error).".into()));
                }
            })
            .map_err(|e| format!("Could not start microphone thread: {e}"))?;
        match ready_rx.recv_timeout(Duration::from_secs(5)) {
            Ok(Ok(())) => Ok(Self { stop, captured }),
            Ok(Err(e)) => Err(e),
            Err(_) => {
                stop.store(true, Ordering::Relaxed);
                Err(format!("Microphone did not respond. {MIC_HINT}"))
            }
        }
    }

    /// Stop capturing and return mono 16-bit samples at 16 kHz plus the sample rate.
    /// Safe to call after [`VoiceEvent::AutoStopped`]; subsequent calls return empty audio.
    pub fn stop(&self) -> (Vec<i16>, u32) {
        self.stop.store(true, Ordering::Relaxed);
        let cap = self.captured.lock().map(|mut g| std::mem::take(&mut *g)).unwrap_or_default();
        let mono = resample_linear(&cap.samples, cap.rate, TARGET_SAMPLE_RATE);
        (to_i16(&mono), TARGET_SAMPLE_RATE)
    }
}

impl Drop for Recorder {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Relaxed);
    }
}

fn open_mic() -> Result<rodio::microphone::Microphone, String> {
    use rodio::microphone::MicrophoneBuilder;
    MicrophoneBuilder::new()
        .default_device()
        .map_err(|e| format!("No microphone available: {e}. {MIC_HINT}"))?
        .default_config()
        .map_err(|e| format!("Microphone configuration failed: {e}. {MIC_HINT}"))?
        .open_stream()
        .map_err(|e| format!("Could not open microphone: {e}. {MIC_HINT}"))
}

fn capture_loop(
    cfg: SilenceConfig,
    stop: &AtomicBool,
    captured: &Mutex<Captured>,
    ready: &std::sync::mpsc::Sender<Result<(), String>>,
) {
    let mut mic = match open_mic() {
        Ok(m) => m,
        Err(e) => {
            let _ = ready.send(Err(e));
            return;
        }
    };
    let (channels, rate) = {
        let c = mic.config();
        (usize::from(c.channel_count.get()), c.sample_rate.get())
    };
    if let Ok(mut g) = captured.lock() {
        g.rate = rate;
    }
    let _ = ready.send(Ok(()));

    let window = ((u64::from(rate) * WINDOW_MS / 1000) as usize).max(1);
    let mut analyzer = BandAnalyzer::new(rate);
    let mut smoother = LevelSmoother::new(6.0);
    let mut detector = SilenceDetector::new(0, cfg);
    let mut buf: Vec<f32> = Vec::with_capacity(window);
    let (mut frame_sum, mut frame_n) = (0.0f32, 0usize);
    let (mut total_frames, mut peak_abs, mut warned) = (0u64, 0.0f32, false);
    let mut auto_stopped = false;

    for s in mic.by_ref() {
        if stop.load(Ordering::Relaxed) {
            break;
        }
        frame_sum += s;
        frame_n += 1;
        if frame_n < channels {
            continue;
        }
        let mono = frame_sum / channels as f32;
        (frame_sum, frame_n) = (0.0, 0);
        peak_abs = peak_abs.max(mono.abs());
        buf.push(mono);
        if buf.len() < window {
            continue;
        }
        total_frames += buf.len() as u64;
        let now_ms = total_frames * 1000 / u64::from(rate);
        let (level, bands) = analyzer.process(&buf);
        emit(VoiceEvent::Level(smoother.update(level, bands)));
        if let Ok(mut g) = captured.lock() {
            g.samples.extend_from_slice(&buf);
        }
        buf.clear();

        // macOS delivers pure silence when permission is denied.
        if !warned && now_ms >= 2000 && peak_abs == 0.0 {
            warned = true;
            emit(VoiceEvent::Error(format!("Microphone is returning silence. {MIC_HINT}")));
            stop.store(true, Ordering::Relaxed);
            break;
        }
        if detector.sample(level, now_ms).is_some() {
            auto_stopped = true;
            break;
        }
    }
    if !buf.is_empty() {
        if let Ok(mut g) = captured.lock() {
            g.samples.extend_from_slice(&buf);
        }
    }
    if auto_stopped {
        stop.store(true, Ordering::Relaxed);
        emit(VoiceEvent::AutoStopped);
    } else if !warned && !stop.load(Ordering::Relaxed) {
        stop.store(true, Ordering::Relaxed);
        emit(VoiceEvent::Error("Microphone stream ended unexpectedly.".into()));
    }
}

// ---------------------------------------------------------------------------
// HTTP: status, transcribe, explain
// ---------------------------------------------------------------------------

/// Backend voice configuration (`GET /api/voice/status`).
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct VoiceStatus {
    /// Both STT and TTS are configured.
    pub configured: bool,
    /// Speech-to-text is configured.
    pub stt_configured: bool,
    /// Text-to-speech is configured.
    pub tts_configured: bool,
    /// STT model name, if reported.
    pub stt_model: Option<String>,
    /// TTS model name, if reported.
    pub tts_model: Option<String>,
}

/// Reply of `POST /api/voice/explain`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ExplainReply {
    /// Text to show and speak.
    pub text: String,
    /// Whether a language model produced it.
    pub available: bool,
}

/// Optional context for [`explain`].
#[derive(Debug, Clone, Default)]
pub struct ExplainContext {
    /// Correlation id.
    pub request_id: Option<String>,
    /// Title of the active source.
    pub active_source_title: Option<String>,
    /// URL of the active source.
    pub active_source_url: Option<String>,
    /// Latest saved highlight.
    pub latest_highlight: Option<String>,
}

fn agent(timeout: Duration) -> ureq::Agent {
    ureq::Agent::config_builder()
        .timeout_global(Some(timeout))
        .http_status_as_error(false)
        .build()
        .into()
}

fn url(base: &str, path: &str) -> String {
    format!("{}{path}", base.trim_end_matches('/'))
}

fn bearer(token: Option<&str>) -> Option<String> {
    token.filter(|t| !t.is_empty()).map(|t| format!("Bearer {t}"))
}

fn http_err(e: &ureq::Error, what: &str) -> String {
    let s = e.to_string();
    if s.to_lowercase().contains("timeout") || s.to_lowercase().contains("timed out") {
        format!("{what} timed out.")
    } else {
        format!("{what} failed: backend unreachable ({s}).")
    }
}

/// Readable message from an error response body (`{"code","message"}` or `{"detail"}`).
fn error_message(status: u16, body: &str) -> String {
    let v: serde_json::Value = serde_json::from_str(body).unwrap_or_default();
    let msg = v.get("message").or_else(|| v.get("detail")).and_then(|m| m.as_str());
    match (v.get("code").and_then(|c| c.as_str()), msg) {
        (Some(c), Some(m)) => format!("{m} ({c}, HTTP {status})"),
        (None, Some(m)) => format!("{m} (HTTP {status})"),
        _ => format!("HTTP {status}"),
    }
}

fn read_ok_body(mut resp: ureq::http::Response<ureq::Body>, what: &str) -> Result<String, String> {
    let status = resp.status().as_u16();
    let body = resp.body_mut().read_to_string().map_err(|e| format!("{what}: could not read response ({e})."))?;
    if (200..300).contains(&status) {
        Ok(body)
    } else {
        Err(format!("{what}: {}", error_message(status, &body)))
    }
}

/// `GET /api/voice/status`. Blocking.
pub fn voice_status(base: &str, token: Option<&str>) -> Result<VoiceStatus, String> {
    let mut req = agent(STATUS_TIMEOUT).get(&url(base, "/api/voice/status"));
    if let Some(b) = bearer(token) {
        req = req.header("Authorization", &b);
    }
    let body = read_ok_body(req.call().map_err(|e| http_err(&e, "Voice status"))?, "Voice status")?;
    let v: serde_json::Value = serde_json::from_str(&body).map_err(|e| format!("Voice status: bad JSON ({e})."))?;
    let flag = |k: &str| v.get(k).and_then(serde_json::Value::as_bool).unwrap_or(false);
    let text = |k: &str| v.get(k).and_then(|x| x.as_str()).map(str::to_string);
    Ok(VoiceStatus {
        configured: flag("configured"),
        stt_configured: flag("sttConfigured"),
        tts_configured: flag("ttsConfigured"),
        stt_model: text("sttModel"),
        tts_model: text("ttsModel"),
    })
}

/// `POST /api/voice/transcribe` with a WAV body. Blocking; returns the trimmed transcript.
pub fn transcribe(base: &str, token: Option<&str>, wav: Vec<u8>) -> Result<String, String> {
    let mut req = agent(TRANSCRIBE_TIMEOUT)
        .post(&url(base, "/api/voice/transcribe"))
        .header("Content-Type", "audio/wav");
    if let Some(b) = bearer(token) {
        req = req.header("Authorization", &b);
    }
    let resp = req.send(&wav[..]).map_err(|e| http_err(&e, "Transcription"))?;
    let body = read_ok_body(resp, "Transcription")?;
    let v: serde_json::Value = serde_json::from_str(&body).map_err(|e| format!("Transcription: bad JSON ({e})."))?;
    Ok(v.get("text").and_then(|t| t.as_str()).unwrap_or("").trim().to_string())
}

/// `POST /api/voice/explain`. Blocking.
pub fn explain(base: &str, token: Option<&str>, prompt: &str, ctx: &ExplainContext) -> Result<ExplainReply, String> {
    let payload = serde_json::json!({
        "prompt": prompt,
        "requestId": ctx.request_id,
        "activeSourceTitle": ctx.active_source_title,
        "activeSourceUrl": ctx.active_source_url,
        "latestHighlight": ctx.latest_highlight,
    });
    let mut req = agent(EXPLAIN_TIMEOUT).post(&url(base, "/api/voice/explain"));
    if let Some(b) = bearer(token) {
        req = req.header("Authorization", &b);
    }
    let resp = req.send_json(&payload).map_err(|e| http_err(&e, "Explain"))?;
    let body = read_ok_body(resp, "Explain")?;
    let v: serde_json::Value = serde_json::from_str(&body).map_err(|e| format!("Explain: bad JSON ({e})."))?;
    Ok(ExplainReply {
        text: v.get("text").and_then(|t| t.as_str()).unwrap_or("").to_string(),
        available: v.get("available").and_then(serde_json::Value::as_bool).unwrap_or(true),
    })
}

fn fetch_speech(base: &str, token: Option<&str>, text: &str) -> Result<Vec<u8>, String> {
    let mut req = agent(SPEAK_TIMEOUT).post(&url(base, "/api/voice/speak"));
    if let Some(b) = bearer(token) {
        req = req.header("Authorization", &b);
    }
    let mut resp = req
        .send_json(serde_json::json!({ "text": text }))
        .map_err(|e| http_err(&e, "Speech synthesis"))?;
    let status = resp.status().as_u16();
    if !(200..300).contains(&status) {
        let body = resp.body_mut().read_to_string().unwrap_or_default();
        return Err(format!("Speech synthesis: {}", error_message(status, &body)));
    }
    let mut bytes = Vec::new();
    resp.body_mut()
        .as_reader()
        .read_to_end(&mut bytes)
        .map_err(|e| format!("Speech synthesis: download failed ({e})."))?;
    if bytes.is_empty() {
        return Err("Speech synthesis returned no audio.".into());
    }
    Ok(bytes)
}

// ---------------------------------------------------------------------------
// Speaker
// ---------------------------------------------------------------------------

/// Plays TTS audio from the backend. Emits [`VoiceEvent::SpeakingStarted`],
/// [`VoiceEvent::Level`] (envelope of the decoded audio) and [`VoiceEvent::SpeakingFinished`].
#[derive(Clone, Default)]
pub struct Speaker {
    state: Arc<SpeakerState>,
}

#[derive(Default)]
struct SpeakerState {
    /// Bumped by every `speak` and `stop`; a playback thread whose id is stale must quit.
    generation: AtomicU64,
    speaking: AtomicBool,
}

/// Decode MP3 bytes into `(interleaved samples, channels, rate)`.
fn decode_audio(bytes: Vec<u8>) -> Result<(Vec<f32>, u16, u32), String> {
    let dec = rodio::Decoder::new(Cursor::new(bytes)).map_err(|e| format!("Could not decode speech audio: {e}"))?;
    let (ch, rate) = (dec.channels().get(), dec.sample_rate().get());
    Ok((dec.collect(), ch, rate))
}

/// Per-50 ms envelope `(rms, bands)` of interleaved audio.
fn envelope(samples: &[f32], channels: u16, rate: u32) -> Vec<(f32, [f32; 3])> {
    let ch = usize::from(channels.max(1));
    let mono: Vec<f32> = samples.chunks(ch).map(|f| f.iter().sum::<f32>() / f.len() as f32).collect();
    let win = ((u64::from(rate) * WINDOW_MS / 1000) as usize).max(1);
    let mut an = BandAnalyzer::new(rate);
    mono.chunks(win).map(|w| an.process(w)).collect()
}

impl Speaker {
    /// Create an idle speaker.
    pub fn new() -> Self {
        Self::default()
    }

    /// True from `speak` until playback finishes or is stopped.
    pub fn is_speaking(&self) -> bool {
        self.state.speaking.load(Ordering::Relaxed)
    }

    /// Interrupt playback (also cancels a pending download). Emits `SpeakingFinished` if it was speaking.
    pub fn stop(&self) {
        let id = self.state.generation.fetch_add(1, Ordering::SeqCst) + 1;
        if self.state.speaking.swap(false, Ordering::SeqCst) {
            emit(VoiceEvent::SpeakingFinished(id));
        }
    }

    /// Fetch and play `text` on a background thread, replacing any current speech.
    /// Never blocks; failures arrive as `Error` followed by `SpeakingFinished`.
    pub fn speak(&self, base: &str, token: Option<&str>, text: &str) {
        let id = self.state.generation.fetch_add(1, Ordering::SeqCst) + 1;
        self.state.speaking.store(true, Ordering::SeqCst);
        let (state, base, token, text) = (self.state.clone(), base.to_string(), token.map(str::to_string), text.to_string());
        let spawned = std::thread::Builder::new().name("dice-speak".into()).spawn(move || {
            let result = guarded("Speech playback", || play_speech(&state, id, &base, token.as_deref(), &text));
            // Only the newest playback reports the end; a stale one was superseded by stop()/speak().
            if state.generation.load(Ordering::SeqCst) == id {
                state.speaking.store(false, Ordering::SeqCst);
                if let Err(e) = result {
                    emit(VoiceEvent::Error(e));
                }
                emit(VoiceEvent::SpeakingFinished(id));
            }
        });
        if let Err(e) = spawned {
            self.state.speaking.store(false, Ordering::SeqCst);
            emit(VoiceEvent::Error(format!("Could not start speech thread: {e}")));
            emit(VoiceEvent::SpeakingFinished(id));
        }
    }
}

struct TempAudioGuard(std::path::PathBuf);

impl Drop for TempAudioGuard {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.0);
    }
}

fn open_sink_with_retry(current: &impl Fn() -> bool) -> Result<Option<rodio::MixerDeviceSink>, String> {
    let delays_ms = [150_u64, 300];
    let mut last_err = String::new();
    for attempt in 0..=delays_ms.len() {
        if !current() {
            return Ok(None);
        }
        match rodio::DeviceSinkBuilder::open_default_sink() {
            Ok(sink) => return Ok(Some(sink)),
            Err(e) => {
                last_err = format!("No audio output available: {e}");
                if let Some(&ms) = delays_ms.get(attempt) {
                    std::thread::sleep(Duration::from_millis(ms));
                }
            }
        }
    }
    Err(last_err)
}

#[cfg(target_os = "macos")]
fn play_speech_afplay(
    id: u64,
    current: &impl Fn() -> bool,
    bytes: &[u8],
    env: &[(f32, [f32; 3])],
) -> Result<(), String> {
    let path = std::env::temp_dir().join(format!("dice-tts-{}-{id}.mp3", std::process::id()));
    std::fs::write(&path, bytes).map_err(|e| format!("Could not write temporary speech audio: {e}"))?;
    let _guard = TempAudioGuard(path.clone());
    let mut child = std::process::Command::new("/usr/bin/afplay")
        .arg(&path)
        .spawn()
        .map_err(|e| format!("No audio output available (afplay): {e}"))?;

    emit(VoiceEvent::SpeakingStarted(id));
    let started = std::time::Instant::now();
    let mut smoother = LevelSmoother::new(4.0);
    loop {
        if !current() {
            let _ = child.kill();
            let _ = child.wait();
            return Ok(());
        }
        match child.try_wait() {
            Ok(Some(_)) => break,
            Ok(None) => {}
            Err(e) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(format!("afplay wait error: {e}"));
            }
        }
        let idx = (started.elapsed().as_millis() as u64 / WINDOW_MS) as usize;
        let (level, bands) = env.get(idx).copied().unwrap_or((0.0, [0.0; 3]));
        emit(VoiceEvent::Level(smoother.update(level, bands)));
        std::thread::sleep(Duration::from_millis(WINDOW_MS));
    }
    Ok(())
}

fn play_speech(state: &SpeakerState, id: u64, base: &str, token: Option<&str>, text: &str) -> Result<(), String> {
    let current = || state.generation.load(Ordering::SeqCst) == id;
    let bytes = fetch_speech(base, token, text)?;
    if !current() {
        return Ok(());
    }
    let (samples, channels, rate) = decode_audio(bytes.clone())?;
    let env = envelope(&samples, channels, rate);
    drop(samples);

    let mut sink = match open_sink_with_retry(&current) {
        Ok(Some(s)) => s,
        Ok(None) => return Ok(()),
        Err(e) => {
            #[cfg(target_os = "macos")]
            {
                let _ = e;
                return play_speech_afplay(id, &current, &bytes, &env);
            }
            #[cfg(not(target_os = "macos"))]
            return Err(e);
        }
    };
    sink.log_on_drop(false);
    let player = rodio::Player::connect_new(sink.mixer());
    let source = rodio::Decoder::new(Cursor::new(bytes)).map_err(|e| format!("Could not decode speech audio: {e}"))?;
    player.append(source);
    if !current() {
        player.stop();
        return Ok(());
    }
    emit(VoiceEvent::SpeakingStarted(id));

    let mut smoother = LevelSmoother::new(4.0);
    while current() && !player.empty() {
        let idx = (player.get_pos().as_millis() as u64 / WINDOW_MS) as usize;
        let (level, bands) = env.get(idx).copied().unwrap_or((0.0, [0.0; 3]));
        emit(VoiceEvent::Level(smoother.update(level, bands)));
        std::thread::sleep(Duration::from_millis(WINDOW_MS));
    }
    player.stop();
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn q(s: &str) -> VoiceCommand {
        VoiceCommand::Query(s.into())
    }

    #[test]
    fn simple_commands() {
        assert_eq!(parse_command("next"), VoiceCommand::NextSource);
        assert_eq!(parse_command("Next source."), VoiceCommand::NextSource);
        assert_eq!(parse_command("Okay, go to the next one please"), VoiceCommand::NextSource);
        assert_eq!(parse_command("move on"), VoiceCommand::NextSource);
        assert_eq!(parse_command("show me the next page"), VoiceCommand::NextSource);
        assert_eq!(parse_command("skip"), VoiceCommand::SkipSource);
        assert_eq!(parse_command("skip this source"), VoiceCommand::SkipSource);
        assert_eq!(parse_command("save highlight"), VoiceCommand::SaveHighlight);
        assert_eq!(parse_command("Please save this highlight!"), VoiceCommand::SaveHighlight);
        assert_eq!(parse_command("bookmark that"), q("bookmark that"));
        assert_eq!(parse_command("highlight"), VoiceCommand::SaveHighlight);
        assert_eq!(parse_command("stop"), VoiceCommand::Stop);
        assert_eq!(parse_command("Stop it."), VoiceCommand::Stop);
        assert_eq!(parse_command("stop the research"), VoiceCommand::StopResearch);
        assert_eq!(parse_command("cancel session"), VoiceCommand::StopResearch);
        assert_eq!(parse_command("stop speaking"), VoiceCommand::StopSpeaking);
        assert_eq!(parse_command("stop talking"), VoiceCommand::Mute);
        assert_eq!(parse_command("never mind"), VoiceCommand::Cancel);
        assert_eq!(parse_command("be quiet"), VoiceCommand::Mute);
    }

    #[test]
    fn empty_and_noise() {
        assert_eq!(parse_command(""), VoiceCommand::Empty);
        assert_eq!(parse_command("   "), VoiceCommand::Empty);
        assert_eq!(parse_command("(background noise)"), VoiceCommand::Empty);
        assert_eq!(parse_command("um, uh..."), VoiceCommand::Empty);
        assert_eq!(parse_command("[music] next"), VoiceCommand::NextSource);
    }

    #[test]
    fn commands_must_match_whole_utterance() {
        assert_eq!(parse_command("next generation batteries"), q("next generation batteries"));
        assert_eq!(parse_command("skip the intro and summarise"), q("skip the intro and summarise"));
        assert_eq!(parse_command("stop signs in europe"), q("stop signs in europe"));
    }

    #[test]
    fn explain() {
        assert_eq!(parse_command("explain this"), VoiceCommand::Explain("explain this".into()));
        assert_eq!(parse_command("Explain the current source briefly."), VoiceCommand::Explain("Explain the current source briefly".into()));
        assert_eq!(parse_command("what does this mean"), VoiceCommand::Explain("what does this mean".into()));
        assert_eq!(parse_command("what's this about?"), VoiceCommand::Explain("what's this about".into()));
        assert_eq!(parse_command("explain quantum computing"), q("explain quantum computing"));
    }

    #[test]
    fn note() {
        assert_eq!(parse_command("note buy milk"), VoiceCommand::Note("buy milk".into()));
        assert_eq!(parse_command("Note: check the second paper."), VoiceCommand::Note("check the second paper".into()));
        assert_eq!(parse_command("take a note that this is wrong"), VoiceCommand::Note("this is wrong".into()));
        assert_eq!(parse_command("note"), q("note"));
        assert_eq!(parse_command("notes on rust"), q("notes on rust"));
    }

    #[test]
    fn research() {
        assert_eq!(parse_command("research solid state batteries"), VoiceCommand::Research("solid state batteries".into()));
        assert_eq!(parse_command("Um, can you research the Roman Empire, please?"), VoiceCommand::Research("the Roman Empire".into()));
        assert_eq!(parse_command("Research shows coffee is healthy, is that true?"), q("Research shows coffee is healthy, is that true"));
        assert_eq!(parse_command("research is hard"), q("research is hard"));
        assert_eq!(parse_command("research"), q("research"));
        assert_eq!(parse_command("What is the capital of France?"), q("What is the capital of France"));
    }


    #[test]
    fn final_clause_decides() {
        assert_eq!(parse_command("Skip this. Why is the sky blue?"), q("Why is the sky blue"));
        assert_eq!(parse_command("Why is the sky blue? Skip this."), VoiceCommand::SkipSource);
        assert_eq!(parse_command("Next. Thanks."), VoiceCommand::NextSource);
        assert_eq!(parse_command("uh, I mean skip"), VoiceCommand::SkipSource);
        assert_eq!(parse_command("Next. Wait, I mean skip."), VoiceCommand::SkipSource);
        assert_eq!(parse_command("next, uh, skip"), VoiceCommand::SkipSource);
        assert_eq!(parse_command("What is Rust? And why is it fast?"), q("What is Rust? And why is it fast"));
    }

    #[test]
    fn dots_inside_words_do_not_split() {
        assert_eq!(parse_command("research Node.js"), VoiceCommand::Research("Node.js".into()));
        assert_eq!(parse_command("research Python 3.12 performance"), VoiceCommand::Research("Python 3.12 performance".into()));
        assert_eq!(parse_command("Research Node.js. Thanks."), VoiceCommand::Research("Node.js".into()));
    }

    #[test]
    fn hesitations_only_at_clause_start_and_never_in_bodies() {
        assert_eq!(
            parse_command("research how to wait for locks"),
            VoiceCommand::Research("how to wait for locks".into())
        );
        assert_eq!(
            parse_command("research actually useful rust patterns"),
            VoiceCommand::Research("actually useful rust patterns".into())
        );
        assert_eq!(parse_command("note wait for the second paper"), VoiceCommand::Note("wait for the second paper".into()));
        assert_eq!(parse_command("research cats, wait, dogs"), VoiceCommand::Research("cats, wait, dogs".into()));
        assert_eq!(parse_command("wait, research dogs"), VoiceCommand::Research("dogs".into()));
        assert_eq!(parse_command("so I mean it"), q("so I mean it"));
    }

    #[test]
    fn explain_variants_without_target() {
        let e = |s: &str| VoiceCommand::Explain(s.into());
        assert_eq!(parse_command("explain again"), e("explain again"));
        assert_eq!(parse_command("explain more"), e("explain more"));
        assert_eq!(parse_command("explain briefly"), e("explain briefly"));
        assert_eq!(parse_command("explain in simple terms"), e("explain in simple terms"));
        assert_eq!(parse_command("explain this again"), e("explain this again"));
        assert_eq!(parse_command("explain"), q("explain"));
        assert_eq!(parse_command("explain quantum computing"), q("explain quantum computing"));
    }

    #[test]
    fn new_intents() {
        for s in ["open it", "show me this page", "open this source"] {
            assert_eq!(parse_command(s), VoiceCommand::OpenSource, "{s}");
        }
        for s in ["go back", "previous", "previous source", "go to the previous one"] {
            assert_eq!(parse_command(s), VoiceCommand::PreviousSource, "{s}");
        }
        for s in ["where are we", "what's the status", "how many left", "how many sources are left"] {
            assert_eq!(parse_command(s), VoiceCommand::Status, "{s}");
        }
        for s in ["read my highlights", "read the highlights"] {
            assert_eq!(parse_command(s), VoiceCommand::ReadHighlights, "{s}");
        }
        for s in ["say that again", "repeat", "repeat that"] {
            assert_eq!(parse_command(s), VoiceCommand::Repeat, "{s}");
        }
        for s in ["what can I say", "help", "what can you do"] {
            assert_eq!(parse_command(s), VoiceCommand::Help, "{s}");
        }
        assert_eq!(parse_command("cancel"), VoiceCommand::Cancel);
        assert_eq!(parse_command("Never mind."), VoiceCommand::Cancel);
        assert_eq!(parse_command("be quiet"), VoiceCommand::Mute);
        assert_eq!(parse_command("stop talking"), VoiceCommand::Mute);
        assert_eq!(parse_command("you can talk again"), VoiceCommand::Unmute);
        assert_eq!(parse_command("unmute"), VoiceCommand::Unmute);
        // near-misses stay questions / other intents
        assert_eq!(parse_command("open source software licenses"), q("open source software licenses"));
        assert_eq!(parse_command("next"), VoiceCommand::NextSource);
        assert_eq!(parse_command("cancel session"), VoiceCommand::StopResearch);
    }

    #[test]
    fn new_research_phrases() {
        let r = |s: &str| VoiceCommand::Research(s.into());
        assert_eq!(parse_command("find sources on solar panels"), r("solar panels"));
        assert_eq!(parse_command("look up quantum dots"), r("quantum dots"));
        assert_eq!(parse_command("investigate fusion power"), r("fusion power"));
        assert_eq!(parse_command("search rust async"), r("rust async"));
        assert_eq!(parse_command("new search graph databases"), r("graph databases"));
        assert_eq!(parse_command("research tides"), r("tides"));
    }

    #[test]
    fn conversational_routing_matrix() {
        use ResearchState as S;
        let route = |t: &str, st: S| parse_conversational_command(t, st);
        let new_research = [
            "find sources on X", "look up X", "investigate X", "search X", "new search X", "research X",
        ];
        for st in [S::Idle, S::Discovering, S::AwaitingReview, S::Reviewing, S::Completed, S::Failed, S::Cancelled] {
            for t in new_research {
                assert_eq!(route(t, st), VoiceCommand::Research("X".into()), "{t} in {st:?}");
            }
            assert_eq!(route("next", st), VoiceCommand::NextSource);
            assert_eq!(route("help", st), VoiceCommand::Help);
        }
        // why/how + pronoun: explain only with a source to talk about
        assert_eq!(route("why is this important?", S::Reviewing), VoiceCommand::Explain("why is this important".into()));
        assert_eq!(route("why is this important?", S::AwaitingReview), VoiceCommand::Explain("why is this important".into()));
        assert_eq!(route("why is this important?", S::Discovering), VoiceCommand::Research("why is this important".into()));
        assert_eq!(route("why is this important?", S::Idle), q("why is this important"));
        assert_eq!(route("why is this important?", S::Completed), q("why is this important"));
        // no session: why/how without or with nouns starts research
        assert_eq!(route("how does a message queue work?", S::Idle), q("how does a message queue work"));
        assert_eq!(route("how does a message queue work?", S::Completed), q("how does a message queue work"));
        // plain new-topic questions auto-start new research instead of explaining or blocking
        assert_eq!(route("what is the capital of France?", S::Reviewing), q("what is the capital of France"));
        assert_eq!(route("what is the capital of France?", S::Discovering), VoiceCommand::Research("what is the capital of France".into()));
        assert_eq!(route("what is the capital of France?", S::Idle), q("what is the capital of France"));
    }

    #[test]
    fn wav_header() {
        let w = encode_wav(&[1, -1, 256], 16_000);
        assert_eq!(w.len(), 44 + 6);
        assert_eq!(&w[0..4], b"RIFF");
        assert_eq!(u32::from_le_bytes(w[4..8].try_into().unwrap()), 36 + 6);
        assert_eq!(&w[8..16], b"WAVEfmt ");
        assert_eq!(u32::from_le_bytes(w[16..20].try_into().unwrap()), 16);
        assert_eq!(u16::from_le_bytes(w[20..22].try_into().unwrap()), 1);
        assert_eq!(u16::from_le_bytes(w[22..24].try_into().unwrap()), 1);
        assert_eq!(u32::from_le_bytes(w[24..28].try_into().unwrap()), 16_000);
        assert_eq!(u32::from_le_bytes(w[28..32].try_into().unwrap()), 32_000);
        assert_eq!(u16::from_le_bytes(w[32..34].try_into().unwrap()), 2);
        assert_eq!(u16::from_le_bytes(w[34..36].try_into().unwrap()), 16);
        assert_eq!(&w[36..40], b"data");
        assert_eq!(u32::from_le_bytes(w[40..44].try_into().unwrap()), 6);
        assert_eq!(i16::from_le_bytes(w[46..48].try_into().unwrap()), -1);
        assert_eq!(encode_wav(&[], 8000).len(), 44);
    }

    #[test]
    fn resampler() {
        assert!(resample_linear(&[], 48_000, 16_000).is_empty());
        assert_eq!(resample_linear(&[0.5, 0.25], 16_000, 16_000), vec![0.5, 0.25]);
        let down = resample_linear(&vec![0.5; 4800], 48_000, 16_000);
        assert_eq!(down.len(), 1600);
        assert!(down.iter().all(|s| (*s - 0.5).abs() < 1e-6));
        let ramp: Vec<f32> = (0..8).map(|i| i as f32).collect();
        assert_eq!(resample_linear(&ramp, 16_000, 8_000), vec![0.0, 2.0, 4.0, 6.0]);
        let up = resample_linear(&[0.0, 1.0], 8_000, 16_000);
        assert_eq!(up, vec![0.0, 0.5, 1.0, 1.0]);
    }

    #[test]
    fn pcm_clamps() {
        assert_eq!(to_i16(&[0.0, 2.0, -2.0, 0.5]), vec![0, 32767, -32767, 16384]);
    }

    /// Feed `level` for `ms` in 50 ms frames starting at `*t`; return first verdict with its time.
    fn feed(d: &mut SilenceDetector, t: &mut u64, level: f32, ms: u64) -> Option<(SilenceVerdict, u64)> {
        for _ in 0..ms / 50 {
            *t += 50;
            if let Some(v) = d.sample(level, *t) {
                return Some((v, *t));
            }
        }
        None
    }

    #[test]
    fn silence_speech_end() {
        let mut d = SilenceDetector::new(0, SilenceConfig::default());
        let mut t = 0;
        assert_eq!(feed(&mut d, &mut t, 0.002, 500), None);
        assert_eq!(feed(&mut d, &mut t, 0.1, 1000), None);
        let (v, at) = feed(&mut d, &mut t, 0.002, 3000).expect("verdict");
        assert_eq!(v, SilenceVerdict::SpeechEnd);
        assert_eq!(at, 2550);
    }

    #[test]
    fn silence_no_speech() {
        let mut d = SilenceDetector::new(0, SilenceConfig::default());
        let mut t = 0;
        let (v, _) = feed(&mut d, &mut t, 0.002, 10_000).expect("verdict");
        assert_eq!(v, SilenceVerdict::NoSpeech);
    }

    #[test]
    fn silence_rejects_click_and_zero_meter() {
        let mut d = SilenceDetector::new(0, SilenceConfig::default());
        let mut t = 0;
        assert_eq!(feed(&mut d, &mut t, 0.0, 3000), None);
        feed(&mut d, &mut t, 0.002, 100);
        // 100 ms voiced burst is below min_speech_ms (150)
        assert_eq!(feed(&mut d, &mut t, 0.2, 100), None);
        let (v, _) = feed(&mut d, &mut t, 0.002, 10_000).expect("verdict");
        assert_eq!(v, SilenceVerdict::NoSpeech);
    }

    #[test]
    fn silence_max_duration() {
        let mut d = SilenceDetector::new(0, SilenceConfig::default());
        let mut t = 0;
        let (v, at) = feed(&mut d, &mut t, 0.1, 40_000).expect("verdict");
        assert_eq!(v, SilenceVerdict::MaxDuration);
        assert_eq!(at, 30_000);
    }

    #[test]
    fn silence_pause_within_speech_resets() {
        let mut d = SilenceDetector::new(0, SilenceConfig::default());
        let mut t = 0;
        feed(&mut d, &mut t, 0.1, 500);
        assert_eq!(feed(&mut d, &mut t, 0.002, 800), None);
        assert_eq!(feed(&mut d, &mut t, 0.1, 500), None);
        assert!(feed(&mut d, &mut t, 0.002, 2000).is_some());
    }

    #[test]
    fn smoothing_attack_release_bounded() {
        let mut s = LevelSmoother::new(6.0);
        let a = s.update(0.1, [0.1, 0.0, 0.0]);
        assert!(a.level > 0.0 && a.level <= 1.0);
        let b = s.update(0.1, [0.1, 0.0, 0.0]);
        assert!(b.level > a.level, "rises toward target");
        let peak = s.update(10.0, [10.0; 3]);
        assert!(peak.level <= 1.0 && peak.bands.iter().all(|b| (0.0..=1.0).contains(b)));
        let r1 = s.update(0.0, [0.0; 3]);
        let r2 = s.update(0.0, [0.0; 3]);
        assert!(r1.level < peak.level && r2.level < r1.level && r2.level > 0.0, "slow release");
        // release is slower than attack
        assert!(peak.level - r1.level < 0.2 * 1.0 + 0.2);
    }

    #[test]
    fn band_analyzer_splits_by_frequency() {
        let rate = 16_000;
        let tone = |f: f32| -> Vec<f32> {
            (0..800).map(|i| (2.0 * std::f32::consts::PI * f * i as f32 / rate as f32).sin() * 0.5).collect()
        };
        let (_, low) = BandAnalyzer::new(rate).process(&tone(100.0));
        let (_, high) = BandAnalyzer::new(rate).process(&tone(6000.0));
        assert!(low[0] > low[2]);
        assert!(high[2] > high[0]);
    }

    #[test]
    fn error_message_parsing() {
        assert_eq!(error_message(503, r#"{"code":"X","message":"down"}"#), "down (X, HTTP 503)");
        assert_eq!(error_message(500, "not json"), "HTTP 500");
    }

    #[test]
    fn audio_tags_stripped() {
        assert_eq!(strip_audio_tags("(noise) hello [music] world"), "hello world");
        assert_eq!(strip_audio_tags("keep (this 1)"), "keep (this 1)");
    }

    #[test]
    fn conversational_and_self_corrected_commands() {
        assert_eq!(
            parse_command("Move on to the next queue. Uh, move on to the next page. I read this page."),
            VoiceCommand::NextSource
        );
        assert_eq!(
            parse_command("Highlight this. Wait, actually skip this."),
            VoiceCommand::SkipSource
        );
        assert_eq!(
            parse_command("Skip this, I mean save highlight."),
            VoiceCommand::SaveHighlight
        );
        assert_eq!(parse_command("next in queue"), VoiceCommand::NextSource);
        assert_eq!(parse_command("go to the next tab"), VoiceCommand::NextSource);
        assert_eq!(parse_command("move to next website"), VoiceCommand::NextSource);
        assert_eq!(parse_command("done with this paper"), VoiceCommand::NextSource);
        assert_eq!(parse_command("finished reading"), VoiceCommand::NextSource);
        assert_eq!(parse_command("continue"), VoiceCommand::NextSource);

        assert_eq!(parse_command("skip this"), VoiceCommand::SkipSource);
        assert_eq!(parse_command("pass"), VoiceCommand::SkipSource);
        assert_eq!(parse_command("not relevant"), VoiceCommand::SkipSource);
        assert_eq!(parse_command("ignore this"), VoiceCommand::SkipSource);

        assert_eq!(parse_command("highlight this"), VoiceCommand::SaveHighlight);
        assert_eq!(parse_command("save quote"), VoiceCommand::SaveHighlight);
        assert_eq!(parse_command("bookmark this"), VoiceCommand::SaveHighlight);
        assert_eq!(parse_command("capture this"), VoiceCommand::SaveHighlight);

        assert_eq!(parse_command("add note check the citations"), VoiceCommand::Note("check the citations".into()));
        assert_eq!(parse_command("write down that the sample size is small"), VoiceCommand::Note("the sample size is small".into()));

        assert_eq!(parse_command("abort"), VoiceCommand::StopResearch);
        assert_eq!(parse_command("cancel research"), VoiceCommand::StopResearch);

        assert_eq!(
            parse_command("summarize this page"),
            VoiceCommand::Explain("summarize this page".into())
        );
        assert_eq!(
            parse_command("what is this"),
            VoiceCommand::Explain("what is this".into())
        );
        assert_eq!(
            parse_command("tell me about this document"),
            VoiceCommand::Explain("tell me about this document".into())
        );
    }

    #[test]
    fn conversational_command_respects_session_state() {
        use ResearchState as S;
        assert_eq!(
            parse_conversational_command("why does this battery degrade faster?", S::Idle),
            q("why does this battery degrade faster")
        );
        assert_eq!(parse_conversational_command("explain quantum computing", S::Idle), q("explain quantum computing"));
        assert_eq!(
            parse_conversational_command("explain quantum computing", S::Reviewing),
            VoiceCommand::Explain("explain quantum computing".into())
        );
        assert_eq!(
            parse_conversational_command("how does that work?", S::Reviewing),
            VoiceCommand::Explain("how does that work".into())
        );
        assert_eq!(
            parse_conversational_command("what did we find?", S::AwaitingReview),
            VoiceCommand::Explain("what did we find".into())
        );
        assert_eq!(
            parse_conversational_command("compare these", S::Reviewing),
            VoiceCommand::Explain("compare these".into())
        );
        assert_eq!(
            parse_conversational_command("Quantum computing breakthroughs", S::Reviewing),
            q("Quantum computing breakthroughs")
        );
        assert_eq!(
            parse_conversational_command("Best coffee shops in Tokyo", S::Reviewing),
            q("Best coffee shops in Tokyo")
        );
        assert_eq!(
            parse_conversational_command("Who won the 2024 NBA Finals?", S::AwaitingReview),
            q("Who won the 2024 NBA Finals")
        );
        assert_eq!(
            parse_conversational_command("Tell me about Messi", S::Reviewing),
            q("Tell me about Messi")
        );
        assert_eq!(
            parse_conversational_command("are you done?", S::Discovering),
            VoiceCommand::StillSearching
        );
        assert_eq!(
            parse_conversational_command("still searching?", S::Discovering),
            VoiceCommand::StillSearching
        );
        assert_eq!(
            parse_conversational_command("how long will this take?", S::Discovering),
            VoiceCommand::StillSearching
        );
        assert_eq!(
            parse_conversational_command("Best coffee shops in Tokyo", S::Discovering),
            VoiceCommand::Research("Best coffee shops in Tokyo".into())
        );
        assert_eq!(
            parse_conversational_command("search for solid state batteries", S::Reviewing),
            VoiceCommand::Research("solid state batteries".into())
        );
        assert_eq!(parse_conversational_command("skip this", S::Reviewing), VoiceCommand::SkipSource);
    }

    #[test]
    fn clipboard_and_export_commands() {
        for t in ["copy", "copy summary", "copy to clipboard", "copy report", "copy notes"] {
            assert_eq!(parse_command(t), VoiceCommand::CopySummary, "{t}");
        }
        for t in ["copy highlights", "copy quotes", "copy all highlights"] {
            assert_eq!(parse_command(t), VoiceCommand::CopyHighlights, "{t}");
        }
        for t in [
            "paste highlight",
            "save clipboard",
            "highlight clipboard",
            "add highlight from clipboard",
        ] {
            assert_eq!(parse_command(t), VoiceCommand::PasteHighlight, "{t}");
        }
        for t in ["export docx", "export word", "export as word", "save docx", "save word doc"] {
            assert_eq!(parse_command(t), VoiceCommand::ExportDocx, "{t}");
        }
        for t in ["export markdown", "export md", "export"] {
            assert_eq!(parse_command(t), VoiceCommand::ExportMarkdown, "{t}");
        }
        assert_eq!(
            parse_conversational_command("export word", ResearchState::Reviewing),
            VoiceCommand::ExportDocx
        );
        assert_eq!(
            parse_conversational_command("copy highlights", ResearchState::Reviewing),
            VoiceCommand::CopyHighlights
        );
    }

    #[test]
    fn quick_conversational_commands_and_targets() {
        assert_eq!(
            parse_command("highlight the paragraph about pricing tiers"),
            VoiceCommand::HighlightMatch("pricing tiers".into())
        );
        assert_eq!(
            parse_command("can you save the section that talks about battery life"),
            VoiceCommand::HighlightMatch("battery life".into())
        );
        assert_eq!(
            parse_command("quote the part mentioning latency"),
            VoiceCommand::HighlightMatch("latency".into())
        );
        assert_eq!(
            parse_command("highlight paragraph 2"),
            VoiceCommand::HighlightMatch("paragraph 2".into())
        );
        assert_eq!(
            parse_command("save the second paragraph"),
            VoiceCommand::HighlightMatch("second paragraph".into())
        );
        assert_eq!(
            parse_command("Yeah please highlight the paragraph about API pricing for me"),
            VoiceCommand::HighlightMatch("API pricing".into())
        );

        assert_eq!(
            parse_command("open source 2"),
            VoiceCommand::OpenSourceTarget("source 2".into())
        );
        assert_eq!(
            parse_command("open the second source"),
            VoiceCommand::OpenSourceTarget("second source".into())
        );
        assert_eq!(
            parse_command("open the Forbes article"),
            VoiceCommand::OpenSourceTarget("Forbes article".into())
        );
        assert_eq!(parse_command("open source"), VoiceCommand::OpenSource);

        assert_eq!(
            parse_command("go to source 3"),
            VoiceCommand::JumpToSource("source 3".into())
        );
        assert_eq!(
            parse_command("jump to the second source"),
            VoiceCommand::JumpToSource("second source".into())
        );
        assert_eq!(
            parse_command("switch to the Verge article"),
            VoiceCommand::JumpToSource("Verge article".into())
        );
        assert_eq!(parse_command("go to the next source"), VoiceCommand::NextSource);

        assert_eq!(
            parse_command("skip source 2"),
            VoiceCommand::SkipSourceTarget("source 2".into())
        );
        assert_eq!(
            parse_command("drop the second result"),
            VoiceCommand::SkipSourceTarget("second result".into())
        );
        assert_eq!(
            parse_command("remove the Forbes source"),
            VoiceCommand::SkipSourceTarget("Forbes source".into())
        );
        assert_eq!(parse_command("skip this source"), VoiceCommand::SkipSource);

        assert_eq!(parse_command("read my notes"), VoiceCommand::ReadNotes);
        assert_eq!(parse_command("what notes did I take?"), VoiceCommand::ReadNotes);
        assert_eq!(parse_command("show notes"), VoiceCommand::ReadNotes);

        assert_eq!(parse_command("check validation"), VoiceCommand::ReadValidation);
        assert_eq!(parse_command("is this verified?"), VoiceCommand::ReadValidation);
        assert_eq!(parse_command("any contradictions or issues?"), VoiceCommand::ReadValidation);
        assert_eq!(parse_command("validation status"), VoiceCommand::ReadValidation);

        assert_eq!(parse_command("show history"), VoiceCommand::ToggleHistory);
        assert_eq!(parse_command("open past sessions"), VoiceCommand::ToggleHistory);
        assert_eq!(parse_command("previous sessions"), VoiceCommand::ToggleHistory);

        assert_eq!(parse_command("turn on hands-free"), VoiceCommand::SetHandsFree(true));
        assert_eq!(parse_command("enable conversation mode"), VoiceCommand::SetHandsFree(true));
        assert_eq!(parse_command("turn off hands-free"), VoiceCommand::SetHandsFree(false));
        assert_eq!(parse_command("disable hands-free"), VoiceCommand::SetHandsFree(false));

        assert_eq!(parse_command("summarize everything"), VoiceCommand::SummarizeSession);
        assert_eq!(parse_command("summarize my highlights"), VoiceCommand::SummarizeSession);
        assert_eq!(parse_command("what did we find so far?"), VoiceCommand::SummarizeSession);

        assert_eq!(
            parse_conversational_command(
                "Okay wait, yeah please highlight the paragraph about API pricing for me.",
                ResearchState::Reviewing
            ),
            VoiceCommand::HighlightMatch("API pricing".into())
        );
    }

    #[test]
    fn error_message_handles_429_and_503() {
        let msg_429 = error_message(429, r#"{"message":"Rate limited"}"#);
        assert!(msg_429.contains("Rate limited") || msg_429.contains("429"));
        let msg_503 = error_message(503, r#"{"message":"Service unavailable"}"#);
        assert!(msg_503.contains("Service unavailable") || msg_503.contains("503"));
    }

    #[test]
    fn silence_detector_zero_meter_and_no_speech_edge_cases() {
        let mut d = SilenceDetector::new(0, SilenceConfig::default());
        let mut t = 0;
        assert_eq!(feed(&mut d, &mut t, 0.0, 2000), None);
        let (verdict, _) = feed(&mut d, &mut t, 0.0, 10_000).expect("no-speech verdict");
        assert_eq!(verdict, SilenceVerdict::NoSpeech);
    }

    #[test]
    fn temp_audio_guard_cleans_file_and_retry_exits_when_cancelled() {
        let path = std::env::temp_dir().join(format!("dice-tts-guard-test-{}.mp3", std::process::id()));
        std::fs::write(&path, b"test").unwrap();
        assert!(path.exists());
        {
            let _guard = TempAudioGuard(path.clone());
        }
        assert!(!path.exists());

        let res = open_sink_with_retry(&|| false);
        assert!(matches!(res, Ok(None)));
    }

    #[test]
    fn focused_tab_analysis_routes_to_explain_in_idle_and_reviewing() {
        for phrase in [
            "analyse tab",
            "analyze tab",
            "scan tab",
            "inspect this tab",
            "analyse this tab",
            "analyze the current browser tab",
            "look at this tab",
        ] {
            assert_eq!(
                parse_conversational_command(phrase, ResearchState::Idle),
                VoiceCommand::AnalyseTab,
                "expected AnalyseTab in Idle for {phrase:?}"
            );
            assert_eq!(
                parse_conversational_command(phrase, ResearchState::Reviewing),
                VoiceCommand::AnalyseTab,
                "expected AnalyseTab in Reviewing for {phrase:?}"
            );
        }
        assert!(matches!(
            parse_conversational_command("summarize this page", ResearchState::Idle),
            VoiceCommand::Explain(_)
        ));
    }
}
