# -*- coding: utf-8 -*-
"""抖音私信「推送通道」：用 WS 长连接代替轮询。

为什么必须换
------------
``get_message_by_init``(2043) 一次返回 45 个会话 + 627 条消息 ≈ **3.0 MB**
（实测 3,055,195 B，请求体只有 150 B）。按 30 秒一轮算就是
**120 次/小时、350 MB/小时、8.4 GB/天/账号**，而且服务端不压缩
（``accept-encoding: gzip`` 前后字节完全一致）。这条腿不可能靠"调频率"救回来。

真实客户端怎么做
----------------
抓包 ``tools/out/douyin_im_capture-latest.json`` 显示页面开着一条
``wss://frontier-im.douyin.com/ws/v2``，**只收增量**：

* 二进制帧 ≈ 1.1 KB，``message_type=50001`` 的"会话通知"，带
  ``conversation_id`` / ``conversation_type`` / ``read_index`` / ``read_badge_count``；
* 文本帧 ``hi`` ↔ ``hi`` 就是心跳；
* ``access_key`` 在两次独立抓包里完全相同 → 应用级静态参数，不需要换票据。

所以这里只做一件事：**把"哪个会话变了"这件事，1.1 KB 地推给我们**。
拿到会话 ID 之后由上层只拉那一个会话的增量（301），不再整包重下。

设计要点
--------
* 任何异常都不抛出到调用方：连不上就标记 ``down``，上层自动退回轮询。
* 断线指数退避重连（5s → 300s），重连后靠 30 分钟一次的全量同步兜底对账。
* 心跳 20 秒；连续 3 次没收到 ``hi`` 回显即判定假连接，主动重连。
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from loguru import logger

import douyin_im_api as api

WS_URL = "wss://frontier-im.douyin.com/ws/v2"
# 2026-11-29 两次独立抓包（12:45 / 12:47）完全一致 → 应用级静态参数。
ACCESS_KEY = "d8d5b06c636b0dcb456287919621e788"
AID = 2906
FPID = 9
VERSION_CODE = 360000
HEARTBEAT_SECONDS = 20.0
HEARTBEAT_MISS_LIMIT = 3
RECONNECT_MIN = 5.0
RECONNECT_MAX = 300.0
NOTICE_TYPE = 50001
# 同一条通知会成对到达（command_type 14 + 1），2 秒内同一会话只算一次。
DEBOUNCE_SECONDS = 2.0


def build_ws_url(self_id: str) -> str:
    return (
        f"{WS_URL}?aid={AID}&fpid={FPID}&device_id={self_id}"
        f"&access_key={ACCESS_KEY}&device_platform=douyin_pc"
        f"&version_code={VERSION_CODE}"
    )


def decode_notice(raw: bytes) -> dict | None:
    """从任意一层嵌套里找出 50001 会话通知并解出 JSON 内容。

    不写死路径（抓包里是 ``/8/6/500/5``）：字段嵌套随版本会变，按特征找更稳。
    判定条件三条同时成立——``field6 == 50001``、``field8`` 能解析成 JSON、
    JSON 里有 ``conversation_id``。
    """
    if not raw:
        return None

    def as_notice(blob: bytes) -> dict | None:
        try:
            fields = api._pb_fields(blob)
        except ValueError:
            return None
        try:
            kind = int(api._first(fields, 6, 0) or 0)
        except (TypeError, ValueError):
            return None
        if kind != NOTICE_TYPE:
            return None
        content = api._first(fields, 8, b"")
        if not content:
            return None
        try:
            data = json.loads(content.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        if not isinstance(data, dict) or not data.get("conversation_id"):
            return None
        return data

    def walk(blob: bytes, depth: int) -> dict | None:
        if depth > 6:
            return None
        found = as_notice(blob)
        if found:
            return found
        try:
            fields = api._pb_fields(blob)
        except ValueError:
            return None
        for _name, _wire, value in fields:
            if isinstance(value, bytes) and len(value) >= 16:
                found = walk(value, depth + 1)
                if found:
                    return found
        return None

    try:
        return walk(raw, 0)
    except RecursionError:
        return None


class PushLane:
    """单个账号的推送长连接。线程自愈，不向调用方抛异常。"""

    def __init__(self, account: dict):
        self.account = dict(account or {})
        self.account_id = int(self.account.get("id") or 0)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._pending: set[str] = set()
        self._debounce: dict[str, float] = {}
        self._state: dict[str, Any] = {
            "connected": False,
            "reconnects": 0,
            "frames": 0,
            "notices": 0,
            "pongs": 0,
            "connected_at": "",
            "last_frame_at": "",
            "last_notice_at": "",
            "error": "",
            "since": "",
            "url": "",
        }

    # ---- 生命周期 -----------------------------------------------------
    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._started_mono = time.monotonic()
            self._thread = threading.Thread(
                target=self._run, name=f"dm-ws-{self.account_id}", daemon=True,
            )
            self._thread.start()

    def grace_left(self, seconds: float = 30.0) -> float:
        """刚拉起时的握手宽限期。

        连接握手要 200ms 左右，主循环如果在这个瞬间判"没连上"就会白跑一次
        3 MB 整包。宽限期内只等，不下结论。
        """
        if self.connected:
            return 0.0
        started = float(getattr(self, "_started_mono", 0.0) or 0.0)
        if not started:
            return 0.0
        return max(0.0, seconds - (time.monotonic() - started))

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    @property
    def alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    @property
    def connected(self) -> bool:
        return bool(self._state.get("connected"))

    def state(self) -> dict:
        payload = dict(self._state)
        payload["accountId"] = self.account_id
        payload["healthy"] = self.connected
        return payload

    # ---- 事件接口 -----------------------------------------------------
    def take_pending(self) -> set[str]:
        with self._lock:
            pending = set(self._pending)
            self._pending.clear()
        return pending

    def wait(self, timeout: float) -> bool:
        """等到有会话变化或超时；返回是否真的等到了事件。"""
        self._wake.wait(max(0.5, float(timeout)))
        self._wake.clear()
        with self._lock:
            return bool(self._pending)

    # ---- 内部 ---------------------------------------------------------
    def _note(self, conversation_id: str) -> None:
        now = time.monotonic()
        with self._lock:
            last = self._debounce.get(conversation_id) or 0.0
            if now - last < DEBOUNCE_SECONDS:
                return
            self._debounce[conversation_id] = now
            if len(self._debounce) > 500:
                cutoff = now - 60
                self._debounce = {
                    key: stamp for key, stamp in self._debounce.items() if stamp > cutoff
                }
            self._pending.add(conversation_id)
            self._state["notices"] = int(self._state.get("notices") or 0) + 1
            self._state["last_notice_at"] = time.strftime("%H:%M:%S")
        self._wake.set()

    def _self_id(self) -> str:
        try:
            from douyin_im_read import self_id_for

            return str(self_id_for(self.account) or "")
        except Exception:
            return ""

    def _ws_headers(self) -> tuple[list[str], str]:
        from douyin_im_direct import _env_for, _read_cookies

        cookie = _read_cookies(self.account)
        env = _env_for(self.account)
        user_agent = str(env.get("ua") or api.DEFAULT_USER_AGENT)
        return [
            f"cookie: {cookie}",
            f"user-agent: {user_agent}",
            "origin: https://creator.douyin.com",
            "referer: https://creator.douyin.com/creator-micro/data/following/chat",
        ], user_agent

    def _run(self) -> None:
        import websocket

        backoff = RECONNECT_MIN
        self._state["since"] = time.strftime("%Y-%m-%d %H:%M:%S")
        while not self._stop.is_set():
            self_id = self._self_id()
            if not self_id:
                # 还没拿到 self_id：等一次 HTTP 轮把它写进缓存（最多 30 秒重试）。
                self._state["error"] = "等待 self_id"
                self._stop.wait(30)
                continue
            url = build_ws_url(self_id)
            self._state["url"] = url.replace(ACCESS_KEY, ACCESS_KEY[:6] + "***")
            ws = None
            try:
                headers, _ua = self._ws_headers()
                ws = websocket.create_connection(url, timeout=15, header=headers)
                ws.settimeout(5)
                self._state.update({
                    "connected": True, "error": "",
                    "connected_at": time.strftime("%H:%M:%S"),
                })
                logger.info("抖音推送通道已连接 账号={}", self.account.get("userName"))
                backoff = RECONNECT_MIN
                self._pump(websocket, ws)
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"[:200]
                if self._state.get("connected"):
                    logger.warning(
                        "抖音推送通道断开 账号={} 原因={}",
                        self.account.get("userName"), message,
                    )
                self._state.update({"connected": False, "error": message})
            finally:
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass
                with self._lock:
                    self._state["connected"] = False
            if self._stop.is_set():
                break
            self._state["reconnects"] = int(self._state.get("reconnects") or 0) + 1
            self._stop.wait(backoff)
            backoff = min(RECONNECT_MAX, backoff * 2)
        self._state["connected"] = False

    def _pump(self, websocket, ws) -> None:
        last_send = 0.0
        last_pong = time.monotonic()
        while not self._stop.is_set():
            now = time.monotonic()
            if now - last_send >= HEARTBEAT_SECONDS:
                ws.send("hi")
                last_send = now
                if now - last_pong > HEARTBEAT_SECONDS * HEARTBEAT_MISS_LIMIT:
                    raise RuntimeError("心跳超时（多次未收到回显）")
            try:
                opcode, data = ws.recv_data()
            except Exception as exc:
                if "timed out" in str(exc).lower():
                    continue
                raise
            if not data:
                continue
            if opcode == websocket.ABNF.OPCODE_TEXT:
                if data[:2] == b"hi":
                    last_pong = time.monotonic()
                    self._state["pongs"] = int(self._state.get("pongs") or 0) + 1
                continue
            if opcode != websocket.ABNF.OPCODE_BINARY:
                continue
            self._state["frames"] = int(self._state.get("frames") or 0) + 1
            self._state["last_frame_at"] = time.strftime("%H:%M:%S")
            notice = decode_notice(bytes(data))
            if notice:
                conversation_id = str(notice.get("conversation_id") or "")
                if conversation_id:
                    self._note(conversation_id)


# ---------------------------------------------------------------- 管理器

_LANES: dict[int, PushLane] = {}
_LOCK = threading.Lock()


def lane_for(account: dict) -> PushLane:
    account_id = int((account or {}).get("id") or 0)
    with _LOCK:
        lane = _LANES.get(account_id)
        if lane is None:
            lane = PushLane(account)
            _LANES[account_id] = lane
        else:
            lane.account = dict(account or {})
    return lane


def ensure_started(accounts: list[dict]) -> list[PushLane]:
    """为当前活跃账号拉起推送（幂等，线程死了会重建）。"""
    active = {int((account or {}).get("id") or 0) for account in accounts or []}
    with _LOCK:
        stale_keys = [key for key in _LANES if key not in active]
    # 账号被暂停/删除后不该继续挂着长连接
    for key in stale_keys:
        with _LOCK:
            lane = _LANES.pop(key, None)
        if lane is not None:
            lane.stop()
    lanes = []
    for account in accounts or []:
        lane = lane_for(account)
        if not lane.alive:
            lane.stop()
            lane.start()
        lanes.append(lane)
    return lanes


def healthy(account: dict) -> bool:
    lane = _LANES.get(int((account or {}).get("id") or 0))
    return bool(lane and lane.connected)


def ready(account: dict) -> bool:
    """有 self_id 才可能连上；没有就得先跑一次 HTTP 把它拿回来。"""
    try:
        from douyin_im_read import self_id_for

        return bool(self_id_for(account))
    except Exception:
        return False


def stop_all() -> None:
    with _LOCK:
        lanes = list(_LANES.values())
        _LANES.clear()
    for lane in lanes:
        lane.stop()


def state() -> dict:
    with _LOCK:
        items = [lane.state() for lane in _LANES.values()]
    return {
        "lanes": items,
        "connected": sum(1 for item in items if item.get("connected")),
        "total": len(items),
    }
