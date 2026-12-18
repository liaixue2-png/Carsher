# -*- coding: utf-8 -*-
"""
多用户记账本自测脚本。

运行方式：
    python -m unittest -v test_app.py

全部界面测试都使用 Streamlit 自带的 AppTest，不需要启动浏览器。
每个测试都会把 LEDGER_DB_PATH 指向一个临时数据库，
所以不会读写真实的 ledger.db，也不会留下测试账号和账目。
"""

import json
import os
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from streamlit.testing.v1 import AppTest

import auth
import db

APP_PATH = str(Path(__file__).resolve().with_name("app.py"))
RUN_TIMEOUT = 20  # 单次运行最长等待秒数


class AppTestCase(unittest.TestCase):
    """所有界面测试的公共部分：准备临时数据库、封装常用操作。"""

    def setUp(self):
        # 记下原来的环境变量，测试结束后恢复，避免影响别的测试
        self._old_db_env = os.environ.get("LEDGER_DB_PATH")

        # 创建一个临时目录，数据库文件此时还不存在，由应用首次运行时创建
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp_dir.name, "test_ledger.db")
        os.environ["LEDGER_DB_PATH"] = self.db_path

    def tearDown(self):
        if self._old_db_env is None:
            os.environ.pop("LEDGER_DB_PATH", None)
        else:
            os.environ["LEDGER_DB_PATH"] = self._old_db_env
        self._tmp_dir.cleanup()

    # ---------- 启动与断言 ----------

    def start_app(self):
        """用全新的会话运行 app.py，返回 AppTest 对象。"""
        at = AppTest.from_file(APP_PATH)
        at.run(timeout=RUN_TIMEOUT)
        self.assert_no_exception(at)
        return at

    def assert_no_exception(self, at):
        """确认页面上没有未捕获的异常。"""
        self.assertEqual(
            len(at.exception),
            0,
            [element.value for element in at.exception],
        )

    def query_db(self, sql, params=()):
        """直接查询数据库，用来核对界面操作是否真的写对了数据。"""
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    # ---------- 用户操作 ----------

    def register(self, at, username, password):
        at.text_input(key="register_username").input(username)
        at.text_input(key="register_password").input(password)
        at.button(key="register_submit").click().run(timeout=RUN_TIMEOUT)

    def login(self, at, username, password):
        at.text_input(key="login_username").input(username)
        at.text_input(key="login_password").input(password)
        at.button(key="login_submit").click().run(timeout=RUN_TIMEOUT)

    def register_and_login(self, at, username="alice", password="pass1234"):
        self.register(at, username, password)
        self.login(at, username, password)
        self.assert_no_exception(at)

    def open_ledger_as(self, username="alice", password="pass1234"):
        """启动应用、注册并登录，停在记账页面。"""
        at = self.start_app()
        self.register_and_login(at, username, password)
        return at

    def logout(self, at):
        at.button(key="logout").click().run(timeout=RUN_TIMEOUT)

    # ---------- 记账操作 ----------

    def add_via_form(self, at, amount, category, record_date, note):
        """通过页面表单添加账目。amount 传 None 表示不填金额直接提交。"""
        if amount is not None:
            at.number_input(key="add_amount").set_value(amount)
        at.selectbox(key="add_category").select(category)
        at.date_input(key="add_date").set_value(record_date)
        at.text_input(key="add_note").input(note)
        at.button(key="add_submit").click().run(timeout=RUN_TIMEOUT)

    def delete_via_form(self, at, record_id):
        at.number_input(key="delete_id").set_value(record_id)
        at.button(key="delete_submit").click().run(timeout=RUN_TIMEOUT)

    # ---------- 读取页面内容 ----------

    def records_table(self, at):
        """取出账目列表表格，返回字典列表；没有表格时返回空列表。"""
        for frame in at.dataframe:
            value = frame.value
            if list(value.columns) == ["ID", "日期", "分类", "金额（元）", "备注"]:
                return value.to_dict("records")
        return []

    def stats_table(self, at):
        """取出分类统计表格，返回字典列表。"""
        for frame in at.dataframe:
            value = frame.value
            if list(value.columns) == ["分类", "金额（元）", "占比"]:
                return value.to_dict("records")
        return []

    def list_total_text(self, at):
        """账目列表底部的合计文字，例如 **合计：¥35.50**（共 1 条）。"""
        texts = [
            element.value
            for element in at.markdown
            if element.value.startswith("**合计：¥") and "共" in element.value
        ]
        self.assertEqual(len(texts), 1, "账目列表底部应该有一条合计")
        return texts[0]

    def stats_total_text(self, at):
        """分类统计底部的合计文字。"""
        texts = [
            element.value
            for element in at.markdown
            if element.value.startswith("**合计：¥") and "共" not in element.value
        ]
        self.assertEqual(len(texts), 1, "分类统计底部应该有一条合计")
        return texts[0]

    def bar_charts(self, at):
        """返回页面里所有柱状图的 Vega-Lite 配置（已解析成字典）。"""
        charts = at.get("vega_lite_chart")
        return [json.loads(chart.proto.spec) for chart in charts]

    def assert_bar_chart_rendered(self, at):
        """确认页面上有一张以“分类”为横轴、“金额（元）”为纵轴的柱状图。"""
        charts = self.bar_charts(at)
        self.assertEqual(len(charts), 1, "分类统计页应该渲染一张柱状图")
        spec = charts[0]
        self.assertEqual(spec["mark"]["type"], "bar")
        self.assertEqual(spec["encoding"]["x"]["field"], "分类")
        self.assertEqual(spec["encoding"]["y"]["field"], "金额（元）")

    def assert_list_total(self, at, amount, count):
        self.assertEqual(
            self.list_total_text(at), f"**合计：¥{amount:.2f}**（共 {count} 条）"
        )

    def assert_stats_total(self, at, amount):
        self.assertEqual(self.stats_total_text(at), f"**合计：¥{amount:.2f}**")


