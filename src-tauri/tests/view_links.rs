// SPDX-License-Identifier: Apache-2.0
//! Shared links, the desktop shell's side: `coperceive_desktop::view_link` on the vectors of
//! `tests/fixtures/view_location/links.json`, which `web/src/viewer/viewLink.test.ts` and
//! `tests/test_view_link_fixture.py` read too. Every accepted link gives exactly its place
//! and its own query back; every refused link is refused with the word that goes to the
//! log; no row can be removed unseen; and no text makes the reader panic. Then the way to
//! the main window: one hand-over of the operating system becomes one delivery and, for a
//! refusal, one fixed line for the log; the delivery waits until it is taken once; only a
//! link that was read brings the main window forward.

use coperceive_desktop::view_link::{
    deliver, parse, receive, Delivery, Pending, Refusal, Taken, ViewLink, COLOR_BY, MAX_LINK_BYTES,
    MAX_TIME_US, PREFIX, VIEWPOINTS,
};
use serde_json::{json, Value};

const VECTORS: &str = include_str!("../../tests/fixtures/view_location/links.json");

fn rows(list: &str) -> Vec<Value> {
    let document: Value = serde_json::from_str(VECTORS).expect("links.json is JSON");
    document[list].as_array().expect("a list of rows").clone()
}

fn text(row: &Value, key: &str) -> Option<String> {
    row.get(key)
        .map(|value| value.as_str().expect("a string").to_owned())
}

/// The rows of each list, counted: in all, and the refused ones for each word.
const ACCEPTED_ROWS: usize = 32;
const REFUSED_ROWS: [(&str, usize); 9] = [
    ("characters", 25),
    ("key_order", 6),
    ("no_scene", 3),
    ("not_a_link", 17),
    ("repeated_key", 5),
    ("shape", 6),
    ("too_long", 3),
    ("unknown_key", 18),
    ("value", 72),
];

/// A row that is removed from the file fails here, in the web test and in the Python test:
/// each holds its own numbers, and all three hold the file's `counts` table.
#[test]
fn no_row_of_the_vectors_is_missing() {
    let document: Value = serde_json::from_str(VECTORS).expect("links.json is JSON");
    assert_eq!(rows("accepted").len(), ACCEPTED_ROWS);
    assert_eq!(document["counts"]["accepted"], json!(ACCEPTED_ROWS));
    let refused = rows("refused");
    assert_eq!(refused.len(), 155);
    let table = document["counts"]["refused"]
        .as_object()
        .expect("a table of counts");
    assert_eq!(table.len(), REFUSED_ROWS.len());
    for (word, count) in REFUSED_ROWS {
        let found = refused.iter().filter(|row| row["reason"] == word).count();
        assert_eq!(found, count, "rows refused as {word}");
        assert_eq!(table[word], json!(count), "the table's count for {word}");
    }
}

#[test]
fn every_accepted_link_names_its_place_and_gives_its_own_query_back() {
    for row in rows("accepted") {
        let link = text(&row, "link").expect("a link");
        let place = &row["place"];
        let expected = ViewLink {
            scene: text(place, "scene").expect("every place names a scene"),
            time_us: place
                .get("time_us")
                .map(|time| time.as_u64().expect("a whole number")),
            predictions: text(place, "predictions"),
            output: text(place, "output"),
            compare: text(place, "compare"),
            viewpoint: text(place, "viewpoint"),
            color_by: text(place, "color_by"),
            camera: text(place, "camera"),
        };
        let read = parse(&link).unwrap_or_else(|why| panic!("{link:?} was refused: {why:?}"));
        assert_eq!(read, expected, "{link:?}");
        assert_eq!(format!("{PREFIX}{}", read.query()), link);
    }
}

#[test]
fn every_refused_link_is_refused_with_its_word_for_the_log() {
    for row in rows("refused") {
        let link = text(&row, "link").expect("a link");
        let reason = text(&row, "reason").expect("a reason");
        match parse(&link) {
            Ok(place) => panic!("{link:?} was read as {place:?}"),
            Err(why) => assert_eq!(why.code(), reason, "{link:?}"),
        }
    }
}

#[test]
fn the_words_for_the_log_are_fixed_and_each_has_a_row() {
    let all = [
        (Refusal::TooLong, "too_long"),
        (Refusal::NotALink, "not_a_link"),
        (Refusal::Characters, "characters"),
        (Refusal::Shape, "shape"),
        (Refusal::UnknownKey, "unknown_key"),
        (Refusal::RepeatedKey, "repeated_key"),
        (Refusal::KeyOrder, "key_order"),
        (Refusal::Value, "value"),
        (Refusal::NoScene, "no_scene"),
    ];
    let refused = rows("refused");
    for (why, word) in all {
        assert_eq!(why.code(), word);
        assert!(
            refused.iter().any(|row| row["reason"] == word),
            "no refused row for {word}"
        );
    }
    // The one reason that is about the hand-over and not about a link's text.
    assert_eq!(Refusal::NotOne.code(), "not_one_link");
}

