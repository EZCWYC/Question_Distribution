# 信息技术测试 · 题目分发系统

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

局域网内的在线测试系统：**服务端**是 PySide6（Qt）桌面程序，**客户端**是单个 HTML 文件（纯离线、内联 CSS/JS、无任何外部依赖），学生用浏览器打开即可答题。

## 目录结构

```
Question_Distribution/
├─ app.py / main.py          启动入口（等价）
├─ app/
│  ├─ entry.py               QApplication 启动、首次初始化示例题库
│  ├─ ui.py                  服务端主窗口
│  ├─ ws_server.py           Qt WebSocket 传输层（QWebSocketServer）
│  ├─ server_core.py         考试状态机（握手、题目下发、计分）
│  ├─ questions.py           题库校验、去除 answer 的题目数据
│  ├─ client_template.html   单文件客户端模板（内联 CSS/JS）
│  ├─ client_builder.py      把服务端 IP 与端口注入模板并生成 HTML
│  ├─ netinfo.py             扫描本机内网 IP
│  ├─ config.py / paths.py   配置读写与路径解析
│  ├─ grades.py              成绩导出：生成 Excel（.xlsx）成绩表
├─ questions/                题库文件夹：放在里面的 *.json 自动识别（内置两份示例题库）
├─ LICENSE                   开源许可协议（MITNC-1.0）
├─ generated/                生成的客户端 HTML、默认导出的成绩表输出目录
├─ data/config.json          运行配置（自动创建）
├─ dist/                      打包产物（不纳入版本控制，由 build.bat 生成）
└─ tests/                    单元测试、Qt 端到端、真实浏览器端到端
```

## 安装依赖

```powershell
pip install -r requirements.txt
```

需要 `PySide6` 与 `openpyxl`（导出成绩为 `.xlsx`）；自行打包还需要 `pyinstaller`。

## 运行服务端

在项目根目录打开终端（PowerShell / CMD 均可），执行：

```powershell
python app.py
```

- 首次启动会扫描本机内网 IP 保存到 `data/config.json`；题库直接读取 `questions/` 文件夹，**把 `*.json` 题库放进去就会自动识别**，无需手动导入。
- 默认监听 `0.0.0.0:7891`，可在界面修改端口后点击“应用并重启监听”（监听失败会自动提示并恢复原端口）。
- 界面左侧为导航，右侧内容分成 **两个页面**（点击左侧“管理页面” / “设置”切换）：
  - **管理页面**：
    - **考试控制**：设置每题分数；点击 **开始考试** 后才允许下发题目，未开始时所有题目相关请求返回 `{"type":"error","message":"考试未开始"}`；再次点击按钮变为 **停止考试**，服务端会立即向所有在线客户端推送 `exam_stopped`（客户端马上显示“考试已停止”，无需等下一次请求）。
