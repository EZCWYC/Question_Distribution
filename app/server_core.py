"""考试服务核心逻辑：与 Qt 解耦，便于单元测试与复用。

ExamService 只处理 JSON 消息与会话状态，不直接接触网络。
Qt 层调用 handle()/client_connected()/client_disconnected()/check_timeouts()，
再把返回的消息列表发送给对应客户端。
"""
from __future__ import annotations

import hmac
import time
import random
from dataclasses import dataclass, field
from typing import Any, Callable

from .questions import explanation_question, public_question

NOT_STARTED = "考试未开始"
TIME_UP = "考试时间已到"
EXAM_STOPPED = "考试已停止"
CLIENT_TAMPERED = "检测到客户端篡改，拒绝连接"
CLIENT_TAMPERED_CODE = "client_tampered"
IP_TAMPER_BANNED = "此ip因篡改客户端被封禁"
IP_TAMPER_BANNED_DETAIL = "请联系老师"
IP_TAMPER_BANNED_CODE = "ip_tamper_banned"
DUPLICATE_CLIENT = "同一 IP 已有客户端正在测试，请关闭其他客户端后再连接"
DUPLICATE_CLIENT_CODE = "duplicate_client"
DEFAULT_DISCONNECT_REASON = "老师需要暂时中断你的测试"
DEFAULT_SUBMIT_REASON = "老师要求提前交卷"
DEFAULT_TEMP_BAN_REASON = "老师需要调整测试安排"
DEFAULT_PERMANENT_BAN_REASON = "老师需要与你沟通"


@dataclass
class ClientSession:
    client_id: str
    ip: str
    name: str = ""
    connected: bool = True
    finished: bool = False
    current_index: int = 0
    correct: int = 0
    score: int = 0
    answered: int = 0
    started_at: float | None = None
    submitted_at: float | None = None
    elapsed_ms: int = 0
    attempt_counted: bool = False   # 本轮是否已计入该 IP 的测试次数
    extra_time_seconds: int = 0     # 老师为本会话额外增加的剩余时间（秒）
    inherited_attempt: bool = False # 新连接继承了同 IP 尚未结束的旧作答（重新点击“开始答题”应按新一次测试重新计时/计次）
    timed_out: bool = False         # 是否因超时被强制结束
    rejected: bool = False          # 是否因为超过该 IP 的重测次数而被拒绝
    tampered: bool = False          # 是否因客户端哈希校验不通过（篡改）被拒绝并断开
    verified: bool = False          # 是否已通过 hello 的客户端哈希校验（仅在服务端启用校验时有意义）
    duplicate_rejected: bool = False  # 同一 IP 已有客户端正在测试：第二个连接被自动拒绝（不显示/不统计/不推送）
    kicked_by_teacher: bool = False     # 被老师右键“断开连接”：当前测试立刻结束（本次次数已在开始时计入，不再额外扣）
    restarted_after_disconnect: bool = False  # 新连接承接“断开连接后重连”：握手时通知客户端回到主界面
    ban_kind: str = ""              # 该连接来自被封禁 IP："temp_ban"/"permanent_ban"（只收封禁提示后断开）
    ban_reason: str = ""            # 该 IP 被封禁的原因
    force_submit_authorized: bool = False  # 老师要求立即交卷：允许该会话强制提交部分/空答案
    teacher_action_title: str = ""   # 老师强制交卷时客户端提示层标题
    teacher_action_reason: str = ""  # 老师强制交卷的原因
    screenshot_attempts: int = 0    # 开启防截屏时，考生端触发截屏保护的次数（仅记录，不参与判分）
    last_screenshot_method: str = ""  # 最近一次触发防截屏的方式（用于老师端状态提示）
    order: list[int] = field(default_factory=list)  # 该考生本轮题目顺序（state.questions 下标）
    answers: dict[Any, str] = field(default_factory=dict)  # 本轮提交的答案：题目 id -> 考生所选

    def as_dict(self) -> dict[str, Any]:
        return {
            "client_id": self.client_id,
            "ip": self.ip,
            "name": self.name,
            "connected": self.connected,
            "finished": self.finished,
            "current_index": self.current_index,
            "correct": self.correct,
            "score": self.score,
            "answered": self.answered,
            "started_at": self.started_at,
            "submitted_at": self.submitted_at,
            "elapsed_ms": self.elapsed_ms,
            "attempt_counted": self.attempt_counted,
            "timed_out": self.timed_out,
            "rejected": self.rejected,
            "tampered": self.tampered,
        }


@dataclass
class ExamState:
    """当前考试配置（由 UI 在开始考试/切换文件时写入）。"""

    questions: list[dict[str, Any]] = field(default_factory=list)
    points_per_question: int = 1
    running: bool = False
    started_at: float | None = None
    # 本轮考试是否已经真正开始过（start_exam 置 True，stop_exam 保持）。
    # 仅当本轮已开始且当前已结束时（show_explanation 开启）才允许考生查看解析：
    # 服务端刚启动 / 只配置了题库、老师还没点“开始考试”时，running 也是 False，但本轮并未进行过，
    # 此时不能把“考试未开始”误当成“考试已结束”而开放解析。
    has_started: bool = False
    # 冻结的解析顺序：教师结束考试时把各在线客户端的本轮题序固定下来（存在 service 里），
    # 结束/重启后重连或刷新不会再随机生成一套新顺序去拼凑整份题库的解析。
    name: str = ""
    max_attempts_per_ip: int = 0   # 同一 IP 每轮最多可开始的测试次数，0 表示不限
    max_exam_minutes: int = 0      # 单次考试最长分钟数，0 表示不限
    shuffle_questions: bool = False  # 是否给每位考生打乱出题顺序
    show_explanation: bool = False   # 考试结束后是否允许考生查看解析
    show_explanation_when_attempts_exhausted: bool = False  # 次数用完后是否允许查看解析
    verify_integrity: bool = True   # 是否开启客户端完整性校验（校验 hello 中的客户端哈希）
    block_tampered_reconnect: bool = True  # 检测到篡改后本轮考试禁止该 IP 再次连接
    prevent_screenshot: bool = False  # 是否开启客户端防截屏（服务端开关，实时推送给在线客户端）

    @property
    def total(self) -> int:
        return len(self.questions)

    def index_of(self, qid: Any) -> int:
        """题目 id 在列表中的下标；不存在时返回 -1。"""
        try:
            return next(i for i, q in enumerate(self.questions) if q["id"] == qid)
        except StopIteration:
            return -1


