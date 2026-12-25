"""Mail history payloads read from the Mail database.

This module never imports server.py. The dashboard passes in how to open the
database and which project to show, so one place decides what may be read.
"""

from __future__ import annotations

import functools
import json
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone

try:
    from dashboard import agent_card
except ModuleNotFoundError:  # direct `python dashboard/server.py`
    import agent_card


@functools.lru_cache(maxsize=16384)
def _iso_to_epoch(s: str | None) -> int:
    if not s:
        return 0
    try:
        s = s.replace("T", " ").split("+")[0].strip()
        if "." in s:
            s = s.split(".")[0]
        if len(s) == 19 and s[4] == s[7] == "-" and s[10] == " " and s[13] == s[16] == ":":
            dt = datetime.fromisoformat(s)
        else:
            dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
        return int(dt.replace(tzinfo=timezone.utc).timestamp())
    except Exception:
        return 0


# --------------------------------------------------------------------------- #
# Edge messages — network view で edge クリック時の thread side-drawer 用。
#   2 agents (a, b) 間で project_id 一致の messages を双方向に列挙。
#   recipient 側は message_recipients 経由なので 1 message に複数 recipient
#   ある場合は DISTINCT で重複排除しつつ「a と b が含まれる」 message を返す。
# --------------------------------------------------------------------------- #
_EDGE_QUALIFIED_NAME_RE = re.compile(r"[A-Za-z0-9_.\-]+@[A-Za-z0-9_.\-]+")


def _edge_agent_name_valid(name: str, valid) -> bool:
    # Local Mail keeps a remote counterpart as "Name@peer-label". The edge
    # drawer needs those names to read both directions from the local DB, but
    # this relaxation stays local to /api/edge-messages.
    return valid(name) or (len(name) <= 128 and _EDGE_QUALIFIED_NAME_RE.fullmatch(name) is not None)


def edge_messages_payload(a: str, b: str, limit: int = 60, *, oldest: bool = False,
                          read_db, get_project_key, valid) -> dict:
    if not a or not b:
        return {"ok": False, "error": "a and b required"}
    if not (_edge_agent_name_valid(a, valid) and _edge_agent_name_valid(b, valid)):
        return {"ok": False, "error": "invalid agent name"}
    project_key = get_project_key()
    if not project_key:
        return {"ok": False, "error": "AGENTSTACK_PROJECT_KEY or AGENTSTACK_VAULT is not configured"}
    try:
        with read_db() as con:
            con.row_factory = sqlite3.Row
            cur = con.cursor()
            # Keep instance identity and message/agent rows in one read snapshot.
            if not con.in_transaction:  # instance scope already opened one in _db()
                cur.execute("BEGIN")
            mail_instance_id = None
            if cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'mail_instances'"
            ).fetchone():
                instance = cur.execute(
                    "SELECT instance_id FROM mail_instances WHERE id = 1"
                ).fetchone()
                if (instance is not None and isinstance(instance[0], str)
                        and re.fullmatch(
                            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                            instance[0], re.IGNORECASE)):
                    mail_instance_id = instance[0]
            cur.execute(
                f"""
                SELECT m.id, m.created_ts, m.subject, m.body_md, m.importance,
                       m.thread_id, m.topic, m.ack_required,
                       sa.name AS sender, ra.name AS recipient,
                       sa.id AS sender_agent_id, ra.id AS recipient_agent_id,
                       mr.kind, mr.read_ts, mr.ack_ts
                FROM messages m
                JOIN projects   p  ON p.id  = m.project_id
                JOIN agents     sa ON sa.id = m.sender_id
                JOIN message_recipients mr ON mr.message_id = m.id
                JOIN agents     ra ON ra.id = mr.agent_id
                WHERE p.human_key = ?
                  AND (
                        (sa.name = ? AND ra.name = ?)
                     OR (sa.name = ? AND ra.name = ?)
                  )
                ORDER BY m.created_ts {"ASC" if oldest else "DESC"}
                LIMIT ?
                """,
                (project_key, a, b, b, a, max(1, min(200, limit))),
            )
            rows = cur.fetchall()
    except sqlite3.Error as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    # 1 message が cc/bcc 等で複数 recipient を持つ場合、上の JOIN で
    # ra.name = ?(a or b) で既に絞られているため、(message_id, recipient)
    # の組は最大2行（双方向の重複は無いはず）。ID で dedup しつつ
    # kind / read_ts / ack_ts は最初に見つかった行のものを採用。
    seen: set = set()
    messages: list = []
    for r in rows:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        message = {
            "id": r["id"],
            "ts": r["created_ts"],
            "ts_unix": _iso_to_epoch(r["created_ts"]),
            "sender": r["sender"],
            "recipient": r["recipient"],
            "subject": r["subject"] or "",
            "body": r["body_md"] or "",
            "importance": (r["importance"] or "").lower(),
            "thread_id": r["thread_id"],
            "topic": r["topic"],
            "ack_required": bool(r["ack_required"]),
            "kind": r["kind"],
            "read_ts": r["read_ts"],
            "ack_ts": r["ack_ts"],
        }
        if (mail_instance_id is not None
                and type(r["sender_agent_id"]) is int and r["sender_agent_id"] > 0
                and type(r["recipient_agent_id"]) is int and r["recipient_agent_id"] > 0):
            message.update(mail_instance_id=mail_instance_id,
                           sender_agent_id=r["sender_agent_id"],
                           recipient_agent_id=r["recipient_agent_id"])
        messages.append(message)
    return {"ok": True, "a": a, "b": b, "count": len(messages),
            "messages": messages}


