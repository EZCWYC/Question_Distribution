/*
 * 真实浏览器回归：考试未开始时不能查看解析。
 * 服务端已勾选“考试结束后允许查看解析”，但老师还没点“开始考试”：
 *   1) 欢迎页/结果页/强制结束页的“查看解析”入口全部隐藏；
 *   2) 绕过界面直接向服务端发 get_explanation 也必须被拒绝（“考试未开始”）；
 *   3) 开始考试（进行中）仍隐藏、仍拒绝；
 *   4) 老师停止本轮后才出现入口并可正常查看解析；刷新（重连）后入口仍在、题序与第一次一致。
 * 用法：node browser_explanation_before_exam_e2e.js <CDP端口> <客户端HTML URL> <姓名> <总题数> <ws地址> <客户端哈希> <开始回调URL> <停止回调URL>
 */
"use strict";

const cdpPort = process.argv[2];
const targetUrl = process.argv[3];
const studentName = process.argv[4] || "张三";
const expectTotal = Number(process.argv[5] || 5);
const wsUrl = process.argv[6];
const clientHash = process.argv[7];
const startCallback = process.argv[8];
const stopCallback = process.argv[9];

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (...a) => console.log(...a);

async function getPageTarget() {
  for (let i = 0; i < 60; i++) {
    try {
      const res = await fetch(`http://127.0.0.1:${cdpPort}/json/list`);
      const list = await res.json();
      const page = list.find((t) => t.type === "page");
      if (page) return page;
    } catch (e) { /* 浏览器还没起来 */ }
    await sleep(200);
  }
  throw new Error("找不到 Edge 的调试页面目标");
}

class CDP {
  constructor(ws) {
    this.ws = ws;
    this.id = 0;
    this.pending = new Map();
    this.handlers = new Map();
    ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        msg.error ? reject(new Error(JSON.stringify(msg.error))) : resolve(msg.result);
      } else if (msg.method) {
        (this.handlers.get(msg.method) || []).forEach((fn) => fn(msg.params));
      }
    });
  }
  on(method, fn) {
    if (!this.handlers.has(method)) this.handlers.set(method, []);
    this.handlers.get(method).push(fn);
  }
  send(method, params = {}) {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  async eval(expression) {
    const res = await this.send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
    if (res.exceptionDetails) throw new Error("页面脚本异常: " + JSON.stringify(res.exceptionDetails));
    return res.result.value;
  }
}

async function waitFor(cdp, expr, timeoutMs, label) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await cdp.eval(expr)) return true;
    await sleep(80);
  }
  throw new Error("等待超时：" + label);
}

/** 直接连服务端发一条原始消息（不经过页面上的按钮），验证服务端确实是最后防线。 */
async function rawRequest(type) {
  const ws = new WebSocket(wsUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve);
    ws.addEventListener("error", () => reject(new Error("原始 WS 连接失败")));
  });
  try {
    const recv = () => new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("等待服务端回复超时: " + type)), 5000);
      ws.addEventListener("message", (ev) => {
        clearTimeout(timer);
        resolve(JSON.parse(ev.data));
      }, { once: true });
    });
    ws.send(JSON.stringify({ type: "hello", client_hash: clientHash, ws_url: wsUrl }));
    const hs = await recv();
    if (hs.type !== "handshake") throw new Error("原始连接握手失败: " + JSON.stringify(hs));
    ws.send(JSON.stringify({ type }));
    return await recv();
  } finally {
    try { ws.close(); } catch (e) { /* ignore */ }
  }
}

async function entryState(cdp) {
  return cdp.eval(`(() => ({
    welcome: !document.getElementById('welcomeExplainBtn').classList.contains('hide'),
    result: !document.getElementById('explainBtn').classList.contains('hide'),
    exam: !document.getElementById('examExplainBtn').classList.contains('hide'),
    overlay: document.getElementById('explainOverlay').classList.contains('show'),
    attempts: document.getElementById('attemptsText').textContent.trim(),
  }))()`);
}

function assertAllHidden(state, label) {
  if (state.welcome || state.result || state.exam || state.overlay) {
    throw new Error(label + "：不应显示/可用任何解析入口: " + JSON.stringify(state));
  }
}

