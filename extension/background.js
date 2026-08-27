import { pickId, buildUrl, getMode, checkRegion, copyInPage } from "./shared.js";

const MENU_LINK = "vrc-copy-link";
const MENU_PAGE = "vrc-copy-page";

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: MENU_LINK,
      title: "このリンクを VRChat 用の URL にしてコピー",
      contexts: ["link"],
      targetUrlPatterns: ["*://*.youtube.com/*", "*://youtu.be/*"],
    });
    chrome.contextMenus.create({
      id: MENU_PAGE,
      title: "この動画を VRChat 用の URL にしてコピー",
      contexts: ["page", "video"],
      documentUrlPatterns: ["*://*.youtube.com/watch*", "*://youtu.be/*"],
    });
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  const src = info.menuItemId === MENU_LINK ? info.linkUrl : info.pageUrl;
  const id = pickId(src);
  if (!id || !tab?.id) return;
  const url = buildUrl(id, await getMode());
  try {
    await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: copyInPage,
      args: [url],
    });
    flash(tab.id, "コピーしました");
  } catch (e) {
    flash(tab.id, "コピーできませんでした");
  }
});

// 短い知らせをページの隅に出す。拡張機能から通知権限を取らずに済ませる。
function flash(tabId, text) {
  chrome.scripting
    .executeScript({
      target: { tabId },
      func: (t) => {
        const d = document.createElement("div");
        d.textContent = t;
        d.style.cssText =
          "position:fixed;left:50%;bottom:24px;transform:translateX(-50%);" +
          "background:#152b25;color:#fff;font:600 14px system-ui,sans-serif;" +
          "padding:10px 20px;border-radius:99px;z-index:2147483647;" +
          "box-shadow:0 8px 24px rgba(0,0,0,.3);opacity:0;transition:opacity .18s";
        document.body.appendChild(d);
        requestAnimationFrame(() => (d.style.opacity = "1"));
        setTimeout(() => {
          d.style.opacity = "0";
          setTimeout(() => d.remove(), 250);
        }, 1400);
      },
      args: [text],
    })
    .catch(() => {});
}

// 見ている動画が流せるかどうかをアイコンに出す。
// これは Web 版ではできない（CORS で配信国が読めないため）。
async function updateBadge(tabId, url) {
  const id = pickId(url || "");
  if (!id) {
    chrome.action.setBadgeText({ tabId, text: "" });
    return;
  }
  chrome.action.setBadgeText({ tabId, text: "…" });
  chrome.action.setBadgeBackgroundColor({ tabId, color: "#6b7472" });
  const geo = await checkRegion(id);
  if (geo.known && geo.ru === false) {
    chrome.action.setBadgeText({ tabId, text: "!" });
    chrome.action.setBadgeBackgroundColor({ tabId, color: "#b83c2c" });
    chrome.action.setTitle({
      tabId,
      title: "この動画は かんたん変換では流せません（アプリ版が必要）",
    });
  } else {
    chrome.action.setBadgeText({ tabId, text: "✓" });
    chrome.action.setBadgeBackgroundColor({ tabId, color: "#0b7a6e" });
    chrome.action.setTitle({ tabId, title: "VRChat 用の URL に変換する" });
  }
}

chrome.tabs.onUpdated.addListener((tabId, change, tab) => {
  if (change.status === "complete" || change.url) updateBadge(tabId, tab.url);
});
chrome.tabs.onActivated.addListener(async ({ tabId }) => {
  try {
    const tab = await chrome.tabs.get(tabId);
    updateBadge(tabId, tab.url);
  } catch (e) {}
});
