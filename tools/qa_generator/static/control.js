"use strict";

const el = id => document.getElementById(id);
const terminal = new Set(["completed", "stopped", "failed", "restore_required"]);
const actions = {
  check: {title: "Kiểm tra cổng", hint: "Kiểm tra kết nối console và trạng thái cổng."},
  cycle: {title: "Chạy KB-01", cycle: true, changes: true, hint: "Cổng phải up/up. Đóng console thủ công trước khi chạy."},
  bgp_check: {title: "Kiểm tra peer BGP", hint: "Kiểm tra peer trước khi chạy KB-05."},
  bgp_cycle: {title: "Chạy KB-05", cycle: true, changes: true, hint: "Peer phải Established. Đóng console thủ công trước khi chạy."},
  recover: {title: "Khôi phục cổng", changes: true, hint: "Bật lại cổng KB-01 và kiểm tra up/up."},
  bgp_recover: {title: "Khôi phục peer BGP", changes: true, hint: "Bật lại peer KB-05 và kiểm tra Established."},
};
const labels = {
  queued: "Đang chờ", running: "Đang thực hiện", completed: "Hoàn tất thao tác",
  stopped: "Đã dừng", failed: "Có lỗi", restore_required: "Cần khôi phục",
};
const channelLabels = {udp: "UDP", rest: "REST API", file: "File"};
const fileGroups = new Map();

let catalog = null;
let records = [];
let liveRun = null;
let selectedId = null;
let shownId = null;
let historyKey;
let starting = false;
let stoppingId = null;
let polling = false;
let connected = false;
let backendError = "";
let revision = 0;

async function request(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
  };
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Không thực hiện được yêu cầu");
  return data;
}

function setText(id, text) {
  const node = el(id);
  if (node.textContent !== text) node.textContent = text;
}

function message(text, error = false) {
  setText("notice", text);
  el("notice").hidden = !text;
  el("notice").classList.toggle("error", error);
}

function backendMessage(text) {
  setText("backend-notice", text);
  el("backend-notice").hidden = !text;
}

function fileGroupKey(action) {
  const bgp = action === "bgp_cycle" ? catalog?.bgp : null;
  return JSON.stringify([catalog?.device, action, bgp?.peer, bgp?.asn]);
}