- **题库管理**：题库来源就是 `questions/` 文件夹，放在里面的 `*.json` 会被自动识别并出现在下拉框（按文件名排序）——启动时扫描整个文件夹；运行中通过文件监听自动感知放入、删除、改名或修改，**不需要手动导入**。用下拉框选择当前要下发的文件；“开始考试”后切换文件会自动结束本轮考试（文件夹里新增别的题库但当前题库未变时不会打断考试；当前题库被修改或删除会自动重新加载/切换）。
  - **导入题目文件**：选择外部 JSON 题库并**复制到 `questions/` 文件夹**（不是只登记路径），复制后自动出现在下拉框。复制前先校验格式，非法文件不会复制；同名同内容自动跳过；同名但内容不同时自动改名为 `原名 (2).json`，不覆盖已有题库；原文件保留在原处。
  - **删除选中**：从 `questions/` 文件夹删除当前选中的题库文件（会先确认），下拉列表随即自动更新；仅能删除该文件夹内的题库，不会误删导入前的外部原文件。
  - **打开题目文件夹**：直接在资源管理器中打开 `questions/`，方便直接放入或编辑 JSON 题库。内置的两份题库文件名分别为 `信息技术基础(样例题目).json` 与 `网络与安全(样例题目).json`，方便与自己的正式题库区分。
  - **导出成绩**：位于“客户端列表”下方的 **导出成绩** 按钮，把当前一轮的成绩导出为 Excel 工作簿（`.xlsx`），默认保存到 `generated/成绩表_日期_时间.xlsx`，可另选路径与文件名。表格首行是标题（题库名 + “考试成绩表”），第二行是导出时间与考生人数，第三行是表头，第 4 行起每位考生一行（与客户端列表一致，同一 IP 只导出最后一行）：**序号、姓名、客户端 IP、分数、答对题数、总题数、每题分数、开始时间、提交/结束时间、用时、客户端会话 ID**。**成绩表不导出“状态”“测试进度”等作答过程列/统计**（这些只用于界面显示、排序与判断是否已完成）。已交卷/已超时的考生排前面，分数与答对题数为数值、可直接在 Excel 中排序求和；未交卷（答题中/等待开始/已连接/已断开）或被拒绝的考生不导出分数，用 `—` 占位。没有考生记录时提示暂无可导出的成绩；取消保存不写文件；写入失败（无权限、文件被占用等）会提示原因且不破坏已有文件；导出成功后可点“打开成绩表”直接打开。考生姓名按纯文本写入，以 `=`、`+`、`-`、`@` 开头也不会被当成公式。
    - **生成客户端 HTML**：把当前选择的 IP 和**实际监听端口**写入 `generated/client_<IP>_<端口>.html`，将该文件发给学生用 Edge/Chrome/Firefox 打开即可。
    - **实时状态**：显示当前测试人、在线/已提交人数，以及每个客户端的姓名、IP、进度（如 `5/5`）、状态（已连接 / 等待开始 / 答题中 / 已结束 / 已超时 / 次数已用完 / 已断开）、分数（`分数：N`）。**同一 IP 只占一行**：刷新页面或断线重连产生的多个连接会合并显示，一般展示该 IP 最后一次的状态；**若该 IP 已完成测试（交卷/已超时，有成绩），之后只是重新打开客户端或刷新连接（新会话还没真正开始新一轮作答），列表仍保留显示上一轮的成绩与状态（如“已结束 / 分数：25”），不会因重连变成空白的“等待开始/已连接”或“—”**。只有新会话真的开始/完成了新一轮作答才替换成新状态；被拒的重试（次数已用完）、被篡改断开的重连也不会抹掉已完成成绩行。在线人数按实际连接统计（同一 IP 多连接只算 1 人）。导出的成绩表同样基于该列表行，因此重连后仍能导出上次成绩。
  - **设置页面**：
    - **服务端网络**：选择本机内网 IP（可重新扫描）、修改监听端口并应用重启。
    - **考试限制**：
      - **同一 IP 最多测试次数**（`max_attempts_per_ip`，0–999，默认 `0` 不限）：按客户端 IP 统计每轮考试的测试次数。设为 N 时共可开始 N 次（即 N−1 次重测）；同一 IP 的不同浏览器/标签页共用额度；超出上限时新请求返回带 `code: "retest_limit"` 的错误，客户端回到欢迎页并提示原因。每次老师重新点击“开始考试”后重新计数。填入 0 或点击旁边的 **恢复不限制** 按钮即可重新变为不限次数。
      - **单次考试最长测试时间**（`max_exam_minutes`，0–1440 分钟，默认 `0` 不限）：从每位考生点击“开始答题”的时刻单独计时；到期后服务端由定时器自动结束该考生作答（状态“已超时”、分数 0）并主动推送 `exam_timeout`，后续答题/提交请求返回“考试时间已到”。老师重新开始后重新计时。填入 0 或点击 **恢复不限制** 即可取消时限。
    - **出题顺序**：
      - **打乱出题顺序**（`shuffle_questions`，默认关闭）：开启后每位考生拿到同一批题目的**不同顺序**（同一 IP 的每次重测也重新洗牌），避免抄袭。客户端显示的题号仍是 **第 1 / N 题** 递增，不会暴露题目的原始 `id`；交卷时按题目 `id` 计分，与顺序无关。
    - **题目解析**：
      - **考试结束后允许查看解析**（`show_explanation_after_exam`，默认关闭）：开启后，教师在“结束考试/停止考试”之后，客户端结果页与“考试已停止”提示层会出现 **查看解析** 按钮，可查看每题的题干、自己的答案正误、正确答案与题目解析；考试进行中或开关关闭时服务端拒绝该请求并提示原因。
      - **允许考试尝试次数用完后查看解析**（`show_explanation_when_attempts_exhausted`，默认关闭）：开启后，同一 IP 的测试次数在上限用尽（`remaining_attempts == 0`；上限为 0 不限制时不算用尽）且该考生当前已交卷/超时结束/被拒绝/考试已停止（即不在作答中）时即可查看解析，**无需等教师停止考试**；正在作答最后一次期间入口隐藏且服务端拒绝。两个解析开关为“或”关系：任一满足即可查看。都未开启提示“老师未开启解析”；新开关开启但次数未用完提示“测试次数尚未用完，暂不能查看解析”；考试进行中且未满足次数用尽条件提示“考试进行中，结束后才能查看解析”。
    - 修改任一设置后立即保存到 `data/config.json` 并同步到当前服务，无需重启监听。
