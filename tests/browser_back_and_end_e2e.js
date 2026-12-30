/*
 * 真实浏览器端到端：返回主界面 / 主界面显示上轮分数 / 考试结束后主界面显示“考试已结束” / 超时后仍可重测。
 * 用法：node browser_back_and_end_e2e.js <CDP端口> <客户端HTML file://URL> <姓名> <总题数> <开始考试回调URL> <停止考试回调URL>
 * 前置：tests/test_browser_e2e.py 启动服务端（不限次数），生成 HTML、以远程调试启动 Edge。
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

async function answerAll(cdp, total) {
  const answerIdx = [0, 0, 2, 0, 0];
  for (let i = 1; i <= total; i++) {
    await waitFor(cdp, `document.getElementById('indexText').textContent.startsWith('第 ${i} / ')`, 15000, `第 ${i} 题`);
    await cdp.eval(`document.querySelectorAll('#options .option')[${answerIdx[i - 1]}].click()`);
    await cdp.eval("document.getElementById('nextBtn').click()");
    if (i < total) await sleep(80);
  }
  await waitFor(cdp, "document.getElementById('resultOverlay').classList.contains('show')", 15000, "结果覆盖层");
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

  // 第一轮：答题并交卷
  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "第一题显示");
  await answerAll(cdp, expectTotal);
  await sleep(400);

  const resultView = await cdp.eval(`(() => ({
    retest: !!document.getElementById('retestBtn'),
    back: !!document.getElementById('backBtn'),
    backText: (document.getElementById('backBtn') || {}).textContent,
    score: document.getElementById('scoreNum').textContent,
  }))()`);
  if (!resultView.retest || !resultView.back) throw new Error("结果页缺少“重新测试/返回主界面”按钮: " + JSON.stringify(resultView));
  if ((resultView.backText || "").trim() !== "返回主界面") throw new Error("返回按钮文字异常: " + resultView.backText);
  log("结果页：重新测试 + 返回主界面  ok");

  // 点击“返回主界面”：回到欢迎页，显示上一轮分数
  await cdp.eval("document.getElementById('backBtn').click()");
  await waitFor(cdp, "!document.getElementById('resultOverlay').classList.contains('show')", 10000, "结果层关闭");
  await sleep(300);
  const welcome = await cdp.eval(`(() => ({
    notice: document.getElementById('welcomeNotice').textContent,
    lastHidden: document.getElementById('lastScoreText').hidden,
    lastText: document.getElementById('lastScoreText').textContent,
    startDisabled: document.getElementById('startBtn').disabled,
  }))()`);
  if (welcome.lastHidden) throw new Error("主界面没有显示上一轮分数: " + JSON.stringify(welcome));
  if (!welcome.lastText.includes("上一轮得分")) throw new Error("上轮分数文案异常: " + welcome.lastText);
  if (!welcome.lastText.includes(resultView.score)) throw new Error("上轮分数与结果不一致: " + JSON.stringify([welcome, resultView]));
  if (welcome.startDisabled) throw new Error("不限次数时开始按钮不应置灰: " + JSON.stringify(welcome));
  const connAfterBack = await cdp.eval("document.getElementById('connText').textContent");
  if (connAfterBack !== "已连接服务端") throw new Error("返回主界面后右上角应恢复“已连接服务端”: " + connAfterBack);
  log("返回主界面并显示上一轮分数：" + welcome.lastText.trim() + "  ok");

  // 服务端结束本轮考试：主界面应显示“考试已结束”，而不是次数提示
  const stopRes = await fetch(stopCallback, { method: "POST" });
  if (!stopRes.ok) throw new Error("通知服务端停止考试失败: " + stopRes.status);
  await waitFor(cdp, "document.getElementById('attemptsText').textContent.includes('考试已结束')", 10000, "主界面显示考试已结束");
  const ended = await cdp.eval(`(() => ({
    attempts: document.getElementById('attemptsText').textContent,
    exhausted: document.getElementById('attemptsText').classList.contains('exhausted'),
    startDisabled: document.getElementById('startBtn').disabled,
  }))()`);
  if (ended.attempts.trim() !== "考试已结束") throw new Error("结束状态文案异常: " + JSON.stringify(ended));
  if (!ended.startDisabled) throw new Error("考试结束后开始按钮应置灰: " + JSON.stringify(ended));
  log("考试结束后主界面显示：考试已结束  ok");

  // 重新开始一轮：主界面恢复可开始，且“考试已结束”消失
  const restartRes = await fetch(startCallback, { method: "POST" });
  if (!restartRes.ok) throw new Error("通知服务端重新开始考试失败: " + restartRes.status);
  await waitFor(cdp, "!document.getElementById('attemptsText').textContent.includes('考试已结束')", 10000, "恢复可开始状态");
  await waitFor(cdp, "document.getElementById('startBtn').disabled === false", 10000, "开始按钮恢复可点");
  const connAfterRestart = await cdp.eval("document.getElementById('connText').textContent");
  if (connAfterRestart !== "已连接服务端") throw new Error("重新开始后右上角仍显示旧状态: " + connAfterRestart);
  log("新一轮开始后主界面恢复可开始  ok");
  log("新一轮开始后右上角状态恢复：已连接服务端  ok");

  // 再次作答并停留在结果页（右上角显示“测试已结束”）：老师停考后重新开始，
  // 结果层应收起、回到欢迎页，右上角恢复为“已连接服务端”且“开始答题”可用
  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "第二次作答第一题显示");
  await answerAll(cdp, expectTotal);
  await sleep(300);
  const resultConn = await cdp.eval("document.getElementById('connText').textContent");
  if (resultConn !== "测试已结束") throw new Error("结果页右上角应为“测试已结束”: " + resultConn);
  const stopAgain = await fetch(stopCallback, { method: "POST" });
  if (!stopAgain.ok) throw new Error("通知服务端停止考试失败: " + stopAgain.status);
  await sleep(250);
  const restartAgain = await fetch(startCallback, { method: "POST" });
  if (!restartAgain.ok) throw new Error("通知服务端重新开始考试失败: " + restartAgain.status);
  await waitFor(cdp, "document.getElementById('connText').textContent === '已连接服务端'", 10000, "结果页重新开始后右上角恢复");
  const afterRestart = await cdp.eval(`(() => ({
    resultShown: document.getElementById('resultOverlay').classList.contains('show'),
    examShown: document.getElementById('examOverlay').classList.contains('show'),
    welcomeDisplay: getComputedStyle(document.getElementById('welcome')).display,
    startDisabled: document.getElementById('startBtn').disabled,
    connText: document.getElementById('connText').textContent,
  }))()`);
  if (afterRestart.resultShown || afterRestart.examShown) {
    throw new Error("结果页重新开始后结果/强制结束层应收起: " + JSON.stringify(afterRestart));
  }
  if (afterRestart.welcomeDisplay === "none" || afterRestart.startDisabled) {
    throw new Error("结果页重新开始后应回到欢迎页且可开始答题: " + JSON.stringify(afterRestart));
  }
  log("停留在结果页时老师重新开始：右上角恢复“已连接服务端”，结果层收起可再次答题  ok");

  log("ALL_BACK_END_CHECKS_PASSED");
  ws.close();
  process.exit(0);
})().catch((err) => {
  console.error("BACK_END_E2E_FAILED: " + (err && err.stack || err));
  process.exit(1);
});