# --------------------------------------------------------------------------- #
# Topic messages — one topic's messages with every recipient, for add-ons such
#   as a team board that keeps one topic per board (API 80). Read only and local
#   Mail only: it lists bcc recipients, which a peer relay must not, so the path
#   stays out of _PEER_RELAY_ALLOWED_GET_PATHS.
# --------------------------------------------------------------------------- #
_TOPIC_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")  # the rule Mail applies to a message's topic
_TOPIC_PAGE_DEFAULT = 50
_TOPIC_PAGE_MAX = 200
_SQLITE_INT_MAX = 2**63 - 1
_RECIPIENT_KIND_ORDER = "CASE mr.kind WHEN 'to' THEN 0 WHEN 'cc' THEN 1 WHEN 'bcc' THEN 2 ELSE 3 END"


def topic_messages_payload(topic: str, limit: int = _TOPIC_PAGE_DEFAULT,
                           before_id: int | None = None, after_id: int | None = None,
                           *, read_db, get_project_key, instance_scope) -> dict:
    """One page of a topic's messages, paged by message id.

    Without a cursor, or with ``before_id``, the page is newest first and the
    next older page starts before its last id. With ``after_id`` the page holds
    the messages after that id, oldest first, so a reader that asks again with
    the last id it has skips none beyond ``limit``. Each message carries every
    recipient with its kind and read and ack times; those change on older
    messages too, so a reader re-reads the page it shows. ``reply_to`` is null:
    Mail keeps ``thread_id`` but not a reply's direct parent. The topic matches
    without regard to case, as Mail's own fetch_topic does. A Mail that cannot
    be read answers ``unavailable`` (the route's 503), a bad argument does not.
    In instance scope the same connection checks the Mail instance first; a Mail
    it cannot open or verify raises ``sqlite3.Error``, which the route answers
    with the 503 of the other instance reads.
    """
    if not isinstance(topic, str) or not _TOPIC_NAME_RE.fullmatch(topic):
        return {"ok": False, "error": "topic must be 1-64 letters, digits, hyphens or underscores"}
    if before_id is not None and after_id is not None:
        return {"ok": False, "error": "before_id and after_id do not go together"}
    if any(cursor is not None and not 0 <= cursor <= _SQLITE_INT_MAX for cursor in (before_id, after_id)):
        return {"ok": False, "error": "before_id and after_id are message ids"}
    project_key = get_project_key()
    if not project_key:
        return {"ok": False, "unavailable": True, "error": "AGENTSTACK_PROJECT_KEY or AGENTSTACK_VAULT is not configured"}
    limit = max(1, min(_TOPIC_PAGE_MAX, limit))
    oldest_first = after_id is not None
    # lower(topic) is how Mail's fetch_topic matches. With the project id given as a value (not joined by its
    # key), SQLite reads the topic through Mail's (project_id, lower(topic)) index and sorts only its messages.
    where, params = ["lower(m.topic) = lower(?)"], [topic]
    # "+m.id": the id range filters the topic's rows and never steers SQLite to a scan of the whole id range,
    # whatever statistics an ANALYZE left behind.
    if before_id is not None:
        where.append("+m.id < ?")
        params.append(before_id)
    if after_id is not None:
        where.append("+m.id > ?")
        params.append(after_id)
    try:
        con = read_db()  # in instance scope, it also checks that this is the configured Mail instance
    except sqlite3.Error as e:
        if instance_scope is not None:
            raise  # not opened, or another instance: the route answers it like the other instance reads
        return {"ok": False, "unavailable": True, "error": f"{type(e).__name__}: {e}"}
    try:
        with con:
            con.row_factory = sqlite3.Row
            project = con.execute("SELECT id FROM projects WHERE human_key = ?", (project_key,)).fetchone()
            rows = [] if project is None else con.execute(
                f"""
                SELECT m.id, m.created_ts, m.subject, m.body_md, m.importance,
                       m.thread_id, m.ack_required, sa.name AS sender
                FROM messages m
                JOIN agents sa ON sa.id = m.sender_id
                WHERE m.project_id = ? AND {" AND ".join(where)}
                ORDER BY m.id {"ASC" if oldest_first else "DESC"}
                LIMIT ?
                """,
                (project["id"], *params, limit + 1),
            ).fetchall()  # no such project: an empty page, without asking
            has_more, rows = len(rows) > limit, rows[:limit]
            recipients: dict[int, list] = {row["id"]: [] for row in rows}
            if rows:
                marks = ",".join("?" * len(rows))
                for r in con.execute(
                    f"""
                    SELECT mr.message_id, ra.name, mr.kind, mr.read_ts, mr.ack_ts
                    FROM message_recipients mr
                    JOIN agents ra ON ra.id = mr.agent_id
                    WHERE mr.message_id IN ({marks})
                    ORDER BY mr.message_id, {_RECIPIENT_KIND_ORDER}, ra.name
                    """,
                    list(recipients),
                ):
                    recipients[r["message_id"]].append(
                        {"name": r["name"], "kind": r["kind"], "read_ts": r["read_ts"], "ack_ts": r["ack_ts"]})
    except sqlite3.Error as e:  # a locked or unreadable Mail: the server's problem, not the query's
        return {"ok": False, "unavailable": True, "error": f"{type(e).__name__}: {e}"}
    messages = [{
        "id": row["id"],
        "ts": row["created_ts"],
        "ts_unix": _iso_to_epoch(row["created_ts"]),
        "sender": row["sender"],
        "subject": row["subject"] or "",
        "body_md": row["body_md"] or "",
        "importance": (row["importance"] or "").lower(),
        "ack_required": bool(row["ack_required"]),
        "thread_id": row["thread_id"],
        "reply_to": None,
        "recipients": recipients[row["id"]],
    } for row in rows]
    page = {"ok": True, "topic": topic, "order": "oldest_first" if oldest_first else "newest_first",
            "count": len(messages), "has_more": has_more, "messages": messages}
    if messages:
        page["next_after_id" if oldest_first else "next_before_id"] = messages[-1]["id"]
    return page


