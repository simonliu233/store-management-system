"use strict";

const workbench = document.getElementById("store-workbench");
const byId = id => document.getElementById(id);
const base = workbench.dataset.prefix.replace(/\/$/, "");
const currency = workbench.dataset.currency;
const csrf = document.querySelector('meta[name="csrf-token"]').content;
let issuedCodeTimer, checkoutDecisionRequired = false;
let memberVersion = 0, operationsVersion = 0, candidateRef, rejectionOffset = 0, correcting;
let photo, previewUrl, camera, clearTimer, candidateTimer, checkDraft, activeCheck;

async function call(path, payload) {
  const headers = {Accept: "application/json", "X-CSRFToken": csrf};
  const options = {headers, cache: "no-store"};
  if (payload !== undefined) {
    options.method = "POST";
    if (payload instanceof FormData) options.body = payload;
    else {
      headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(payload);
    }
  }
  const response = await fetch(base + path, options);
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(result.error || "暫時無法完成操作。");
    error.status = response.status;
    throw error;
  }
  return result;
}

function show(id, text, error = false) {
  const element = byId(id);
  if (!element) return;
  element.textContent = text;
  element.dataset.error = error;
}

function formatMoney(minor, code = currency) {
  const formatter = new Intl.NumberFormat("zh-HK", {style: "currency", currency: code});
  const divisor = 10 ** formatter.resolvedOptions().maximumFractionDigits;
  return formatter.format(minor / divisor) + " " + code;
}

function listen(formId, messageId, action) {
  const form = byId(formId);
  if (!form) return;
  form.addEventListener("invalid", event => show(messageId, event.target.validationMessage, true), true);
  form.onsubmit = async event => {
    event.preventDefault();
    const button = event.submitter;
    if (button) button.disabled = true;
    try {
      await action(form, new FormData(form), button?.value);
    } catch (error) {
      show(messageId, error.message, true);
    } finally {
      if (button) button.disabled = false;
    }
  };
}

function showCheckIn(result) {
  const time = result.checked_in_at && new Date(result.checked_in_at).toLocaleTimeString("zh-HK", {
    timeZone: workbench.dataset.timezone, hour: "2-digit", minute: "2-digit",
  });
  show("check-in-status", result.business_date + (time ? " · 已於 " + time + " 打卡" : " · 尚未打卡"));
}

listen("check-in-form", "check-in-status", async () => showCheckIn(await call("/attendance", {})));
call("/attendance").then(showCheckIn).catch(error => show("check-in-status", error.message, true));

async function operations(data = new FormData(byId("period"))) {
  const version = ++operationsVersion;
  try {
    const query = data.get("date") ? "?date=" + encodeURIComponent(data.get("date")) : "";
    const {traffic, revenue} = await call("/operations" + query);
    if (version !== operationsVersion) return;
    const row = traffic.rows[0];
    const funds = revenue.totals.map(item => formatMoney(item.net_minor, item.currency)).join(" ／ ") || "—";
    const view = key => row["display_" + key] ?? "未有資料";
    const periods = row.observed_periods || [];
    byId("store-period-detail").hidden = row.coverage_status !== "partial" || !periods.length;
    byId("store-observed-periods").replaceChildren(...periods.map(([start, end]) => {
      const line = document.createElement("li");
      line.textContent = start.slice(0, 16).replace("T", " ") + " 至 " + end.slice(0, 16).replace("T", " ");
      return line;
    }));
    show("store-operations", row.business_date + " · 入店 " + view("in") + " · 離店 " + view("out") + " · 已觀測 " + row.covered_device_minutes + "／" + row.expected_device_minutes + " 裝置分鐘" +
      "（截至 " + new Date(traffic.as_of).toLocaleString("zh-HK", {timeZone: workbench.dataset.timezone}) +
      (row.scheduled_device_minutes > row.expected_device_minutes ? "，全日排定 " + row.scheduled_device_minutes : "") + "） · 收銀淨額 " + funds);
  } catch (error) {
    if (version !== operationsVersion) return;
    byId("store-period-detail").hidden = true;
    byId("store-observed-periods").replaceChildren();
    show("store-operations", error.message, true);
  }
  try {
    const result = await call("/queue");
    if (version !== operationsVersion) return;
    const labels = {online: "補傳程序在線", auth_paused: "裝置憑證待處理", offline: "補傳程序離線"};
    const time = value => value ? new Date(value).toLocaleString("zh-HK", {timeZone: workbench.dataset.timezone}) : "—";
    show("sync-state", (result.central_available ? "中央可連線" : "中央未連線") + " · " + labels[result.sync_state] + " · 待傳 " +
      (result.counts.pending || 0) + " 筆 · 隔離 " + (result.counts.quarantined || 0) + " 筆 · 最近成功心跳 " + time(result.last_heartbeat_at)
      + " · 最早待傳 " + time(result.oldest_pending_at));
    if (byId("queue-issues")) {
      byId("queue-issues").replaceChildren();
      for (const row of result.issues) {
        const label = document.createElement("li");
        label.textContent = [row.occurred_at, row.event_type, row.last_error].join(" · ");
        byId("queue-issues").append(label);
      }
    }
  } catch (error) {
    show("sync-state", error.message, true);
  }
}

