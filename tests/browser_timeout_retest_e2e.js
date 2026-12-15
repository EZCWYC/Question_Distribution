/*
 * 真实浏览器端到端：超时自动结算后，只要本轮还有剩余次数就能重新测试。
 * 用法：node browser_timeout_retest_e2e.js <CDP端口> <客户端HTML file://URL> <姓名> <总题数> <开始考试回调URL> <改短时限回调URL>
 */
"use strict";

const cdpPort = process.argv[2];
const targetUrl = process.argv[3];
const studentName = process.argv[4] || "张三";
const expectTotal = Number(process.argv[5] || 5);
const startCallback = process.argv[6];
const shortenCallback = process.argv[7];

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

  // 开始答题，然后让服务端把该会话的开始时刻前移，制造超时
  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "第一题显示");
  const shortenRes = await fetch(shortenCallback, { method: "POST" });
  if (!shortenRes.ok) throw new Error("通知服务端制造超时失败: " + shortenRes.status);

  await waitFor(cdp, "document.getElementById('examOverlay').classList.contains('show')", 15000, "超时提示层");
  const timeoutView = await cdp.eval(`(() => ({
    title: document.getElementById('examTitle').textContent,
    hasRetest: !!document.getElementById('examRetestBtn'),
    retestDisabled: document.getElementById('examRetestBtn').disabled,
    hint: document.getElementById('examRetestHint').textContent,
    hasBack: !!document.getElementById('examAckBtn'),
  }))()`);
  if (timeoutView.title.trim() !== "考试时间已到") throw new Error("超时标题异常: " + JSON.stringify(timeoutView));
  if (!timeoutView.hasRetest || !timeoutView.hasBack) throw new Error("超时提示层缺少按钮: " + JSON.stringify(timeoutView));
  if (timeoutView.retestDisabled) throw new Error("还有剩余次数时“重新测试”不应置灰: " + JSON.stringify(timeoutView));
  log("超时提示层：考试时间已到 + 可重新测试  ok");

  // 点击“重新测试”：应真的重新开始（不询问姓名，直接进入答题，计时重置）
  const promptsBefore = dialogs.filter((d) => d.type === "prompt").length;
  await cdp.eval("document.getElementById('examRetestBtn').click()");
  await waitFor(cdp, "!document.getElementById('examOverlay').classList.contains('show')", 10000, "超时提示层关闭");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "重新测试后进入答题");
  await waitFor(cdp, "document.getElementById('indexText').textContent.startsWith('第 1 / ')", 10000, "重新测试第 1 题");
  const promptsAfter = dialogs.filter((d) => d.type === "prompt").length;
  if (promptsAfter !== promptsBefore) throw new Error("重新测试不应再次询问姓名");
  const leftVisible = await cdp.eval("!document.getElementById('leftText').hidden");
  if (!leftVisible) throw new Error("重新测试后应重新显示剩余时间");
  log("超时后重新测试成功：进入第 1 题、计时已重置  ok");

  log("ALL_TIMEOUT_RETEST_CHECKS_PASSED");
  ws.close();
  process.exit(0);
})().catch((err) => {
  console.error("TIMEOUT_RETEST_E2E_FAILED: " + (err && err.stack || err));
  process.exit(1);
});
