# -*- coding: utf-8 -*-
"""
多用户记账本 —— Python + Streamlit + sqlite3

运行方式：
    streamlit run app.py

数据保存在同目录的 ledger.db 文件中，首次运行会自动创建。
每个用户只能看到和操作自己的账目。
"""

from datetime import date

import streamlit as st

import auth
import db

# 下拉框里表示“不筛选”的选项
ALL = "全部"


# ---------------- 一次性提示 ----------------


def set_flash(level, message):
    """把一条提示暂存到 session_state，等下次重跑时再显示。

    为什么不在操作后直接 st.success？因为注册、删除成功后我们会调用
    st.rerun() 让列表、统计等页签一起刷新，直接显示的提示会被这次重跑冲掉。
    先存起来、重跑后显示一次，就能保证“数据刷新了，提示也看得到”。
    """
    st.session_state["flash"] = (level, message)


def show_flash():
    """如果上一步留有提示，就显示出来，并立刻删除，保证只显示一次。"""
    flash = st.session_state.pop("flash", None)
    if not flash:
        return

    level, message = flash
    if level == "success":
        st.success(message)
    elif level == "warning":
        st.warning(message)
    elif level == "error":
        st.error(message)
    else:
        st.info(message)


# ---------------- 登录 / 注册页面 ----------------


def show_auth_page():
    """未登录时显示的唯一页面：登录和注册。"""
    st.title("多用户记账本")
    st.caption("请先登录。没有账号的话，点击“注册”页签创建一个。")

    # 注册成功后会在重跑时显示顶部的成功提示
    show_flash()

    tab_login, tab_register = st.tabs(["登录", "注册"])

    # ---- 登录 ----
    with tab_login:
        with st.form("login_form"):
            login_username = st.text_input("用户名", key="login_username")
            login_password = st.text_input(
                "密码", type="password", key="login_password"
            )
            login_submitted = st.form_submit_button(
                "登录", key="login_submit", type="primary"
            )

        if login_submitted:
            # 先检查基本格式，这样空用户名、短密码能给出具体提示
            error = auth.validate_credentials(login_username, login_password)
            if error:
                st.error(error)
            else:
                user = auth.authenticate(login_username, login_password)
                if user is None:
                    # 不说明是用户名错还是密码错，避免别人试探哪些账号存在
                    st.error("用户名或密码错误")
                else:
                    # 登录状态保存在 session_state 里。
                    # 之后每次重跑（切换页签、点击按钮等）都能读到它。
                    st.session_state["user_id"] = user["id"]
                    st.session_state["username"] = user["username"]
                    st.rerun()

    # ---- 注册 ----
    with tab_register:
        with st.form("register_form", clear_on_submit=True):
            register_username = st.text_input("用户名", key="register_username")
            register_password = st.text_input(
                "密码（至少 4 位）", type="password", key="register_password"
            )
            register_submitted = st.form_submit_button(
                "注册", key="register_submit"
            )

        if register_submitted:
            ok, message = auth.register_user(register_username, register_password)
            if ok:
                # 注册成功不自动登录：存下提示并重跑，让表单清空、提示显示出来
                set_flash("success", message)
                st.rerun()
            else:
                st.error(message)


# ---------------- 记账页面 ----------------


def show_add_tab(user_id):
    """“添加账目”页签。"""
    st.subheader("添加一笔账目")
    st.caption("带 * 的为必填项，备注可以留空。")

    # 上一步成功添加后设置了 reset_add_form 标记，这里在创建输入框之前
    # 把它们的会话状态删掉。控件找不到旧值，就会回到默认值（金额为空、
    # 分类为餐饮、日期为今天、备注为空），效果就是“提交成功后表单清空”。
    if st.session_state.pop("reset_add_form", False):
        for widget_key in ("add_amount", "add_category", "add_date", "add_note"):
            st.session_state.pop(widget_key, None)

    with st.form("add_form"):
        amount = st.number_input(
            "金额（元）*",
            min_value=0.0,
            step=1.0,
            format="%.2f",
            value=None,
            placeholder="请输入金额",
            key="add_amount",
        )
        category = st.selectbox("分类 *", db.CATEGORIES, key="add_category")
        record_date = st.date_input("日期 *", value=date.today(), key="add_date")
        note = st.text_input(
            "备注（可选）", placeholder="例如：午饭", key="add_note"
        )
        submitted = st.form_submit_button(
            "添加", key="add_submit", type="primary"
        )

    if not submitted:
        return

    # 金额为空或为 0 都算无效；负数已被输入框的 min_value 拦住
    if amount is None or amount <= 0:
        st.error("请输入大于 0 的金额")
        return

    try:
        db.add_record(
            user_id,
            amount,
            category,
            record_date.isoformat(),  # 转成 YYYY-MM-DD 字符串保存
            note,
        )
    except ValueError as error:
        # 数据层的校验没通过（正常操作界面不会走到这里）
        st.error(str(error))
        return

    # 记下“下次运行先清空表单”的标记，再保存成功提示并重跑：
    # 重跑后顶部会显示成功提示，输入框已被重置，列表和统计也读到最新数据。
    st.session_state["reset_add_form"] = True
    set_flash(
        "success",
        f"已添加：{record_date.isoformat()} {category} ¥{round(float(amount), 2):.2f}",
    )
    st.rerun()


