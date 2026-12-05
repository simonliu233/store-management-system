/* Headless browser regression against a private Windows dual-store demo. */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { randomUUID } = require("node:crypto");
const { chromium } = require(process.env.FT_PLAYWRIGHT_CORE || "playwright-core");

const root = path.resolve(__dirname, "../..");
const demo = process.env.FT_BROWSER_DEMO_DIR || path.join(root, ".local", "demo");
const accounts = JSON.parse(fs.readFileSync(path.join(demo, "accounts.json"), "utf8"));
const profile = JSON.parse(fs.readFileSync(path.join(demo, "profile.json"), "utf8"));
const fixture = JSON.parse(fs.readFileSync(process.env.FT_BROWSER_FIXTURE, "utf8"));
const central = "http://127.0.0.1:" + profile.central_port;
const base = { mk: "http://127.0.0.1:" + profile.mk_port, st: "http://127.0.0.1:" + profile.st_port };
const local = "http://127.0.0.1:" + Number(process.env.FT_BROWSER_LOCAL_PORT || 5000);
const movie = path.join(root, "validation", "synthetic-crossing.webm");
const password = fixture.local_password;
const localDetails = { username: fixture.local_username, password };
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

async function api(endpoint, options = {}) {
  const response = await fetch(central + "/api/v1/" + endpoint, {
    method: options.body ? "POST" : "GET",
    headers: {"Content-Type": "application/json", ...(options.token ? {Authorization: "Bearer " + options.token} : {})},
    ...(options.body ? {body: JSON.stringify(options.body)} : {}),
  });
  return {status: response.status, data: await response.json()};
}

async function request(page, endpoint, action) {
  const [response] = await Promise.all([
    page.waitForResponse(reply => new URL(reply.url()).pathname === endpoint && reply.request().method() === "POST"),
    action(),
  ]);
  return { status: response.status(), data: await response.json() };
}

async function accountsPage(page, url, { username, password }) {
  await page.goto(url);
  await page.locator("input[name=username]").fill(username);
  await page.locator("input[name=password]").fill(password);
  await page.locator("form button, form input[type=submit]").first().click();
}

async function userPage(browser, store, username, password = accounts.staff[username]) {
  const page = await browser.newPage();
  page.on("pageerror", error => { throw error; });
  await accountsPage(page, base[store] + "/store/sign-in", { username, password });
  await page.locator("#store-workbench").waitFor();
  return page;
}

async function video(page, address, name) {
  await page.goto(address + "/flow/");
  await page.locator("#targetFps").selectOption("15");
  for (let run = 1; run <= 2; run++) {
    const frames = [];
    const collect = reply => {
      if (reply.url().endsWith("/flow/process_flow_frame")) frames.push(reply);
    };
    page.on("response", collect);
    await page.locator("#videoFile").setInputFiles(movie);
    await page.waitForFunction(() => document.querySelector("#status").textContent.includes("共 80 幀"),
      undefined, {timeout: 180000});
    page.off("response", collect);
    assert.equal(frames.length, 80, name + " decoded frames");
    assert.ok(frames.every(reply => reply.status() === 200), name + " frame responses");
    const analyses = await Promise.all(frames.map(reply => reply.json()));
    assert.equal(analyses.flatMap(data => data.events).length, 2);
    assert.equal(analyses.at(-1).session_left_to_right, 1);
    assert.equal(analyses.at(-1).session_right_to_left, 1);
    assert.equal(await page.locator("#sessionCounts").textContent(), "1 / 1");
    const metrics = await page.locator("#details").textContent();
    assert.match(metrics, /FPS.*延遲.*80 幀/);
    console.log(name + " replay " + run + ": 80 raw frames, 1 forward, 1 reverse");
  }
}

async function createMember(page, form, simulateLostResponse = false) {
  const button = page.locator("#new-member button[value=create]");
  await page.locator("details").filter({has: button}).evaluate(el => { el.open = true; });
  for (const [name, value] of Object.entries(form)) await page.locator("#new-member [name=" + name + "]").fill(value);
  let original;
  if (simulateLostResponse) {
    let completed;
    const intercepted = new Promise(resolve => { completed = resolve; });
    await page.route("**/store/members", async route => {
      try {
        const sent = await route.fetch();
        original = {status: sent.status(), data: await sent.json()};
      } finally {
        await route.abort();
        completed();
      }
    }, { times: 1 });
    await button.click();
    await intercepted;
    await page.waitForFunction(() => !document.querySelector("#new-member button[value=create]").disabled &&
      document.querySelector("#new-member-result").textContent.length > 0);
  }
  const created = await request(page, "/store/members", () => button.click());
  assert.equal(created.status, 201);
  assert.ok(created.data.member_code);
  if (original) {
    assert.equal(original.status, 201);
    assert.equal(created.data.member_id, original.data.member_id);
    assert.equal(created.data.member_code, original.data.member_code);
  }
  return created.data;
}