class ExamService:
    """一场考试的服务端状态机。

    所有方法都在调用线程（Qt 主线程）执行，不自行加锁。
    """

    def __init__(
        self,
        questions: list[dict[str, Any]] | None = None,
        points_per_question: int = 1,
        on_sessions_changed: Callable[[], None] | None = None,
        expected_client_hash: str | None = None,
        expected_hash_provider: Callable[[str], str | None] | None = None,
    ) -> None:
        self.state = ExamState(
            questions=list(questions or []),
            points_per_question=points_per_question,
        )
        # 期望的客户端哈希：静态值仅用于单元测试；实际服务端由 MainWindow 传入
        # expected_hash_provider（按客户端上报的 ws_url 用模板现算哈希，包含 IP/端口字段）。
        self.expected_client_hash = expected_client_hash.strip().lower() if isinstance(expected_client_hash, str) and expected_client_hash.strip() else None
        self.expected_hash_provider = expected_hash_provider
        self.sessions: dict[str, ClientSession] = {}
        self._on_sessions_changed = on_sessions_changed
        # 本轮考试各 IP 已开始的测试次数；start_exam() 开启新一轮时清空
        self.ip_attempts: dict[str, int] = {}
        # 老师右键“增加考试次数”：为指定 IP 在本轮额外增加的可测试次数（start_exam/reset 时清空）
        self.ip_attempt_bonus: dict[str, int] = {}
        # 本轮考试被判定篡改的 IP：开启“检测到篡改单轮考试禁止再次连接”时，本轮内一律拒绝
        self.ip_tamper_blocked: set[str] = set()
        # 本轮考试各 IP 最后一次填写的姓名：同一场考试不再重复输入姓名
        self.ip_names: dict[str, str] = {}
        # 本次服务端运行期间各 IP 最近一次填写的姓名：开始新一轮清空 ip_names 后仍保留，
        # 仅用于老师“断开连接”后的重连立即恢复姓名显示，不改变新一轮新客户端需要输入姓名的规则。
        self.ip_known_names: dict[str, str] = {}
        # 本次服务端运行期间各 IP 最近一次已完成的测试得分（交卷或超时结算时记录，重开客户端后回显“上一轮得分”）。
        # 只保存在内存中，不写磁盘：服务端重启后即清空，不会再显示重启前的上一轮得分；
        # 老师开始新一轮（start_exam）时同样清空。
        self.ip_last_scores: dict[str, int] = {}
        # 本次服务端运行期间各 IP 最近一次交卷提交的答案：同一 IP 重启/刷新客户端后新会话没有本地作答记录，
        # 查看解析时仍用这里保存的答案显示“你的答案”（不写磁盘，开始新一轮/重置时清空）。
        self.ip_last_answers: dict[str, dict[Any, str]] = {}
        # 教师结束考试时冻结的各 IP 本轮题序（下标列表）；新开一轮或重新加载时清空
        self._frozen_orders: dict[str, list[int]] = {}
        # 老师右键“临时封禁该ip”：到本轮考试结束（停止/重开/重置）前禁止该 IP 连接
        self.ip_temp_bans: dict[str, str] = {}
        # 老师右键“封禁该ip”：直到服务端进程关闭前一直禁止该 IP 连接（不随轮次/重置清除）
        self.ip_permanent_bans: dict[str, str] = {}
        # 老师右键“立即交卷”：该 IP 本轮剩余测试次数被清空（即使原本不限次数也不能再测）
        self.ip_retest_cleared: set[str] = set()
        # 老师右键“断开连接”后的 IP：原测试立刻结束（次数不回退也不在重连时额外扣），下次重连回主界面
        self.ip_reconnect_restart: set[str] = set()

    # ---------- 状态变更（UI 调用） ----------

    def _changed(self) -> None:
        if self._on_sessions_changed is not None:
            self._on_sessions_changed()

    def set_questions(self, questions: list[dict[str, Any]]) -> None:
        self.state.questions = list(questions)

    def set_points(self, points: int) -> None:
        self.state.points_per_question = max(1, int(points))

    def set_limits(
        self,
        max_attempts_per_ip: int | None = None,
        max_exam_minutes: int | None = None,
        shuffle_questions: bool | None = None,
        show_explanation: bool | None = None,
        show_explanation_when_attempts_exhausted: bool | None = None,
        verify_integrity: bool | None = None,
        block_tampered_reconnect: bool | None = None,
        prevent_screenshot: bool | None = None,
    ) -> None:
        """更新限制配置；0 表示不限。"""
        if max_attempts_per_ip is not None:
            self.state.max_attempts_per_ip = max(0, int(max_attempts_per_ip))
        if max_exam_minutes is not None:
            self.state.max_exam_minutes = max(0, int(max_exam_minutes))
        if shuffle_questions is not None:
            self.state.shuffle_questions = bool(shuffle_questions)
        if show_explanation is not None:
            self.state.show_explanation = bool(show_explanation)
        if show_explanation_when_attempts_exhausted is not None:
            self.state.show_explanation_when_attempts_exhausted = bool(
                show_explanation_when_attempts_exhausted
            )
        if verify_integrity is not None:
            self.state.verify_integrity = bool(verify_integrity)
        if block_tampered_reconnect is not None:
            self.state.block_tampered_reconnect = bool(block_tampered_reconnect)
        if prevent_screenshot is not None:
            self.state.prevent_screenshot = bool(prevent_screenshot)

    def verify_active(self) -> bool:
        """当前是否真正执行完整性校验：设置开启且服务端持有期望哈希。"""
        return bool(
            self.state.verify_integrity
            and (self.expected_client_hash is not None or self.expected_hash_provider is not None)
        )

    def _expected_client_hash_for(self, message: dict[str, Any]) -> str | None:
        """取本次 hello 的期望哈希：静态测试模式直接用固定值；生产模式按 ws_url 现算。"""
        if self.expected_hash_provider is None:
            return self.expected_client_hash
        raw = message.get("ws_url")
        if raw is None:
            ws_url = ""
        elif isinstance(raw, str):
            ws_url = raw.strip()
        else:
            return None
        if ws_url and (not ws_url.startswith("ws://") or len(ws_url) > 300):
            return None
        expected = self.expected_hash_provider(ws_url)
        return expected.strip().lower() if isinstance(expected, str) and expected.strip() else None

    def should_push(self, s: ClientSession) -> bool:
        """是否允许向该会话主动推送考试通知/限制载荷。

        - 已断开或被判定篡改（含被封禁重连）的会话不接收：它们只应收到最小的拒绝错误并断开，
          不再发送剩余次数、题序解析、上一轮得分等无用数据；
        - 开启完整性校验时，尚未通过 hello 校验的会话（仅姓名探测/未完成握手）也不接收。
        """
        if (
            not s.connected
            or getattr(s, "tampered", False)
            or getattr(s, "duplicate_rejected", False)
            or getattr(s, "ban_kind", "")
        ):
            return False
        if self.verify_active() and not s.verified:
            return False
        return True

    def active_testing_session(self, ip: str, exclude_client_id: str | None = None) -> ClientSession | None:
        """该 IP 当前是否已有正在测试（进行中、已开始作答且仍在线）的会话。

        用于同一 IP 只允许一个客户端同时测试：在测试过程中再打开第二个客户端时自动拒绝新连接；
        已交卷/超时/被拒/被篡改或已断开（刷新重连）的旧会话不算占用。
        """
        if not self.state.running:
            return None
        for other in self.sessions.values():
            if other.ip != ip or other.client_id == exclude_client_id:
                continue
            if (
                getattr(other, "duplicate_rejected", False)
                or getattr(other, "ban_kind", "")
                or getattr(other, "kicked_by_teacher", False)
            ):
                continue
            if not other.connected:
                continue
            if other.finished or other.rejected or other.timed_out or getattr(other, "tampered", False):
                continue
            if other.attempt_counted and other.started_at is not None:
                return other
        return None

    def reset_exam_round(self) -> None:
        """重置本轮“已开始/已结束”状态（切换题库、重启监听时调用）。

        重置后回到“考试未开始”：即使曾开启“考试结束后查看解析”，旧轮次的解析权限也不再有效，
        必须等老师重新点击“开始考试”并结束本轮后才开放。
        """
        self.state.has_started = False
        self._frozen_orders.clear()
        self.ip_tamper_blocked.clear()
        # 切换题库 / 重启监听（界面“应用并重启监听”）同样算重置本轮：上一轮得分不再显示
        self.ip_last_scores.clear()
        self.ip_last_answers.clear()
        # 重置本轮：临时封禁与“立即交卷清空剩余次数”失效；永久封禁保持到服务端关闭
        self.ip_temp_bans.clear()
        self.ip_retest_cleared.clear()
        self.ip_reconnect_restart.clear()
        self.ip_attempt_bonus.clear()

    def start_exam(self, questions: list[dict[str, Any]], points_per_question: int) -> None:
        """开始一场新考试：清空上一轮成绩与进度，状态置为进行中。"""
        self.state.questions = list(questions)
        self.state.points_per_question = max(1, int(points_per_question))
        self.state.running = True
        self.state.has_started = True
        self.state.started_at = time.time()
        self._frozen_orders.clear()
        self.ip_attempts.clear()
        self.ip_attempt_bonus.clear()
        self.ip_tamper_blocked.clear()
        self.ip_names.clear()
        self.ip_last_scores.clear()
        self.ip_last_answers.clear()
        # 新一轮开始：临时封禁与“立即交卷清空剩余次数”清除；永久封禁（ip_permanent_bans）不清除
        self.ip_temp_bans.clear()
        self.ip_retest_cleared.clear()
        self.ip_reconnect_restart.clear()
        for s in self.sessions.values():
            s.name = ""
            s.finished = False
            s.current_index = 0
            s.correct = 0
            s.score = 0
            s.answered = 0
            s.started_at = None
            s.submitted_at = None
            s.elapsed_ms = 0
            s.attempt_counted = False
            s.extra_time_seconds = 0
            s.inherited_attempt = False
            s.timed_out = False
            s.rejected = False
            s.order = []
            s.answers = {}
            s.force_submit_authorized = False
            s.teacher_action_title = ""
            s.teacher_action_reason = ""
        self._changed()

    def stop_exam(self) -> list[tuple[str, dict[str, Any]]]:
        """结束考试：停止下发题目，并返回要主动推送给所有已连接客户端的通知。"""
        was_running = self.state.running
        self.state.running = False
        # 本轮考试结束：临时封禁到期解除（永久封禁仍保持到服务端关闭）
        self.ip_temp_bans.clear()
        self.ip_reconnect_restart.clear()
        if was_running:
            # 冻结本轮题序：结束后查看解析按考生本轮实际拿到的顺序下发；
            # 结束后的刷新/重连沿用同一顺序（而不是每次重新随机），但不会带上未作答者的新题序。
            self._frozen_orders.clear()
            for s in self.sessions.values():
                if getattr(s, "tampered", False) or s.rejected or not s.order:
                    continue
                if s.attempt_counted and len(s.order) == self.state.total:
                    self._frozen_orders[s.ip] = list(s.order)
        self._changed()
        now = time.time()
        out: list[tuple[str, dict[str, Any]]] = []
        for s in self.sessions.values():
            if not self.should_push(s):
                continue
            payload: dict[str, Any] = {"type": "exam_stopped", "message": EXAM_STOPPED}
            # 带上最新限制/状态：客户端无需再请求即可把主界面切成“考试已结束”
            payload.update(self._limits_payload(s, now))
            out.append((s.client_id, payload))
        return out

    def exam_started_notifications(self, now: float | None = None) -> list[tuple[str, dict[str, Any]]]:
        """新一轮开始：通知所有在线客户端重置界面（次数已重新计数，可再次开始）。"""
        now = time.time() if now is None else float(now)
        out: list[tuple[str, dict[str, Any]]] = []
        for s in self.sessions.values():
            if not self.should_push(s):
                continue
            payload: dict[str, Any] = {"type": "exam_started", "message": "考试已开始", "name": s.name}
            payload.update(self._limits_payload(s, now))
            out.append((s.client_id, payload))
        return out

    # ---------- 连接生命周期 ----------

    def client_connected(self, client_id: str, ip: str) -> None:
        # IP 封禁优先：被封禁的 IP 新连接只接收封禁提示，不进入列表/统计/广播
        if ip in self.ip_permanent_bans:
            self.sessions[client_id] = ClientSession(
                client_id=client_id, ip=ip, ban_kind="permanent_ban", ban_reason=self.ip_permanent_bans[ip],
            )
            self._changed()
            return
        if ip in self.ip_temp_bans:
            self.sessions[client_id] = ClientSession(
                client_id=client_id, ip=ip, ban_kind="temp_ban", ban_reason=self.ip_temp_bans[ip],
            )
            self._changed()
            return
        restart_after_kick = ip in self.ip_reconnect_restart
        if restart_after_kick:
            self.ip_reconnect_restart.discard(ip)
        # 同一 IP 正在测试时再打开第二个客户端：自动拒绝该连接（不继承进度、不参与列表/统计/广播）
        if self.active_testing_session(ip, exclude_client_id=client_id) is not None:
            self.sessions[client_id] = ClientSession(client_id=client_id, ip=ip, duplicate_rejected=True)
            self._changed()
            return
        if restart_after_kick:
            # 老师“断开连接”后原测试已立刻结束（本次已计入次数，重连不再额外扣次数、也不继承旧进度）；
            # 客户端回到主界面，由考生决定是否点击“开始答题”开启下一次测试（届时按正常流程计入下一次）。
            kick_name = self.ip_names.get(ip, "") or self.ip_known_names.get(ip, "")
            if kick_name:
                # 恢复本轮姓名缓存：客户端重连（包括重新打开页面）时无需再次输入姓名
                self.ip_names[ip] = kick_name
            self.sessions[client_id] = ClientSession(
                client_id=client_id, ip=ip, name=kick_name, restarted_after_disconnect=True,
            )
            self._changed()
            return
        # 同一 IP 在同一场考试内已经填过姓名，新连接直接沿用，避免重复输入
        session = ClientSession(client_id=client_id, ip=ip, name=self.ip_names.get(ip, ""))
        # 同一 IP 的旧连接已断开（刷新页面/断线重连）：仅当旧会话仍在答题时继承进度，
        # 已交卷/超时的旧会话不再继承，否则新连接会白拿到别人的开始时刻继续计时。
        prev: ClientSession | None = None
        for other in self.sessions.values():
            if (
                other.ip == ip
                and other.client_id != client_id
                and not other.connected
                and not other.finished
                and not other.tampered      # 被拒的篡改会话不继承任何状态，也不把计次传给重连的客户端
                and not other.rejected      # 次数用完被拒的会话同样不继承
                and not getattr(other, "duplicate_rejected", False)
                and not getattr(other, "ban_kind", "")
                and not getattr(other, "kicked_by_teacher", False)
            ):
                prev = other
        if prev is not None and self.state.running:
            session.name = session.name or prev.name
            session.attempt_counted = prev.attempt_counted
            session.started_at = prev.started_at
            session.current_index = prev.current_index
            session.correct = prev.correct
            session.score = prev.score
            session.answered = prev.answered
            session.finished = prev.finished
            session.timed_out = prev.timed_out
            session.submitted_at = prev.submitted_at
            session.elapsed_ms = prev.elapsed_ms
            session.extra_time_seconds = getattr(prev, "extra_time_seconds", 0)
            # 继承的是尚未结束的旧作答：同一页面网络重连仍继续作答；若考生重新点击“开始答题”
            # （例如退出客户端重进后重新开始），则按新一次测试重置计时并重新计次。
            session.inherited_attempt = bool(
                prev.attempt_counted or prev.started_at is not None or prev.current_index > 0 or prev.answered > 0
            )
        self.sessions[client_id] = session
        self._changed()

    def client_disconnected(self, client_id: str) -> None:
        s = self.sessions.get(client_id)
        if s is not None:
            s.connected = False
            self._changed()

    # ---------- 限制与超时 ----------

    def _expire_if_needed(self, s: ClientSession, now: float) -> dict[str, Any] | None:
        """若会话已超过本轮最长测试时间，强制标记为已结束并返回超时载荷。"""
        if not self.state.running or s.finished or s.rejected or s.started_at is None:
            return None
        limit = self.state.max_exam_minutes
        if limit <= 0:
            return None
        if now - s.started_at < limit * 60 + int(getattr(s, "extra_time_seconds", 0)):
            return None
        s.finished = True
        s.timed_out = True
        s.answered = 0
        s.correct = 0
        s.score = 0
        s.current_index = self.state.total
        s.submitted_at = now
        s.elapsed_ms = max(0, int((now - s.started_at) * 1000))
        # 超时自动结算为 0 分：同样记为最近一次完成测试的得分，重开客户端可回显
        self.ip_last_scores[s.ip] = 0
        # 本次作答超时（未交卷）：清掉该 IP 此前保存的已提交答案，避免重启客户端后仍显示上一次的答案
        self.ip_last_answers[s.ip] = dict(s.answers)
        payload: dict[str, Any] = {"type": "exam_timeout", "message": TIME_UP, "elapsed_ms": s.elapsed_ms}
        # 带上剩余次数等状态：客户端据此提示还能不能重测
        payload.update(self._limits_payload(s, now))
        return payload

    def check_timeouts(self, now: float | None = None) -> list[tuple[str, dict[str, Any]]]:
        """由定时器周期调用：把超时会话标记结束并返回要推送的通知列表。"""
        now = time.time() if now is None else float(now)
        out: list[tuple[str, dict[str, Any]]] = []
        changed = False
        for s in self.sessions.values():
            payload = self._expire_if_needed(s, now)
            if payload is not None:
                changed = True
                if s.connected:
                    out.append((s.client_id, payload))
        if changed:
            self._changed()
        return out

    @staticmethod
    def _mark_tampered(s: ClientSession) -> None:
        """把会话标记为“篡改被拒”，并清空一切作答/计次状态。

        被拒的连接可能继承了同一 IP 上一个正在答题会话的进度（attempt_counted / started_at 等），
        必须全部清掉：被拒会话绝不算一次测试，也不能把继承来的计次状态再传给之后重连的原版客户端。
        """
        s.tampered = True
        s.verified = False
        s.attempt_counted = False
        s.started_at = None
        s.finished = False
        s.timed_out = False
        s.rejected = False
        s.current_index = 0
        s.correct = 0
        s.score = 0
        s.answered = 0
        s.submitted_at = None
        s.elapsed_ms = 0
        s.order = []
        s.answers = {}
        s.extra_time_seconds = 0
        s.inherited_attempt = False

    def _reject_tampered(self, s: ClientSession) -> dict[str, Any]:
        """判定篡改：清空会话状态并返回拒绝错误；开启“禁止再次连接”时把该 IP 记入本轮封锁名单。"""
        self._mark_tampered(s)
        if self.verify_active() and self.state.block_tampered_reconnect:
            self.ip_tamper_blocked.add(s.ip)
        return self._tampered_error()

    def _count_attempt(self, s: ClientSession, now: float) -> dict[str, Any] | None:
        """客户端开始考试：检查 IP 重测次数并记录开始时刻。返回错误载荷或 None。"""
        # 防御：启用校验时，未通过 hello 哈希校验（或已被判篡改）的会话绝不能计次/开始计时
        if self.verify_active() and (s.tampered or not s.verified):
            return self._reject_tampered(s)
        if s.attempt_counted:
            return None
        used = self.ip_attempts.get(s.ip, 0)
        bonus = int(self.ip_attempt_bonus.get(s.ip, 0))
        cleared = s.ip in self.ip_retest_cleared
        limit = self.state.max_attempts_per_ip
        if cleared:
            # 老师已对该客户端执行“立即交卷”并清空本轮剩余测试次数；老师之后“设置考试次数”
            # 追加的（或扣减后的）bonus 仍决定该 IP 是否还能开始新的测试。
            available: int | None = max(0, bonus)
        elif limit <= 0:
            available = None
        else:
            available = max(0, max(0, limit - used) + bonus)
        if available is not None and available <= 0:
            s.rejected = True
            # 被拒绝的会话不算一场测试：清掉开始时刻，服务端不再为它计时
            s.attempt_counted = False
            s.started_at = None
            s.timed_out = False
            s.elapsed_ms = 0
            if cleared:
                return self._error("本轮已不能再次测试，请等待老师重新开始考试。", "retest_limit")
            return self._retest_limit_error()
        if cleared or (limit > 0 and used >= limit):
            # 基础次数已用尽（或被立即交卷清空）：直接消耗老师设置的 bonus（正数才可能走到这里）
            self.ip_attempt_bonus[s.ip] = bonus - 1
        self.ip_attempts[s.ip] = used + 1
        s.attempt_counted = True
        s.rejected = False
        s.started_at = now
        s.timed_out = False
        s.inherited_attempt = False
        # 每次新开始一次测试都重新生成题目顺序（打乱模式下每人、每次都不一样）
        self._new_order(s)
        self._mark_duplicate_sessions(s)
        return None

    def _mark_duplicate_sessions(self, s: ClientSession) -> None:
        """同一 IP 只允许一个正在测试的客户端：把该 IP 其他仍在线的空闲会话标记为重复连接。

        避免它们覆盖正在测试会话的进度/状态显示（它们再发送请求时会被拒绝并断开）。
        """
        # 同一 IP 只允许一个正在测试的客户端：把同 IP 其他仍在线的空闲会话标记为重复连接，
        # 避免它们覆盖正在测试会话的进度/状态显示（它们再发送请求时会被拒绝并断开）。
        for other in self.sessions.values():
            if other.ip != s.ip or other.client_id == s.client_id:
                continue
            if getattr(other, "duplicate_rejected", False):
                continue
            if (
                other.connected
                and not other.finished
                and not other.rejected
                and not other.timed_out
                and not getattr(other, "tampered", False)
            ):
                other.duplicate_rejected = True

    # ---------- 次数与剩余时间 ----------

    def remaining_attempts(self, ip: str) -> int | None:
        """该 IP 在本场考试中还可开始的次数；None 表示不限制。"""
        bonus = int(self.ip_attempt_bonus.get(ip, 0))
        if ip in self.ip_retest_cleared:
            # “立即交卷”会清空本轮剩余次数；老师之后通过“增加考试次数”追加的次数仍可使用
            return max(0, bonus)
        limit = self.state.max_attempts_per_ip
        if limit <= 0:
            return None
        return max(0, max(0, limit - self.ip_attempts.get(ip, 0)) + bonus)

    def _ensure_order(self, s: ClientSession) -> list[int]:
        """该考生本轮的出题顺序（state.questions 的下标）；打乱时每个人各不相同。"""
        total = self.state.total
        if len(s.order) == total:
            return s.order
        if total <= 0:
            s.order = []
        elif self.state.shuffle_questions:
            s.order = random.sample(range(total), total)
        else:
            s.order = list(range(total))
        return s.order

    def _new_order(self, s: ClientSession) -> None:
        """每次开始新一轮作答时重新生成顺序（打乱模式下每次顺序都不同）。"""
        s.order = []
        self._ensure_order(s)

    def remaining_seconds(self, s: ClientSession, now: float) -> int | None:
        """该会话本场考试的剩余秒数；None 表示不限制或尚未开始。"""
        limit = self.state.max_exam_minutes
        # 未真正开始（被拒绝/已交卷/已超时）的会话没有剩余时间，避免服务端替它空转计时
        if limit <= 0 or s.started_at is None or not s.attempt_counted:
            return None
        if s.finished or s.timed_out or s.rejected:
            return None
        remaining = s.started_at + limit * 60 + int(getattr(s, "extra_time_seconds", 0)) - now
        return max(0, int(remaining))

    def _limits_payload(self, s: ClientSession, now: float) -> dict[str, Any]:
        limit = self.state.max_attempts_per_ip
        return {
            "max_attempts": limit,
            "used_attempts": self.ip_attempts.get(s.ip, 0),
            "remaining_attempts": self.remaining_attempts(s.ip),
            "max_exam_minutes": self.state.max_exam_minutes,
            "remaining_seconds": self.remaining_seconds(s, now),
            "timed_out": s.timed_out,
            "finished": s.finished,
            "running": self.state.running,
            "show_explanation": self.state.show_explanation,
            "show_explanation_when_attempts_exhausted": self.state.show_explanation_when_attempts_exhausted,
            "prevent_screenshot": self.state.prevent_screenshot,
            "explanation_available": self._explanation_allowed(s),
            # 该 IP 本轮最近一次已完成测试（交卷/超时）的得分；尚未完成过任何测试时为 null。
            # 随握手及各限制载荷下发，客户端刷新/重新打开后仍能显示“上一轮得分”。
            "last_score": self.ip_last_scores.get(s.ip),
        }

    def _is_answering(self, s: ClientSession) -> bool:
        """该会话是否正在作答中（已计入次数且尚未交卷/超时/被拒）。"""
        return (
            self.state.running
            and s.attempt_counted
            and not s.finished
            and not s.timed_out
            and not s.rejected
        )

    def _exam_has_ended(self) -> bool:
        """本轮考试是否已经真正进行过并且当前已结束。

        服务端刚启动或尚未点过“开始考试”时 running 同样为 False，但那只是“考试未开始”，
        不能据此开放解析；只有本轮已开始过、且目前已停止（或从未开始）之后才算结束。
        """
        return self.state.has_started and not self.state.running

    def _explanation_allowed(self, s: ClientSession) -> bool:
        """统一判定该会话当前是否允许查看解析。"""
        # 被篡改并拒绝的会话不提供解析
        if getattr(s, "tampered", False):
            return False
        # 旧开关：本轮考试已经进行且已结束后允许；考试尚未开始时不允许
        if self.state.show_explanation and self._exam_has_ended():
            return True
        # 新开关：本轮已开始、尝试次数用完后且不在作答中，即使考试仍在进行也允许
        if (
            self.state.has_started
            and self.state.show_explanation_when_attempts_exhausted
            and self.remaining_attempts(s.ip) == 0
            and not self._is_answering(s)
        ):
            return True
        return False

    def _limits_message(self, s: ClientSession, now: float) -> dict[str, Any]:
        payload = {"type": "limits"}
        payload.update(self._limits_payload(s, now))
        return payload

    # ---------- 消息处理 ----------

    def handle(
        self,
        client_id: str,
        ip: str,
        message: Any,
        now: float | None = None,
    ) -> list[tuple[str, dict[str, Any]]]:
        """处理一条已解析的 JSON 消息，返回要发给客户端的 [(client_id, payload)]。"""
        now = time.time() if now is None else float(now)
        s = self.sessions.get(client_id)
        if s is None:
            if ip in self.ip_permanent_bans:
                s = ClientSession(client_id=client_id, ip=ip, ban_kind="permanent_ban", ban_reason=self.ip_permanent_bans[ip])
            elif ip in self.ip_temp_bans:
                s = ClientSession(client_id=client_id, ip=ip, ban_kind="temp_ban", ban_reason=self.ip_temp_bans[ip])
            else:
                s = ClientSession(
                    client_id=client_id,
                    ip=ip,
                    duplicate_rejected=self.active_testing_session(ip) is not None,
                )
            self.sessions[client_id] = s
        if getattr(s, "ban_kind", ""):
            return [(client_id, self.ban_notice_for_session(s))]
        if getattr(s, "duplicate_rejected", False):
            return [(client_id, self._duplicate_client_error())]
        # 同一 IP 已有另一个正在测试的会话（例如测试开始前就打开了两个标签页）：
        # 当前会话按重复连接拒绝，避免覆盖正在测试的进度显示。
        if self.active_testing_session(ip, exclude_client_id=client_id) is not None:
            s.duplicate_rejected = True
            self._changed()
            return [(client_id, self._duplicate_client_error())]

        if not isinstance(message, dict):
            return [(client_id, self._error("消息格式错误：需要 JSON 对象"))]

        mtype = message.get("type")
        if not isinstance(mtype, str):
            return [(client_id, self._error("消息缺少 type 字段"))]

        # 已被判定篡改的会话永不恢复：之后即使老师关闭完整性校验，也只返回最小拒绝错误，
        # 不再返回任何限制/业务数据（不向被判定篡改的客户端下发剩余次数等无用内容）。
        if getattr(s, "tampered", False) and mtype != "hello":
            return [(client_id, self._reject_tampered(s))]

        # 客户端完整性校验：启用后，任何未通过 hello 哈希校验的会话都不能继续（含跳过 hello 直接发请求）；
        # get_name 只是查询该 IP 是否已有姓名（不含姓名/哈希），在校验前放行
        verify = self.verify_active()
        if verify and mtype not in ("hello", "get_name"):
            if not s.verified:
                # 新连接来自本轮被封禁的 IP（且不是已被判定篡改的那条会话）：返回封禁提示
                was_blocked = bool(self.state.block_tampered_reconnect and s.ip in self.ip_tamper_blocked)
                self._reject_tampered(s)
                self._changed()
                return [(client_id, self._tamper_banned_error() if was_blocked else self._tampered_error())]

        if mtype == "get_name":
            return [(client_id, self._get_name(s))]

        if mtype == "hello":
            # 姓名先于哈希校验保存：客户端先让考生输入姓名，再上报姓名与哈希；
            # 即使随后校验失败（检测到篡改），该姓名也已记录并可在客户端列表/导出成绩中看到。
            raw_name = message.get("name")
            if isinstance(raw_name, str):
                entered = raw_name.strip()[:60]
                if entered:
                    s.name = entered
                    self.ip_names[s.ip] = entered
                    self.ip_known_names[s.ip] = entered
            if s.tampered:
                # 已被判定篡改并拒绝的会话：即使之后关闭校验、补发 hello/正确哈希也不恢复
                return [(client_id, self._reject_tampered(s))]
            if verify:
                if self.state.block_tampered_reconnect and s.ip in self.ip_tamper_blocked:
                    # 本轮已被判定篡改的 IP 重新连接：即使换回原版客户端、带正确哈希也不放行；
                    # 返回封禁提示（姓名已在上面保存，标记该会话便于后端显示）
                    self._reject_tampered(s)
                    self._changed()
                    return [(client_id, self._tamper_banned_error())]
                supplied = message.get("client_hash")
                supplied = supplied.strip().lower() if isinstance(supplied, str) else ""
                expected = self._expected_client_hash_for(message)
                # hmac.compare_digest：常量时间比较，避免计时侧信道
                if not supplied or not expected or not hmac.compare_digest(supplied, expected):
                    # 哈希不对：标记为篡改并拒绝；调用方（MainWindow）收到 code=client_tampered 后断开连接
                    err = self._reject_tampered(s)
                    self._changed()
                    return [(client_id, err)]
                s.verified = True
                s.tampered = False
            else:
                # 校验关闭：放行任何客户端；若哈希恰好正确仍记下已校验，
                # 以便老师之后重新开启校验时已连接的原版客户端不被误判。
                supplied = message.get("client_hash")
                supplied = supplied.strip().lower() if isinstance(supplied, str) else ""
                expected = self._expected_client_hash_for(message)
                if supplied and expected and hmac.compare_digest(supplied, expected):
                    if not s.tampered:
                        s.verified = True
            # 姓名随 hello 保存后立即通知后端刷新列表：考生输入完姓名（无需点击“开始答题”）就能看到
            self._changed()
            restarted_after_disconnect = bool(getattr(s, "restarted_after_disconnect", False))
            if restarted_after_disconnect:
                s.restarted_after_disconnect = False
                # 老师断开后的重连：不再额外扣次数；仅标记 restarted，让客户端清空旧进度回到主界面
            payload: dict[str, Any] = {
                "type": "handshake",
                "message": "握手成功",
                "client_ip": s.ip,
                # 同一 IP 在本场考试内已填过姓名时直接下发，客户端无需再次询问
                "name": s.name,
            }
            if restarted_after_disconnect:
                payload["restarted"] = True
            payload.update(self._limits_payload(s, now))
            return [(client_id, payload)]

        if mtype == "ping":
            return [(client_id, {"type": "pong"})]

        if mtype == "get_limits":
            return [(client_id, self._limits_message(s, now))]

        if mtype == "screenshot_attempt":
            # 客户端开启防截屏后触发截屏保护（截屏快捷键/失焦遮罩）时上报；只记录不拒绝，供老师状态栏提示
            if self.state.prevent_screenshot:
                s.screenshot_attempts += 1
                raw_method = message.get("method")
                s.last_screenshot_method = (
                    raw_method.strip()[:40] if isinstance(raw_method, str) and raw_method.strip() else "截屏操作"
                )
                self._changed()
            return []

        if mtype == "retest":
            return [(client_id, self._retest(s, now))]

        if mtype == "get_explanation":
            return [(client_id, self._explanation(s, message))]

        # 老师点击“停止考试”后的强制交卷：考试已停止且 has_started 时，客户端可带 force=true
        # 立刻提交已选答案（允许部分作答，未答按错计），由服务端结算成绩。
        force_stopped_submit = (
            mtype == "submit"
            and message.get("force") is True
            and self.state.has_started
            and not self.state.running
        )

        # 超时拦截：已超时会话的后续请求统一返回时间到；刚超时的会话立即标记并提示
        if mtype in ("get_count", "get_question", "submit"):
            if not self.state.running and not force_stopped_submit:
                return [(client_id, self._error(NOT_STARTED))]
            if not force_stopped_submit:
                if s.rejected:
                    # 已被判定次数用完的会话：不再进入题目流程
                    return [(client_id, self._retest_limit_error())]
                if s.timed_out:
                    return [(client_id, self._error(TIME_UP))]
                expired = self._expire_if_needed(s, now)
                if expired is not None:
                    self._changed()
                    return [(client_id, self._error(TIME_UP))]
                # started_at 为 None 时由 _count_attempt 负责计数与设置开始时刻

        if mtype == "get_count":
            return [(client_id, self._get_count(s, now))]

        if mtype == "get_question":
            return [(client_id, self._question_reply(s, message, now))]

        if mtype == "set_name":
            return [(client_id, self._set_name(s, message, now))]

        if mtype == "submit":
            return [(client_id, self._submit(s, message, now))]

        return [(client_id, self._error(f"未知请求类型：{mtype}"))]

    # ---------- 各请求实现 ----------

    @staticmethod
    def _error(msg: str, code: str = "") -> dict[str, Any]:
        payload: dict[str, Any] = {"type": "error", "message": msg}
        if code:
            payload["code"] = code
        return payload

    def _tampered_error(self) -> dict[str, Any]:
        return self._error(CLIENT_TAMPERED, CLIENT_TAMPERED_CODE)

    def _get_name(self, s: ClientSession) -> dict[str, Any]:
        """查询该 IP 本轮是否已填写过姓名：同一 IP 重启/刷新客户端时免重复输入。

        只回传姓名或“需要输入”，不涉及哈希；客户端确定姓名后才计算并上报姓名与哈希。
        """
        if self.verify_active():
            if s.tampered:
                return self._reject_tampered(s)
            if self.state.block_tampered_reconnect and s.ip in self.ip_tamper_blocked:
                # 本轮被封禁的 IP 重新连接：直接返回封禁提示（无需再询问姓名）
                self._reject_tampered(s)
                self._changed()
                return self._tamper_banned_error()
        saved = self.ip_names.get(s.ip, "")
        if saved:
            if not s.name:
                s.name = saved
            self._changed()
            return {"type": "name_known", "name": saved}
        return {"type": "name_required", "name": ""}

    def _tamper_banned_error(self) -> dict[str, Any]:
        """本轮已被封禁的 IP 再次连接时的错误：客户端显示“此ip因篡改客户端被封禁 / 请联系老师”。"""
        return {
            "type": "error",
            "message": IP_TAMPER_BANNED,
            "detail": IP_TAMPER_BANNED_DETAIL,
            "code": IP_TAMPER_BANNED_CODE,
        }

    def _duplicate_client_error(self) -> dict[str, Any]:
        """同一 IP 已有客户端正在测试：拒绝第二个客户端连接（客户端据此显示提示并停止重连）。"""
        return self._error(DUPLICATE_CLIENT, DUPLICATE_CLIENT_CODE)

    # ---------- 老师右键客户端操作：断开 / 立即交卷 / 临时封禁 / 永久封禁 / 发送消息 ----------

    def _ban_notice_payload(self, action: str, reason: str) -> dict[str, Any]:
        if action == "permanent_ban":
            return {
                "type": "server_notice",
                "action": "ban_forever",
                "title": "你已被限制连接",
                "reason": reason,
                "detail": f"原因：{reason}\n请联系老师。如果老师已经解除限制，可以点击“尝试重连”。",
            }
        return {
            "type": "server_notice",
            "action": "temp_ban",
            "title": "你已被暂时限制连接",
            "reason": reason,
            "detail": f"原因：{reason}\n本轮考试结束前无法进入答题。如果老师已经解除限制，可以点击“尝试重连”。",
        }

    def ban_notice_for_session(self, s: ClientSession) -> dict[str, Any]:
        """被封禁 IP 的连接被拒绝时下发的提示（客户端显示封禁界面后停止重连）。"""
        action = "permanent_ban" if getattr(s, "ban_kind", "") == "permanent_ban" else "temp_ban"
        reason = getattr(s, "ban_reason", "") or (
            DEFAULT_PERMANENT_BAN_REASON if action == "permanent_ban" else DEFAULT_TEMP_BAN_REASON
        )
        return self._ban_notice_payload(action, reason)

    def teacher_disconnect_payload(self, reason: str = "") -> dict[str, Any]:
        """老师右键“断开连接”：返回给客户端的提示（调用方随后断开该连接）。"""
        clean = reason.strip() if isinstance(reason, str) else ""
        clean = clean or DEFAULT_DISCONNECT_REASON
        return {
            "type": "server_notice",
            "action": "disconnect",
            "title": "老师已断开连接",
            "reason": clean,
            "detail": f"原因：{clean}\n你可以点击“重新连接”重新开始测试，或联系老师。",
        }

    def teacher_disconnect(self, client_id: str, reason: str = "") -> dict[str, Any] | None:
        """老师右键“断开连接”：当前正在进行的测试立即结束（本次已计入次数，不再退回、重连也不额外扣）。"""
        s = self.sessions.get(client_id)
        if s is None:
            return None
        if s.name:
            self.ip_known_names[s.ip] = s.name
        s.kicked_by_teacher = True
        self.ip_reconnect_restart.add(s.ip)
        self._changed()
        return self.teacher_disconnect_payload(reason)

    def teacher_force_submit(self, client_id: str, reason: str = "") -> dict[str, Any] | None:
        """老师右键“立即交卷”：清空该 IP 本轮剩余测试次数，并要求客户端立刻提交答案结算。

        正在作答的在线会话会收到 teacher_force_submit 指令，客户端随即便携 force=true 提交已选答案；
        服务端在 _submit 中结算并把结果与提示交给客户端显示。
        """
        s = self.sessions.get(client_id)
        if s is None:
            return None
        clean = reason.strip() if isinstance(reason, str) else ""
        clean = clean or DEFAULT_SUBMIT_REASON
        self.ip_retest_cleared.add(s.ip)
        self.ip_attempt_bonus.pop(s.ip, None)
        title = "老师已要求立即交卷"
        if (
            s.connected
            and s.attempt_counted
            and s.started_at is not None
            and not s.finished
            and not s.rejected
            and not getattr(s, "tampered", False)
            and not getattr(s, "ban_kind", "")
        ):
            s.force_submit_authorized = True
            s.teacher_action_title = title
            s.teacher_action_reason = clean
            self._changed()
            return {"type": "teacher_force_submit", "title": title, "reason": clean}
        if s.finished:
            detail = f"原因：{clean}\n你的答卷已经提交，本次成绩 {s.score} 分。请联系老师。"
        elif not s.connected:
            detail = f"原因：{clean}\n客户端当前未连接，请在重新连接后联系老师。"
        else:
            detail = f"原因：{clean}\n你还没有开始答题，本次无需交卷。请联系老师。"
        return {"type": "server_notice", "action": "force_submit", "title": title, "reason": clean, "detail": detail}

    def teacher_ban_ip(self, client_id: str, reason: str = "", permanent: bool = False) -> dict[str, Any] | None:
        """老师右键临时/永久封禁该客户端 IP：返回给客户端的提示；当前连接由调用方发送提示后断开。"""
        s = self.sessions.get(client_id)
        if s is None:
            return None
        clean = reason.strip() if isinstance(reason, str) else ""
        clean = clean or (DEFAULT_PERMANENT_BAN_REASON if permanent else DEFAULT_TEMP_BAN_REASON)
        ip = s.ip
        # 封禁即结束该会话当前测试：下次解除封禁后的重连直接回到主界面（不继承旧进度、不额外扣次数）
        s.kicked_by_teacher = True
        self.ip_reconnect_restart.add(ip)
        if permanent:
            self.ip_permanent_bans[ip] = clean
            self.ip_temp_bans.pop(ip, None)
            return self._ban_notice_payload("permanent_ban", clean)
        if ip in self.ip_permanent_bans:
            return self._ban_notice_payload("permanent_ban", self.ip_permanent_bans[ip])
        self.ip_temp_bans[ip] = clean
        return self._ban_notice_payload("temp_ban", clean)

    def teacher_unban_ip(self, client_id: str, permanent: bool = False) -> str | None:
        """老师解除该客户端 IP 的临时/永久封禁；返回解除的类型（"temp_ban"/"permanent_ban"）或 None。"""
        s = self.sessions.get(client_id)
        if s is None:
            return None
        if permanent:
            if self.ip_permanent_bans.pop(s.ip, None) is not None:
                return "permanent_ban"
            return None
        if self.ip_temp_bans.pop(s.ip, None) is not None:
            return "temp_ban"
        return None

    def teacher_add_attempts(self, client_id: str, count: int = 1) -> bool:
        """老师右键“设置考试次数”：按当前剩余次数为基准，正数增加、负数减少可测试次数。"""
        s = self.sessions.get(client_id)
        if s is None:
            return False
        try:
            n = max(-999, min(999, int(count)))
        except (TypeError, ValueError):
            n = 0
        if n == 0:
            return True
        if s.ip in self.ip_retest_cleared:
            base = 0
        else:
            limit = self.state.max_attempts_per_ip
            if limit <= 0:
                # 不限次数：没有可增减的剩余次数
                return True
            base = max(0, limit - self.ip_attempts.get(s.ip, 0))
        bonus = int(self.ip_attempt_bonus.get(s.ip, 0))
        current = max(0, base + bonus)
        desired = max(0, current + n)
        # 以“当前剩余次数 + 设置值”得出新的剩余次数：允许 bonus 为负（减少次数）
        self.ip_attempt_bonus[s.ip] = desired - base
        if not s.finished and not s.timed_out:
            remaining = self.remaining_attempts(s.ip)
            if remaining is None or remaining > 0:
                s.rejected = False
        self._changed()
        return True

    def teacher_add_time(self, client_id: str, minutes: int = 1, now: float | None = None) -> bool:
        """老师右键“设置剩余时间”：正数增加、负数减少该客户端当前作答的剩余时间。"""
        s = self.sessions.get(client_id)
        if s is None:
            return False
        try:
            n = max(-1440, min(1440, int(minutes)))
        except (TypeError, ValueError):
            n = 0
        if n == 0:
            return True
        limit = self.state.max_exam_minutes
        active = bool(
            limit > 0
            and s.started_at is not None
            and s.attempt_counted
            and not s.finished
            and not s.timed_out
            and not s.rejected
        )
        if active:
            # 以当前剩余时间为基准增加/减少（减少时最低到 0，不把负数无限带入后续计算）
            current = self.remaining_seconds(s, time.time() if now is None else float(now)) or 0
            desired = max(0, int(current) + n * 60)
            base_deadline = s.started_at + limit * 60
            now_t = time.time() if now is None else float(now)
            s.extra_time_seconds = int(desired + now_t - base_deadline)
        else:
            # 尚未开始/已结束/不限时：保存为非负的额外时长（减少对未开始的作答无意义，最低为 0）
            s.extra_time_seconds = max(0, int(getattr(s, "extra_time_seconds", 0)) + n * 60)
        self._changed()
        return True

    def teacher_message_payload(self, client_id: str, information: str) -> dict[str, Any] | None:
        """老师右键“发送消息”：返回给指定客户端的消息载荷；空消息返回 None。"""
        if self.sessions.get(client_id) is None:
            return None
        text = information.strip() if isinstance(information, str) else ""
        if not text:
            return None
        return {"type": "server_message", "information": text}

    def _retest_limit_error(self) -> dict[str, Any]:
        return self._error(
            "本轮测试次数已用完，无法再次开始。请等待老师重新开始考试。",
            "retest_limit",
        )

    def _set_name(self, s: ClientSession, message: dict[str, Any], now: float) -> dict[str, Any]:
        raw = message.get("name")
        name = raw.strip() if isinstance(raw, str) else ""
        if not name:
            return self._error("姓名不能为空")
        s.name = name[:60]
        # 记录本场考试该 IP 的姓名：同一场考试内不再重复询问
        self.ip_names[s.ip] = s.name
        self.ip_known_names[s.ip] = s.name
        # 客户端点击“开始答题/重新测试”表示要开始新的一次测试：
        # - 已交卷/超时：清掉结束状态后重新计次；
        # - 退出客户端重进后继承了上次未结束的作答（inherited_attempt）：按新一次测试重新计次并重置计时，
        #   不能沿用上次剩下的考试时间；同一页面普通网络重连不带 new_attempt，仍继续原测试。
        if (
            message.get("new_attempt")
            and self.state.running
            and (s.finished or s.timed_out or getattr(s, "inherited_attempt", False))
        ):
            remaining = self.remaining_attempts(s.ip)
            if remaining is not None and remaining <= 0:
                # 次数已用完：保留上一轮成绩，直接返回上限错误
                s.rejected = True
                self._changed()
                return self._retest_limit_error()
            self._reset_round(s)
        if self.state.running and not s.finished:
            expired = self._expire_if_needed(s, now)
            if expired is not None:
                self._changed()
                return self._error(TIME_UP)
            # beginExam 先发 set_name：从这里开始计入测试次数并开始计时
            err = self._count_attempt(s, now)
            if err is not None:
                self._changed()
                return err
        self._changed()
        payload: dict[str, Any] = {"type": "name_ack", "name": s.name}
        payload.update(self._limits_payload(s, now))
        return payload

    @staticmethod
    def _reset_round(s: ClientSession) -> None:
        """清空该会话一轮的作答结果与计时，使其可以重新开始。"""
        s.finished = False
        s.timed_out = False
        s.rejected = False
        s.current_index = 0
        s.correct = 0
        s.score = 0
        s.answered = 0
        s.submitted_at = None
        s.elapsed_ms = 0
        s.attempt_counted = False
        s.started_at = None
        s.order = []
        s.answers = {}

    def _retest(self, s: ClientSession, now: float) -> dict[str, Any]:
        """同一连接重新测试：清空本轮作答状态，并重新计入一次测试次数。"""
        if not self.state.running:
            return self._error(NOT_STARTED)
        # 重测视为一次新的测试：清空进度（含超时/交卷的结束状态）后重新计数
        self._reset_round(s)
        err = self._count_attempt(s, now)
        if err is not None:
            self._changed()
            return err
        self._changed()
        payload: dict[str, Any] = {
            "type": "retest_ack",
            "name": s.name,
            "total": self.state.total,
        }
        payload.update(self._limits_payload(s, now))
        return payload

    def _get_count(self, s: ClientSession, now: float) -> dict[str, Any]:
        if not s.finished:
            err = self._count_attempt(s, now)
            if err is not None:
                return err
        payload: dict[str, Any] = {
            "type": "question_count",
            "total": self.state.total,
        }
        payload.update(self._limits_payload(s, now))
        return payload

    def _question_reply(self, s: ClientSession, message: dict[str, Any], now: float) -> dict[str, Any]:
        if s.finished:
            return self._error(TIME_UP if s.timed_out else "答案已提交，请勿重复提交")
        total = self.state.total
        if total == 0:
            return self._error("当前没有可用题目")
        raw_index = message.get("index", 1)
        if isinstance(raw_index, bool) or not isinstance(raw_index, int):
            return self._error("index 必须是整数")
        if raw_index < 1 or raw_index > total:
            return self._error(f"题目序号超出范围：应为 1..{total}")
        err = self._count_attempt(s, now)
        if err is not None:
            self._changed()
            return err
        self._ensure_order(s)
        # 第 raw_index 道题在该考生本轮顺序里的真实题目（打乱时每人不同）
        q = self.state.questions[s.order[raw_index - 1]]
        # 进度只增不减，避免回看/重复请求把进度改小
        s.current_index = max(s.current_index, raw_index)
        self._changed()
        payload: dict[str, Any] = {
            "type": "question",
            "index": raw_index,
            "total": total,
            "question": public_question(q),
        }
        payload.update(self._limits_payload(s, now))
        return payload

    def _submit(self, s: ClientSession, message: dict[str, Any], now: float) -> dict[str, Any]:
        total = self.state.total
        teacher_authorized = bool(getattr(s, "force_submit_authorized", False))
        force = message.get("force") is True and (
            (self.state.has_started and not self.state.running) or teacher_authorized
        )
        if not self.state.running and not force:
            return self._error(NOT_STARTED)
        if s.finished:
            return self._error("答案已提交，请勿重复提交")
        if force:
            if s.rejected:
                return self._retest_limit_error()
            if not s.attempt_counted or s.started_at is None:
                return self._error("当前没有正在进行的作答，无需提交")
        answers = message.get("answers")
        if answers is None and force:
            answers = []
        if not isinstance(answers, list):
            return self._error("answers 必须是数组")
        answered: dict[Any, str] = {}
        used: set[Any] = set()
        if force:
            # 老师停止考试时的自动交卷：允许部分作答甚至空作答；
            # 只采纳合法且非空的已选答案，未作答/非法项按未作答（错误）处理。
            for item in answers:
                if not isinstance(item, dict) or "id" not in item:
                    continue
                qid = item["id"]
                if isinstance(qid, bool) or not isinstance(qid, (int, str)):
                    continue
                key = self.state.index_of(qid)
                if key < 0 or key in used:
                    continue
                used.add(key)
                raw = item.get("answer", "")
                val = raw.strip() if isinstance(raw, str) else ""
                if val:
                    answered[qid] = val
        else:
            if not answers:
                return self._error("提交内容为空：answers 数组不能为空")
            if len(answers) != total:
                return self._error(f"提交的答案数量应为 {total} 题，实际收到 {len(answers)} 题")
            for item in answers:
                if not isinstance(item, dict) or "id" not in item:
                    return self._error("answers 中每一项都必须是包含 id 和 answer 的对象")
                qid = item["id"]
                if isinstance(qid, bool) or not isinstance(qid, (int, str)):
                    return self._error(f"答案中的题目编号不合法：{qid!r}")
                if self.state.index_of(qid) < 0:
                    return self._error(f"答案中包含未知的题目编号：{qid!r}")
                key = self.state.index_of(qid)
                if key in used:
                    return self._error(f"题目编号重复：{qid!r}")
                used.add(key)
                raw = item.get("answer", "")
                answered[qid] = raw.strip() if isinstance(raw, str) else ""
            if len(used) != total:
                return self._error(f"提交的答案应覆盖全部 {total} 题")

        correct = 0
        for q in self.state.questions:
            if answered.get(q["id"], "") == q["answer"]:
                correct += 1

        err = self._count_attempt(s, now)
        if err is not None:
            self._changed()
            return err
        s.finished = True
        s.timed_out = False
        s.answers = answered
        s.correct = correct
        s.answered = len(answered) if force else total
        s.score = correct * self.state.points_per_question
        s.current_index = total
        s.submitted_at = now
        s.elapsed_ms = self._elapsed_ms(message, s, now)
        teacher_title = getattr(s, "teacher_action_title", "") or "老师已要求立即交卷"
        teacher_reason = getattr(s, "teacher_action_reason", "") or DEFAULT_SUBMIT_REASON
        if teacher_authorized:
            # 老师“立即交卷”已结算：清空授权与提示字段（剩余次数已在 teacher_force_submit 中清空）
            s.force_submit_authorized = False
            s.teacher_action_title = ""
            s.teacher_action_reason = ""
            self.ip_retest_cleared.add(s.ip)
            self.ip_attempt_bonus.pop(s.ip, None)
        # 记录该 IP 本轮最近一次完成测试的得分：之后刷新或重新打开客户端，握手即可回显“上一轮得分”
        self.ip_last_scores[s.ip] = s.score
        # 保存该 IP 本轮最近一次交卷的答案：之后重启/刷新客户端（本地无作答记录）查看解析仍显示“你的答案”
        self.ip_last_answers[s.ip] = dict(answered)
        self._changed()

        payload: dict[str, Any] = {
            "type": "result",
            "score": s.score,
            "correct": correct,
            "total": total,
            "points_per_question": self.state.points_per_question,
            "name": s.name,
            "ip": s.ip,
            "elapsed_ms": s.elapsed_ms,
            "message": "测试结束",
        }
        if force:
            payload["forced"] = True
        if teacher_authorized:
            payload["teacher_title"] = teacher_title
            payload["teacher_action"] = "force_submit"
            payload["teacher_detail"] = (
                f"原因：{teacher_reason}\n你的答卷已提交，本次成绩 {s.score} 分。请联系老师了解后续安排。"
            )
        payload.update(self._limits_payload(s, now))
        return payload

    def _explanation(self, s: ClientSession, message: dict[str, Any]) -> dict[str, Any]:
        """考试结束后查看解析：题目、考生答案、正确答案与解析。"""
        if not self._explanation_allowed(s):
            if getattr(s, "tampered", False):
                return self._error("当前连接不可查看解析")
            if not self.state.show_explanation and not self.state.show_explanation_when_attempts_exhausted:
                return self._error("老师未开启解析")
            if not self.state.has_started:
                # 关键修复：服务端刚启动 / 题库刚加载 / 本轮尚未点“开始考试”时，
                # 不能因为 running=False 就当成“考试已结束”而提供解析
                return self._error("考试未开始，暂不能查看解析")
            if (
                self.state.show_explanation_when_attempts_exhausted
                and self.remaining_attempts(s.ip) != 0
                and not (self.state.show_explanation and self._exam_has_ended())
            ):
                return self._error("测试次数尚未用完，暂不能查看解析")
            if self.state.running:
                return self._error("考试进行中，结束后才能查看解析")
            return self._error("老师未开启解析")
        # 当前会话是否参加了这一轮（已开始/已作答/已交卷）。老师开始新一轮后未点击“开始答题”的
        # 客户端仍可能残留上一轮本地的 lastAnswers，这些旧答案绝不能当作本轮作答展示。
        participated = bool(
            s.finished
            or s.attempt_counted
            or s.started_at is not None
            or s.current_index > 0
            or s.answered > 0
        )
        answered: dict[Any, str] = {}
        if s.finished:
            # 本轮已交卷/超时：以服务端记录的已提交答案为权威（即使为空也不回退到客户端上报或旧尝试）
            answered.update(s.answers)
        elif participated:
            # 本轮已开始但尚未交卷（如老师直接停止）：采用客户端随请求上报的本轮作答
            raw = message.get("answers")
            if isinstance(raw, list):
                by_id = {q["id"]: q for q in self.state.questions}
                for item in raw:
                    if not isinstance(item, dict) or "id" not in item:
                        continue
                    qid = item["id"]
                    if isinstance(qid, bool) or qid not in by_id:
                        continue
                    val = item.get("answer", "")
                    answered[qid] = val.strip() if isinstance(val, str) else ""
        elif self.ip_last_answers.get(s.ip):
            # 本轮参加者交卷后重启/刷新客户端（新会话未开始新作答）：用该 IP 本轮最近一次提交的答案
            answered.update(self.ip_last_answers.get(s.ip) or {})
        frozen = self._frozen_orders.get(s.ip)
        if frozen is not None and len(frozen) == self.state.total:
            # 本轮结束前实际拿到的题序：刷新/重连后仍按同一顺序展示解析，不再随机新顺序
            s.order = list(frozen)
        else:
            self._ensure_order(s)
            if self._exam_has_ended():
                # 本轮已结束：第一次查看解析时把该 IP 的题序一并冻结，之后刷新/重连保持一致
                self._frozen_orders[s.ip] = list(s.order)
        items: list[dict[str, Any]] = []
        for pos, qidx in enumerate(s.order, start=1):
            if qidx < 0 or qidx >= len(self.state.questions):
                continue
            q = self.state.questions[qidx]
            data = explanation_question(q)
            your = answered.get(q["id"], "")
            items.append(
                {
                    "id": data["id"],
                    "index": pos,
                    "question": data["question"],
                    "options": data["options"],
                    "your_answer": your,
                    "answer": data["answer"],
                    "explanation": data["explanation"],
                    "correct": your == data["answer"],
                }
            )
        return {"type": "explanation", "total": len(items), "items": items}

    @staticmethod
    def _elapsed_ms(message: dict[str, Any], s: ClientSession, now: float) -> int:
        raw = message.get("elapsed_ms")
        if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw >= 0:
            return int(raw)
        if s.started_at is not None:
            return max(0, int((now - s.started_at) * 1000))
        return 0
