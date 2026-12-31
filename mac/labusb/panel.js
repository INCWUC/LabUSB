"use strict";
const byId = id => document.getElementById(id);
const token = location.hash.slice(1);
const types = {1:"音频", 2:"通信", 3:"人机接口", 6:"图像", 7:"打印机", 8:"存储",
  10:"数据接口", 11:"智能卡", 14:"视频", 224:"无线", 239:"复合设备", 254:"专用接口", 255:"厂商自定义"};
const speeds = {1:"1.5 Mb/s", 2:"12 Mb/s", 3:"480 Mb/s", 5:"5 Gb/s", 6:"10 Gb/s+"};
let state = null, working = false, polling = false, lost = false, generation = 0;
const chosen = new Set();
const views = new Map();
const aliasDialog = byId("aliasDialog");
const aliasInput = byId("aliasInput");
let editing = null;
let saveError = "";

function aliasError(message) {
  byId("aliasError").textContent = message;
  byId("aliasError").hidden = !message;
}
function validateAlias() {
  if (!editing) return false;
  const current = state.devices.find(d => d.token === editing.token);
  const value = aliasInput.value.replace(/^ +| +$/g, "");
  const count = Array.from(value).length;
  let error = "";
  if (lost) error = "控制台已断开，请稍后重试。";
  else if (!current) error = "设备已移除，请重新选择设备。";
  else if (current.alias !== editing.alias) error = "别名已更改，请重新打开编辑窗口。";
  else if (count > 32) error = "别名不能超过 32 个字符。";
  else if (/[\/\\\p{C}\p{Z}]/u.test(value.replaceAll(" ", ""))) error = "别名不能包含斜杠、反斜杠或不可打印字符。";
  aliasError(error || saveError);
  byId("aliasCount").textContent = count + " / 32";
  byId("aliasSave").disabled = working || !!error || value === (editing.alias || "");
  byId("aliasClear").disabled = working || !aliasInput.value;
  return !byId("aliasSave").disabled;
}
function editAlias(d) {
  if (working || lost) return;
  editing = d;
  saveError = "";
  byId("aliasDevice").textContent = d.name + " · " + d.location;
  aliasInput.value = d.alias || "";
  validateAlias();
  aliasDialog.showModal();
  aliasInput.select();
}
aliasInput.oninput = () => { saveError = ""; validateAlias(); };
byId("aliasClear").onclick = () => {
  aliasInput.value = "";
  aliasInput.oninput();
  aliasInput.focus();
};
byId("aliasCancel").onclick = () => aliasDialog.close();
aliasDialog.oncancel = event => { if (working) event.preventDefault(); };
aliasDialog.onclose = () => {
  const node = views.get(editing.token);
  editing = null;
  if (node && !node.hidden) node.querySelector(".rename").focus();
  else byId("filter").focus();
};
byId("aliasForm").onsubmit = event => {
  event.preventDefault();
  if (validateAlias()) request("rename", false, editing.token);
};