async function prepareTemplate(page, member, photo) {
  const form = page.locator("#template-form");
  await page.locator("details").filter({has: form}).evaluate(el => { el.open = true; });
  await form.locator("[name=member_id]").fill(member.member_id);
  await form.locator("[name=member_code]").fill(member.member_code);
  if (photo) {
    await page.locator("#face-photo").setInputFiles(photo);
    await page.locator("#face-preview").waitFor();
  }
  return form;
}

async function enroll(page, member, photo, consentRevision, checkConsent = false) {
  const form = await prepareTemplate(page, member, photo);
  if (checkConsent) {
    await form.locator("[name=consent]").uncheck();
    await form.locator("[value=enroll]").click();
    await page.waitForFunction(() => document.querySelector("#template-result").textContent.includes("同意"));
    const denied = await page.evaluate(async () => {
      const data = new FormData();
      const form = document.querySelector("#template-form");
      data.set("member_id", form.elements.member_id.value);
      data.set("member_code", form.elements.member_code.value);
      const token = document.querySelector('meta[name="csrf-token"]').content;
      const response = await fetch("/store/face/enroll", {method: "POST", body: data, headers: {"X-CSRFToken": token}});
      return response.status;
    });
    assert.equal(denied, 422);
  }
  await form.locator("[name=consent]").check();
  const enrolled = await request(page, "/store/face/enroll", () => form.locator("[value=enroll]").click());
  assert.equal(enrolled.status, 200, JSON.stringify(enrolled.data));
  assert.equal(enrolled.data.consent_revision, consentRevision);
}

async function confirm(page, member, photo) {
  if (photo) {
    await page.locator("#face-photo").setInputFiles(photo);
    const match = await request(page, "/store/face/match", () => page.locator("#face-match").click());
    assert.equal(match.status, 200);
    assert.equal(match.data.status, "candidate");
    await page.locator("#verify-candidate").waitFor();
  }
  await page.locator("#verify-form [name=member_code]").fill(member.member_code);
  return request(page, "/store/member-check",
    () => page.locator("#verify-form button[value=" + (photo ? "candidate" : "code") + "]").click());
}

async function checkout(page, token, store, amount, marker) {
  const form = page.locator("#pos-form");
  await form.locator("[name=order]").fill(store.toUpperCase() + "-" + marker);
  await form.locator("[name=amount]").fill(amount);
  await form.locator("[name=reason]").fill("驗收小票");
  assert.equal(await form.locator("[name=include_member]").isChecked(), true);
  const proposed = await request(page, "/store/pos", () => form.getByRole("button", {name: "送出申請"}).click());
  assert.equal(proposed.status, 202, JSON.stringify(proposed.data));
  const config = JSON.parse(fs.readFileSync(path.join(demo, store + "-01.json"), "utf8"));
  const change = "stores/" + config.store_id + "/changes/" + proposed.data.request_id;
  let row;
  for (let attempt = 0; attempt < 24; attempt++) {
    row = await api(change, {token});
    if (row.status === 200) break;
    await delay(500);
  }
  assert.equal(row.status, 200, "background sync submitted the change");
  const result = await api(change + "/decision", {token, body: {decision: "approve"}});
  assert.equal(result.data.status, "approved");
}