# --------------------------------------------------------------------------- #
# messages-since — network view の comet アニメ用に since 以降の新規 message
#   を取得。複数 recipient は 1 行ずつ展開して返す（comet を分けて飛ばす）。
#   リプレイ防止のため since は now-300s 未満には遡らない。
# --------------------------------------------------------------------------- #
_BODY_HEAD_STRIP_RE = re.compile(r"^[#>*\-\s`]+")

def messages_since_payload(since_ts: int, limit: int = 80, *, read_db, get_project_key) -> dict:
    now = int(time.time())
    since_ts = max(int(since_ts or 0), now - 300)
    project_key = get_project_key()
    if not project_key:
        return {"ok": True, "now": now, "since": since_ts, "messages": []}
    try:
        with read_db() as con:
            con.row_factory = sqlite3.Row
            cur = con.cursor()
            # created_ts は ISO 文字列 (例 "2026-05-21 01:35:26.258733")
            # で保存されているため、unix int の since と直接比較できない。
            # strftime('%s', ...) で int 化して比較する。
            # DESC + reverse で「最新 N 件」を確実に拾う（バースト時の取りこぼし防止）
            cur.execute(
                """
                SELECT m.id,
                       CAST(strftime('%s', m.created_ts) AS INTEGER) AS ts_unix,
                       m.subject, m.body_md, m.importance,
                       m.thread_id, sa.name AS sender, ra.name AS recipient,
                       mr.kind
                FROM messages m
                JOIN projects p ON p.id = m.project_id
                JOIN agents sa ON sa.id = m.sender_id
                JOIN message_recipients mr ON mr.message_id = m.id
                JOIN agents ra ON ra.id = mr.agent_id
                WHERE p.human_key = ?
                  AND CAST(strftime('%s', m.created_ts) AS INTEGER) > ?
                ORDER BY m.created_ts DESC, m.id DESC
                LIMIT ?
                """,
                (project_key, since_ts, max(1, min(200, limit))),
            )
            rows = list(reversed(cur.fetchall()))
    except sqlite3.Error as e:
        return {"ok": False, "now": now, "error": f"{type(e).__name__}: {e}",
                "messages": []}
    out: list = []
    for r in rows:
        body = (r["body_md"] or "").strip()
        # 本文先頭の見出し/箇条書きマーカーを軽く除去して読める形に
        first = body.split("\n", 1)[0] if body else ""
        excerpt = _BODY_HEAD_STRIP_RE.sub("", first)[:120]
        out.append({
            "id": r["id"],
            "ts": r["ts_unix"],
            "sender": r["sender"],
            "recipient": r["recipient"],
            "subject": (r["subject"] or "").strip()[:90],
            "excerpt": excerpt,
            "importance": (r["importance"] or "normal").lower(),
            "kind": r["kind"],
            "thread_id": r["thread_id"],
        })
    return {"ok": True, "now": now, "since": since_ts, "messages": out}


