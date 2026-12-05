"use strict";

const byId = id => document.getElementById(id);
const roleNames = {
  employee: "店員", store_manager: "店長", regional_manager: "區域經理", headquarters: "總部營運"
};
const messages = {
  invalid_credentials: "帳號或密碼不正確。",
  rejection_reason_required: "請填寫駁回原因。",
  too_many_stores: "每次最多比較 20 間門店。",
  invalid_request: "請檢查輸入資料格式。",
  staff_auth_required: "登入已過期。",
  store_forbidden: "此帳戶沒有這家門店的權限。",
  invalid_report_period: "時段不符。按小時最多查詢 7 日，按日最多查詢 31 日。",
  employee_today_only: "店員只可查看或申請修改門店當日的資料。",
  invalid_effective_time: "發生時間須早於送出申請的時間。",
  empty_adjustment: "請輸入入店或離店的修正數。",
  negative_footfall: "修正後的人流不能小於零。",
  order_not_available: "找不到原付款小票。",
  refund_target_forbidden: "此退款超出送件人可修改的日期範圍。",
  refund_exceeds_balance: "退款金額超出小票餘額。",
  refund_before_payment: "退款時間早於原付款時間。",
  return_target_forbidden: "此退貨超出送件人可修改的日期範圍。",
  return_before_payment: "退貨時間早於原付款時間。",
  closing_report_not_found: "這份營運總結不存在。",
  report_role_forbidden: "此帳戶沒有營運總結的權限。",
  review_forbidden: "此帳戶沒有審批這筆申請的權限。",
  author_scope_changed: "送件人的門店授權已有變更。",
  content_conflict: "這個編號已對應另一筆資料。",
  already_reviewed: "這筆申請已有審批結果。",
  rate_limited: "操作太頻密，請稍候再試。",
  shorten_export_period: "匯出筆數超過上限，請縮短日期範圍。",
};
const coverageNames = {complete: "完整", partial: "部分覆蓋", pending: "待補齊", unknown: "未有覆蓋"};
const changeNames = {"footfall.adjust": "人流修正", "pos.order_paid": "補登付款", "pos.refund_issued": "補登退款", "pos.return_recorded": "登記退貨"};
const reviewStatus = {pending: "待批", approved: "已核准", rejected: "已駁回"};
const number = new Intl.NumberFormat("zh-HK");
let changeOffset = 0, comparisonVersion = 0;
let profile, store, chart, offset = 0, revision = 0, activeRefresh, reviewRequest, changeDraft;

function setMessage(element, description, error = false) {
  element.textContent = description;
  element.dataset.error = error;
}

async function api(path, body) {
  const options = {cache: "no-store", headers: {"X-FaceTech-UI": "1"}};
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch("/api/v1" + path, options);
  if (response.ok) return response.json();
  const payload = await response.json().catch(() => ({}));
  const error = new Error(messages[payload.error] || "暫時無法完成操作。");
  error.status = response.status;
  throw error;
}

function money(amount, currency) {
  const format = new Intl.NumberFormat("zh-HK", {style: "currency", currency});
  return format.format(amount / (10 ** format.resolvedOptions().maximumFractionDigits)) + " " + currency;
}

function cashLabel(rows) {
  return rows.length ? rows.map(row => money(row.net_minor, row.currency)).join(" ／ ") : "—";
}

function localMinute(instant, timeZone, seconds = false) {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: seconds ? "2-digit" : undefined, hourCycle: "h23"
  }).formatToParts(instant);
  const fields = Object.fromEntries(parts.map(part => [part.type, part.value]));
  return fields.year + "-" + fields.month + "-" + fields.day + "T" + fields.hour + ":" + fields.minute + (seconds ? ":" + fields.second : "");
}

function localToUtc(value, zone) {
  if (value.length === 16) value += ":00";
  const wall = Date.parse(value + "Z");
  if (!Number.isFinite(wall)) throw new Error("請輸入有效的門店時間。");
  let instant = wall;
  for (let pass = 0; pass < 3; pass += 1) {
    instant += wall - Date.parse(localMinute(new Date(instant), zone, true) + "Z");
  }
  if (localMinute(new Date(instant), zone, true) !== value) throw new Error("此時間在該門店時區無效。");
  return new Date(instant).toISOString();
}

function dateText(value, zone = store?.timezone) {
  return value ? localMinute(new Date(value), zone).replace("T", " ") : "—";
}

