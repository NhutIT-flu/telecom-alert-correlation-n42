"use strict";

const el = id => document.getElementById(id);
const terminal = new Set(["completed", "stopped", "failed", "restore_required"]);
const actions = {
  check: {title: "Kiểm tra cổng", hint: "Kiểm tra kết nối console và trạng thái cổng."},
  cycle: {title: "Chạy KB-01", cycle: true, output: true, changes: true, hint: "Cổng phải up/up. Đóng console thủ công trước khi chạy."},
  port_down: {title: "KB-01 · Tắt cổng", output: true, changes: true, hint: "Cổng giữ trạng thái admin-down đến khi bạn chọn Bật cổng."},
  port_up: {title: "KB-01 · Bật cổng", output: true, changes: true, hint: "Bật lại cổng và xác nhận trạng thái up/up."},
  bgp_check: {title: "Kiểm tra peer BGP", hint: "Kiểm tra peer trước khi chạy KB-05."},
  bgp_cycle: {title: "Chạy KB-05", cycle: true, output: true, changes: true, hint: "Peer phải Established. Đóng console thủ công trước khi chạy."},
  bgp_down: {title: "KB-05 · Tạm dừng peer BGP", output: true, changes: true, hint: "Peer phải Established và sẽ giữ trạng thái tạm dừng đến khi bạn bật lại."},
  bgp_up: {title: "KB-05 · Bật lại peer BGP", output: true, changes: true, hint: "Bật lại peer BGP và chờ phiên về Established."},
  recover: {title: "Khôi phục cổng", changes: true, hint: "Bật lại cổng KB-01 và kiểm tra up/up."},
  bgp_recover: {title: "Khôi phục peer BGP", changes: true, hint: "Bật lại peer KB-05 và kiểm tra Established."},
};
const labels = {
  queued: "Đang chờ", running: "Đang thực hiện", completed: "Hoàn tất thao tác",
  stopped: "Đã dừng", failed: "Có lỗi", restore_required: "Cần khôi phục",
};
const channelLabels = {udp: "UDP", rest: "REST API", file: "File"};
let fileGroup = null;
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
let connectionId = null;
let changingConnection = false;

async function request(path, body) {
  const headers = {};
  if (connectionId) headers["X-N42-Console"] = connectionId;
  const options = {headers};
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    options.method = "POST";
    options.body = JSON.stringify(body);
  }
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

function updateControls() {
  const vendorSelect = el("vendor-select");
  const configuredVendor = catalog?.profile?.vendor?.toLowerCase() || "cisco";
  const pending = records.filter(record => record.status === "restore_required");
  const connectionBusy = Boolean(liveRun || starting || changingConnection);
  const vendorLocked = connectionBusy || pending.length > 0;
  if (vendorLocked) vendorSelect.value = configuredVendor;
  vendorSelect.disabled = vendorLocked;
  for (const option of vendorSelect.options) {
    const suffix = option.value === configuredVendor ? "" : " · Đang phát triển";
    const label = option.dataset.name + suffix;
    if (option.textContent !== label) option.textContent = label;
  }
  const vendorAvailable = vendorSelect.value === configuredVendor;
  el("connection-form").hidden = !vendorAvailable;
  for (const field of el("connection-form").querySelectorAll("input, button")) {
    field.disabled = connectionBusy || !connected;
  }
  el("disconnect-router").hidden = !connectionId || connectionId === "none";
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
    option.hidden = !supported || (option.value === "bgp_recover" && !canRecoverBgp);
    option.disabled = option.hidden || (bgp && !catalog?.bgp) || (pending.length > 0 && !recoveryAllowed);
  }
  const recoveryGroup = el("action").querySelector("optgroup");
  recoveryGroup.hidden = [...recoveryGroup.children].every(option => option.hidden);

  if (!select.selectedOptions[0] || select.selectedOptions[0].disabled) {
    select.value = [...select.options].find(option => !option.disabled)?.value ?? "";
  }
  if (previous !== select.value) el("ack").checked = false;

  const action = actions[select.value];
  const blocked = !vendorAvailable || !connected || !catalog?.ready || connectionBusy;
  select.disabled = blocked || !action;
  el("hold-field").hidden = !action?.cycle;
  el("hold").disabled = blocked || !action?.cycle;
  const channel = el("channel");
  for (const option of channel.options) {
    option.disabled = option.value === "file" && !catalog?.outputs?.file?.ready;
    const text = {udp: "UDP · Syslog", rest: "REST API", file: "File · Tải log"}[option.value];
    const label = text + (option.disabled ? " · Chưa cấu hình" : "");
    if (option.textContent !== label) option.textContent = label;
  }
  if (channel.selectedOptions[0]?.disabled) channel.value = "udp";
  el("channel-field").hidden = !action?.output;
  el("channel-help").hidden = !action?.output;
  channel.disabled = blocked || !action?.output;
  const udpOptions = Boolean(action?.output && channel.value === "udp");
  const restOptions = Boolean(action?.output && channel.value === "rest");
  const rest = catalog?.outputs?.rest;
  el("udp-destination").hidden = !udpOptions;
  el("udp-host").disabled = blocked || !udpOptions;
  el("udp-port").disabled = blocked || !udpOptions;
  el("rest-destination").hidden = !restOptions;
  el("rest-url").disabled = blocked || !restOptions;
  el("rest-url").placeholder = rest?.default_url || "http://192.0.2.10:8080/api/v1/events/ingest";
  setText("channel-help", udpOptions
    ? "Điền IP BE1 để chuyển tiếp qua relay. Cổng mặc định là 5514. Để trống cả hai ô để dùng đích trên router."
    : restOptions
      ? (rest?.reason || "Nhập URL BE1 được phép hoặc để trống để dùng URL đã cấu hình.")
      : "Web thu syslog qua relay để tạo file tải xuống.");
  const fileOptions = Boolean(action?.output && channel.value === "file");
  const grouping = fileOptions && el("file-mode").value === "group";
  el("file-options").hidden = !fileOptions;
  el("file-mode").disabled = blocked || !fileOptions;
  el("new-file-group").hidden = !grouping;
  el("new-file-group").disabled = blocked || !fileGroup;
  el("file-group-help").hidden = !grouping;
  setText("file-group-help", fileGroup
    ? "Lượt tiếp theo sẽ được thêm vào nhóm hiện tại, kể cả khi đổi kịch bản hoặc thiết bị."
    : "Lượt tiếp theo sẽ bắt đầu một nhóm file mới.");
  el("ack-field").hidden = !action?.changes;
  el("ack").disabled = blocked || !action?.changes;
  el("start").disabled = blocked || !action || (restOptions && !rest?.ready);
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
      : "Có lượt chưa xác nhận khôi phục. Xem thông tin trong lịch sử rồi kết nối lại đúng thiết bị.");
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
  if (output && run.channel === "udp") {
    details.push(`Đã gửi ${output.sent}`, `Lỗi ${output.failed}`, `Chưa gửi ${output.unsent}`);
  }
  if (output && !output.complete) details.push(actions[run.action]?.cycle
    ? "Chưa xác nhận đủ log xuống/lên"
    : "Chưa xác nhận đủ syslog cho thao tác");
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
for (const id of ["udp-host", "udp-port", "rest-url"]) {
  el(id).addEventListener("input", () => { el("ack").checked = false; });
}

