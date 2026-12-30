/*
 * 真实浏览器端到端：完成一次测试后重新打开（刷新）客户端，欢迎页应仍显示“上一轮得分：N 分”。
 * 用法：node browser_last_score_e2e.js <CDP端口> <客户端HTML file://URL> <姓名> <总题数> <开始考试回调URL>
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
  await waitFor(cdp, "!!document.getElementById('startBtn') && !document.getElementById('startBtn').disabled", 10000, "开始按钮可点");
  if (dialogs.filter((d) => d.type === "prompt").length !== 1) {
    throw new Error("首次打开（该 IP 尚无姓名记录）应询问一次姓名: " + JSON.stringify(dialogs));
  }

  // 首次打开、尚未测试：不应显示上一轮得分
  const before = await cdp.eval(`JSON.stringify({ hidden: document.getElementById('lastScoreText').hidden, text: document.getElementById('lastScoreText').textContent })`);
  if (!JSON.parse(before).hidden) throw new Error("首次打开不应显示上一轮得分: " + before);
  log("首次打开（未测试过）不显示上一轮得分  ok");

  const startedRes = await fetch(startCallback, { method: "POST" });
  if (!startedRes.ok) throw new Error("通知服务端开始考试失败: " + startedRes.status);
  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "第一题显示");
  await waitFor(cdp, "document.getElementById('questionText').textContent.trim().length > 0", 10000, "第一题内容");
  for (let i = 1; i <= expectTotal; i++) {
    await waitFor(cdp, `document.getElementById('indexText').textContent.startsWith('第 ${i} / ')`, 10000, `第 ${i} 题`);
    // 信息技术基础(样例题目).json 的正确选项下标
    const answerIdx = [0, 0, 2, 0, 0];
    await cdp.eval(`document.querySelectorAll('#options .option')[${answerIdx[i - 1]}].click()`);
    await cdp.eval("document.getElementById('nextBtn').click()");
    if (i < expectTotal) await waitFor(cdp, `document.getElementById('indexText').textContent.startsWith('第 ${i + 1} / ')`, 10000, `切到第 ${i + 1} 题`);
  }
  await waitFor(cdp, "document.getElementById('resultOverlay').classList.contains('show')", 10000, "结果覆盖层");
  const result = JSON.parse(await cdp.eval(`JSON.stringify({ score: document.getElementById('scoreNum').textContent, line: document.getElementById('scoreLine').textContent })`));
  if (result.score !== "25") throw new Error("结果分数异常: " + JSON.stringify(result));
  log("测试完成，结果页得分：" + result.line + "  ok");

  // 重新打开客户端（重新加载整个页面）：内存状态全部丢失，应仍从服务端握手拿到上一轮得分
  await cdp.send("Page.navigate", { url: targetUrl });
  await sleep(400);
  await waitFor(cdp, "document.readyState === 'complete' && !!document.getElementById('startBtn')", 15000, "重新打开后页面加载");
  await waitFor(cdp, "document.getElementById('connStatus').classList.contains('online')", 15000, "重新打开后连接服务端");
  await waitFor(cdp, "!document.getElementById('lastScoreText').hidden", 10000, "重新打开后显示上一轮得分");
  if (dialogs.filter((d) => d.type === "prompt").length !== 1) {
    throw new Error("同一 IP 重新打开客户端不应再次询问姓名: " + JSON.stringify(dialogs));
  }
  const welcome = JSON.parse(await cdp.eval(`JSON.stringify({
    lastHidden: document.getElementById('lastScoreText').hidden,
    lastText: document.getElementById('lastScoreText').textContent,
    lastNum: document.getElementById('lastScoreNum').textContent,
    resultShown: document.getElementById('resultOverlay').classList.contains('show'),
    welcomeDisplay: getComputedStyle(document.getElementById('welcome')).display,
    scoreNum: document.getElementById('scoreNum').textContent
  })`));
  if (welcome.lastHidden) throw new Error("重新打开后没有显示上一轮得分: " + JSON.stringify(welcome));
  if (!welcome.lastText.includes("上一轮得分") || !welcome.lastText.includes("25")) throw new Error("上一轮得分文案异常: " + JSON.stringify(welcome));
  if (welcome.lastNum !== result.score) throw new Error("上一轮得分与服务端结果不一致: " + JSON.stringify([welcome, result]));
  if (welcome.resultShown) throw new Error("重新打开后不应仍停留在结果覆盖层");
  if (welcome.welcomeDisplay === "none") throw new Error("重新打开后应在欢迎页显示上一轮得分");
  log("重新打开客户端后主界面显示：" + welcome.lastText.trim() + "  ok");

  if (stopCallback) {
    // 服务端结束本轮考试后，客户端应显示“考试已结束”，且上一轮得分仍保留
    const stoppedRes = await fetch(stopCallback, { method: "POST" });
    if (!stoppedRes.ok) throw new Error("通知服务端结束考试失败: " + stoppedRes.status);
    await waitFor(cdp, "document.getElementById('attemptsText').textContent.includes('考试已结束')", 10000, "结束考试后显示考试已结束");
    const endedView = JSON.parse(await cdp.eval(`JSON.stringify({
      lastHidden: document.getElementById('lastScoreText').hidden,
      lastText: document.getElementById('lastScoreText').textContent,
      lastNum: document.getElementById('lastScoreNum').textContent,
      attempts: document.getElementById('attemptsText').textContent
    })`));
    if (endedView.lastHidden || !endedView.lastText.includes("上一轮得分") || endedView.lastNum !== result.score) {
      throw new Error("服务端结束考试后上一轮得分消失: " + JSON.stringify(endedView));
    }
    log("服务端结束考试后仍显示：" + endedView.lastText.trim() + " / " + endedView.attempts.trim() + "  ok");

    // 结束考试后再次重新打开客户端：上一轮得分不能消失
    await cdp.send("Page.navigate", { url: targetUrl });
    await sleep(400);
    await waitFor(cdp, "document.readyState === 'complete' && !!document.getElementById('startBtn')", 15000, "结束考试后重新打开页面加载");
    await waitFor(cdp, "document.getElementById('connStatus').classList.contains('online')", 15000, "结束考试后重新打开连接服务端");
    await waitFor(cdp, "!document.getElementById('lastScoreText').hidden", 10000, "结束考试后重新打开仍显示上一轮得分");
    if (dialogs.filter((d) => d.type === "prompt").length !== 1) {
      throw new Error("老师停止考试后同一 IP 重新打开客户端不应再次询问姓名: " + JSON.stringify(dialogs));
    }
    const afterStop = JSON.parse(await cdp.eval(`JSON.stringify({
      lastHidden: document.getElementById('lastScoreText').hidden,
      lastText: document.getElementById('lastScoreText').textContent,
      lastNum: document.getElementById('lastScoreNum').textContent,
      attempts: document.getElementById('attemptsText').textContent,
      startDisabled: document.getElementById('startBtn').disabled,
      welcomeNotice: document.getElementById('welcomeNotice').textContent
    })`));
    if (afterStop.lastHidden || !afterStop.lastText.includes("上一轮得分") || afterStop.lastNum !== result.score) {
      throw new Error("服务端结束考试后重新连接导致上一轮成绩消失: " + JSON.stringify(afterStop));
    }
    log("服务端结束考试后重新打开客户端仍显示：" + afterStop.lastText.trim() + "  ok");
  }
  log("ALL_LAST_SCORE_CHECKS_PASSED");
  ws.close();
  process.exit(0);
})().catch((err) => {
  console.error("LAST_SCORE_E2E_FAILED: " + (err && err.stack || err));
  process.exit(1);
});