# --------------------------------------------------------------------------- #
# Agent history (Task E) — detail panel の 24h sparkline 用。
#   ORRERY Mail SQLite から 1 エージェントの「送信 / 受信 / spawn / retire」を
#   時系列順に返す。live state ではなく past trace を可視化するための専用源。
#
# 区分判定:
#   - mail_sent / mail_recv : message_recipients の sender/recipient 関係
#   - spawn      : subject が 「タスク依頼」or 「Task X:」 で始まる送信 → 子起動
#   - retire     : agents.retired_at がウィンドウ内に入っている場合
#   - context_warn は本セッションでは未実装（live で別系統に出すべきため）
#
# 60s in-memory cache（同じ name+hours へのバースト fetch を吸収）。
# 出力イベント数は 200 件上限（超えたら時間で均等間引き＝spike を保つ）。
# --------------------------------------------------------------------------- #
_HIST_CACHE: dict[tuple[str, int], tuple[float, dict]] = {}
_HIST_TTL = 60.0
_HIST_LOCK = threading.Lock()
_SPAWN_SUBJ_RE = re.compile(
    r"^(?:\s*re:\s*)?(?:タスク依頼|Task\s+[A-Z0-9][\w\-]*\s*[:：])",
    re.IGNORECASE,
)


def _classify_sent_subject(subj: str) -> str:
    if subj and _SPAWN_SUBJ_RE.match(subj):
        return "spawn"
    return "mail_sent"


# Task H: transcript JSONL から `?` (permission prompt 待ち) を抽出。
#   ヒューリスティクス: tool_use → 対応 tool_result の gap が ASK_GAP_MIN_S 以上
#   ある場合、その間を ask 状態とみなす（ユーザー承認待ち）。完璧ではないが
#   実用上「Edit/Write/Bash で人間が物理キーを叩く間」を概ね捉える。
#   ・toolUse 検出対象: 権限ダイアログが頻出する Tool 一式
#   ・per-agent cap: 16 イベント (start/end ペア×8) で UI を埋め尽くさない
_ASK_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "Bash"}
_ASK_GAP_MIN_S = 25       # gap [s] 以上で ask 状態とみなす
_ASK_CAP_PER_AGENT = 16   # events 数の上限（pair なので÷2）
_ASK_CACHE: dict[tuple[str, int, int], tuple[float, list[dict]]] = {}
_ASK_CACHE_TTL = 120.0    # 2 分: transcript 走査は重いので長めキャッシュ
_ASK_CACHE_LOCK = threading.Lock()


