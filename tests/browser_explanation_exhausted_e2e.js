/*
 * 真实浏览器端到端：“允许考试尝试次数用完后查看解析”。
 * 用法：node browser_explanation_exhausted_e2e.js <CDP端口> <客户端HTML file://URL> <姓名> <总题数> <开始考试回调URL>
 * 前置：tests/test_browser_e2e.py 启动服务端（已开启 show_explanation_when_attempts_exhausted、
 *       关闭 show_explanation_after_exam、max_attempts_per_ip=1）、生成 HTML、以远程调试启动 Edge。
 * 验证：作答最后一场期间隐藏入口；交卷后考试仍在进行即可查看解析；返回欢迎页/刷新页面后入口仍在且不可再开始；
 *       服务端由测试主线程在脚本结束后停止（脚本不要求教师停考）。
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

async function waitConnected(cdp) {
  await waitFor(cdp, "document.readyState === 'complete' && !!document.getElementById('startBtn')", 15000, "页面加载");
  await waitFor(cdp, "document.getElementById('connStatus').classList.contains('online')", 15000, "连接服务端");
  await sleep(400);
}

async function openExplanationAndCheck(cdp, entryId, label, expectAllOk = true) {
  await cdp.eval(`document.getElementById('${entryId}').click()`);
  await waitFor(cdp, "document.getElementById('explainOverlay').classList.contains('show')", 10000,
    label + "：解析覆盖层显示");
  const detail = await cdp.eval(`(() => {
    const items = Array.from(document.querySelectorAll('#explainList .explain-item'));
    return {
      count: items.length,
      allOk: items.every((el) => el.classList.contains('ok')),
      rows: items.map((el) => el.innerText),
      hint: document.getElementById('welcomeExplainHint').textContent,
    };
  })()`);
  if (detail.count !== expectTotal) throw new Error(label + "：解析题数异常: " + JSON.stringify(detail));
  if (expectAllOk && !detail.allOk) throw new Error(label + "：全部答对应全部为 ok: " + JSON.stringify(detail));
  if (expectAllOk && detail.rows.some((r) => r.includes("（未作答）"))) {
    throw new Error(label + "：已提交的题目不应显示“（未作答）”: " + JSON.stringify(detail.rows));
  }
  if (!expectAllOk && detail.allOk) throw new Error(label + "：刷新后未上报答案，不应全判对: " + JSON.stringify(detail));
  for (const text of detail.rows) {
    if (!text.includes("你的答案：") || !text.includes("正确答案：") ||
        !text.includes("题目解析：") || text.includes("（暂无解析）")) {
      throw new Error(label + "：解析项不完整: " + text);
    }
  }
  await cdp.eval("document.getElementById('explainCloseBtn').click()");
  await waitFor(cdp, "!document.getElementById('explainOverlay').classList.contains('show')", 5000,
    label + "：解析层关闭");
  log(label + "：共 " + detail.count + " 题解析完整  ok");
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
  await waitConnected(cdp);
  log("握手 ok");

  const startedRes = await fetch(startCallback, { method: "POST" });
  if (!startedRes.ok) throw new Error("通知服务端开始考试失败: " + startedRes.status);
  await sleep(300);

  // 未开始作答时次数未用完：所有解析入口隐藏
  const pre = await cdp.eval(`(() => ({
    welcome: document.getElementById('welcomeExplainBtn').classList.contains('hide'),
    result: document.getElementById('explainBtn').classList.contains('hide'),
    exam: document.getElementById('examExplainBtn').classList.contains('hide'),
  }))()`);
  if (!pre.welcome || !pre.result || !pre.exam) throw new Error("次数未用完不应显示解析入口: " + JSON.stringify(pre));
  log("次数未用完：解析入口隐藏  ok");

  // 开始作答（自动接受姓名 prompt）
  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "第一题显示");
  const answerIdx = [0, 0, 2, 0, 0];
  for (let i = 1; i <= expectTotal; i++) {
    await waitFor(cdp, `document.getElementById('indexText').textContent.startsWith('第 ${i} / ')`, 15000, `第 ${i} 题`);
    await cdp.eval(`document.querySelectorAll('#options .option')[${answerIdx[i - 1]}].click()`);
    if (i === expectTotal) {
      // 最后一次作答中（剩余次数已为 0）：入口必须全部隐藏
      await sleep(150);
      const during = await cdp.eval(`(() => ({
        welcome: document.getElementById('welcomeExplainBtn').classList.contains('hide'),
        result: document.getElementById('explainBtn').classList.contains('hide'),
        exam: document.getElementById('examExplainBtn').classList.contains('hide'),
      }))()`);
      if (!during.welcome || !during.result || !during.exam) {
        throw new Error("最后一场作答中不应显示解析入口: " + JSON.stringify(during));
      }
      log("最后一场作答中：解析入口隐藏  ok");
    }
    await cdp.eval("document.getElementById('nextBtn').click()");
    if (i < expectTotal) await sleep(80);
  }
  await waitFor(cdp, "document.getElementById('resultOverlay').classList.contains('show')", 15000, "结果覆盖层");
  await sleep(250);
  await waitFor(cdp, "!document.getElementById('explainBtn').classList.contains('hide')", 5000, "结果页解析入口显示");
  log("交卷后（教师未停考）：结果页解析入口出现  ok");
  await openExplanationAndCheck(cdp, "explainBtn", "结果页解析");

  // 返回欢迎页：次数已用完、开始按钮置灰、欢迎页解析入口可见可用
  await cdp.eval("document.getElementById('backBtn').click()");
  await waitFor(cdp, "document.getElementById('welcome').style.display !== 'none'", 5000, "返回欢迎页");
  await sleep(150);
  const welcome = await cdp.eval(`(() => ({
    startDisabled: document.getElementById('startBtn').disabled,
    attempts: document.getElementById('attemptsText').textContent,
    explainVisible: !document.getElementById('welcomeExplainBtn').classList.contains('hide'),
  }))()`);
  if (!welcome.startDisabled || !welcome.attempts.includes("已用完") || !welcome.explainVisible) {
    throw new Error("欢迎页状态异常: " + JSON.stringify(welcome));
  }
  log("返欢迎页：开始按钮置灰、次数已用完文案、解析入口可见  ok");
  await openExplanationAndCheck(cdp, "welcomeExplainBtn", "欢迎页解析");

  // 刷新页面：握手直接下发耗尽状态与可用解析，不自动进入答题/计时
  await cdp.send("Page.reload");
  await waitConnected(cdp);
  const reloaded = await cdp.eval(`(() => ({
    quizShown: document.getElementById('quiz').classList.contains('show'),
    startDisabled: document.getElementById('startBtn').disabled,
    explainVisible: !document.getElementById('welcomeExplainBtn').classList.contains('hide'),
    leftHidden: document.getElementById('leftText').hidden,
    attempts: document.getElementById('attemptsText').textContent,
  }))()`);
  if (reloaded.quizShown || !reloaded.startDisabled || !reloaded.explainVisible ||
      !reloaded.leftHidden || !reloaded.attempts.includes("已用完")) {
    throw new Error("刷新后状态异常: " + JSON.stringify(reloaded));
  }
  await sleep(1200);
  const still = await cdp.eval(`(() => ({
    quizShown: document.getElementById('quiz').classList.contains('show'),
    leftHidden: document.getElementById('leftText').hidden,
    timer: document.getElementById('timerText').textContent,
  }))()`);
  if (still.quizShown || !still.leftHidden || still.timer !== "00:00") {
    throw new Error("刷新后不应自动进入答题/计时: " + JSON.stringify(still));
  }
  log("刷新后：入口仍可见、开始置灰、未自动答题计时  ok");
  // 刷新（重启客户端）后本会话本地没有作答记录：解析仍可打开，且服务端用已保存的提交答案回显“你的答案”（不应显示未作答）
  await openExplanationAndCheck(cdp, "welcomeExplainBtn", "刷新后欢迎页解析");

  log("ALL_EXPLANATION_EXHAUSTED_CHECKS_PASSED");
  ws.close();
  process.exit(0);
})().catch((err) => {
  console.error("EXPLANATION_EXHAUSTED_E2E_FAILED: " + (err && err.stack || err));
  process.exit(1);
});
