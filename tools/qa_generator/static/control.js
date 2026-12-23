"use strict";

const el = id => document.getElementById(id);
const terminal = new Set(["completed", "completed_with_errors", "stopped", "failed", "restore_required", "interrupted"]);
const actions = {
  check: {title: "Kiểm tra cổng", hint: "Kiểm tra kết nối console và trạng thái cổng."},
  cycle: {title: "Chạy KB-01", cycle: true, output: true, changes: true, hint: "Cổng phải up/up. Đóng console thủ công trước khi chạy."},
  link_flap: {title: "Link Flap · Chạy đủ chuỗi tạo cảnh báo", output: true, changes: true, hint: "Cổng phải up/up. Đối chiếu rule physical đang áp dụng. UDP cần nhập đích BE1 để web thu và kiểm tra chuỗi log qua relay."},
  port_down: {title: "KB-01 · Tắt cổng", output: true, changes: true, hint: "Cổng giữ trạng thái admin-down đến khi bạn chọn Bật cổng."},
  port_up: {title: "KB-01 · Bật cổng", output: true, changes: true, hint: "Bật lại cổng và xác nhận trạng thái up/up."},
  bgp_check: {title: "Kiểm tra peer BGP", hint: "Kiểm tra peer trước khi chạy KB-05."},
  bgp_cycle: {title: "Chạy KB-05", cycle: true, output: true, changes: true, hint: "Peer phải Established. Đóng console thủ công trước khi chạy."},
  bgp_down: {title: "KB-05 · Tạm dừng peer BGP", output: true, changes: true, hint: "Peer phải Established và sẽ giữ trạng thái tạm dừng đến khi bạn bật lại."},
  bgp_up: {title: "KB-05 · Bật lại peer BGP", output: true, changes: true, hint: "Bật lại peer BGP và chờ phiên về Established."},
  recover: {title: "Khôi phục cổng", changes: true, hint: "Bật lại cổng KB-01 và kiểm tra up/up."},
  bgp_recover: {title: "Khôi phục peer BGP", changes: true, hint: "Bật lại peer KB-05 và kiểm tra Established."},
  kb02: {title: "Chạy KB-02", output: true, simulated: true, hint: "Phát lại mẫu Cisco IOS XR đã duyệt."},
  kb07: {title: "Chạy KB-07", output: true, simulated: true, hint: "Gửi mẫu lỗi rồi kiểm tra bản tin hợp lệ tiếp theo."},
  kb08: {title: "Chạy KB-08", output: true, simulated: true, hint: "Phát corpus Cisco/Juniper đã duyệt, luân phiên hai hãng."},
};
const labels = {
  queued: "Đang chờ", running: "Đang thực hiện", completed: "Hoàn tất thao tác",
  stopped: "Đã dừng", failed: "Có lỗi", restore_required: "Cần khôi phục",
  completed_with_errors: "Hoàn tất có lỗi", interrupted: "Bị gián đoạn",
};
const channelLabels = {udp: "UDP", rest: "REST API", file: "File"};
let fileGroup = null;
let simulationFileGroup = null;
let catalog = null;
let simulationCatalog = null;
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
let connectionId = "none";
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

