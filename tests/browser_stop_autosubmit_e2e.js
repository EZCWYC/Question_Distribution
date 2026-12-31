/*
 * 真实浏览器端到端：答题中老师点击“停止考试”，客户端立刻提交当前已选答案（含未点“下一题”的当前题），
 * 服务端按已选答案结算分数；客户端显示结果页（含“老师已停止考试，已自动交卷”），不再停留在“答题中”。
 * 用法：node browser_stop_autosubmit_e2e.js <CDP端口> <客户端HTML file://URL> <姓名> <总题数> <开始考试回调URL> <停止考试回调URL>
 */
"use strict";

const cdpPort = process.argv[2];
const targetUrl = process.argv[3];
const studentName = process.argv[4] || "张三";
const expectTotal = Number(process.argv[5] || 5);
const startCallback = process.argv[6];
const stopCallback = process.argv[7];

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (...a) => console.log(...a);

async function getPageTarget() {
  for (let i = 0; i < 60; i++) {
    try {
      const res = await fetch(`http://127.0.0.1:${cdpPort}/json/list`);
      const list = await res.json();
      const page = list.find((t) => t.type === "page");
      if (page) return page;
    } catch (e) { /* browser not ready */ }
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

  const startedRes = await fetch(startCallback, { method: "POST" });
  if (!startedRes.ok) throw new Error("通知服务端开始考试失败: " + startedRes.status);
  await sleep(250);

  // 开始作答：第 1、2 题选正确选项并点“下一题”；第 3 题只选择、不点“下一题”
  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "第一题显示");
  await waitFor(cdp, "document.getElementById('indexText').textContent.startsWith('第 1 / ')", 10000, "第 1 题");
  await cdp.eval("document.querySelectorAll('#options .option')[0].click()");
  await cdp.eval("document.getElementById('nextBtn').click()");
  await waitFor(cdp, "document.getElementById('indexText').textContent.startsWith('第 2 / ')", 10000, "第 2 题");
  await cdp.eval("document.querySelectorAll('#options .option')[0].click()");
  await cdp.eval("document.getElementById('nextBtn').click()");
  await waitFor(cdp, "document.getElementById('indexText').textContent.startsWith('第 3 / ')", 10000, "第 3 题");
  // 第 3 题正确选项下标为 2（信息技术基础样例题库），只选择，不点下一题
  await cdp.eval("document.querySelectorAll('#options .option')[2].click()");
  await sleep(150);
  const beforeStop = await cdp.eval(`(() => ({
    quizShown: document.getElementById('quiz').classList.contains('show'),
    resultShown: document.getElementById('resultOverlay').classList.contains('show'),
    index: document.getElementById('indexText').textContent,
  }))()`);
  if (!beforeStop.quizShown || beforeStop.resultShown) throw new Error("停止前应仍在答题中: " + JSON.stringify(beforeStop));
  log("停止前：答题中，已答第 1、2 题，第 3 题已选择尚未点下一题  ok");

  // 老师点击“停止考试”
  const stopRes = await fetch(stopCallback, { method: "POST" });
  if (!stopRes.ok) throw new Error("通知服务端停止考试失败: " + stopRes.status);
  await waitFor(cdp, "document.getElementById('resultOverlay').classList.contains('show')", 15000, "停止后自动交卷并显示结果页");
  await sleep(200);
  const after = await cdp.eval(`(() => ({
    score: document.getElementById('scoreNum').textContent,
    line: document.getElementById('scoreLine').textContent,
    detail: document.getElementById('resultDetail').textContent,
    connText: document.getElementById('connText').textContent,
    examOverlayShown: document.getElementById('examOverlay').classList.contains('show'),
  }))()`);
  if (after.score !== "15") throw new Error("停止后自动结算分数异常（应为 3 题正确 15 分）: " + JSON.stringify(after));
  if (!after.detail.includes("答对 3 / 5")) throw new Error("结果页答对题数异常: " + JSON.stringify(after));
  if (!after.detail.includes("老师已停止考试，已自动交卷")) throw new Error("结果页缺少自动交卷说明: " + JSON.stringify(after));
  if (after.examOverlayShown) throw new Error("停止后不应停留在“考试已停止”提示层: " + JSON.stringify(after));
  log("老师停止考试：客户端立即提交已选答案（含当前未点下一题的选项），服务端结算 15 分并显示结果页  ok");
  log("ALL_STOP_AUTOSUBMIT_CHECKS_PASSED");
  ws.close();
  process.exit(0);
})().catch((err) => {
  console.error("STOP_AUTOSUBMIT_E2E_FAILED: " + ((err && err.stack) || err));
  process.exit(1);
});