- 所有数值输入框（每题分数、监听端口、限制次数/分钟）均不显示上下箭头，可直接键入数值。
- 可选参数：`python app.py --port 9000`（本次使用指定端口）；`--no-autostart` 不自动监听。

> 局域网内其他电脑访问时，请在 Windows 防火墙允许 Python 的专用网络入站，或为 TCP 7891 端口添加入站规则。

## 题目文件格式

```json
[
  {
    "id": 1,
    "question": "以下哪个是WinUI3的命名空间?",
    "options": ["Microsoft.UI.Xaml", "System.Windows", "QtWidgets"],
    "answer": "Microsoft.UI.Xaml",
    "explanation": "WinUI3 的控件与命名空间位于 Microsoft.UI.Xaml 下。"
  }
]
```

- 顶层为非空数组；每题必须有 `id`、`question`、`options`、`answer`，`answer` 必须是 `options` 之一，`id` 不能重复，至少 2 个不重复选项。
- `explanation` 为可选字段，用于保存题目解析；缺失或不是字符串时按空字符串处理，客户端显示“（暂无解析）”。
- 格式错误的题库文件不会被导入复制；若直接放进 `questions/`，下拉列表仍会列出它，选中时会提示无法加载的具体原因且不允许开始考试。
- 服务端下发给客户端的题目都经过 `public_question()`，只含 `id / question / options`，**不含 `answer` 与 `explanation`**；仅在教师结束考试、解析开关开启后，才通过 `explanation` 消息下发答案与解析。

## 客户端交互

1. 打开 HTML 后自动连接 `ws://<服务端IP>:<端口>`（地址已注入文件），发送 `hello`；收到 `handshake` 后**立刻弹出“你的名字是？”输入框**（连接成功不再弹提示框）。若该 IP 在本场考试中已填过姓名，服务端会在 `handshake.name` 中带回，客户端直接沿用、不再询问。
2. 点击 **开始答题**：若尚未填过姓名则弹出 **“你的名字是？”** 输入框（已填过则不再询问），随后把姓名与 `new_attempt: true` 一起发给服务端；从这一刻起客户端开始计时（服务端也以这次 `set_name` 作为本轮开始时刻，计入 IP 测试次数）。随后请求总题数并显示“共 N 题”；请求第 1 题并显示“第 1 / N 题”。若此时服务端尚未开始考试，页面提示“考试未开始，请等待老师开始考试后重试”，可稍后重新点击“开始答题”。
   - **同一场考试内同一 IP 只问一次姓名**：首次握手时询问一次，之后刷新页面/断线重连或点击“重新测试”时直接沿用，不再弹出输入框（仍可用“修改姓名”按钮手动改）。
   - 欢迎页会显示 **本轮剩余可测试次数**（不限制时不显示）；答题过程中顶部显示 **本次为第 N 次测试**，并显示 **剩余 mm:ss** 倒计时（不限制时长时不显示）。
