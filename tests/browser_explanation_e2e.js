/*
 * 真实浏览器端到端：考试结束后“查看解析”（题目、我的答案正误、正确答案、题目解析）。
 * 用法：node browser_explanation_e2e.js <CDP端口> <客户端HTML file://URL> <姓名> <总题数> <开始考试回调URL> <停止考试回调URL>
 * 前置：tests/test_browser_e2e.py 启动服务端（已开启“考试结束后允许查看解析”），生成 HTML、以远程调试启动 Edge。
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
  await sleep(400);
  log("握手 ok");

  const startedRes = await fetch(startCallback, { method: "POST" });
  if (!startedRes.ok) throw new Error("通知服务端开始考试失败: " + startedRes.status);

  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "第一题显示");
  await answerAll(cdp, expectTotal);
  await sleep(300);

  // 考试仍在进行中：解析入口应隐藏
  const runningState = await cdp.eval(`(() => ({
    resultHidden: !document.getElementById('resultOverlay').classList.contains('show'),
    explainHidden: document.getElementById('explainBtn').classList.contains('hide'),
  }))()`);
  if (runningState.resultHidden) throw new Error("结果覆盖层未显示: " + JSON.stringify(runningState));
  if (!runningState.explainHidden) throw new Error("考试进行中不应显示“查看解析”: " + JSON.stringify(runningState));
  log("考试进行中：解析入口隐藏  ok");

  // 教师点击“结束考试”：结果页出现“查看解析”入口
  const stopRes = await fetch(stopCallback, { method: "POST" });
  if (!stopRes.ok) throw new Error("通知服务端停止考试失败: " + stopRes.status);
  await waitFor(cdp, "!document.getElementById('explainBtn').classList.contains('hide')", 10000, "查看解析入口显示");
  log("结束后：查看解析入口出现  ok");

  await cdp.eval("document.getElementById('explainBtn').click()");
  await waitFor(cdp, "document.getElementById('explainOverlay').classList.contains('show')", 10000, "解析覆盖层显示");
  const detail = await cdp.eval(`(() => {
    const items = Array.from(document.querySelectorAll('#explainList .explain-item'));
    return {
      count: items.length,
      allOk: items.every((el) => el.classList.contains('ok')),
      allBad: items.every((el) => el.classList.contains('bad')),
      rows: items.map((el) => el.innerText),
      sub: document.getElementById('explainSub').textContent,
    };
  })()`);
  if (detail.count !== expectTotal) throw new Error("解析题数异常: " + JSON.stringify(detail));
  if (!detail.allOk || detail.allBad) throw new Error("全对时解析项应全部为 ok: " + JSON.stringify(detail));
  for (let i = 0; i < detail.rows.length; i++) {
    const text = detail.rows[i] || "";
    if (!text.includes("第 " + (i + 1) + " 题")) throw new Error("缺少题号: " + text);
    if (!text.includes("你的答案：")) throw new Error("缺少你的答案: " + text);
    if (!text.includes("正确答案：")) throw new Error("缺少正确答案: " + text);
    if (!text.includes("题目解析：") || text.includes("（暂无解析）")) throw new Error("缺少题目解析: " + text);
  }
  log("解析面板：共 " + detail.count + " 题，全部答对，含你的答案/正确答案/题目解析  ok");

  await cdp.eval("document.getElementById('explainCloseBtn').click()");
  await waitFor(cdp, "!document.getElementById('explainOverlay').classList.contains('show')", 5000, "解析层关闭");
  log("关闭解析层  ok");

  // 老师开始新一轮后直接停止考试（学生未点击“开始答题”）：查看解析应全部为“（未作答）”，
  // 不能把上一轮的答案/结果残留到新一轮。
  const start2 = await fetch(startCallback, { method: "POST" });
  if (!start2.ok) throw new Error("通知服务端开始新一轮失败: " + start2.status);
  await waitFor(cdp, "document.getElementById('welcome').style.display !== 'none' && document.getElementById('welcomeNotice').textContent.includes('老师已开始新一轮考试')", 10000, "新一轮回到欢迎页");
  const stop2 = await fetch(stopCallback, { method: "POST" });
  if (!stop2.ok) throw new Error("通知服务端停止新一轮失败: " + stop2.status);
  await waitFor(cdp, "document.getElementById('examOverlay').classList.contains('show') && !document.getElementById('examExplainBtn').classList.contains('hide')", 10000, "新一轮停止后出现查看解析入口");
  await cdp.eval("document.getElementById('examExplainBtn').click()");
  await waitFor(cdp, "document.getElementById('explainOverlay').classList.contains('show')", 10000, "新一轮解析覆盖层显示");
  const freshRound = await cdp.eval(`(() => {
    const items = Array.from(document.querySelectorAll('#explainList .explain-item'));
    return {
      count: items.length,
      mine: items.map((el) => {
        const b = el.querySelector('.explain-row.mine b');
        return b ? b.textContent : '';
      }),
      rows: items.map((el) => el.innerText),
    };
  })()`);
  if (freshRound.count !== expectTotal) throw new Error("新一轮解析题数异常: " + JSON.stringify(freshRound));
  if (!freshRound.mine.every((v) => v === "（未作答）")) {
    throw new Error("新一轮未开始答题，查看解析应全部显示（未作答），不能残留上一轮答案: " + JSON.stringify(freshRound));
  }
  log("新一轮未开始答题：停止后查看解析全部显示（未作答），不残留上一轮答案  ok");

  log("ALL_EXPLANATION_CHECKS_PASSED");
  ws.close();
  process.exit(0);
})().catch((err) => {
  console.error("EXPLANATION_E2E_FAILED: " + (err && err.stack || err));
  process.exit(1);
});