#[test]
fn the_limits_are_those_of_the_viewer() {
    assert_eq!(PREFIX, "coperceive://open?");
    assert_eq!(MAX_LINK_BYTES, 512);
    assert_eq!(MAX_TIME_US, (1 << 53) - 1);
    let at_limit = format!("{PREFIX}scene=a&time_us={MAX_TIME_US}");
    assert_eq!(
        parse(&at_limit).map(|place| place.time_us),
        Ok(Some(MAX_TIME_US))
    );
    let over = format!("{PREFIX}scene=a&time_us={}", MAX_TIME_US + 1);
    assert_eq!(parse(&over), Err(Refusal::Value));
    // The length of the whole link is checked before anything is decoded.
    let wide = "%F0%9F%98%80".repeat(127);
    assert_eq!(
        parse(&format!("{PREFIX}scene={wide}")),
        Err(Refusal::TooLong)
    );
}

#[test]
fn one_hand_over_is_one_link_or_nothing_is_opened() {
    let link = "coperceive://open?scene=Town03-000&time_us=200000";
    let read = deliver(&[link]).expect("one link that is read");
    assert_eq!(
        (read.scene.as_str(), read.time_us),
        ("Town03-000", Some(200_000))
    );
    assert_eq!(deliver(&[]), Err(Refusal::NotOne));
    assert_eq!(deliver(&[link, link]), Err(Refusal::NotOne));
    assert_eq!(
        deliver(&[link, "coperceive://open?scene=b"]),
        Err(Refusal::NotOne)
    );
    assert_eq!(
        deliver(&["coperceive://open?scene=a&view=chase"]),
        Err(Refusal::UnknownKey)
    );
    assert_eq!(deliver(&["/etc/hosts"]), Err(Refusal::NotALink));
}

/// The ten lines a refusal can leave in the log, written out: nothing else is ever logged.
const LOG_LINES: [&str; 10] = [
    "[view-link] a link was not opened: too_long",
    "[view-link] a link was not opened: not_a_link",
    "[view-link] a link was not opened: characters",
    "[view-link] a link was not opened: shape",
    "[view-link] a link was not opened: unknown_key",
    "[view-link] a link was not opened: repeated_key",
    "[view-link] a link was not opened: key_order",
    "[view-link] a link was not opened: value",
    "[view-link] a link was not opened: no_scene",
    "[view-link] a link was not opened: not_one_link",
];

#[test]
fn a_hand_over_becomes_a_query_or_a_refusal_with_a_fixed_line_for_the_log() {
    for row in rows("accepted") {
        let link = text(&row, "link").expect("a link");
        let query = link[PREFIX.len()..].to_string();
        let read = receive(&[link.as_str()]);
        assert_eq!(read, (Delivery::Open { query }, None));
    }
    let mut lines_seen = Vec::new();
    for row in rows("refused") {
        let link = text(&row, "link").expect("a link");
        let reason = text(&row, "reason").expect("a reason");
        let (delivery, line) = receive(&[link.as_str()]);
        assert_eq!(delivery, Delivery::Refused, "{link:?}");
        let line = line.expect("a refusal has a line for the log");
        let expected = format!("[view-link] a link was not opened: {reason}");
        assert_eq!(line, expected);
        // The line is one of the fixed ten, so it holds nothing of the link's text.
        assert!(LOG_LINES.contains(&line.as_str()), "{line:?}");
        lines_seen.push(line);
    }
    let link = "coperceive://open?scene=Town03-000";
    let none: [&str; 0] = [];
    let not_one: [&[&str]; 3] = [&none, &[link, link], &[link, "/etc/hosts"]];
    for urls in not_one {
        let (delivery, line) = receive(urls);
        assert_eq!(delivery, Delivery::Refused);
        assert_eq!(line.as_deref(), Some(LOG_LINES[9]));
        lines_seen.push(LOG_LINES[9].to_string());
    }
    for line in LOG_LINES {
        assert!(
            lines_seen.iter().any(|seen| seen == line),
            "{line} never seen"
        );
    }
}

#[test]
fn the_main_window_gets_the_query_or_the_bare_fact_of_a_refusal() {
    let open = Delivery::Open {
        query: "scene=Town03-000&time_us=200000".to_string(),
    };
    assert_eq!(
        serde_json::to_value(&open).expect("serialises"),
        json!({"kind": "open", "query": "scene=Town03-000&time_us=200000"})
    );
    // Nothing of a refused link travels on: no text, no reason.
    assert_eq!(
        serde_json::to_value(Delivery::Refused).expect("serialises"),
        json!({"kind": "refused"})
    );
    // With it travels one fact about the app, not about the link: a viewer window is open.
    let taken = Taken {
        delivery: open,
        scene_open: true,
    };
    assert_eq!(
        serde_json::to_value(&taken).expect("serialises"),
        json!({
            "delivery": {"kind": "open", "query": "scene=Town03-000&time_us=200000"},
            "scene_open": true
        })
    );
}

