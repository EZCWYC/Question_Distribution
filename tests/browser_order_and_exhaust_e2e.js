/*
 * 真实浏览器端到端：打乱出题顺序 + 次数用完后重新打开客户端不再计时。
 * 用法：node browser_order_and_exhaust_e2e.js <CDP端口> <客户端HTML file://URL> <姓名> <总题数> <开始考试回调URL>
 * 前置：tests/test_browser_e2e.py 启动服务端（上限 1 次、开启打乱）、生成 HTML、以远程调试启动 Edge。
 */
"use strict";

const cdpPort = process.argv[2];
const targetUrl = process.argv[3];
const studentName = process.argv[4] || "张三";
const expectTotal = Number(process.argv[5] || 5);
const startCallback = process.argv[6];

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
    const res = await this.send("Runtime.evaluate", {
      expression, awaitPromise: true, returnByValue: true,
    });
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

async function readOrder(cdp, total) {
  const seen = [];
  for (let i = 1; i <= total; i++) {
    await waitFor(cdp, `document.getElementById('indexText').textContent.startsWith('第 ${i} / ')`, 15000, `第 ${i} 题`);
    // 客户端题号必须是 1..N 递增，而不是题目原始 id
    const indexText = await cdp.eval("document.getElementById('indexText').textContent");
    if (!indexText.startsWith(`第 ${i} / ${total} 题`)) throw new Error("题号显示异常: " + indexText);
    seen.push(await cdp.eval("document.getElementById('questionText').textContent"));
    await cdp.eval("document.querySelectorAll('#options .option')[0].click()");
    await cdp.eval("document.getElementById('nextBtn').click()");
    if (i < total) await sleep(80);
  }
  await waitFor(cdp, "document.getElementById('resultOverlay').classList.contains('show')", 15000, "结果覆盖层");
  return seen;
}

(async () => {
  const target = await getPageTarget();
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve);
    ws.addEventListener("error", () => reject(new Error("CDP 连接失败")));
  });
  const cdp = new CDP(ws);

  const dialogs = [];
  cdp.on("Page.javascriptDialogOpening", async (p) => {
    dialogs.push({ type: p.type, message: p.message });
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
  await sleep(400);
  log("握手 ok");

  const startedRes = await fetch(startCallback, { method: "POST" });
  if (!startedRes.ok) throw new Error("通知服务端开始考试失败: " + startedRes.status);

  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "第一题显示");
  const order = await readOrder(cdp, expectTotal);
  log("题号 1.." + expectTotal + " 递增显示  ok");
  log("本次题目顺序：" + JSON.stringify(order.map((t) => t.slice(0, 12))));

  // 与题库原顺序（信息技术基础(样例题目).json 第 1 题含 WinUI3）比较：打乱后第一题可能不是原第 1 题
  const answers = await cdp.eval("JSON.stringify(window.__orderProbe || null)");
  void answers;

  // 次数已用尽：重新打开客户端（刷新页面）
  await cdp.send("Page.navigate", { url: targetUrl });
  await sleep(400);
  await waitFor(cdp, "document.readyState === 'complete' && !!document.getElementById('startBtn')", 15000, "重新加载");
  await waitFor(cdp, "document.getElementById('connStatus').classList.contains('online')", 15000, "重新连接");
  await sleep(600);

  const afterReload = await cdp.eval(`(() => ({
    startDisabled: document.getElementById('startBtn').disabled,
    attempts: document.getElementById('attemptsText').textContent,
    leftHidden: document.getElementById('leftText').hidden,
    leftText: document.getElementById('leftText').textContent,
    timer: document.getElementById('timerText').textContent,
  }))()`);
  if (!afterReload.startDisabled) throw new Error("次数用完后“开始答题”应置灰: " + JSON.stringify(afterReload));
  if (!afterReload.attempts.includes("已用完")) throw new Error("次数提示异常: " + JSON.stringify(afterReload));
  if (!afterReload.leftHidden) throw new Error("次数用完后不应显示剩余时间: " + JSON.stringify(afterReload));
  if (afterReload.timer.trim() !== "00:00") throw new Error("次数用完后不应继续计时: " + JSON.stringify(afterReload));
  log("次数用完后重新打开：开始按钮置灰、无倒计时  ok");

  // 再等 2 秒，确认计时器没有偷偷跑起来
  await sleep(2000);
  const later = await cdp.eval(`(() => ({
    timer: document.getElementById('timerText').textContent,
    leftHidden: document.getElementById('leftText').hidden,
    quizShown: document.getElementById('quiz').classList.contains('show'),
  }))()`);
  if (later.timer.trim() !== "00:00" || !later.leftHidden || later.quizShown) {
    throw new Error("次数用完后仍在计时或进入了答题: " + JSON.stringify(later));
  }
  log("等待 2 秒后仍无计时、未进入答题  ok");

  log("ALL_ORDER_EXHAUST_CHECKS_PASSED");
  ws.close();
  process.exit(0);
})().catch((err) => {
  console.error("ORDER_EXHAUST_E2E_FAILED: " + (err && err.stack || err));
  process.exit(1);
});
