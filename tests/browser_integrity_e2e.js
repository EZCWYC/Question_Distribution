/*
 * 真实浏览器端到端：客户端完整性校验（先输入姓名，再上报姓名+哈希；篡改被拒并断开；关闭校验后放行）。
 * 用法：node browser_integrity_e2e.js <CDP端口> <篡改后的客户端HTML file://URL> <姓名> <关闭校验并开始考试的URL>
 * 前置：tests/test_browser_e2e.py 启动 Qt 服务端（默认开启完整性校验与“篡改单轮禁止再次连接”）、
 *       以远程调试启动 Edge。脚本分两段：
 *   1) 校验开启：打开篡改后的 HTML → 先连接并只发送 get_name 探测姓名（不含姓名/哈希）→ 服务端无记录返回 name_required →
 *      弹出姓名输入框（弹出期间不上报姓名与哈希）→ 接受姓名后才上报 hello（同时带姓名与 64 位哈希）→
 *      收到“检测到客户端篡改，拒绝连接”并被服务端断开 → 页面显示篡改提示层、按钮禁用、不再重连；
 *   1b) 该 IP 本轮已被封禁时重新打开页面（重新连接）→ 只发送 get_name 即收到封禁错误并被断开（不弹姓名输入框）→
 *      页面显示标题“此ip因篡改客户端被封禁”、副标题“请联系老师”、按钮禁用、不再重连；
 *   2) 服务端关闭“是否开启客户端完整性校验”并开始新一轮（清空姓名记录）后重新打开同一篡改页面 →
 *      弹出姓名输入框，输入后正常握手并可进入答题。
 */
"use strict";

const cdpPort = process.argv[2];
const tamperedUrl = process.argv[3];
const studentName = process.argv[4] || "篡改同学";
const disableCallback = process.argv[5];
const expectedHash = process.argv[6] || "";
const expectedWsUrl = process.argv[7] || "";
const TAMPER_MESSAGE = "检测到客户端篡改，拒绝连接";
const BANNED_MESSAGE = "此ip因篡改客户端被封禁";
const BANNED_DETAIL = "请联系老师";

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

// 在任何页面脚本之前注入：记录 WebSocket 创建/打开/发送/关闭的时间线（使用页面时钟 Date.now）
const RECORDER = `(() => {
  const OrigWS = window.WebSocket;
  window.__events = [];
  function rec(what, extra) {
    const e = { t: Date.now(), what: what };
    if (extra) { for (const k in extra) e[k] = extra[k]; }
    window.__events.push(e);
  }
  function WrappedWS(url, protocols) {
    rec("ws-created", { url: String(url) });
    const ws = protocols === undefined ? new OrigWS(url) : new OrigWS(url, protocols);
    const origSend = ws.send.bind(ws);
    ws.send = function (d) { rec("ws-send", { data: String(d) }); return origSend(d); };
    ws.addEventListener("open", function () { rec("ws-open"); });
    ws.addEventListener("close", function (ev) { rec("ws-close", { code: ev.code, reason: String(ev.reason || "") }); });
    return ws;
  }
  WrappedWS.prototype = OrigWS.prototype;
  ["CONNECTING", "OPEN", "CLOSING", "CLOSED"].forEach((k) => { WrappedWS[k] = OrigWS[k]; });
  window.WebSocket = WrappedWS;
})();`;

