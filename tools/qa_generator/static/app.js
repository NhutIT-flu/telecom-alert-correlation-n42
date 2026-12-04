"use strict";
const $ = id => document.getElementById(id);
let catalog, activeRun = null, polling = null, busy = false, ready = false, busyAction = null, formRevision = 0;
const terminal = new Set(["completed", "completed_with_errors", "stopped", "failed", "interrupted"]);
const statuses = {queued:"ĐANG CHỜ",running:"ĐANG CHẠY",completed:"HOÀN TẤT",completed_with_errors:"CÓ LỖI",stopped:"ĐÃ DỪNG",failed:"THẤT BẠI",interrupted:"BỊ GIÁN ĐOẠN"};

function message(text, error = false) {
  $("message").textContent = text;
  $("message").classList.toggle("error", error);
  $("message").hidden = !text;
  $("message").setAttribute("role", error ? "alert" : "status");
  $("message").setAttribute("aria-live", error ? "assertive" : "polite");
}
function connection(state, text) {
  $("connection").dataset.state = state;
  $("connection").textContent = text;
}
async function api(path, body) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(),15000);
  try {
    const response = await fetch(path, {signal:controller.signal, ...(body === undefined ? {} : {
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)
    })});
    connection("connected","Đã kết nối QA");
    let value;
    try { value = await response.json(); }
    catch { throw new Error("Phản hồi không đúng định dạng. Kiểm tra dịch vụ QA rồi chọn Kết nối lại."); }
    if (!response.ok) {
      if (response.status === 403) throw new Error("Thao tác bị từ chối. Mở giao diện từ đúng địa chỉ dịch vụ QA.");
      throw new Error(value.error || `Yêu cầu thất bại (HTTP ${response.status}). Kiểm tra cấu hình rồi thử lại.`);
    }
    return value;
  } catch (error) {
    if (error.name === "AbortError" || error instanceof TypeError) {
      connection("error","Mất kết nối QA");
      throw new Error("Không nhận được phản hồi từ QA. Kiểm tra container rồi chọn Kết nối lại; không tự gửi lại lệnh sinh log.");
    }
    throw error;
  } finally { clearTimeout(timeout); }
}
function options(id, items) {
  const select = $(id);
  select.replaceChildren();
  for (const item of items) {
    const option = document.createElement("option");
    option.value = item.id;
    option.textContent = item.label;
    select.append(option);
  }
  select.disabled = !items.length;
}
function profile() { return catalog.platforms.find(p => p.id === $("platform").value); }
function setButtons() {
  $("generate").disabled = !ready || busy || Boolean(activeRun);
  $("preview").disabled = !ready || busy;
  $("preview").textContent = busyAction === "preview" ? "Đang xem trước…" : "Xem trước";
  $("generate").textContent = busyAction === "run" ? "Đang gửi yêu cầu…" : "Sinh log →";
  $("config").setAttribute("aria-busy",String(busy));
  $("action-note").textContent = activeRun ? "Đang có lần chạy. Dừng hoặc chờ hoàn tất để sinh tiếp." : busy ?
    "Đang xử lý yêu cầu…" : ready ? "Xem trước để kiểm tra trước khi sinh. Log chỉ gửi đến đích khi chọn Sinh log." :
    "Chưa thể sinh: lựa chọn này đang chờ mẫu log hoặc chưa được hỗ trợ.";
}
function invalidatePreview() {
  $("preview-count").textContent = "0 dòng";
  $("log-preview").textContent = "Cấu hình đã thay đổi. Chọn Xem trước để kiểm tra log tương ứng.";
  $("log-preview").classList.add("empty");
}
function vendorChanged() {
  const vendor = $("vendor").value;
  options("device", catalog.devices.map(d => ({...d,label:d.label + (
    catalog.platforms.some(p => p.vendor === vendor && p.device === d.id) ? "" : " · Đang phát triển")})));
  deviceChanged();
}
function deviceChanged() {
  const profiles = catalog.platforms.filter(p => p.vendor === $("vendor").value && p.device === $("device").value);
  options("platform", profiles.map(p => ({id:p.id,label:p.label + (p.ready ? "" : " · Chờ mẫu log")})));
  platformChanged();
}
function platformChanged() {
  const p = profile();
  const models = p?.models || [];
  options("model", [{id:"",label:!p ? "Chọn loại trước" : models.length ? "Chưa xác định" : "Chưa xác định · Chờ mẫu log"}, ...models]);
  $("model").disabled = !models.length;
  $("model-note").textContent = models.length ?
    "Chọn model phù hợp với thiết bị cần mô phỏng; có thể để chưa xác định." :
    "Danh mục model sẽ được bổ sung khi có log mẫu của loại đã chọn.";
  options("scenario", p ? [{id:"random",label:"Ngẫu nhiên · Trộn các tình huống đã hỗ trợ"}, ...p.scenarios.map(s => ({
    id:s.id,label:s.label + (s.ready ? "" : s.status === "developing" ? " · Đang phát triển" : " · Chờ mẫu log")
  }))] : []);
  scenarioChanged();
}
function scenarioChanged() {
  const p = profile(), s = p?.scenarios.find(s => s.id === $("scenario").value);
  const random = $("scenario").value === "random";
  ready = Boolean(p && (random ? p.scenarios.some(s => s.ready && !["kb07","kb08"].includes(s.id)) : s?.ready));
  options("variant", (s?.variants || ["standard"]).map(id => ({id,label:catalog.variants[id]})));
  $("variant").disabled = random || !p;
  $("availability").classList.toggle("ready", ready);
  $("availability").textContent = ready ? "Sẵn sàng · Có mẫu sinh cho lựa chọn này." : p ?
    "Chờ mẫu log · Chưa có bộ sinh phù hợp cho lựa chọn này. Bạn có thể xem danh mục, nhưng chưa thể sinh log." :
    "Đang phát triển · Chưa có nền tảng cho tổ hợp hãng và thiết bị này.";
  $("scenario-note").textContent = s?.note || "Chọn ngẫu nhiên trong các tình huống đã hỗ trợ; giữ nguyên từng chuỗi sự kiện.";
  const countMode = random || s?.id === "kb08";
  $("count-label").hidden = !countMode;
  $("count").disabled = !countMode;
  $("repeat-label").hidden = countMode;
  $("repeat").disabled = countMode;
  document.querySelectorAll(".rule-field").forEach(el => el.hidden = !["kb03","kb05"].includes(s?.id));
  if (s?.id === "kb03") { $("threshold").value = 50; $("window").value = 30; }
  else { $("threshold").value = 3; $("window").value = 300; }
  document.querySelectorAll("#steps li").forEach((el,i) => {
    const current = i === (ready ? 5 : p ? 4 : 2);
    el.classList.toggle("current",current);
    if (current) el.firstElementChild.setAttribute("aria-current","step");
    else el.firstElementChild.removeAttribute("aria-current");
  });
  invalidatePreview();
  if (!ready) $("log-preview").textContent = p ?
    `Chưa có log xem trước.\n\n${p.label} đang chờ mẫu sinh cho lựa chọn này.\nCần mẫu phù hợp trước khi xem trước hoặc phát log.` :
    "Chưa có nền tảng phù hợp.\n\nChọn hãng hoặc thiết bị khác để xem danh mục.";
  setButtons();
}
function modeChanged() {
  const mode = document.querySelector('input[name="mode"]:checked').value;
  $("udp-fields").hidden = mode !== "udp";
  $("http-field").hidden = mode !== "http";
  $("output-note").textContent = mode === "file" ?
    "Lưu generated.log, expected.jsonl và run.json trong logs/generator/<run_id>/." : mode === "udp" ?
    "Mỗi datagram một dòng log. Gửi thành công chưa chứng minh receiver đã nhận. Bản log vẫn được lưu tại máy." :
    "Profile N42-14: JSON raw_message + source. HTTP 2xx chưa chứng minh đã lưu DB. Không tự retry POST.";
}
function config() {
  const form = $("config");
  if (!form.reportValidity()) throw new Error("Kiểm tra các trường cấu hình.");
  const result = Object.fromEntries(new FormData(form));
  for (const key of ["count","repeat","rate","port","threshold","window"]) {
    result[key] = Number($(key).value);
  }
  result.start_time = new Date($("start-time").value + "Z").toISOString();
  return result;
}
async function showPreview() {
  const revision = formRevision;
  busy = true; busyAction = "preview"; setButtons(); message("");
  document.querySelector(".preview-section").setAttribute("aria-busy","true");
  try {
    const result = await api("/api/preview",config());
    if (revision !== formRevision) {
      invalidatePreview();
      message("Cấu hình đã đổi trong lúc tải. Chọn Xem trước để lấy log theo cấu hình mới.");
      return;
    }
    $("log-preview").classList.remove("empty");
    $("log-preview").textContent = result.lines.map(line => `[T+${line.offset_seconds.toFixed(3)}s] ${line.raw}`).join("\n");
    $("preview-count").textContent = `${result.lines.length} / ${result.planned} dòng`;
    message(`Dự kiến ${result.planned} bản tin; lịch sự kiện ${result.duration_seconds.toFixed(2)} giây. Chưa gửi log.`);
  } catch (error) { message(error.message,true); $("message").focus(); }
  finally {
    busy = false; busyAction = null; setButtons();
    document.querySelector(".preview-section").setAttribute("aria-busy","false");
  }
}
function displayRun(run) {
  $("run-status").textContent = statuses[run.status] || run.status;
  $("run-status").dataset.state = run.status;
  for (const key of ["generated","sent","errors"]) $(key).textContent = (run[key] || 0).toLocaleString("vi-VN");
  $("progress").max = run.planned || 1;
  $("progress").value = run.generated || 0;
  $("run-detail").textContent = `${run.run_id} · ${run.generated || 0}/${run.planned || 0} dòng · Chưa rõ kết quả: ${run.unknown_outcomes || 0}.` +
    (run.elapsed_seconds !== undefined ? ` Thời gian: ${run.elapsed_seconds}s. Nguồn phát: ${run.actual_rate} bản tin/s.` : "") +
    (run.last_error ? ` Lỗi: ${run.last_error}` : "") + " Chưa đối soát nhận/lưu DB.";
  const done = terminal.has(run.status);
  $("stop").hidden = done;
  $("downloads").hidden = !done;
  $("downloads").replaceChildren();
  if (done) for (const filename of ["generated.log","expected.jsonl","run.json"]) {
    const link = document.createElement("a");
    link.href = `/api/runs/${run.run_id}/files/${filename}`;
    link.textContent = filename;
    link.download = filename;
    $("downloads").append(link);
  }
}
function track(run) {
  clearTimeout(polling);
  displayRun(run);
  if (terminal.has(run.status)) { activeRun = null; setButtons(); refreshHistory(); return; }
  activeRun = run.run_id; setButtons();
  polling = setTimeout(async () => {
    try { track(await api(`/api/runs/${run.run_id}`)); }
    catch (error) { message(`Mất kết nối theo dõi: ${error.message}. Dùng Làm mới để kết nối lại.`,true); }
  },700);
}
async function refreshHistory() {
  $("history").setAttribute("aria-busy","true");
  $("refresh").disabled = true;
  $("refresh").textContent = "Đang tải…";
  try {
    const history = await api("/api/runs");
    $("history").replaceChildren();
    if (!history.length) {
      const empty = document.createElement("p");
      empty.className = "empty-history";
      empty.textContent = "Chưa có lần chạy. Kết quả sẽ được lưu tại đây sau khi bạn sinh log.";
      $("history").append(empty);
    }
    const table = document.createElement("table");
    const caption = document.createElement("caption");
    caption.textContent = "Chọn mã lần chạy để xem kết quả và tải tệp.";
    caption.className = "table-caption";
    table.append(caption);
    const head = table.createTHead().insertRow();
    for (const label of ["Lần chạy", "Nền tảng / đầu ra", "Trạng thái"]) {
      const th = document.createElement("th"); th.scope = "col"; th.textContent = label; head.append(th);
    }
    const tbody = table.createTBody();
    for (const run of history) {
      const row = tbody.insertRow();
      row.setAttribute("aria-current",String(run.run_id === activeRun));
      const first = row.insertCell();
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = run.run_id.slice(0,10);
      button.setAttribute("aria-label",`Xem lần chạy ${run.run_id}`);
      button.addEventListener("click",() => activeRun && activeRun !== run.run_id ?
        message("Đang theo dõi lần chạy khác. Hãy chờ hoặc dừng trước khi xem lịch sử.") : track(run));
      first.append(button);
      if (run.started_at) {
        const time = document.createElement("time");
        time.dateTime = run.started_at;
        time.textContent = new Date(run.started_at).toLocaleString("vi-VN");
        first.append(time);
      }
      row.insertCell().textContent = `${run.config?.platform || "—"}${run.config?.model ? " · " + run.config.model : ""} / ${(run.mode || run.config?.mode || "—").toUpperCase()}`;
      row.insertCell().textContent = statuses[run.status] || run.status;
    }
    if (history.length) $("history").append(table);
    const running = history.find(r => !terminal.has(r.status));
    if (running && !activeRun) track(running);
  } catch (error) {
    message(`Không tải được lịch sử. ${error.message}`,true);
    $("history").textContent = "Lịch sử chưa tải được. Chọn Làm mới để thử lại; kết quả đã lưu không bị xóa.";
  } finally {
    $("history").setAttribute("aria-busy","false");
    $("refresh").disabled = false;
    $("refresh").textContent = "Làm mới";
  }
}
$("config").addEventListener("submit",async event => {
  event.preventDefault(); busy = true; busyAction = "run"; setButtons(); message("");
  try { track(await api("/api/runs",config())); }
  catch (error) { message(error.message,true); $("message").focus(); await refreshHistory(); }
  finally { busy = false; busyAction = null; setButtons(); }
});
$("config").addEventListener("input",() => { formRevision++; invalidatePreview(); });
$("config").addEventListener("invalid",event => {
  const section = event.target.closest("details");
  if (section) section.open = true;
},true);
$("vendor").addEventListener("change",vendorChanged);
$("device").addEventListener("change",deviceChanged);
$("platform").addEventListener("change",platformChanged);
$("model").addEventListener("change",scenarioChanged);
$("scenario").addEventListener("change",scenarioChanged);
document.querySelectorAll('input[name="mode"]').forEach(input => input.addEventListener("change",modeChanged));
$("preview").addEventListener("click",showPreview);
$("refresh").addEventListener("click",async () => {
  await refreshHistory();
  if (activeRun) try { track(await api(`/api/runs/${activeRun}`)); } catch(error) { message(error.message,true); }
});
$("stop").addEventListener("click",async () => {
  if (!activeRun) return;
  $("stop").disabled = true;
  try { await api(`/api/runs/${activeRun}/stop`,{}); message("Đã yêu cầu dừng; đang hoàn tất bản tin hiện tại."); }
  catch(error) { message(error.message,true); }
  finally { $("stop").disabled = false; }
});
async function loadCatalog() {
  busy = true; setButtons();
  message("");
  $("reconnect").disabled = true;
  connection("loading","Đang kết nối…");
  try {
    catalog = await api("/api/catalog");
    options("vendor",catalog.vendors.map(v => ({...v,label:v.label + (v.status === "developing" ? " · Đang phát triển" : "")})));
    $("host").value = catalog.defaults.host;
    $("api-url").value = catalog.defaults.api_url;
    vendorChanged(); modeChanged(); await refreshHistory();
  } catch(error) {
    ready = false;
    connection("error","Không tải được danh mục");
    $("availability").textContent = "Chưa tải được danh mục. Kiểm tra container QA rồi chọn Kết nối lại.";
    $("availability").classList.remove("ready");
    message(`Không tải được danh mục: ${error.message}`,true);
  } finally { busy = false; $("reconnect").disabled = false; setButtons(); }
}
$("reconnect").addEventListener("click",loadCatalog);
loadCatalog();
