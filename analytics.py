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

    level = "HIGH" if score >= 4 else "MEDIUM" if score >= 2 else "LOW" if score >= 1 else "CLEAN"
    return level, flags


def register(app, mysql, bot_secret):

    def bot_ok():
        return bool(bot_secret) and request.headers.get("X-Bot-Secret") == bot_secret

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
        mysql.connection.commit()
        cur.close()
        _READY = True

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
                if last and last["age"] is not None and last["age"] < 10 and \
                        (last["views"], last["likes"], last["comments"], last["shares"]) == (v, l, c, s):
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

    @app.route("/api/admin/analytics/clips")
    def analytics_clips():
        if not session.get("admin_logged_in"):
            return jsonify({"success": False}), 401
        # managers (non-super) are not shown everything
        if session.get("admin_role", "super") != "super" or session.get("acting_as_email"):
            return jsonify({"success": False, "message": "Super admin only"}), 403
        platform = (request.args.get("platform") or "X").upper()
        if platform not in ENABLED:
            return jsonify({"success": True, "enabled": sorted(ENABLED), "clips": [], "campaigns": []})
        campaign = (request.args.get("campaign") or "").strip()
        user = (request.args.get("user") or "").strip()
        try:
            ensure()
            cur = mysql.connection.cursor()
            cur.execute("SELECT DISTINCT campaign FROM clip_metrics WHERE platform=%s AND campaign<>'' ORDER BY campaign",
                        (platform,))
            campaigns = [r["campaign"] for r in cur.fetchall()]
            q = "SELECT * FROM clip_metrics WHERE platform=%s"
            args = [platform]
            if campaign:
                q += " AND campaign=%s"; args.append(campaign)
            if user:
                q += " AND CAST(discord_id AS CHAR)=%s"; args.append(user)
            q += " ORDER BY id ASC LIMIT 20000"
            cur.execute(q, tuple(args))
            rows = cur.fetchall()
            by = {}
            for r in rows:
                by.setdefault(r["url"], []).append(r)
            fol = {}
            cur.execute("SELECT discord_id, MAX(followers) f FROM oauth_accounts WHERE platform='X' GROUP BY discord_id")
            for r in cur.fetchall():
                fol[int(r["discord_id"])] = int(r["f"] or 0)
            cur.close()
            # clips the website already knows (before snapshots existed) -> show them too
            cur = mysql.connection.cursor()
            q2 = ("SELECT c.url, c.views, c.likes, c.comments, c.shares, c.campaign_id, c.clipper_name "
                  "FROM clips c WHERE LOWER(c.platform) IN ('x','twitter')")
            try:
                cur.execute(q2)
            except Exception:
                cur.execute("SELECT url, views, 0 likes, 0 comments, 0 shares, campaign_id, clipper_name "
                            "FROM clips WHERE LOWER(platform) IN ('x','twitter')")
            known = cur.fetchall()
            cur.close()
            import datetime as _dt
            for k in known:
                u = (k["url"] or "").strip()
                if not u or u in by or user:
                    continue
                if campaign and (k["campaign_id"] or "") != campaign:
                    continue
                by[u] = [{"url": u, "clip_id": None, "discord_id": None, "campaign": k["campaign_id"],
                          "views": k["views"] or 0, "likes": k["likes"] or 0, "comments": k["comments"] or 0,
                          "shares": k["shares"] or 0, "captured_at": _dt.datetime.now(), "_noshot": True}]
            per_camp = {}
            for url, lst in by.items():
                r = lst[-1]
                per_camp.setdefault(r["campaign"], []).append(
                    (int(r["views"]), int(r["likes"]), int(r["comments"]), int(r["shares"])))
            bases = {k: _baseline(v) for k, v in per_camp.items()}
            out = []
            for url, lst in by.items():
                series = [(r["captured_at"], r["views"], r["likes"], r["comments"], r["shares"]) for r in lst]
                did = lst[-1]["discord_id"]
                f = fol.get(int(did), 0) if did else 0
                last = lst[-1]
                level, flags = _flags(platform, series, f, bases.get(last["campaign"]))
                noshot = bool(last.get("_noshot")) if isinstance(last, dict) else False
                out.append({
                    "url": url, "clip_id": last["clip_id"], "discord_id": str(did or ""),
                    "campaign": last["campaign"], "followers": f,
                    "views": int(last["views"]), "likes": int(last["likes"]),
                    "comments": int(last["comments"]), "shares": int(last["shares"]),
                    "level": level, "flags": flags, "no_snapshots": noshot,
                    "first_seen": "-" if noshot else lst[0]["captured_at"].strftime("%Y-%m-%d %H:%M"),
                    "updated": "-" if noshot else last["captured_at"].strftime("%Y-%m-%d %H:%M"),
                    "series": [] if noshot else [[s_[0].strftime("%d %b %H:%M"), int(s_[1])] for s_ in series][-60:],
                })
            order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2, "CLEAN": 3, "NONE": 4}
            out.sort(key=lambda c: (order.get(c["level"], 9), -(c["clip_id"] or 0)))
            return jsonify({"success": True, "enabled": sorted(ENABLED), "campaigns": campaigns, "clips": out})
        except Exception as e:
            return jsonify({"success": False, "message": str(e)}), 500

    @app.route("/admin/analytics")
    def analytics_page():
        if not session.get("admin_logged_in"):
            return Response("", 302, {"Location": "/admin"})
        return Response(PAGE, mimetype="text/html")


