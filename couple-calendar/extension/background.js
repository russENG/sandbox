// りまいんたろうに数秒おきに仕事を聞きに行き、許可されたサイトのページを裏のタブで開いて、文章とリンクを返す。
// 見るだけで、クリックや入力はしない。許可していないサイトは Chrome の権限で読めない。
const POLL_MS = 4000;
const LOAD_MS = 30000;
let running = false;
let config = null;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function loadConfig() {
  config ??= await (await fetch(chrome.runtime.getURL("config.json"))).json();
  return config;
}

async function allowedHosts() {
  const server = new URL((await loadConfig()).url).hostname;
  const { origins = [] } = await chrome.permissions.getAll();
  return origins.map((o) => /^https:\/\/([^/*]+)\/\*$/.exec(o)?.[1]).filter((h) => h && h !== server);
}

async function post(path, body) {
  const { url, secret } = await loadConfig();
  const response = await fetch(url + path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Agent-Secret": secret },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(25000),
  });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

// ページの中で動く。入力欄の中身（パスワードなど）は innerText に含まれない
function readPage() {
  const seen = new Set();
  const links = [];
  for (const a of document.querySelectorAll("a[href]")) {
    if (!/^https?:/.test(a.href) || seen.has(a.href)) continue;
    const text = (a.innerText || a.getAttribute("aria-label") || "").trim().replace(/\s+/g, " ").slice(0, 80);
    if (!text) continue;
    seen.add(a.href);
    links.push({ text, url: a.href });
    if (links.length >= 80) break;
  }
  const status = performance.getEntriesByType("navigation")[0]?.responseStatus || null;
  return { url: location.href, title: document.title, text: (document.body?.innerText || "").slice(0, 100000), links, status };
}

async function isAllowed(url) {
  const u = new URL(url);
  return u.protocol === "https:" && (await allowedHosts()).includes(u.hostname);
}

async function openPage(url) {
  if (!(await isAllowed(url))) return { error: "このサイトは、普段の Chrome で許可されていません。" };
  const tab = await chrome.tabs.create({ url, active: false });
  try {
    const end = Date.now() + LOAD_MS;
    let now = tab;
    do {
      await sleep(500);
      now = await chrome.tabs.get(tab.id);
    } while (now.status !== "complete" && Date.now() < end);
    await sleep(2000); // JavaScript で後から出る内容を待つ
    now = await chrome.tabs.get(tab.id);
    // 許可していないサイトへ転送されていたら、url は見えない
    if (!now.url || !(await isAllowed(now.url))) return { error: "許可されていない別のサイト（ログイン画面など）に移動しました。" };
    const [{ result }] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: readPage });
    if (!(await isAllowed(result.url))) return { error: "許可されていない別のサイトに移動しました。" };
    return { page: { ...result, screenshot: "", has_more_below: false } };
  } catch (e) {
    return { error: "普段の Chrome で開けませんでした。" };
  } finally {
    await chrome.tabs.remove(tab.id).catch(() => {});
  }
}

async function remember(url, error) {
  const { recent = [] } = await chrome.storage.local.get("recent");
  await chrome.storage.local.set({ recent: [{ at: Date.now(), url, error: error || null }, ...recent].slice(0, 20) });
}

async function loop() {
  if (running) return;
  running = true;
  try {
    for (;;) {
      const job = await post("/agent/next", { hosts: await allowedHosts() });
      await chrome.storage.local.set({ lastOk: Date.now() }); // Chrome の API を使う間は止められない
      if (job.id) {
        const result = await openPage(job.url);
        await remember(job.url, result.error);
        await post(`/agent/result/${job.id}`, result);
      } else {
        await sleep(POLL_MS);
      }
    }
  } catch (e) {
    console.warn("つながりません:", e.message); // 次のアラーム（30秒後）でやり直す
  } finally {
    running = false;
  }
}

chrome.alarms.create("poll", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener(loop);
chrome.runtime.onStartup.addListener(loop);
chrome.runtime.onInstalled.addListener(loop);
loop();