function queryDates() {
  const from = byId("date-from").value;
  const end = Date.parse(byId("date-end").value + "T00:00:00Z");
  if (!from || !Number.isFinite(end) || from > byId("date-end").value) throw new Error("請選擇有效的日期範圍。");
  return new URLSearchParams({from, to: new Date(end + 86400000).toISOString().slice(0, 10)});
}

function table(id, headings, rows) {
  const container = byId(id);
  container.replaceChildren();
  if (!rows.length) {
    const empty = document.createElement("p");
    empty.textContent = "這段期間沒有紀錄。";
    container.append(empty);
    return;
  }
  const element = document.createElement("table");
  const top = element.createTHead().insertRow();
  headings.forEach(label => {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = label;
    top.append(cell);
  });
  const body = element.createTBody();
  rows.forEach(row => {
    const line = body.insertRow();
    row.forEach(value => {
      const cell = line.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? "—";
    });
  });
  container.append(element);
}

function resetReport() {
  for (const section of ["revenue", "traffic", "changes", "devices", "orders", "visits"]) {
    byId(section + "-status").replaceChildren();
  }
  chart?.destroy();
  chart = null;
  for (const id of ["footfall-table", "devices", "payments", "refunds", "changes", "comparison-table", "audit-table"]) {
    byId(id).replaceChildren();
  }
  for (const id of ["total-in", "total-out", "total-net", "total-visits"]) byId(id).textContent = "—";
  byId("coverage-summary").textContent = "";
  byId("change-count").textContent = "";
  for (const id of ["previous", "next", "changes-previous", "changes-next"]) byId(id).disabled = true;
  comparisonVersion++;
  byId("comparison-scope").textContent = "";
}

function clearReview() {
  byId("review-details").textContent = "";
  setMessage(byId("review-message"), "");
  byId("review-title").textContent = "";
  byId("review-form").reset();
  reviewRequest = null;
}

function clearDashboard() {
  profile = store = undefined;
  closingReports.select(null);
  resetReport();
  changeDraft = null;
  changeForm.reset();
  revision += 1;
  byId("portal").hidden = true;
  byId("account").hidden = true;
  byId("login").hidden = false;
  if (byId("review-dialog").open) byId("review-dialog").close();
  clearReview();
  byId("store").replaceChildren();
  byId("store-title").textContent = "";
  byId("staff-name").textContent = "";
}

function selectStore() {
  const preserveDates = store && profile.role !== "employee";
  changeOffset = 0;
  resetReport();
  setMessage(byId("report-status"), "正在載入門店資料…");
  store = profile.stores.find(item => item.id === byId("store").value);
  const day = localMinute(new Date(), store.timezone).slice(0, 10);
  for (const id of ["date-from", "date-end"]) {
    if (!preserveDates || !byId(id).value) byId(id).value = day;
    byId(id).disabled = profile.role === "employee";
  }
  byId("store-title").textContent = store.name + "門店營運";
  changeDraft = null;
  changeForm.reset();
  if (byId("review-dialog").open) byId("review-dialog").close();
  byId("change-form").hidden = true;
  byId("comparison-table").replaceChildren();
  offset = 0;
  closingReports.select(store, profile.role);
  refresh();
}

function showSession(person) {
  profile = person;
  byId("login").hidden = true;
  byId("account").hidden = false;
  byId("staff-name").textContent = person.username + " · " + roleNames[person.role];
  byId("portal").hidden = false;
  byId("store").replaceChildren(...person.stores.map(item => new Option(item.name, item.id)));
  byId("comparison").hidden = person.stores.length < 2;
  byId("compare-stores").replaceChildren(...person.stores.map((item, index) =>
    new Option(item.name, item.id, false, index < (person.stores.length <= 20 ? 20 : 2))));
  byId("audit").hidden = !person.member_audit;
  byId("workflow").hidden = person.role === "headquarters" || !person.stores.length;
  byId("new-change").hidden = !["employee", "store_manager"].includes(person.role);
  if (person.stores.length) selectStore();
  else setMessage(byId("report-status"), "此帳戶暫未獲分配門店。");
}

function coverageDetail(row) {
  const label = coverageNames[row.coverage_status] + " · " + row.covered_device_minutes + "／" + row.expected_device_minutes;
  if (row.coverage_status !== "partial" || !row.observed_periods?.length) return label;
  const detail = document.createElement("details");
  const summary = document.createElement("summary");
  summary.textContent = label;
  const times = row.observed_periods.map(([start, end]) => start.slice(0, 16).replace("T", " ") + " 至 " + end.slice(0, 16).replace("T", " "));
  detail.append(summary, ...times.map(time => {
    const line = document.createElement("div");
    line.textContent = time;
    return line;
  }));
  return detail;
}

