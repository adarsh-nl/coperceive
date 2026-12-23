// SPDX-License-Identifier: Apache-2.0
//! Shared links (`coperceive://open?…`): what is registered, and what no window may do.
//!
//! The desktop shell reads a link itself and hands the main window only the result, so no
//! window needs a command of the deep-link plugin. Its commands could read the raw link
//! (`get_current`) and change which program the operating system starts for a scheme
//! (`register`, `unregister`). This file pins that: one scheme, registered through the
//! app's configuration, and no `deep-link:` permission in any capability. A change to
//! either fails here and has to be made on purpose. It also pins the one thing the
//! packaging adds for links: the field code on the Linux desktop entry's Exec line.

use serde_json::Value;

const CONFIG: &str = include_str!("../tauri.conf.json");
const MAIN_RS: &str = include_str!("../src/main.rs");

fn json(text: &str) -> Value {
    serde_json::from_str(text).expect("valid JSON")
}

fn strings(value: &Value) -> Vec<String> {
    value
        .as_array()
        .expect("a JSON array")
        .iter()
        .map(|item| item.as_str().expect("a plain string entry").to_owned())
        .collect()
}

/// Every capability file of the app, by file name.
fn capability_files() -> Vec<(String, Value)> {
    let folder = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("capabilities");
    let mut files: Vec<(String, Value)> = std::fs::read_dir(&folder)
        .expect("the capabilities folder can be listed")
        .map(|entry| entry.expect("a readable folder entry").path())
        .map(|path| {
            let name = path
                .file_name()
                .expect("a file name")
                .to_string_lossy()
                .into_owned();
            let text = std::fs::read_to_string(&path).expect("a readable capability file");
            (name, json(&text))
        })
        .collect();
    files.sort_by(|a, b| a.0.cmp(&b.0));
    files
}

#[test]
fn the_app_registers_the_one_scheme_and_nothing_for_web_addresses() {
    let config = json(CONFIG);
    assert_eq!(
        config["plugins"]["deep-link"],
        serde_json::json!({"desktop": {"schemes": ["coperceive"]}}),
        "one scheme for the desktop; no web domain, no second scheme"
    );
}

#[test]
fn no_window_gets_a_command_of_the_deep_link_plugin() {
    let files = capability_files();
    let names: Vec<&str> = files.iter().map(|(name, _)| name.as_str()).collect();
    assert_eq!(names, ["default.json", "viewer-window.json"]);
    for (name, capability) in &files {
        let permissions = &capability["permissions"];
        for entry in permissions.as_array().expect("a list of permissions") {
            // A permission is a plain name, or an object with an `identifier` (scoped form).
            let identifier = entry
                .as_str()
                .or_else(|| entry["identifier"].as_str())
                .unwrap_or_else(|| panic!("{name}: a permission without a name: {entry}"));
            assert!(
                !identifier.starts_with("deep-link:"),
                "{name} gives a window {identifier}: the shell reads links, no window does"
            );
        }
    }
}

#[test]
fn the_viewer_window_keeps_its_three_permissions() {
    let files = capability_files();
    let (_, viewer) = &files[1];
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

/// The Linux package's desktop entry passes the link on: its Exec line ends in the `%u`
/// field code. The bundler's stock entry names the scheme but has no field code, and a
/// desktop then starts the app for a link without handing it over.
#[test]
fn the_linux_desktop_entry_names_the_scheme_and_passes_one_link() {
    let config = json(CONFIG);
    assert_eq!(
        config["bundle"]["linux"]["deb"]["desktopTemplate"],
        "linux/desktop-entry.hbs"
    );
    let template = include_str!("../linux/desktop-entry.hbs");
    let exec: Vec<&str> = template
        .lines()
        .filter(|line| line.starts_with("Exec="))
        .collect();
    assert_eq!(exec, ["Exec={{exec}} %u"]);
    assert!(template.contains("\nMimeType={{mime_type}}\n"));
}

/// With an empty or missing list every file in the capabilities folder would count, and a
/// capability could be written into the configuration itself.
#[test]
fn the_app_turns_on_exactly_the_two_capability_files() {
    let config = json(CONFIG);
    assert_eq!(
        strings(&config["app"]["security"]["capabilities"]),
        ["default", "viewer-window"]
    );
}

/// The plugin is added to the app once, and its link event is taken in one place only: a
/// second listener would be a second way for a link's text into the app.
#[test]
fn the_plugin_is_registered_once_and_read_in_one_place() {
    let count = |needle: &str| MAIN_RS.matches(needle).count();
    assert_eq!(count("tauri_plugin_deep_link::init()"), 1);
    // The plugin's own interface is taken once, as `links`, for the two calls below.
    assert_eq!(count(".deep_link()"), 1);
    assert_eq!(count("links.on_open_url("), 1);
    assert_eq!(count("links.get_current()"), 1);
    // Runtime registration would write to the user's desktop settings; the installers do it.
    for call in ["links.register", "links.unregister", "links.is_registered"] {
        assert_eq!(count(call), 0, "{call} is not used");
    }
    // Both ways in end in the one reader, which hands on nothing but its result.
    assert_eq!(count("receive_view_links(&"), 2);
    assert_eq!(count("fn receive_view_links("), 1);
}
