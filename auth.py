# -*- coding: utf-8 -*-
"""
认证模块：密码哈希、注册、登录校验。

这一层不依赖 Streamlit，只处理“账号和密码是否正确”。
"""

import hashlib
import hmac
import secrets
import sqlite3

import db

# 密码最短长度，注册和登录表单共用
MIN_PASSWORD_LENGTH = 4


def hash_password(password):
    """把明文密码变成“盐$摘要”字符串，用于存进数据库。

    做法：
    1. 用 secrets.token_hex 生成 16 字节（32 个十六进制字符）的随机盐。
       每个账号的盐都不同，所以相同的密码两次注册得到的哈希也不同。
    2. 把“盐 + 密码”拼起来做 SHA-256，得到 64 位十六进制摘要。
    3. 用 $ 把盐和摘要连起来保存，验证时再拆开。

    数据库里只保存返回值，从不保存 password 本身。
    """
    salt = secrets.token_hex(16)
    digest = hashlib.sha256((salt + password).encode("utf-8")).hexdigest()
    return f"{salt}${digest}"


def verify_password(password, stored_hash):
    """检查明文密码和数据库里的哈希是否匹配，匹配返回 True。

    用保存的盐重新计算一次摘要，再用 hmac.compare_digest 比较。
    它比较两个字符串时不会因为“前几位是否相同”而提前结束，
    可以避免通过响应时间猜测哈希内容。
    """
    try:
        salt, saved_digest = stored_hash.split("$", 1)
    except (AttributeError, ValueError):
        # 哈希格式不对（不是“盐$摘要”），一律当作验证失败，而不是让程序报错
        return False
    if not salt or not saved_digest:
        return False

    digest = hashlib.sha256((salt + password).encode("utf-8")).hexdigest()
    return hmac.compare_digest(digest, saved_digest)


def validate_credentials(username, password):
    """检查用户名和密码的基本格式。

    合格返回 None；不合格返回一句可以直接显示给用户的中文提示。
    """
    if not (username or "").strip():
        return "用户名不能为空"
    if len(password or "") < MIN_PASSWORD_LENGTH:
        return f"密码至少需要 {MIN_PASSWORD_LENGTH} 位"
    return None


def register_user(username, password):
    """注册新用户，返回 (是否成功, 提示信息)。

    先做格式校验，再检查用户名是否重复，最后把加盐哈希写入数据库。
    注册成功后不会自动登录，用户需要自己到“登录”页签登录。
    """
    username = (username or "").strip()

    # 1. 基本格式校验
    error = validate_credentials(username, password)
    if error:
        return False, error

    # 2. 哈希密码后写入数据库
    try:
        db.create_user(username, hash_password(password))
    except sqlite3.IntegrityError:
        # username 列有 UNIQUE 约束，重复时 INSERT 会失败并抛出这个异常。
        # 交给数据库判重（而不是先查再插）可以避免两个请求同时注册同一个名字。
        return False, "用户名已存在，请换一个"

    return True, f"注册成功！请前往“登录”页签，用 {username} 登录"


def authenticate(username, password):
    """校验登录信息，成功返回用户字典，失败返回 None。

    调用前界面应先用 validate_credentials 检查基本格式。
    这里不管是“用户不存在”还是“密码错误”，都返回 None，
    界面统一提示“用户名或密码错误”，不告诉对方究竟是哪一项错了。
    """
    username = (username or "").strip()
    user = db.get_user_by_username(username)
    if user is None:
        return None
    if not verify_password(password or "", user["password_hash"]):
        return None

    # 只把 id 和 username 交给界面，密码哈希不进入会话状态
    return {"id": user["id"], "username": user["username"]}
