"""
social_oauth.py - official OAuth account connection (X first; YouTube / Instagram / TikTok plug in the same way).

Flow
  Discord bot  -> signed link  /oauth/x/start?t=...   (HMAC with BOT_SECRET_KEY, 15 min)
  Website      -> X authorize page (OAuth 2.0 + PKCE) -> /oauth/x/callback
  Website      -> stores ENCRYPTED tokens (Fernet, OAUTH_ENC_KEY), profile, status
  Bot          -> /api/bot/oauth/* (X-Bot-Secret) for: accounts list, ownership of a post, post stats, disconnect

Env (Render):  X_CLIENT_ID, X_CLIENT_SECRET, OAUTH_ENC_KEY, PUBLIC_URL (already there), BOT_SECRET_KEY (already there)
Tokens are never returned by any endpoint.
"""
import os
import time
import json
import hmac
import base64
import hashlib
import secrets
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timedelta

from flask import request, jsonify, redirect, session

X_AUTH_URL = "https://x.com/i/oauth2/authorize"
X_TOKEN_URL = "https://api.x.com/2/oauth2/token"
X_API = "https://api.x.com/2"
X_SCOPES = "tweet.read users.read offline.access"

_READY = False


# ---------------------------------------------------------------- helpers
def _fernet():
    key = os.getenv("OAUTH_ENC_KEY", "").strip()
    if not key:
        return None
    from cryptography.fernet import Fernet
    return Fernet(key.encode())


def _enc(txt):
    f = _fernet()
    if not f:
        raise RuntimeError("OAUTH_ENC_KEY is not set")
    return f.encrypt((txt or "").encode()).decode()


def _dec(txt):
    f = _fernet()
    if not f or not txt:
        return ""
    return f.decrypt(txt.encode()).decode()