class InitAndAuthTests(AppTestCase):
    """建库、未登录拦截、注册、登录、密码存储、退出。"""

    def test_first_run_creates_database_and_hides_ledger_when_logged_out(self):
        # 启动前数据库文件不存在
        self.assertFalse(os.path.exists(self.db_path))

        at = self.start_app()

        # 1. 首次运行自动创建了数据库文件和两张表、索引
        self.assertTrue(os.path.exists(self.db_path))
        objects = {
            (row[0], row[1])
            for row in self.query_db(
                "SELECT type, name FROM sqlite_master WHERE type IN ('table', 'index')"
            )
        }
        self.assertIn(("table", "users"), objects)
        self.assertIn(("table", "records"), objects)
        self.assertIn(("index", "idx_records_user_date"), objects)

        # 2. 未登录时只有登录/注册界面，会话里没有用户身份
        self.assertNotIn("user_id", at.session_state)
        self.assertEqual([tab.label for tab in at.tabs], ["登录", "注册"])
        self.assertEqual(
            sorted(button.key for button in at.button),
            ["login_submit", "register_submit"],
        )
        self.assertEqual(len(at.number_input), 0)
        self.assertEqual(len(at.selectbox), 0)
        self.assertEqual(len(at.dataframe), 0)
        self.assertEqual(len(self.bar_charts(at)), 0)
        self.assertNotIn("添加账目", [item.value for item in at.subheader])
        self.assertNotIn("账目列表", [item.value for item in at.subheader])

    def test_old_database_is_upgraded_without_losing_old_records(self):
        # 手工造一个旧版单用户数据库：records 表没有 user_id
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            """
            CREATE TABLE records (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                amount   REAL    NOT NULL,
                category TEXT    NOT NULL,
                date     TEXT    NOT NULL,
                note     TEXT    DEFAULT ''
            )
            """
        )
        conn.execute(
            "INSERT INTO records (amount, category, date, note) VALUES (?, ?, ?, ?)",
            (12.5, "餐饮", "2026-10-01", "旧账目"),
        )
        conn.commit()
        conn.close()

        at = self.start_app()

        # 旧表补上了 user_id 列，旧数据仍然在，只是 user_id 为空
        columns = [row[1] for row in self.query_db("PRAGMA table_info(records)")]
        self.assertIn("user_id", columns)
        old_rows = self.query_db("SELECT amount, note, user_id FROM records")
        self.assertEqual(old_rows, [(12.5, "旧账目", None)])

        # 新注册的用户看不到旧账目
        self.register_and_login(at)
        self.assertEqual(self.records_table(at), [])
        self.assert_list_total(at, 0, 0)

    def test_registration_validation(self):
        at = self.start_app()

        # 用户名和密码都为空
        self.register(at, "", "")
        self.assert_no_exception(at)
        self.assertIn("用户名不能为空", [item.value for item in at.error])

        # 用户名只有空格也算空
        self.register(at, "   ", "pass1234")
        self.assertIn("用户名不能为空", [item.value for item in at.error])

        # 密码只有 3 位
        self.register(at, "alice", "123")
        self.assertIn("密码至少需要 4 位", [item.value for item in at.error])

        # 校验失败时数据库里不应有任何用户，也没有登录
        self.assertEqual(self.query_db("SELECT COUNT(*) FROM users")[0][0], 0)
        self.assertNotIn("user_id", at.session_state)

    def test_duplicate_username_is_rejected_ignoring_case(self):
        at = self.start_app()

        self.register(at, "Alice", "pass1234")
        self.assert_no_exception(at)
        self.assertTrue(any("注册成功" in item.value for item in at.success))
        # 注册成功不会自动登录，仍然停留在登录/注册页
        self.assertNotIn("user_id", at.session_state)

        # 换一个大小写不同、但本质相同的用户名，应提示已存在
        self.register(at, "alice", "another123")
        self.assert_no_exception(at)
        self.assertTrue(any("用户名已存在" in item.value for item in at.error))

        self.assertEqual(self.query_db("SELECT COUNT(*) FROM users")[0][0], 1)

    def test_password_is_stored_as_salted_sha256_not_plaintext(self):
        # 直接验证哈希函数：同一密码两次结果不同，都不含明文，且能正确校验
        first = auth.hash_password("samepass")
        second = auth.hash_password("samepass")
        self.assertNotEqual(first, second)
        self.assertNotIn("samepass", first)
        self.assertNotIn("samepass", second)

        for stored in (first, second):
            salt, digest = stored.split("$")
            self.assertEqual(len(salt), 32)    # 16 字节盐的十六进制表示
            self.assertEqual(len(digest), 64)  # SHA-256 摘要的十六进制表示

        self.assertTrue(auth.verify_password("samepass", first))
        self.assertFalse(auth.verify_password("wrongpass", first))
        self.assertFalse(auth.verify_password("samepass", "坏掉的哈希"))

        # 通过界面注册后，数据库里存的确实是哈希而不是明文
        at = self.start_app()
        self.register(at, "alice", "pass1234")
        stored = self.query_db("SELECT password_hash FROM users WHERE username = ?", ("alice",))[0][0]
        self.assertNotIn("pass1234", stored)
        self.assertEqual(len(stored.split("$")), 2)
        self.assertTrue(auth.verify_password("pass1234", stored))

    def test_login_validation_errors_and_success_keeps_login_on_rerun(self):
        at = self.start_app()
        self.register(at, "alice", "pass1234")

        # 空用户名
        self.login(at, "", "pass1234")
        self.assertIn("用户名不能为空", [item.value for item in at.error])
        self.assertNotIn("user_id", at.session_state)

        # 密码少于 4 位
        self.login(at, "alice", "123")
        self.assertIn("密码至少需要 4 位", [item.value for item in at.error])
        self.assertNotIn("user_id", at.session_state)

        # 密码错误：只给统一提示，不进入记账页
        self.login(at, "alice", "wrong123")
        self.assert_no_exception(at)
        self.assertIn("用户名或密码错误", [item.value for item in at.error])
        self.assertNotIn("user_id", at.session_state)

        # 用户名不存在：同样的统一提示
        self.login(at, "nobody", "pass1234")
        self.assertIn("用户名或密码错误", [item.value for item in at.error])

        # 正确登录：进入记账页，显示用户名和退出按钮
        self.login(at, "alice", "pass1234")
        self.assert_no_exception(at)
        self.assertEqual(at.session_state["username"], "alice")
        self.assertIn("user_id", at.session_state)
        self.assertIn("当前用户：**alice**", [item.value for item in at.markdown])
        self.assertIn("logout", [button.key for button in at.button])
        self.assertEqual(
            [tab.label for tab in at.tabs],
            ["添加账目", "查看列表", "删除账目", "分类统计"],
        )

        # 再执行一次（模拟切换页签、点击控件引起的重跑），登录状态不丢失
        at.run(timeout=RUN_TIMEOUT)
        self.assert_no_exception(at)
        self.assertIn("user_id", at.session_state)
        self.assertEqual(at.session_state["username"], "alice")
        self.assertIn("logout", [button.key for button in at.button])
        self.assertIn("add_submit", [button.key for button in at.button])

    def test_logout_clears_login_and_hides_ledger(self):
        at = self.open_ledger_as()
        self.add_via_form(at, 20, "交通", date(2026, 12, 1), "地铁")
        self.assert_no_exception(at)

        self.logout(at)
        self.assert_no_exception(at)

        # 回到登录/注册页，内存里不再有用户身份和记账控件
        self.assertNotIn("user_id", at.session_state)
        self.assertNotIn("username", at.session_state)
        self.assertEqual([tab.label for tab in at.tabs], ["登录", "注册"])
        self.assertNotIn("add_submit", [button.key for button in at.button])
        self.assertNotIn("logout", [button.key for button in at.button])
        self.assertEqual(len(at.number_input), 0)
        self.assertEqual(len(at.dataframe), 0)