def _extract_ask_events(path: str | None, name: str,
                        since: int, until: int) -> list[dict]:
    """transcript JSONL → ask_start / ask_end events list。

    cache key = (transcript path, since, until) で 2 分 TTL。
    path=None / 読めない / 該当 0 件 → 空 list を返す（replay は壊れない）。
    """
    if not path or since <= 0 or until <= since:
        return []
    key = (path, since, until)
    now = time.time()
    with _ASK_CACHE_LOCK:
        hit = _ASK_CACHE.get(key)
        if hit and (now - hit[0]) < _ASK_CACHE_TTL:
            return hit[1]
    events: list[dict] = []
    pending: dict[str, int] = {}   # tool_use_id -> ts
    try:
        with open(path, "rb", buffering=1 << 20) as f:
            for line in f:
                # A literal block type needs an underscore. Every escaped
                # character in either ASCII block type starts with \u00.
                if not ((b"_" in line and (b'"tool_use"' in line or (pending and b'"tool_result"' in line)))
                        or (b"\\" in line and b"\\u00" in line)):
                    continue
                try:
                    o = json.loads(line.decode("utf-8", errors="ignore"))
                except ValueError:
                    continue
                ts = _iso_to_epoch(o.get("timestamp", ""))
                if not ts:
                    continue
                # 範囲外は読み飛ばし (transcript は時系列なので break しても良いが
                #  並びが乱れているケースを許容して continue にしている)
                if ts < since:
                    continue
                if ts > until + 300:
                    # 末尾の十分先まで来たら打ち切り (transcript は append-only)
                    break
                msg = o.get("message") or {}
                content = msg.get("content")
                if not isinstance(content, list):
                    continue
                for blk in content:
                    if not isinstance(blk, dict):
                        continue
                    bt = blk.get("type")
                    if bt == "tool_use":
                        tname = blk.get("name", "")
                        if tname in _ASK_TOOLS:
                            tid = blk.get("id")
                            if isinstance(tid, str):
                                pending[tid] = ts
                    elif bt == "tool_result":
                        tid = blk.get("tool_use_id")
                        if not isinstance(tid, str):
                            continue
                        start_ts = pending.pop(tid, 0)
                        if not start_ts:
                            continue
                        gap = ts - start_ts
                        if gap < _ASK_GAP_MIN_S:
                            continue
                        if start_ts < since or start_ts > until:
                            continue
                        events.append({
                            "ts": start_ts, "kind": "ask_start",
                            "agent": name, "ref": "", "subject": "",
                            "importance": "normal",
                            "sender": name, "recipient": "",
                            "id": None,
                        })
                        events.append({
                            "ts": min(ts, until), "kind": "ask_end",
                            "agent": name, "ref": "", "subject": "",
                            "importance": "normal",
                            "sender": name, "recipient": "",
                            "id": None,
                        })
                        if len(events) >= _ASK_CAP_PER_AGENT:
                            break
                if len(events) >= _ASK_CAP_PER_AGENT:
                    break
    except OSError:
        events = []
    with _ASK_CACHE_LOCK:
        _ASK_CACHE[key] = (now, events)
        if len(_ASK_CACHE) > 64:
            for k, _ in sorted(_ASK_CACHE.items(), key=lambda kv: kv[1][0])[:16]:
                _ASK_CACHE.pop(k, None)
    return events


