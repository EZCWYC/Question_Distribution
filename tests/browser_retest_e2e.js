/*
 * 真实浏览器端到端：同一 IP 免重复姓名、重新测试按钮、剩余次数与剩余时间显示。
 * 用法：node browser_retest_e2e.js <CDP端口> <客户端HTML file://URL> <姓名> <总题数> <开始考试回调URL>
 * 前置：tests/test_browser_e2e.py 启动服务端（限制 2 次 / 1 分钟）、生成 HTML、以远程调试启动 Edge。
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
    dialogs.push({ type: p.type, message: p.message, defaultPrompt: p.defaultPrompt });
    const params = { accept: true };
    if (p.type === "prompt") params.promptText = studentName;
    await cdp.send("Page.handleJavaScriptDialog", params);
  });

  await cdp.send("Page.enable");
  await cdp.send("Runtime.enable");
  await cdp.send("Page.navigate", { url: targetUrl });
  await sleep(300);

  await waitFor(cdp, "document.readyState === 'complete' && !!document.getElementById('startBtn')", 15000, "页面加载");
  // 打开页面先探测该 IP 是否有已保存姓名（没有则弹出姓名输入框）；输入完姓名后才上报姓名+哈希并握手
  const deadline1 = Date.now() + 5000;
  while (!dialogs.some((d) => d.type === "prompt" && d.message === "你的名字是？")) {
    if (Date.now() > deadline1) throw new Error("打开页面探测后没有弹出姓名输入框");
    await sleep(80);
  }
  await waitFor(cdp, "document.getElementById('connStatus').classList.contains('online')", 15000, "连接服务端");
  if (dialogs.some((d) => d.type === "alert")) throw new Error("不应再弹出连接成功提示");
  log("首次打开姓名输入框 ok");

  // 通知 Python 在服务端点击“开始考试”
  const startedRes = await fetch(startCallback, { method: "POST" });
  if (!startedRes.ok) throw new Error("通知服务端开始考试失败: " + startedRes.status);

  // 第一次开始：姓名已在探测后询问并上报，这里不再询问
  const welcomeAttempts = await cdp.eval("document.getElementById('attemptsText').textContent");
  if (!welcomeAttempts.includes("剩余可测试次数：2")) throw new Error("欢迎页剩余次数异常: " + welcomeAttempts);
  log("欢迎页剩余次数：" + welcomeAttempts.trim() + "  ok");
  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "第一题显示");
  if (dialogs.filter((d) => d.type === "prompt" && d.message === "你的名字是？").length !== 1) {
    throw new Error("打开页面应只询问一次姓名（开始答题不再重复询问）: " + JSON.stringify(dialogs));
  }
  log("第一次开始：未再次询问姓名（打开页面已询问 1 次）  ok");

  // 剩余次数提示：答题中显示“本次为第 1 次测试（本轮共 2 次）”
  await waitFor(cdp, "!document.getElementById('attemptsText').hidden", 5000, "剩余次数提示显示");
  const attemptsText = await cdp.eval("document.getElementById('attemptsText').textContent");
  if (!attemptsText.includes("第 1 次测试")) throw new Error("剩余次数显示异常: " + attemptsText);
  log("答题中次数显示：" + attemptsText.trim() + "  ok");

  // 剩余时间提示：限制 1 分钟，应显示剩余 00:xx
  await waitFor(cdp, "!document.getElementById('leftText').hidden", 5000, "剩余时间显示");
  const leftText = await cdp.eval("document.getElementById('leftText').textContent");
  if (!/^剩余 0:5\d$|^剩余 00:5\d$/.test(leftText.trim())) throw new Error("剩余时间显示异常: " + leftText);
  log("剩余时间显示：" + leftText.trim() + "  ok");

  // 答完 5 题并提交
  await answerAll(cdp, expectTotal);
  await sleep(500);
  const firstScore = await cdp.eval("document.getElementById('scoreNum').textContent");
  if (firstScore !== "25") throw new Error("第一次分数异常: " + firstScore);
  const retestVisible = await cdp.eval("!!document.getElementById('retestBtn') && document.getElementById('retestBtn').offsetParent !== null");
  if (!retestVisible) throw new Error("结果页没有显示“重新测试”按钮");
  const beforeRetestHint = await cdp.eval("document.getElementById('retestHint').textContent");
  if (!beforeRetestHint.includes("1 次")) throw new Error("结果页剩余次数提示异常: " + beforeRetestHint);
  log("结果页：重新测试按钮 + " + beforeRetestHint.trim() + "  ok");

  // 点击“重新测试”：同一场考试内不再询问姓名，直接进入答题
  const promptsBefore = dialogs.filter((d) => d.type === "prompt").length;
  await cdp.eval("document.getElementById('retestBtn').click()");
  await waitFor(cdp, "document.getElementById('resultOverlay').classList.contains('show') === false", 10000, "结果层关闭");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "重新测试后第一题显示");
  await waitFor(cdp, "document.getElementById('indexText').textContent.startsWith('第 1 / ')", 10000, "重新测试第 1 题");
  const promptsAfter = dialogs.filter((d) => d.type === "prompt").length;
  if (promptsAfter !== promptsBefore) throw new Error("重新测试不应再次询问姓名: " + JSON.stringify(dialogs));
  log("重新测试：未再次询问姓名  ok");

  const attemptsText2 = await cdp.eval("document.getElementById('attemptsText').textContent");
  if (!attemptsText2.includes("第 2 次测试")) throw new Error("答题中次数提示异常: " + attemptsText2);
  log("答题中次数提示：" + attemptsText2.trim() + "  ok");

  // 第二次提交后次数用尽：按钮禁用并提示
  await answerAll(cdp, expectTotal);
  await sleep(400);
  await waitFor(cdp, "document.getElementById('retestBtn').disabled === true", 5000, "重新测试按钮禁用");
  const exhausted = await cdp.eval("document.getElementById('retestHint').textContent");
  if (!exhausted.includes("已用完")) throw new Error("次数用尽提示异常: " + exhausted);
  log("次数用尽：按钮禁用 + " + exhausted.trim() + "  ok");

  log("ALL_RETEST_CHECKS_PASSED");
  ws.close();
  process.exit(0);
})().catch((err) => {
  console.error("RETEST_E2E_FAILED: " + (err && err.stack || err));
  process.exit(1);
});
