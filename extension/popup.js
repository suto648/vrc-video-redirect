import { pickId, buildUrl, getMode, setMode, checkRegion, getInfo, sendReport, REPORT } from "./shared.js";

const $ = (id) => document.getElementById(id);
let vid = null;
let mode = "plain";
let geo = null;

function markPick() {
  $("pick").querySelectorAll("button").forEach((b) =>
    b.setAttribute("aria-pressed", String(b.dataset.v === mode))
  );
}

function refresh() {
  if (!vid) return;
  $("url").value = buildUrl(vid, mode);
}

async function copyNow(silent) {
  const v = $("url").value;
  if (!v) return;
  try {
    await navigator.clipboard.writeText(v);
  } catch (e) {
    $("url").select();
    document.execCommand("copy");
  }
  if (!silent) {
    const b = $("copy");
    b.textContent = "コピーしました";
    setTimeout(() => (b.textContent = "コピー"), 1200);
  }
}

async function init() {
  mode = await getMode();
  markPick();

  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  vid = pickId(tab?.url || "");
  if (!vid) return; // 「動画ページを開いてください」の案内のまま

  $("empty").classList.add("hide");
  $("main").classList.remove("hide");
  refresh();
  copyNow(true); // 開いた時点でもう入っている

  const info = await getInfo(vid);
  if (info) {
    $("thumb").src = info.thumbnail;
    $("title").textContent = info.title;
    $("title").title = info.title;
    $("sub").textContent = info.uploader || "";
  } else {
    $("title").textContent = tab.title || "この動画";
  }

  $("state").textContent = "確認しています…";
  geo = await checkRegion(vid);
  if (geo.known && geo.ru === false) {
    $("warn").classList.remove("hide");
    $("state").className = "note bad";
    $("state").textContent = "コピーしましたが、この URL では流れない見込みです";
  } else {
    $("state").className = "note ok";
    $("state").textContent = "コピーしました。プレイヤーに貼ってください";
    // NG の時は流れないと分かっているので出さない。受け口が決まるまでも出さない
    if (REPORT.startsWith("http")) $("report").classList.remove("hide");
  }
}

$("report").onclick = () => {
  if (!vid) return;
  const b = $("report");
  const sent = sendReport({
    id: vid,
    mode,
    from: "ext",
    ver: chrome.runtime.getManifest().version,
    ru: geo && geo.known ? geo.ru : null,
  });
  if (!sent) {
    b.textContent = "報告の受け口はこれから用意します";
    return;
  }
  b.disabled = true;
  b.textContent = "報告しました。ありがとうございます";
};

$("copy").onclick = () => copyNow(false);
$("pick").querySelectorAll("button").forEach((b) => {
  b.onclick = async () => {
    mode = b.dataset.v;
    await setMode(mode);
    markPick();
    refresh();
    copyNow(false);
  };
});
$("url").addEventListener("focus", (e) => e.target.select());

init();
