"""Clip analytics (platform-wise): stats snapshots, growth graph and botting flags.

Registered from app.py:  analytics.register(app, mysql, BOT_SECRET)

- Bot pushes a stats snapshot per clip after every refresh  -> POST /api/bot/metrics
- Admin page                                                -> GET  /admin/analytics
- Admin data                                                -> GET  /api/admin/analytics/clips

Botting flags are HEURISTICS (hints for a human to check), not proof.
Currently enabled platform: X.  Other platforms use the same table and just get switched on.
"""
import statistics
from analytics_ui import PAGE, PAGE2
from flask import request, jsonify, session, Response

_READY = False
ENABLED = {"X"}          # platforms shown on the page (add IG / YT / TT as they get built)


def _median(xs):
    return statistics.median(xs) if xs else 0


def _baseline(rows):
    """rows = [(views, likes, comments, shares)] of one campaign -> typical ratios (median), or None."""
    ok = [r for r in rows if r[0] >= 1000]
    if len(ok) < 4:
        return None
    return {"like": _median([r[1] / r[0] for r in ok]),
            "reply": _median([r[2] / r[0] for r in ok]),
            "repost": _median([r[3] / r[0] for r in ok]),
            "n": len(ok)}


def _flags(platform, series, followers, base=None):
    """series = [(captured_at, views, likes, comments, shares), ...] oldest first.
    base = campaign baseline ratios (see _baseline). Genuine clips of one campaign sit close to the
    campaign's usual engagement ratio and keep it steady while views grow; botted views push the
    ratio down (views without likes/replies/reposts)."""
    flags = []
    if not series:
        return "NONE", flags
    _, v, l, c, s = series[-1]
    v, l, c, s = int(v or 0), int(l or 0), int(c or 0), int(s or 0)
    score = 0

    if v >= 1000:
        lr = l / v
        if base and base["like"] > 0:
            rel = lr / base["like"]
            if rel < 0.35:
                flags.append(f"Likes/views {lr*100:.2f}% vs campaign usual {base['like']*100:.2f}% (only {rel*100:.0f}% of normal)"); score += 2
            elif rel < 0.6:
                flags.append(f"Likes/views {lr*100:.2f}% below campaign usual {base['like']*100:.2f}%"); score += 1
            elif rel > 4:
                flags.append(f"Likes/views {lr*100:.2f}% is {rel:.1f}x campaign usual (possible fake likes)"); score += 1
            if base["repost"] > 0 and v >= 3000:
                rr = (s / v) / base["repost"]
                if rr < 0.2:
                    flags.append("Reposts far below campaign usual"); score += 1
            if base["reply"] > 0 and v >= 3000:
                cr = (c / v) / base["reply"]
                if cr < 0.2:
                    flags.append("Replies far below campaign usual"); score += 1
        else:
            if lr < 0.005:
                flags.append(f"Very low likes/views ({lr*100:.2f}%) - normal is 1-5%"); score += 2
            elif lr < 0.01:
                flags.append(f"Low likes/views ({lr*100:.2f}%)"); score += 1
    if v >= 5000 and c == 0:
        flags.append("High views but zero replies"); score += 1
    if v >= 5000 and s == 0:
        flags.append("High views but zero reposts"); score += 1
    if l > v > 0:
        flags.append("Likes more than views (impossible)"); score += 3
    if followers and followers > 0 and v >= 3000:
        ratio = v / followers
        if ratio > 100:
            flags.append(f"Views {ratio:.0f}x the account's followers"); score += 2
        elif ratio > 30:
            flags.append(f"Views {ratio:.0f}x the account's followers"); score += 1

    # ratio trend: views grew a lot but likes did not follow
    if len(series) >= 2:
        fv, fl = int(series[0][1] or 0), int(series[0][2] or 0)
        if fv >= 500 and v >= fv * 3 and fl > 0:
            r0, r1 = fl / fv, l / v
            if r1 < r0 * 0.4:
                flags.append(f"Engagement ratio fell {r0*100:.2f}% -> {r1*100:.2f}% while views grew {v/fv:.1f}x"); score += 2

    # growth spikes between snapshots
    deltas = []
    for i in range(1, len(series)):
        dv = int(series[i][1] or 0) - int(series[i - 1][1] or 0)
        if dv > 0:
            deltas.append(dv)
    if len(deltas) >= 3:
        last = deltas[-1]
        med = statistics.median(deltas[:-1]) or 1
        if last >= 2000 and last > med * 8:
            flags.append(f"Sudden spike: +{last:,} views in one refresh (usual +{int(med):,})"); score += 2

    return score, flags


TARGET_ER = 0.01      # the usual campaign engagement requirement (1%)


def _stdev(xs):
    return statistics.pstdev(xs) if len(xs) > 1 else 0.0