def verify_signed(token, secret):
    """token = base64url(payload).hexsig ; payload = '<discord_id>|<platform>|<exp>'. Returns (discord_id, platform) or None."""
    try:
        b64, sig = token.rsplit(".", 1)
        good = hmac.new(secret.encode(), b64.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(good, sig):
            return None
        pad = "=" * (-len(b64) % 4)
        did, plat, exp = base64.urlsafe_b64decode(b64 + pad).decode().split("|")
        if int(exp) < time.time():
            return None
        return int(did), plat
    except Exception:
        return None


def _http(method, url, data=None, headers=None, basic=None, timeout=15):
    """Returns (status, json). Never raises on HTTP errors."""
    headers = dict(headers or {})
    body = None
    if data is not None:
        if headers.get("Content-Type") == "application/json":
            body = json.dumps(data).encode()
        else:
            headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
            body = urllib.parse.urlencode(data).encode()
    if basic:
        headers["Authorization"] = "Basic " + base64.b64encode(f"{basic[0]}:{basic[1]}".encode()).decode()
    headers.setdefault("User-Agent", "MagnetiseMedia/1.0")
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode() or "{}"
            return r.status, json.loads(raw)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


def _now():
    return datetime.utcnow()


# ---------------------------------------------------------------- register
def register(app, mysql, limiter, bot_secret, public_url):
    X_ID = os.getenv("X_CLIENT_ID", "").strip()
    X_SECRET = os.getenv("X_CLIENT_SECRET", "").strip()
    redirect_uri = f"{public_url}/oauth/x/callback"

    def bot_ok():
        return bool(bot_secret) and request.headers.get("X-Bot-Secret") == bot_secret

    def ensure_tables():
        global _READY
        if _READY:
            return
        cur = mysql.connection.cursor()
        cur.execute("""CREATE TABLE IF NOT EXISTS oauth_accounts (
            id INT AUTO_INCREMENT PRIMARY KEY,
            discord_id BIGINT NOT NULL,
            platform VARCHAR(12) NOT NULL,
            account_id VARCHAR(64) NOT NULL,
            username VARCHAR(100),
            display_name VARCHAR(150),
            followers INT DEFAULT 0,
            access_token TEXT,
            refresh_token TEXT,
            expires_at DATETIME NULL,
            scopes VARCHAR(255),
            status VARCHAR(12) DEFAULT 'ACTIVE',
            last_sync DATETIME NULL,
            last_error VARCHAR(255) NULL,
            connected_at DATETIME DEFAULT NOW(),
            UNIQUE KEY uq_plat_acc (platform, account_id),
            INDEX idx_discord (discord_id, platform)
        )""")
        cur.execute("""CREATE TABLE IF NOT EXISTS oauth_blocklist (
            platform VARCHAR(4) NOT NULL, account_id VARCHAR(64) NOT NULL, username VARCHAR(120) NULL,
            reason VARCHAR(200) NULL, created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (platform, account_id))""")
        cur.execute("""CREATE TABLE IF NOT EXISTS oauth_state (
            state VARCHAR(64) PRIMARY KEY,
            discord_id BIGINT NOT NULL,
            platform VARCHAR(12) NOT NULL,
            code_verifier VARCHAR(128) NOT NULL,
            created_at DATETIME DEFAULT NOW()
        )""")
        cur.execute("""CREATE TABLE IF NOT EXISTS oauth_posts (
            id INT AUTO_INCREMENT PRIMARY KEY,
            platform VARCHAR(12) NOT NULL,
            account_id VARCHAR(64) NOT NULL,
            post_id VARCHAR(64) NOT NULL,
            views BIGINT DEFAULT 0,
            likes INT DEFAULT 0,
            comments INT DEFAULT 0,
            shares INT DEFAULT 0,
            updated_at DATETIME DEFAULT NOW(),
            UNIQUE KEY uq_post (platform, post_id)
        )""")
        mysql.connection.commit()
        cur.close()
        _READY = True

    # ---- token handling -------------------------------------------------
    def _mark(acc_id, status, err=None):
        cur = mysql.connection.cursor()
        cur.execute("UPDATE oauth_accounts SET status=%s, last_error=%s WHERE id=%s",
                    (status, (err or "")[:250] or None, acc_id))
        mysql.connection.commit()
        cur.close()

    def _token_for(acc):
        """Valid access token for this account row (refreshes when it is about to expire). None if unusable."""
        exp = acc.get("expires_at")
        if acc.get("access_token") and exp and exp > _now() + timedelta(minutes=2):
            return _dec(acc["access_token"])
        rt = _dec(acc.get("refresh_token") or "")
        if not rt:
            _mark(acc["id"], "EXPIRED", "no refresh token - reconnect needed")
            return None
        st, js = _http("POST", X_TOKEN_URL, data={"grant_type": "refresh_token", "refresh_token": rt,
                                                  "client_id": X_ID}, basic=(X_ID, X_SECRET))
        if st != 200 or not js.get("access_token"):
            msg = f"refresh HTTP {st}: " + str(js.get("error_description") or js.get("error") or js.get("detail") or js)[:180]
            print(f"[social_oauth] token refresh failed for account {acc['id']}: {msg}")
            # only a definite invalid_grant means the user revoked / the refresh token is dead; anything else is retried
            dead = (js.get("error") == "invalid_grant")
            _mark(acc["id"], "REVOKED" if dead else "ERROR", msg)
            return None
        at = js["access_token"]
        new_rt = js.get("refresh_token") or rt
        expires = _now() + timedelta(seconds=int(js.get("expires_in") or 7200))
        cur = mysql.connection.cursor()
        cur.execute("""UPDATE oauth_accounts SET access_token=%s, refresh_token=%s, expires_at=%s,
                       status='ACTIVE', last_error=NULL WHERE id=%s""",
                    (_enc(at), _enc(new_rt), expires, acc["id"]))
        mysql.connection.commit()
        cur.close()
        return at

    def _accounts(discord_id, platform="X"):
        cur = mysql.connection.cursor()
        cur.execute("SELECT * FROM oauth_accounts WHERE discord_id=%s AND platform=%s", (discord_id, platform))
        rows = cur.fetchall()
        cur.close()
        return rows

    def _metrics(t):
        m = (t or {}).get("public_metrics") or {}
        return (int(m.get("impression_count") or 0), int(m.get("like_count") or 0),
                int(m.get("reply_count") or 0),
                int(m.get("retweet_count") or 0) + int(m.get("quote_count") or 0))

    def _fetch_tweet(acc, post_id):
        """(author_id, (views, likes, comments, shares), error). Uses the user's own token."""
        at = _token_for(acc)
        if not at:
            return None, None, "token"
        st, js = _http("GET", f"{X_API}/tweets/{post_id}?" + urllib.parse.urlencode(
            {"tweet.fields": "author_id,public_metrics"}), headers={"Authorization": f"Bearer {at}"})
        if st == 429:
            _mark(acc["id"], "ACTIVE", "X rate limit (429)")
            return None, None, "rate"
        t = js.get("data") if isinstance(js, dict) else None
        if st != 200 or not t:
            detail = str((js or {}).get("detail") or (js or {}).get("title") or (js or {}).get("error") or "")[:160]
            print(f"[social_oauth] tweet {post_id} lookup HTTP {st}: {detail}")
            if st in (401, 402, 403):
                # plan / credits / token problem on OUR side, not the user's: the connection itself is fine.
                # Keep it ACTIVE (users see "Connected") and keep the reason in last_error for admins.
                _mark(acc["id"], "ACTIVE" if st in (402, 403) else "ERROR", f"tweet lookup HTTP {st}: {detail}")
                return None, None, "api"
            return None, None, "notfound"
        return str(t.get("author_id")), _metrics(t), None

    def _fx_tweet(post_id):
        """Free public fallback (api.fxtwitter.com): (author_id, (views, likes, comments, shares)) or (None, None).
        Used only when X's own API can't be used (no credits / plan issue); ownership is still matched on the numeric author id."""
        st, js = _http("GET", f"https://api.fxtwitter.com/status/{post_id}", headers={"User-Agent": "Mozilla/5.0 (compatible; MagnetiseMedia/1.0)"})
        t = (js or {}).get("tweet") if isinstance(js, dict) else None
        if st != 200 or not t:
            print(f"[social_oauth] fxtwitter fallback for {post_id}: HTTP {st} {str((js or {}).get('message') or js)[:120]}")
            _fx_tweet.last = f"fx HTTP {st}"
            return None, None
        a = t.get("author") or {}
        if not a.get("id"):
            return None, None
        return str(a["id"]), (int(t.get("views") or 0), int(t.get("likes") or 0),
                              int(t.get("replies") or 0), int(t.get("retweets") or 0))

    def _emit(kind, payload, key=None, throttle_min=30):
        fn = app.extensions.get("emit_event")
        if fn:
            try:
                fn(kind, payload, key, throttle_min)
            except Exception as _e:
                print(f"[social_oauth] emit failed: {_e}")

    def x_timeline(discord_id, max_posts=20):
        """Recent original posts of the user's connected X account through OAuth.
        -> (list of views, None) or (None, reason). Costs X credits; every failure is reported to Discord."""
        accs = [a for a in _accounts(int(discord_id), "X") if a["status"] in ("ACTIVE", "ERROR")]
        if not accs:
            return None, "no connected account"
        a = accs[0]
        at = _token_for(a)
        if not at:
            _emit("health", {"platform": "X", "level": "warn", "title": "X OAuth token unusable",
                             "text": f"Could not get a valid token for @{a['username']} (discord {discord_id}). Timeline check skipped."},
                  key=f"xtok{a['id']}")
            return None, "token"
        st, js = _http("GET", f"{X_API}/users/{a['account_id']}/tweets?" + urllib.parse.urlencode(
            {"max_results": max(5, min(100, max_posts)), "tweet.fields": "public_metrics,created_at",
             "exclude": "retweets,replies"}), headers={"Authorization": f"Bearer {at}"})
        if st != 200 or not isinstance(js, dict) or "data" not in js:
            detail = str((js or {}).get("detail") or (js or {}).get("title") or "")[:160] if isinstance(js, dict) else ""
            _emit("health", {"platform": "X", "level": "warn",
                             "title": "X timeline via OAuth failed" + (" (credits depleted)" if st == 402 else ""),
                             "text": f"@{a['username']}: HTTP {st} {detail}. Organic-post comparison skipped; "
                                     f"snapshots/stats continue on the fallback chain."},
                  key=f"xtl{st}")
            return None, f"HTTP {st}"
        views = [int((t.get("public_metrics") or {}).get("impression_count") or 0) for t in js["data"]]
        _emit("health", {"platform": "X", "level": "info", "title": "X timeline read via OAuth",
                         "text": f"@{a['username']}: {len(views)} recent posts read with the official OAuth connection."},
              key="xtl_ok", throttle_min=180)
        return views, None

    app.extensions["x_timeline"] = x_timeline

    def _save_post(account_id, post_id, stats):
        cur = mysql.connection.cursor()
        cur.execute("""INSERT INTO oauth_posts (platform, account_id, post_id, views, likes, comments, shares)
                       VALUES ('X',%s,%s,%s,%s,%s,%s)
                       ON DUPLICATE KEY UPDATE views=VALUES(views), likes=VALUES(likes),
                       comments=VALUES(comments), shares=VALUES(shares), updated_at=NOW()""",
                    (account_id, post_id, *stats))
        mysql.connection.commit()
        cur.close()

    # ---- user-facing OAuth ---------------------------------------------
    def page(title, msg, ok=True):
        col = "#22c55e" if ok else "#ef4444"
        return (f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                f"<title>{title}</title><body style=\"background:#0a0a14;color:#fff;font-family:system-ui;"
                f"display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0\">"
                f"<div style=\"max-width:420px;text-align:center;padding:24px\"><h2 style=\"color:{col}\">{title}</h2>"
                f"<p style=\"color:#b8c0cc;line-height:1.5\">{msg}</p></div></body>")

    @app.route("/oauth/x/start")
    @limiter.limit("30 per hour")
    def oauth_x_start():
        if not (X_ID and X_SECRET and os.getenv("OAUTH_ENC_KEY")):
            return page("Not available", "X connection is not configured yet. Please contact an admin.", False), 503
        v = verify_signed(request.args.get("t", ""), bot_secret)
        if not v or v[1] != "X":
            return page("Link expired", "This connect link is invalid or expired. Go back to Discord and press Connect again.", False), 400
        ensure_tables()
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)[:96]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        cur = mysql.connection.cursor()
        cur.execute("DELETE FROM oauth_state WHERE created_at < NOW() - INTERVAL 1 HOUR")
        cur.execute("INSERT INTO oauth_state (state, discord_id, platform, code_verifier) VALUES (%s,%s,'X',%s)",
                    (state, v[0], verifier))
        mysql.connection.commit()
        cur.close()
        q = urllib.parse.urlencode({"response_type": "code", "client_id": X_ID, "redirect_uri": redirect_uri,
                                    "scope": X_SCOPES, "state": state, "code_challenge": challenge,
                                    "code_challenge_method": "S256"})
        return redirect(f"{X_AUTH_URL}?{q}")

    @app.route("/oauth/x/callback")
    @limiter.limit("60 per hour")
    def oauth_x_callback():
        ensure_tables()
        if request.args.get("error"):
            return page("Not connected", "You cancelled the X authorization. Nothing was saved.", False)
        state, code = request.args.get("state", ""), request.args.get("code", "")
        if not state or not code:
            return page("Not connected", "Missing data from X. Please try again from Discord.", False), 400
        cur = mysql.connection.cursor()
        cur.execute("SELECT discord_id, code_verifier FROM oauth_state WHERE state=%s AND platform='X'", (state,))
        row = cur.fetchone()
        cur.execute("DELETE FROM oauth_state WHERE state=%s", (state,))
        mysql.connection.commit()
        cur.close()
        if not row:
            return page("Link expired", "This connection attempt expired. Press Connect again in Discord.", False), 400

        st, tok = _http("POST", X_TOKEN_URL, data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
            "code_verifier": row["code_verifier"], "client_id": X_ID}, basic=(X_ID, X_SECRET))
        if st != 200 or not tok.get("access_token"):
            return page("Not connected", "X did not accept the authorization. Please try again.", False), 400
        at, rt = tok["access_token"], tok.get("refresh_token") or ""
        _gx = set((tok.get("scope") or "").replace(",", " ").split())
        if _gx and not set(X_SCOPES.split()).issubset(_gx):
            return page("Permissions missing",
                        "All requested permissions are required to connect your X account. "
                        "Go back to Discord, press Connect again and approve every permission.", False), 400
        st, me = _http("GET", f"{X_API}/users/me?user.fields=public_metrics,name,username",
                       headers={"Authorization": f"Bearer {at}"})
        u = (me or {}).get("data") or {}
        if st != 200 or not u.get("id"):
            return page("Not connected", "Could not read your X profile. Please try again.", False), 400

        followers = int((u.get("public_metrics") or {}).get("followers_count") or 0)
        expires = _now() + timedelta(seconds=int(tok.get("expires_in") or 7200))
        cur = mysql.connection.cursor()
        cur.execute("SELECT 1 FROM oauth_blocklist WHERE platform='X' AND account_id=%s", (str(u["id"]),))
        if cur.fetchone():
            cur.close()
            return page("Account blocked", "This X account has been blocked from Magnetise Media and cannot be connected.", False), 403
        cur.execute("SELECT discord_id FROM oauth_accounts WHERE platform='X' AND account_id=%s", (u["id"],))
        owner = cur.fetchone()
        if owner and int(owner["discord_id"]) != int(row["discord_id"]):
            cur.close()
            return page("Already connected", "This X account is already connected to another member.", False), 409
        cur.execute("""INSERT INTO oauth_accounts (discord_id, platform, account_id, username, display_name, followers,
                       access_token, refresh_token, expires_at, scopes, status, last_sync, last_error)
                       VALUES (%s,'X',%s,%s,%s,%s,%s,%s,%s,%s,'ACTIVE',NOW(),NULL)
                       ON DUPLICATE KEY UPDATE username=VALUES(username), display_name=VALUES(display_name),
                       followers=VALUES(followers), access_token=VALUES(access_token),
                       refresh_token=VALUES(refresh_token), expires_at=VALUES(expires_at),
                       scopes=VALUES(scopes), status='ACTIVE', last_sync=NOW(), last_error=NULL""",
                    (row["discord_id"], u["id"], u.get("username"), u.get("name"), followers,
                     _enc(at), _enc(rt), expires, tok.get("scope") or X_SCOPES))
        mysql.connection.commit()
        cur.close()
        return page("X account connected", f"@{u.get('username')} is now connected. You can close this tab and go back to Discord.")

    # ---- bot API (X-Bot-Secret) ----------------------------------------
    def _safe(a):
        return {"id": a["id"], "platform": a["platform"], "account_id": a["account_id"], "username": a["username"],
                "followers": a["followers"], "status": a["status"], "last_error": a["last_error"],
                "connected_at": str(a["connected_at"]), "last_sync": str(a["last_sync"] or "")}

    @app.route("/api/bot/oauth/accounts", methods=["POST"])
    def bot_oauth_accounts():
        if not bot_ok():
            return jsonify({"success": False}), 401
        ensure_tables()
        d = request.get_json() or {}
        plat = (d.get("platform") or "X").upper()
        return jsonify({"success": True, "accounts": [_safe(a) for a in _accounts(int(d.get("discord_id")), plat)]})

    @app.route("/api/bot/oauth/list", methods=["POST"])
    def bot_oauth_list():
        """Admin overview for the bot: every connected account of one platform (no tokens)."""
        if not bot_ok():
            return jsonify({"success": False}), 401
        ensure_tables()
        plat = ((request.get_json() or {}).get("platform") or "YT").upper()
        cur = mysql.connection.cursor()
        cur.execute("SELECT * FROM oauth_accounts WHERE platform=%s ORDER BY connected_at DESC LIMIT 500", (plat,))
        rows = cur.fetchall()
        cur.close()
        return jsonify({"success": True, "accounts": [dict(_safe(a), discord_id=str(a["discord_id"])) for a in rows]})

    @app.route("/api/bot/oauth/block", methods=["POST"])
    def bot_oauth_block():
        """Hall of Shame: permanently block an official-OAuth account id so nobody can connect it again."""
        if not bot_ok():
            return jsonify({"success": False}), 401
        ensure_tables()
        d = request.get_json() or {}
        cur = mysql.connection.cursor()
        cur.execute("REPLACE INTO oauth_blocklist (platform, account_id, username, reason) VALUES (%s,%s,%s,%s)",
                    ((d.get("platform") or "X").upper(), str(d.get("account_id")), (d.get("username") or "")[:120],
                     (d.get("reason") or "")[:200]))
        mysql.connection.commit()
        cur.close()
        return jsonify({"success": True})

    @app.route("/api/bot/oauth/disconnect", methods=["POST"])
    def bot_oauth_disconnect():
        if not bot_ok():
            return jsonify({"success": False}), 401
        ensure_tables()
        d = request.get_json() or {}
        cur = mysql.connection.cursor()
        cur.execute("DELETE FROM oauth_accounts WHERE discord_id=%s AND platform=%s AND id=%s",
                    (int(d.get("discord_id")), (d.get("platform") or "X").upper(), int(d.get("id"))))
        n = cur.rowcount
        mysql.connection.commit()
        cur.close()
        return jsonify({"success": True, "removed": n})

    @app.route("/api/bot/oauth/x-post", methods=["POST"])
    def bot_oauth_x_post():
        """Ownership + stats for one tweet.
        in : discord_id, post_id, only_stats (bool, skip ownership message)
        out: state = OWNED | NOT_OWNER | NO_ACCOUNT | UNAVAILABLE ; stats [views, likes, comments, shares]"""
        if not bot_ok():
            return jsonify({"success": False}), 401
        ensure_tables()
        d = request.get_json() or {}
        post_id = str(d.get("post_id") or "")
        accs = _accounts(int(d.get("discord_id")), "X")
        if not accs:
            return jsonify({"success": True, "state": "NO_ACCOUNT"})
        active = [a for a in accs if a["status"] == "ACTIVE" or a["status"] == "ERROR"]
        if not active:
            return jsonify({"success": True, "state": "UNAVAILABLE", "reason": "reconnect",
                            "accounts": [_safe(a) for a in accs]})
        # try the account that already owns this post, else every active account
        cur = mysql.connection.cursor()
        cur.execute("SELECT account_id FROM oauth_posts WHERE platform='X' AND post_id=%s", (post_id,))
        known = cur.fetchone()
        cur.close()
        order = sorted(active, key=lambda a: 0 if known and a["account_id"] == known["account_id"] else 1)
        saw_token_issue = False
        for a in order:
            author, stats, err = _fetch_tweet(a, post_id)
            if err in ("token", "rate", "api"):
                saw_token_issue = True
                continue
            if err == "notfound":
                continue
            if author == a["account_id"]:
                if a["status"] == "ERROR":
                    _mark(a["id"], "ACTIVE", None)
                _save_post(a["account_id"], post_id, stats)
                return jsonify({"success": True, "state": "OWNED", "account_id": author,
                                "username": a["username"], "stats": list(stats)})
            # tweet exists but belongs to someone else
            return jsonify({"success": True, "state": "NOT_OWNER"})
        # X's own API couldn't answer (credits / plan / token): fall back to the free public mirror
        fx_author, fx_stats = _fx_tweet(post_id)
        _emit("health", {"platform": "X", "level": "warn", "title": "X official API/OAuth not used - fallback",
                         "text": f"Tweet {post_id}: OAuth lookup failed ("
                                 + "; ".join(filter(None, [f"@{a['username']}: {a['last_error'] or a['status']}" for a in active]))[:300]
                                 + ") -> " + ("free fxtwitter mirror answered." if fx_author else "fxtwitter also failed; clip goes to review.")},
              key="xfb")
        if fx_author:
            for a in active:
                if a["account_id"] == fx_author:
                    if a["status"] == "ERROR":
                        _mark(a["id"], "ACTIVE", None)
                    _save_post(a["account_id"], post_id, fx_stats)
                    return jsonify({"success": True, "state": "OWNED", "account_id": fx_author,
                                    "username": a["username"], "stats": list(fx_stats), "source": "fallback"})
            return jsonify({"success": True, "state": "NOT_OWNER"})
        why = "; ".join(filter(None, [f"{a['username']}: {a['status']} {a['last_error'] or ''}".strip() for a in active]
                                      + [getattr(_fx_tweet, "last", "")]))[:300]
        print(f"[social_oauth] ownership UNAVAILABLE for post {post_id}: {why}")
        return jsonify({"success": True, "state": "UNAVAILABLE",
                        "reason": "token" if saw_token_issue else "notfound", "why": why})

    # =====================================================================
    #  YOUTUBE  (Google OAuth 2.0 + PKCE; scopes youtube.readonly + yt-analytics.readonly, BOTH compulsory)
    # =====================================================================
    G_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    G_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    yt_redirect = f"{public_url}/oauth/youtube/callback"
    G_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
    G_TOKEN = "https://oauth2.googleapis.com/token"
    YT_SCOPES = ["https://www.googleapis.com/auth/youtube.readonly",
                 "https://www.googleapis.com/auth/yt-analytics.readonly"]
    YT_API = "https://www.googleapis.com/youtube/v3"
    YT_ANALYTICS = "https://youtubeanalytics.googleapis.com/v2/reports"

    def _yt_token(acc):
        """Valid Google access token for this account row (refreshes when needed). None if unusable."""
        exp = acc.get("expires_at")
        if acc.get("access_token") and exp and exp > _now() + timedelta(minutes=2):
            return _dec(acc["access_token"])
        rt = _dec(acc.get("refresh_token") or "")
        if not rt:
            _mark(acc["id"], "EXPIRED", "no refresh token - reconnect needed")
            return None
        st, js = _http("POST", G_TOKEN, data={"grant_type": "refresh_token", "refresh_token": rt,
                                              "client_id": G_ID, "client_secret": G_SECRET})
        if st != 200 or not js.get("access_token"):
            msg = f"refresh HTTP {st}: " + str(js.get("error_description") or js.get("error") or js)[:160]
            print(f"[social_oauth] YT token refresh failed for account {acc['id']}: {msg}")
            _mark(acc["id"], "REVOKED" if js.get("error") == "invalid_grant" else "ERROR", msg)
            return None
        expires = _now() + timedelta(seconds=int(js.get("expires_in") or 3600))
        cur = mysql.connection.cursor()
        cur.execute("UPDATE oauth_accounts SET access_token=%s, expires_at=%s, status='ACTIVE', last_error=NULL WHERE id=%s",
                    (_enc(js["access_token"]), expires, acc["id"]))
        mysql.connection.commit()
        cur.close()
        return js["access_token"]

    def _yt_get(at, url, params):
        return _http("GET", url + "?" + urllib.parse.urlencode(params), headers={"Authorization": f"Bearer {at}"})

    @app.route("/oauth/youtube/start")
    @limiter.limit("30 per hour")
    def oauth_yt_start():
        if not (G_ID and G_SECRET and os.getenv("OAUTH_ENC_KEY")):
            return page("Not available", "YouTube connection is not configured yet. Please contact an admin.", False), 503
        v = verify_signed(request.args.get("t", ""), bot_secret)
        if not v or v[1] != "YT":
            return page("Link expired", "This connect link is invalid or expired. Go back to Discord and press Connect again.", False), 400
        ensure_tables()
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)[:96]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        cur = mysql.connection.cursor()
        cur.execute("DELETE FROM oauth_state WHERE created_at < NOW() - INTERVAL 1 HOUR")
        cur.execute("INSERT INTO oauth_state (state, discord_id, platform, code_verifier) VALUES (%s,%s,'YT',%s)",
                    (state, v[0], verifier))
        mysql.connection.commit()
        cur.close()
        q = urllib.parse.urlencode({"response_type": "code", "client_id": G_ID, "redirect_uri": yt_redirect,
                                    "scope": " ".join(YT_SCOPES), "state": state, "access_type": "offline",
                                    "prompt": "consent select_account", "include_granted_scopes": "false",
                                    "code_challenge": challenge, "code_challenge_method": "S256"})
        return redirect(f"{G_AUTH}?{q}")

    @app.route("/oauth/youtube/callback")
    @limiter.limit("60 per hour")
    def oauth_yt_callback():
        ensure_tables()
        if request.args.get("error"):
            return page("Not connected", "You cancelled the YouTube authorization. Nothing was saved.", False)
        state, code = request.args.get("state", ""), request.args.get("code", "")
        if not state or not code:
            return page("Not connected", "Missing data from Google. Please try again from Discord.", False), 400
        cur = mysql.connection.cursor()
        cur.execute("SELECT discord_id, code_verifier FROM oauth_state WHERE state=%s AND platform='YT'", (state,))
        row = cur.fetchone()
        cur.execute("DELETE FROM oauth_state WHERE state=%s", (state,))
        mysql.connection.commit()
        cur.close()
        if not row:
            return page("Link expired", "This connection attempt expired. Press Connect again in Discord.", False), 400

        st, tok = _http("POST", G_TOKEN, data={"grant_type": "authorization_code", "code": code,
                                               "redirect_uri": yt_redirect, "client_id": G_ID,
                                               "client_secret": G_SECRET, "code_verifier": row["code_verifier"]})
        if st != 200 or not tok.get("access_token"):
            print(f"[social_oauth] YT code exchange failed HTTP {st}: {str(tok)[:200]}")
            return page("Not connected", "Google did not accept the authorization. Please try again.", False), 400
        granted = set((tok.get("scope") or "").split())
        missing = [x for x in YT_SCOPES if x not in granted]
        if missing:
            return page("Permissions missing",
                        "You must tick ALL the permissions (view your YouTube account and view analytics). "
                        "Go back to Discord and press Connect again, and leave every box ticked.", False), 400
        if not tok.get("refresh_token"):
            return page("Not connected", "Google did not give long-term access. Remove the app at "
                                         "myaccount.google.com/permissions and connect again.", False), 400
        at = tok["access_token"]
        st, ch = _yt_get(at, f"{YT_API}/channels", {"part": "snippet,statistics", "mine": "true"})
        items = (ch or {}).get("items") or []
        if st != 200 or not items:
            return page("No channel found", "This Google account has no YouTube channel. Pick the account that owns "
                                            "your channel and try again.", False), 400
        c = items[0]
        cid = c["id"]
        handle = (c.get("snippet") or {}).get("customUrl") or (c.get("snippet") or {}).get("title") or cid
        handle = handle.lstrip("@")
        subs = int((c.get("statistics") or {}).get("subscriberCount") or 0)
        expires = _now() + timedelta(seconds=int(tok.get("expires_in") or 3600))
        cur = mysql.connection.cursor()
        cur.execute("SELECT 1 FROM oauth_blocklist WHERE platform='YT' AND account_id=%s", (str(cid),))
        if cur.fetchone():
            cur.close()
            return page("Account blocked", "This YouTube channel has been blocked from Magnetise Media and cannot be connected.", False), 403
        cur.execute("SELECT discord_id FROM oauth_accounts WHERE platform='YT' AND account_id=%s", (cid,))
        owner = cur.fetchone()
        if owner and int(owner["discord_id"]) != int(row["discord_id"]):
            cur.close()
            return page("Already connected", "This YouTube channel is already connected to another member.", False), 409
        cur.execute("""INSERT INTO oauth_accounts (discord_id, platform, account_id, username, display_name, followers,
                       access_token, refresh_token, expires_at, scopes, status, last_sync, last_error)
                       VALUES (%s,'YT',%s,%s,%s,%s,%s,%s,%s,%s,'ACTIVE',NOW(),NULL)
                       ON DUPLICATE KEY UPDATE username=VALUES(username), display_name=VALUES(display_name),
                       followers=VALUES(followers), access_token=VALUES(access_token),
                       refresh_token=VALUES(refresh_token), expires_at=VALUES(expires_at),
                       scopes=VALUES(scopes), status='ACTIVE', last_sync=NOW(), last_error=NULL""",
                    (row["discord_id"], cid, handle, (c.get("snippet") or {}).get("title"), subs,
                     _enc(at), _enc(tok["refresh_token"]), expires, tok.get("scope")))
        mysql.connection.commit()
        cur.close()
        return page("YouTube channel connected", f"{handle} is now connected. You can close this tab and go back to Discord.")

    def _yt_video(acc, video_id):
        """(channel_id, (views, likes, comments, shares), err). Shares are not in the Data API -> 0."""
        at = _yt_token(acc)
        if not at:
            return None, None, "token"
        st, js = _yt_get(at, f"{YT_API}/videos", {"part": "snippet,statistics", "id": video_id})
        if st == 401:
            _mark(acc["id"], "ERROR", "YouTube rejected the token")
            return None, None, "token"
        if st == 403:
            detail = str(((js or {}).get("error") or {}).get("message") or "")[:160]
            _mark(acc["id"], "ACTIVE", f"video lookup HTTP 403: {detail}")
            return None, None, "api"
        items = (js or {}).get("items") or []
        if st != 200 or not items:
            return None, None, "notfound"
        v = items[0]
        sn, stt = v.get("snippet") or {}, v.get("statistics") or {}
        return sn.get("channelId"), (int(stt.get("viewCount") or 0), int(stt.get("likeCount") or 0),
                                     int(stt.get("commentCount") or 0), 0), None

    @app.route("/api/bot/oauth/yt-post", methods=["POST"])
    def bot_oauth_yt_post():
        """Same contract as x-post: state = OWNED | NOT_OWNER | NO_ACCOUNT | UNAVAILABLE ; stats [views, likes, comments, shares]."""
        if not bot_ok():
            return jsonify({"success": False}), 401
        ensure_tables()
        d = request.get_json() or {}
        video_id = str(d.get("post_id") or "")
        accs = _accounts(int(d.get("discord_id")), "YT")
        if not accs:
            return jsonify({"success": True, "state": "NO_ACCOUNT"})
        active = [a for a in accs if a["status"] in ("ACTIVE", "ERROR")]
        if not active:
            return jsonify({"success": True, "state": "UNAVAILABLE", "reason": "reconnect",
                            "accounts": [_safe(a) for a in accs]})
        problems = []
        for a in active:
            ch, stats, err = _yt_video(a, video_id)
            if err:
                problems.append(f"{a['username']}: {err}")
                continue
            if ch == a["account_id"]:
                cur = mysql.connection.cursor()
                cur.execute("""INSERT INTO oauth_posts (platform, account_id, post_id, views, likes, comments, shares)
                               VALUES ('YT',%s,%s,%s,%s,%s,%s)
                               ON DUPLICATE KEY UPDATE views=VALUES(views), likes=VALUES(likes),
                               comments=VALUES(comments), shares=VALUES(shares), updated_at=NOW()""",
                            (ch, video_id, *stats))
                mysql.connection.commit()
                cur.close()
                return jsonify({"success": True, "state": "OWNED", "account_id": ch,
                                "username": a["username"], "stats": list(stats)})
            return jsonify({"success": True, "state": "NOT_OWNER"})
        why = "; ".join(problems)[:300]
        print(f"[social_oauth] YT ownership UNAVAILABLE for {video_id}: {why}")
        return jsonify({"success": True, "state": "UNAVAILABLE", "reason": "notfound", "why": why})

    @app.route("/api/bot/oauth/yt-demographics", methods=["POST"])
    def bot_oauth_yt_demographics():
        """Audience of one connected channel (optionally one video): country %, age/gender %.
        in : discord_id, account_id (optional), video_id (optional), days (default 90)
        out: countries [{country, pct}], age_gender [{age, gender, pct}]"""
        if not bot_ok():
            return jsonify({"success": False}), 401
        ensure_tables()
        d = request.get_json() or {}
        accs = _accounts(int(d.get("discord_id")), "YT")
        if d.get("account_id"):
            accs = [a for a in accs if a["account_id"] == str(d["account_id"])]
        if not accs:
            return jsonify({"success": True, "state": "NO_ACCOUNT"})
        a = accs[0]
        at = _yt_token(a)
        if not at:
            return jsonify({"success": True, "state": "UNAVAILABLE", "reason": "token"})
        end = _now().date()
        start = end - timedelta(days=int(d.get("days") or 90))
        base = {"ids": "channel==MINE", "startDate": str(start), "endDate": str(end)}
        if d.get("video_id"):
            base["filters"] = f"video=={d['video_id']}"
        st1, c = _yt_get(at, YT_ANALYTICS, dict(base, metrics="views", dimensions="country", sort="-views", maxResults="25"))
        st2, ag = _yt_get(at, YT_ANALYTICS, dict(base, metrics="viewerPercentage", dimensions="ageGroup,gender"))
        if st1 != 200 and st2 != 200:
            why = str((c or {}).get("error", {}).get("message") or "")[:160]
            print(f"[social_oauth] YT analytics failed HTTP {st1}/{st2}: {why}")
            return jsonify({"success": True, "state": "UNAVAILABLE", "reason": "analytics", "why": why})
        rows = (c or {}).get("rows") or []
        total = sum(r[1] for r in rows) or 0
        countries = [{"country": r[0], "pct": round(r[1] * 100.0 / total, 2)} for r in rows] if total else []
        age_gender = [{"age": r[0], "gender": r[1], "pct": round(float(r[2]), 2)}
                      for r in ((ag or {}).get("rows") or [])]
        return jsonify({"success": True, "state": "OK", "countries": countries, "age_gender": age_gender})

    # ---- admin view (status + errors only, never tokens) ---------------
    @app.route("/api/admin/oauth/accounts")
    def admin_oauth_accounts():
        if not session.get("admin_logged_in"):
            return jsonify({"success": False}), 401
        ensure_tables()
        cur = mysql.connection.cursor()
        cur.execute("SELECT * FROM oauth_accounts ORDER BY connected_at DESC LIMIT 500")
        rows = cur.fetchall()
        cur.close()
        return jsonify({"success": True, "accounts": [dict(_safe(a), discord_id=str(a["discord_id"])) for a in rows]})

    try:
        with app.app_context():
            ensure_tables()
    except Exception as e:
        print(f"social_oauth tables init skipped: {e}")

    # TEMPORARY demo page for the Google verification video. Delete yt_demo.py to remove it (a missing file is ignored).
    try:
        import yt_demo
        yt_demo.register(app, bot_secret)
    except ImportError:
        pass
    except Exception as e:
        print(f"yt_demo skipped: {e}")