async function writeClipboardText(value) {
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(value);
      return true;
    }
  } catch (err) {}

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

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (!message || message.type !== "bs-write-clipboard") {
    return undefined;
  }
  const value = String(message.text === null || typeof message.text === "undefined" ? "" : message.text);
  writeClipboardText(value)
    .then((ok) => sendResponse({ ok }))
    .catch(() => sendResponse({ ok: false }));
  return true;
});
