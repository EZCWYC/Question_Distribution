/*
 * 真实浏览器端到端：老师右键客户端操作（发送消息 / 立即交卷 / 断开连接 / 临时封禁 / 封禁 / 解除封禁）。
 * 用法：node browser_teacher_actions_e2e.js <CDP端口> <客户端HTML file://URL> <姓名> <总题数> <开始回调> <消息回调> <交卷回调> <新一轮回调> <断开回调> <重连后操作回调> <临时封禁回调> <解除临时封禁回调> <再次临时封禁回调> <再次新一轮回调> <永久封禁回调> <解除封禁回调>
 */
"use strict";

const cdpPort = process.argv[2];
const targetUrl = process.argv[3];
const studentName = process.argv[4] || "张三";
const expectTotal = Number(process.argv[5] || 5);
const cb = {
  start: process.argv[6],
  message: process.argv[7],
  forceSubmit: process.argv[8],
  newRound: process.argv[9],
  disconnect: process.argv[10],
  afterReconnect: process.argv[11],
  tempBan: process.argv[12],
  unbanTemp: process.argv[13],
  tempBan2: process.argv[14],
  newRound2: process.argv[15],
  permBan: process.argv[16],
  unbanPerm: process.argv[17],
};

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

async function reloadAndConnect(cdp, label) {
  await cdp.send("Page.navigate", { url: targetUrl });
  await sleep(250);
  await waitFor(cdp, "document.readyState === 'complete' && !!document.getElementById('startBtn')", 15000, label + "：页面加载");
  await waitFor(cdp, "document.getElementById('connStatus').classList.contains('online')", 15000, label + "：连接服务端");
  await sleep(200);
}

