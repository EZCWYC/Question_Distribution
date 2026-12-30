/*
 * 真实浏览器端到端验证脚本（Node 22+ 内置 WebSocket，无需额外依赖）。
 * 用法：node browser_e2e.js <CDP端口> <客户端HTML的file://URL> <姓名>
 * 前置：由 tests/test_browser_e2e.py 启动服务端、生成 HTML、以远程调试方式启动 Edge。
 */
"use strict";

const cdpPort = process.argv[2];
const targetUrl = process.argv[3];
const studentName = process.argv[4] || "张三";
const expectTotal = Number(process.argv[5] || 5);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (...a) => console.log(...a);

async function getPageTarget() {
  for (let i = 0; i < 50; i++) {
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
    ws.addEventListener("error", (e) => reject(new Error("CDP 连接失败")));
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
  // 记录页面发出的所有 WebSocket 消息，便于失败诊断（在页面脚本运行前注入：姓名输入后就立即上报 hello）
  await cdp.send("Page.addScriptToEvaluateOnNewDocument", {
    source: "(() => { const o = WebSocket.prototype.send; window.__sent = []; WebSocket.prototype.send = function (d) { try { window.__sent.push(String(d)); } catch (e) {} return o.apply(this, arguments); }; })()",
  });
  await cdp.send("Page.navigate", { url: targetUrl });
  await sleep(300);

  // 1) 打开页面先连接并发送 get_name 探测该 IP 本轮是否已有姓名；没有记录则弹出姓名输入框（此时尚未上报姓名/哈希），
  //    输入完成后才计算并上报 hello（不再弹“成功连接”提示）
  await waitFor(cdp, "document.readyState === 'complete' && !!document.getElementById('startBtn')", 15000, "页面加载");
  const deadline1 = Date.now() + 5000;
  while (!dialogs.some((d) => d.type === "prompt" && d.message === "你的名字是？")) {
    if (Date.now() > deadline1) throw new Error("打开页面后没有立刻弹出姓名输入框: " + JSON.stringify(dialogs));
    await sleep(80);
  }
  log("打开页面先探测姓名，无记录则弹出姓名输入框  ok");
  await waitFor(cdp, "document.getElementById('connStatus').classList.contains('online')", 15000, "输入姓名后连接服务端");
  if (dialogs.some((d) => d.type === "alert")) {
    throw new Error("不应再弹出连接成功提示: " + JSON.stringify(dialogs));
  }
  log("输入姓名后连接并握手，无连接成功提示  ok");
  await sleep(200);

  // 2) 点击开始答题 -> 未开始时显示“考试未开始”
  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('welcomeNotice').textContent.includes('考试未开始')", 5000, "考试未开始提示");
  if (dialogs.filter((d) => d.type === "prompt" && d.message === "你的名字是？").length !== 1) {
    throw new Error("姓名输入框应只在连接前询问一次: " + JSON.stringify(dialogs));
  }
  const sentList = await cdp.eval("window.__sent || []");
  if (!sentList.length || sentList[0] !== JSON.stringify({ type: "get_name" })) {
    throw new Error("打开页面应只先发送 get_name 姓名探测: " + JSON.stringify(sentList));
  }
  const helloMsg = sentList.filter((s) => s.includes('"hello"'))[0] || "";
  if (!helloMsg.includes('"name":"' + studentName + '"') || !/"client_hash":"[0-9a-f]{64}"/.test(helloMsg)) {
    throw new Error("hello 应同时携带姓名与客户端哈希: " + helloMsg);
  }
  log("姓名探测 get_name 不含姓名/哈希；输入姓名后的 hello 才同时携带姓名与哈希  ok");
  log("hello 同时上报姓名与客户端哈希  ok");
  log("连接前姓名输入框 ok");
  log("未开始考试时提示：考试未开始  ok");

  // 3) 通知编排进程（Python）在服务端点击“开始考试”，然后再次点击“开始答题”
  const startCallback = process.argv[6];
  const startedRes = await fetch(startCallback, { method: "POST" });
  if (!startedRes.ok) throw new Error("通知服务端开始考试失败: " + startedRes.status);
  await cdp.eval("document.getElementById('startBtn').click()");
  try {
    await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 10000, "第一题显示");
  } catch (e) {
    const dump = await cdp.eval(`JSON.stringify({
      welcomeNotice: document.getElementById('welcomeNotice').textContent,
      quizNotice: document.getElementById('quizNotice').textContent,
      indexText: document.getElementById('indexText').textContent,
      countText: document.getElementById('countText').textContent,
      connText: document.getElementById('connText').textContent,
      startDisabled: document.getElementById('startBtn').disabled,
      welcomeDisplay: getComputedStyle(document.getElementById('welcome')).display,
      quizClass: document.getElementById('quiz').className,
    })`);
    console.error("PAGE_DUMP " + dump + " DIALOGS " + JSON.stringify(dialogs));
    throw e;
  }
  await waitFor(cdp, "document.getElementById('questionText').textContent.trim().length > 0 && document.getElementById('indexText').textContent.startsWith('第 1 / ')", 10000, "第一题内容");
  const countText = await cdp.eval("document.getElementById('countText').textContent");
  if (!countText.includes(`共 ${expectTotal} 题`)) throw new Error("总题数显示异常: " + countText);
  log("开始答题：显示总题数 " + countText + "  ok");

  // 4) 逐题作答：下一题 / 最后一题变“提交答案”
  for (let i = 1; i <= expectTotal; i++) {
    await waitFor(cdp, `document.getElementById('indexText').textContent.startsWith('第 ${i} / ')`, 10000, `第 ${i} 题`);
    const btnText = await cdp.eval("document.getElementById('nextBtn').textContent.trim()");
    const expectedBtn = i === expectTotal ? "提交答案" : "下一题";
    if (btnText !== expectedBtn) throw new Error(`第 ${i} 题按钮文字应为 ${expectedBtn}，实际 ${btnText}`);
    // 按测试题库的正确选项下标作答（信息技术基础(样例题目).json 第 3 题正确答案为选项[2]）
    const answerIdx = [0, 0, 2, 0, 0];
    await cdp.eval(`document.querySelectorAll('#options .option')[${answerIdx[i - 1]}].click()`);
    const checked = await cdp.eval("document.querySelectorAll('#options .option.checked').length");
    if (checked !== 1) throw new Error("选项未被选中");
    await cdp.eval("document.getElementById('nextBtn').click()");
    if (i < expectTotal) {
      await waitFor(cdp, `document.getElementById('indexText').textContent.startsWith('第 ${i + 1} / ')`, 10000, `切到第 ${i + 1} 题`);
      await sleep(60);
    }
  }
  log("逐题作答 + 最后一题按钮“提交答案”  ok");

  // 5) 结果覆盖层在视口正中显示分数与“测试结束”
  await waitFor(cdp, "document.getElementById('resultOverlay').classList.contains('show')", 10000, "结果覆盖层");
  await sleep(600); // 等入场动画结束再测居中
  console.log("SENT_SUBMIT " + await cdp.eval("(window.__sent || []).filter((s) => s.includes('\"submit\"')).join(' | ')"));
  const result = await cdp.eval(`(() => {
    const ov = document.getElementById('resultOverlay');
    const box = ov.querySelector('.result').getBoundingClientRect();
    const cx = box.left + box.width / 2, cy = box.top + box.height / 2;
    return {
      scoreLine: document.getElementById('scoreLine').textContent,
      scoreNum: document.getElementById('scoreNum').textContent,
      end: document.getElementById('endTitle').textContent,
      centeredX: Math.abs(cx - window.innerWidth / 2) < 2,
      centeredY: Math.abs(cy - window.innerHeight / 2) < 2,
      overlayDisplay: getComputedStyle(ov).display,
      quizHiddenBehind: ov.contains(document.elementFromPoint(window.innerWidth / 2, window.innerHeight / 2)),
    };
  })()`);
  if (!result.scoreLine.startsWith("分数：") || result.scoreNum !== "25") throw new Error("分数显示异常: " + JSON.stringify(result));
  if (result.end.trim() !== "测试结束") throw new Error("缺少“测试结束”: " + JSON.stringify(result));
  if (!result.centeredX || !result.centeredY || !result.quizHiddenBehind) throw new Error("结果没有居中: " + JSON.stringify(result));
  log("结果层居中显示： " + result.scoreLine + " / " + result.end + "  ok");
  log("ALL_BROWSER_CHECKS_PASSED");
  ws.close();
  process.exit(0);
})().catch((err) => {
  console.error("BROWSER_E2E_FAILED: " + (err && err.stack || err));
  process.exit(1);
});