async function verifyCheckoutExpiry(browser) {
  const page = await userPage(browser, "mk", "mk-employee");
  try {
    await page.clock.install();
    const stamp = randomUUID().slice(0, 12);
    const member = await createMember(page, {
      display_name: "Checkout Fixture",
      member_no: "EXP-" + stamp,
      phone_last4: "2468",
    });
    const first = await confirm(page, member);
    assert.equal(first.status, 200);
    const form = page.locator("#pos-form");
    await form.locator("[name=order]").fill("EXP-" + stamp);
    await form.locator("[name=amount]").fill("19.5");
    await form.locator("[name=reason]").fill("會員確認逾時演練");
    const expire = async instant => {
      const remaining = await page.evaluate(iso => Date.parse(iso) - Date.now(), instant);
      await page.clock.fastForward(Math.max(1000, remaining + 1000));
      await page.locator("#expired-checkout").waitFor();
      assert.equal(await form.locator("[name=order]").inputValue(), "EXP-" + stamp);
      assert.equal(await form.locator("[name=amount]").inputValue(), "19.5");
      assert.equal(await form.locator("[name=reason]").inputValue(), "會員確認逾時演練");
      assert.equal(await form.locator("[name=include_member]").isChecked(), false);
    };
    await expire(first.data.expires_at);
    const submit = form.getByRole("button", {name: "送出申請"});
    await submit.click();
    await page.waitForFunction(() => document.querySelector("#pos-result").textContent.includes("重新確認"));
    await page.locator("#recheck-member").click();
    assert.ok(await page.locator("#verify-form [name=member_code]").evaluate(element => element === document.activeElement));
    await page.clock.setSystemTime(new Date());
    const refreshed = await confirm(page, member);
    assert.equal(refreshed.status, 200);
    await page.locator("#expired-checkout").waitFor({state: "hidden"});
    assert.equal(await form.locator("[name=include_member]").isChecked(), true);
    await expire(refreshed.data.expires_at);
    await page.locator("#guest-checkout").click();
    const [sent, accepted] = await Promise.all([
      page.waitForRequest(r => r.url().endsWith("/store/pos") && r.method() === "POST"),
      request(page, "/store/pos", () => submit.click()),
    ]);
    assert.equal(accepted.status, 202);
    assert.equal(sent.postDataJSON().include_member, false);
    assert.equal(sent.postDataJSON().order, "EXP-" + stamp);
    console.log("Checkout expiry: receipt preserved, ability to reconfirm, and an unlinked guest receipt");
  } finally {
    await page.close();
  }
}

async function verifyDashboard(browser) {
  const regional = await browser.newPage({acceptDownloads: true});
  const errors = [];
  regional.on("pageerror", error => errors.push(error.message));
  try {
    await accountsPage(regional, central + "/dashboard",
      { username: "regional-manager", password: accounts.staff["regional-manager"] });
    await regional.locator("#portal").waitFor();
    const stores = regional.locator("#compare-stores option");
    assert.equal(await stores.count(), 2);
    assert.match((await stores.allTextContents()).join(" "), /旺角.*沙田|沙田.*旺角/);
    await regional.locator("#compare-stores").selectOption(await stores.evaluateAll(items => items.map(item => item.value)));
    await regional.locator("#compare").click();
    await regional.locator("#comparison-table table").waitFor();
    const report = await Promise.all([regional.waitForEvent("download"), regional.locator("#csv").click()]);
    assert.match(report[0].suggestedFilename(), /\.csv$/i);
    assert.deepEqual(errors, []);
    console.log("Central dashboard: regional role scope, both authorized stores, comparison and CSV");
  } finally {
    await regional.close();
  }
}

