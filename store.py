"""Local, transactional storage for the desktop task list."""

import calendar
import json
import os
import re
import sqlite3
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path


BACKUP_FORMAT = "LightTodoBackup"
BACKUP_VERSION = 1


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        # WAL plus NORMAL keeps transactions atomic while skipping the per-save
        # disk flush, which otherwise blocks the UI thread on every add or tick.
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                due TEXT,
                created TEXT NOT NULL,
                completed TEXT,
                position INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY, value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                next_at TEXT NOT NULL,
                repeat TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                created TEXT NOT NULL
            );
        """)

    @staticmethod
    def validate(title, due):
        title = title.strip()
        if not title:
            raise ValueError("请填写事项名称。")
        if len(title) > 300:
            raise ValueError("事项名称最多 300 个字符。")
        if due:
            try:
                due = date.fromisoformat(due).isoformat()
            except (ValueError, TypeError):
                raise ValueError("请输入有效日期，例如 2026-12-09。") from None
        return title, due or None

    def add(self, title, due=None):
        title, due = self.validate(title, due)
        with self.db:
            cursor = self.db.execute(
                """INSERT INTO tasks(title,due,created,position)
                   VALUES(?,?,?,(SELECT COALESCE(MAX(position),-1)+1 FROM tasks))""",
                (title, due, datetime.now().isoformat(timespec="microseconds")),
            )
        return cursor.lastrowid

    def edit(self, task_id, title, due=None):
        title, due = self.validate(title, due)
        with self.db:
            self.db.execute("UPDATE tasks SET title=?, due=? WHERE id=?",
                            (title, due, task_id))

    def complete(self, task_id):
        with self.db:
            self.db.execute(
                "UPDATE tasks SET completed=? WHERE id=? AND completed IS NULL",
                (datetime.now().isoformat(timespec="microseconds"), task_id),
            )

    def restore(self, task_id):
        with self.db:
            self.db.execute("UPDATE tasks SET completed=NULL WHERE id=?", (task_id,))

    def delete(self, task_id):
        with self.db:
            self.db.execute("DELETE FROM tasks WHERE id=?", (task_id,))

    def pending(self, mode="created"):
        order = {
            "created": "created ASC, id ASC",
            "due": "due IS NULL, due ASC, created ASC, id ASC",
            "manual": "position ASC, created ASC, id ASC",
        }.get(mode, "created ASC, id ASC")
        return [dict(row) for row in self.db.execute(
            f"SELECT * FROM tasks WHERE completed IS NULL ORDER BY {order}")]

    def reorder(self, ids):
        current = {row["id"] for row in self.pending()}
        if len(ids) != len(current) or set(ids) != current:
            raise ValueError("排序列表与当前事项不一致。")
        with self.db:
            self.db.executemany("UPDATE tasks SET position=? WHERE id=?",
                                enumerate(ids))
            self.db.execute(
                "INSERT OR REPLACE INTO settings VALUES('sort',?)",
                (json.dumps("manual"),),
            )

    def completed_on(self, day):
        return [dict(row) for row in self.db.execute(
            """SELECT * FROM tasks WHERE substr(completed,1,10)=?
               ORDER BY completed DESC, id DESC""", (day,))]

    def month_counts(self, month):
        return dict(self.db.execute(
            """SELECT substr(completed,1,10), COUNT(*) FROM tasks
               WHERE substr(completed,1,7)=? GROUP BY substr(completed,1,10)""",
            (month,)))

    REPEATS = ("none", "daily", "weekly", "monthly", "weekdays")

    @staticmethod
    def validate_reminder(title, moment, repeat):
        title = title.strip()
        if not title:
            raise ValueError("请填写提醒内容。")
        if len(title) > 300:
            raise ValueError("提醒内容最多 300 个字符。")
        try:
            moment = datetime.fromisoformat(moment)
        except (ValueError, TypeError):
            raise ValueError("请输入有效时间，例如 2026-12-19 09:30。") from None
        if repeat not in Store.REPEATS:
            raise ValueError("请选择重复方式。")
        # Drop the seconds so a stored moment compares cleanly against the clock.
        moment = moment.replace(second=0, microsecond=0)
        # A weekday-only reminder never lands on the weekend, so a first time
        # that falls on one rolls forward to the next working day.
        if repeat == "weekdays":
            moment = Store.weekday_on_or_after(moment)
        return title, moment.isoformat(timespec="minutes"), repeat

    def add_reminder(self, title, moment, repeat):
        title, moment, repeat = self.validate_reminder(title, moment, repeat)
        with self.db:
            cursor = self.db.execute(
                """INSERT INTO reminders(title,next_at,repeat,enabled,created)
                   VALUES(?,?,?,1,?)""",
                (title, moment, repeat, datetime.now().isoformat(timespec="seconds")),
            )
        return cursor.lastrowid

    def edit_reminder(self, reminder_id, title, moment, repeat):
        title, moment, repeat = self.validate_reminder(title, moment, repeat)
        with self.db:
            self.db.execute(
                "UPDATE reminders SET title=?, next_at=?, repeat=?, enabled=1 WHERE id=?",
                (title, moment, repeat, reminder_id))

    def delete_reminder(self, reminder_id):
        with self.db:
            self.db.execute("DELETE FROM reminders WHERE id=?", (reminder_id,))

    def set_reminder_enabled(self, reminder_id, enabled):
        with self.db:
            self.db.execute("UPDATE reminders SET enabled=? WHERE id=?",
                            (1 if enabled else 0, reminder_id))

    def reminders(self):
        return [dict(row) for row in self.db.execute(
            "SELECT * FROM reminders ORDER BY enabled DESC, next_at ASC, id ASC")]

    def enabled_reminder_count(self):
        return self.db.execute(
            "SELECT COUNT(*) FROM reminders WHERE enabled=1").fetchone()[0]

    def due_reminders(self, now):
        return [dict(row) for row in self.db.execute(
            """SELECT * FROM reminders WHERE enabled=1 AND next_at<=?
               ORDER BY next_at ASC, id ASC""",
            (now.isoformat(timespec="minutes"),))]

    def reschedule_reminder(self, reminder_id, next_at, repeat, now):
        """Move a fired reminder to its next turn, or retire a one-off one.

        A repeating reminder that came due while the widget was closed fires
        once on the next check and then jumps straight to its next moment in the
        future, so a long absence never produces a burst of old reminders.
        """
        following = self.next_occurrence(datetime.fromisoformat(next_at), repeat, now)
        with self.db:
            if following is None:
                self.db.execute("UPDATE reminders SET enabled=0 WHERE id=?",
                                (reminder_id,))
            else:
                self.db.execute("UPDATE reminders SET next_at=? WHERE id=?",
                                (following.isoformat(timespec="minutes"), reminder_id))
        return following

    @staticmethod
    def next_occurrence(moment, repeat, now):
        """First repeat strictly after now; None when the reminder does not repeat."""
        if repeat == "none":
            return None
        if repeat == "monthly":
            return Store.monthly_after(moment, now)
        if repeat == "weekdays":
            return Store.weekday_after(moment, now)
        step = timedelta(days=1) if repeat == "daily" else timedelta(days=7)
        while moment <= now:
            moment += step
        return moment

    @staticmethod
    def weekday_on_or_after(moment):
        """The moment itself on a working day, otherwise the next Monday."""
        return moment + timedelta(days=max(0, 7 - moment.weekday())) if moment.weekday() >= 5 else moment

    @staticmethod
    def weekday_after(moment, now):
        """Same time of day, stepped a day at a time but never onto a weekend."""
        moment += timedelta(days=1)
        while moment <= now or moment.weekday() >= 5:
            moment += timedelta(days=1)
        return moment

    @staticmethod
    def monthly_after(moment, now):
        """Same day of the month, skipping months too short to hold it."""
        day = moment.day
        year, month = moment.year, moment.month
        while year <= 9999:
            month += 1
            if month > 12:
                year, month = year + 1, 1
            if day > calendar.monthrange(year, month)[1]:
                continue
            candidate = moment.replace(year=year, month=month, day=day)
            if candidate > now:
                return candidate
        return None

    def setting(self, key, default=None):
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_setting(self, key, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)",
                            (key, json.dumps(value)))

    def export_data(self, path):
        destination = Path(path)
        protected = [self.path, Path(str(self.path) + "-wal"),
                     Path(str(self.path) + "-shm")]
        if destination.resolve() in [p.resolve() for p in protected]:
            raise ValueError("不能将备份文件写入正在使用的数据库，请选择其他文件名。")
        payload = {
            "format": BACKUP_FORMAT,
            "version": BACKUP_VERSION,
            "exported_at": datetime.now().isoformat(timespec="seconds"),
            "tasks": [dict(row) for row in self.db.execute(
                "SELECT * FROM tasks ORDER BY position, id")],
            "settings": {
                "sort": self.setting("sort", "created"),
                "pinned": self.setting("pinned", True),
                "opacity": self.setting("opacity", 1.0),
            },
        }
        temporary = None
        try:
            # Replace only a complete, flushed JSON file; failed writes keep old backups.
            with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=destination.parent,
                    prefix=".lighttodo-", suffix=".tmp", delete=False) as output:
                temporary = Path(output.name)
                json.dump(payload, output, ensure_ascii=False, indent=2)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, destination)
        finally:
            if temporary and temporary.exists():
                temporary.unlink()
        return len(payload["tasks"])

    @staticmethod
    def validate_backup(payload):
        if not isinstance(payload, dict) or payload.get("format") != BACKUP_FORMAT:
            raise ValueError("这不是有效的轻待办 JSON 备份文件。")
        if type(payload.get("version")) is not int or payload["version"] != BACKUP_VERSION:
            raise ValueError("此备份版本暂不支持，请使用兼容的程序版本。")
        tasks = payload.get("tasks")
        if not isinstance(tasks, list) or len(tasks) > 100000:
            raise ValueError("备份事项列表无效或超过 100000 条。")
        settings = payload.get("settings", {})
        if not isinstance(settings, dict):
            raise ValueError("备份设置无效。")
        mode = settings.get("sort", "created")
        pinned = settings.get("pinned", True)
        opacity = settings.get("opacity", 1.0)
        if mode not in ("created", "due", "manual") or type(pinned) is not bool:
            raise ValueError("备份的排序或置顶设置无效。")
        if type(opacity) not in (int, float) or not 0.4 <= opacity <= 1:
            raise ValueError("备份的透明度设置无效。")
        normalized = []
        ids = set()
        timestamp = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?"
        for index, task in enumerate(tasks, 1):
            try:
                if not isinstance(task, dict):
                    raise ValueError("事项格式无效")
                task_id = task["id"]
                position = task["position"]
                if type(task_id) is not int or not 1 <= task_id < 2**63 - 1 or task_id in ids:
                    raise ValueError("事项编号无效或重复")
                if type(position) is not int or not 0 <= position < 2**63 - 1:
                    raise ValueError("排序位置无效")
                title, due = task["title"], task["due"]
                if not isinstance(title, str):
                    raise ValueError("名称格式无效")
                if due is not None and (
                        not isinstance(due, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", due)):
                    raise ValueError("截止日期格式无效")
                title, due = Store.validate(title, due)
                created, completed = task["created"], task["completed"]
                for field, value in (("created", created), ("completed", completed)):
                    if field == "completed" and value is None:
                        continue
                    if not isinstance(value, str) or not re.fullmatch(timestamp, value):
                        raise ValueError("记录或完成时间格式无效")
                    datetime.fromisoformat(value)
                normalized.append({
                    "id": task_id, "title": title, "due": due, "created": created,
                    "completed": completed, "position": position,
                })
                ids.add(task_id)
            except (KeyError, ValueError, TypeError) as exc:
                raise ValueError(f"备份第 {index} 条事项无效：{exc}") from None
        return {"tasks": normalized, "settings": {
            "sort": mode, "pinned": pinned, "opacity": float(opacity),
        }}

    @classmethod
    def read_backup(cls, path):
        with Path(path).open("rb") as source:
            content = source.read(20 * 1024 * 1024 + 1)
        if len(content) > 20 * 1024 * 1024:
            raise ValueError("备份文件超过 20 MB，无法导入。")
        try:
            payload = json.loads(content.decode("utf-8-sig"))
        except (UnicodeError, ValueError, RecursionError):
            raise ValueError("备份文件不是有效的 UTF-8 JSON 文件。") from None
        return cls.validate_backup(payload)

    def restore_backup(self, backup):
        # Revalidate after UI confirmation, and restore tasks/settings in one transaction.
        data = self.validate_backup({
            "format": BACKUP_FORMAT, "version": BACKUP_VERSION, **backup,
        })
        backup_dir = self.path.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        safety_copy = backup_dir / (
            "before-import-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".json")
        self.export_data(safety_copy)
        with self.db:
            self.db.execute("DELETE FROM tasks")
            self.db.execute("DELETE FROM sqlite_sequence WHERE name='tasks'")
            self.db.executemany(
                """INSERT INTO tasks(id,title,due,created,completed,position)
                   VALUES(:id,:title,:due,:created,:completed,:position)""", data["tasks"])
            self.db.executemany(
                "INSERT OR REPLACE INTO settings VALUES(?,?)",
                [(key, json.dumps(value)) for key, value in data["settings"].items()],
            )
        return len(data["tasks"]), safety_copy

    def close(self):
        self.db.close()