function showTraffic(report) {
  const rows = report.rows;
  const covered = rows.reduce((sum, row) => sum + row.covered_device_minutes, 0);
  const expected = rows.reduce((sum, row) => sum + row.expected_device_minutes, 0);
  for (const direction of ["in", "out"]) {
    const total = report.summary["display_" + direction];
    byId("total-" + direction).textContent = total == null ? "未有資料" : number.format(total);
  }
  byId("coverage-summary").textContent = coverageNames[report.summary.coverage_status] +
    " · 截至 " + dateText(report.as_of) + " 已觀測 " + covered + "／" + expected + " 裝置分鐘" +
    (report.summary.scheduled_device_minutes > expected ? " · 全期排定 " + report.summary.scheduled_device_minutes : "");
  const shortSlot = row => report.bucket === "hour" ? row.start.slice(5, 16).replace("T", " ") : row.business_date;
  const displayCount = (row, key) => row["display_" + key];
  table("footfall-table", ["時段", "入店", "離店", "入／出修正", "覆蓋"], rows.map(row =>
    [shortSlot(row), displayCount(row, "in"), displayCount(row, "out"),
      row.adjustment_in + "／" + row.adjustment_out, coverageDetail(row)]));
  if (!window.Chart) return;
  const data = {
    labels: rows.map(shortSlot),
    datasets: [
      {label: "入店", data: rows.map(row => displayCount(row, "in")), borderColor: "#2859cc", backgroundColor: "#2859cc", tension: 0.18},
      {label: "離店", data: rows.map(row => displayCount(row, "out")), borderColor: "#08766c", backgroundColor: "#08766c", tension: 0.18}
    ],
  };
  if (chart) {
    chart.data = data;
    chart.update("none");
  } else {
    chart = new Chart(byId("traffic"), {
      type: "line", data,
      options: {responsive: true, maintainAspectRatio: false, animation: false,
        scales: {y: {beginAtZero: true, ticks: {precision: 0}}, x: {ticks: {maxTicksLimit: 12}}},
        plugins: {legend: {position: "bottom"}}}
    });
  }
}

function showDevices(rows) {
  const container = byId("devices");
  container.replaceChildren();
  if (!rows.length) container.textContent = "沒有已登記裝置。";
  for (const device of rows) {
    const article = document.createElement("article");
    article.className = "status-item";
    const title = document.createElement("strong");
    title.textContent = device.name;
    const state = document.createElement("p");
    const camera = {running: "鏡頭運作中", paused: "鏡頭暫停", error: "鏡頭處理異常"}[device.camera_state];
    let health = !device.active ? "已停用" : device.online ? "在線" : "離線";
    if (device.online && device.can_count && camera) health += " · " + camera;
    if (device.outbox_depth) health += " · 待補傳 " + device.outbox_depth + " 筆";
    if (Math.abs(device.clock_skew_seconds || 0) > 60) health += " · 時鐘待校準";
    state.textContent = health;
    state.className = device.online && device.camera_state !== "error" ? "good" : "bad";
    const timestamp = document.createElement("p");
    timestamp.textContent = "最近心跳 " + dateText(device.last_seen_at);
    article.append(title, state, timestamp);
    container.append(article);
  }
}

function showOrders(orders) {
  table("payments", ["小票", "付款時間", "付款金額", "累計退款"], orders.payments.map(row =>
    [row.pos_order_no, dateText(row.paid_at), money(row.amount_minor, row.currency), money(row.refunded_minor, row.currency)]));
  table("refunds", ["退款小票", "原票", "退款時間", "退款金額"], orders.refunds.map(row =>
    [row.pos_refund_no, row.pos_order_no, dateText(row.refunded_at), money(row.amount_minor, row.currency)]));
  byId("previous").disabled = offset === 0;
  byId("next").disabled = orders.payments.length < 25 && orders.refunds.length < 25;
}

function changeDetails(row) {
  const data = row.payload;
  if (row.kind === "footfall.adjust") return "入店 " + data.in_delta + "，離店 " + data.out_delta;
  if (row.kind === "pos.return_recorded") return [data.pos_order_no, data.pos_return_no, data.quantity + " 件"].join(" · ");
  return [data.pos_order_no, data.pos_refund_no, money(data.amount_minor, data.currency)].filter(Boolean).join(" · ");
}

