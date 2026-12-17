"""Естественный прогрев уже открытой браузерной страницы."""

from browser_stealth.humanize.warmer import ProfileWarmer


async def warm_profile(page: object) -> None:
    """page может быть объектом Playwright Page или nodriver Tab."""
    warmer = ProfileWarmer(page)
    await warmer.warm_up(
        sites=["https://google.com", "https://wikipedia.org", "https://github.com"],
        duration_per_site=(3.0, 8.0),
        click_random_links=True,
    )
