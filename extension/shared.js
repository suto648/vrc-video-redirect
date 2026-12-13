// 変換のしかたは Web 版・アプリ版と同じ。ここだけで完結する（サーバー不要）。

export const KSYNC = "https://ksync.arcanescripts.com/custom/redir-url?videoUrl=";

// カラオケワールドは許可リストに r.0cm.org が入っているので前置きが要る。
// ほかのワールドでは前置きなしの ksync 直 URL を使う。
export const GATEWAY = "https://r.0cm.org/?url=";

const ID_PATTERNS = [
  /[?&]v=([A-Za-z0-9_-]{11})/,
  /youtu\.be\/([A-Za-z0-9_-]{11})/,
  /\/shorts\/([A-Za-z0-9_-]{11})/,
  /\/embed\/([A-Za-z0-9_-]{11})/,
  /\/live\/([A-Za-z0-9_-]{11})/,
  /^([A-Za-z0-9_-]{11})$/,
];

export function pickId(text) {
  const s = (text || "").trim();
  for (const p of ID_PATTERNS) {
    const m = s.match(p);
    if (m) return m[1];
  }
  return null;
}

export function buildUrl(id, mode) {
  const base = KSYNC + "https://www.youtube.com/watch?v=" + id;
  return mode === "gw" ? GATEWAY + base : base;
}

// 「流れなかったら報告」の受け口。Web 版（build.py の REPORT）と同じ値を入れる。
// Google フォーム。末尾に YouTube の URL を足して POST すると回答が1件増える。
// 空にするとボタンは出ない。
export const REPORT =
  "https://docs.google.com/forms/d/e/1FAIpQLSe1BtI1IWm3UAswLJ8BhBaIAMTPQczIflzlIMbgvkvom36XLg" +
  "/formResponse?entry.1279008951=";

// 押された時だけ送る。送る物＝その動画の YouTube の URL だけ。押した人の情報は送らない。
// 権限を増やさないため、CORS の要らない送り方（sendBeacon、だめなら no-cors）にする。
export function sendReport(id) {
  if (!REPORT.startsWith("http")) return false;
  const to = REPORT + encodeURIComponent("https://www.youtube.com/watch?v=" + id);
  let sent = false;
  try {
    sent = navigator.sendBeacon(to);
  } catch (e) {}
  if (!sent) fetch(to, { method: "POST", mode: "no-cors" }).catch(() => {});
  return true;
}

export async function getMode() {
  const { mode } = await chrome.storage.local.get("mode");
  return mode || "plain";
}

export async function setMode(mode) {
  await chrome.storage.local.set({ mode });
}

// 拡張機能は CORS の制限を受けないので、Web 版では取れなかった配信国を読める。
// ロシアで配信が止められている動画は、変換サービス側が取得できず流れない。
const regionCache = new Map();

export async function checkRegion(id) {
  if (regionCache.has(id)) return regionCache.get(id);
  let out = { known: false };
  try {
    const r = await fetch("https://www.youtube.com/watch?v=" + id, {
      credentials: "omit",
    });
    if (r.ok) {
      const html = await r.text();
      const m = html.match(/"availableCountries":\[(.*?)\]/);
      if (m) {
        const cs = m[1].match(/"([A-Z]{2})"/g) || [];
        out = { known: true, count: cs.length, ru: cs.includes('"RU"') };
      }
    }
  } catch (e) {
    // 取れなくても変換自体はできるので、判定なしとして扱う
  }
  if (regionCache.size > 300) regionCache.clear();
  regionCache.set(id, out);
  return out;
}

export async function getInfo(id) {
  try {
    const r = await fetch(
      "https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v=" +
        id + "&format=json"
    );
    if (!r.ok) return null;
    const j = await r.json();
    return {
      id,
      title: j.title,
      uploader: j.author_name,
      thumbnail: "https://i.ytimg.com/vi/" + id + "/mqdefault.jpg",
    };
  } catch (e) {
    return null;
  }
}

// ページ側に入って複製する。サービスワーカーには DOM が無いため。
export function copyInPage(text) {
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.cssText = "position:fixed;opacity:0;pointer-events:none";
  document.body.appendChild(ta);
  ta.select();
  try {
    document.execCommand("copy");
  } catch (e) {
    /* 失敗しても落とさない */
  }
  ta.remove();
}