function showChanges(page) {
  const rows = page.rows;
  byId("change-count").textContent = "待批 " + (page.pending || 0) + " 筆 · 共 " + (page.total || 0) + " 筆";
  byId("changes-previous").disabled = changeOffset === 0;
  byId("changes-next").disabled = changeOffset + rows.length >= (page.total || 0);
  table("changes", ["發生時間", "類型", "申請內容", "原因", "狀態", "審批"], rows.map(row => {
    const actions = document.createElement("span");
    actions.className = "review-actions";
    const reviewer = {employee: "store_manager", store_manager: "regional_manager"}[row.submitted_role];
    if (row.status === "pending" && profile.role === reviewer) {
      for (const [decision, label] of [["approve", "核准"], ["reject", "駁回"]]) {
        const button = document.createElement("button");
        button.className = "outline";
        button.textContent = label;
        button.onclick = () => {
          reviewRequest = {base: "/stores/" + store.id, id: row.id, decision};
          byId("review-title").textContent = label + "這筆申請";
          byId("review-details").textContent = changeNames[row.kind] + " · " + changeDetails(row) + " · " + row.reason;
          byId("review-form").reset();
          byId("reject-reason-field").hidden = decision !== "reject";
          byId("review-form").elements.reject_reason.required = decision === "reject";
          byId("review-form").elements.note.required = false;
          byId("review-dialog").showModal();
        };
        actions.append(button);
      }
    }
    if (row.review_note) actions.textContent = row.review_note;
    return [dateText(row.effective_at), changeNames[row.kind], changeDetails(row), row.reason, reviewStatus[row.status], actions];
  }));
}

async function refresh() {
  if (!store) return;
  const current = ++revision;
  try {
    if (profile.role === "employee") {
      const today = localMinute(new Date(), store.timezone).slice(0, 10);
      if (byId("date-from").value !== today) resetReport();
      byId("date-from").value = byId("date-end").value = today;
    }
    const dates = queryDates();
    const period = "?" + dates;
    const base = "/stores/" + store.id;
    activeRefresh = current;
    const statusFilter = byId("change-status-filter").value;
    const sections = [
      ["traffic", base + "/footfall" + period + "&bucket=" + byId("bucket").value, showTraffic],
      ["revenue", base + "/revenue" + period, data => { byId("total-net").textContent = cashLabel(data.totals); }],
      ["orders", base + "/orders" + period + "&limit=25&offset=" + offset, showOrders],
      ["devices", base + "/devices", data => showDevices(data.rows)],
      ["visits", base + "/visits" + period, data => {
        byId("total-visits").textContent = number.format(data.rows.reduce((sum, row) => sum + row.visit_count, 0));
      }],
    ];
    if (!byId("workflow").hidden) sections.push(["changes", base + "/changes?limit=25&offset=" + changeOffset +
      (statusFilter ? "&status=" + statusFilter : ""), data => {
      if (changeOffset && changeOffset >= data.total) {
        changeOffset = Math.max(0, Math.floor((data.total - 1) / 25) * 25);
        refresh();
      } else showChanges(data);
    }]);
    setMessage(byId("report-status"), store.name + " · " + dates.get("from") + " 至 " + byId("date-end").value + " · " + store.timezone);
    await Promise.all(sections.map(async ([section, path, render]) => {
      const status = byId(section + "-status");
      try {
        const data = await api(path);
        if (current !== revision) return;
        render(data);
        setMessage(status, dateText(data.as_of || new Date()) + " 更新");
      } catch (error) {
        if (current !== revision) return;
        if (error.status === 401 || error.status === 403) throw error;
        const retry = document.createElement("button");
        retry.type = "button";
        retry.textContent = "重試";
        retry.onclick = refresh;
        setMessage(status, "更新失敗：" + error.message + " ", true);
        status.append(retry);
      }
    }));
    if (current === revision) byId("report-status").textContent += " · 更新於 " + dateText(new Date());
  } catch (error) {
    if (current !== revision) return;
    revision++;
    if (error.status === 401) {
      clearDashboard();
    } else {
      resetReport();
      if (error.status === 403) {
        closingReports.select(null);
        if (byId("review-dialog").open) byId("review-dialog").close();
        clearReview();
      }
      setMessage(byId("report-status"), error.message, true);
    }
  } finally {
    if (activeRefresh === current) activeRefresh = null;
  }
}

