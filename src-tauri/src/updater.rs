// SPDX-License-Identifier: Apache-2.0
//! Desktop Application Updater
//!
//! Provides update checking outcome models, test-mode endpoint override resolution,
//! and quiet background check handling for macOS Coperceive.

use serde::{Deserialize, Serialize};

pub const DEFAULT_PUBKEY: &str = "dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXk6IDlBQjI5NEI1NkZDM0M0NDQKUldSRXhNTnZ0WlN5bXVJWXpKOWIrNHJ6TEdrRkNPYTlxWWFENnIrbkZuQ2VLekk3OXhrN2NoTGEK";

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(tag = "status", rename_all = "lowercase")]
pub enum UpdateCheckOutcome {
    Available {
        version: String,
        current_version: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        notes: Option<String>,
        #[serde(skip_serializing_if = "Option::is_none")]
        pub_date: Option<String>,
    },
    UpToDate {
        current_version: String,
    },
    Unsupported {
        message: String,
    },
    Error {
        error: String,
        is_network: bool,
    },
}

/// Resolves an update endpoint override URL, if allowed.
///
/// Overrides (from request body or `COPERCEIVE_UPDATE_URL`) are strictly honoured
/// ONLY when `coperceive_desktop::test_seams::test_env_active()` is true.
/// In normal runs, any override is ignored and `None` is returned so the configured
/// production endpoint in `tauri.conf.json` is used.
/// The version the app reports to people: the bundle version (`tauri.conf.json`,
/// which `scripts/desktop/sync_version.sh` sets from the release tag), the
/// same one the updater compares. Not `CARGO_PKG_VERSION`: `Cargo.toml` stays
/// at its committed version, so a v0.1.1 build would say 0.1.0.
pub fn app_version(bundle_version: &impl std::fmt::Display) -> String {
    bundle_version.to_string()
}

pub const ABOUT_DESCRIPTION: &str = "Cooperative perception evaluation and dataset workbench.";
pub const ABOUT_LICENCE: &str = "Apache-2.0";

/// What the About panel shows (Coperceive → About Coperceive on macOS,
/// Help → About Coperceive elsewhere). `main.rs` copies these into the
/// `AboutMetadata` of muda's predefined About item; this stays free of tauri
/// types so it can be tested with the library's unit tests.
///
/// muda shows, per platform: macOS name, version, `short_version` (in
/// parentheses) and `credits`; Windows and GTK name, version with
/// `short_version` appended in parentheses, `comments` and `license`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AboutFields {
    pub name: String,
    /// The bundle version, from `app_version`.
    pub version: String,
    /// The build's `git describe`, when the build recorded one.
    pub short_version: Option<String>,
    pub comments: String,
    pub credits: String,
    pub license: String,
}

pub fn about_fields(
    name: &str,
    bundle_version: &impl std::fmt::Display,
    build: Option<&str>,
    build_date: Option<&str>,
) -> AboutFields {
    let built = build_date
        .map(str::trim)
        .filter(|d| !d.is_empty())
        .map(|d| format!("\nBuilt: {d}"))
        .unwrap_or_default();
    AboutFields {
        name: name.to_string(),
        version: app_version(bundle_version),
        short_version: build
            .map(str::trim)
            .filter(|b| !b.is_empty())
            .map(str::to_string),
        comments: format!("{ABOUT_DESCRIPTION}{built}"),
        credits: format!("{ABOUT_DESCRIPTION}{built}\nLicence: {ABOUT_LICENCE}"),
        license: ABOUT_LICENCE.to_string(),
    }
}

pub fn resolve_update_endpoint_override(override_url_opt: Option<&str>) -> Option<String> {
    resolve_update_endpoint_override_with_env(
        override_url_opt,
        crate::test_seams::test_env_active(),
        std::env::var("COPERCEIVE_UPDATE_URL").ok().as_deref(),
    )
}