def agent_history_payload(name: str = "", hours: int | None = 24,
                          names: list[str] | None = None,
                          include_pane_states: bool = False,
                          *, read_db, get_project_key, valid, retired_at_select, transcript_path) -> dict:
    """Single (`name`) or multi-agent (`names`) history payload.

    Task G: `names=` is the union/replay path. Events get an `agent` field
    (whose timeline this row belongs to). Mail events seen by both endpoints
    in the selected set are de-duplicated to the sender-side row so the
    mail-comet engine doesn't fire two comets for one message.

    Task G+ (auto-range): `hours=None` means "fit window to actual event
    range" — we fetch a generous 7d window, then crop to [oldest, newest]
    with ±5% pad. Empty range falls back to 1h. Caller can still pin the
    window explicitly with `hours=N` (existing behavior).
    """
    if names:
        unique = [n for n in dict.fromkeys(names) if valid(n)]
        if not unique:
            return {"ok": False, "error": "invalid agent names"}
        names_list = unique
        is_multi = len(names_list) > 1
    else:
        if not valid(name):
            return {"ok": False, "error": "invalid agent name"}
        names_list = [name]
        is_multi = False
    # hours_in: 明示 hours は keep、None は auto-range path へ
    auto_range = hours is None
    if not auto_range:
        hours = max(1, min(168, int(hours)))  # 1h .. 7d
    fetch_hours = 168 if auto_range else hours        # auto は 7d ぶん引いて crop
    cache_key: tuple = (tuple(sorted(names_list)), hours, bool(include_pane_states))
    now = int(time.time())
    # キャッシュヒット（now はキャッシュ時刻のまま）
    with _HIST_LOCK:
        ent = _HIST_CACHE.get(cache_key)
        if ent and (time.time() - ent[0]) < _HIST_TTL:
            return ent[1]

    project_key = get_project_key()
    if not project_key:
        return {"ok": False, "error": "AGENTSTACK_PROJECT_KEY or AGENTSTACK_VAULT is not configured"}
    since = now - fetch_hours * 3600
    agent_infos: dict[str, dict] = {}   # name -> {id, inception_ts, retired_at}
    raw_events: list[dict] = []
    selected_names: set[str] = set(names_list)
    try:
        with read_db() as con:
            con.row_factory = sqlite3.Row
            cur = con.cursor()
            for nm in names_list:
                cur.execute(
                    f"""
                    SELECT a.id, a.program, a.inception_ts, {retired_at_select()}
                    FROM agents a
                    JOIN projects p ON p.id = a.project_id
                    WHERE p.human_key = ? AND a.name = ?
                      AND COALESCE(a.program, '') != 'peer-mail'
                    ORDER BY a.last_active_ts DESC
                    LIMIT 1
                    """,
                    (project_key, nm),
                )
                row = cur.fetchone()
                if not row:
                    continue
                agent_infos[nm] = {
                    "id": row["id"],
                    "program": row["program"],
                    "inception_ts": row["inception_ts"],
                    "retired_at": row["retired_at"],
                }
            if not agent_infos:
                return {"ok": False, "error": "agent not found"}

            for nm, info in agent_infos.items():
                agent_id = info["id"]
                # Expand one event per recipient so replay can animate every
                # broadcast edge.  The client groups cards sharing a message
                # id, while ``rcpt_n`` preserves the recipient count label.
                cur.execute(
                    """
                    SELECT m.id,
                           CAST(strftime('%s', m.created_ts) AS INTEGER) AS ts,
                           m.subject, m.importance, m.thread_id,
                           ra.name AS recipient,
                           (SELECT COUNT(DISTINCT mr2.agent_id)
                              FROM message_recipients mr2
                              WHERE mr2.message_id = m.id) AS rcpt_n
                    FROM messages m
                    JOIN projects p ON p.id = m.project_id
                    JOIN message_recipients mr ON mr.message_id = m.id
                    JOIN agents ra ON ra.id = mr.agent_id
                    WHERE p.human_key = ?
                      AND m.sender_id = ?
                      AND CAST(strftime('%s', m.created_ts) AS INTEGER) >= ?
                    GROUP BY m.id, ra.id
                    ORDER BY m.created_ts ASC, ra.id ASC
                    """,
                    (project_key, agent_id, since),
                )
                for r in cur.fetchall():
                    subj = (r["subject"] or "").strip()
                    kind = _classify_sent_subject(subj)
                    raw_events.append({
                        "id": r["id"],
                        "ts": r["ts"],
                        "kind": kind,
                        "ref": r["recipient"] or "",
                        "subject": subj[:140],
                        "importance": (r["importance"] or "normal").lower(),
                        "agent": nm,
                        "sender": nm,
                        "recipient": r["recipient"] or "",
                        "rcpt_n": r["rcpt_n"] or 1,
                        "thread_id": r["thread_id"],
                    })
                # 受信
                cur.execute(
                    """
                    SELECT m.id,
                           CAST(strftime('%s', m.created_ts) AS INTEGER) AS ts,
                           m.subject, m.importance, m.thread_id,
                           sa.name AS sender
                    FROM messages m
                    JOIN projects p ON p.id = m.project_id
                    JOIN message_recipients mr ON mr.message_id = m.id
                    JOIN agents sa ON sa.id = m.sender_id
                    WHERE p.human_key = ?
                      AND mr.agent_id = ?
                      AND CAST(strftime('%s', m.created_ts) AS INTEGER) >= ?
                    ORDER BY m.created_ts ASC
                    """,
                    (project_key, agent_id, since),
                )
                for r in cur.fetchall():
                    raw_events.append({
                        "id": r["id"],
                        "ts": r["ts"],
                        "kind": "mail_recv",
                        "ref": r["sender"] or "",
                        "subject": (r["subject"] or "").strip()[:140],
                        "importance": (r["importance"] or "normal").lower(),
                        "agent": nm,
                        "sender": r["sender"] or "",
                        "recipient": nm,
                        "thread_id": r["thread_id"],
                    })
                # retire
                retire_ts = _iso_to_epoch(info["retired_at"]) if info["retired_at"] else 0
                if retire_ts and retire_ts >= since:
                    raw_events.append({
                        "id": None,
                        "ts": retire_ts,
                        "kind": "retire",
                        "ref": "",
                        "subject": "agent retired",
                        "importance": "normal",
                        "agent": nm,
                        "sender": nm,
                        "recipient": "",
                    })
    except sqlite3.Error as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    # Dedupe — when sender も recipient も選択集合に居る mail は sender 側のみ採用
    sent_msg_ids = {
        e["id"] for e in raw_events
        if e["kind"] in ("mail_sent", "spawn") and e["id"] is not None
    }
    deduped: list[dict] = []
    for e in raw_events:
        if (
            e["kind"] == "mail_recv"
            and e["id"] in sent_msg_ids
            and e.get("sender") in selected_names
        ):
            continue
        deduped.append(e)
    events = deduped

    # Task H: transcript から ask_start/ask_end を mining (include_pane_states 時)
    # transcript が無い / Codex / Edit 系を呼ばない agent は何も追加されない。
    if include_pane_states:
        ask_window_until = max((e["ts"] for e in events), default=now) if events else now
        for nm, info in agent_infos.items():
            # Only Claude has these tool wait markers. Keep legacy lookups for unknown programs.
            if agent_card.HARNESS_KIND.get(info["program"]) not in (None, "claude"):
                continue
            tpath = transcript_path(nm)
            if not tpath:
                continue
            ask_evs = _extract_ask_events(tpath, nm, since, ask_window_until)
            events.extend(ask_evs)

    events.sort(key=lambda ev: ev["ts"])

    # ── auto-range: hours 省略時は events の min/max を ±5% pad して window 化 ──
    # 明示 hours の場合は range = [since, now] をそのまま採用（互換性のため now_ts も維持）。
    if auto_range:
        if events:
            ev_min = events[0]["ts"]
            ev_max = events[-1]["ts"]
            span = max(1, ev_max - ev_min)
            pad = int(span * 0.05)
            range_start = max(since, ev_min - pad)
            # newest event より先には伸ばさない（"now" は range の右端＝最終イベント時刻）
            range_end = min(now, ev_max + pad)
            # ただし span が極端に短い (5min 未満) と scrubber が tap しづらいので 5min まで膨らます
            if (range_end - range_start) < 300:
                cx = (range_end + range_start) // 2
                range_start = max(since, cx - 150)
                range_end = min(now, cx + 150)
        else:
            # 0 件: fallback 1h を「直近 1h」として返す（events も range も虚無）
            range_end = now
            range_start = now - 3600
    else:
        range_start = since
        range_end = now

    # 上限間引き（spawn/retire/exit/ask は温存 — topology & 状態変化は希少だから）
    #   さらに multi 選択時は「選択エージェント同士の mail」も温存する。これが
    #   replay の主役（=ユーザーが見たい会話）であり、stride 間引きに巻き込むと
    #   "6 件やりとりしたのに 1 件しか出ない" になる（third-party との cross-
    #   traffic で total_raw が膨らみ、pair の大半が stride から外れて消える）。
    #   GROUP-ONLY フィルタはこの events をさらに絞るだけなので、ここで pair を
    #   落とすとフロント側ではもう回復できない。pair は全件残し、間引くのは
    #   third-party を含む周辺トラフィックのみ。
    def _is_in_group_mail(e: dict) -> bool:
        if e.get("kind") not in ("mail_sent", "mail_recv"):
            return False
        s = e.get("sender")
        # recipient は multi 宛で "Name +N" 形になりうるので先頭名で判定
        r = (e.get("recipient") or "").split(" ", 1)[0]
        return s in selected_names and r in selected_names

    max_events = 400 if is_multi else 200
    total_raw = len(events)
    if total_raw > max_events:
        keep_kinds = {"spawn", "retire", "exit", "ask_start", "ask_end"}
        keep_idx = {
            i for i, e in enumerate(events)
            if e["kind"] in keep_kinds or (is_multi and _is_in_group_mail(e))
        }
        keep_idx.add(0)
        keep_idx.add(total_raw - 1)
        budget = max_events - len(keep_idx)
        if budget > 0:
            stride = max(1, total_raw // budget)
            for i in range(0, total_raw, stride):
                keep_idx.add(i)
                if len(keep_idx) >= max_events:
                    break
        events = [events[i] for i in sorted(keep_idx)]

    # Task H: range_start 時点での graph state snapshot
    #   alive_agents = inception_ts ≤ range_start AND (retired_at は range_start より後 / 未 retire)
    #   時刻が分からない agent は alive 扱い（保守的 fallback）。
    alive_agents: list[str] = []
    for nm, info in agent_infos.items():
        inc = _iso_to_epoch(info["inception_ts"])
        ret = _iso_to_epoch(info["retired_at"]) if info["retired_at"] else 0
        if (not inc) or inc <= range_start:
            if (not ret) or ret > range_start:
                alive_agents.append(nm)
    # auto モードでは since_ts / now_ts を「窓の見える側」に合わせる（UI が
    # この値で sparkline / scrubber を組むため）。total_raw は dedupe 後の本数。
    payload: dict = {
        "ok": True,
        "hours": hours,            # 明示時は秒数、auto 時は None
        "auto_range": auto_range,
        "since_ts": range_start,
        "now_ts": range_end,
        "range": {"start_ts": range_start, "end_ts": range_end},
        "total_raw": total_raw,
        "events": events,
        "initial_state": {
            "ts": range_start,
            "alive_agents": alive_agents,
        },
        "include_pane_states": bool(include_pane_states),
    }
    if is_multi:
        payload["names"] = list(agent_infos.keys())
        payload["agents"] = {
            nm: {
                "inception_ts": _iso_to_epoch(info["inception_ts"]),
                "retired_ts": _iso_to_epoch(info["retired_at"]) or None,
            }
            for nm, info in agent_infos.items()
        }
    else:
        only = next(iter(agent_infos))
        info = agent_infos[only]
        payload["name"] = only
        payload["inception_ts"] = _iso_to_epoch(info["inception_ts"])
        payload["retired_ts"] = (
            _iso_to_epoch(info["retired_at"]) if info["retired_at"] else None
        )
    with _HIST_LOCK:
        _HIST_CACHE[cache_key] = (time.time(), payload)
        # 簡易 LRU 風: 50 entries 超えたら古い順に間引き
        if len(_HIST_CACHE) > 50:
            for k, _ in sorted(_HIST_CACHE.items(), key=lambda kv: kv[1][0])[:10]:
                _HIST_CACHE.pop(k, None)
    return payload