function updateControls() {
  const vendorSelect = el("vendor-select");
  const configuredVendor = catalog?.profile?.vendor?.toLowerCase() || "cisco";
  const pending = records.filter(record => record.status === "restore_required");
  const vendorLocked = Boolean(liveRun || starting || pending.length);
  if (vendorLocked) vendorSelect.value = configuredVendor;
  vendorSelect.disabled = vendorLocked;
  for (const option of vendorSelect.options) {
    const suffix = option.value === configuredVendor ? "" : " · Đang phát triển";
    const label = option.dataset.name + suffix;
    if (option.textContent !== label) option.textContent = label;
  }
  const vendorAvailable = vendorSelect.value === configuredVendor;
  el("vendor-controls").hidden = !vendorAvailable;
  el("control-results").hidden = !vendorAvailable;
  el("vendor-unavailable").hidden = vendorAvailable;
  if (!vendorAvailable) {
    setText("vendor-unavailable", `${vendorSelect.selectedOptions[0]?.dataset.name} · Đang phát triển`);
    backendMessage("");
  } else if (!connected && backendError) {
    backendMessage(backendError);
  }

  const select = el("action");
  const previous = select.value;
  const local = pending.filter(record => record.device === catalog?.device);
  const canRecoverBgp = catalog?.bgp && local.some(record => (
    record.bgp?.peer === catalog.bgp.peer && record.bgp.asn === catalog.bgp.asn
  ));
  const canRecoverPort = local.some(record => !record.bgp);

  for (const option of select.options) {
    const bgp = option.value.startsWith("bgp_");
    const supported = catalog?.actions?.includes(option.value) ?? true;
    const recoveryAllowed = option.value === "bgp_recover" ? canRecoverBgp : option.value === "recover" && canRecoverPort;
    option.hidden = !supported || (bgp && !catalog?.bgp) || (option.value === "bgp_recover" && !canRecoverBgp);
    option.disabled = option.hidden || (pending.length > 0 && !recoveryAllowed);
  }
  const recoveryGroup = el("action").querySelector("optgroup");
  recoveryGroup.hidden = [...recoveryGroup.children].every(option => option.hidden);

  if (!select.selectedOptions[0] || select.selectedOptions[0].disabled) {
    select.value = [...select.options].find(option => !option.disabled)?.value ?? "";
  }
  if (previous !== select.value) el("ack").checked = false;

  const action = actions[select.value];
  const blocked = !vendorAvailable || !connected || !catalog?.ready || liveRun !== null || starting;
  select.disabled = blocked || !action;
  el("hold-field").hidden = !action?.cycle;
  el("hold").disabled = blocked || !action?.cycle;
  const channel = el("channel");
  for (const option of channel.options) {
    option.disabled = option.value !== "udp" && !catalog?.outputs?.[option.value]?.ready;
    const text = {udp: "UDP · Syslog trực tiếp", rest: "REST API", file: "File · Tải log"}[option.value];
    const label = text + (option.disabled ? " · Chưa cấu hình" : "");
    if (option.textContent !== label) option.textContent = label;
  }
  if (channel.selectedOptions[0]?.disabled) channel.value = "udp";
  el("channel-field").hidden = !action?.cycle;
  el("channel-help").hidden = !action?.cycle;
  channel.disabled = blocked || !action?.cycle;
  const hint = channel.value === "udp"
    ? (catalog?.outputs?.file?.reason || catalog?.outputs?.rest?.reason || "Router gửi syslog qua relay UDP.")
    : "Giữ riêng đường thử này bằng cách dừng tiến trình chuyển tiếp UDP vào BE1 cho lượt thử.";
  setText("channel-help", hint);
  const fileOptions = Boolean(action?.cycle && channel.value === "file");
  const grouping = fileOptions && el("file-mode").value === "group";
  const group = fileGroups.get(fileGroupKey(select.value));
  el("file-options").hidden = !fileOptions;
  el("file-mode").disabled = blocked || !fileOptions;
  el("new-file-group").hidden = !grouping;
  el("new-file-group").disabled = blocked || !group;
  el("file-group-help").hidden = !grouping;
  setText("file-group-help", group ? "Lượt tiếp theo sẽ được thêm vào file nhóm." : "Lượt tiếp theo sẽ bắt đầu một file nhóm.");
  el("ack-field").hidden = !action?.changes;
  el("ack").disabled = blocked || !action?.changes;
  el("start").disabled = blocked || !action;
  el("stop-control").hidden = liveRun === null;
  el("stop-control").disabled = !connected || stoppingId !== null;
  setText("stop-control", stoppingId ? "Đang chờ dừng và khôi phục…" : "Dừng lượt đang chạy và thử khôi phục");
  setText("start", action?.title || "Chạy thao tác");
  setText("action-help", action?.hint || "Kiểm tra cấu hình backend để tiếp tục.");
  const supportsBgp = catalog?.actions?.includes("bgp_cycle") ?? true;
  el("bgp-help").hidden = !catalog?.ready || !supportsBgp || Boolean(catalog.bgp) || pending.length > 0;

  if (!vendorAvailable || !connected) return;
  if (catalog?.ready && pending.length) {
    backendMessage(local.length && action
      ? "Có lượt chưa xác nhận khôi phục. Chọn thao tác khôi phục trước khi chạy tiếp."
      : "Có lượt chưa xác nhận khôi phục. Xem console và thông tin peer trong lịch sử để trỏ backend về đúng thiết bị.");
  } else if (catalog) {
    backendMessage(catalog.ready ? "" : catalog.reason);
  }
}

function formatState(state) {
  if (!state) return "Chưa xác định";
  if (!state.session) return `${state.admin} / ${state.protocol}`;
  return state.session === "established" ? "Established" : state.session;
}

function renderRun(run) {
  if (!run) {
    if (shownId === null) return;
    shownId = null;
    setText("status", "Chưa chạy");
    delete el("status").dataset.state;
    setText("phase", "Chọn thao tác chỉ đọc để kiểm tra kết nối với thiết bị.");
    for (const id of ["run-target", "state", "be1-state", "run-log", "output-state", "download-syslog"]) el(id).hidden = true;
    return;
  }
  if (shownId !== run.run_id) el("run-log").open = false;
  shownId = run.run_id;
  setText("status", labels[run.status] || run.status);
  el("status").dataset.state = run.status;
  const target = run.bgp ? `Peer ${run.bgp.peer}` : run.interface;
  setText("run-target", [actions[run.action]?.title, run.device, target].filter(Boolean).join(" · "));
  el("run-target").hidden = false;
  setText("phase", run.phase);
  setText("before", formatState(run.before));
  setText("during", formatState(run.down));
  setText("after", formatState(run.after));
  el("during-state").hidden = !run.down;
  el("state").hidden = !(run.before || run.down || run.after);
  setText("be1-state", `BE1 · ${run.be1 || "Chưa đối soát"}`);
  el("be1-state").hidden = false;
  const output = run.output;
  const details = output ? [`${channelLabels[run.channel]} · Đã thu ${output.captured} bản tin`] : [];
  if (output && run.channel === "rest") {
    details.push(`BE1 nhận ${output.accepted}`, `Lỗi ${output.failed}`, `Chưa rõ ${output.unknown}`, `Chưa gửi ${output.unsent}`);
  }
  if (output && !output.complete) details.push("Chưa xác nhận đủ log xuống/lên");
  setText("output-state", details.join(" · "));
  el("output-state").hidden = !output;
  const download = el("download-syslog");
  download.hidden = !output?.file_ready;
  if (output?.file_ready) {
    download.href = run.file_group
      ? `/api/control/file-groups/${run.file_group}/syslog.log`
      : `/api/control/runs/${run.run_id}/syslog.log`;
    setText("download-syslog", run.file_group ? "Tải file log gộp" : "Tải file log");
  }
  el("run-log").hidden = !run.events.length;
  setText("events", run.events.map(event => `${event.at}  ${event.message}`).join("\n"));
}

