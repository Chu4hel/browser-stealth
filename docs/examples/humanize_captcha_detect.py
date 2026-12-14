"""Пример обобщённого детекта капчи через detect_captcha."""

import asyncio
from typing import Any

from browser_stealth import CaptchaState, CaptchaVendor, detect_captcha


async def main(tab: Any) -> None:
    info = await detect_captcha(tab)
    if info and info.vendor is CaptchaVendor.HCAPTCHA and info.state is CaptchaState.SOLVED:
        ...  # токен получен, форму можно отправлять


if __name__ == "__main__":
    asyncio.run(main(None))
