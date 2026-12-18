# -*- coding: utf-8 -*-
"""
数据库模块：负责建表、旧数据库升级，以及用户和账目的全部读写。

这一层不依赖 Streamlit，所有函数都可以单独调用和测试。
"""

import math
import os
import sqlite3
from datetime import date
from pathlib import Path

# 预设的 6 个记账分类。界面下拉框、统计表和数据校验共用这一份列表。
CATEGORIES = ["餐饮", "交通", "购物", "娱乐", "居住", "其他"]

# 默认数据库文件：和本文件放在同一目录，这样从任何目录启动都能找到它
DEFAULT_DB_PATH = Path(__file__).resolve().parent / "ledger.db"


def get_db_path():
    """返回当前使用的数据库文件路径。

    优先读取环境变量 LEDGER_DB_PATH。自测时把它指向临时文件，
    这样测试数据不会写进真实的 ledger.db。
    """
    return Path(os.environ.get("LEDGER_DB_PATH") or DEFAULT_DB_PATH)


def get_connection():
    """打开一个新的数据库连接。

    每次操作都新建连接、用完就关闭，避免多个用户同时使用时共用连接出问题。
    """
    db_path = get_db_path()
    # 如果数据库所在目录还不存在，先创建目录（首次运行时文件会自动创建）
    db_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(db_path)
    # 让查询结果可以像字典一样按列名取值，例如 row["username"]
    conn.row_factory = sqlite3.Row
    # SQLite 默认不检查外键，需要每个连接手动打开
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    """创建数据表；如果发现是旧版单用户数据库，则原地升级。

    这个函数可以重复执行：表已存在时不会重建，也不会清空数据。
    """
    conn = get_connection()
    try:
        # users 表保存登录账号。密码只存“盐$哈希”，绝不存明文。
        # COLLATE NOCASE 让用户名判重和登录查询都不区分大小写，
        # 避免出现 Alice 和 alice 两个看起来一样的账号。
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                username      TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_hash TEXT NOT NULL
            )
            """
        )

        # 新版 records 表：每条账目都必须属于某个用户（user_id）
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS records (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id  INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                amount   REAL    NOT NULL CHECK (amount > 0),
                category TEXT    NOT NULL CHECK (category IN ('餐饮', '交通', '购物', '娱乐', '居住', '其他')),
                date     TEXT    NOT NULL,
                note     TEXT    NOT NULL DEFAULT ''
            )
            """
        )

        # 检查旧数据库：旧版 records 表没有 user_id 字段，需要补上。
        # ALTER TABLE ADD COLUMN 只能加可空列，所以旧账目的 user_id 会是 NULL。
        # 所有查询都会带上 user_id = ?，因此这些旧账目不会被任何用户看到，
        # 数据仍然保留在数据库里，不会被删除。
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(records)")}
        if "user_id" not in columns:
            conn.execute(
                "ALTER TABLE records ADD COLUMN user_id INTEGER REFERENCES users(id)"
            )

        # 查询账目时总是先按用户过滤、再按日期排序，这个索引能加快查询
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_records_user_date
            ON records (user_id, date)
            """
        )
        conn.commit()
    finally:
        conn.close()


# ---------------- 用户相关 ----------------


def create_user(username, password_hash):
    """新增一个用户并返回新用户的 id。

    用户名重复时 SQLite 会抛出 sqlite3.IntegrityError，
    这里不吞掉异常，交给 auth.py 转成“用户名已存在”的提示。
    """
    conn = get_connection()
    try:
        cursor = conn.execute(
            "INSERT INTO users (username, password_hash) VALUES (?, ?)",
            (username, password_hash),
        )
        conn.commit()
        return cursor.lastrowid
    finally:
        conn.close()


def get_user_by_username(username):
    """按用户名查找用户，返回字典（含密码哈希）；找不到返回 None。

    因为 username 列定义了 COLLATE NOCASE，这里的等号比较不区分大小写。
    """
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT id, username, password_hash FROM users WHERE username = ?",
            (username,),
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


# ---------------- 账目相关 ----------------


def add_record(user_id, amount, category, record_date, note):
    """为指定用户新增一条账目，返回新账目的 id。

    界面已经限制过输入，但数据层仍然要自己校验一遍：
    不能只相信界面，直接调用函数时也要保证数据合法。
    """
    # 校验金额：必须是有限的正数，并且精确到分（四舍五入到 2 位小数）
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        raise ValueError("金额必须是数字") from None
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("金额必须大于 0")
    amount = round(amount, 2)
    if amount <= 0:
        # 例如输入 0.001，四舍五入后变成 0，同样不允许
        raise ValueError("金额至少为 0.01 元")

    # 校验分类：只能是 6 个预设分类之一
    if category not in CATEGORIES:
        raise ValueError("分类不在预设范围内")

    # 校验日期：统一转成 YYYY-MM-DD 字符串保存，方便按前 7 位筛月份
    if isinstance(record_date, date):
        record_date = record_date.isoformat()
    if not isinstance(record_date, str):
        raise ValueError("日期格式不正确")
    try:
        parsed_date = date.fromisoformat(record_date)
    except ValueError:
        raise ValueError("日期格式应为 YYYY-MM-DD") from None
    if parsed_date.isoformat() != record_date:
        raise ValueError("日期格式应为 YYYY-MM-DD")

    # 备注可以为空；去掉首尾空格，None 也当作空字符串处理
    note = (note or "").strip()

    conn = get_connection()
    try:
        # 用 ? 占位符传参数，是防止 SQL 注入的标准做法
        cursor = conn.execute(
            """
            INSERT INTO records (user_id, amount, category, date, note)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_id, amount, category, record_date, note),
        )
        conn.commit()
        return cursor.lastrowid
    finally:
        conn.close()


