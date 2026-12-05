"use strict";

(() => {
  const el = id => document.getElementById(id);
  const panel = el("closing-panel");
  const cadence = el("closing-cadence");
  const choices = el("closing-date");
  const period = el("closing-period");
  const status = el("closing-status");
  let branch = null;
  let revision = 0, receiptOffset = 0, receiptVersion = 0, receiptReport;
  function clearReceipts() {
    receiptVersion++;
    receiptReport = null;
    receiptOffset = 0;
    el("closing-reconciliation").textContent = "";
    el("closing-receipts").replaceChildren();
    el("closing-receipts-prev").hidden = el("closing-receipts-next").hidden = true;
  }

  function wipeDetail() {
    clearReceipts();
    el("closing-detail").hidden = true;
    el("closing-time").textContent = "";
    el("closing-metrics").replaceChildren();
    for (const id of ["closing-cash", "closing-staff", "closing-days", "closing-observations", "closing-actions"]) {
      el(id).replaceChildren();
    }
    el("closing-ai-summary").textContent = "";
    el("closing-ai-status").textContent = "";
  }

  function heading(label, value) {
    const cell = document.createElement("div");
    const term = document.createElement("dt");
    const data = document.createElement("dd");
    term.textContent = label;
    data.textContent = value;
    cell.append(term, data);
    return cell;
  }

  function textList(id, items) {
    el(id).replaceChildren(...items.map(text => {
      const line = document.createElement("li");
      line.textContent = text;
      return line;
    }));
  }

  function trafficValue(row, key) {
    if ("display_" + key in row) return row["display_" + key] ?? "未有資料";
    const complete = row.expected_device_minutes > 0 && row.expected_device_minutes === row.covered_device_minutes;
    return row.covered_device_minutes && (row[key] || complete) ? row[key] : "未有資料";
  }

  function render(record) {
    const facts = record.facts;
    const traffic = facts.traffic;
    const observed = el("closing-periods");
    observed.replaceChildren();
    if (traffic.observed_periods?.length && traffic.coverage_status === "partial") {
      const detail = coverageDetail(traffic);
      if (detail instanceof Node) observed.append(detail);
    }
    const monthly = record.cadence === "monthly";
    const coverage = traffic.expected_device_minutes
      ? number.format(traffic.covered_device_minutes) + "／" + number.format(traffic.expected_device_minutes) + " 裝置分鐘"
      : "未有覆蓋資料";
    el("closing-time").textContent = "資料截至 " + dateText(record.cutoff_at, branch.timezone)
      + " · 保存於 " + dateText(record.generated_at, branch.timezone);
    el("closing-metrics").replaceChildren(
      heading("入店／離店", trafficValue(traffic, "in") + "／" + trafficValue(traffic, "out")),
      heading("鏡頭覆蓋", coverage),
      heading("退款單／退貨單", facts.refund_count + "／" + facts.return_count),
      heading("人工申報退貨件數", number.format(facts.returned_units)),
      heading("打卡員工", number.format(facts.staff_count) + " 人"),
      heading(monthly ? "打卡人次" : "付款小票", number.format(monthly ? facts.check_in_count : facts.payment_count)),
    );
    table("closing-cash", ["貨幣", "營業額", "退款金額", "淨營業額"], facts.cash.map(row =>
      [row.currency, money(row.paid_minor, row.currency), money(row.refund_minor, row.currency),
        money(row.net_minor, row.currency)]));
    el("closing-staff-block").hidden = monthly;
    el("closing-month-block").hidden = !monthly;
    if (monthly) {
      table("closing-days", ["營業日", "入店", "離店", "已觀測裝置分鐘", "淨營業額"], facts.days.map(
        row => [row.date, trafficValue(row, "in"), trafficValue(row, "out"), row.covered_device_minutes, Object.entries(row.net_minor)
          .map(([currency, net]) => money(net, currency)).join(" ／ ") || "—"]));
      el("closing-ai-summary").textContent = record.analysis?.summary || "";
      textList("closing-observations", record.analysis?.observations || []);
      textList("closing-actions", record.analysis?.actions || []);
      el("closing-ai-result").hidden = !record.analysis;
      el("closing-ai-status").textContent = record.analysis
        ? "生成於 " + dateText(record.analysed_at, branch.timezone) : "等待本機模型生成。";
    } else {
      table("closing-staff", ["員工帳號", "上班打卡"], facts.staff.map(
        row => [row.username, dateText(row.checked_in_at, branch.timezone)]));
    }
    el("closing-detail").hidden = false;
  }

  function label(report) {
    const period = report.cadence === "monthly" ? report.period_start.slice(0, 7) : report.period_start;
    const version = report.phase === "snapshot" ? "23:59 快照" : report.cadence === "monthly" ? "全月版" : "全天版";
    return period + " · " + version;
  }

  function showError(error, current) {
    if (current !== revision) return;
    wipeDetail();
    if ([401, 403].includes(error.status)) {
      choices.replaceChildren();
      choices.disabled = true;
      branch = null;
      panel.hidden = true;
      return;
    }
    setMessage(status, error.message, true);
  }

  async function loadReceipts(id) {
    if (receiptReport !== id) clearReceipts();
    receiptReport = id;
    const version = ++receiptVersion;
    try {
      const data = await api("/stores/" + branch.id + "/closing-reports/" + id + "/reconciliation?offset=" + receiptOffset);
      if (version !== receiptVersion) return;
      setMessage(el("closing-reconciliation"), "結單後補入 " + cashLabel(data.differences) + "，共 " +
        data.count + " 張付款或退款小票。" + (data.complete_detail ? "" : "此舊結單只可追溯升級後補入的小票。"));
      el("closing-receipts").replaceChildren();
      if (data.rows.length) table("closing-receipts", ["補入小票", "類型", "交易時間", "淨額變動"], data.rows.map(row => {
        const details = document.createElement("details");
        const title = document.createElement("summary");
        title.textContent = row.receipt;
        details.append(title, "原付款小票 " + row.pos_order_no + " · " + dateText(row.paid_at) + " · " + money(row.original_minor, row.currency));
        return [details, row.kind === "refund" ? "退款" : "付款", dateText(row.at), money(row.amount_minor, row.currency)];
      }));
      el("closing-receipts-prev").hidden = receiptOffset === 0;
      el("closing-receipts-next").hidden = !data.more;
    } catch (error) {
      if (version !== receiptVersion) return;
      clearReceipts();
      setMessage(el("closing-reconciliation"), "對帳明細未能載入，請重新載入。", true);
    }
  }

  el("closing-receipts-prev").onclick = () => { receiptOffset = Math.max(0, receiptOffset - 50); loadReceipts(receiptReport); };
  el("closing-receipts-next").onclick = () => { receiptOffset += 50; loadReceipts(receiptReport); };

  async function loadReport(current, id) {
    const record = await api("/stores/" + branch.id + "/closing-reports/" + id);
    if (current !== revision) return;
    render(record);
    loadReceipts(id);
    setMessage(status, "");
  }

  async function loadIndex(reset = false) {
    if (!branch) return;
    const current = ++revision;
    if (reset) {
      wipeDetail();
      setMessage(status, "正在載入營運總結…");
    }
    const selected = reset ? "" : choices.value;
    const query = new URLSearchParams({cadence: cadence.value});
    if (period.value) query.set("period", period.value.length === 7 ? period.value + "-01" : period.value);
    try {
      const index = await api("/stores/" + branch.id + "/closing-reports?" + query);
      if (current !== revision) return;
      choices.replaceChildren(...index.rows.map(report => new Option(label(report), report.id)));
      choices.disabled = index.rows.length === 0;
      if (!index.rows.length) {
        wipeDetail();
        setMessage(status, period.value ? "所選日期沒有報告。" : "此門店暫未有這類報告。系統於門店當地 23:59 開始結單。");
        return;
      }
      if (index.rows.some(report => report.id === selected)) choices.value = selected;
      await loadReport(current, choices.value);
    } catch (error) {
      showError(error, current);
    }
  }

  window.closingReports = {
    select(store, role) {
      revision += 1;
      branch = store && ["store_manager", "regional_manager"].includes(role) ? store : null;
      panel.hidden = !branch;
      wipeDetail();
      choices.replaceChildren();
      choices.disabled = true;
      period.value = "";
      setMessage(status, "");
      if (branch) loadIndex(true);
    }
  };

  cadence.addEventListener("change", () => {
    period.value = "";
    period.type = cadence.value === "monthly" ? "month" : "date";
    loadIndex(true);
  });
  period.addEventListener("change", () => loadIndex(true));
  el("closing-refresh").addEventListener("click", () => loadIndex());
  choices.addEventListener("change", async () => {
    if (!branch || !choices.value) return;
    const current = ++revision;
    wipeDetail();
    try {
      await loadReport(current, choices.value);
    } catch (error) {
      showError(error, current);
    }
  });
  setInterval(() => {
    if (branch && !document.hidden) loadIndex();
  }, 30000);
})();