byId("login-form").onsubmit = async event => {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  try {
    const form = event.currentTarget;
    await api("/auth/login", Object.fromEntries(new FormData(form)));
    form.reset();
    setMessage(byId("login-message"), "");
    showSession(await api("/me"));
  } catch (error) {
    setMessage(byId("login-message"), error.message, true);
  } finally {
    button.disabled = false;
  }
};

byId("sign-out").onclick = async () => {
  try {
    await api("/auth/logout", {});
    clearDashboard();
  } catch (error) {
    if (error.status === 401) clearDashboard();
    else setMessage(byId("report-status"), error.message, true);
  }
};

byId("store").onchange = selectStore;
for (const id of ["date-from", "date-end", "bucket"]) byId(id).onchange = () => {
  revision++;
  offset = 0;
  resetReport();
  setMessage(byId("report-status"), "日期或時段已變更，請更新報表。");
};
byId("change-status-filter").onchange = () => { changeOffset = 0; refresh(); };
byId("changes-previous").onclick = () => { changeOffset = Math.max(0, changeOffset - 25); refresh(); };
byId("changes-next").onclick = () => { changeOffset += 25; refresh(); };
byId("filters").onsubmit = event => {
  event.preventDefault();
  offset = 0;
  refresh();
};
byId("previous").onclick = () => { offset = Math.max(0, offset - 25); refresh(); };
byId("next").onclick = () => { offset += 25; refresh(); };

byId("compare-stores").onchange = () => {
  comparisonVersion++;
  byId("comparison-table").replaceChildren();
  byId("comparison-scope").textContent = "門店選擇已變更，請重新比較。";
};
byId("compare").onclick = async () => {
  const current = ++comparisonVersion;
  byId("comparison-table").replaceChildren();
  byId("comparison-scope").textContent = "";
  try {
    const dates = queryDates();
    const scope = dates.get("from") + " 至 " + byId("date-end").value;
    const selected = Array.from(byId("compare-stores").selectedOptions);
    if (selected.length < 2 || selected.length > 20) throw new Error("請選擇 2 至 20 間門店。");
    for (const item of selected) dates.append("store_id", item.value);
    const result = await api("/reports/compare?" + dates);
    if (current !== comparisonVersion) return;
    byId("comparison-scope").textContent = scope;
    table("comparison-table", ["門店", "入店", "離店", "會員到店", "收銀淨額", "覆蓋分鐘"], result.rows.map(row =>
      [row.store.name, row.in ?? "未有資料", row.out ?? "未有資料", row.visit_count, cashLabel(row.cash),
        coverageDetail(row)]));
  } catch (error) {
    if (current === comparisonVersion) setMessage(byId("comparison-scope"), error.message, true);
  }
};

byId("csv").onclick = async () => {
  if (!store) return;
  const viewer = profile;
  const selected = store;
  try {
    const query = queryDates();
    const kind = byId("export-kind").value;
    query.set("kind", kind);
    query.set("bucket", byId("bucket").value);
    const response = await fetch("/api/v1/stores/" + store.id + "/export.csv?" + query, {cache: "no-store"});
    if (!response.ok) {
      const error = await response.json();
      throw new Error(messages[error.error] || "無法匯出報表。");
    }
    const file = await response.blob();
    if (viewer !== profile || selected !== store) return;
    const url = URL.createObjectURL(file);
    const link = document.createElement("a");
    link.href = url;
    link.download = store.code + "-" + kind + ".csv";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) {
    setMessage(byId("report-status"), error.message, true);
  }
};

const changeForm = byId("change-form");
function changeDivisor() {
  return 10 ** new Intl.NumberFormat("zh-HK", {style: "currency", currency: store.currency}).resolvedOptions().maximumFractionDigits;
}

function previewChange() {
  const {kind, amount} = changeForm.elements;
  const cash = ["pos.order_paid", "pos.refund_issued"].includes(kind.value);
  byId("amount-preview").textContent = cash && amount.value && amount.validity.valid
    ? (kind.value === "pos.order_paid" ? "付款 " : "退款 ") + money(Math.round(Number(amount.value) * changeDivisor()), store.currency) : "";
}
changeForm.elements.amount.oninput = previewChange;

