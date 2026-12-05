"use strict";

const photoForm = document.querySelector("form[data-photo-limit]");
const fileInput = photoForm.elements.file;
const photoMessage = photoForm.querySelector("[data-photo-message]");

fileInput.addEventListener("change", () => {
  const oversized = fileInput.files[0]?.size > Number(photoForm.dataset.photoLimit);
  const message = oversized ? "照片超過 8 MiB，請重新選擇。已保留填寫的資料。" : "";
  fileInput.setCustomValidity(message);
  photoMessage.textContent = message;
});

photoForm.addEventListener("submit", async event => {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  try {
    const response = await fetch(photoForm.action, {method: "POST", body: new FormData(photoForm),
      headers: {Accept: "application/json, text/html;q=0.9"}});
    if (response.redirected) {
      location.assign(response.url);
      return;
    }
    if (response.headers.get("Content-Type")?.includes("application/json")) {
      photoMessage.textContent = (await response.json()).error;
    } else {
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      photoMessage.textContent = page.querySelector(".notice")?.textContent || "儲存失敗，請檢查資料後再試。";
    }
  } catch {
    photoMessage.textContent = "暫時無法連線，已保留填寫的資料。";
  } finally {
    button.disabled = false;
  }
});
