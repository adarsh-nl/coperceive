// SPDX-License-Identifier: Apache-2.0
//! What each window may ask the desktop shell to do, pinned.
//!
//! The job notifications (Settings → "Notify me when a cluster job finishes") need three
//! commands of the notification plugin in the main window and none in the viewer window.
//! A later change that widens either list, that turns on another capability in the app's
//! configuration, or that adds a capability file, fails here and has to be made on purpose.

use serde_json::Value;

const MAIN: &str = include_str!("../capabilities/default.json");
const VIEWER: &str = include_str!("../capabilities/viewer-window.json");
const CONFIG: &str = include_str!("../tauri.conf.json");

fn capability(text: &str) -> Value {
    serde_json::from_str(text).expect("the capability file is JSON")
}

fn strings(value: &Value) -> Vec<String> {
    value
        .as_array()
        .expect("a JSON array")
        .iter()
        .map(|item| item.as_str().expect("a plain string entry").to_owned())
        .collect()
}

#[test]
fn the_main_window_may_check_ask_and_send_and_nothing_else_of_the_plugin() {
    let main = capability(MAIN);
    assert_eq!(strings(&main["windows"]), ["main"]);
    assert!(
        main.get("remote").is_none(),
        "the main capability is for the app's own page only"
    );
    assert_eq!(
        strings(&main["permissions"]),
        [
            "core:default",
            "dialog:default",
            "updater:default",
            "core:window:allow-start-dragging",
            "core:window:allow-internal-toggle-maximize",
            "notification:allow-is-permission-granted",
            "notification:allow-request-permission",
            "notification:allow-notify",
        ]
    );
}

#[test]
fn the_viewer_window_gets_no_notification_command() {
    let viewer = capability(VIEWER);
    assert_eq!(strings(&viewer["windows"]), ["viewer"]);
    assert_eq!(
        strings(&viewer["permissions"]),
        [
            "core:window:allow-start-dragging",
            "core:window:allow-internal-toggle-maximize",
            "viewer-bridge:default",
        ]
    );
}

/// The configuration turns capabilities on by identifier. With the list pinned to the two
/// files read above, a third capability file, or a capability written into the
/// configuration itself, cannot give a window a notification command unnoticed.
#[test]
fn the_app_turns_on_exactly_the_two_capabilities_pinned_here() {
    let config = capability(CONFIG);
    // `strings` refuses an entry that is not a plain identifier, so also an inline capability.
    assert_eq!(
        strings(&config["app"]["security"]["capabilities"]),
        ["default", "viewer-window"]
    );
    assert_eq!(capability(MAIN)["identifier"], "default");
    assert_eq!(capability(VIEWER)["identifier"], "viewer-window");
    assert!(
        !strings(&capability(VIEWER)["permissions"])
            .iter()
            .any(|name| name.starts_with("notification:")),
        "the viewer window gets nothing of the notification plugin"
    );
}

/// The capabilities folder holds the two files read above and no other. The configuration
/// names the capabilities it turns on, and with an empty or missing list every file in the
/// folder would count, so a new file there has to be added to this test on purpose.
#[test]
fn the_capabilities_folder_holds_only_the_two_files_pinned_here() {
    let folder = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("capabilities");
    let mut names: Vec<String> = std::fs::read_dir(&folder)
        .expect("the capabilities folder can be listed")
        .map(|entry| {
            entry
                .expect("a readable folder entry")
                .file_name()
                .to_string_lossy()
                .into_owned()
        })
        .collect();
    names.sort();
    assert_eq!(names, ["default.json", "viewer-window.json"]);
}

#[test]
fn no_capability_takes_the_whole_plugin() {
    for text in [MAIN, VIEWER] {
        let permissions = strings(&capability(text)["permissions"]);
        assert!(
            !permissions
                .iter()
                .any(|name| name == "notification:default"),
            "notification:default also allows listeners, action types and removal"
        );
    }
}