function isSimulation(run) {
  return run?.source === "replay" || run?.source === "simulator";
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
  const deviceType = el("device-type");
  el("device-type-field").hidden = !vendorAvailable;
  deviceType.disabled = connectionBusy;
  el("connection-form").hidden = !vendorAvailable;
  for (const field of el("connection-form").querySelectorAll("input, button")) {
    field.disabled = connectionBusy || !connected;
  }
  el("disconnect-router").hidden = !connectionId || connectionId === "none";
  el("vendor-unavailable").hidden = vendorAvailable;
  if (!vendorAvailable) {
    setText("vendor-unavailable", `${vendorSelect.selectedOptions[0]?.dataset.name} · Đang phát triển`);
    backendMessage("");
  } else if (!connected && backendError) {
    backendMessage(backendError);
  }

  const select = el("action");
  const previous = select.value;
  const routerReady = vendorAvailable && catalog?.ready && deviceType.value === "xrv";
  const local = pending.filter(record => record.device === catalog?.device);
  const canRecoverBgp = catalog?.bgp && local.some(record => (
    record.bgp?.peer === catalog.bgp.peer && record.bgp.asn === catalog.bgp.asn
  ));
  const canRecoverPort = local.some(record => !record.bgp);

  for (const option of select.options) {
    if (actions[option.value]?.simulated) continue;
    const bgp = option.value.startsWith("bgp_");
    const supported = catalog?.actions?.includes(option.value) ?? true;
    const recoveryAllowed = option.value === "bgp_recover" ? canRecoverBgp : option.value === "recover" && canRecoverPort;
    option.hidden = option.value === "bgp_recover" && !canRecoverBgp;
    option.disabled = !routerReady || !supported || option.hidden || (bgp && !catalog?.bgp)
      || (pending.length > 0 && !recoveryAllowed);
    const label = option.dataset.label ?? option.textContent;
    option.dataset.label = label;
    const visibleLabel = label + (routerReady ? "" : " · Kết nối XRv để chạy");
    if (option.textContent !== visibleLabel) option.textContent = visibleLabel;
  }
  const recoveryGroup = select.querySelector("optgroup");
  recoveryGroup.hidden = [...recoveryGroup.children].every(option => option.hidden);

  if (!select.selectedOptions[0] || select.selectedOptions[0].disabled) {
    select.value = [...select.options].find(option => !option.disabled)?.value ?? "";
  }
  if (previous !== select.value) el("ack").checked = false;

  const action = actions[select.value];
  const simulated = Boolean(action?.simulated);
  const scenario = simulationCatalog?.scenarios?.[select.value];
  const isMalformed = select.value === "kb07";
  const isLoad = select.value === "kb08";
  const caseSelect = el("simulation-case");
  const testCase = caseSelect.value;
  const rawBinary = isMalformed && ["empty", "encoding"].includes(testCase);
  const sizeCase = isMalformed && testCase.endsWith("_limit");
  const blocked = !connected || connectionBusy || (simulated ? !scenario?.ready : !routerReady);
  select.disabled = !connected || connectionBusy;
  el("simulation-case-field").hidden = !isMalformed;
  caseSelect.disabled = !isMalformed || connectionBusy || !connected;
  el("byte-limit-field").hidden = !sizeCase;
  el("byte-limit").disabled = !sizeCase || blocked;
  el("load-fields").hidden = !isLoad;
  el("load-rate").disabled = !isLoad || connectionBusy || !connected;
  el("load-duration").disabled = !isLoad || connectionBusy || !connected;
  el("hold-field").hidden = !action?.cycle;
  el("hold").disabled = blocked || !action?.cycle;
  const linkFlap = select.value === "link_flap";
  el("link-flap-fields").hidden = !linkFlap;
  for (const input of el("link-flap-fields").querySelectorAll("input")) input.disabled = blocked || !linkFlap;
  const channel = el("channel");
  for (const option of channel.options) {
    if (simulated) {
      option.disabled = option.value === "rest" && (rawBinary || sizeCase || !simulationCatalog?.rest_url);
    } else {
      option.disabled = option.value === "file" && !catalog?.outputs?.file?.ready;
    }
    const text = {udp: "UDP · Syslog", rest: "REST API", file: "File · Tải log"}[option.value];
    const label = text + (option.disabled ? (simulated && (rawBinary || sizeCase) ? " · Ca kiểm tra byte" : " · Chưa cấu hình") : "");
    if (option.textContent !== label) option.textContent = label;
  }
  if (channel.selectedOptions[0]?.disabled) channel.value = "udp";
  el("channel-field").hidden = !action?.output;
  el("channel-help").hidden = !action?.output;
  channel.disabled = blocked || !action?.output;
  const udpOptions = Boolean(action?.output && channel.value === "udp");
  const restOptions = Boolean(action?.output && channel.value === "rest");
  const rest = simulated ? {default_url: simulationCatalog?.rest_url, ready: Boolean(simulationCatalog?.rest_url)} : catalog?.outputs?.rest;
  el("udp-destination").hidden = !udpOptions;
  el("udp-host").disabled = blocked || !udpOptions;
  el("udp-port").disabled = blocked || !udpOptions;
  el("rest-destination").hidden = !restOptions;
  el("rest-url").disabled = blocked || !restOptions;
  el("rest-url").placeholder = rest?.default_url || "http://192.0.2.10:8080/api/v1/events/ingest";
  setText("channel-help", udpOptions
    ? (simulated ? "Điền IP UDP của BE1 đã được cấp phép. Cổng mặc định là 5514."
      : linkFlap ? "Link Flap cần nhập IP BE1 đã được cấp phép để chuyển tiếp và kiểm tra chuỗi log qua relay. Cổng mặc định là 5514. Không để trống IP BE1."
      : "Điền IP BE1 để chuyển tiếp qua relay. Cổng mặc định là 5514. Để trống cả hai ô để dùng đích trên router.")
    : restOptions
      ? (rest?.reason || "Nhập URL BE1 được phép hoặc để trống để dùng URL đã cấu hình.")
      : (simulated ? "Tạo tệp để tải xuống và phát lại vào BE1." : "Web thu syslog qua relay để tạo file tải xuống."));
  const fileOptions = Boolean(action?.output && channel.value === "file");
  const grouping = fileOptions && !rawBinary && el("file-mode").value === "group";
  const activeGroup = simulated ? simulationFileGroup : fileGroup;
  el("file-options").hidden = !fileOptions || rawBinary;
  el("file-mode").disabled = blocked || !fileOptions || rawBinary;
  el("new-file-group").hidden = !grouping;
  el("new-file-group").disabled = blocked || !activeGroup;
  el("file-group-help").hidden = !grouping;
  setText("file-group-help", activeGroup
    ? "Lượt tiếp theo sẽ được thêm vào nhóm file hiện tại."
    : "Lượt tiếp theo sẽ bắt đầu một nhóm file mới.");
  el("ack-field").hidden = !action?.changes;
  el("ack").disabled = blocked || !action?.changes;
  el("start").disabled = blocked || !action || (restOptions && !rest?.ready);
  el("stop-control").hidden = liveRun === null;
  el("stop-control").disabled = !connected || stoppingId !== null;
  setText("stop-control", isSimulation(liveRun)
    ? (stoppingId ? "Đang dừng bộ phát…" : "Dừng bộ phát")
    : (stoppingId ? "Đang chờ dừng và khôi phục…" : "Dừng lượt đang chạy và thử khôi phục"));
  setText("start", action?.title || "Chạy thao tác");
  const nexusSelected = deviceType.value === "nexus" || catalog?.profile?.model === "Nexus";
  const missing = scenario?.missing?.map(name => `inputs/${name}`).join(", ");
  setText("action-help", simulated
    ? (!simulationCatalog ? "Chưa đọc được cấu hình của bộ giả lập."
      : missing ? `Cần thêm dữ liệu đã duyệt vào thư mục kết quả: ${missing}.` : action.hint)
    : (nexusSelected ? "Nexus hỗ trợ xác minh console. Các thao tác KB-01 và KB-05 dùng XRv."
      : action?.hint || "Kết nối XRv để chạy thao tác router."));
  const supportsBgp = catalog?.actions?.includes("bgp_cycle") ?? true;
  el("bgp-help").hidden = simulated || !catalog?.ready || !supportsBgp || Boolean(catalog.bgp) || pending.length > 0;

  if (!vendorAvailable || !connected) return;
  if (catalog?.ready && pending.length) {
    backendMessage(local.length && action
      ? "Có lượt chưa xác nhận khôi phục. Chọn thao tác khôi phục trước khi chạy tiếp."
      : "Có lượt chưa xác nhận khôi phục. Xem thông tin trong lịch sử rồi kết nối lại đúng thiết bị.");
  } else if (catalog) {
    backendMessage(catalog.ready || simulated ? "" : catalog.reason);
  }
}

