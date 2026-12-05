"use strict";

const form = document.getElementById("register-form");
const notice = document.getElementById("register-status");
const submit = form.querySelector("button");
const messages = {
  registration_invitation_invalid: "邀請碼無效、已使用、已過期，或與選擇的職位不符。",
  registration_username_taken: "此帳號已被使用，請選擇其他帳號。",
  invalid_request: "請核對帳號格式、邀請碼及密碼長度。",
  rate_limited: "註冊嘗試過於頻繁，請稍後再試。",
};

function message(text, error = false) {
  notice.textContent = text;
  notice.dataset.error = String(error);
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  const values = new FormData(form);
  const password = values.get("password");
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]{2,39}$/.test(values.get("username").trim())) {
    message("請核對帳號格式。", true);
    form.elements.username.focus();
    return;
  }
  if (password !== values.get("password_confirmation")) {
    message("兩次輸入的密碼不一致。", true);
    form.elements.password_confirmation.focus();
    return;
  }

  submit.disabled = true;
  message("正在建立帳戶…");
  try {
    const response = await fetch("/api/v1/auth/register", {
      method: "POST", cache: "no-store",
      headers: {"Content-Type": "application/json", "X-Ops-UI": "1"},
      body: JSON.stringify({
        username: values.get("username"), password, position: values.get("position"),
        invitation: values.get("invitation"),
      }),
    });
    const result = await response.json();
    if (!response.ok) {
      message(messages[result.error] || "暫時無法註冊，請稍後再試。", true);
      return;
    }
    form.reset();
    form.hidden = true;
    message("帳戶已建立，職位已固定。");
    const login = document.getElementById("continue-login");
    login.hidden = false;
    login.focus();
  } catch {
    message("暫時無法連線，請稍後再試。", true);
  } finally {
    submit.disabled = false;
  }
});