(async () => {
  const target = await getPageTarget();
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve);
    ws.addEventListener("error", () => reject(new Error("CDP 连接失败")));
  });
  const cdp = new CDP(ws);
  cdp.on("Page.javascriptDialogOpening", async (p) => {
    const params = { accept: true };
    if (p.type === "prompt") params.promptText = studentName;
    await cdp.send("Page.handleJavaScriptDialog", params);
  });

  await cdp.send("Page.enable");
  await cdp.send("Runtime.enable");
  await cdp.send("Page.navigate", { url: targetUrl });
  await sleep(300);
  await waitFor(cdp, "document.readyState === 'complete' && !!document.getElementById('startBtn')", 15000, "页面加载");
  await waitFor(cdp, "document.getElementById('connStatus').classList.contains('online')", 15000, "连接服务端");
  await sleep(300);
  log("握手 ok");

  // 1) 服务端配置已开启解析，但考试尚未开始
  assertAllHidden(await entryState(cdp), "考试未开始");
  log("考试未开始：欢迎页解析入口隐藏  ok");
  const rawBefore = await rawRequest("get_explanation");
  if (rawBefore.type !== "error" || rawBefore.message !== "考试未开始，暂不能查看解析") {
    throw new Error("考试未开始时绕过界面直接请求解析未被拒绝: " + JSON.stringify(rawBefore));
  }
  log("考试未开始：绕过界面直连服务端请求解析被拒绝（" + rawBefore.message + "）  ok");

  // 2) 老师开始本轮考试：进行中，仍不可查看
  let res = await fetch(startCallback, { method: "POST" });
  if (!res.ok) throw new Error("通知服务端开始考试失败: " + res.status);
  await waitFor(cdp, "!document.getElementById('attemptsText').textContent.includes('考试已结束')", 10000, "收到考试开始");
  await sleep(200);
  assertAllHidden(await entryState(cdp), "考试进行中");
  log("考试进行中：解析入口隐藏  ok");

  // 交卷（全对），模拟正常作答；此时仍在进行中，结果页不应出现解析入口
  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "第一题显示");
  const answerIdx = [0, 0, 2, 0, 0];
  for (let i = 1; i <= expectTotal; i++) {
    await waitFor(cdp, `document.getElementById('indexText').textContent.startsWith('第 ${i} / ')`, 15000, `第 ${i} 题`);
    await cdp.eval(`document.querySelectorAll('#options .option')[${answerIdx[i - 1]}].click()`);
    await cdp.eval("document.getElementById('nextBtn').click()");
    if (i < expectTotal) await sleep(80);
  }
  await waitFor(cdp, "document.getElementById('resultOverlay').classList.contains('show')", 15000, "结果覆盖层");
  await sleep(250);
  assertAllHidden(await entryState(cdp), "交卷后仍在进行中");
  const rawRunning = await rawRequest("get_explanation");
  if (rawRunning.type !== "error" || !String(rawRunning.message).includes("进行中")) {
    throw new Error("考试进行中直接请求解析未被拒绝: " + JSON.stringify(rawRunning));
  }
  log("进行中：结果页解析入口隐藏、直连请求被拒（" + rawRunning.message + "）  ok");

  // 3) 老师停止本轮：入口出现，可正常查看
  res = await fetch(stopCallback, { method: "POST" });
  if (!res.ok) throw new Error("通知服务端停止考试失败: " + res.status);
  await waitFor(cdp, "!document.getElementById('explainBtn').classList.contains('hide')", 10000, "结束后结果页解析入口显示");
  await sleep(150);
  log("结束本轮后：结果页解析入口出现  ok");
  await cdp.eval("document.getElementById('explainBtn').click()");
  await waitFor(cdp, "document.getElementById('explainOverlay').classList.contains('show')", 10000, "解析覆盖层显示");
  const firstIds = await cdp.eval("[...document.querySelectorAll('#explainList .explain-item')].map(el => el.querySelector('.explain-stem').textContent)");
  if (firstIds.length !== expectTotal) throw new Error("解析题数异常: " + JSON.stringify(firstIds));
  const firstDetails = await cdp.eval("[...document.querySelectorAll('#explainList .explain-item')].map(el => el.innerText)");
  await cdp.eval("document.getElementById('explainCloseBtn').click()");
  await waitFor(cdp, "!document.getElementById('explainOverlay').classList.contains('show')", 5000, "解析层关闭");
  log("结束本轮后：可查看完整解析（共 " + firstIds.length + " 题）  ok");

  // 4) 刷新页面（重新连接）：仍可查看，且题目顺序与本轮结束前实际顺序一致（打乱模式下不重新随机）
  await cdp.send("Page.reload");
  await sleep(300);
  await waitFor(cdp, "document.readyState === 'complete' && !!document.getElementById('startBtn')", 15000, "刷新后页面加载");
  await waitFor(cdp, "document.getElementById('connStatus').classList.contains('online')", 15000, "刷新后连接服务端");
  await sleep(300);
  await waitFor(cdp, "!document.getElementById('welcomeExplainBtn').classList.contains('hide')", 10000, "刷新后欢迎页解析入口显示");
  await cdp.eval("document.getElementById('welcomeExplainBtn').click()");
  await waitFor(cdp, "document.getElementById('explainOverlay').classList.contains('show')", 10000, "刷新后解析覆盖层显示");
  const secondIds = await cdp.eval("[...document.querySelectorAll('#explainList .explain-item')].map(el => el.querySelector('.explain-stem').textContent)");
  if (JSON.stringify(secondIds) !== JSON.stringify(firstIds)) {
    throw new Error("刷新后解析题序与本轮不一致: " + JSON.stringify([firstIds, secondIds]));
  }
  const secondRows = await cdp.eval(`[...document.querySelectorAll('#explainList .explain-item')].map(el => ({
    ok: el.classList.contains('ok'), text: el.innerText }))`);
  if (JSON.stringify(secondRows.map((r) => r.text)) !== JSON.stringify(firstDetails)) {
    throw new Error("刷新（重启客户端）后解析内容（含你的答案）与本轮结束前不一致: " + JSON.stringify([firstDetails, secondRows]));
  }
  if (secondRows.some((r) => r.text.includes("（未作答）"))) {
    throw new Error("刷新（重启客户端）后解析不应显示“（未作答）”: " + JSON.stringify(secondRows));
  }
  log("刷新（重启客户端）后：解析入口仍可用，题序一致，你的答案仍为已提交答案  ok");

  log("ALL_BEFORE_EXAM_EXPLANATION_CHECKS_PASSED");
  ws.close();
  process.exit(0);
})().catch((err) => {
  console.error("BEFORE_EXAM_EXPLANATION_E2E_FAILED: " + (err && err.stack || err));
  process.exit(1);
});
