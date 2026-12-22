// SPDX-License-Identifier: Apache-2.0
//! Clicks on the native job notifications (Settings → "Notify me when a cluster job
//! finishes").
//!
//! The main window's page sends each notification with an identifier it chose and keeps
//! what that identifier opens. A click hands the identifier back to the page and nothing
//! else: no text of the notification is read, and no cluster command runs.

/// The event the main window receives with the identifier of a clicked notification.
pub const CLICKED_EVENT: &str = "job-notification-clicked";

/// The action the notification plugin reports for a click on the notification itself.
const TAP: &str = "tap";

/// The identifier to hand to the page for an action the plugin reported, or `None` when
/// the action is not a click on the notification itself, or the platform did not say
/// which notification it was.
pub fn clicked_notification(action_id: &str, notification_id: Option<i32>) -> Option<i32> {
    if action_id == TAP {
        notification_id
    } else {
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_click_on_a_known_notification_reaches_the_page() {
        assert_eq!(clicked_notification("tap", Some(41)), Some(41));
        assert_eq!(clicked_notification("tap", Some(-7)), Some(-7));
        assert_eq!(clicked_notification("tap", None), None);
        for other in ["dismiss", "default", "TAP", "", "open"] {
            assert_eq!(clicked_notification(other, Some(41)), None, "{other:?}");
        }
    }

    #[test]
    fn the_event_name_is_the_one_the_page_listens_for() {
        // web/src/desktop/jobNotifications.ts listens for this name.
        assert_eq!(CLICKED_EVENT, "job-notification-clicked");
    }
}
