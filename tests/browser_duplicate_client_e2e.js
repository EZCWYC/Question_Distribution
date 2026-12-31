/*
 * 真实浏览器端到端：一个客户端正在测试时，同一 IP 再打开第二个客户端应被服务端自动拒绝；
 * 第二个客户端显示“检测到重复连接”提示层，不重连；第一个客户端进度不受影响，服务端列表只显示第一个的进度。
 * 用法：node browser_duplicate_client_e2e.js <CDP端口> <客户端HTML file://URL> <姓名> <总题数> <开始考试回调URL>
 */
"use strict";

const cdpPort = process.argv[2];
const targetUrl = process.argv[3];
const studentName = process.argv[4] || "张三";
const expectTotal = Number(process.argv[5] || 5);
const startCallback = process.argv[6];

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (...a) => console.log(...a);

async function getPageTargets() {
  for (let i = 0; i < 80; i++) {
    try {
      const res = await fetch(`http://127.0.0.1:${cdpPort}/json/list`);
      const list = await res.json();
      const pages = list.filter((t) => t.type === "page");
      if (pages.length) return pages;
    } catch (e) { /* not ready */ }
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

async function attach(wsUrl) {
  const ws = new WebSocket(wsUrl);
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
  return cdp;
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
  const pages = await getPageTargets();
  const cdp1 = await attach(pages[0].webSocketDebuggerUrl);
  await cdp1.send("Page.navigate", { url: targetUrl });
  await sleep(300);
  await waitFor(cdp1, "document.readyState === 'complete' && !!document.getElementById('startBtn')", 15000, "第一页面加载");
  await waitFor(cdp1, "document.getElementById('connStatus').classList.contains('online')", 15000, "第一页面连接服务端");
  await sleep(300);
  log("第一个客户端握手 ok");

  const startedRes = await fetch(startCallback, { method: "POST" });
  if (!startedRes.ok) throw new Error("通知服务端开始考试失败: " + startedRes.status);
  await sleep(250);

  // 第一个客户端开始作答：第 1 题答对并进入第 2 题（服务端进度 2/5）
  await cdp1.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp1, "document.getElementById('quiz').classList.contains('show')", 15000, "第一题显示");
  await waitFor(cdp1, "document.getElementById('indexText').textContent.startsWith('第 1 / ')", 10000, "第 1 题");
  await cdp1.eval("document.querySelectorAll('#options .option')[0].click()");
  await cdp1.eval("document.getElementById('nextBtn').click()");
  await waitFor(cdp1, "document.getElementById('indexText').textContent.startsWith('第 2 / ')", 10000, "第 2 题");
  log("第一个客户端答题中（第 2 题） ok");

  // 同一浏览器再开第二个标签页/客户端（同 IP）
  const created = await cdp1.send("Target.createTarget", { url: targetUrl });
  const target2 = await (async () => {
    for (let i = 0; i < 80; i++) {
      const list = await (await fetch(`http://127.0.0.1:${cdpPort}/json/list`)).json();
      const found = list.find((t) => t.type === "page" && t.id === created.targetId);
      if (found) return found;
      await sleep(150);
    }
    throw new Error("找不到第二个页面目标");
  })();
  const cdp2 = await attach(target2.webSocketDebuggerUrl);
  await waitFor(cdp2, "document.readyState === 'complete' && !!document.getElementById('startBtn')", 15000, "第二页面加载");
  await waitFor(cdp2, "document.getElementById('examOverlay').classList.contains('show')", 15000, "第二客户端显示重复连接提示层");
  await sleep(250);
  const second = await cdp2.eval(`(() => ({
    title: document.getElementById('examTitle').textContent,
    detail: document.getElementById('examDetail').textContent,
    connText: document.getElementById('connText').textContent,
    startDisabled: document.getElementById('startBtn').disabled,
    nextDisabled: document.getElementById('nextBtn').disabled,
    resultShown: document.getElementById('resultOverlay').classList.contains('show'),
  }))()`);
  if (second.title !== "检测到重复连接") throw new Error("第二个客户端提示标题异常: " + JSON.stringify(second));
  if (!second.detail.includes("同一 IP 已有客户端正在测试")) throw new Error("第二个客户端提示内容异常: " + JSON.stringify(second));
  if (second.connText !== "重复连接已拒绝") throw new Error("第二个客户端连接状态异常: " + JSON.stringify(second));
  if (!second.startDisabled || !second.nextDisabled) throw new Error("第二个客户端应禁用作答入口: " + JSON.stringify(second));
  if (second.resultShown) throw new Error("第二个客户端不应进入结果页: " + JSON.stringify(second));
  await sleep(2300); // 验证第二个客户端不再重连（否则提示层可能被重新连接流程改写）
  const stillBlocked = await cdp2.eval("document.getElementById('examOverlay').classList.contains('show') && document.getElementById('examTitle').textContent === '检测到重复连接'");
  if (!stillBlocked) throw new Error("第二个客户端断开后不应自动重连");
  log("第二个客户端被自动拒绝：提示“检测到重复连接”，不重连  ok");

  // 第一个客户端不应受影响：仍在第 2 题，可继续选择并进入第 3 题
  const firstBefore = await cdp1.eval(`(() => ({
    quizShown: document.getElementById('quiz').classList.contains('show'),
    index: document.getElementById('indexText').textContent,
    examOverlayShown: document.getElementById('examOverlay').classList.contains('show'),
  }))()`);
  if (!firstBefore.quizShown || !firstBefore.index.startsWith("第 2 / ") || firstBefore.examOverlayShown) {
    throw new Error("第二个客户端连接影响了第一个客户端: " + JSON.stringify(firstBefore));
  }
  await cdp1.eval("document.querySelectorAll('#options .option')[0].click()");
  await cdp1.eval("document.getElementById('nextBtn').click()");
  await waitFor(cdp1, "document.getElementById('indexText').textContent.startsWith('第 3 / ')", 10000, "第一个客户端进入第 3 题");
  log("第一个客户端进度不受影响，可继续作答（第 3 题） ok");
  log("ALL_DUPLICATE_CLIENT_CHECKS_PASSED");

  wsCloseAll(cdp1, cdp2);
  process.exit(0);
})().catch((err) => {
  console.error("DUPLICATE_CLIENT_E2E_FAILED: " + ((err && err.stack) || err));
  process.exit(1);
});

function wsCloseAll() {
  for (const cdp of arguments) {
    try { cdp.ws.close(); } catch (e) { /* ignore */ }
  }
}