class LedgerFlowTests(AppTestCase):
    """登录后的完整流程：添加、列表、筛选、合计、删除、统计。"""

    def test_full_flow_add_filter_stats_delete(self):
        # ---------- 注册并登录 ----------
        at = self.start_app()
        self.register(at, "alice", "pass1234")
        self.login(at, "alice", "pass1234")
        self.assert_no_exception(at)
        user_id = at.session_state["user_id"]

        # ---------- 添加：成功后表单清空并提示 ----------
        self.add_via_form(at, 35.5, "餐饮", date(2026, 12, 1), "午饭")
        self.assert_no_exception(at)
        self.assertEqual(
            [item.value for item in at.success],
            ["已添加：2026-12-01 餐饮 ¥35.50"],
        )
        # 金额回到空、备注为空、分类和日期回到默认值
        self.assertIsNone(at.number_input(key="add_amount").value)
        self.assertEqual(at.text_input(key="add_note").value, "")
        self.assertEqual(at.selectbox(key="add_category").value, "餐饮")
        self.assertEqual(at.date_input(key="add_date").value, date.today())

        # 数据库里确实多了一条，并且挂在当前用户名下
        rows = self.query_db("SELECT user_id, amount, category, date, note FROM records")
        self.assertEqual(rows, [(user_id, 35.5, "餐饮", "2026-12-01", "午饭")])

        # 再添加两条，覆盖不同月份和分类
        self.add_via_form(at, 20, "交通", date(2026, 12, 5), "地铁")
        self.add_via_form(at, 30, "餐饮", date(2026, 11, 10), "聚餐")
        self.assert_no_exception(at)
        self.assertEqual(self.query_db("SELECT COUNT(*) FROM records")[0][0], 3)

        # ---------- 查看列表：全部记录，新日期在前，底部合计 ----------
        records = self.records_table(at)
        self.assertEqual([row["备注"] for row in records], ["地铁", "午饭", "聚餐"])
        self.assertEqual([row["分类"] for row in records], ["交通", "餐饮", "餐饮"])
        self.assertEqual([row["金额（元）"] for row in records], [20.0, 35.5, 30.0])
        self.assertEqual(
            [row["日期"] for row in records], ["2026-12-05", "2026-12-01", "2026-11-10"]
        )
        self.assert_list_total(at, 85.5, 3)

        # ---------- 筛选：月份、分类、两者组合、切回全部 ----------
        self.assertEqual(
            at.selectbox(key="list_month").options, ["全部", "2026-12", "2026-11"]
        )

        at.selectbox(key="list_month").select("2026-12").run(timeout=RUN_TIMEOUT)
        self.assert_no_exception(at)
        self.assertEqual([row["备注"] for row in self.records_table(at)], ["地铁", "午饭"])
        self.assert_list_total(at, 55.5, 2)

        at.selectbox(key="list_category").select("餐饮").run(timeout=RUN_TIMEOUT)
        self.assert_no_exception(at)
        self.assertEqual([row["备注"] for row in self.records_table(at)], ["午饭"])
        self.assert_list_total(at, 35.5, 1)

        at.selectbox(key="list_month").select("2026-11").run(timeout=RUN_TIMEOUT)
        self.assert_no_exception(at)
        self.assertEqual([row["备注"] for row in self.records_table(at)], ["聚餐"])
        self.assert_list_total(at, 30.0, 1)

        at.selectbox(key="list_category").select("全部").run(timeout=RUN_TIMEOUT)
        self.assertEqual([row["备注"] for row in self.records_table(at)], ["聚餐"])
        self.assert_list_total(at, 30.0, 1)

        at.selectbox(key="list_month").select("全部").run(timeout=RUN_TIMEOUT)
        self.assert_no_exception(at)
        self.assertEqual(len(self.records_table(at)), 3)
        self.assert_list_total(at, 85.5, 3)

        # ---------- 分类统计（全部月份） ----------
        stats = self.stats_table(at)
        self.assertEqual(
            [row["分类"] for row in stats],
            ["餐饮", "交通", "购物", "娱乐", "居住", "其他"],
        )
        by_category = {row["分类"]: row for row in stats}
        self.assertEqual(by_category["餐饮"]["金额（元）"], 65.5)
        self.assertEqual(by_category["交通"]["金额（元）"], 20.0)
        for empty_category in ("购物", "娱乐", "居住", "其他"):
            self.assertEqual(by_category[empty_category]["金额（元）"], 0.0)
        # 65.5 / 85.5 = 76.6%，20 / 85.5 = 23.4%
        self.assertEqual(by_category["餐饮"]["占比"], "76.6%")
        self.assertEqual(by_category["交通"]["占比"], "23.4%")
        self.assertEqual(by_category["购物"]["占比"], "0.0%")
        self.assert_stats_total(at, 85.5)
        self.assert_bar_chart_rendered(at)

        # ---------- 分类统计（只看 12 月） ----------
        at.selectbox(key="stats_month").select("2026-12").run(timeout=RUN_TIMEOUT)
        self.assert_no_exception(at)
        by_category = {row["分类"]: row for row in self.stats_table(at)}
        self.assertEqual(by_category["餐饮"]["金额（元）"], 35.5)
        self.assertEqual(by_category["餐饮"]["占比"], "64.0%")
        self.assertEqual(by_category["交通"]["金额（元）"], 20.0)
        self.assertEqual(by_category["交通"]["占比"], "36.0%")
        self.assert_stats_total(at, 55.5)
        self.assert_bar_chart_rendered(at)

        at.selectbox(key="stats_month").select("全部").run(timeout=RUN_TIMEOUT)
        self.assert_stats_total(at, 85.5)

        # ---------- 删除不存在的 ID：只给警告，不报错 ----------
        self.delete_via_form(at, 999)
        self.assert_no_exception(at)
        self.assertTrue(
            any("没有找到 ID 为 999 的账目" in item.value for item in at.warning)
        )
        self.assertEqual(self.query_db("SELECT COUNT(*) FROM records")[0][0], 3)

        # ---------- 删除自己的账目：成功提示，列表、合计、统计同步更新 ----------
        target_id = next(row["ID"] for row in self.records_table(at) if row["备注"] == "午饭")
        self.delete_via_form(at, target_id)
        self.assert_no_exception(at)
        self.assertEqual([item.value for item in at.success], [f"已删除 ID 为 {target_id} 的账目"])
        self.assertEqual([item.value for item in at.warning], [])
        self.assertEqual(self.query_db("SELECT COUNT(*) FROM records")[0][0], 2)

        records = self.records_table(at)
        self.assertEqual([row["备注"] for row in records], ["地铁", "聚餐"])
        self.assert_list_total(at, 50.0, 2)

        by_category = {row["分类"]: row for row in self.stats_table(at)}
        self.assertEqual(by_category["餐饮"]["金额（元）"], 30.0)
        self.assertEqual(by_category["餐饮"]["占比"], "60.0%")
        self.assertEqual(by_category["交通"]["金额（元）"], 20.0)
        self.assertEqual(by_category["交通"]["占比"], "40.0%")
        self.assert_stats_total(at, 50.0)
        self.assert_bar_chart_rendered(at)

    def test_invalid_amount_is_rejected_without_inserting(self):
        at = self.open_ledger_as()

        # 不填金额直接提交
        self.add_via_form(at, None, "餐饮", date(2026, 12, 1), "没填金额")
        self.assert_no_exception(at)
        self.assertIn("请输入大于 0 的金额", [item.value for item in at.error])
        self.assertEqual(self.query_db("SELECT COUNT(*) FROM records")[0][0], 0)

        # 金额填 0
        self.add_via_form(at, 0.0, "餐饮", date(2026, 12, 1), "零元")
        self.assert_no_exception(at)
        self.assertIn("请输入大于 0 的金额", [item.value for item in at.error])
        self.assertEqual(self.query_db("SELECT COUNT(*) FROM records")[0][0], 0)
        self.assertEqual(self.records_table(at), [])

    def test_stats_with_no_records_is_all_zero(self):
        at = self.open_ledger_as()

        stats = self.stats_table(at)
        self.assertEqual(len(stats), 6)
        for row in stats:
            self.assertEqual(row["金额（元）"], 0.0)
            self.assertEqual(row["占比"], "0.0%")
        self.assert_stats_total(at, 0.0)
        self.assert_bar_chart_rendered(at)
        # 列表为空时显示提示，合计仍为 0
        self.assertIn("暂无符合条件的账目", [item.value for item in at.info])
        self.assert_list_total(at, 0.0, 0)

    def test_month_filter_resets_when_last_record_of_that_month_is_deleted(self):
        at = self.open_ledger_as()
        self.add_via_form(at, 9.9, "其他", date(2026, 11, 11), "唯一一条")
        self.assert_no_exception(at)
        record_id = self.query_db("SELECT id FROM records")[0][0]

        # 列表和统计都选中 2026-11
        at.selectbox(key="list_month").select("2026-11").run(timeout=RUN_TIMEOUT)
        at.selectbox(key="stats_month").select("2026-11").run(timeout=RUN_TIMEOUT)
        self.assertEqual(at.selectbox(key="list_month").value, "2026-11")
        self.assertEqual(at.selectbox(key="stats_month").value, "2026-11")

        # 删掉这个月唯一的账目后，月份选项里不再有 2026-11
        self.delete_via_form(at, record_id)
        self.assert_no_exception(at)
        self.assertEqual(at.selectbox(key="list_month").options, ["全部"])
        self.assertEqual(at.selectbox(key="list_month").value, "全部")
        self.assertEqual(at.selectbox(key="stats_month").options, ["全部"])
        self.assertEqual(at.selectbox(key="stats_month").value, "全部")
        self.assert_list_total(at, 0.0, 0)
        self.assert_stats_total(at, 0.0)
        self.assert_bar_chart_rendered(at)