function renderHistory() {
  el("run-history").hidden = records.length === 0;
  const key = JSON.stringify(records.map(record => [record.run_id, record.status, record.run_id === shownId]));
  if (key === historyKey) return;
  historyKey = key;
  const list = el("control-history");
  const focused = document.activeElement?.dataset?.runId;
  list.replaceChildren();
  for (const record of records) {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.runId = record.run_id;
    button.textContent = `${actions[record.action]?.title || record.action} · ${labels[record.status] || record.status}`;
    if (record.run_id === shownId) button.setAttribute("aria-current", "true");
    const time = document.createElement("time");
    time.dateTime = record.started_at;
    time.textContent = `${record.started_at.slice(0, 19).replace("T", " ")} UTC`;
    button.append(time);
    button.addEventListener("click", () => {
      selectedId = record.run_id;
      renderView();
    });
    const row = document.createElement("li");
    row.append(button);
    list.append(row);
    if (record.run_id === focused) button.focus();
  }
}

function renderView() {
  liveRun = records.find(record => !terminal.has(record.status)) || null;
  if (stoppingId && stoppingId !== liveRun?.run_id) {
    stoppingId = null;
    message("");
  }
  renderRun(records.find(record => record.run_id === selectedId) || liveRun || records[0]);
  renderHistory();
  updateControls();
}

async function refresh() {
  if (polling) return;
  polling = true;
  const version = revision;
  try {
    const [nextCatalog, nextRecords] = await Promise.all([
      request("/api/control/catalog"), request("/api/control/runs"),
    ]);
    if (version !== revision) return;
    catalog = nextCatalog;
    records = nextRecords;
    connected = true;
    backendError = "";
    const platform = [catalog.profile?.model, catalog.profile?.platform].filter(Boolean).join(" · ");
    setText("platform", platform);
    el("platform-field").hidden = !platform;
    setText("endpoint", catalog.device);
    setText("interface", catalog.interface || "");
    el("interface-field").hidden = !catalog.interface;
    el("bgp-target").hidden = !catalog.bgp;
    setText("bgp-peer", catalog.bgp ? `${catalog.bgp.peer} · AS ${catalog.bgp.asn}` : "");
    if (el("notice").textContent === "Đang kiểm tra backend…") message("");
    renderView();
  } catch (error) {
    if (version !== revision) return;
    connected = false;
    if (el("notice").textContent === "Đang kiểm tra backend…") message("");
    backendError = "Mất kết nối với backend. " + error.message;
    updateControls();
  } finally {
    polling = false;
  }
}

el("vendor-select").addEventListener("change", () => {
  el("ack").checked = false;
  message("");
  updateControls();
});

el("action").addEventListener("change", () => {
  el("ack").checked = false;
  message("");
  updateControls();
});

el("channel").addEventListener("change", () => {
  el("ack").checked = false;
  updateControls();
});

el("file-mode").addEventListener("change", updateControls);
el("new-file-group").addEventListener("click", () => {
  fileGroups.delete(fileGroupKey(el("action").value));
  updateControls();
});

el("control-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (el("start").disabled) return;
  const action = el("action").value;
  const config = actions[action];
  const channel = el("channel").value;
  const key = fileGroupKey(action);
  const grouping = config.cycle && channel === "file" && el("file-mode").value === "group";
  const acknowledged = config.changes && el("ack").checked;
  if (config.changes && !acknowledged) return message("Cần xác nhận quyền thao tác trên lab.", true);
  starting = true;
  message("");
  updateControls();
  try {
    const run = await request("/api/control/runs", {
      action, hold_seconds: config.cycle ? Number(el("hold").value) : 10, acknowledged: Boolean(acknowledged),
      ...(config.cycle ? {channel} : {}),
      ...(grouping ? {file_group: fileGroups.get(key) || "new"} : {}),
    });
    if (run.file_group) fileGroups.set(key, run.file_group);
    revision++;
    records = [run, ...records.filter(record => record.run_id !== run.run_id)];
    selectedId = null;
    el("ack").checked = false;
    renderView();
  } catch (error) {
    message(error.message, true);
  } finally {
    starting = false;
    updateControls();
  }
});

el("stop-control").addEventListener("click", async () => {
  if (!liveRun || el("stop-control").disabled) return;
  stoppingId = liveRun.run_id;
  updateControls();
  try {
    await request(`/api/control/runs/${stoppingId}/stop`, {});
  } catch (error) {
    stoppingId = null;
    message(error.message, true);
    updateControls();
  }
});

refresh();
setInterval(refresh, 2000);
