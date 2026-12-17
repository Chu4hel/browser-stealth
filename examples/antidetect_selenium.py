"""Маскировка Selenium через CDP и keyword-only конфигурацию."""

from selenium import webdriver

from browser_stealth import AntidetectConfig, apply_antidetect_selenium

config = AntidetectConfig.preset_aggressive()
driver = webdriver.Chrome()
try:
    apply_antidetect_selenium(driver, config=config)
    driver.get("data:text/html,<title>Masked</title><h1>Готово</h1>")
    print(driver.title)
finally:
    driver.quit()
