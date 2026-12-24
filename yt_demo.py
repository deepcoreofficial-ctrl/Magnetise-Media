"""TEMPORARY - used only to record the Google OAuth verification demo video.

Shows the audience analytics (country / age / gender share) of a connected YouTube channel on a web page.
To remove it later: delete this file. Nothing else needs to change (social_oauth.py ignores a missing file).
"""
import html
import json


def register(app, bot_secret):
    from flask import request
    from social_oauth import verify_signed

    def _post(client, path, payload):
        r = client.post(path, data=json.dumps(payload),
                        headers={"X-Bot-Secret": bot_secret, "Content-Type": "application/json"})
        try:
            return r.get_json(silent=True) or {}
        except Exception:
            return {}

    def _bars(rows):
        if not rows:
            return "<div class='none'>No data yet</div>"
        top = max(v for _, v in rows) or 1
        out = []
        for name, v in rows:
            w = max(2, int(v * 100 / top))
            out.append(f"<div class='r'><span class='n'>{html.escape(str(name))}</span>"
                       f"<span class='b'><i style='width:{w}%'></i></span><span class='v'>{v:.1f}%</span></div>")
        return "".join(out)

    def _shell(body):
        return ("<!doctype html><html><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>Audience analytics - Magnetise Media</title><style>"
                "body{margin:0;background:#0b0b0f;color:#f3f3f5;font-family:Inter,system-ui,sans-serif}"
                ".w{max-width:880px;margin:0 auto;padding:40px 22px}"
                "h1{font-size:26px;margin:0 0 4px}.s{color:#9a9aa6;font-size:14px;margin-bottom:28px}"
                ".k{display:flex;gap:14px;margin-bottom:22px;flex-wrap:wrap}"
                ".c{background:#14141a;border:1px solid #26262f;border-radius:14px;padding:18px 20px}"
                ".k .c{flex:1;min-width:160px}.l{color:#9a9aa6;font-size:12px;text-transform:uppercase;letter-spacing:.08em}"
                ".x{font-size:24px;font-weight:700;margin-top:4px}"
                ".g{display:grid;grid-template-columns:1fr 1fr;gap:14px}@media(max-width:700px){.g{grid-template-columns:1fr}}"
                "h2{font-size:15px;margin:0 0 14px}"
                ".r{display:flex;align-items:center;gap:10px;margin:9px 0;font-size:14px}"
                ".n{width:84px;color:#d6d6de}.b{flex:1;height:8px;background:#22222b;border-radius:6px;overflow:hidden}"
                ".b i{display:block;height:100%;background:#e5383b;border-radius:6px}.v{width:56px;text-align:right;color:#d6d6de}"
                ".none{color:#9a9aa6;font-size:14px}.f{color:#6f6f7a;font-size:12px;margin-top:22px}"
                "</style></head><body><div class='w'>" + body + "</div></body></html>")

    @app.route("/yt-demo")
    def yt_demo_page():
        v = verify_signed(request.args.get("t", ""), bot_secret)
        if not v or v[1] != "YTDEMO":
            return _shell("<h1>Link expired</h1><div class='s'>Generate a new link from Discord.</div>"), 400
        did = v[0]
        acc_id = request.args.get("c", "")
        cl = app.test_client()
        accs = (_post(cl, "/api/bot/oauth/accounts", {"discord_id": did, "platform": "YT"}).get("accounts")) or []
        if acc_id:
            accs = [a for a in accs if str(a.get("account_id")) == acc_id] or accs
        if not accs:
            return _shell("<h1>No connected channel</h1><div class='s'>Connect a YouTube channel first.</div>"), 404
        a = accs[0]
        d = _post(cl, "/api/bot/oauth/yt-demographics", {"discord_id": did, "account_id": str(a.get("account_id")), "days": 90})
        if d.get("state") != "OK":
            return _shell("<h1>Audience data unavailable</h1><div class='s'>YouTube did not return analytics for "
                          "this channel yet. Try again later.</div>"), 200
        countries = [(c["country"], float(c["pct"])) for c in (d.get("countries") or [])[:8]]
        ages, genders = {}, {}
        for r in d.get("age_gender") or []:
            k = str(r.get("age") or "").replace("age", "")
            ages[k] = ages.get(k, 0.0) + float(r.get("pct") or 0)
            g = str(r.get("gender") or "").replace("_", " ").capitalize()
            genders[g] = genders.get(g, 0.0) + float(r.get("pct") or 0)
        name = html.escape(str(a.get("display_name") or a.get("username") or ""))
        handle = html.escape(str(a.get("username") or "").lstrip("@"))
        subs = int(a.get("followers") or 0)
        body = (f"<h1>{name}</h1><div class='s'>@{handle} - YouTube channel connected through Google OAuth</div>"
                f"<div class='k'><div class='c'><div class='l'>Subscribers</div><div class='x'>{subs:,}</div></div>"
                f"<div class='c'><div class='l'>Period</div><div class='x'>Last 90 days</div></div></div>"
                f"<div class='g'><div class='c'><h2>Top countries (share of views)</h2>{_bars(countries)}</div>"
                f"<div class='c'><h2>Age groups (share of viewers)</h2>{_bars(sorted(ages.items()))}</div></div>"
                f"<div class='c' style='margin-top:14px'><h2>Gender (share of viewers)</h2>{_bars(sorted(genders.items()))}</div>"
                f"<div class='f'>Read-only data from YouTube Analytics (yt-analytics.readonly). "
                f"Used to place the clipper in a payout tier and to detect artificial engagement.</div>")
        return _shell(body)