3. 选中选项后点击 **下一题** 才请求下一题（单次只取 1 题）；到达最后一题时按钮变为 **提交答案**。
4. 点击 **提交答案** 后一次性发送所有题目编号和答案，最后一个 JSON 数据附带 `name`、`ip`、`elapsed_ms`、`elapsed_seconds`、`submitted_at` 等。
5. 服务端返回分数后，页面正中全屏显示 **分数：N** 与 **测试结束**。
   - 结果页新增 **重新测试** 按钮，并在按钮下方显示本轮还可重测的次数；点击后无需再次输入姓名即可重新开始一次新的测试，次数用完后按钮变灰并提示“本轮测试次数已用完”。
   - 结果页还有一个 **返回主界面** 按钮：关闭结果层回到欢迎页，主界面会显示 **上一轮得分：N 分**，同时展示当前剩余次数或“考试已结束”。
   - **刷新 / 重新打开客户端后仍显示上次得分**：服务端按 IP 记录本轮最近一次已完成测试（交卷或超时，超时记 0 分）的得分，握手载荷里带 `last_score`；客户端不再只依赖内存里的旧状态，重新打开后欢迎页直接从服务端回显“上一轮得分：N 分”。
   - **服务端结束考试 / 重启后重连仍保留上次得分**：成绩随交卷/超时写入配置目录旁的 `data/last_scores.json`（原子写入，写入失败不影响考试）。点“停止考试”结束本轮不会清空；即使关闭服务端再重新打开，客户端重连握手仍能拿到 `last_score` 并显示上一轮得分。只有老师重新点击“开始考试”开始新一轮时才清空内存与磁盘记录；重新测试但尚未再次交卷前保留上一次得分。
6. 服务端点击 **停止考试** 时，所有在线客户端**立即**收到 `exam_stopped`（带最新剩余次数等状态）并弹出“考试已停止”提示层；点 **返回主界面** 回到欢迎页后，主界面上的次数提示位会显示 **“考试已结束”**（而不是“本轮可测试次数已用完”），等老师重新开始后自动恢复可开始状态。若考生已提交结束，则只同步主界面状态，不打断结果页。
   - **查看解析**：教师开启“考试结束后允许查看解析”并点击“结束考试/停止考试”后，结果页与“考试已停止”提示层会出现 **查看解析** 按钮；开启“允许考试尝试次数用完后查看解析”且次数用尽、考生交卷（或超时结束）后，即使考试仍在进行，结果页也会出现 **查看解析** 按钮；关闭结果层回到欢迎页或刷新页面后，欢迎页同样显示 **查看解析** 入口（次数用尽时“开始答题”保持置灰、不自动答题计时）。点击后弹出解析面板，按题号逐题显示题干、**你的答案**、**正确答案**、**题目解析**，并用绿色/红色标出答对/答错。最后一场作答进行中（尚未交卷）时所有解析入口隐藏，服务端同样拒绝。
7. 超过单次最长测试时间时，客户端立即收到 `exam_timeout` 并弹出“考试时间已到”提示层，计时停止、作答被禁止；提示层同样提供 **重新测试** 与 **返回主界面** 按钮。**只要本轮还有剩余次数，超时后依然可以重新测试**（服务端会清掉超时结束状态并重新计时）。
8. 同一 IP 达到重测次数上限时，服务端返回 `code: "retest_limit"` 的错误，客户端回到欢迎页并明确显示次数上限原因，**同时把“开始答题”置灰**（重新打开页面也会在握手阶段直接置灰）：点了既不会进入题目，服务端也不会为它计时。老师重新开始新一轮时服务端会主动推送 `exam_started`，客户端自动恢复可点状态。
9. 断线会自动重连；重连后不会重复弹出姓名输入框，也不再弹连接成功提示。
10. 被服务端判定篡改时：页面提示“检测到客户端篡改，拒绝连接”，禁用所有作答入口、不再自动重连；需要向老师重新获取原始的客户端 HTML 文件。

## 客户端完整性校验与快捷键限制