function stopCamera() {
  camera?.getTracks().forEach(track => track.stop());
  camera = null;
  if (byId("camera-video")) {
    byId("camera-video").srcObject = null;
    byId("camera-video").hidden = true;
    byId("camera-take").disabled = true;
  }
}

function setPhoto(blob) {
  photo = blob;
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = photo ? URL.createObjectURL(photo) : null;
  const preview = byId("face-preview");
  if (!preview) return;
  preview.hidden = !photo;
  if (photo) preview.src = previewUrl;
  else {
    preview.removeAttribute("src");
    byId("face-photo").value = "";
  }
  byId("face-match").disabled = !photo;
}

function clearCandidate() {
  candidateRef = null;
  clearTimeout(candidateTimer);
  if (byId("verify-candidate")) byId("verify-candidate").hidden = true;
  show("candidate-message", "");
}

function clearMember(preserveForm) {
  memberVersion++;
  clearTimeout(clearTimer);
  clearCandidate();
  checkDraft = null;
  activeCheck = null;
  if (!byId("member-summary")) return;
  byId("member-summary").hidden = true;
  byId("template-form").reset();
  if (preserveForm !== byId("new-member")) byId("new-member").reset();
  for (const id of ["new-member-result", "template-result", "member-result"]) show(id, "");
  for (const id of ["member-name", "member-contact", "member-totals", "member-expiry"]) show(id, "");
  if (byId("pos-form").elements.include_member.checked) {
    checkoutDecisionRequired = true;
    byId("expired-checkout").hidden = false;
  }
  byId("link-member").hidden = true;
  byId("pos-form").elements.include_member.checked = false;
}

function displayMember(result) {
  activeCheck = result.check_request_id;
  clearCandidate();
  byId("member-summary").hidden = false;
  const summary = result.summary;
  show("member-name", summary.display_name);
  show("member-contact", summary.member_no + " · " + summary.phone_masked);
  const spend = summary.net_spend.map(item => formatMoney(item.amount_minor, item.currency)).join(" ／ ") || "—";
  show("member-totals", "有效消費 " + summary.purchase_count + " 次 · 全連鎖累計 " + spend);
  show("member-expiry", "確認有效至 " + new Date(result.expires_at).toLocaleTimeString("zh-HK"));
  byId("template-form").elements.member_id.value = result.member_id;
  const pos = byId("pos-form");
  if (pos.elements.kind.value === "payment" && !correcting) {
    checkoutDecisionRequired = false;
    byId("expired-checkout").hidden = true;
    byId("link-member").hidden = false;
    pos.elements.include_member.checked = true;
  }
  clearTimeout(clearTimer);
  clearTimer = setTimeout(finishMember, Math.max(0, new Date(result.expires_at) - new Date()));
}