def show_list_tab(user_id):
    """“查看列表”页签：筛选、表格、合计。"""
    st.subheader("账目列表")

    # 月份选项只来自当前用户自己的账目，别人的月份不会出现在这里
    months = db.list_months(user_id)
    month_options = [ALL] + months

    # 如果之前选中的月份已经没有账目了（例如刚删掉该月最后一条），
    # 就在创建下拉框之前把选择重置为“全部”，避免选中一个不存在的选项
    if st.session_state.get("list_month") not in month_options:
        st.session_state["list_month"] = ALL

    col_month, col_category = st.columns(2)
    with col_month:
        month_choice = st.selectbox(
            "按月份筛选", month_options, key="list_month"
        )
    with col_category:
        category_choice = st.selectbox(
            "按分类筛选", [ALL] + db.CATEGORIES, key="list_category"
        )

    records = db.list_records(
        user_id,
        month=None if month_choice == ALL else month_choice,
        category=None if category_choice == ALL else category_choice,
    )

    if not records:
        st.info("暂无符合条件的账目")
    else:
        # 把查询结果整理成“中文列名 -> 值”的字典列表，交给 st.dataframe 显示
        table_rows = [
            {
                "ID": record["id"],
                "日期": record["date"],
                "分类": record["category"],
                "金额（元）": record["amount"],
                "备注": record["note"],
            }
            for record in records
        ]
        st.dataframe(
            table_rows,
            hide_index=True,
            width="stretch",
            key="records_table",
            column_config={
                "金额（元）": st.column_config.NumberColumn(format="%.2f"),
            },
        )

    # 合计只统计当前筛选出来的记录，始终显示在表格下方
    total = round(sum(record["amount"] for record in records), 2)
    st.markdown(f"**合计：¥{total:.2f}**（共 {len(records)} 条）")


def show_delete_tab(user_id):
    """“删除账目”页签。"""
    st.subheader("删除账目")
    st.caption("可以先在“查看列表”页签中确认要删除账目的 ID。")

    record_id = st.number_input(
        "要删除的账目 ID",
        min_value=1,
        step=1,
        value=1,
        key="delete_id",
    )

    if st.button("删除", key="delete_submit", type="primary"):
        # 只删除属于当前用户的账目；别人的 ID 或不存在的 ID 都返回 False
        if db.delete_record(user_id, int(record_id)):
            set_flash("success", f"已删除 ID 为 {int(record_id)} 的账目")
            st.rerun()
        else:
            # 只给出警告，不抛出异常，页面继续正常显示
            st.warning(f"没有找到 ID 为 {int(record_id)} 的账目，可能已被删除或不属于当前用户")


def show_stats_tab(user_id):
    """“分类统计”页签：柱状图 + 统计表 + 合计。"""
    st.subheader("分类统计")

    months = db.list_months(user_id)
    month_options = [ALL] + months

    # 和列表页一样：如果选中的月份已没有数据，先重置为“全部”
    if st.session_state.get("stats_month") not in month_options:
        st.session_state["stats_month"] = ALL

    month_choice = st.selectbox("按月份筛选", month_options, key="stats_month")
    totals = db.category_totals(
        user_id, month=None if month_choice == ALL else month_choice
    )

    # 补齐 6 个分类：某个分类没有账目也显示为 0，柱状图和表格的顺序保持一致
    amounts = {
        category: round(float(totals.get(category, 0.0)), 2)
        for category in db.CATEGORIES
    }
    total = round(sum(amounts.values()), 2)

    # 柱状图：每个分类一根柱子。不引入 pandas，直接把字典列表交给 Streamlit
    chart_data = [
        {"分类": category, "金额（元）": amounts[category]}
        for category in db.CATEGORIES
    ]
    st.bar_chart(chart_data, x="分类", y="金额（元）", sort=False)

    # 统计表：金额、占比。总额为 0 时占比全部记为 0.0%，避免除以 0
    table_rows = []
    for category in db.CATEGORIES:
        percent = amounts[category] / total * 100 if total > 0 else 0.0
        table_rows.append(
            {
                "分类": category,
                "金额（元）": amounts[category],
                "占比": f"{percent:.1f}%",
            }
        )

    st.dataframe(
        table_rows,
        hide_index=True,
        width="stretch",
        key="stats_table",
        column_config={
            "金额（元）": st.column_config.NumberColumn(format="%.2f"),
        },
    )
    st.markdown(f"**合计：¥{total:.2f}**")


def show_ledger_page(user):
    """已登录时显示的主页面：顶部用户信息 + 四个记账页签。"""
    col_user, col_logout = st.columns([4, 1])
    with col_user:
        st.title("多用户记账本")
        st.markdown(f"当前用户：**{user['username']}**")
    with col_logout:
        # 按钮上方留一点空白，让它在视觉上和用户名大致对齐
        st.write("")
        if st.button("退出登录", key="logout"):
            # 清空所有会话数据：登录身份、筛选条件、一次性提示全部去掉
            st.session_state.clear()
            st.rerun()

    # 显示上一步操作留下的提示（例如“已添加”“已删除”）
    show_flash()

    tab_add, tab_list, tab_delete, tab_stats = st.tabs(
        ["添加账目", "查看列表", "删除账目", "分类统计"]
    )
    with tab_add:
        show_add_tab(user["id"])
    with tab_list:
        show_list_tab(user["id"])
    with tab_delete:
        show_delete_tab(user["id"])
    with tab_stats:
        show_stats_tab(user["id"])


# ---------------- 入口 ----------------


def main():
    # set_page_config 必须是本次运行中第一条 Streamlit 命令
    st.set_page_config(page_title="多用户记账本", page_icon="💰", layout="centered")

    # 确保数据表存在；首次运行会自动创建数据库文件
    db.init_db()

    # 有没有 user_id 是判断“是否已登录”的唯一依据：
    # 无 user_id 时只渲染登录/注册页，记账相关的控件根本不会创建。
    if "user_id" not in st.session_state:
        show_auth_page()
    else:
        user = {
            "id": st.session_state["user_id"],
            "username": st.session_state.get("username", ""),
        }
        show_ledger_page(user)


if __name__ == "__main__":
    main()