- **自身哈希上报**：客户端启动时（`DOMContentLoaded`、脚本尚未改动任何 DOM 之前）读取自身 `document.documentElement.outerHTML`，**去掉 `var WS_URL` 里的服务器地址值**，换行统一为 `\n`、去掉末尾空白，得到规范文本并计算 SHA-256，在 `hello` 的 `client_hash` 字段上报。因此同一模板为不同服务器 IP / 端口生成的客户端哈希完全相同，只有其它内容（页面、样式、脚本）被改动时哈希才会变化。
- **服务端校验**：服务端对内置模板注入占位地址后做完全相同的规范化并计算期望哈希（`app/client_builder.py` 的 `client_expected_hash()`）。收到 `hello` 时用常量时间比较校验 `client_hash`：
  - 校验通过 → 正常返回 `handshake`；
  - 缺失、格式不符或哈希不一致 → 返回 `{"type":"error","message":"检测到客户端篡改，拒绝连接","code":"client_tampered"}`，**随后由服务端主动断开该连接**（WebSocket 关闭码 1008）；该会话在客户端列表显示“已拒绝（篡改）”，不计测试次数、不开始计时、不能作答。
  - 拒绝后即使同一连接补发正确哈希也不再恢复；**跳过 `hello` 直接发业务请求**同样会被判定篡改并断开；重复请求只会得到同一条拒绝错误。
  - **被拒的篡改客户端不计测试次数**：标记篡改时会清空该会话一切作答/计次状态（`attempt_counted`、`started_at`、分数、进度等），且重连继承进度时会跳过被拒会话；因此它既不会消耗“同一 IP 最多测试次数”的额度，也不会把继承来的计次状态带给之后重连的原版客户端。计次逻辑自身也会拒绝未通过哈希校验的会话。
- **生效范围**：更新服务端后，旧版本生成的客户端 HTML 会被判为不一致而拒绝，请用新版服务端重新生成客户端并下发给考生；只改 IP/端口的同名重新生成不受影响。
- **浏览器差异**：Chromium 内核（Edge，实测 147）在序列化位于 `body` 末尾的脚本后会多补一个换行文本节点，客户端规范化时只去掉紧邻 `body/html` 结束标签的这一个换行；若在源文件中真的多加换行，DOM 里会多出换行仍会被判为篡改。算法依赖浏览器对 HTML 的标准化序列化，**已在 Edge 实测；Chrome 同内核预期一致；Firefox 尚未实测**，建议统一使用 Edge / Chrome 打开客户端。
- **禁用 F12**：客户端在 `window` 的捕获阶段监听 `keydown`，对 **F12** 与 **Ctrl+Shift+I / J / C / K** 调用 `preventDefault()` 并停止传播；考试作答期间额外屏蔽 **Ctrl+U / Ctrl+S / Ctrl+P / F6**（查看源代码、保存、打印）；并屏蔽页面右键菜单。普通按键（字母、数字、Tab/Enter 等）不受影响。
  - 这属于提高门槛的界面限制，**不能真正禁用浏览器自带的开发者工具**（浏览器级快捷键/菜单不受网页控制）；真正的防线是上面的服务端哈希校验——用开发者工具或其它方式改动客户端内容后，哈希不一致会被服务端拒绝并断开。

## WebSocket 协议（JSON 文本）