def _exact(series, user_ratios):
    """Botters buy views, then add exactly enough likes to just clear the engagement rule, so the ratio sits
    right on the threshold and never moves. Real audiences scatter around it. -> (score, flags)"""
    flags, score = [], 0
    if not series:
        return 0, flags
    _, v, l, c, s_ = series[-1]
    v, l = int(v or 0), int(l or 0)
    if v >= 1000:
        lr = l / v
        d = abs(lr - TARGET_ER)
        if d <= 0.0005:
            flags.append(f"Likes/views {lr*100:.2f}% is almost EXACTLY the 1% target (genuine clips scatter around it)"); score += 3
        elif d <= 0.0015:
            flags.append(f"Likes/views {lr*100:.2f}% sits tightly on the 1% target (+/-0.15%)"); score += 1
    ur = [r for r in (user_ratios or []) if r is not None]
    if len(ur) >= 3 and _stdev(ur) < 0.0008 and 0.006 <= (sum(ur) / len(ur)) <= 0.016:
        flags.append(f"All of this clipper's clips show the same engagement ({sum(ur)/len(ur)*100:.2f}% +/- {_stdev(ur)*100:.2f}%) - unnaturally uniform"); score += 2
    pts = [(int(x[1] or 0), int(x[2] or 0)) for x in series if int(x[1] or 0) >= 500]
    if len(pts) >= 4 and pts[-1][0] >= pts[0][0] * 2:
        rs = [b / a for a, b in pts]
        if _stdev(rs) < 0.0005:
            flags.append(f"Likes grow in lock-step with views (ratio frozen at {rs[-1]*100:.2f}% over {len(rs)} snapshots)"); score += 2
    return score, flags


def _level(score):
    return "HIGH" if score >= 4 else "MEDIUM" if score >= 2 else "LOW" if score >= 1 else "CLEAN"


def _rating(score):
    return max(0, 100 - 14 * int(score))


def _extra(meta, submitted_at, views, user_median_views, organic_median=0):
    """Signals from the post itself + the account + the clipper's other clips.
    meta = {posted_at, followers, following, statuses, joined}  (any may be missing)."""
    flags, score = [], 0
    if meta:
        pa = meta.get("posted_at")
        if pa and submitted_at:
            gap_h = (submitted_at - pa).total_seconds() / 3600.0
            if gap_h > 24 * 14:
                flags.append(f"Posted {gap_h/24:.0f} days before it was submitted (looks like an old/organic post)"); score += 2
            elif gap_h > 24 * 3:
                flags.append(f"Posted {gap_h/24:.0f} days before submission"); score += 1
            elif gap_h < -1:
                flags.append("Submitted before the post time (time mismatch)"); score += 1
        fo, fg = meta.get("followers") or 0, meta.get("following") or 0
        if fo and fg and fg > fo * 5 and fg > 500:
            flags.append(f"Account follows {fg:,} but has {fo:,} followers (follow-back pattern)"); score += 1
        j = meta.get("joined")
        if j and pa and (pa - j).days < 30:
            flags.append("Account was less than 30 days old at post time"); score += 1
        st = meta.get("statuses")
        if st is not None and st < 20 and views >= 5000:
            flags.append(f"Account has only {st} posts but this one has {views:,} views"); score += 1
    if user_median_views and user_median_views >= 200 and views >= user_median_views * 8 and views >= 5000:
        flags.append(f"{views/user_median_views:.0f}x this clipper's usual views per clip"); score += 1
    if organic_median and organic_median >= 100 and views >= organic_median * 10 and views >= 5000:
        flags.append(f"{views/organic_median:.0f}x the views of this account's recent normal posts ({int(organic_median):,})"); score += 1
    return score, flags