const NOTICE_SHOW = "document.getElementById('serverNoticeOverlay').classList.contains('show')";
const NOTICE_TITLE = "document.getElementById('serverNoticeTitle').textContent";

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
  await sleep(300);
  log("握手 ok");

  await notify(cb.start);
  await sleep(250);
  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "第一题显示");
  await waitFor(cdp, "document.getElementById('indexText').textContent.startsWith('第 1 / ')", 10000, "第 1 题");
  await cdp.eval("document.querySelectorAll('#options .option')[0].click()");
  await cdp.eval("document.getElementById('nextBtn').click()");
  await waitFor(cdp, "document.getElementById('indexText').textContent.startsWith('第 2 / ')", 10000, "第 2 题");
  log("答题中：第 1 题已答并进入第 2 题 ok");

  // 1) 发送消息：客户端用 alert 显示“来自服务端的消息:...”
  const alertsBefore = dialogs.filter((d) => d.type === "alert").length;
  await notify(cb.message);
  const deadline = Date.now() + 5000;
  while (dialogs.filter((d) => d.type === "alert").length <= alertsBefore) {
    if (Date.now() > deadline) throw new Error("没有收到服务端消息弹窗: " + JSON.stringify(dialogs));
    await sleep(80);
  }
  const lastAlert = dialogs.filter((d) => d.type === "alert").pop();
  if (lastAlert.message !== "来自服务端的消息:请认真作答") {
    throw new Error("服务端消息显示文案异常: " + JSON.stringify(lastAlert));
  }
  log("发送消息：客户端显示“来自服务端的消息:请认真作答” ok");

  // 2) 立即交卷：服务端指令→客户端立刻提交→结算并显示提示层，开始按钮禁用
  await notify(cb.forceSubmit);
  await waitFor(cdp, NOTICE_SHOW + " && " + NOTICE_TITLE + " === '老师已要求立即交卷'", 15000, "立即交卷提示层");
  await sleep(150);
  const forced = await cdp.eval(`(() => ({
    title: document.getElementById('serverNoticeTitle').textContent,
    detail: document.getElementById('serverNoticeDetail').textContent,
    reconnectDisplay: getComputedStyle(document.getElementById('serverReconnectBtn')).display,
    closeDisplay: getComputedStyle(document.getElementById('serverNoticeCloseBtn')).display,
    resultShown: document.getElementById('resultOverlay').classList.contains('show'),
  }))()`);
  if (forced.title !== "老师已要求立即交卷") throw new Error("立即交卷提示标题异常: " + JSON.stringify(forced));
  if (!forced.detail.startsWith("原因：请立即交卷测试\n") || !forced.detail.includes("本次成绩 5 分") ||
      !forced.detail.includes("请联系老师了解后续安排")) {
    throw new Error("立即交卷提示内容异常: " + JSON.stringify(forced));
  }
  if (forced.detail.includes("清空") || forced.detail.includes("剩余测试次数")) {
    throw new Error("立即交卷提示不应出现“剩余测试次数已清空”之类文案: " + JSON.stringify(forced));
  }
  if (forced.resultShown) throw new Error("立即交卷应显示与断开连接类似的提示层而不是普通结果页: " + JSON.stringify(forced));
  if (forced.reconnectDisplay !== "none") throw new Error("立即交卷不应显示重新连接按钮");
  if (forced.closeDisplay === "none") throw new Error("立即交卷提示层应有关闭/知道了按钮");
  await cdp.eval("document.getElementById('serverNoticeCloseBtn').click()");
  await waitFor(cdp, "!document.getElementById('serverNoticeOverlay').classList.contains('show')", 5000, "关闭立即交卷提示层");
  await waitFor(cdp, "document.getElementById('welcome').style.display !== 'none' && document.getElementById('startBtn').disabled === true", 5000, "回到欢迎页且开始按钮禁用");
  const afterForce = await cdp.eval(`(() => ({
    lastScore: document.getElementById('lastScoreText').textContent,
    startDisabled: document.getElementById('startBtn').disabled,
  }))()`);
  if (!afterForce.lastScore.includes("5")) throw new Error("立即交卷后主界面应显示上一轮得分 5: " + JSON.stringify(afterForce));
  log("立即交卷：自动结算 5 分、提示层显示原因与成绩、开始按钮禁用 ok");

  // 3) 开始新一轮（清除立即交卷后的次数限制），刷新页面后重新进入答题
  await notify(cb.newRound);
  await sleep(300);
  await reloadAndConnect(cdp, "新一轮");
  let ready = await cdp.eval("document.getElementById('startBtn').disabled");
  if (ready) throw new Error("新一轮开始后开始按钮应可用");
  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "新一轮第 1 题显示");
  await waitFor(cdp, "document.getElementById('indexText').textContent.startsWith('第 1 / ')", 10000, "新一轮第 1 题");
  await cdp.eval("document.querySelectorAll('#options .option')[0].click()");
  await cdp.eval("document.getElementById('nextBtn').click()");
  await waitFor(cdp, "document.getElementById('indexText').textContent.startsWith('第 2 / ')", 10000, "新一轮第 2 题");
  log("新一轮开始：开始按钮可用，已答第 1 题进入第 2 题 ok");

  // 4) 断开连接：提示层 + 重新连接按钮；当前测试结束（本次已计入），重连不额外扣次数并返回主界面
  await notify(cb.disconnect);
  await waitFor(cdp, NOTICE_SHOW + " && " + NOTICE_TITLE + " === '老师已断开连接'", 10000, "断开连接提示层");
  const disc = await cdp.eval(`(() => ({
    detail: document.getElementById('serverNoticeDetail').textContent,
    reconnectDisplay: getComputedStyle(document.getElementById('serverReconnectBtn')).display,
    reconnectText: document.getElementById('serverReconnectBtn').textContent,
    closeDisplay: getComputedStyle(document.getElementById('serverNoticeCloseBtn')).display,
    connText: document.getElementById('connText').textContent,
  }))()`);
  if (disc.detail !== "原因：去走廊考试\n你可以点击“重新连接”重新开始测试，或联系老师。") {
    throw new Error("断开连接提示副标题异常: " + JSON.stringify(disc));
  }
  if (disc.reconnectDisplay === "none") throw new Error("断开连接提示层应显示重新连接按钮");
  if (disc.reconnectText !== "重新连接") throw new Error("断开连接按钮文字应为“重新连接”: " + disc.reconnectText);
  if (disc.closeDisplay !== "none") throw new Error("断开连接提示层不应显示知道了按钮: " + JSON.stringify(disc));
  if (disc.connText !== "老师已断开连接") throw new Error("断开连接右上角状态异常: " + disc.connText);
  await sleep(300);
  await cdp.eval("document.getElementById('serverReconnectBtn').click()");
  await waitFor(cdp, "!document.getElementById('serverNoticeOverlay').classList.contains('show')", 5000, "重新连接隐藏提示层");
  await waitFor(cdp, "document.getElementById('connStatus').classList.contains('online')", 15000, "重新连接成功");
  await waitFor(cdp, "document.getElementById('welcome').style.display !== 'none' && !document.getElementById('quiz').classList.contains('show')", 10000, "断开重连后回到主界面（不继续答题）");
  await waitFor(cdp, "document.getElementById('startBtn').disabled === false", 10000, "断开重连后开始按钮可用");
  await waitFor(cdp, "document.getElementById('nameText').textContent === '张三'", 5000, "断开重连后立即显示姓名");
  const restarted = await cdp.eval(`(() => ({
    welcomeShown: document.getElementById('welcome').style.display !== 'none',
    quizShown: document.getElementById('quiz').classList.contains('show'),
    nameText: document.getElementById('nameText').textContent,
    attempts: document.getElementById('attemptsText').textContent,
    startDisabled: document.getElementById('startBtn').disabled,
    indexText: document.getElementById('indexText').textContent,
    welcomeNotice: document.getElementById('welcomeNotice').textContent,
  }))()`);
  if (!restarted.welcomeShown || restarted.quizShown) throw new Error("断开重连后应返回主界面而不是继续答题: " + JSON.stringify(restarted));
  if (restarted.nameText !== "张三") throw new Error("断开重连后主界面应立刻显示姓名: " + JSON.stringify(restarted));
  if (restarted.startDisabled) throw new Error("断开重连后开始按钮应可用: " + JSON.stringify(restarted));
  if (!restarted.attempts.includes("剩余可测试次数：4 次")) throw new Error("断开重连不应额外扣次数（本次已在开始时计入，仍剩 4 次）: " + JSON.stringify(restarted));
  if (!restarted.welcomeNotice.includes("已重新连接")) throw new Error("断开重连后主界面应提示已重新连接: " + JSON.stringify(restarted));
  log("断开连接：显示“老师已断开连接 / 原因 + 点击重新连接重新开始”，正在进行的测试结束（本次已计入），点击重连不再额外扣次并回到主界面（显示姓名、剩余 4 次、不继续答题） ok");

  // 4b) 重连后老师再发送消息：应发给当前在线的新会话，不能提示“客户端离线”
  const alertsBeforeReconnectMsg = dialogs.filter((d) => d.type === "alert").length;
  await notify(cb.afterReconnect);
  const msgDeadline = Date.now() + 8000;
  while (dialogs.filter((d) => d.type === "alert").length <= alertsBeforeReconnectMsg) {
    if (Date.now() > msgDeadline) throw new Error("重连后老师发送消息，客户端没有收到弹窗: " + JSON.stringify(dialogs));
    await sleep(80);
  }
  const reconnectAlert = dialogs.filter((d) => d.type === "alert").pop();
  if (reconnectAlert.message !== "来自服务端的消息:重连成功") {
    throw new Error("重连后服务端消息文案异常: " + JSON.stringify(reconnectAlert));
  }
  log("重连后发送消息：在线的新会话收到“来自服务端的消息:重连成功” ok");

  // 先点击开始答题进入答题，再验证封禁后解除封禁重连会直接回到主界面
  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "临时封禁前进入答题");
  await waitFor(cdp, "document.getElementById('indexText').textContent.startsWith('第 1 / ')", 10000, "临时封禁前第 1 题");
  log("临时封禁前先进入答题 ok");

  // 5) 临时封禁该ip：标题自然、显示“尝试重连”按钮（无知道了按钮）
  await notify(cb.tempBan);
  await waitFor(cdp, NOTICE_SHOW + " && " + NOTICE_TITLE + " === '你已被暂时限制连接'", 10000, "临时封禁提示层");
  const tempBan = await cdp.eval(`(() => ({
    detail: document.getElementById('serverNoticeDetail').textContent,
    reconnectDisplay: getComputedStyle(document.getElementById('serverReconnectBtn')).display,
    reconnectText: document.getElementById('serverReconnectBtn').textContent,
    closeDisplay: getComputedStyle(document.getElementById('serverNoticeCloseBtn')).display,
  }))()`);
  if (!tempBan.detail.startsWith("原因：临时封禁测试\n") || !tempBan.detail.includes("本轮考试结束前无法进入答题") ||
      !tempBan.detail.includes("尝试重连")) {
    throw new Error("临时封禁提示内容异常: " + JSON.stringify(tempBan));
  }
  if (tempBan.reconnectDisplay === "none" || tempBan.reconnectText !== "尝试重连") {
    throw new Error("临时封禁提示层应显示“尝试重连”按钮: " + JSON.stringify(tempBan));
  }
  if (tempBan.closeDisplay !== "none") {
    throw new Error("临时封禁提示层不应显示知道了按钮: " + JSON.stringify(tempBan));
  }
  // 封禁期间点击“尝试重连”：仍被拒绝并保持限制提示
  await cdp.eval("document.getElementById('serverReconnectBtn').click()");
  await waitFor(cdp, NOTICE_SHOW + " && " + NOTICE_TITLE + " === '你已被暂时限制连接'", 10000, "临时封禁期间尝试重连被拒绝");
  await sleep(600);
  const tempStill = await cdp.eval(NOTICE_SHOW + " && " + NOTICE_TITLE + " === '你已被暂时限制连接'");
  if (!tempStill) throw new Error("临时封禁期间点击尝试重连后仍应显示限制提示");
  log("临时封禁该ip：显示“你已被暂时限制连接 / 原因 + 本轮考试结束前无法进入答题 + 尝试重连”，封禁期间尝试重连仍被拒绝 ok");

  // 6) 老师解除临时封禁：点击“尝试重连”恢复在线
  await notify(cb.unbanTemp);
  await sleep(200);
  await cdp.eval("document.getElementById('serverReconnectBtn').click()");
  await waitFor(cdp, "!document.getElementById('serverNoticeOverlay').classList.contains('show')", 5000, "解除临时封禁后隐藏提示层");
  await waitFor(cdp, "document.getElementById('connStatus').classList.contains('online')", 15000, "解除临时封禁后尝试重连成功");
  await waitFor(cdp, "document.getElementById('welcome').style.display !== 'none' && !document.getElementById('quiz').classList.contains('show')", 10000, "解除临时封禁重连后回到主界面");
  await waitFor(cdp, "document.getElementById('startBtn').disabled === false", 10000, "解除临时封禁重连后开始按钮可用");
  log("解除临时封禁：点击“尝试重连”恢复在线并直接回到主界面（不继续旧答题） ok");

  // 再次进入答题后再做第二次临时封禁，本轮结束/新一轮开始后自动解除
  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "第二次临时封禁前进入答题");
  await waitFor(cdp, "document.getElementById('indexText').textContent.startsWith('第 1 / ')", 10000, "第二次临时封禁前第 1 题");

  // 7) 再次临时封禁，本轮结束/新一轮开始后自动解除
  await notify(cb.tempBan2);
  await waitFor(cdp, NOTICE_SHOW + " && " + NOTICE_TITLE + " === '你已被暂时限制连接'", 10000, "第二次临时封禁提示层");
  await notify(cb.newRound2);
  await sleep(300);
  await reloadAndConnect(cdp, "再次新一轮");
  const afterNewRound = await cdp.eval(`(() => ({
    overlayShown: document.getElementById('serverNoticeOverlay').classList.contains('show'),
    startDisabled: document.getElementById('startBtn').disabled,
  }))()`);
  if (afterNewRound.overlayShown) throw new Error("新一轮开始后临时封禁应解除，不应再显示封禁提示层");
  if (afterNewRound.startDisabled) throw new Error("新一轮开始后临时封禁解除，开始按钮应可用");
  log("临时封禁：本轮考试结束/新一轮开始后解除，重新打开可正常连接 ok");

  // 先进入答题，再验证永久封禁解除后重连直接回主界面
  await cdp.eval("document.getElementById('startBtn').click()");
  await waitFor(cdp, "document.getElementById('quiz').classList.contains('show')", 15000, "永久封禁前进入答题");
  await waitFor(cdp, "document.getElementById('indexText').textContent.startsWith('第 1 / ')", 10000, "永久封禁前第 1 题");
  log("永久封禁前先进入答题 ok");

  // 8) 封禁该ip：标题自然、显示“尝试重连”；封禁期间尝试重连仍被拒绝，刷新也被拒绝
  await notify(cb.permBan);
  await waitFor(cdp, NOTICE_SHOW + " && " + NOTICE_TITLE + " === '你已被限制连接'", 10000, "永久封禁提示层");
  const permBan = await cdp.eval(`(() => ({
    detail: document.getElementById('serverNoticeDetail').textContent,
    reconnectDisplay: getComputedStyle(document.getElementById('serverReconnectBtn')).display,
    reconnectText: document.getElementById('serverReconnectBtn').textContent,
    closeDisplay: getComputedStyle(document.getElementById('serverNoticeCloseBtn')).display,
  }))()`);
  if (!permBan.detail.startsWith("原因：永久封禁测试\n") || !permBan.detail.includes("请联系老师") ||
      !permBan.detail.includes("尝试重连")) {
    throw new Error("永久封禁提示内容异常: " + JSON.stringify(permBan));
  }
  if (permBan.reconnectDisplay === "none" || permBan.reconnectText !== "尝试重连") {
    throw new Error("永久封禁提示层应显示“尝试重连”按钮: " + JSON.stringify(permBan));
  }
  if (permBan.closeDisplay !== "none") throw new Error("永久封禁提示层不应显示知道了按钮");
  await cdp.eval("document.getElementById('serverReconnectBtn').click()");
  await waitFor(cdp, NOTICE_SHOW + " && " + NOTICE_TITLE + " === '你已被限制连接'", 10000, "永久封禁期间尝试重连被拒绝");
  await sleep(500);
  const permStillRejected = await cdp.eval(NOTICE_SHOW + " && " + NOTICE_TITLE + " === '你已被限制连接'");
  if (!permStillRejected) throw new Error("永久封禁期间点击尝试重连后仍应显示限制提示");
  await cdp.send("Page.navigate", { url: targetUrl });
  await sleep(250);
  await waitFor(cdp, "document.readyState === 'complete' && !!document.getElementById('startBtn')", 15000, "永久封禁后页面加载");
  await waitFor(cdp, NOTICE_SHOW + " && " + NOTICE_TITLE + " === '你已被限制连接'", 15000, "永久封禁刷新重连提示层");
  await sleep(1200);
  const permStill = await cdp.eval(NOTICE_SHOW + " && " + NOTICE_TITLE + " === '你已被限制连接'");
  if (!permStill) throw new Error("永久封禁刷新重连仍应显示封禁提示层");
  log("封禁该ip：显示“你已被限制连接 / 原因 + 请联系老师 + 尝试重连”，封禁期间尝试重连与刷新均被拒绝 ok");

  // 9) 老师解除封禁：点击“尝试重连”恢复连接、开始按钮可用
  await notify(cb.unbanPerm);
  await sleep(200);
  await cdp.eval("document.getElementById('serverReconnectBtn').click()");
  await waitFor(cdp, "!document.getElementById('serverNoticeOverlay').classList.contains('show')", 5000, "解除封禁后隐藏提示层");
  await waitFor(cdp, "document.getElementById('connStatus').classList.contains('online')", 15000, "解除封禁后尝试重连成功");
  await sleep(200);
  const recovered = await cdp.eval(`(() => ({
    overlayShown: document.getElementById('serverNoticeOverlay').classList.contains('show'),
    welcomeShown: document.getElementById('welcome').style.display !== 'none',
    quizShown: document.getElementById('quiz').classList.contains('show'),
    startDisabled: document.getElementById('startBtn').disabled,
  }))()`);
  if (recovered.overlayShown || recovered.startDisabled) {
    throw new Error("解除封禁并点击尝试重连后应恢复在线且开始按钮可用: " + JSON.stringify(recovered));
  }
  if (!recovered.welcomeShown || recovered.quizShown) {
    throw new Error("解除封禁并点击尝试重连后应直接回到主界面: " + JSON.stringify(recovered));
  }
  log("解除封禁：点击“尝试重连”恢复在线、直接回到主界面、开始按钮可用 ok");

  log("ALL_TEACHER_ACTIONS_BROWSER_CHECKS_PASSED");
  ws.close();
  process.exit(0);
})().catch((err) => {
  console.error("TEACHER_ACTIONS_E2E_FAILED: " + ((err && err.stack) || err));
  process.exit(1);
});
