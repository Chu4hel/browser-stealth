"""Включение WebDriver BiDi в опциях Selenium."""

from selenium import webdriver
from selenium.webdriver.chrome.options import Options

options = Options()
options.enable_bidi = True
driver = webdriver.Chrome(options=options)
try:
    print(driver.capabilities.get("webSocketUrl"))
finally:
    driver.quit()
