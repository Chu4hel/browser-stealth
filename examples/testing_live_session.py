"""Изолированный user-data-dir с очисткой после E2E-сессии."""

from browser_stealth.testing import LiveBrowserSession

with LiveBrowserSession(
    browser_name="chromium",
    auto_cleanup_dir=True,
    keep_profile_on_failure=True,
) as session:
    print(session.user_data_dir)