el("file-mode").addEventListener("change", updateControls);
el("new-file-group").addEventListener("click", () => {
  fileGroup = null;
  updateControls();
});

async function changeConnection(path, body, status) {
  changingConnection = true;
  const feedback = el("connection-status");
  feedback.hidden = false;
  setText("connection-status", status);
  updateControls();
  try {
    const result = await request(path, body);
    connectionId = result.connection_id || "none";
    revision++;
    catalog = null;
    el("ack").checked = false;
    setText("connection-status", result.device ? `Đã kiểm tra console ${result.device}` : "Đã ngắt kết nối router.");
    await refresh();
  } catch (error) {
    setText("connection-status", error.message);
  } finally {
    changingConnection = false;
    updateControls();
  }
}

el("connection-form").addEventListener("submit", event => {
  event.preventDefault();
  if (el("connect-router").disabled) return;
  const password = el("console-password").value;
  el("console-password").value = "";
  changeConnection("/api/control/connect", {
    vendor: el("vendor-select").value,
    host: el("console-host").value.trim(),
    port: Number(el("console-port").value),
    username: el("console-username").value,
    password,
  }, "Đang kiểm tra console Cisco IOS XR…");
});

el("disconnect-router").addEventListener("click", () => {
  if (el("disconnect-router").disabled) return;
  changeConnection("/api/control/disconnect", {}, "Đang ngắt kết nối…");
});

el("control-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (el("start").disabled) return;
  const action = el("action").value;
  const config = actions[action];
  const channel = el("channel").value;
  const destination = {};
  if (config.output && channel === "udp") {
    const host = el("udp-host").value.trim();
    const port = el("udp-port").value;
    if (port && !host) return message("Điền IP BE1 cho cổng UDP đã nhập.", true);
    if (host) Object.assign(destination, {udp_host: host, udp_port: Number(port || "5514")});
  } else if (config.output && channel === "rest") {
    destination.rest_url = el("rest-url").value.trim() || catalog.outputs.rest.default_url;
  }
  const grouping = config.output && channel === "file" && el("file-mode").value === "group";
  const acknowledged = config.changes && el("ack").checked;
  if (config.changes && !acknowledged) return message("Cần xác nhận quyền thao tác trên lab.", true);
  starting = true;
  message("");
  updateControls();
  try {
    const run = await request("/api/control/runs", {
      action, hold_seconds: config.cycle ? Number(el("hold").value) : 10, acknowledged: Boolean(acknowledged),
      ...(config.output ? {channel} : {}),
      ...destination,
      ...(grouping ? {file_group: fileGroup || "new"} : {}),
    });
    if (run.file_group) fileGroup = run.file_group;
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
