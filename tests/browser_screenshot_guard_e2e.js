/*
 * 真实浏览器端到端：客户端防截屏（服务端开关控制）
 * 用法：node browser_screenshot_guard_e2e.js <CDP端口> <客户端HTML file://URL> <姓名> <开始考试回调> <开启防截屏回调> <关闭防截屏回调>
 */
"use strict";

const cdpPort = process.argv[2];
const targetUrl = process.argv[3];
const studentName = process.argv[4] || "张三";
const startCb = process.argv[5];
const enableCb = process.argv[6];
const disableCb = process.argv[7];

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const log = (...a) => console.log(...a);

async function getPageTarget() {
  for (let i = 0; i < 80; i++) {
    try {
      const res = await fetch(`http://127.0.0.1:${cdpPort}/json/list`);
      const list = await res.json();
      const page = list.find((t) => t.type === "page");
      if (page) return page;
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

async function waitFor(cdp, expr, timeoutMs, label) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await cdp.eval(expr)) return true;
    await sleep(80);
  }
  throw new Error("等待超时：" + label);
}

async function notify(url) {
  const res = await fetch(url, { method: "POST" });
  if (!res.ok) throw new Error("回调失败 " + url + ": " + res.status);
}

const SHIELD_SHOW = "document.getElementById('screenShield').classList.contains('show')";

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

  // 默认关闭：不启用防截屏
  const initial = await cdp.eval(`(() => ({
    bodyGuard: document.body.classList.contains('anti-screenshot'),
    shieldShown: document.getElementById('screenShield').classList.contains('show'),
  }))()`);
  if (initial.bodyGuard || initial.shieldShown) throw new Error("默认未开启防截屏时不应启用保护: " + JSON.stringify(initial));

  await notify(startCb);
  await sleep(250);
  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "进入答题");
  await waitFor(cdp, "document.getElementById('indexText').textContent.startsWith('第 1 / ')", 10000, "第 1 题");

  // 老师开启防截屏：实时推送到客户端
  await notify(enableCb);
  await waitFor(cdp, "document.body.classList.contains('anti-screenshot')", 10000, "开启防截屏后客户端生效");
  const enabled = await cdp.eval(`(() => ({
    bodyGuard: document.body.classList.contains('anti-screenshot'),
    shieldShown: document.getElementById('screenShield').classList.contains('show'),
    userSelect: getComputedStyle(document.getElementById('questionText')).userSelect,
  }))()`);
  if (!enabled.bodyGuard) throw new Error("开启后客户端应进入防截屏状态: " + JSON.stringify(enabled));
  if (enabled.shieldShown) throw new Error("窗口聚焦时不应显示遮罩");
  if (enabled.userSelect !== "none") throw new Error("防截屏应禁用文本选中: " + JSON.stringify(enabled));
  log("开启防截屏：服务端开关实时推送生效，聚焦时不遮挡、文本不可选中 ok");

  // PrintScreen：拦截默认行为 + 显示遮罩 + 清空剪贴板 + 上报服务端
  const printRes = await cdp.eval(`(() => {
    const ev = new KeyboardEvent('keydown', { key: 'PrintScreen', code: 'PrintScreen', keyCode: 44, bubbles: true, cancelable: true });
    const dispatched = window.dispatchEvent(ev);
    return { prevented: ev.defaultPrevented, dispatched, shieldShown: document.getElementById('screenShield').classList.contains('show') };
  })()`);
  if (!printRes.prevented || printRes.dispatched !== false) throw new Error("PrintScreen 应被拦截: " + JSON.stringify(printRes));
  if (!printRes.shieldShown) throw new Error("PrintScreen 触发后应立即显示防截屏遮罩: " + JSON.stringify(printRes));
  await sleep(1500);
  const afterPrint = await cdp.eval(SHIELD_SHOW);
  if (afterPrint) throw new Error("PrintScreen 触发后的遮罩应在短时间后自动恢复");
  log("PrintScreen：被拦截、显示遮罩并短时恢复 ok");

  // Ctrl+Shift+S / Win+Shift+S 也被拦截
  const comboRes = await cdp.eval(`(() => {
    const ev1 = new KeyboardEvent('keydown', { key: 's', code: 'KeyS', ctrlKey: true, shiftKey: true, bubbles: true, cancelable: true });
    const r1 = window.dispatchEvent(ev1);
    const s1 = document.getElementById('screenShield').classList.contains('show');
    const ev2 = new KeyboardEvent('keydown', { key: 's', code: 'KeyS', metaKey: true, shiftKey: true, bubbles: true, cancelable: true });
    const r2 = window.dispatchEvent(ev2);
    return { prevented1: ev1.defaultPrevented, dispatched1: r1, shield1: s1, prevented2: ev2.defaultPrevented, dispatched2: r2,
             shield2: document.getElementById('screenShield').classList.contains('show') };
  })()`);
  if (!comboRes.prevented1 || comboRes.dispatched1 !== false || !comboRes.shield1) {
    throw new Error("Ctrl+Shift+S 应被拦截并显示遮罩: " + JSON.stringify(comboRes));
  }
  if (!comboRes.prevented2 || comboRes.dispatched2 !== false || !comboRes.shield2) {
    throw new Error("Win+Shift+S 应被拦截并显示遮罩: " + JSON.stringify(comboRes));
  }
  log("Ctrl+Shift+S / Win+Shift+S：被拦截并显示遮罩 ok");
  await sleep(1500);   // 等该次遮罩自动恢复

  // 窗口失焦：立即遮住全部内容；保持较长时间仍遮挡；聚焦后恢复
  await cdp.eval("window.dispatchEvent(new Event('blur'))");
  await waitFor(cdp, SHIELD_SHOW, 3000, "窗口失焦显示遮罩");
  await sleep(1500);
  const stillBlur = await cdp.eval(SHIELD_SHOW);
  if (!stillBlur) throw new Error("窗口失焦期间遮罩应持续显示");
  await cdp.eval("window.dispatchEvent(new Event('focus'))");
  await waitFor(cdp, "!" + SHIELD_SHOW, 3000, "窗口聚焦恢复显示");
  log("窗口失焦：全屏遮罩隐藏考试内容、持续遮挡；聚焦后恢复 ok");

  // 复制/剪切被禁止并计数
  const copyRes = await cdp.eval(`(() => {
    const ev = new Event('copy', { bubbles: true, cancelable: true });
    document.body.dispatchEvent(ev);
    const cut = new Event('cut', { bubbles: true, cancelable: true });
    document.body.dispatchEvent(cut);
    return { copyPrevented: ev.defaultPrevented, cutPrevented: cut.defaultPrevented };
  })()`);
  if (!copyRes.copyPrevented || !copyRes.cutPrevented) throw new Error("防截屏开启时应禁止复制/剪切: " + JSON.stringify(copyRes));
  log("复制/剪切：被阻止 ok");
  await sleep(400);

  // 老师关闭防截屏：实时生效，PrintScreen 不再被拦截、遮罩消失
  await notify(disableCb);
  await waitFor(cdp, "!document.body.classList.contains('anti-screenshot')", 10000, "关闭防截屏后解除限制");
  await sleep(200);
  const off = await cdp.eval(`(() => {
    const ev = new KeyboardEvent('keydown', { key: 'PrintScreen', code: 'PrintScreen', keyCode: 44, bubbles: true, cancelable: true });
    const dispatched = window.dispatchEvent(ev);
    return { prevented: ev.defaultPrevented, dispatched, shieldShown: document.getElementById('screenShield').classList.contains('show'),
             bodyGuard: document.body.classList.contains('anti-screenshot') };
  })()`);
  if (off.prevented || off.dispatched !== true) throw new Error("关闭防截屏后不应再拦截 PrintScreen: " + JSON.stringify(off));
  if (off.shieldShown || off.bodyGuard) throw new Error("关闭防截屏后遮罩/保护状态应清除: " + JSON.stringify(off));
  log("关闭防截屏：实时解除，PrintScreen 不再拦截、遮罩清除 ok");

  log("ALL_SCREENSHOT_GUARD_BROWSER_CHECKS_PASSED");
  ws.close();
  process.exit(0);
})().catch((err) => {
  console.error("SCREENSHOT_GUARD_E2E_FAILED: " + ((err && err.stack) || err));
  process.exit(1);
});