pub const INTEL_MAC_LAST_RELEASE_NOTICE: &str =
    "Coperceive v0.1.2 is the last version for Intel Macs.";

/// When the updater manifest has a newer release that omits the running platform
/// (`TargetNotFound` / `TargetsNotFound`), Intel Macs receive a plain last-release
/// notice instead of surfacing the raw updater error string.
pub fn missing_target_check_outcome(is_intel_mac: bool) -> Option<UpdateCheckOutcome> {
    if is_intel_mac {
        Some(UpdateCheckOutcome::Unsupported {
            message: INTEL_MAC_LAST_RELEASE_NOTICE.to_string(),
        })
    } else {
        None
    }
}

pub const DEB_UPDATE_NOTICE: &str = "In-app updates are supported when running from AppImage. On Debian/Ubuntu (.deb), update using your package manager or download the latest .deb from GitHub Releases.";

/// Checks whether an in-app update check on Linux should be bypassed because the
/// application is running from an installed package (.deb) rather than a portable AppImage.
///
/// When running from a Debian/Ubuntu `.deb` package (i.e. `APPIMAGE` is not set):
/// - A manual check (`is_manual = true`) reports an error directing the user to `apt` / GitHub Releases.
/// - A background check (`is_manual = false`) reports `UpToDate` with the bundle version, so no update card is shown.
/// - If `APPIMAGE` is set or if running in test environment, returns `None` to allow the normal updater to run.
pub fn linux_deb_check_outcome(
    is_manual: bool,
    appimage_var: Option<&std::ffi::OsStr>,
    test_env: bool,
    bundle_version: &impl std::fmt::Display,
) -> Option<UpdateCheckOutcome> {
    if test_env || appimage_var.is_some() {
        return None;
    }
    if is_manual {
        Some(UpdateCheckOutcome::Error {
            error: DEB_UPDATE_NOTICE.to_string(),
            is_network: false,
        })
    } else {
        Some(UpdateCheckOutcome::UpToDate {
            current_version: app_version(bundle_version),
        })
    }
}

/// Checks whether an in-app update install on Linux should be prevented because the
/// application is running from an installed package (.deb) rather than a portable AppImage.
pub fn linux_deb_install_prevented(
    appimage_var: Option<&std::ffi::OsStr>,
    test_env: bool,
) -> bool {
    !test_env && appimage_var.is_none()
}