def list_records(user_id, month=None, category=None):
    """查询某个用户的账目，可按月份（YYYY-MM）和分类筛选。

    返回字典列表，按日期倒序、同一天按 ID 倒序（新记的排在前面）。
    """
    # 第一条条件永远是 user_id = ?，这是账目按用户隔离的关键
    sql = "SELECT id, date, category, amount, note FROM records WHERE user_id = ?"
    params = [user_id]

    if month:
        # date 字段是 YYYY-MM-DD，取前 7 个字符就是 YYYY-MM
        sql += " AND substr(date, 1, 7) = ?"
        params.append(month)
    if category:
        sql += " AND category = ?"
        params.append(category)

    sql += " ORDER BY date DESC, id DESC"

    conn = get_connection()
    try:
        rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def list_months(user_id):
    """返回某个用户账目里出现过的所有月份（YYYY-MM），按时间倒序。"""
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT DISTINCT substr(date, 1, 7) AS month
            FROM records
            WHERE user_id = ?
            ORDER BY month DESC
            """,
            (user_id,),
        ).fetchall()
        return [row["month"] for row in rows]
    finally:
        conn.close()


def delete_record(user_id, record_id):
    """删除某个用户自己的一条账目。

    删除成功返回 True；ID 不存在、或者这条账目属于别的用户，都返回 False。
    这样一来，即使有人猜到了别人的账目 ID，也无法删除。
    """
    conn = get_connection()
    try:
        cursor = conn.execute(
            "DELETE FROM records WHERE id = ? AND user_id = ?",
            (record_id, user_id),
        )
        conn.commit()
        # rowcount 是实际被删除的行数：删到 1 行才算成功
        return cursor.rowcount > 0
    finally:
        conn.close()


def category_totals(user_id, month=None):
    """按分类汇总某个用户的金额，返回 {分类: 总金额} 字典。

    可以只统计某个月；没有账目的分类不会出现在字典里，由界面补 0。
    """
    sql = "SELECT category, SUM(amount) AS total FROM records WHERE user_id = ?"
    params = [user_id]
    if month:
        sql += " AND substr(date, 1, 7) = ?"
        params.append(month)
    sql += " GROUP BY category"

    conn = get_connection()
    try:
        rows = conn.execute(sql, params).fetchall()
        return {row["category"]: float(row["total"]) for row in rows}
    finally:
        conn.close()
