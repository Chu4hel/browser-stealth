const MENU_ID = "bs-copy-to-system";
const MENU_TITLE = "Копировать в системный буфер";
const OFFSCREEN_DOCUMENT_PATH = "offscreen.html";
let offscreenCreation = null;

function createMenu() {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: MENU_ID,
      title: MENU_TITLE,
      contexts: ["selection"],
    });
  });
}

async function ensureOffscreenDocument() {
  if (chrome.runtime && typeof chrome.runtime.getContexts === "function") {
    const contexts = await chrome.runtime.getContexts({
      contextTypes: ["OFFSCREEN_DOCUMENT"],
      documentUrls: [chrome.runtime.getURL(OFFSCREEN_DOCUMENT_PATH)],
    });
    if (contexts.length > 0) {
      return;
    }
  }
  if (chrome.offscreen && typeof chrome.offscreen.createDocument === "function") {
    offscreenCreation ??= chrome.offscreen
      .createDocument({
        url: OFFSCREEN_DOCUMENT_PATH,
        reasons: ["CLIPBOARD"],
        justification: "Запись выделенного текста в системный буфер обмена",
      })
      .catch(() => {}) // Документ уже существует или недоступен — запись ниже вернёт false.
      .finally(() => {
        offscreenCreation = null;
      });
    await offscreenCreation;
  }
}

async function writeTextViaOffscreen(text) {
  await ensureOffscreenDocument();
  if (!chrome.runtime || typeof chrome.runtime.sendMessage !== "function") {
    return false;
  }
  try {
    const result = await chrome.runtime.sendMessage({ type: "bs-write-clipboard", text });
    return Boolean(result && result.ok);
  } catch (err) {
    return false;
  }
}

chrome.runtime.onInstalled.addListener(createMenu);
chrome.runtime.onStartup.addListener(createMenu);

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId !== MENU_ID) {
    return;
  }
  const text = typeof info.selectionText === "string" ? info.selectionText : "";
  // Запись выполняется в offscreen-документе расширения: хуки страницы
  // и подмена navigator.clipboard в DOM страницы на него не действуют.
  writeTextViaOffscreen(text).catch(() => {});
});
