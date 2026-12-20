const MENU_ID = "bs-copy-to-system";
const MENU_TITLE = "Копировать в системный буфер";

function createMenu() {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: MENU_ID,
      title: MENU_TITLE,
      contexts: ["selection"],
    });
  });
}

chrome.runtime.onInstalled.addListener(createMenu);
chrome.runtime.onStartup.addListener(createMenu);

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId !== MENU_ID || !tab || typeof tab.id !== "number") {
    return;
  }
  const text = typeof info.selectionText === "string" ? info.selectionText : "";
  chrome.scripting
    .executeScript({
      target: { tabId: tab.id },
      func: copyToSystemClipboardInPage,
      args: [text],
    })
    .catch(() => {});
});

// Выполняется в изолированном мире content script: хуки страницы на него не действуют.
function copyToSystemClipboardInPage(text) {
  const value = String(text === null || typeof text === "undefined" ? "" : text);

  function execCommandCopy() {
    let area = null;
    try {
      area = document.createElement("textarea");
      area.value = value;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.top = "-9999px";
      area.style.left = "-9999px";
      document.documentElement.appendChild(area);
      area.focus();
      area.select();
      return document.execCommand("copy");
    } catch (err) {
      return false;
    } finally {
      if (area && area.parentNode) {
        area.parentNode.removeChild(area);
      }
    }
  }

  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      return navigator.clipboard
        .writeText(value)
        .then(() => true)
        .catch(() => execCommandCopy());
    }
  } catch (err) {}
  return execCommandCopy();
}