function finishMember(preserveForm) {
  const ref = activeCheck || candidateRef || checkDraft?.id;
  clearMember(preserveForm);
  stopCamera();
  setPhoto(null);
  byId("verify-form")?.reset();
  if (ref) call("/member-clear", {check_request_id: ref}).catch(() => {});
}

if (byId("camera-open")) {
  byId("camera-open").onclick = async () => {
    stopCamera();
    const version = memberVersion;
    try {
      const opened = await navigator.mediaDevices.getUserMedia({video: {width: {ideal: 960}}, audio: false});
      if (version !== memberVersion) {
        opened.getTracks().forEach(track => track.stop());
        return;
      }
      camera = opened;
      const video = byId("camera-video");
      video.srcObject = camera;
      video.hidden = false;
      await video.play();
      byId("camera-take").disabled = false;
      show("candidate-message", "");
    } catch (error) {
      stopCamera();
      show("candidate-message", error.message, true);
    }
  };
  byId("camera-take").onclick = () => {
    const video = byId("camera-video");
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    canvas.getContext("2d").drawImage(video, 0, 0);
    stopCamera();
    const version = memberVersion;
    canvas.toBlob(blob => { if (version === memberVersion) setPhoto(blob); }, "image/jpeg", 0.9);
  };
  byId("face-photo").onchange = event => {
    stopCamera();
    setPhoto(event.target.files[0]);
  };
  byId("face-match").onclick = async () => {
    const data = new FormData();
    data.set("image", photo, "capture.jpg");
    clearMember();
    const version = memberVersion;
    const ref = crypto.randomUUID();
    candidateRef = ref;
    data.set("candidate_request_id", ref);
    byId("face-match").disabled = true;
    try {
      const result = await call("/face/match", data);
      if (version !== memberVersion) {
        await call("/member-clear", {check_request_id: ref});
        return;
      }
      if (result.status !== "candidate") {
        show("candidate-message", "找不到明確候選，請用會員碼。");
        return;
      }
      show("candidate-message", "請核對候選 " + result.name_hint + " · " + result.phone_masked);
      byId("verify-candidate").hidden = false;
      candidateTimer = setTimeout(clearCandidate, Math.max(0, new Date(result.expires_at) - new Date()));
    } catch (error) {
      if (version === memberVersion) show("candidate-message", error.message, true);
    } finally {
      if (version === memberVersion) setPhoto(null);
    }
  };
  byId("verify-form").elements.member_code.addEventListener("input", event => {
    if (!activeCheck) return;
    const code = event.target.value;
    finishMember();
    event.target.value = code;
  });
  byId("finish-member").onclick = finishMember;
  byId("recheck-member").onclick = () => byId("verify-form").elements.member_code.focus();
  byId("guest-checkout").onclick = () => {
    checkoutDecisionRequired = false;
    byId("expired-checkout").hidden = true;
    show("pos-result", "已選擇以非會員結帳。");
  };
}

listen("verify-form", "member-result", async (form, data, mode) => {
  const code = data.get("member_code");
  const key = mode + "/" + code;
  const ref = candidateRef;
  const draft = checkDraft?.key === key ? checkDraft : {key, id: crypto.randomUUID()};
  clearMember();
  stopCamera();
  setPhoto(null);
  checkDraft = draft;
  const version = memberVersion;
  const result = await call("/member-check", {
    member_code: code, use_candidate: mode === "candidate", candidate_request_id: ref, check_request_id: draft.id
  });
  if (version !== memberVersion) {
    await call("/member-clear", {check_request_id: draft.id});
    return;
  }
  form.reset();
  checkDraft = null;
  displayMember(result);
  show("member-result", "");
});