(async () => {
  const target = await getPageTarget();
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve);
    ws.addEventListener("error", () => reject(new Error("CDP 连接失败")));
  });
  const cdp = new CDP(ws);

  const dialogs = [];
  let dialogOpenedAt = 0;
  let dialogAcceptedAt = 0;
  cdp.on("Page.javascriptDialogOpening", async (p) => {
    dialogs.push({ type: p.type, message: p.message, defaultPrompt: p.defaultPrompt, promptText: null });
    if (p.type === "prompt") {
      // 故意停留 800ms 再输入姓名：验证“输入完姓名之前”没有创建连接、没有发送任何数据
      dialogOpenedAt = Date.now();
      await sleep(800);
      dialogs[dialogs.length - 1].promptText = studentName;
      dialogAcceptedAt = Date.now();
      const params = { accept: true, promptText: studentName };
      await cdp.send("Page.handleJavaScriptDialog", params);
    } else {
      await cdp.send("Page.handleJavaScriptDialog", { accept: true });
    }
  });

  await cdp.send("Page.enable");
  await cdp.send("Runtime.enable");
  await cdp.send("Page.addScriptToEvaluateOnNewDocument", { source: RECORDER });

  // ---------- 阶段 1：校验开启，篡改页面被拒并断开 ----------
  await cdp.send("Page.navigate", { url: tamperedUrl });
  await waitFor(cdp, "document.readyState === 'complete' && !!document.getElementById('startBtn')", 15000, "页面加载");
  await waitFor(cdp, "Array.isArray(window.__events) && window.__events.some(e => e.what === 'ws-close')", 15000, "篡改被拒并断开");
  await waitFor(cdp, "document.getElementById('examOverlay').classList.contains('show')", 5000, "篡改提示层显示");
  await sleep(2600); // 若客户端错误地自动重连，这里会出现新的 WebSocket 创建/发送记录

  const phase1 = await cdp.eval(`(() => {
    const ev = window.__events || [];
    const sends = ev.filter(e => e.what === 'ws-send');
    const hello = sends.find(e => e.data.includes('"hello"'));
    const probe = sends.find(e => e.data.includes('"get_name"'));
    const overlay = document.getElementById('examOverlay');
    return {
      events: ev,
      sends: sends.map(e => e.data),
      hello: hello ? hello.data : '',
      helloEvent: hello || null,
      probe: probe ? probe.data : '',
      probeEvent: probe || null,
      overlayShown: overlay.classList.contains('show'),
      overlayDisplay: getComputedStyle(overlay).display,
      examTitle: document.getElementById('examTitle').textContent,
      examDetail: document.getElementById('examDetail').textContent,
      examRetestHintText: document.getElementById('examRetestHint').textContent,
      examRetestHintDisplay: getComputedStyle(document.getElementById('examRetestHint')).display,
      examReconnectDisplay: getComputedStyle(document.getElementById('examReconnectBtn')).display,
      examReconnectText: document.getElementById('examReconnectBtn').textContent,
      examAckDisplay: getComputedStyle(document.getElementById('examAckBtn')).display,
      overlayText: overlay.textContent,
      connText: document.getElementById('connText').textContent,
      connClass: document.getElementById('connStatus').className,
      startDisabled: document.getElementById('startBtn').disabled,
      nextDisabled: document.getElementById('nextBtn').disabled,
      wsCreated: ev.filter(e => e.what === 'ws-created').length,
      wsSend: ev.filter(e => e.what === 'ws-send').length,
      wsClose: ev.filter(e => e.what === 'ws-close').length,
    };
  })()`);

  if (dialogs.length !== 1 || dialogs[0].type !== "prompt" || dialogs[0].message !== "你的名字是？") {
    throw new Error("打开页面应先弹出一次姓名输入框: " + JSON.stringify(dialogs));
  }
  if (dialogs[0].promptText !== studentName) throw new Error("姓名输入框未记录自动输入: " + JSON.stringify(dialogs));
  const firstWs = phase1.events.find((e) => e.what === "ws-created");
  if (!firstWs) throw new Error("打开页面应先连接服务端探测姓名: " + JSON.stringify(phase1.events));
  if (!phase1.probeEvent) throw new Error("打开页面应先发送 get_name 探测: " + JSON.stringify(phase1.events));
  // 探测只含 {type:"get_name"}，不含姓名与哈希；输入姓名之前不上报姓名/哈希
  if (phase1.probeEvent.data !== JSON.stringify({ type: "get_name" })) {
    throw new Error("姓名探测消息不应包含姓名或哈希: " + phase1.probeEvent.data);
  }
  if (phase1.probeEvent.t >= dialogOpenedAt) throw new Error("时间线异常：get_name 应答后才应弹出输入框");
  if (!phase1.helloEvent) throw new Error("输入姓名后应上报 hello: " + JSON.stringify(phase1.events));
  if (phase1.helloEvent.t < dialogAcceptedAt) {
    throw new Error("在姓名输入完成之前就上报了 hello: hello=" + phase1.helloEvent.t + " accepted=" + dialogAcceptedAt);
  }
  if (phase1.events.some((e) => e.what === "ws-send" && e.t < dialogAcceptedAt && e.data.includes('"hello"'))) {
    throw new Error("输入完成前不应发送 hello: " + JSON.stringify(phase1.events));
  }
  log("先发送 get_name 探测（不含姓名/哈希），弹出输入框期间不上报姓名与哈希  ok");

  const helloObj = JSON.parse(phase1.hello || "{}");
  if (phase1.hello === "" || helloObj.type !== "hello") throw new Error("未上报 hello: " + phase1.hello);
  if (helloObj.name !== studentName) throw new Error("hello 应先上报考生输入的姓名: " + phase1.hello);
  if (!/^[0-9a-f]{64}$/.test(helloObj.client_hash || "")) throw new Error("hello 应同时上报 64 位十六进制哈希: " + phase1.hello);
  if (expectedWsUrl && helloObj.ws_url !== expectedWsUrl) throw new Error("hello 应上报客户端 HTML 的 IP/端口字段 ws_url: " + phase1.hello);
  log("输入姓名后才上报 hello（含姓名 + 客户端哈希 + IP/端口字段 ws_url）  ok");

  if (phase1.wsCreated !== 1 || phase1.wsSend !== 2 || phase1.wsClose !== 1) {
    throw new Error("被拒断开后不应自动重连: " + JSON.stringify(phase1.events));
  }
  const closeEv = phase1.events.find((e) => e.what === "ws-close");
  if (closeEv.code !== 1008) throw new Error("服务端应以 1008 断开: " + JSON.stringify(closeEv));
  log("服务端判定篡改并断开连接（1008），客户端不再重连  ok");

  if (!phase1.overlayShown || phase1.overlayDisplay === "none") throw new Error("被拒后没有显示篡改提示层: " + JSON.stringify(phase1));
  if (phase1.examTitle !== TAMPER_MESSAGE) throw new Error("提示层标题应为篡改提示: " + phase1.examTitle);
  if (!phase1.examDetail.includes("不一致")) throw new Error("提示层应说明客户端与服务端校验不一致: " + phase1.examDetail);
  if (phase1.connText !== TAMPER_MESSAGE) throw new Error("连接状态应显示篡改提示: " + phase1.connText);
  if (/online/.test(phase1.connClass)) throw new Error("被拒后连接状态不应为 online: " + phase1.connClass);
  if (!phase1.startDisabled || !phase1.nextDisabled) throw new Error("被拒后作答按钮应全部禁用: " + JSON.stringify(phase1));
  if (!phase1.overlayText.includes("请重新向老师获取原始的客户端程序") || !phase1.overlayText.includes("重新连接")) {
    throw new Error("提示层缺少重新获取原始客户端程序/重新连接的说明");
  }
  if (phase1.examRetestHintText !== "" || phase1.examRetestHintDisplay !== "none") {
    throw new Error("篡改提示层不应显示剩余测试次数/重新测试提示: " + JSON.stringify(phase1));
  }
  if (phase1.examReconnectDisplay === "none" || phase1.examReconnectText !== "重新连接") {
    throw new Error("篡改提示层应显示“重新连接”按钮: " + JSON.stringify(phase1));
  }
  if (phase1.examAckDisplay !== "none") {
    throw new Error("篡改提示层应只保留“重新连接”按钮，不应显示旧的返回按钮: " + JSON.stringify(phase1));
  }
  log("客户端弹出篡改提示、禁用作答入口，提供“重新连接”按钮  ok");

  // 点击“重新连接”手动重试：仍篡改时重新被拒（本轮开启篡改禁连后会升级为“此ip因篡改客户端被封禁”+“尝试重连”）
  const eventsBeforeRetry = phase1.wsCreated;
  await cdp.eval("document.getElementById('examReconnectBtn').click()");
  await sleep(1200);
  const retryState = await cdp.eval(`(() => ({
    wsCreated: (window.__events || []).filter(e => e.what === 'ws-created').length,
    overlayShown: document.getElementById('examOverlay').classList.contains('show'),
    title: document.getElementById('examTitle').textContent,
    reconnectDisplay: getComputedStyle(document.getElementById('examReconnectBtn')).display,
    reconnectText: document.getElementById('examReconnectBtn').textContent,
  }))()`);
  if (retryState.wsCreated <= eventsBeforeRetry) {
    throw new Error("点击“重新连接”后没有发起新的连接尝试: " + JSON.stringify(retryState));
  }
  if (!retryState.overlayShown || retryState.title !== BANNED_MESSAGE) {
    throw new Error("重新连接仍被拒时应再次显示封禁提示（篡改单轮禁连）: " + JSON.stringify(retryState));
  }
  if (retryState.reconnectDisplay === "none" || retryState.reconnectText !== "尝试重连") {
    throw new Error("重新连接仍被拒后应继续提供“尝试重连”按钮: " + JSON.stringify(retryState));
  }
  log("篡改提示的“重新连接”按钮：手动重试后仍被拒，正确显示封禁提示与“尝试重连” ok");

  // ---------- 阶段 1b：该 IP 本轮已被封禁，重新连接直接显示封禁提示 ----------
  await cdp.send("Page.navigate", { url: tamperedUrl });
  await waitFor(cdp, "document.readyState === 'complete' && !!document.getElementById('startBtn')", 15000, "封禁重连页面加载");
  await waitFor(cdp, "Array.isArray(window.__events) && window.__events.some(e => e.what === 'ws-close')", 15000, "封禁重连被拒并断开");
  await waitFor(cdp, "document.getElementById('examOverlay').classList.contains('show')", 5000, "封禁提示层显示");
  await sleep(2600); // 若客户端错误地自动重连，这里会出现新的 WebSocket 创建/发送记录
  const phase1b = await cdp.eval(`(() => {
    const ev = window.__events || [];
    const sends = ev.filter(e => e.what === 'ws-send');
    const hello = sends.find(e => e.data.includes('"hello"'));
    const overlay = document.getElementById('examOverlay');
    return {
      events: ev,
      sends: sends.map(e => e.data),
      hello: hello ? hello.data : '',
      overlayShown: overlay.classList.contains('show'),
      overlayDisplay: getComputedStyle(overlay).display,
      examTitle: document.getElementById('examTitle').textContent,
      examDetail: document.getElementById('examDetail').textContent,
      examRetestHintText: document.getElementById('examRetestHint').textContent,
      examRetestHintDisplay: getComputedStyle(document.getElementById('examRetestHint')).display,
      connText: document.getElementById('connText').textContent,
      connClass: document.getElementById('connStatus').className,
      startDisabled: document.getElementById('startBtn').disabled,
      nextDisabled: document.getElementById('nextBtn').disabled,
      wsCreated: ev.filter(e => e.what === 'ws-created').length,
      wsSend: ev.filter(e => e.what === 'ws-send').length,
      wsClose: ev.filter(e => e.what === 'ws-close').length,
    };
  })()`);
  // 被封禁的 IP：get_name 直接收到封禁错误，不再弹姓名输入框（仍只有阶段 1 的那 1 次 prompt）
  if (dialogs.length !== 1) {
    throw new Error("封禁重连不应再弹出姓名输入框: " + JSON.stringify(dialogs));
  }
  if (phase1b.hello !== "") throw new Error("封禁重连不应上报 hello（姓名/哈希）: " + JSON.stringify(phase1b.events));
  if (phase1b.wsCreated !== 1 || phase1b.wsSend !== 1 || phase1b.wsClose !== 1) {
    throw new Error("封禁重连被拒断开后不应自动重连: " + JSON.stringify(phase1b.events));
  }
  if (phase1b.sends[0] !== JSON.stringify({ type: "get_name" })) {
    throw new Error("封禁重连应只发送 get_name 探测: " + JSON.stringify(phase1b.sends));
  }
  const closeEv2 = phase1b.events.find((e) => e.what === "ws-close");
  if (closeEv2.code !== 1008) throw new Error("封禁重连应以 1008 断开: " + JSON.stringify(closeEv2));
  if (!phase1b.overlayShown || phase1b.overlayDisplay === "none") throw new Error("封禁重连后没有显示提示层: " + JSON.stringify(phase1b));
  if (phase1b.examTitle !== BANNED_MESSAGE) throw new Error("封禁提示标题应为“此ip因篡改客户端被封禁”: " + phase1b.examTitle);
  if (phase1b.examDetail !== BANNED_DETAIL) throw new Error("封禁提示副标题应为“请联系老师”: " + phase1b.examDetail);
  if (phase1b.connText !== BANNED_MESSAGE) throw new Error("连接状态应显示封禁提示: " + phase1b.connText);
  if (/online/.test(phase1b.connClass)) throw new Error("封禁后连接状态不应为 online: " + phase1b.connClass);
  if (!phase1b.startDisabled || !phase1b.nextDisabled) throw new Error("封禁后作答按钮应全部禁用: " + JSON.stringify(phase1b));
  if (phase1b.examRetestHintText !== "" || phase1b.examRetestHintDisplay !== "none") {
    throw new Error("封禁提示层不应显示剩余测试次数/重新测试提示: " + JSON.stringify(phase1b));
  }
  log("封禁重连：显示“此ip因篡改客户端被封禁 / 请联系老师”，按钮禁用且不再重连  ok");

  // ---------- 阶段 2：老师关闭“是否开启客户端完整性校验”并开始考试后，同一篡改页面可正常握手作答 ----------
  const res = await fetch(disableCallback, { method: "POST" });
  if (!res.ok) throw new Error("通知服务端关闭校验失败: " + res.status);
  await cdp.send("Page.navigate", { url: tamperedUrl });
  await waitFor(cdp, "document.readyState === 'complete' && !!document.getElementById('startBtn')", 15000, "关闭校验后页面加载");
  // 注意：此时服务端已关闭校验，第 2 次加载若仍被拒绝并断开，页面会直接显示“检测到…拒绝连接”/离线提示，而造成死循环等待 online；
  // 因此这里改为等待“结果确定为已连接或离线”后再判断，失败时能给出明确报错而不是超时。
  await waitFor(cdp, "document.getElementById('connStatus').classList.contains('online') || window.__events.some(e => e.what === 'ws-close')", 15000, "关闭校验后连接服务端");
  await sleep(400);
  const phase2 = await cdp.eval(`(() => {
    const ev = window.__events || [];
    const sends = ev.filter(e => e.what === 'ws-send');
    const hello = sends.find(e => e.data.includes('"hello"'));
    const probe = sends.find(e => e.data.includes('"get_name"'));
    return {
      probe: probe ? probe.data : '',
      hello: hello ? hello.data : '',
      sends: sends.map(e => e.data),
      events: ev,
      overlayShown: document.getElementById('examOverlay').classList.contains('show'),
      connText: document.getElementById('connText').textContent,
      startDisabled: document.getElementById('startBtn').disabled,
      wsClose: ev.filter(e => e.what === 'ws-close').length,
    };
  })()`);
  if (phase2.overlayShown) throw new Error("关闭完整性校验后不应再弹出篡改提示层: " + JSON.stringify(phase2));
  if (phase2.wsClose > 0) {
    throw new Error("关闭校验后被断开（服务端仍按旧校验逻辑拒绝？hello=" + phase2.hello + " events=" + JSON.stringify(phase2.events) + "）");
  }
  if (phase2.connText !== "已连接服务端") throw new Error("关闭校验后应正常握手: " + phase2.connText + " events=" + JSON.stringify(phase2.events));
  if (phase2.startDisabled) throw new Error("关闭校验并握手后“开始答题”应可用");
  if (phase2.probe !== JSON.stringify({ type: "get_name" })) {
    throw new Error("开始新一轮清空姓名后重新打开应先 get_name 探测: " + JSON.stringify(phase2.sends));
  }
  const hello2 = JSON.parse(phase2.hello || "{}");
  // 篡改页面的哈希与服务端期望值不一致，但校验关闭时依然被放行
  // 篡改文件的哈希与服务端期望的原始模板哈希不同（所以阶段 1 被拒）；同一文件两次加载哈希一致
  if (expectedHash && helloObj.client_hash === expectedHash) throw new Error("篡改文件的哈希不应等于服务端期望哈希");
  if (hello2.client_hash !== helloObj.client_hash) throw new Error("两次加载同一篡改文件哈希应一致: " + helloObj.client_hash + " vs " + hello2.client_hash);
  if (expectedWsUrl && hello2.ws_url !== expectedWsUrl) throw new Error("重新打开后 hello 的 ws_url 应保持同一 IP/端口字段: " + phase2.hello);
  log("关闭校验：同一篡改页面正常握手，未被拒绝  ok");

  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "关闭校验后可进入答题");
  await waitFor(cdp, "document.getElementById('indexText').textContent.startsWith('第 1 / ')", 10000, "显示第 1 题");
  const totalPrompts = dialogs.filter((d) => d.type === "prompt").length;
  if (totalPrompts !== 2) throw new Error("无姓名记录时各询问一次姓名（共 2 次：阶段 1 与阶段 2；封禁重连与开始答题不再重复）: " + JSON.stringify(dialogs));
  if (dialogs.some((d) => d.type === "alert")) throw new Error("不应弹出连接成功提示: " + JSON.stringify(dialogs));
  const quiz = await cdp.eval(`(() => ({
    options: document.querySelectorAll('#options .option').length,
    title: document.getElementById('examTitle').textContent,
  }))()`);
  if (quiz.options < 2) throw new Error("进入答题后没有显示选项: " + JSON.stringify(quiz));
  log("关闭校验：可点击开始答题并拿到第 1 题  ok");
  log("ALL_INTEGRITY_BROWSER_CHECKS_PASSED");
  ws.close();
  process.exit(0);
})().catch((err) => {
  console.error("INTEGRITY_BROWSER_E2E_FAILED: " + ((err && err.stack) || err));
  process.exit(1);
});