PAGE = r"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Clip Analytics</title>
<style>
body{margin:0;font-family:'Inter',system-ui,Segoe UI,Arial,sans-serif;background:#0a0a0a;color:#e6e8ee}
header{padding:16px 22px;border-bottom:1px solid rgba(255,255,255,0.08);display:flex;gap:14px;align-items:center;flex-wrap:wrap}
h1{font-size:18px;margin:0 14px 0 0}
select,input,button{background:#161616;color:#e6e8ee;border:1px solid rgba(255,255,255,0.12);border-radius:8px;padding:8px 10px;font-size:13px}
button{cursor:pointer}
a{color:#fff}
main{padding:18px 22px}
.sum{display:flex;gap:12px;margin-bottom:16px;flex-wrap:wrap}
.card{background:#161616;border:1px solid rgba(255,255,255,0.08);border-radius:12px;padding:12px 16px;min-width:120px}
.card b{display:block;font-size:20px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:9px 8px;border-bottom:1px solid rgba(255,255,255,0.06);text-align:left;vertical-align:top}
th{color:#8a9aaa;font-weight:600}
.lv{padding:2px 9px;border-radius:99px;font-size:12px;font-weight:700}
.HIGH{background:#5b1d24;color:#ff8d98}.MEDIUM{background:#5a4510;color:#ffd166}
.LOW{background:#263349;color:#9cc2ff}.CLEAN{background:#12402b;color:#6fe3a5}
.flags{color:#8a9aaa;font-size:12px;margin-top:4px}
tr.row{cursor:pointer}tr.row:hover{background:#111}
.det{background:#0d0d0d}
canvas{width:100%;height:170px}
.muted{color:#8a9aaa}
</style></head><body>
<header id="hd"><h1>Clip Analytics</h1>
<select id="plat"></select>
<select id="camp"><option value="">All campaigns</option></select>
<input id="usr" placeholder="User (Discord ID)" style="width:170px">
<select id="lvl"><option value="">All flag levels</option><option>HIGH</option><option>MEDIUM</option><option>LOW</option><option>CLEAN</option></select>
<button onclick="load()">Apply</button>
<a href="/admin/dashboard" style="margin-left:auto">Back to dashboard</a></header>
<main>
<div class="sum" id="sum"></div>
<div class="muted" style="margin-bottom:10px">Flags are hints to check by hand, not proof. Graph starts from when tracking began. Audience demographics: not available for X (the platform does not provide them).</div>
<table><thead><tr><th>#</th><th>Clip</th><th>Campaign</th><th>User</th><th>Views</th><th>Likes</th><th>Replies</th><th>Reposts</th><th>Botting</th></tr></thead><tbody id="tb"></tbody></table>
</main>
<script>
let DATA=[];
const $=id=>document.getElementById(id);
const fmt=n=>Number(n).toLocaleString();
function esc(s){return String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
async function load(){
  const q=new URLSearchParams({platform:$('plat').value||'X',campaign:$('camp').value,user:$('usr').value.trim()});
  const r=await fetch('/api/admin/analytics/clips?'+q);const d=await r.json();
  if(!d.success){$('tb').innerHTML='<tr><td colspan=9>'+esc(d.message||'Not allowed')+'</td></tr>';return}
  if(!$('plat').options.length){d.enabled.forEach(p=>$('plat').add(new Option(p,p)))}
  const cur=$('camp').value;$('camp').length=1;d.campaigns.forEach(c=>$('camp').add(new Option(c,c)));$('camp').value=cur;
  DATA=d.clips;render();
}
function render(){
  const lv=$('lvl').value;const L=DATA.filter(c=>!lv||c.level===lv);
  const cnt=k=>DATA.filter(c=>c.level===k).length;
  $('sum').innerHTML=[['Clips',DATA.length],['High',cnt('HIGH')],['Medium',cnt('MEDIUM')],['Low',cnt('LOW')],['Clean',cnt('CLEAN')]]
    .map(x=>'<div class="card"><span class="muted">'+x[0]+'</span><b>'+x[1]+'</b></div>').join('');
  $('tb').innerHTML=L.map((c,i)=>'<tr class="row" onclick="tog('+i+')"><td>'+(c.clip_id||i+1)+'</td><td><a href="'+esc(c.url)+'" target="_blank" onclick="event.stopPropagation()">open</a></td><td>'+esc(c.campaign||'')+'</td><td>'+esc(c.discord_id)+'</td><td>'+fmt(c.views)+'</td><td>'+fmt(c.likes)+'</td><td>'+fmt(c.comments)+'</td><td>'+fmt(c.shares)+'</td><td><span class="lv '+c.level+'">'+c.level+'</span>'+(c.flags.length?'<div class="flags">'+c.flags.map(esc).join('<br>')+'</div>':'')+'</td></tr><tr class="det" id="d'+i+'" style="display:none"><td colspan="9"><div class="muted">Views over time (first tracked '+esc(c.first_seen)+', followers '+fmt(c.followers)+', snapshots '+c.series.length+')</div><canvas id="g'+i+'" width="900" height="170"></canvas></td></tr>').join('');
  window._L=L;
}
function tog(i){const r=$('d'+i);r.style.display=r.style.display==='none'?'table-row':'none';if(r.style.display!=='none')draw(i)}
function draw(i){
  const s=window._L[i].series,c=$('g'+i),x=c.getContext('2d'),W=c.width,H=c.height;x.clearRect(0,0,W,H);
  if(s.length<2){x.fillStyle='#8a9aaa';x.fillText('Not enough snapshots yet - graph fills as refreshes happen',10,30);return}
  const mx=Math.max(...s.map(p=>p[1]))||1,P=30;
  x.strokeStyle='rgba(255,255,255,0.12)';x.beginPath();x.moveTo(P,10);x.lineTo(P,H-20);x.lineTo(W-10,H-20);x.stroke();
  x.fillStyle='#8a9aaa';x.font='11px sans-serif';x.fillText(fmt(mx),2,14);x.fillText('0',14,H-22);
  x.fillText(s[0][0],P,H-5);x.fillText(s[s.length-1][0],W-90,H-5);
  x.strokeStyle='#fff';x.lineWidth=2;x.beginPath();
  s.forEach((p,k)=>{const px=P+(W-P-14)*k/(s.length-1),py=H-20-(H-34)*p[1]/mx;k?x.lineTo(px,py):x.moveTo(px,py)});x.stroke();
}
if(location.search.includes('embed=1')){$('hd').querySelector('a').remove();$('hd').querySelector('h1').remove()}
$('lvl').onchange=render;load();
</script></body></html>"""