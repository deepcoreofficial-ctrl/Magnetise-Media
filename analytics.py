"""Clip analytics (platform-wise): stats snapshots, growth graph and botting flags.

Registered from app.py:  analytics.register(app, mysql, BOT_SECRET)

- Bot pushes a stats snapshot per clip after every refresh  -> POST /api/bot/metrics
- Admin page                                                -> GET  /admin/analytics
- Admin data                                                -> GET  /api/admin/analytics/clips

Botting flags are HEURISTICS (hints for a human to check), not proof.
Currently enabled platform: X.  Other platforms use the same table and just get switched on.
"""
import statistics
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


def register(app, mysql, bot_secret):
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

        # website's own clip rows (older clips without snapshots) + submit time
        added, known = {}, []
        try:
            cur.execute("SELECT url, views, campaign_id, clipper_name, added_at FROM clips "
                        "WHERE LOWER(platform) IN ('x','twitter')")
            known = cur.fetchall()
        except Exception:
            known = []
        for k in known:
            if k["url"]:
                added[k["url"].strip()] = k["added_at"]
        for k in known:
            u = (k["url"] or "").strip()
            if not u or u in by or user:
                continue
            if campaign and (k["campaign_id"] or "") != campaign:
                continue
            by[u] = [{"url": u, "clip_id": None, "discord_id": None, "campaign": k["campaign_id"],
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

        nm = names()
        per_camp, per_user = {}, {}
        for url, lst in by.items():
            r = lst[-1]
            t4 = (int(r["views"]), int(r["likes"]), int(r["comments"]), int(r["shares"]))
            per_camp.setdefault(r["campaign"], []).append(t4)
            if r["discord_id"]:
                per_user.setdefault(int(r["discord_id"]), []).append(t4[0])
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
            camps = [{"key": k, "name": v} for k, v in sorted(seen.items(), key=lambda x: str(x[1]))]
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
            stale = (not row) or (_dt.datetime.now() - row["fetched_at"]).total_seconds() > 30 * 60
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
                if (not r0) or (_dt.datetime.now() - r0["fetched_at"]).total_seconds() > 24 * 3600:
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


PAGE = r"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Clip Analytics</title>
<style>
body{margin:0;font-family:'Inter',system-ui,Segoe UI,Arial,sans-serif;background:#0a0a0a;color:#e6e8ee}
header{padding:14px 18px;border-bottom:1px solid rgba(255,255,255,0.08);display:flex;gap:10px;align-items:center;flex-wrap:wrap}
select,input,button,textarea{background:#161616;color:#e6e8ee;border:1px solid rgba(255,255,255,0.12);border-radius:8px;padding:8px 10px;font-size:13px;font-family:inherit}
button{cursor:pointer}a{color:#fff}
main{padding:16px 18px}
.sum{display:flex;gap:10px;margin-bottom:14px;flex-wrap:wrap}
.card{background:#161616;border:1px solid rgba(255,255,255,0.08);border-radius:12px;padding:10px 14px;min-width:110px}
.card b{display:block;font-size:20px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:9px 8px;border-bottom:1px solid rgba(255,255,255,0.06);text-align:left;vertical-align:middle}
th{color:#8a9aaa;font-weight:600}
tr.row{cursor:pointer}tr.row:hover{background:#111}
.rt{display:inline-block;min-width:44px;text-align:center;padding:3px 10px;border-radius:99px;font-weight:700}
.CLEAN{background:#12402b;color:#6fe3a5}.LOW{background:#263349;color:#9cc2ff}.MEDIUM{background:#5a4510;color:#ffd166}.HIGH{background:#5b1d24;color:#ff8d98}
.muted{color:#8a9aaa}
.det{background:#0d0d0d}
.grid{display:grid;grid-template-columns:1.4fr 1fr;gap:16px;padding:12px 4px}
@media(max-width:900px){.grid{grid-template-columns:1fr}}
canvas{width:100%;height:190px}
.kv{display:grid;grid-template-columns:auto 1fr;gap:4px 14px;font-size:13px;margin-bottom:10px}
.kv span:nth-child(odd){color:#8a9aaa}
.fl{margin:6px 0;padding:6px 10px;border-left:3px solid #ffd166;background:#161616;font-size:12.5px;border-radius:4px}
.thumb{width:130px;height:90px;object-fit:cover;border-radius:8px;border:1px solid rgba(255,255,255,0.12);cursor:zoom-in}
.ins{display:inline-block;margin:0 8px 8px 0;font-size:11px;color:#8a9aaa;vertical-align:top}
h4{margin:12px 0 6px;font-size:13px;color:#fff}
</style></head><body>
<header id="hd">
<select id="plat"></select>
<select id="camp"><option value="">All campaigns</option></select>
<input id="usr" placeholder="User (Discord ID)" style="width:160px">
<select id="lvl"><option value="">All ratings</option><option value="HIGH">Suspicious</option><option value="MEDIUM">Check</option><option value="LOW">Slight</option><option value="CLEAN">Genuine</option></select>
<button onclick="load()">Apply</button></header>
<main>
<div class="sum" id="sum"></div>
<div class="muted" style="margin-bottom:10px">Overall = 100 minus penalties. It is a hint to check by hand, not proof. Click a clip for graph, ratios and insights. Audience demographics are not available for X (platform does not provide them).</div>
<table><thead><tr><th>#</th><th>Clip</th><th>Campaign</th><th>User</th><th>Views</th><th>Likes</th><th>Replies</th><th>Reposts</th><th>Overall</th></tr></thead><tbody id="tb"></tbody></table>
</main>
<script>
let DATA=[],OPEN=null;
const $=id=>document.getElementById(id);
const fmt=n=>(n===null||n===undefined)?'-':Number(n).toLocaleString();
const pc=(a,b)=>b?((a/b)*100).toFixed(2)+'%':'-';
const LBL={CLEAN:'Genuine',LOW:'Slight',MEDIUM:'Check',HIGH:'Suspicious'};
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
async function load(){
  const q=new URLSearchParams({platform:$('plat').value||'X',campaign:$('camp').value,user:$('usr').value.trim()});
  const r=await fetch('/api/admin/analytics/clips?'+q);const d=await r.json();
  if(!d.success){$('tb').innerHTML='<tr><td colspan=9>'+esc(d.message||'Not allowed')+'</td></tr>';return}
  if(!$('plat').options.length){d.enabled.forEach(p=>$('plat').add(new Option(p,p)))}
  const cur=$('camp').value;$('camp').length=1;d.campaigns.forEach(c=>$('camp').add(new Option(c.name,c.key)));$('camp').value=cur;
  DATA=d.clips;render();
}
function render(){
  const lv=$('lvl').value;const L=DATA.filter(c=>!lv||c.level===lv);window._L=L;
  const cnt=k=>DATA.filter(c=>c.level===k).length;
  $('sum').innerHTML=[['Clips',DATA.length],['Suspicious',cnt('HIGH')],['Check',cnt('MEDIUM')],['Slight',cnt('LOW')],['Genuine',cnt('CLEAN')]]
    .map(x=>'<div class="card"><span class="muted">'+x[0]+'</span><b>'+x[1]+'</b></div>').join('');
  $('tb').innerHTML=L.map((c,i)=>'<tr class="row" onclick="tog('+i+')"><td>'+(i+1)+'</td><td><a href="'+esc(c.url)+'" target="_blank" onclick="event.stopPropagation()">open</a></td><td>'+esc(c.campaign_name)+'</td><td>'+esc(c.who||c.discord_id)+'</td><td>'+fmt(c.views)+'</td><td>'+fmt(c.likes)+'</td><td>'+fmt(c.comments)+'</td><td>'+fmt(c.shares)+'</td><td><span class="rt '+c.level+'">'+c.rating+'</span></td></tr><tr class="det" id="d'+i+'" style="display:none"><td colspan="9" id="dc'+i+'"></td></tr>').join('');
}
async function tog(i){
  const r=$('d'+i);
  if(r.style.display!=='none'){r.style.display='none';return}
  r.style.display='table-row';$('dc'+i).innerHTML='<div class="muted" style="padding:14px">Loading...</div>';
  const c=window._L[i];
  const q=new URLSearchParams({url:c.url,platform:$('plat').value||'X',campaign:c.campaign||'',discord_id:c.discord_id||''});
  const d=await(await fetch('/api/admin/analytics/detail?'+q)).json();
  if(!d.success||!d.clip){$('dc'+i).innerHTML='<div class="muted" style="padding:14px">'+esc(d.message||'No data')+'</div>';return}
  detail(i,d.clip,d.insights);
}
function detail(i,c,ins){
  const b=c.base,a=c.acct;
  const kv=[
   ['Overall',c.rating+' / 100 ('+LBL[c.level]+')'],
   ['Posted',c.posted],['Submitted',c.submitted],['Tracking since',c.first_seen],
   ['Likes / views',pc(c.likes,c.views)+(b?'   (campaign usual '+(b.like*100).toFixed(2)+'%)':'')],
   ['Replies / views',pc(c.comments,c.views)+(b?'   (usual '+(b.reply*100).toFixed(2)+'%)':'')],
   ['Reposts / views',pc(c.shares,c.views)+(b?'   (usual '+(b.repost*100).toFixed(2)+'%)':'')],
   ['Account',a?('followers '+fmt(a.followers)+', following '+fmt(a.following)+', posts '+fmt(a.statuses)):('followers '+fmt(c.followers))]
  ].map(x=>'<span>'+x[0]+'</span><span>'+esc(x[1])+'</span>').join('');
  const fl=c.flags.length?c.flags.map(f=>'<div class="fl">'+esc(f)+'</div>').join(''):'<div class="muted">No warning signs found.</div>';
  const imgs=ins.map(x=>'<span class="ins"><a href="/api/admin/analytics/insight/'+x.id+'" target="_blank"><img class="thumb" src="/api/admin/analytics/insight/'+x.id+'"></a><br>'+esc(x.kind)+(x.note?': '+esc(x.note):'')+' <a href="#" onclick="delIns('+x.id+','+i+');return false">remove</a></span>').join('');
  $('dc'+i).innerHTML='<div class="grid"><div><div class="muted" style="margin-bottom:4px">Views over time</div><canvas id="g'+i+'" width="760" height="190"></canvas>'
   +'<h4>Admin insights (screenshots from X analytics)</h4><div>'+imgs+'</div>'
   +'<div style="margin-top:6px"><select id="k'+i+'"><option value="graph">Graph</option><option value="sources">Source of views</option><option value="insight">Other</option></select> <input type="file" id="f'+i+'" accept="image/*"> <input id="n'+i+'" placeholder="Note (optional)" style="width:170px"> <button onclick="up('+i+')">Upload insights</button></div></div>'
   +'<div><div class="kv">'+kv+'</div><h4>Signals</h4>'+fl+'<div style="margin-top:14px"><button onclick="shame('+i+')" style="border-color:#8a2b36;color:#ff8d98">Send to Hall of Shame</button></div></div></div>';
  window._D=window._D||{};window._D[i]=c;draw(i,c);
}
async function shame(i){
  const c=window._L[i];
  if(!c.discord_id){alert('No Discord user is linked to this clip yet.');return}
  if(!confirm('Send this clip/user to the Hall of Shame logs on Discord? Nothing is banned until an admin runs it there.'))return;
  const d=await(await fetch('/api/admin/analytics/shame-request',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({discord_id:c.discord_id,url:c.url,campaign_name:c.campaign_name,views:c.views,rating:c.rating,flags:c.flags})})).json();
  alert(d.message||'Done');
}
async function up(i){
  const f=$('f'+i).files[0];if(!f){alert('Choose an image');return}
  const fd=new FormData();fd.append('image',f);fd.append('url',window._L[i].url);fd.append('kind',$('k'+i).value);fd.append('note',$('n'+i).value);
  const d=await(await fetch('/api/admin/analytics/insights',{method:'POST',body:fd})).json();
  if(!d.success){alert(d.message||'Failed');return}
  $('d'+i).style.display='none';tog(i);
}
async function delIns(id,i){
  if(!confirm('Remove this image?'))return;
  await fetch('/api/admin/analytics/insight/'+id+'/delete',{method:'POST'});
  $('d'+i).style.display='none';tog(i);
}
function draw(i,c){
  const s=c.series,cv=$('g'+i),x=cv.getContext('2d'),W=cv.width,H=cv.height;x.clearRect(0,0,W,H);
  x.font='11px sans-serif';
  if(s.length<2){x.fillStyle='#8a9aaa';x.fillText('Graph fills as hourly snapshots come in ('+s.length+' so far).',10,30);return}
  const mx=Math.max(...s.map(p=>p[1]))||1,P=36;
  x.strokeStyle='rgba(255,255,255,0.12)';x.beginPath();x.moveTo(P,10);x.lineTo(P,H-20);x.lineTo(W-10,H-20);x.stroke();
  x.fillStyle='#8a9aaa';x.fillText(fmt(mx),2,14);x.fillText('0',24,H-22);x.fillText(s[0][0],P,H-5);x.fillText(s[s.length-1][0],W-80,H-5);
  x.strokeStyle='#fff';x.lineWidth=2;x.beginPath();
  s.forEach((p,k)=>{const px=P+(W-P-14)*k/(s.length-1),py=H-20-(H-34)*p[1]/mx;k?x.lineTo(px,py):x.moveTo(px,py)});x.stroke();
}
$('lvl').onchange=render;load();
</script></body></html>"""