listen("new-member", "new-member-result", async (form, data, mode) => {
  const replace = mode === "reissue";
  if (replace && !data.has("identity_verified")) throw new Error("請先當面核實會員身分並勾選確認。");
  data.delete("identity_verified");
  clearTimeout(issuedCodeTimer);
  finishMember(form);
  const version = memberVersion;
  const fields = Object.fromEntries(data);
  if (replace) fields.identity_verified = true;
  const storageKey = mode + ":" + workbench.dataset.device + ":" + workbench.dataset.operator;
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(JSON.stringify(fields)));
  const signature = Array.from(new Uint8Array(bytes)).join(".");
  const saved = JSON.parse(sessionStorage.getItem(storageKey) || "null");
  const draft = saved?.signature === signature ? saved : {signature, id: crypto.randomUUID()};
  sessionStorage.setItem(storageKey, JSON.stringify(draft));
  let result;
  try {
    result = await call(replace ? "/members/reissue-code" : "/members", {...fields, request_id: draft.id});
  } catch (error) {
    if (error.status === 409) sessionStorage.removeItem(storageKey);
    throw error;
  }
  if (version !== memberVersion) return;
  sessionStorage.removeItem(storageKey);
  form.reset();
  byId("template-form").elements.member_id.value = result.member_id;
  show("new-member-result", "會員 " + result.member_no + " · 會員碼 " + result.member_code + "。請交予會員保存。");
  issuedCodeTimer = setTimeout(() => show("new-member-result", ""), 60000);
});

listen("template-form", "template-result", async (form, data, mode) => {
  const version = memberVersion;
  if (mode === "revoke") {
    await call("/face/revoke", {member_id: data.get("member_id"), member_code: data.get("member_code")});

  } else {
    if (!photo || !form.elements.consent.checked) throw new Error("請先預覽照片並取得會員同意。");
    data.set("consent", "yes");
    data.set("image", photo, "capture.jpg");
    await call("/face/enroll", data);

  }
  if (version !== memberVersion) return;
  finishMember();
  show("template-result", mode === "revoke" ? "已撤回人臉授權。" : "人臉模板已登錄。");
});

const posForm = byId("pos-form");
const digits = new Intl.NumberFormat("zh-HK", {style: "currency", currency}).resolvedOptions().maximumFractionDigits;
const divisor = 10 ** digits;
function previewAmount() {
  const {kind, amount} = posForm.elements;
  show("pos-preview", kind.value !== "return" && amount.value && amount.validity.valid
    ? (kind.value === "refund" ? "退款 " : "付款 ") + formatMoney(Math.round(Number(amount.value) * divisor)) : "");
}
posForm.elements.amount.step = posForm.elements.amount.min = String(1 / divisor);
posForm.elements.amount.max = String(1000000000 / divisor);
posForm.elements.amount.oninput = previewAmount;
posForm.elements.kind.onchange = () => {
  const kind = posForm.elements.kind.value;
  const refund = kind === "refund", returned = kind === "return";
  byId("refund-reference").hidden = !refund;
  byId("return-reference").hidden = byId("return-quantity").hidden = !returned;
  byId("pos-amount").hidden = returned;
  posForm.elements.amount.disabled = returned;
  posForm.elements.refund.disabled = !refund;
  posForm.elements.return_no.disabled = posForm.elements.quantity.disabled = !returned;
  posForm.elements.amount.required = !returned;
  posForm.elements.refund.required = refund;
  posForm.elements.return_no.required = posForm.elements.quantity.required = returned;
  previewAmount();
  if (byId("link-member")) {
    byId("expired-checkout").hidden = !checkoutDecisionRequired || kind !== "payment" || Boolean(correcting);
    byId("link-member").hidden = Boolean(correcting) || kind !== "payment" || byId("member-summary").hidden;
    if (kind !== "payment") posForm.elements.include_member.checked = false;
  }
};
posForm.elements.kind.onchange();
listen("pos-form", "pos-result", async (form, data) => {
  if (form.elements.kind.value === "payment" && !correcting && checkoutDecisionRequired) {
    byId("recheck-member").focus();
    throw new Error("請重新確認會員或選擇以非會員結帳。");
  }
  const fields = Object.fromEntries(data);
  const result = await call("/pos", {
    kind: posForm.elements.kind.value, order: fields.order.trim(), refund: (fields.refund || "").trim(),
    return_no: (fields.return_no || "").trim(), quantity: Number(fields.quantity || 0),
    amount_minor: Math.round(Number(fields.amount || 0) * divisor), reason: fields.reason,
    replaces: correcting || null, include_member: Boolean(fields.include_member), member_request_id: fields.include_member ? activeCheck : null
  });
  resetCorrection();
  if (byId("rejection-status").textContent) rejected(rejectionOffset);
  finishMember();
  const statuses = {already_queued: "已在佇列", approved: "已核准", rejected: "已駁回，請依原單更正", pending: "中央待批"};
  show("pos-result", (statuses[result.status] || "已保存，等候同步及審批") + " · " + result.request_id);
  operations();
});