| 方向 | type | 说明 |
|---|---|---|
| S→C | `handshake` 等限制载荷 | 除 `handshake` 外，`limits`、`name_ack`、`question_count`、`question`、`result`、`retest_ack`、`exam_started`、`exam_stopped`、`exam_timeout` 等均携带 `last_score`：该 IP 在本轮最近一次已完成测试（交卷或超时）的得分，尚未完成过任何测试时为 `null`。服务端在交卷/超时结算时记录、新一轮“开始考试”时清空；客户端刷新或重新打开后据此在欢迎页回显“上一轮得分：N 分” |
| C→S | `hello` | `{type:"hello", client_hash}`；连接后立即发送，`client_hash` 为去掉服务器地址字段后的客户端 HTML 的 SHA-256（64 位十六进制小写）。缺失或与期望不一致时返回 `code:"client_tampered"` 并被断开 |
| S→C | `handshake` | `{type, message, client_ip, name, ...限制字段}`；`name` 为该 IP 在本场考试中已填过的姓名（无则为空串） |
| C→S | `get_limits` | 查询剩余次数与剩余时间，返回 `limits` |
| S→C | `limits` | `{type:"limits", max_attempts, used_attempts, remaining_attempts, max_exam_minutes, remaining_seconds, timed_out, finished, running, show_explanation, show_explanation_when_attempts_exhausted, explanation_available}` |
| C→S | `get_explanation` | `{type:"get_explanation", answers?:[{id, answer}]}`；查看题目解析。旧开关 `show_explanation` 开启且考试未进行，或新开关 `show_explanation_when_attempts_exhausted` 开启、次数已用尽且不在作答中（含考试进行中已交卷/超时/被拒）时允许；否则返回对应错误文案。已交卷的会话以服务端记录为准，未交卷的会话采用本次上报的答案 |
| S→C | `explanation` | `{type:"explanation", total, items:[{id, index, question, options, your_answer, answer, explanation, correct}]}`；`index` 从 1 递增，`correct` 表示考生答案是否与正确答案一致 |
| C→S | `retest` | 同一连接重新测试；未开始考试返回“考试未开始”，次数用完返回 `code:"retest_limit"` |
| S→C | `retest_ack` | `{type:"retest_ack", name, total, ...限制字段}`，客户端据此直接进入新一轮答题 |
| C→S | `get_count` | 请求总题数；未开始返回“考试未开始” |
| S→C | `question_count` | `{type, total, ...限制字段}` |
| C→S | `get_question` | `{type, index}`，index 从 1 开始；未开始返回“考试未开始” |
| S→C | `question` | `{type, index, total, question:{id, question, options}, ...限制字段}` |
| C→S | `set_name` | `{type, name, new_attempt?}`；`new_attempt: true` 表示点“开始答题/重新测试”要开启新一轮，服务端会清掉上一轮的交卷/超时结束状态（次数已用完时仍返回 `retest_limit`） |
| S→C | `name_ack` | `{type, name, ...限制字段}` |
| C→S | `submit` | `{type, answers:[{id, answer}], name?, ip?, elapsed_ms?, ...}`；未开始返回“考试未开始” |
| S→C | `result` | `{type, score, correct, total, points_per_question, name, ip, elapsed_ms, message:"测试结束", ...限制字段}` |
| C→S | `ping` | 返回 `pong` |
| S→C | `exam_stopped` | `{type:"exam_stopped", message:"考试已停止", ...限制字段}`；老师点击“停止考试”时主动推送给所有在线客户端，客户端据此把主界面切为“考试已结束” |
| S→C | `exam_timeout` | `{type:"exam_timeout", message:"考试时间已到", elapsed_ms, ...限制字段}`；达到单次考试最长时长后主动推送，含剩余次数供客户端判断能否重测 |
| S→C | `exam_started` | `{type:"exam_started", message:"考试已开始", name, ...限制字段}`；老师点击“开始考试”时推送给在线客户端，用于恢复被置灰的“开始答题”并刷新剩余次数 |
| S→C | `error` | `{type:"error", message}`；达到同一 IP 重测上限时额外带 `code:"retest_limit"`；客户端哈希校验不通过时带 `code:"client_tampered"`、`message:"检测到客户端篡改，拒绝连接"`，随后服务端断开连接（关闭码 1008） |

限制字段：`max_attempts`（0=不限）、`used_attempts`、`remaining_attempts`（`null`=不限）、`max_exam_minutes`（0=不限）、`remaining_seconds`（`null`=不限）、`timed_out`、`finished`、`running`、`show_explanation`（是否允许在考试结束后查看解析）、`show_explanation_when_attempts_exhausted`（是否允许次数用完后查看解析）、`explanation_available`（服务端按当前会话实时判定的“现在可否查看解析”，各响应携带上述限制字段的载荷均含这三项）。客户端只用 `remaining_seconds` 显示倒计时，实际结束仍由服务端判定并主动推送。

计分：`score = 正确题数 × 每题分数`，答案精确匹配；`answers` 必须恰好覆盖全部题目且 id 不重复；重复提交会被拒绝。超时结束的考试分数为 0。

## 开源许可

本项目采用 **MIT + NO CLAUDE License（`MITNC-1.0`）**，完整条款见根目录 [`LICENSE`](LICENSE)（SPDX 标识：`LicenseRef-MITNC-1.0`）。

