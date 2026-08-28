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
//
// バッジは仕様上アイコンに重なるので、細い記号（✓ など）は小さすぎて潰れる。
// ラテン2文字にして、さらにアイコン自体の色も変え、
// バッジを読み取らなくても状態が分かるようにしている。
const ICON = {
  none: { 16: "icons/16.png", 32: "icons/32.png", 48: "icons/48.png", 128: "icons/128.png" },
  ok:   { 16: "icons/ok-16.png", 32: "icons/ok-32.png", 48: "icons/ok-48.png", 128: "icons/ok-128.png" },
  ng:   { 16: "icons/ng-16.png", 32: "icons/ng-32.png", 48: "icons/ng-48.png", 128: "icons/ng-128.png" },
};

function show(tabId, state, badge, color, title) {
  chrome.action.setIcon({ tabId, path: ICON[state] }).catch(() => {});
  chrome.action.setBadgeText({ tabId, text: badge });
  if (badge) {
    chrome.action.setBadgeBackgroundColor({ tabId, color });
    if (chrome.action.setBadgeTextColor) {
      chrome.action.setBadgeTextColor({ tabId, color: "#ffffff" });
    }
  }
  chrome.action.setTitle({ tabId, title });
}

async function updateBadge(tabId, url) {
  const id = pickId(url || "");
  if (!id) {
    show(tabId, "none", "", "#000000", "VRChat 用の URL に変換する");
    return;
  }
  // 判定中は何も出さない。一瞬だけ出る印は読めず、迷いのもとになるだけ
  show(tabId, "none", "", "#000000", "確認しています…");
  const geo = await checkRegion(id);
  if (geo.known && geo.ru === false) {
    show(tabId, "ng", "NG", "#a3372a",
         "この動画は変換では流せません（アプリ版が必要）");
  } else {
    show(tabId, "ok", "OK", "#2f6b34",
         "この動画は変換で流せます — 押すとコピーします");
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
