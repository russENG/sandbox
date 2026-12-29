const $ = (id) => document.getElementById(id);
const origin = (host) => ({ origins: [`https://${host}/*`] });

function row(text) {
  const li = document.createElement("li");
  const span = document.createElement("span");
  span.textContent = text;
  li.append(span);
  return li;
}

async function draw() {
  const { url: serverUrl } = await (await fetch("config.json")).json();
  const server = new URL(serverUrl).hostname;
  const { origins = [] } = await chrome.permissions.getAll();
  const hosts = origins.map((o) => /^https:\/\/([^/*]+)\/\*$/.exec(o)?.[1]).filter((h) => h && h !== server).sort();
  const { lastOk = 0, recent = [] } = await chrome.storage.local.get(["lastOk", "recent"]);
  $("state").textContent = Date.now() - lastOk < 60000 ? "● つながっています" : "○ つながっていません";

  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const here = tab?.url?.startsWith("https://") ? new URL(tab.url).hostname : null;
  const allowed = hosts.includes(here);
  $("toggle").disabled = !here || here === server;
  $("toggle").textContent = !here ? "このページは許可できません" : allowed ? `${here} の許可を取り消す` : `${here} を見てよいサイトにする`;
  $("toggle").onclick = async () => {
    await chrome.permissions[allowed ? "remove" : "request"](origin(here));
    draw();
  };

  $("hosts").replaceChildren(...(hosts.length ? hosts.map((h) => {
    const li = row(h);
    const b = document.createElement("button");
    b.textContent = "取り消す";
    b.onclick = async () => { await chrome.permissions.remove(origin(h)); draw(); };
    li.append(b);
    return li;
  }) : [row("まだありません")]));
  $("recent").replaceChildren(...(recent.length
    ? recent.map((r) => row(`${new Date(r.at).toLocaleString("ja-JP")} ${r.url}${r.error ? "（見られず）" : ""}`))
    : [row("まだありません")]));
}
draw();
