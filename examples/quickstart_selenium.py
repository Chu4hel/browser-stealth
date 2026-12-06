"""Быстрый старт Selenium на локальной data URL странице."""

from selenium import webdriver

from browser_stealth import AntidetectConfig, apply_antidetect_selenium

config = AntidetectConfig.preset_aggressive()
driver = webdriver.Chrome()
try:
    apply_antidetect_selenium(driver, config=config)
    driver.get("data:text/html,<title>Quickstart</title><h1>Готово</h1>")
    print(driver.title)
finally:
    driver.quit()