function notice(message) {
  byId("notice").textContent = message;
  byId("notice").hidden = !message;
}
function buttons() {
  const devices = state?.devices || [];
  const active = !!state?.peer;
  const changed = devices.some(d => Boolean(d.bus) !== chosen.has(d.token));
  const hidden = devices.filter(d => chosen.has(d.token) && views.get(d.token)?.hidden).length;
  byId("selected").textContent = "已选 " + chosen.size + " 台" + (hidden ? "（含隐藏 " + hidden + " 台）" : "");
  byId("connected").textContent = "已连接 " + devices.filter(d => d.connected).length + " 台";
  byId("scan").disabled = working;
  byId("apply").textContent = active ? "更新共享" : "开始共享";
  byId("apply").disabled = working || lost || !changed || !chosen.size || !byId("peer").value.trim();
  byId("stop").hidden = !active;
  byId("stop").disabled = working || lost;
}
function filterDevices() {
  const search = byId("filter").value.trim().toLowerCase();
  const shared = byId("sharedOnly").checked;
  let count = 0;
  for (const d of state?.devices || []) {
    const item = views.get(d.token);
    item.hidden = (shared && !d.bus) || !item.dataset.search.includes(search);
    if (!item.hidden) count++;
  }
  byId("noMatch").hidden = !views.size || count > 0;
  byId("count").textContent = count === views.size ? count : count + " / " + views.size;
  buttons();
}
function bytes(value) {
  const units = ["B","KiB","MiB","GiB","TiB"];
  let i = 0;
  while (value >= 1024 && i < units.length - 1) { value /= 1024; i++; }
  return value.toFixed(i === 0 ? 0 : 1) + " " + units[i];
}
function updateTraffic(item, d) {
  const info = d.traffic;
  if (!info) return;
  const rates = item.querySelector(".rates");
  rates.hidden = !d.connected;
  if (d.connected) rates.textContent = "读 " + bytes(info.readRate ?? 0) + "/s　写 " + bytes(info.writeRate ?? 0) + "/s";
  const meter = item.querySelector(".traffic");
  meter.classList.toggle("errors", info.errors > 0);
  meter.textContent = !info.connections ? "等待 Windows 连接"
    : "累计读 " + bytes(info.read) + "　写 " + bytes(info.written) +
      "　" + info.requests + " 次请求" + (info.errors ? "　失败 " + info.errors + " 次" : "");
}
function span(text, cls) {
  const el = document.createElement("span");
  el.className = cls;
  el.textContent = text;
  return el;
}
function deviceRow(d) {
  const item = document.createElement("div");
  item.className = "device" + (d.bus ? " shared" : "");
  const row = document.createElement("label");
  row.className = "row";
  const box = document.createElement("input");
  box.type = "checkbox";
  box.value = d.token;
  box.checked = chosen.has(d.token);
  box.disabled = d.claimed;
  const label = (d.alias || d.name) + " · " + d.location;
  box.setAttribute("aria-label", label);
  box.onchange = () => {
    if (box.checked) chosen.add(d.token);
    else chosen.delete(d.token);
    buttons();
  };
  const name = span(d.alias || d.name, "name");
  if (d.alias) name.append(span(d.name, "sub"));
  name.append(span(d.code + "  ·  " + d.location, "sub id"));
  const kind = d.classes.length > 1 ? "复合设备" : types[d.classes[0]] || "USB 设备";
  const spec = span(kind, "spec");
  spec.append(span(d.interfaces + " 接口 · " + (speeds[d.speed] || "未知"), "sub"));
  item.dataset.search = [d.name, d.alias, d.code, d.location, kind, d.bus].join(" ").toLowerCase();
  const badge = d.connected ? span("已连接 · " + d.bus, "badge busy")
    : d.claimed ? span("切换中", "badge")
    : d.bus ? span("共享中 · " + d.bus, "badge on") : span("仅本机", "badge");
  row.append(box, name, spec, badge);
  if (d.error) row.append(span(d.error, "warning"));
  const rename = document.createElement("button");
  rename.className = "plain rename";
  rename.append(span(d.alias ? "编辑" : "设置", "aliasVerb"), span("别名", "aliasNoun"));
  rename.setAttribute("aria-label", "编辑别名 · " + label);
  rename.onclick = () => editAlias(d);
  item.append(row, rename);
  if (d.bus) {
    const stats = document.createElement("div");
    stats.className = "activity";
    const release = document.createElement("button");
    release.className = "plain release";
    release.textContent = d.claimed ? "收回设备" : "停止共享";
    release.setAttribute("aria-label", release.textContent + " · " + label);
    release.onclick = () => request("revoke", false, d.token);
    const data = document.createElement("div");
    data.append(span("", "rates"), span("", "traffic"));
    stats.append(data, release);
    item.append(stats);
  }
  return item;
}
function render(next, reset) {
  const prev = state;
  state = next;
  const active = !!state.peer;
  byId("status").textContent = active ? "共享已开启" : "未开启共享";
  byId("status").classList.toggle("live", active);
  byId("peer").disabled = active;
  if (active) byId("peer").value = state.peer;
  const nearby = state.discovery;
  byId("discover").checked = nearby.enabled;
  byId("macCode").textContent = nearby.enabled ? "本机 " + nearby.code : "";
  byId("discoveryBox").hidden = !nearby.enabled && !nearby.error;
  const select = byId("peerList");
  select.hidden = active || !nearby.enabled;
  if (JSON.stringify(prev?.discovery) !== JSON.stringify(nearby)) {
    select.replaceChildren(new Option(nearby.peers.length ? "选择 Windows 电脑" : "正在等待 Windows 客户端…", ""));
    for (const peer of nearby.peers) select.add(new Option(peer.code + "  ·  " + peer.address, peer.address));
  }
  select.value = nearby.peers.some(p => p.address === byId("peer").value) ? byId("peer").value : "";
  byId("discoveryHint").textContent = nearby.error || "与 Windows 端核对匹配码后再共享。";
  byId("peerHint").textContent = active ? "更换电脑前请先停止共享。" : "在 Windows 端打开 LabUSB，查看本机 IPv4 地址。";
  byId("addressBox").hidden = !active;
  byId("address").textContent = state.address;
  if (state.capture) byId("caution").textContent = "已开启独占模式。连接时会尝试分离系统驱动，请勿选择正在使用的键鼠、磁盘或网卡。";
  byId("scanError").hidden = !state.scanError;
  byId("scanError").textContent = state.scanError ? "后台扫描失败，正在重试。 " + state.scanError : "";
  byId("sharedOnly").disabled = !active;
  if (!active) byId("sharedOnly").checked = false;
  const keys = new Set(state.devices.map(d => d.token));
  const previous = new Map(prev?.devices.map(d => [d.token, d]));
  for (const [key, node] of views) {
    if (keys.has(key)) continue;
    chosen.delete(key);
    node.remove();
    views.delete(key);
  }
  // Update the counters without replacing controls under the user's cursor.
  const list = byId("devices");
  state.devices.forEach((d, i) => {
    const old = previous.get(d.token);
    let node = views.get(d.token);
    if (reset || !old || old.bus !== d.bus || d.claimed) {
      if (d.bus) chosen.add(d.token);
      else chosen.delete(d.token);
    }
    if (!old || old.alias !== d.alias || old.bus !== d.bus || old.connected !== d.connected ||
        old.claimed !== d.claimed || old.error !== d.error) {
      const replaced = deviceRow(d);
      const focus = node?.contains(document.activeElement);
      const selector = document.activeElement.matches(".rename") ? ".rename" :
        document.activeElement.matches(".release") ? ".release" : "input:not(:disabled)";
      node?.replaceWith(replaced);
      views.set(d.token, node = replaced);
      if (focus) (node.querySelector(selector) || node.querySelector(".rename")).focus();
    }
    if (list.children[i] !== node) list.insertBefore(node, list.children[i] || null);
    node.querySelector("input").checked = chosen.has(d.token);
    updateTraffic(node, d);
  });
  byId("empty").textContent = "暂未发现设备。请插入 USB 设备并允许 Mac 访问。";
  byId("empty").hidden = !!state.devices.length;
  filterDevices();
  if (editing && !working) validateAlias();
}
async function request(action, auto = false, deviceToken = null) {
  if (working || (auto && polling)) return;
  const payload = {action, version: state?.version};
  if (action === "rename") {
    saveError = "";
    payload.token = deviceToken;
    payload.alias = aliasInput.value.replace(/^ +| +$/g, "");
    aliasInput.readOnly = byId("aliasCancel").disabled = true;
  }
  if (action === "discovery") payload.enabled = byId("discover").checked;
  if (action === "apply") {
    payload.peer = byId("peer").value.trim();
    payload.selected = Array.from(chosen);
    const risk = state.devices.some(d => chosen.has(d.token) && !d.bus &&
      (state.capture || d.classes.some(c => [2, 3, 8, 10, 224].includes(c))));
    if (risk && !confirm("Windows 连接后会独占所选设备。请确认已推出磁盘，并保留 Mac 需要的输入设备和网络。继续共享？")) return;
  }
  if (action === "revoke") {
    const d = state.devices.find(d => d.token === deviceToken);
    if (!d?.bus || !confirm("停止共享「" + (d.alias || d.name) + "」？如果 Windows 正在使用这台设备，连接会立即中断。请先完成读写。")) return;
    payload.token = deviceToken;
  }
  if (action === "stop" && state.devices.some(d => d.claimed) &&
      !confirm("仍有设备正在连接。请先完成读写，确认要断开所有设备吗？")) return;
  const ticket = ++generation;
  if (auto) polling = true;
  else {
    working = true;
    if (action === "rename") validateAlias();
    notice("");
    buttons();
    byId("devices").inert = true;
  }
  try {
    const response = await fetch("/control", {method: "POST", headers: {
      "Content-Type":"application/json", "X-LabUSB":token
    }, body: JSON.stringify(payload)});
    const next = await response.json();
    if (ticket !== generation) return;
    if (!response.ok) throw new Error(next.error || "无法更新设备列表");
    if (lost) notice("");
    lost = false;
    render(next, action === "stop" || action === "apply");
    if (action === "rename") aliasDialog.close();
  } catch (error) {
    if (ticket !== generation) return;
    if (error instanceof TypeError) {
      lost = true;
      byId("status").textContent = "控制台已断开";
      byId("status").classList.remove("live");
      notice("无法连接本机服务。请检查启动终端，使用当前的完整链接重新打开。");
    } else if (action !== "rename") notice(error.message);
    if (action === "rename" && !lost) saveError = error.message;
  } finally {
    if (auto) polling = false;
    else working = false;
    if (action === "rename") {
      aliasInput.readOnly = byId("aliasCancel").disabled = false;
      if (aliasDialog.open) validateAlias();
    }
    byId("devices").inert = working || lost;
    buttons();
  }
}
byId("peer").oninput = () => { byId("peerList").value = ""; buttons(); };
byId("discover").onchange = () => request("discovery");
byId("peerList").onchange = () => {
  byId("peer").value = byId("peerList").value;
  buttons();
};
byId("filter").oninput = filterDevices;
byId("sharedOnly").onchange = filterDevices;
byId("clear").onclick = () => {
  byId("filter").value = "";
  byId("sharedOnly").checked = false;
  filterDevices();
};
for (const id of ["scan", "apply", "stop"]) byId(id).onclick = () => request(id);
byId("copy").onclick = async () => {
  try {
    await navigator.clipboard.writeText(state.address);
    byId("copy").textContent = "已复制";
    setTimeout(() => { byId("copy").textContent = "复制"; }, 1800);
  } catch { notice("请直接选中并复制 Mac 地址。"); }
};
request("scan");
let ticks = 0;
setInterval(() => {
  if (!document.hidden && token) request(!state?.peer && ++ticks % 4 === 0 ? "scan" : "state", true);
}, 2000);