async function main() {
  const browser = await chromium.launch({
    executablePath: process.env.FT_CHROME_EXE, headless: true,
    args: ["--disable-background-networking", "--disable-sync", "--disable-component-update"],
  });
  try {
    if (process.env.FT_BROWSER_DASHBOARD_ONLY === "1") {
      await verifyDashboard(browser);
      return;
    }
    if (process.env.FT_BROWSER_CHECKOUT_ONLY === "1") {
      await verifyCheckoutExpiry(browser);
      return;
    }
    await verifyDashboard(browser);
    const memberless = await browser.newPage();
    await memberless.goto(central + "/register");
    for (const field of ["username", "password", "invitation"]) {
      await memberless.locator("#register-form [name=" + field + "]").fill(fixture.staff[field]);
    }
    await memberless.locator("#register-form [name=password_confirmation]").fill(fixture.staff.password);
    await memberless.locator("#register-form [name=position]").selectOption("employee");
    const signup = await request(memberless, "/api/v1/auth/register", () => memberless.locator("#register-form button").click());
    assert.equal(signup.status, 201, JSON.stringify(signup.data));
    await memberless.close();
    const restricted = await userPage(browser, "mk", fixture.staff.username, fixture.staff.password);
    assert.equal(await restricted.locator("#new-member").count(), 0);
    const forbidden = await restricted.evaluate(async () => {
      const token = document.querySelector('meta[name="csrf-token"]').content;
      const reply = await fetch("/store/members", {method: "POST", body: "{}", headers: {
        "X-CSRFToken": token, "Content-Type": "application/json",
      }});
      return reply.status;
    });
    assert.equal(forbidden, 403);
    await restricted.close();
    const mk = await userPage(browser, "mk", "mk-employee");
    const st = await userPage(browser, "st", "st-manager");
    const mkManager = await userPage(browser, "mk", "mk-manager");
    assert.equal(await mk.locator("#estimate-form").count(), 0);
    if (process.env.FACE_APP_DIAGNOSTICS === "1") {
      await mkManager.locator("#estimate-form input[type=file]").setInputFiles(fixture.photos.first);
      const estimates = await request(mkManager, "/store/diagnostics", () => mkManager.locator("#estimate-form button").click());
      assert.equal(estimates.status, 200, JSON.stringify(estimates.data));
      assert.ok(Object.values(estimates.data).every(value => !["Unknown", "Unavailable"].includes(value)));
    }

    const marker = randomUUID().slice(0, 12);
    const original = {display_name: "Synthetic Member A", member_no: "A-" + marker, phone_last4: "0123"};
    const member = await createMember(mk, original, true);
    await enroll(mk, member, fixture.photos.first, 1, true);
    assert.equal((await confirm(mk, member)).status, 200);
    await mk.locator("#member-summary").waitFor();
    const mkToken = (await api("auth/login", {body: {username: "mk-manager", password: accounts.staff["mk-manager"]}})).data.access_token;
    await checkout(mk, mkToken, "mk", "120", marker);

    let checked = await confirm(st, member, fixture.photos.first);
    assert.equal(checked.status, 200, JSON.stringify(checked.data));
    assert.equal(checked.data.summary.display_name, original.display_name);
    await st.waitForFunction(() => document.querySelector("#member-totals").textContent.includes("120"));
    const regional = (await api("auth/login", {body: {username: "regional-manager", password: accounts.staff["regional-manager"]}})).data.access_token;
    await checkout(st, regional, "st", "80", marker);
    checked = await confirm(st, member, fixture.photos.first);
    assert.equal(checked.status, 200);
    await st.waitForFunction(() => document.querySelector("#member-totals").textContent.includes("200"));

    const second = await createMember(st, {display_name: "Synthetic Member B", member_no: "B-" + marker, phone_last4: "4567"});
    await enroll(st, second, fixture.photos.second, 1);
    await enroll(mk, member, fixture.photos.replacement, 2);

    const reissue = mkManager.locator("#new-member");
    await mkManager.locator("details").filter({has: reissue}).evaluate(el => { el.open = true; });
    for (const [name, value] of Object.entries(original)) await reissue.locator("[name=" + name + "]").fill(value);
    await reissue.locator("[name=identity_verified]").check();
    const updated = await request(mkManager, "/store/members/reissue-code", () => reissue.locator("[value=reissue]").click());
    assert.equal(updated.status, 200);
    assert.equal(updated.data.member_id, member.member_id);
    assert.notEqual(updated.data.member_code, member.member_code);
    assert.equal((await confirm(st, member)).status, 403);
    const renewed = {...member, member_code: updated.data.member_code};
    assert.equal((await confirm(st, renewed)).status, 200);
    const template = await prepareTemplate(mkManager, renewed);
    assert.equal((await request(mkManager, "/store/face/revoke", () => template.locator("[value=revoke]").click())).status, 200);
    await st.locator("#face-photo").setInputFiles(fixture.photos.first);
    const revoked = await request(st, "/store/face/match", () => st.locator("#face-match").click());
    assert.equal(revoked.status, 200);
    assert.notEqual(revoked.data.status, "candidate");
    assert.equal((await confirm(st, renewed)).status, 200);
    console.log("Member UI: invitation, permissions, lost response, consent, upload, cross-store HKD 200, replacement, revocation, old code");

    await verifyCheckoutExpiry(browser);
    const machine = await browser.newPage();
    if (process.env.FT_BROWSER_RESTART_ONLY !== "1") {
      await accountsPage(machine, local + "/register", localDetails);
    }
    await accountsPage(machine, local + "/login", localDetails);
    await machine.waitForURL(/(?:dashboard|face%20recognition)$/);
    await video(machine, local, "Local");
    await video(mkManager, base.mk, "MK");
    await video(st, base.st, "ST");
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