function formatState(state) {
  if (!state) return "Chưa xác định";
  if (!state.session) return `${state.admin} / ${state.protocol}`;
  return state.session === "established" ? "Established" : state.session;
}

function renderSimulation(run) {
  for (const id of ["state", "run-log", "be1-state"]) el(id).hidden = true;
  const source = run.source === "replay" ? "Mẫu phát lại" : "Bộ giả lập";
  setText("run-target", `${actions[run.scenario].title} · ${source} · ${channelLabels[run.mode]}`);
  setText("phase", run.last_error || (terminal.has(run.status)
    ? "Đối chiếu kết quả ở BE1 để xác nhận xử lý và lưu."
    : "Đang chạy bộ phát, không cần kết nối console."));
  const details = [`Đã tạo ${run.generated}/${run.planned} bản tin`];
  if (run.mode === "udp") details.push(`Đã gửi UDP ${run.sent} · Chờ đối soát bộ nhận`);
  if (run.mode === "rest") details.push(`BE1 tiếp nhận ${run.accepted ?? 0}`);
  if (run.mode !== "file") details.push(`Lỗi ${run.errors} · Chưa rõ ${run.unknown_outcomes}`);
  if (run.scenario === "kb08" && run.mode !== "file" && run.actual_rate !== undefined) {
    details.push(`Tốc độ gửi thực ${run.actual_rate} bản tin/giây`);
  }
  if (run.mode === "file") details.push("Tệp dùng để phát lại vào BE1");
  el("output-state").hidden = false;
  setText("output-state", details.join(" · "));
  const ready = terminal.has(run.status);
  const base = `/api/runs/${run.run_id}/files`;
  const log = el("download-syslog");
  log.hidden = !ready || !run.file_ready;
  log.href = run.file_group ? `/api/simulations/file-groups/${run.file_group}/syslog.log` : `${base}/generated.log`;
  const fileLabel = run.file_group ? "Tải file log gộp" : (run.binary_ready ? "Tải mẫu đối chứng" : "Tải file log");
  const udpLabel = run.binary_ready ? "Tải bản sao log phía phát (mẫu đối chứng)" : "Tải bản sao log phía phát";
  setText("download-syslog", run.mode === "udp" ? udpLabel : fileLabel);
  for (const [id, filename, available] of [
    ["download-binary", "payload.bin", run.binary_ready],
    ["download-report", "run.json", run.elapsed_seconds !== undefined || run.status === "interrupted"],
    ["download-evidence", "expected.jsonl", run.payload_counts_ready || (run.scenario === "kb07" && run.generated > 0)],
  ]) {
    const link = el(id);
    link.hidden = !ready || !available;
    link.href = `${base}/${filename}`;
  }
  setText("download-evidence", run.payload_counts_ready ? "Tải số lượng theo mã băm bản tin" : "Tải đối soát từng mẫu");
}

