const form = document.getElementById("form");
const origin = (host) => `https://${host}/*`;

async function granted() {
  return new Set((await chrome.permissions.getAll()).origins || []);
}

async function draw() {
  const groups = await (await fetch("sites.json")).json();
  const have = await granted();
  const first = !groups.some((g) => Object.keys(g.sites).some((h) => have.has(origin(h))));
  form.replaceChildren();
  for (const g of groups) {
    const h2 = document.createElement("h2");
    h2.textContent = g.group;
    form.append(h2);
    for (const [host, name] of Object.entries(g.sites)) {
      const label = document.createElement("label");
      const box = Object.assign(document.createElement("input"), { type: "checkbox", value: host });
      box.checked = first ? g.on : have.has(origin(host));
      const small = document.createElement("small");
      small.textContent = host;
      label.append(box, ` ${name} `, small);
      form.append(label);
    }
  }
}

document.getElementById("save").onclick = async () => {
  const boxes = [...form.querySelectorAll("input")];
  const on = boxes.filter((b) => b.checked).map((b) => origin(b.value));
  const off = boxes.filter((b) => !b.checked).map((b) => origin(b.value));
  // request はボタンを押した直後に呼ぶ必要がある
  const ok = on.length === 0 || (await chrome.permissions.request({ origins: on }));
  if (ok) {
    const have = await granted();
    const remove = off.filter((o) => have.has(o));
    if (remove.length) await chrome.permissions.remove({ origins: remove });
  }
  document.getElementById("done").textContent = ok ? "保存しました" : "許可されませんでした";
  draw();
};
draw();