pub fn resolve_update_endpoint_override_with_env(
    override_url_opt: Option<&str>,
    test_env_active: bool,
    env_update_url: Option<&str>,
) -> Option<String> {
    if !test_env_active {
        return None;
    }
    override_url_opt
        .map(|s| s.trim().to_string())
        .or_else(|| env_update_url.map(|s| s.trim().to_string()))
        .filter(|s| !s.is_empty())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn about_diagnostics_and_up_to_date_report_the_bundle_version() {
        // Every place that shows the app's version to a person goes through
        // app_version(package_info().version); Cargo's version is never shown.
        let main = include_str!("main.rs");
        for (what, anchor, call) in [
            (
                "About",
                "fn about_metadata(",
                "updater::about_fields(&app.package_info().name, &app.package_info().version,",
            ),
            (
                "Copy Diagnostics",
                "fn copy_diagnostics_to_clipboard(",
                "updater::app_version(&app.package_info().version)",
            ),
        ] {
            let start = main.find(anchor).unwrap_or_else(|| panic!("{what}: {anchor} not found"));
            let body = &main[start..(start + 400).min(main.len())];
            assert!(body.contains(call), "{what} must report the bundle version");
            assert!(!body.contains("CARGO_PKG_VERSION"), "{what} reads CARGO_PKG_VERSION");
        }
        let checker = &main[main.find("fn run_updater_check(").expect("run_updater_check")..];
        let checker = &checker[..checker.find("fn run_updater_install(").unwrap_or(checker.len())];
        assert!(!checker.contains("CARGO_PKG_VERSION"), "the up-to-date reply reads CARGO_PKG_VERSION");
        assert_eq!(checker.matches("app_version(&handle.package_info().version)").count(), 2);
        assert_eq!(app_version(&"0.1.1"), "0.1.1");
    }

    #[test]
    fn about_fields_carry_the_bundle_version_and_the_build() {
        let about = about_fields("Coperceive", &"9.8.7", Some(" v9.8.7-3-gabc1234 "), Some("2026-12-04"));
        assert_eq!(about.name, "Coperceive");
        assert_eq!(about.version, "9.8.7");
        assert_eq!(about.short_version.as_deref(), Some("v9.8.7-3-gabc1234"));
        assert_eq!(about.license, "Apache-2.0");
        assert!(about.comments.contains(ABOUT_DESCRIPTION));
        // macOS shows neither comments nor license, so credits carry both.
        assert!(about.credits.contains(ABOUT_DESCRIPTION));
        assert!(about.credits.contains("Licence: Apache-2.0"));
        // The build date the old About dialog showed stays visible on every platform.
        assert!(about.credits.contains("Built: 2026-12-04"));
        assert!(about.comments.contains("Built: 2026-12-04"));
        assert!(!about_fields("Coperceive", &"9.8.7", None, Some(" ")).credits.contains("Built"));
        // No build recorded: nothing after the version, not an empty "()".
        assert_eq!(about_fields("Coperceive", &"9.8.7", None, None).short_version, None);
        assert_eq!(about_fields("Coperceive", &"9.8.7", Some("  "), Some(" ")).short_version, None);
    }

    #[test]
    fn about_is_the_predefined_item_on_every_platform() {
        // muda's predefined About opens the native panel itself (macOS
        // orderFrontStandardAboutPanelWithOptions; a message box on Windows; a
        // GtkAboutDialog on Linux) and sends no menu event, so the old
        // "about_coperceive" id and its dialog handler are gone.
        let main = include_str!("main.rs");
        let menu = &main[main.find("fn build_app_menu(").expect("build_app_menu")..];
        let menu = &menu[..menu.find("fn schedule_app_menu_refresh(").unwrap_or(menu.len())];
        assert_eq!(
            menu.matches("PredefinedMenuItem::about(app, Some(\"About Coperceive\"), Some(about_metadata(app)))")
                .count(),
            1
        );
        assert!(menu.contains(".item(&about_item)"));
        assert!(!main.contains("\"about_coperceive\""));
        for item in [".hide()", ".hide_others()", ".show_all()", ".quit()"] {
            assert!(menu.contains(item), "the macOS app menu lacks {item}");
        }
    }

    #[test]
    fn test_tauri_conf_has_no_insecure_transport_protocol() {
        let conf_path = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tauri.conf.json");
        let content = std::fs::read_to_string(&conf_path).expect("read tauri.conf.json");
        assert!(
            !content.contains("dangerousInsecureTransportProtocol"),
            "Committed tauri.conf.json must not enable dangerousInsecureTransportProtocol"
        );
    }

    #[test]
    fn test_endpoint_overrides_honoured_only_when_test_env_active() {
        assert_eq!(
            resolve_update_endpoint_override_with_env(
                Some("http://override.example.com/manifest.json"),
                false,
                Some("http://evil.example.com/manifest.json"),
            ),
            None
        );
        assert_eq!(
            resolve_update_endpoint_override_with_env(
                None,
                false,
                Some("http://evil.example.com/manifest.json"),
            ),
            None
        );

        assert_eq!(
            resolve_update_endpoint_override_with_env(
                Some("http://127.0.0.1:8080/latest.json"),
                true,
                None,
            ),
            Some("http://127.0.0.1:8080/latest.json".to_string())
        );
        assert_eq!(
            resolve_update_endpoint_override_with_env(
                None,
                true,
                Some("http://127.0.0.1:9090/latest.json"),
            ),
            Some("http://127.0.0.1:9090/latest.json".to_string())
        );
        assert_eq!(
            resolve_update_endpoint_override_with_env(
                Some("   "),
                true,
                Some("   "),
            ),
            None
        );
    }

    #[test]
    fn test_outcome_serialization() {
        let available = UpdateCheckOutcome::Available {
            version: "0.2.0".into(),
            current_version: "0.1.0".into(),
            notes: Some("Notes".into()),
            pub_date: None,
        };
        let json = serde_json::to_value(&available).unwrap();
        assert_eq!(json["status"], "available");
        assert_eq!(json["version"], "0.2.0");

        let uptodate = UpdateCheckOutcome::UpToDate {
            current_version: "0.1.0".into(),
        };
        let json_uptodate = serde_json::to_value(&uptodate).unwrap();
        assert_eq!(json_uptodate["status"], "uptodate");

        let error = UpdateCheckOutcome::Error {
            error: "Connection failed".into(),
            is_network: true,
        };
        let json_err = serde_json::to_value(&error).unwrap();
        assert_eq!(json_err["status"], "error");
        assert_eq!(json_err["is_network"], true);

        let unsupported = UpdateCheckOutcome::Unsupported {
            message: INTEL_MAC_LAST_RELEASE_NOTICE.into(),
        };
        let json_unsupported = serde_json::to_value(&unsupported).unwrap();
        assert_eq!(json_unsupported["status"], "unsupported");
        assert_eq!(
            json_unsupported["message"],
            "Coperceive v0.1.2 is the last version for Intel Macs."
        );
    }

    #[test]
    fn test_missing_target_check_outcome_for_intel_mac() {
        assert_eq!(
            missing_target_check_outcome(true),
            Some(UpdateCheckOutcome::Unsupported {
                message: INTEL_MAC_LAST_RELEASE_NOTICE.to_string(),
            })
        );
        assert_eq!(missing_target_check_outcome(false), None);

        let main = include_str!("main.rs");
        let checker = &main[main.find("fn run_updater_check(").expect("run_updater_check")..];
        let checker = &checker[..checker.find("fn run_updater_install(").unwrap_or(checker.len())];
        assert!(checker.contains("Error::TargetNotFound"));
        assert!(checker.contains("Error::TargetsNotFound"));
        assert!(checker.contains("missing_target_check_outcome"));
    }

    #[test]
    fn test_linux_deb_update_decision() {
        let version = "0.1.1";

        // APPIMAGE unset on Linux plus a manual check gives the .deb error message
        let manual_deb = linux_deb_check_outcome(true, None, false, &version);
        assert_eq!(
            manual_deb,
            Some(UpdateCheckOutcome::Error {
                error: DEB_UPDATE_NOTICE.to_string(),
                is_network: false,
            })
        );

        // APPIMAGE unset plus a background check gives up to date, so no card
        let bg_deb = linux_deb_check_outcome(false, None, false, &version);
        assert_eq!(
            bg_deb,
            Some(UpdateCheckOutcome::UpToDate {
                current_version: "0.1.1".to_string(),
            })
        );

        // APPIMAGE set takes the normal path (returns None)
        let appimage_val = std::ffi::OsStr::new("/tmp/Coperceive.AppImage");
        let appimage_manual = linux_deb_check_outcome(true, Some(appimage_val), false, &version);
        assert_eq!(appimage_manual, None);
        let appimage_bg = linux_deb_check_outcome(false, Some(appimage_val), false, &version);
        assert_eq!(appimage_bg, None);

        // Test environment active also takes the normal path (returns None)
        assert_eq!(linux_deb_check_outcome(true, None, true, &version), None);
        assert_eq!(linux_deb_check_outcome(false, None, true, &version), None);

        // Install prevention decision
        assert!(linux_deb_install_prevented(None, false));
        assert!(!linux_deb_install_prevented(Some(appimage_val), false));
        assert!(!linux_deb_install_prevented(None, true));
    }
}