class MultiUserIsolationTests(AppTestCase):
    """账目按用户隔离：看不到、筛不到、删不掉别人的数据。"""

    def test_two_users_cannot_see_or_delete_each_others_records(self):
        # ---------- Alice 注册、登录、记一笔 12 月的账 ----------
        at = self.open_ledger_as("alice", "pass1234")
        self.add_via_form(at, 50, "餐饮", date(2026, 12, 1), "Alice午饭")
        self.assert_no_exception(at)
        alice_record_id = self.query_db(
            "SELECT id FROM records WHERE note = ?", ("Alice午饭",)
        )[0][0]

        # ---------- 退出，Bob 注册并登录 ----------
        self.logout(at)
        self.register_and_login(at, "bob", "bobpass")
        self.assertNotIn("Alice午饭", [row.get("备注") for row in self.records_table(at)])

        # Bob 的列表、月份选项、统计里都没有 Alice 的数据
        self.assertEqual(self.records_table(at), [])
        self.assertIn("暂无符合条件的账目", [item.value for item in at.info])
        self.assert_list_total(at, 0, 0)
        self.assertEqual(at.selectbox(key="list_month").options, ["全部"])
        self.assertEqual(at.selectbox(key="stats_month").options, ["全部"])
        for row in self.stats_table(at):
            self.assertEqual(row["金额（元）"], 0.0)
            self.assertEqual(row["占比"], "0.0%")
        self.assert_stats_total(at, 0.0)

        # Bob 猜到了 Alice 的账目 ID，也删不掉，只会看到“没有找到”
        self.delete_via_form(at, alice_record_id)
        self.assert_no_exception(at)
        self.assertTrue(
            any(
                f"没有找到 ID 为 {alice_record_id} 的账目" in item.value
                for item in at.warning
            )
        )
        self.assertEqual(
            self.query_db("SELECT COUNT(*) FROM records WHERE id = ?", (alice_record_id,))[0][0],
            1,
        )

        # ---------- Bob 添加自己的账目（另一个月份、另一个分类） ----------
        self.add_via_form(at, 9.9, "购物", date(2026, 11, 20), "Bob纸巾")
        self.assert_no_exception(at)
        self.assertEqual([row["备注"] for row in self.records_table(at)], ["Bob纸巾"])
        self.assert_list_total(at, 9.9, 1)
        self.assertEqual(at.selectbox(key="list_month").options, ["全部", "2026-11"])
        by_category = {row["分类"]: row for row in self.stats_table(at)}
        self.assertEqual(by_category["购物"]["金额（元）"], 9.9)
        self.assertEqual(by_category["购物"]["占比"], "100.0%")
        self.assertEqual(by_category["餐饮"]["金额（元）"], 0.0)
        self.assert_stats_total(at, 9.9)

        # ---------- Bob 退出，Alice 重新登录 ----------
        self.logout(at)
        self.login(at, "alice", "pass1234")
        self.assert_no_exception(at)
        self.assertEqual(at.session_state["username"], "alice")

        # Alice 只看到自己的“Alice午饭”，看不到 Bob 的账目和月份
        self.assertEqual([row["备注"] for row in self.records_table(at)], ["Alice午饭"])
        self.assert_list_total(at, 50, 1)
        self.assertEqual(at.selectbox(key="list_month").options, ["全部", "2026-12"])
        by_category = {row["分类"]: row for row in self.stats_table(at)}
        self.assertEqual(by_category["餐饮"]["金额（元）"], 50.0)
        self.assertEqual(by_category["餐饮"]["占比"], "100.0%")
        self.assertEqual(by_category["购物"]["金额（元）"], 0.0)
        self.assert_stats_total(at, 50.0)

        # 数据库里两条账目分别挂在两个不同的 user_id 下
        owners = self.query_db(
            "SELECT u.username, r.note FROM records r JOIN users u ON u.id = r.user_id ORDER BY r.id"
        )
        self.assertEqual(owners, [("alice", "Alice午饭"), ("bob", "Bob纸巾")])