function renderRun(run) {
  for (const id of ["download-binary", "download-report", "download-evidence"]) el(id).hidden = true;
  if (!run) {
    if (shownId === null) return;
    shownId = null;
    setText("status", "Chưa chạy");
    delete el("status").dataset.state;
    setText("phase", "Chọn kịch bản để bắt đầu.");
    for (const id of ["run-target", "state", "be1-state", "run-log", "output-state", "download-syslog"]) el(id).hidden = true;
    return;
  }
  if (shownId !== run.run_id) el("run-log").open = false;
  shownId = run.run_id;
  setText("status", labels[run.status] || run.status);
  el("status").dataset.state = run.status;
  el("run-target").hidden = false;
  if (isSimulation(run)) {
    renderSimulation(run);
    return;
  }
  const target = run.bgp ? `Peer ${run.bgp.peer}` : run.interface;
  setText("run-target", [actions[run.action]?.title, "Router", run.device, target].filter(Boolean).join(" · "));
  setText("phase", run.phase);
  if (run.action === "link_flap" && run.cycles_total) {
    setText("phase", `${run.phase} · Chu kỳ ${run.cycles_completed ?? 0}/${run.cycles_total}`);
  }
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
    const title = actions[record.action || record.scenario]?.title;
    button.textContent = `${title} · ${labels[record.status] || record.status}`;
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
  const active = records.filter(record => !terminal.has(record.status));
  liveRun = active.find(record => !isSimulation(record)) || active[0] || null;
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
    const [[nextCatalog, nextRecords], [simulations, simulator]] = await Promise.all([
      Promise.all([request("/api/control/catalog"), request("/api/control/runs")]),
      Promise.allSettled([request("/api/runs"), request("/api/simulations/catalog")]),
    ]);
    if (version !== revision) return;
    catalog = nextCatalog;
    simulationCatalog = simulator.value ?? null;
    const simulationRecords = simulations.value?.filter(isSimulation) ?? records.filter(isSimulation);
    records = [...nextRecords, ...simulationRecords].sort((a, b) => b.started_at.localeCompare(a.started_at));
    const cases = el("simulation-case");
    if (simulationCatalog && !cases.options.length) {
      for (const [id, label] of Object.entries(simulationCatalog.scenarios.kb07.cases)) {
        cases.add(new Option(label, id));
      }
    }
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

el("device-type").addEventListener("change", () => {
  el("ack").checked = false;
  el("link-flap-verified").checked = false;
  el("connection-status").hidden = true;
  updateControls();
});

el("action").addEventListener("change", () => {
  el("ack").checked = false;
  el("link-flap-verified").checked = false;
  message("");
  updateControls();
});

el("channel").addEventListener("change", () => {
  el("ack").checked = false;
  updateControls();
});
for (const id of ["udp-host", "udp-port", "rest-url", "link-flap-threshold", "link-flap-window", "link-flap-pause"]) {
  el(id).addEventListener("input", () => { el("ack").checked = false; });
}
for (const id of ["link-flap-threshold", "link-flap-window"]) {
  el(id).addEventListener("input", () => { el("link-flap-verified").checked = false; });
}

el("file-mode").addEventListener("change", updateControls);
el("simulation-case").addEventListener("change", updateControls);
el("new-file-group").addEventListener("click", () => {
  if (actions[el("action").value]?.simulated) simulationFileGroup = null;
  else fileGroup = null;
  updateControls();
});

async function changeConnection(path, body, status) {
  changingConnection = true;
  const feedback = el("connection-status");
  feedback.hidden = false;
  feedback.classList.remove("error");
  setText("connection-status", status);
  updateControls();
  try {
    const result = await request(path, body);
    connectionId = result.connection_id || "none";
    revision++;
    catalog = null;
    el("ack").checked = false;
    el("link-flap-verified").checked = false;
    if (result.device) el("console-password").value = "";
    setText("connection-status", result.device
      ? `Đã kết nối Cisco ${result.profile.model} tại ${result.device}.`
      : "Đã ngắt kết nối thiết bị.");
    await refresh();
  } catch (error) {
    setText("connection-status", error.message);
    feedback.classList.add("error");
  } finally {
    changingConnection = false;
    updateControls();
  }
}

el("connection-form").addEventListener("submit", event => {
  event.preventDefault();
  if (el("connect-router").disabled) return;
  changeConnection("/api/control/connect", {
    vendor: el("vendor-select").value,
    device_type: el("device-type").value,
    host: el("console-host").value.trim(),
    port: Number(el("console-port").value),
    username: el("console-username").value,
    password: el("console-password").value,
  }, "Đang kiểm tra loại thiết bị trên cổng console…");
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
    if (!host && (port || config.simulated || action === "link_flap")) return message("Điền IP UDP đã được cấp phép của BE1.", true);
    if (host) Object.assign(destination, {udp_host: host, udp_port: Number(port || "5514")});
  } else if (config.output && channel === "rest") {
    const defaultUrl = config.simulated ? simulationCatalog.rest_url : catalog.outputs.rest.default_url;
    destination.rest_url = el("rest-url").value.trim() || defaultUrl;
  }
  const grouping = config.output && channel === "file" && !el("file-options").hidden && el("file-mode").value === "group";
  const acknowledged = config.changes && el("ack").checked;
  if (config.changes && !acknowledged) return message("Cần xác nhận quyền thao tác trên lab.", true);
  if (action === "link_flap" && !el("link-flap-verified").checked) {
    return message("Cần đối chiếu rule đang áp dụng tại hệ thống nhận và xác nhận thông số.", true);
  }
  starting = true;
  message("");
  updateControls();
  try {
    const simulated = config.simulated;
    const body = simulated ? {
      scenario: action, channel, ...destination,
      ...(action === "kb07" ? {case: el("simulation-case").value, byte_limit: Number(el("byte-limit").value)} : {}),
      ...(action === "kb08" ? {rate: Number(el("load-rate").value), duration: Number(el("load-duration").value)} : {}),
      ...(grouping ? {file_group: simulationFileGroup || "new"} : {}),
    } : {
      action, hold_seconds: config.cycle ? Number(el("hold").value) : 10, acknowledged: Boolean(acknowledged),
      ...(config.output ? {channel} : {}),
      ...destination,
      ...(grouping ? {file_group: fileGroup || "new"} : {}),
      ...(action === "link_flap" ? {
        hold_seconds: Number(el("link-flap-pause").value),
        link_flap_rule: {
          min_transitions: Number(el("link-flap-threshold").value),
          window_seconds: Number(el("link-flap-window").value),
          interface_layer: "physical", verified: el("link-flap-verified").checked,
        },
      } : {}),
    };
    const run = await request(simulated ? "/api/simulations/runs" : "/api/control/runs", body);
    if (run.file_group) {
      if (simulated) simulationFileGroup = run.file_group;
      else fileGroup = run.file_group;
    }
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
    const base = isSimulation(liveRun) ? "/api/runs" : "/api/control/runs";
    await request(`${base}/${stoppingId}/stop`, {});
  } catch (error) {
    stoppingId = null;
    message(error.message, true);
    updateControls();
  }
});

refresh();
setInterval(refresh, 2000);