def register(app, mysql, bot_secret, resync=None):
    import json as _json
    import re as _re
    import urllib.request
    import datetime as _dt

    def bot_ok():
        return bool(bot_secret) and request.headers.get("X-Bot-Secret") == bot_secret

    def admin_ok():
        return bool(session.get("admin_logged_in")) and session.get("admin_role", "super") == "super"             and not session.get("acting_as_email")

    def ensure():
        global _READY
        if _READY:
            return
        cur = mysql.connection.cursor()
        cur.execute("""CREATE TABLE IF NOT EXISTS clip_metrics (
            id BIGINT AUTO_INCREMENT PRIMARY KEY,
            platform VARCHAR(8) NOT NULL,
            url VARCHAR(500) NOT NULL,
            clip_id INT NULL,
            discord_id BIGINT NULL,
            campaign VARCHAR(120) NULL,
            views BIGINT DEFAULT 0,
            likes BIGINT DEFAULT 0,
            comments BIGINT DEFAULT 0,
            shares BIGINT DEFAULT 0,
            captured_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_url (url(190)),
            INDEX idx_plat (platform, campaign)
        )""")
        cur.execute("""CREATE TABLE IF NOT EXISTS clip_meta (
            url VARCHAR(500) NOT NULL,
            posted_at DATETIME NULL,
            followers INT NULL, following INT NULL, statuses INT NULL,
            joined DATETIME NULL, handle VARCHAR(100) NULL, avatar VARCHAR(500) NULL,
            fetched_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (url(190))
        )""")
        cur.execute("""CREATE TABLE IF NOT EXISTS clip_insights (
            id INT AUTO_INCREMENT PRIMARY KEY,
            url VARCHAR(500) NOT NULL,
            kind VARCHAR(20) DEFAULT 'insight',
            mime VARCHAR(60), data LONGBLOB, note VARCHAR(500),
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_url (url(190))
        )""")
        cur.execute("""CREATE TABLE IF NOT EXISTS bot_events (
            id INT AUTO_INCREMENT PRIMARY KEY,
            kind VARCHAR(30) NOT NULL,
            payload TEXT,
            ekey VARCHAR(80) NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            processed TINYINT DEFAULT 0,
            INDEX idx_proc (processed)
        )""")
        cur.execute("""CREATE TABLE IF NOT EXISTS acct_timeline (
            discord_id BIGINT PRIMARY KEY,
            median_views INT, n INT,
            fetched_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )""")
        mysql.connection.commit()
        cur.close()
        _READY = True

    # ------------------------------------------------------------ bot asks for a campaign's website numbers
    @app.route("/api/bot/campaign-web-info", methods=["POST"])
    def bot_campaign_web_info():
        """CPM and working budget the CLIENT sees for a Discord campaign (budget = after management fee)."""
        if not bot_ok():
            return jsonify({"success": False, "message": "Unauthorized"}), 401
        slug = ((request.get_json(silent=True) or {}).get("campaign_slug") or "").strip()
        try:
            cur = mysql.connection.cursor()
            cur.execute("SELECT website_campaign_id FROM discord_campaigns WHERE slug=%s AND sync_status='approved'", (slug,))
            m = cur.fetchone()
            if not m or not m.get("website_campaign_id"):
                cur.close()
                return jsonify({"success": True, "linked": False})
            cur.execute("SELECT campaign_id, budget_total, cpm_rate, target_views, fee_mode, fee_percent, "
                        "amount_paid, amount_received FROM campaigns WHERE campaign_id=%s", (m["website_campaign_id"],))
            c = cur.fetchone()
            cur.close()
            if not c:
                return jsonify({"success": True, "linked": False})
            total = float(c.get("budget_total") or 0)
            cpm_now, target_now = float(c.get("cpm_rate") or 0), int(c.get("target_views") or 0)
            try:                      # several cycles: the Budget-used channel follows the CURRENT cycle only
                import cycles_web
                cur2 = mysql.connection.cursor()
                cv = cycles_web.current_values(cur2, c["campaign_id"])
                cur2.close()
                if cv:
                    total, target_now = cv["budget_total"], cv["target_views"]
            except Exception as _e:
                print("campaign-web-info: current-cycle values failed:", _e)
            work = total
            fee_yes = (c.get("fee_mode") or "").upper() == "YES" and c.get("fee_percent") is not None
            if c.get("amount_paid") is not None and c.get("amount_received") is not None:
                # real budget = amount received - management fee (fee % of the amount paid) - current cycle
                paid, recv = float(c["amount_paid"]), float(c["amount_received"])
                work = round(max(recv - (paid * float(c["fee_percent"]) / 100.0 if fee_yes else 0.0), 0.0), 2)
            elif fee_yes:
                work = round(total * (100.0 - float(c["fee_percent"])) / 100.0, 2)
            return jsonify({"success": True, "linked": True, "campaign_id": c["campaign_id"],
                            "cpm": cpm_now, "budget_total": total, "budget_working": work,
                            "target_views": target_now})
        except Exception as e:
            return jsonify({"success": False, "message": str(e)[:160]}), 500

    # ------------------------------------------------------------ bot -> snapshots
    @app.route("/api/bot/metrics", methods=["POST"])
    def bot_metrics():
        if not bot_ok():
            return jsonify({"success": False, "message": "Unauthorized"}), 401
        items = (request.get_json(silent=True) or {}).get("items", [])
        try:
            ensure()
            cur = mysql.connection.cursor()
            n = 0
            for it in items:
                url = (it.get("url") or "").strip()[:500]
                if not url:
                    continue
                v, l, c, s = (int(it.get(k) or 0) for k in ("views", "likes", "comments", "shares"))
                cur.execute("""SELECT views, likes, comments, shares,
                                      TIMESTAMPDIFF(MINUTE, captured_at, NOW()) AS age
                               FROM clip_metrics WHERE url=%s ORDER BY id DESC LIMIT 1""", (url,))
                last = cur.fetchone()
                if last and last["age"] is not None and last["age"] < 10 and                         (last["views"], last["likes"], last["comments"], last["shares"]) == (v, l, c, s):
                    continue
                cur.execute("""INSERT INTO clip_metrics
                    (platform,url,clip_id,discord_id,campaign,views,likes,comments,shares)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    ((it.get("platform") or "").upper()[:8], url, it.get("clip_id"),
                     it.get("discord_id"), (it.get("campaign") or "")[:120], v, l, c, s))
                n += 1
            mysql.connection.commit()
            cur.close()
            return jsonify({"success": True, "saved": n})
        except Exception as e:
            try: mysql.connection.rollback()
            except Exception: pass
            return jsonify({"success": False, "message": str(e)}), 500

    def emit(kind, payload, key=None, throttle_min=0):
        """Queue an event for the Discord bot (it polls /api/bot/events). Throttled per key."""
        try:
            ensure()
            cur = mysql.connection.cursor()
            if key and throttle_min:
                cur.execute("SELECT id FROM bot_events WHERE ekey=%s AND created_at > NOW() - INTERVAL %s MINUTE LIMIT 1",
                            (key, int(throttle_min)))
                if cur.fetchone():
                    cur.close()
                    return False
            cur.execute("INSERT INTO bot_events (kind,payload,ekey) VALUES (%s,%s,%s)",
                        (kind, _json.dumps(payload, default=str), key))
            cur.execute("DELETE FROM bot_events WHERE processed=1 AND created_at < NOW() - INTERVAL 3 DAY")
            mysql.connection.commit()
            cur.close()
            return True
        except Exception as e:
            print(f"[analytics] emit failed: {e}")
            return False

    app.extensions["emit_event"] = emit

    @app.route("/api/bot/events", methods=["POST"])
    def bot_events():
        if not bot_ok():
            return jsonify({"success": False}), 401
        try:
            ensure()
            cur = mysql.connection.cursor()
            cur.execute("SELECT id, kind, payload, created_at FROM bot_events WHERE processed=0 ORDER BY id LIMIT 30")
            rows = cur.fetchall()
            if rows:
                ids = [r["id"] for r in rows]
                cur.execute("UPDATE bot_events SET processed=1 WHERE id IN (" + ",".join(["%s"] * len(ids)) + ")", tuple(ids))
                mysql.connection.commit()
            cur.close()
            ev = []
            for r in rows:
                try:
                    p = _json.loads(r["payload"] or "{}")
                except Exception:
                    p = {}
                ev.append({"id": r["id"], "kind": r["kind"], "payload": p, "at": r["created_at"].strftime("%Y-%m-%d %H:%M")})
            return jsonify({"success": True, "events": ev})
        except Exception as e:
            return jsonify({"success": False, "message": str(e)}), 500

    @app.route("/api/admin/analytics/shame-request", methods=["POST"])
    def analytics_shame_request():
        if not admin_ok():
            return jsonify({"success": False}), 401
        d = request.get_json(silent=True) or {}
        uid = str(d.get("discord_id") or "").strip()
        if not uid.isdigit():
            return jsonify({"success": False, "message": "This clip has no Discord user linked yet"}), 400
        ok = emit("shame_request", {
            "discord_id": uid, "url": (d.get("url") or "")[:500], "campaign": d.get("campaign_name") or "",
            "views": d.get("views"), "rating": d.get("rating"), "flags": (d.get("flags") or [])[:6],
            "admin": session.get("admin_email") or "admin"})
        return jsonify({"success": bool(ok), "message": "Sent to the Hall of Shame logs channel on Discord" if ok else "Could not queue the request"})

    # ------------------------------------------------------------ helpers
    def names():
        cur = mysql.connection.cursor()
        m = {}
        names.alias = {}
        try:
            cur.execute("SELECT campaign_id, campaign_name FROM campaigns")
            for r in cur.fetchall():
                m[r["campaign_id"]] = r["campaign_name"]
        except Exception:
            pass
        try:
            cur.execute("SELECT slug, display_name, website_campaign_id FROM discord_campaigns")
            for r in cur.fetchall():
                nm = r["display_name"] or (m.get(r["website_campaign_id"]) if r["website_campaign_id"] else None)
                m[r["slug"]] = nm or r["slug"]
                if r["website_campaign_id"] and r["website_campaign_id"] not in m and nm:
                    m[r["website_campaign_id"]] = nm
                if r["website_campaign_id"]:
                    names.alias[r["website_campaign_id"]] = r["slug"]     # CX-id -> slug
        except Exception:
            pass
        cur.close()
        return m

    def fetch_fx(url):
        mt = _re.search(r"status/(\d+)", url or "")
        if not mt:
            return None
        try:
            req = urllib.request.Request(f"https://api.fxtwitter.com/status/{mt.group(1)}",
                                         headers={"User-Agent": "Mozilla/5.0 (compatible; MagnetiseMedia/1.0)"})
            with urllib.request.urlopen(req, timeout=8) as r:
                js = _json.loads(r.read().decode())
        except Exception:
            return None
        t = js.get("tweet") or {}
        a = t.get("author") or {}
        if not a:
            return None

        def dt(v):
            try:
                return _dt.datetime.fromtimestamp(int(v))
            except Exception:
                return None
        posted = dt(t.get("created_timestamp"))
        joined = None
        try:
            joined = _dt.datetime.strptime(a.get("joined", ""), "%a %b %d %H:%M:%S %z %Y").replace(tzinfo=None)
        except Exception:
            pass
        return {"posted_at": posted, "followers": a.get("followers"), "following": a.get("following"),
                "statuses": a.get("tweets"), "joined": joined, "handle": a.get("screen_name"),
                "avatar": a.get("avatar_url")}

    def save_meta(cur, url, m):
        cur.execute("""REPLACE INTO clip_meta (url,posted_at,followers,following,statuses,joined,handle,avatar,fetched_at)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,NOW())""",
                    (url[:500], m["posted_at"], m["followers"], m["following"], m["statuses"], m["joined"],
                     (m.get("handle") or "")[:100], (m.get("avatar") or "")[:500]))

    def build(platform, campaign="", user=""):
        """-> list of clip dicts with rating/flags/series."""
        cur = mysql.connection.cursor()
        q = "SELECT * FROM clip_metrics WHERE platform=%s"
        args = [platform]
        if campaign:
            q += " AND campaign=%s"; args.append(campaign)
        if user:
            q += " AND CAST(discord_id AS CHAR)=%s"; args.append(user)
        q += " ORDER BY id ASC LIMIT 30000"
        cur.execute(q, tuple(args))
        by = {}
        for r in cur.fetchall():
            by.setdefault(r["url"], []).append(r)

        # website's own clip rows (older clips without snapshots) + submit time + review status
        added, known, status_of = {}, [], {}
        try:
            cur.execute("SELECT url, status, reject_reason, reviewed_by FROM clips")
            for k in cur.fetchall():
                if k["url"]:
                    status_of[k["url"].strip()] = k
        except Exception:
            pass
        try:
            cur.execute("SELECT url, views, campaign_id, clipper_name, added_at FROM clips "
                        "WHERE LOWER(platform) IN ('x','twitter')")
            known = cur.fetchall()
        except Exception:
            known = []
        for k in known:
            if k["url"]:
                added[k["url"].strip()] = k["added_at"]
        nm = names()
        alias = getattr(names, "alias", {})
        for k in known:
            u = (k["url"] or "").strip()
            if not u or u in by or user:
                continue
            ck = alias.get(k["campaign_id"], k["campaign_id"])
            if campaign and (ck or "") != campaign:
                continue
            by[u] = [{"url": u, "clip_id": None, "discord_id": None, "campaign": ck,
                      "views": k["views"] or 0, "likes": 0, "comments": 0, "shares": 0,
                      "captured_at": k["added_at"] or _dt.datetime.now(), "_noshot": True,
                      "_who": k["clipper_name"]}]
        # likes etc. for those: use the website clips row if it has them
        try:
            cur.execute("SELECT url, likes, comments, shares FROM clips WHERE LOWER(platform) IN ('x','twitter')")
            for k in cur.fetchall():
                lst = by.get((k["url"] or "").strip())
                if lst and lst[-1].get("_noshot"):
                    lst[-1]["likes"], lst[-1]["comments"], lst[-1]["shares"] = k["likes"] or 0, k["comments"] or 0, k["shares"] or 0
        except Exception:
            pass

        fol, handles = {}, {}
        try:
            cur.execute("SELECT discord_id, username, followers FROM oauth_accounts WHERE platform='X'")
            for r in cur.fetchall():
                d = int(r["discord_id"])
                fol[d] = max(fol.get(d, 0), int(r["followers"] or 0))
                handles.setdefault(d, []).append("@" + (r["username"] or "?"))
        except Exception:
            pass
        tlm = {}
        try:
            cur.execute("SELECT discord_id, median_views FROM acct_timeline")
            for r in cur.fetchall():
                tlm[int(r["discord_id"])] = int(r["median_views"] or 0)
        except Exception:
            pass
        meta = {}
        try:
            cur.execute("SELECT * FROM clip_meta")
            for r in cur.fetchall():
                meta[r["url"]] = r
        except Exception:
            pass
        cur.close()

        per_camp, per_user, user_ratio = {}, {}, {}
        for url, lst in by.items():
            r = lst[-1]
            t4 = (int(r["views"]), int(r["likes"]), int(r["comments"]), int(r["shares"]))
            per_camp.setdefault(r["campaign"], []).append(t4)
            if r["discord_id"]:
                per_user.setdefault(int(r["discord_id"]), []).append(t4[0])
                if t4[0] >= 1000:
                    user_ratio.setdefault(int(r["discord_id"]), []).append(t4[1] / t4[0])
        bases = {k: _baseline(v) for k, v in per_camp.items()}

        out = []
        for url, lst in by.items():
            last = lst[-1]
            noshot = bool(last.get("_noshot"))
            series = [(r["captured_at"], r["views"], r["likes"], r["comments"], r["shares"]) for r in lst]
            did = int(last["discord_id"]) if last["discord_id"] else None
            f = fol.get(did, 0) if did else 0
            m = meta.get(url)
            if m and m.get("followers"):
                f = max(f, int(m["followers"]))
            score, flags = _flags(platform, series, f, bases.get(last["campaign"]))
            submitted = added.get(url) or lst[0]["captured_at"]
            others = [v for d_, vs in per_user.items() if d_ == did for v in vs]
            umed = _median([v for v in others if v != int(last["views"])]) if len(others) >= 4 else 0
            s2, f2 = _extra(m, submitted, int(last["views"]), umed, tlm.get(did, 0) if did else 0)
            score += s2
            flags += f2
            s3, f3 = _exact(series, user_ratio.get(did, []) if did else [])
            score += s3
            flags += f3
            stt = status_of.get(url) or {}
            views_now = int(last["views"])
            org = tlm.get(did, 0) if did else 0
            if org:
                exp_lo, exp_hi, exp_basis = int(org * 0.4), int(org * 3), "recent posts of this account"
            elif f:
                exp_lo, exp_hi, exp_basis = int(f * 0.1), int(f * 3), "follower count (typical organic reach 0.1x-3x)"
            else:
                exp_lo = exp_hi = 0
                exp_basis = ""
            out.append({
                "url": url, "clip_id": last["clip_id"], "discord_id": str(did or ""),
                "who": ", ".join(handles.get(did, [])) or (m or {}).get("handle") and "@" + m["handle"] or last.get("_who") or "",
                "campaign": last["campaign"], "campaign_name": nm.get(last["campaign"], last["campaign"]),
                "followers": f, "views": int(last["views"]), "likes": int(last["likes"]),
                "comments": int(last["comments"]), "shares": int(last["shares"]),
                "score": score, "rating": _rating(score), "level": _level(score), "flags": flags,
                "no_snapshots": noshot,
                "submitted": submitted.strftime("%d %b %Y %H:%M") if submitted else "-",
                "posted": m["posted_at"].strftime("%d %b %Y %H:%M") if m and m.get("posted_at") else "-",
                "first_seen": "-" if noshot else lst[0]["captured_at"].strftime("%d %b %H:%M"),
                "series": [] if noshot else [[s_[0].strftime("%d %b %H:%M"), int(s_[1]), int(s_[2]), int(s_[3]), int(s_[4])]
                                             for s_ in series][-80:],
                "base": bases.get(last["campaign"]),
                "status": (stt.get("status") or "pending").lower(), "reject_reason": stt.get("reject_reason") or "",
                "reviewed_by": stt.get("reviewed_by") or "",
                "organic_median": org, "expected_low": exp_lo, "expected_high": exp_hi, "expected_basis": exp_basis,
                "er": (int(last["likes"]) / views_now) if views_now else 0,
                "interactions": int(last["likes"]) + int(last["comments"]) + int(last["shares"]),
                "joined": m["joined"].strftime("%d %b %Y") if m and m.get("joined") else "-",
                "avatar": (m or {}).get("avatar") or "",
                "snapshots": 0 if noshot else len(lst),
                "acct": {k: (m[k] if m else None) for k in ("followers", "following", "statuses")} if m else None,
            })
        out.sort(key=lambda c: (c["rating"], -(c["clip_id"] or 0)))
        return out

    # ------------------------------------------------------------ admin API
    @app.route("/api/admin/analytics/clips")
    def analytics_clips():
        if not session.get("admin_logged_in"):
            return jsonify({"success": False}), 401
        if not admin_ok():
            return jsonify({"success": False, "message": "Super admin only"}), 403
        platform = (request.args.get("platform") or "X").upper()
        if platform not in ENABLED:
            return jsonify({"success": True, "enabled": sorted(ENABLED), "clips": [], "campaigns": []})
        try:
            ensure()
            clips = build(platform, (request.args.get("campaign") or "").strip(), (request.args.get("user") or "").strip())
            seen = {}
            for c in build(platform):
                seen[c["campaign"]] = c["campaign_name"]
            uniq = {}
            for k, v in sorted(seen.items(), key=lambda x: str(x[1])):
                uniq.setdefault(v, k)
            camps = [{"key": k, "name": v} for v, k in uniq.items()]
            return jsonify({"success": True, "enabled": sorted(ENABLED), "campaigns": camps, "clips": clips})
        except Exception as e:
            return jsonify({"success": False, "message": str(e)}), 500

    @app.route("/api/admin/analytics/detail")
    def analytics_detail():
        if not admin_ok():
            return jsonify({"success": False}), 401
        url = (request.args.get("url") or "").strip()
        platform = (request.args.get("platform") or "X").upper()
        try:
            ensure()
            cur = mysql.connection.cursor()
            cur.execute("SELECT fetched_at FROM clip_meta WHERE url=%s", (url[:500],))
            row = cur.fetchone()
            force = request.args.get("refresh") == "1"
            stale = force or (not row) or (_dt.datetime.now() - row["fetched_at"]).total_seconds() > 30 * 60
            if stale and platform == "X":
                m = fetch_fx(url)
                if m:
                    save_meta(cur, url, m)
                    mysql.connection.commit()
                else:
                    emit("health", {"platform": "X", "level": "warn", "title": "fxtwitter lookup failed",
                                    "text": f"Could not read post details for {url} (posted time / account info missing in analytics)."},
                         key="fxfail", throttle_min=60)
            # organic timeline through the connected OAuth account (24h cache)
            did = (request.args.get("discord_id") or "").strip()
            tl = app.extensions.get("x_timeline")
            if platform == "X" and did.isdigit() and tl:
                cur.execute("SELECT fetched_at FROM acct_timeline WHERE discord_id=%s", (int(did),))
                r0 = cur.fetchone()
                if force or (not r0) or (_dt.datetime.now() - r0["fetched_at"]).total_seconds() > 24 * 3600:
                    vs, err = tl(int(did), 20)
                    if vs:
                        cur.execute("REPLACE INTO acct_timeline (discord_id, median_views, n) VALUES (%s,%s,%s)",
                                    (int(did), int(_median(vs)), len(vs)))
                        mysql.connection.commit()
            cur.execute("SELECT id, kind, note, created_at FROM clip_insights WHERE url=%s ORDER BY id", (url[:500],))
            ins = [{"id": r["id"], "kind": r["kind"], "note": r["note"] or "",
                    "at": r["created_at"].strftime("%d %b %H:%M")} for r in cur.fetchall()]
            cur.close()
            camp = (request.args.get("campaign") or "").strip()
            clip = next((c for c in build(platform, camp) if c["url"] == url), None)
            return jsonify({"success": True, "clip": clip, "insights": ins})
        except Exception as e:
            return jsonify({"success": False, "message": str(e)}), 500

    @app.route("/api/admin/analytics/decision", methods=["POST"])
    def analytics_decision():
        """Approve / reject a clip from the website. Updates the website rows, re-syncs the campaign totals and
        queues the change for the Discord bot (outbox) so Discord matches."""
        if not admin_ok():
            return jsonify({"success": False}), 401
        d = request.get_json(silent=True) or {}
        url = (d.get("url") or "").strip()
        decision = (d.get("decision") or "").lower()
        reason = (d.get("reason") or "").strip()[:300]
        if decision not in ("approved", "rejected") or not url:
            return jsonify({"success": False, "message": "Bad request"}), 400
        if decision == "rejected" and not reason:
            return jsonify({"success": False, "message": "A reason is required to reject"}), 400
        who = session.get("admin_name") or session.get("admin_email") or "admin"
        try:
            cur = mysql.connection.cursor()
            cur.execute("UPDATE top_clips SET status=%s, reject_reason=%s, reviewed_by=%s WHERE url=%s",
                        (decision, reason or None, who, url))
            cur.execute("UPDATE clips SET status=%s, reject_reason=%s, reviewed_by=%s WHERE url=%s",
                        (decision, reason or None, who, url))
            cids = []
            for tbl in ("top_clips", "clips"):          # separate queries: the two tables use different collations
                cur.execute(f"SELECT DISTINCT campaign_id FROM {tbl} WHERE url=%s", (url,))
                for r in cur.fetchall():
                    if r.get("campaign_id") and r["campaign_id"] not in cids:
                        cids.append(r["campaign_id"])
            for cid in cids:
                if resync:
                    resync(cur, cid)
                cur.execute("INSERT INTO clip_sync_outbox (campaign_id, clip_url, status, reason) VALUES (%s,%s,%s,%s)",
                            (cid, url, decision, reason or None))
            mysql.connection.commit()
            cur.close()
            return jsonify({"success": True, "status": decision, "reason": reason})
        except Exception as e:
            try: mysql.connection.rollback()
            except Exception: pass
            return jsonify({"success": False, "message": str(e)}), 500

    @app.route("/api/bot/shame-purge", methods=["POST"])
    def bot_shame_purge():
        """Hall of Shame: reject every clip of a banned user on the website (matched by Discord id, connected
        account names and clipper names), with reason 'Botting', and re-sync the campaign totals."""
        if not bot_ok():
            return jsonify({"success": False}), 401
        d = request.get_json(silent=True) or {}
        did = str(d.get("discord_id") or "")
        names_ = [str(n).strip().lstrip("@").lower() for n in (d.get("names") or []) if str(n).strip()]
        reason = (d.get("reason") or "Botting")[:300]
        try:
            ensure()
            cur = mysql.connection.cursor()
            urls = set()
            if did.isdigit():
                cur.execute("SELECT DISTINCT url FROM clip_metrics WHERE discord_id=%s", (int(did),))
                urls |= {r["url"] for r in cur.fetchall()}
            rows = []
            for tbl in ("top_clips", "clips"):
                try:
                    cur.execute(f"SELECT url, campaign_id, clipper_name, account_username, status FROM {tbl}")
                    rows += cur.fetchall()
                except Exception:
                    pass
            hit = set()
            for r in rows:
                if (r.get("status") or "").lower() == "rejected":
                    continue
                if (r["url"] in urls) or ((r.get("account_username") or "").strip().lstrip("@").lower() in names_) \
                        or ((r.get("clipper_name") or "").strip().lstrip("@").lower() in names_):
                    hit.add((r["url"], r["campaign_id"]))
            for tbl in ("top_clips", "clips"):
                for url, cid in hit:
                    cur.execute(f"UPDATE {tbl} SET status='rejected', reject_reason=%s, reviewed_by=%s WHERE url=%s AND campaign_id=%s",
                                (reason, "Hall of Shame", url, cid))
            if resync:
                for cid in {c for _, c in hit if c}:
                    resync(cur, cid)
            mysql.connection.commit()
            cur.close()
            return jsonify({"success": True, "rejected": len(hit)})
        except Exception as e:
            try: mysql.connection.rollback()
            except Exception: pass
            return jsonify({"success": False, "message": str(e)}), 500

    @app.route("/admin/analytics/clip")
    def analytics_clip_page():
        if not session.get("admin_logged_in"):
            return Response("", 302, {"Location": "/admin"})
        return Response(PAGE2, mimetype="text/html")

    @app.route("/api/admin/analytics/insights", methods=["POST"])
    def analytics_insight_upload():
        if not admin_ok():
            return jsonify({"success": False}), 401
        f = request.files.get("image")
        url = (request.form.get("url") or "").strip()[:500]
        if not f or not url:
            return jsonify({"success": False, "message": "Image and clip required"}), 400
        data = f.read()
        if len(data) > 3 * 1024 * 1024:
            return jsonify({"success": False, "message": "Image too large (max 3 MB)"}), 400
        if (f.mimetype or "") not in ("image/png", "image/jpeg", "image/webp"):
            return jsonify({"success": False, "message": "PNG, JPG or WEBP only"}), 400
        kind = request.form.get("kind") if request.form.get("kind") in ("graph", "sources", "insight") else "insight"
        try:
            ensure()
            cur = mysql.connection.cursor()
            cur.execute("SELECT COUNT(*) n FROM clip_insights WHERE url=%s", (url,))
            if cur.fetchone()["n"] >= 8:
                cur.close()
                return jsonify({"success": False, "message": "Max 8 images per clip"}), 400
            cur.execute("INSERT INTO clip_insights (url,kind,mime,data,note) VALUES (%s,%s,%s,%s,%s)",
                        (url, kind, f.mimetype, data, (request.form.get("note") or "")[:500]))
            mysql.connection.commit()
            cur.close()
            return jsonify({"success": True})
        except Exception as e:
            return jsonify({"success": False, "message": str(e)}), 500

    @app.route("/api/admin/analytics/insight/<int:iid>")
    def analytics_insight_get(iid):
        if not admin_ok():
            return Response("", 401)
        cur = mysql.connection.cursor()
        cur.execute("SELECT mime, data FROM clip_insights WHERE id=%s", (iid,))
        r = cur.fetchone()
        cur.close()
        if not r:
            return Response("", 404)
        return Response(r["data"], mimetype=r["mime"] or "image/png")

    @app.route("/api/admin/analytics/insight/<int:iid>/delete", methods=["POST"])
    def analytics_insight_del(iid):
        if not admin_ok():
            return jsonify({"success": False}), 401
        cur = mysql.connection.cursor()
        cur.execute("DELETE FROM clip_insights WHERE id=%s", (iid,))
        mysql.connection.commit()
        cur.close()
        return jsonify({"success": True})

    @app.route("/admin/analytics")
    def analytics_page():
        if not session.get("admin_logged_in"):
            return Response("", 302, {"Location": "/admin"})
        return Response(PAGE, mimetype="text/html")