#[test]
fn a_delivery_waits_until_it_is_taken_once_and_a_newer_one_replaces_it() {
    let pending = Pending::default();
    assert!(!pending.arrived());
    assert_eq!(pending.take(), None);
    pending.put(Delivery::Refused);
    assert!(pending.arrived());
    pending.put(Delivery::Open {
        query: "scene=a".to_string(),
    });
    assert_eq!(
        pending.take(),
        Some(Delivery::Open {
            query: "scene=a".to_string(),
        })
    );
    assert_eq!(pending.take(), None);
    // Taken or not, a link did come: the app does not reopen its last session over it.
    assert!(pending.arrived());
}

#[test]
fn a_refused_link_brings_no_window_forward_and_the_event_says_only_its_kind() {
    // What `receive_view_links` in main.rs does with the main window: it is shown,
    // unminimised and focused only for a link that was read. The event that follows says
    // `open` or `refused` and nothing of the link.
    for row in rows("refused") {
        let link = text(&row, "link").expect("a link");
        let (delivery, _) = receive(&[link.as_str()]);
        assert!(!delivery.brings_main_window_forward(), "{link:?}");
        assert_eq!(delivery.kind(), "refused");
    }
    let none: [&str; 0] = [];
    let (nothing, _) = receive(&none);
    assert!(!nothing.brings_main_window_forward());
    assert_eq!(nothing.kind(), "refused");
    for row in rows("accepted") {
        let link = text(&row, "link").expect("a link");
        let (delivery, _) = receive(&[link.as_str()]);
        assert!(delivery.brings_main_window_forward(), "{link:?}");
        assert_eq!(delivery.kind(), "open");
    }
}

#[test]
fn the_viewpoints_and_colourings_are_the_viewers_and_a_camera_needs_the_camera_viewpoint() {
    assert_eq!(VIEWPOINTS, ["orbit", "bird", "chase", "drone", "camera"]);
    assert_eq!(COLOR_BY, ["agent", "class", "seen"]);
    for viewpoint in VIEWPOINTS {
        for color_by in COLOR_BY {
            let link = format!("{PREFIX}scene=a&viewpoint={viewpoint}&color_by={color_by}");
            let place = parse(&link).unwrap_or_else(|why| panic!("{link:?}: {why:?}"));
            assert_eq!(place.viewpoint.as_deref(), Some(viewpoint));
            assert_eq!(place.color_by.as_deref(), Some(color_by));
            assert_eq!(format!("{PREFIX}{}", place.query()), link);
            let camera = format!("{link}&camera=vehicle%2Fcam_front");
            let read = parse(&camera);
            if viewpoint == "camera" {
                let read = read.expect("a camera for the Camera viewpoint");
                assert_eq!(read.camera.as_deref(), Some("vehicle/cam_front"));
            } else {
                assert_eq!(read, Err(Refusal::Value), "{camera:?}");
            }
        }
    }
    // A link of the first part, without these keys, is read as before.
    let old = parse("coperceive://open?scene=a&time_us=5").expect("a link of part one");
    assert_eq!(
        (old.viewpoint, old.color_by, old.camera),
        (None, None, None)
    );
}

/// A fixed pseudo-random sequence: the same on every machine.
struct Sequence(u64);

impl Sequence {
    fn next(&mut self, bound: usize) -> usize {
        self.0 = (self.0.wrapping_mul(1_103_515_245).wrapping_add(12_345)) % 2_147_483_648;
        (self.0 % bound as u64) as usize
    }
}

#[test]
fn no_text_makes_the_reader_panic_and_what_it_reads_is_always_in_the_one_form() {
    let words = [
        "scene time_us predictions output compare view open coperceive :// ? = & # % + | / \\",
        ". .. - _ ~ 0 7 9 e x a Z %2F %00 %E5 %9C %BA %7C %7c %zz %4 @ : 9007199254740991",
        "9007199254740992 \u{e9} \u{573a} \u{1f600}",
    ];
    let mut pieces: Vec<&str> = words.iter().flat_map(|line| line.split(' ')).collect();
    pieces.extend([PREFIX, " ", "\n", "\0"]);
    let mut sequence = Sequence(20_261_222);
    let mut read = 0;
    for round in 0..20_000 {
        let mut link = String::new();
        // Three rounds in four start as a link does, and a third of those with a scene, so
        // that the reader gets past its first checks and some of the text is a link.
        if round % 4 != 0 {
            link.push_str(PREFIX);
            link.push_str(if round % 3 == 0 { "scene=a" } else { "" });
        }
        for _ in 0..1 + sequence.next(12) {
            link.push_str(pieces[sequence.next(pieces.len())]);
        }
        if let Ok(place) = parse(&link) {
            read += 1;
            assert_eq!(format!("{PREFIX}{}", place.query()), link);
            assert!(link.len() <= MAX_LINK_BYTES && link.is_ascii());
            assert!(!place.scene.is_empty());
        }
    }
    assert!(
        read >= 20,
        "the sequence built only {read} links that are read"
    );
    // Long and odd text.
    for link in [
        "%".repeat(100_000),
        format!("{PREFIX}{}", "scene=a&".repeat(10_000)),
        format!("{PREFIX}scene={}", "%F0".repeat(100)),
        "\u{0}".repeat(600),
        "\u{1f600}".repeat(200),
    ] {
        assert!(parse(&link).is_err());
    }
}