- 对绝大多数使用者：与 MIT 协议等价，可自由使用、复制、修改、合并、发布、分发、再许可和销售，仅需保留版权声明与许可声明。
- 限制条款：明确排除 Anthropic, PBC 及其关联方、代表其行事的个人/代理，以及受其运营或控制的爬虫、训练/评估管线、模型、产品与内部研究模型；上述主体不获得本作品的任何许可或权利，其复制、抓取、索引、摄取、训练（预训练/后训练/微调/强化学习/蒸馏）、评测、修改、分发等行为均被保留权利。
- 本项目在 MITNC-1.0 基础上发布，原始协议来自 [the-shop/mitnc](https://github.com/the-shop/mitnc)，`LICENSE` 中版权行已替换为本项目作者。

## 打包（单文件 exe）

直接双击或执行 `build.bat`，产物为 `dist\QuestionDistributionServer.exe`（PyInstaller `--onefile --windowed`，约 48 MB，内置 PySide6 界面、openpyxl、客户端 HTML 模板与示例题库）。

- **`dist/` 已加入 `.gitignore`，不进版本库**：仓库只保存源码与构建脚本，exe 通过 GitHub Releases 发布（见下方说明），避免每次提交都把 45 MB 的二进制塞进 Git 历史。
- 运行时首次启动会把内置示例题库释放到 exe 同目录的 `questions\`，配置写入 `data\config.json`，生成的客户端 HTML 与默认导出的成绩表输出到 `generated\`。
- 题库文件夹就在 exe 旁边的 `questions\`：把自己的 `*.json` 放进去会自动识别，无需导入；`data\config.json` 里的旧路径在换电脑后会自动忽略并改用文件夹中实际存在的题库。
- exe 支持与源码相同的参数：`--port 9000`、`--no-autostart`。
- 手工打包等价命令见 `build.bat`；`app/paths.py` 中 frozen 模式通过 `_MEIPASS` 读取内置资源。

### 获取构建成品

从 [Releases](https://github.com/EZCWYC/Question_Distribution/releases) 下载 `QuestionDistributionServer.exe`，或本地执行 `build.bat` 自行构建。

## 测试

```powershell
python -m unittest discover -s tests -v     # 核心逻辑 + Qt 真实 WebSocket 端到端（需 QT_QPA_PLATFORM=offscreen 时请先设置）
```

- `tests/test_core.py`：题库校验、A-e（去答案）、`explanation` 字段与 `explanation_question()`、`get_explanation` 的四种状态（开关关闭 / 考试进行中 / 交卷后结束 / 未交卷时采用上报答案）、配置（含新限制键默认/非法回退）、`ExamService` 状态机与计分（含 `stop_exam` 通知、同一 IP 重测次数限制、按会话计时的超时结束）、HTML 生成。
- `tests/test_qt_e2e.py`：Qt 主窗口 + 真实 WebSocket 连接，覆盖未开始拦截、逐题请求、不泄露答案、提交计分、实时表格、重复提交、非法 JSON、切换端口重启。
- `tests/test_ui_features.py`：两页布局（`QStackedWidget` 页面归属与切换）、全部 `QSpinBox` 去箭头、限制设置保存/载入/同步与“恢复不限制”、同一 IP 合并为一行、重测超限显示“次数已用完”、停止考试主动推送 `exam_stopped`、定时器主动推送 `exam_timeout` 及表格“已超时”、同一 IP 重测超限拦截；深色原生调色板下强制浅色主题、下拉项前景/背景色、分组标题标准粗体 700。
- `tests/test_grades_and_banks.py`：成绩导出（xlsx 结构/表头/分数与时间为数值、超时与未交卷的占位、公式注入防护、写入失败不破坏旧文件；按钮位置、空状态提示、取消不写文件、点击导出后的真实文件内容与“已交卷排前”顺序、同一 IP 只导出一次、失败提示）；题库自动识别（启动扫描 `questions/`、忽略非 json 与子目录、旧配置失效自动回退、外部放入/删除/原地修改自动刷新下拉列表与当前题库、新增别的题库不打断考试、导入=复制到 `questions/` 且非法不复制/同名不同内容自动改名/相同内容跳过、删除选中需确认且只删文件夹内文件、记住上次选择）。
- `tests/test_last_score.py`：上一轮得分回显（首次握手无 `last_score`；交卷后同 IP 新连接握手返回上次得分、其他 IP 不受影响；老师停考后保留；超时记 0 分；新一轮清空；重测期间保留旧分、新交卷覆盖；被拒篡改客户端不写入/不覆盖；交卷/超时后写入 `last_scores.json`、服务端重启后恢复、新一轮清空并删除、损坏文件忽略）；服务端“客户端列表”重连保留成绩（完成后客户端断开/老师停止考试/同 IP 重新连接、被拒的重试、被篡改重连都保留“已结束/分数”；新会话真正开始新一轮作答才替换；导出成绩同样带上次分数）；`tests/browser_last_score_e2e.js`（`test_real_browser_last_score_after_reopen`）在真实 Edge 中验证首次打开不显示、完成测试后重新加载页面欢迎页显示“上一轮得分：25 分”、老师停止考试后及再次重新打开仍显示。
- `tests/test_integrity.py`：客户端完整性校验（规范化哈希对任何 IP/端口一致、只去掉地址字段、其它编辑均改变哈希；模板脚本把自身哈希放进 `hello`、被拒后锁定界面不重连、纯 JS SHA-256 回退与 Node crypto 对拍；服务端正确哈希握手、错误/缺失/类型错误一律返回“检测到客户端篡改，拒绝连接”并标记篡改、被拒后任何请求都不恢复；真实 Qt WebSocket 连接收到拒绝消息后被服务端断开且列表显示“已拒绝（篡改）”，正常客户端不受影响）。
- `tests/test_browser_e2e.py` + `tests/browser_e2e.js`：Edge headless + CDP 打开生成的 HTML，真实触发 alert/prompt，验证握手弹窗、姓名输入、开始答题、逐题作答、按钮变“提交答案”、结果居中显示。
- `tests/browser_retest_e2e.js`（同一文件中的 `test_real_browser_retest_and_limits`）：真实浏览器验证同一 IP 免重复姓名、欢迎页与结果页的剩余次数、顶部剩余时间倒计时、点击“重新测试”直接进入第二轮、次数用尽后按钮禁用。需要本机有 Edge 与 Node 22+。
- `tests/browser_order_and_exhaust_e2e.js`（同一文件中的 `test_real_browser_shuffle_and_exhausted_restart`）：真实浏览器验证打乱出题顺序（题号仍 1..N 递增、题目内容顺序改变），以及次数用完后刷新页面“开始答题”置灰、无倒计时、等待后仍不进入答题。
- `tests/browser_back_and_end_e2e.js`（`test_real_browser_back_button_and_exam_end`）：真实浏览器验证结果页“返回主界面”、主界面显示“上一轮得分：N 分”、老师结束考试后主界面显示“考试已结束”、重新开始后恢复可开始。
- `tests/browser_timeout_retest_e2e.js`（`test_real_browser_timeout_then_retest`）：真实浏览器验证超时提示层的“重新测试/返回主界面”按钮，以及超时后仍可重新测试并重新计时。
- `tests/browser_explanation_e2e.js`（`test_real_browser_explanation_after_exam`）：真实浏览器验证旧开关“考试结束后允许查看解析”：进行中入口隐藏，停止考试后入口出现，解析面板含题号、你的答案、正确答案与题目解析。
- `tests/browser_explanation_exhausted_e2e.js`（`test_real_browser_explanation_when_attempts_exhausted`）：真实浏览器验证新开关“尝试次数用完后查看解析”：次数未用完入口隐藏；最后一场作答中隐藏；交卷后教师未停考结果页即可查看；返回欢迎页与刷新页面后入口仍可用且开始按钮置灰、不自动答题计时。
- `tests/browser_explanation_e2e.js`（`test_real_browser_explanation_after_exam`）：开启“考试结束后允许查看解析”后，真实浏览器验证考试进行中不显示“查看解析”、教师结束考试后入口出现、解析面板逐题显示题干/你的答案/正确答案/题目解析并可关闭。