function resetCorrection() {
  correcting = null;
  checkoutDecisionRequired = false;
  if (byId("expired-checkout")) byId("expired-checkout").hidden = true;
  posForm.reset();
  posForm.elements.kind.disabled = false;
  for (const name of ["order", "refund", "return_no"]) posForm.elements[name].readOnly = false;
  byId("cancel-correction").hidden = true;
  show("correction-info", "");
  posForm.elements.kind.onchange();
  previewAmount();
}
byId("cancel-correction").onclick = resetCorrection;

async function rejected(offset = 0) {
  try {
    const result = await call("/pos-rejections?offset=" + offset);
    rejectionOffset = offset;
    byId("rejections").replaceChildren();
    for (const row of result.rows) {
      const p = row.payload;
      const li = document.createElement("li");
      li.textContent = [p.pos_order_no, p.pos_refund_no || p.pos_return_no,
        p.amount_minor ? formatMoney(p.amount_minor, p.currency) : p.quantity + " 件",
        "送件原因 " + row.reason, "駁回原因 " + (row.review_note || "未填寫")].filter(Boolean).join(" · ");
      if (row.can_correct) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = "依原單更正";
        button.onclick = () => {
          finishMember();
          resetCorrection();
          correcting = row.id;
          show("correction-info", "更正沿用原單的交易時間與會員連結。駁回原因：" + (row.review_note || "未填寫"));
          const e = posForm.elements;
          e.kind.value = {"pos.order_paid": "payment", "pos.refund_issued": "refund", "pos.return_recorded": "return"}[row.kind];
          e.order.value = p.pos_order_no;
          e.refund.value = p.pos_refund_no || "";
          e.return_no.value = p.pos_return_no || "";
          e.amount.value = p.amount_minor ? (p.amount_minor / divisor).toFixed(digits) : "";
          e.quantity.value = p.quantity || "";
          e.reason.value = row.reason;
          e.kind.onchange();
          e.kind.disabled = true;
          for (const name of ["order", "refund", "return_no"]) e[name].readOnly = true;
          byId("cancel-correction").hidden = false;
          (p.amount_minor ? e.amount : e.quantity).focus();
        };
        li.append(" ", button);
      }
      byId("rejections").append(li);
    }
    show("rejection-status", "已駁回 " + result.total + " 筆");
    byId("rejections-prev").disabled = offset === 0;
    byId("rejections-next").disabled = offset + result.rows.length >= result.total;
  } catch (error) {
    byId("rejections").replaceChildren();
    show("rejection-status", error.message, true);
  }
}
byId("rejections-open").onclick = () => rejected();
byId("rejections-prev").onclick = () => rejected(Math.max(0, rejectionOffset - 10));
byId("rejections-next").onclick = () => rejected(rejectionOffset + 10);

listen("period", "store-operations", (_form, data) => operations(data));
listen("estimate-form", "estimate-result", async (form, data) => {
  const value = await call("/diagnostics", data);
  form.reset();
  show("estimate-result", "模型估計 · " + [value.age, value.gender, value.emotion].join(" · "));
});
operations();
setInterval(() => { if (!document.hidden) operations(); }, 10000);
window.addEventListener("pagehide", () => {
  const ref = activeCheck || candidateRef || checkDraft?.id;
  stopCamera();
  setPhoto(null);
  clearMember();
  if (ref) {
    const data = new FormData();
    data.set("csrf_token", csrf);
    data.set("check_request_id", ref);
    navigator.sendBeacon(base + "/member-clear", data);
  }
});