function showChangeFields() {
  const kind = changeForm.elements.kind.value;
  const count = kind === "footfall.adjust";
  const refund = kind === "pos.refund_issued";
  const returned = kind === "pos.return_recorded";
  byId("count-fields").hidden = !count;
  byId("pos-fields").hidden = count;
  byId("refund-field").hidden = !refund;
  byId("change-amount").hidden = returned;
  byId("change-return-no").hidden = byId("change-return-quantity").hidden = !returned;
  for (const field of changeForm.querySelectorAll("#count-fields input, #pos-fields input")) {
    field.disabled = Boolean(field.closest("[hidden]"));
  }
  const amount = changeForm.elements.amount;
  const divisor = changeDivisor();
  amount.step = amount.min = String(1 / divisor);
  amount.max = String(1000000000 / divisor);
  byId("change-currency").textContent = "金額（" + store.currency + "）";
  previewChange();
  changeForm.elements.order.required = !count;
  changeForm.elements.amount.required = !count && !returned;
  changeForm.elements.refund.required = refund;
  changeForm.elements.return_no.required = changeForm.elements.quantity.required = returned;
}
changeForm.elements.kind.onchange = showChangeFields;
byId("new-change").onclick = () => {
  changeForm.hidden = !changeForm.hidden;
  if (!changeForm.hidden) {
    setMessage(byId("change-message"), "");
    showChangeFields();
  }
};

changeForm.addEventListener("invalid", event => setMessage(byId("change-message"), event.target.validationMessage, true), true);
changeForm.onsubmit = async event => {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  try {
    const form = Object.fromEntries(new FormData(changeForm));
    let payload;
    if (form.kind === "footfall.adjust") {
      payload = {in_delta: Number(form.ins), out_delta: Number(form.outs)};
    } else if (form.kind === "pos.return_recorded") {
      payload = {pos_order_no: form.order.trim(), pos_return_no: form.return_no.trim(), quantity: Number(form.quantity)};
    } else {
      payload = {pos_order_no: form.order.trim(), currency: store.currency, amount_minor: Math.round(Number(form.amount) * changeDivisor())};
      if (form.kind === "pos.refund_issued") payload.pos_refund_no = form.refund.trim();
    }
    const body = {kind: form.kind, payload, reason: form.reason, effective_at: form.effective ? localToUtc(form.effective, store.timezone) : null};
    const key = store.id + JSON.stringify(body);
    if (changeDraft?.key !== key) changeDraft = {key, id: crypto.randomUUID()};
    await api("/stores/" + store.id + "/changes", {...body, request_id: changeDraft.id});
    changeDraft = null;
    changeForm.reset();
    changeForm.hidden = true;
    await refresh();
  } catch (error) {
    setMessage(byId("change-message"), error.message, true);
  } finally {
    button.disabled = false;
  }
};

byId("review-dialog").addEventListener("close", clearReview);
byId("cancel-review").onclick = () => byId("review-dialog").close();
byId("review-form").elements.reject_reason.onchange = event => {
  byId("review-form").elements.note.required = event.target.value.startsWith("其他");
};
byId("review-form").onsubmit = async event => {
  event.preventDefault();
  const body = new FormData(event.currentTarget);
  const button = event.submitter;
  button.disabled = true;
  try {
    const note = (body.get("note") || "").trim();
    const reason = reviewRequest.decision === "reject" ? body.get("reject_reason") : "";
    if (reason === "其他" && !note) {
      byId("review-form").elements.note.focus();
      throw new Error("請在備註說明駁回原因。");
    }
    const reviewNote = [reason, note].filter(Boolean).join(" · ");
    if (reviewNote.length > 500) throw new Error("原因及備註合計最多 500 字。");
    await api(reviewRequest.base + "/changes/" + reviewRequest.id + "/decision",
      {decision: reviewRequest.decision, note: reviewNote});
    byId("review-dialog").close();
    await refresh();
  } catch (error) {
    if (error.status === 401 || error.status === 403) {
      byId("review-dialog").close();
      await refresh();
    } else {
      setMessage(byId("review-message"), error.message, true);
    }
  } finally {
    button.disabled = false;
  }
};

byId("load-audit").onclick = async () => {
  const current = profile;
  try {
    const result = await api("/audit/member-access");
    if (profile !== current) return;
    table("audit-table", ["時間", "門店", "員工 ID", "會員 ID", "動作", "結果"], result.rows.map(row =>
      [dateText(row.recorded_at), profile.stores.find(item => item.id === row.store_id)?.name,
        row.staff_id, row.member_id, row.action, row.result]));
  } catch (error) {
    setMessage(byId("report-status"), error.message, true);
  }
};

api("/me").then(showSession).catch(() => {});
setInterval(() => {
  if (!document.hidden && !activeRefresh && store) refresh();
}, 10000);

document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !activeRefresh && store) refresh();
});
