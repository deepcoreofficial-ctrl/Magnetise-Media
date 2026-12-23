"""Account access: the client can log in to the accounts that post for their campaign.

Passwords are stored encrypted (Fernet, key OAUTH_ENC_KEY). Every reveal is logged.
Flow:  admin saves login + password  ->  client presses "See password" and logs in  ->  client confirms
"Logged in", or reports "Verification required"  ->  admin + Discord logs channel are alerted  ->
admin replies (code or any text) from Discord or the admin panel  ->  client sees the reply.

Registered from app.py:  account_access.register(app, mysql, BOT_SECRET, notify, admin_recipients, is_super)
"""
import os
from flask import request, jsonify, session

_READY = False


def _fernet():
    from cryptography.fernet import Fernet
    key = os.environ.get("OAUTH_ENC_KEY", "")
    if not key:
        raise RuntimeError("OAUTH_ENC_KEY is not set")
    return Fernet(key.encode() if isinstance(key, str) else key)


def _enc(txt):
    return _fernet().encrypt((txt or "").encode()).decode()


def _dec(tok):
    return _fernet().decrypt((tok or "").encode()).decode() if tok else ""


def register(app, mysql, bot_secret, notify, admin_recipients, is_super):

    def ensure():
        global _READY
        if _READY:
            return
        cur = mysql.connection.cursor()
        cur.execute("""CREATE TABLE IF NOT EXISTS account_credentials (
            account_id INT PRIMARY KEY,
            login_enc TEXT, pass_enc TEXT,
            updated_by VARCHAR(255), updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            state VARCHAR(16) NOT NULL DEFAULT 'NONE', state_at DATETIME NULL,
            reply_text TEXT NULL, reply_at DATETIME NULL, reply_by VARCHAR(100) NULL,
            pw_requested TINYINT NOT NULL DEFAULT 0)""")
        cur.execute("""CREATE TABLE IF NOT EXISTS account_access_log (
            id INT AUTO_INCREMENT PRIMARY KEY, account_id INT NOT NULL,
            actor VARCHAR(255), role VARCHAR(10), action VARCHAR(30),
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP, INDEX idx_acc (account_id))""")
        mysql.connection.commit()
        cur.close()
        _READY = True

    def log(cur, account_id, actor, role, action):
        cur.execute("INSERT INTO account_access_log (account_id, actor, role, action) VALUES (%s,%s,%s,%s)",
                    (account_id, (actor or "")[:255], role, action))

    def admin_ok():
        return bool(session.get("admin_logged_in")) and is_super()

    def client_ctx(cur):
        """-> (email, campaign_id, enabled) for the logged-in client, or None."""
        email = session.get("user_email")
        if not email:
            return None
        cur.execute("SELECT campaign_id FROM users WHERE email=%s", (email,))
        u = cur.fetchone() or {}
        cid = u.get("campaign_id")
        enabled = False
        if cid:
            try:
                cur.execute("SELECT acc_access FROM campaigns WHERE campaign_id=%s", (cid,))
                enabled = bool((cur.fetchone() or {}).get("acc_access"))
            except Exception:
                enabled = False
        return email, cid, enabled

    def my_account(cur, email, account_id):
        cur.execute("SELECT id, platform, account_username, discord_username FROM client_accounts "
                    "WHERE id=%s AND client_email=%s", (account_id, email))
        return cur.fetchone()

    def row_state(r):
        if not r:
            return {"has_password": False, "state": "NONE", "reply_text": "", "reply_at": "", "pw_requested": False}
        return {"has_password": bool(r.get("pass_enc")), "state": r.get("state") or "NONE",
                "reply_text": r.get("reply_text") or "", "reply_at": str(r.get("reply_at") or ""),
                "pw_requested": bool(r.get("pw_requested")), "updated_at": str(r.get("updated_at") or "")}

    def alert(kind, acc, client_email, cid):
        """Website notification for the admins + an event for the Discord logs channel."""
        cur = mysql.connection.cursor()
        camp_name = cid
        try:
            cur.execute("SELECT campaign_name FROM campaigns WHERE campaign_id=%s", (cid,))
            camp_name = (cur.fetchone() or {}).get("campaign_name") or cid
        except Exception:
            pass
        if kind == "code":
            title, msg = "Account verification needed", (
                f"The client could not log in to {acc['platform']} @{acc['account_username']} ({camp_name}). "
                f"The platform is asking for verification. Please obtain the code from the clipper "
                f"({acc['discord_username']}) and reply to the client.")
        else:
            title, msg = "Account password requested", (
                f"The client requested the password for {acc['platform']} @{acc['account_username']} ({camp_name}). "
                f"Ask the clipper ({acc['discord_username']}) for it and add it under Clients > Accounts.")
        for r in admin_recipients(cur, cid):
            notify(cur, r, "admin", "account_access", title, msg, "clients")
        mysql.connection.commit()
        cur.close()
        fn = app.extensions.get("emit_event")
        if fn:
            fn("acct_alert", {"type": kind, "account_id": acc["id"], "platform": acc["platform"],
                              "username": acc["account_username"], "clipper": acc["discord_username"],
                              "client": client_ctx_name(client_email), "campaign": camp_name}, None, 0)

    def client_ctx_name(email):
        try:
            cur = mysql.connection.cursor()
            cur.execute("SELECT full_name FROM users WHERE email=%s", (email,))
            n = (cur.fetchone() or {}).get("full_name") or email
            cur.close()
            return n
        except Exception:
            return email

    # ------------------------------------------------------------------ client side
    @app.route("/api/dashboard/access")
    def acc_client_list():
        cur = mysql.connection.cursor()
        try:
            ensure()
            ctx = client_ctx(cur)
            if not ctx:
                return jsonify({"success": False}), 401
            email, cid, enabled = ctx
            out = {}
            if enabled:
                cur.execute("SELECT ca.account_id, ca.pass_enc, ca.state, ca.reply_text, ca.reply_at, ca.pw_requested, ca.updated_at "
                            "FROM account_credentials ca JOIN client_accounts c ON c.id=ca.account_id WHERE c.client_email=%s", (email,))
                for r in cur.fetchall():
                    out[r["account_id"]] = row_state(r)
            return jsonify({"success": True, "enabled": enabled, "accounts": out})
        finally:
            cur.close()

    @app.route("/api/dashboard/access/reveal", methods=["POST"])
    def acc_client_reveal():
        cur = mysql.connection.cursor()
        try:
            ensure()
            ctx = client_ctx(cur)
            if not ctx:
                return jsonify({"success": False}), 401
            email, cid, enabled = ctx
            aid = int((request.get_json(silent=True) or {}).get("account_id") or 0)
            if not enabled or not my_account(cur, email, aid):
                return jsonify({"success": False, "message": "Not available"}), 403
            cur.execute("SELECT login_enc, pass_enc FROM account_credentials WHERE account_id=%s", (aid,))
            r = cur.fetchone()
            if not r or not r.get("pass_enc"):
                return jsonify({"success": False, "message": "No password has been added for this account yet."}), 404
            log(cur, aid, email, "client", "reveal")
            mysql.connection.commit()
            return jsonify({"success": True, "login_id": _dec(r["login_enc"]), "password": _dec(r["pass_enc"])})
        except Exception as e:
            return jsonify({"success": False, "message": str(e)}), 500
        finally:
            cur.close()

    @app.route("/api/dashboard/access/state", methods=["POST"])
    def acc_client_state():
        cur = mysql.connection.cursor()
        try:
            ensure()
            ctx = client_ctx(cur)
            if not ctx:
                return jsonify({"success": False}), 401
            email, cid, enabled = ctx
            d = request.get_json(silent=True) or {}
            aid, action = int(d.get("account_id") or 0), d.get("action")
            acc = my_account(cur, email, aid) if enabled else None
            if not acc:
                return jsonify({"success": False, "message": "Not available"}), 403
            cur.execute("INSERT IGNORE INTO account_credentials (account_id) VALUES (%s)", (aid,))
            if action == "logged_in":
                cur.execute("UPDATE account_credentials SET state='LOGGED_IN', state_at=NOW() WHERE account_id=%s", (aid,))
                log(cur, aid, email, "client", "logged_in")
                mysql.connection.commit()
            elif action == "needs_code":
                cur.execute("UPDATE account_credentials SET state='NEEDS_CODE', state_at=NOW(), reply_text=NULL, reply_at=NULL, "
                            "reply_by=NULL WHERE account_id=%s", (aid,))
                log(cur, aid, email, "client", "needs_code")
                mysql.connection.commit()
                alert("code", acc, email, cid)
            elif action == "request_password":
                cur.execute("UPDATE account_credentials SET pw_requested=1 WHERE account_id=%s", (aid,))
                log(cur, aid, email, "client", "request_password")
                mysql.connection.commit()
                alert("password", acc, email, cid)
            else:
                return jsonify({"success": False, "message": "Bad request"}), 400
            return jsonify({"success": True})
        except Exception as e:
            try: mysql.connection.rollback()
            except Exception: pass
            return jsonify({"success": False, "message": str(e)}), 500
        finally:
            cur.close()

    # ------------------------------------------------------------------ admin side
    @app.route("/api/admin/access/client/<user_id>")
    def acc_admin_list(user_id):
        if not admin_ok():
            return jsonify({"success": False}), 403
        cur = mysql.connection.cursor()
        try:
            ensure()
            cur.execute("SELECT email, campaign_id FROM users WHERE user_id=%s", (user_id,))
            u = cur.fetchone()
            if not u:
                return jsonify({"success": False, "message": "Client not found"}), 404
            enabled = False
            if u.get("campaign_id"):
                try:
                    cur.execute("SELECT acc_access FROM campaigns WHERE campaign_id=%s", (u["campaign_id"],))
                    enabled = bool((cur.fetchone() or {}).get("acc_access"))
                except Exception:
                    pass
            cur.execute("SELECT ca.* FROM account_credentials ca JOIN client_accounts c ON c.id=ca.account_id "
                        "WHERE c.client_email=%s", (u["email"],))
            st = {r["account_id"]: row_state(r) for r in cur.fetchall()}
            logs = {}
            cur.execute("SELECT l.account_id, l.actor, l.role, l.action, l.created_at FROM account_access_log l "
                        "JOIN client_accounts c ON c.id=l.account_id WHERE c.client_email=%s ORDER BY l.id DESC LIMIT 60", (u["email"],))
            for r in cur.fetchall():
                logs.setdefault(r["account_id"], []).append(f"{str(r['created_at'])[:16]}  {r['role']}  {r['action'].replace('_', ' ')}")
            return jsonify({"success": True, "enabled": enabled, "accounts": st,
                            "log": {k: v[:5] for k, v in logs.items()}})
        finally:
            cur.close()

    @app.route("/api/admin/access/set", methods=["POST"])
    def acc_admin_set():
        if not admin_ok():
            return jsonify({"success": False}), 403
        d = request.get_json(silent=True) or {}
        aid = int(d.get("account_id") or 0)
        login_id, pw = (d.get("login_id") or "").strip(), d.get("password") or ""
        if not aid or not login_id or not pw:
            return jsonify({"success": False, "message": "Enter both the login ID and the password"}), 400
        cur = mysql.connection.cursor()
        try:
            ensure()
            cur.execute("SELECT id, client_email FROM client_accounts WHERE id=%s", (aid,))
            acc = cur.fetchone()
            if not acc:
                return jsonify({"success": False, "message": "Account not found"}), 404
            cur.execute("""INSERT INTO account_credentials (account_id, login_enc, pass_enc, updated_by, state, pw_requested)
                           VALUES (%s,%s,%s,%s,'NONE',0)
                           ON DUPLICATE KEY UPDATE login_enc=VALUES(login_enc), pass_enc=VALUES(pass_enc), updated_by=VALUES(updated_by),
                           updated_at=NOW(), state='NONE', state_at=NULL, reply_text=NULL, reply_at=NULL, reply_by=NULL, pw_requested=0""",
                        (aid, _enc(login_id), _enc(pw), session.get("admin_email") or "admin"))
            log(cur, aid, session.get("admin_email") or "admin", "admin", "set_password")
            # tell the client that the password is now available
            notify(cur, acc["client_email"], "client", "account_access", "Account password added",
                   "The login details for one of your accounts are now available on the Accounts page.", "accounts")
            mysql.connection.commit()
            return jsonify({"success": True})
        except Exception as e:
            try: mysql.connection.rollback()
            except Exception: pass
            return jsonify({"success": False, "message": str(e)}), 500
        finally:
            cur.close()

    @app.route("/api/admin/access/reveal", methods=["POST"])
    def acc_admin_reveal():
        if not admin_ok():
            return jsonify({"success": False}), 403
        aid = int((request.get_json(silent=True) or {}).get("account_id") or 0)
        cur = mysql.connection.cursor()
        try:
            ensure()
            cur.execute("SELECT login_enc, pass_enc FROM account_credentials WHERE account_id=%s", (aid,))
            r = cur.fetchone()
            if not r or not r.get("pass_enc"):
                return jsonify({"success": False, "message": "No password saved"}), 404
            log(cur, aid, session.get("admin_email") or "admin", "admin", "reveal")
            mysql.connection.commit()
            return jsonify({"success": True, "login_id": _dec(r["login_enc"]), "password": _dec(r["pass_enc"])})
        finally:
            cur.close()

    @app.route("/api/admin/access/clear", methods=["POST"])
    def acc_admin_clear():
        if not admin_ok():
            return jsonify({"success": False}), 403
        aid = int((request.get_json(silent=True) or {}).get("account_id") or 0)
        cur = mysql.connection.cursor()
        ensure()
        cur.execute("DELETE FROM account_credentials WHERE account_id=%s", (aid,))
        log(cur, aid, session.get("admin_email") or "admin", "admin", "clear_password")
        mysql.connection.commit()
        cur.close()
        return jsonify({"success": True})

    def store_reply(aid, text, by):
        cur = mysql.connection.cursor()
        ensure()
        cur.execute("INSERT IGNORE INTO account_credentials (account_id) VALUES (%s)", (aid,))
        cur.execute("UPDATE account_credentials SET state='REPLIED', reply_text=%s, reply_at=NOW(), reply_by=%s WHERE account_id=%s",
                    (text[:500], (by or "admin")[:100], aid))
        log(cur, aid, by, "admin", "reply")
        cur.execute("SELECT client_email FROM client_accounts WHERE id=%s", (aid,))
        acc = cur.fetchone()
        if acc:
            notify(cur, acc["client_email"], "client", "account_access", "Reply about your account login",
                   "Our team has replied to your verification request. Open the Accounts page to see it.", "accounts")
        mysql.connection.commit()
        cur.close()

    @app.route("/api/admin/access/reply", methods=["POST"])
    def acc_admin_reply():
        if not admin_ok():
            return jsonify({"success": False}), 403
        d = request.get_json(silent=True) or {}
        text = (d.get("text") or "").strip()
        if not text:
            return jsonify({"success": False, "message": "Write the reply"}), 400
        store_reply(int(d.get("account_id") or 0), text, session.get("admin_email") or "admin")
        return jsonify({"success": True})

    @app.route("/api/bot/access/reply", methods=["POST"])
    def acc_bot_reply():
        if not bot_secret or request.headers.get("X-Bot-Secret") != bot_secret:
            return jsonify({"success": False}), 401
        d = request.get_json(silent=True) or {}
        text = (d.get("text") or "").strip()
        if not text:
            return jsonify({"success": False, "message": "Empty"}), 400
        store_reply(int(d.get("account_id") or 0), text, "Discord: " + str(d.get("admin") or "admin"))
        return jsonify({"success": True})