class DatabaseRuleTests(AppTestCase):
    """不经过界面，直接检查数据层的校验和隔离，防止以后改坏。"""

    def test_data_layer_validates_and_scopes_by_user(self):
        db.init_db()
        alice_id = db.create_user("alice", "hash-a")
        bob_id = db.create_user("bob", "hash-b")

        # 金额四舍五入到分；日期也接受 date 对象
        record_id = db.add_record(alice_id, 12.3456, "餐饮", date(2026, 12, 1), " 午饭 ")
        saved = db.list_records(alice_id)
        self.assertEqual(saved[0]["amount"], 12.35)
        self.assertEqual(saved[0]["note"], "午饭")

        # 非法数据一律抛出 ValueError，不会写进数据库
        bad_inputs = [
            (0, "餐饮", "2026-12-01"),
            (-5, "餐饮", "2026-12-01"),
            (10, "不存在的分类", "2026-12-01"),
            (10, "餐饮", "2026/12/01"),
            (10, "餐饮", "2026-02-30"),
        ]
        for amount, category, record_date in bad_inputs:
            with self.subTest(amount=amount, category=category, record_date=record_date):
                with self.assertRaises(ValueError):
                    db.add_record(alice_id, amount, category, record_date, "")
        self.assertEqual(len(db.list_records(alice_id)), 1)

        # Bob 查不到、统计不到、也删不掉 Alice 的账目
        self.assertEqual(db.list_records(bob_id), [])
        self.assertEqual(db.list_months(bob_id), [])
        self.assertEqual(db.category_totals(bob_id), {})
        self.assertFalse(db.delete_record(bob_id, record_id))
        self.assertEqual(len(db.list_records(alice_id)), 1)

        # Alice 自己能按月份、分类筛选和统计，也能删掉自己的账目
        self.assertEqual(db.list_months(alice_id), ["2026-12"])
        self.assertEqual(len(db.list_records(alice_id, month="2026-12")), 1)
        self.assertEqual(len(db.list_records(alice_id, month="2026-11")), 0)
        self.assertEqual(len(db.list_records(alice_id, category="餐饮")), 1)
        self.assertEqual(len(db.list_records(alice_id, category="交通")), 0)
        self.assertAlmostEqual(db.category_totals(alice_id)["餐饮"], 12.35)
        self.assertTrue(db.delete_record(alice_id, record_id))
        self.assertFalse(db.delete_record(alice_id, record_id))


if __name__ == "__main__":
    unittest.main(verbosity=2)
