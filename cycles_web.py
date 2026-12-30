"""Campaign cycles (website side).

Registered from app.py:  cycles_web.register(app, mysql, BOT_SECRET)

Model (kept simple on purpose):
  campaigns.budget_total / target_views = TOTAL across all cycles (so the client's percent is on the total target)
  campaigns.cpm_rate, fee_*, amount_paid, amount_received, cycle_no = the CURRENT cycle
  campaign_cycles = one row per FINISHED cycle (frozen snapshot)
  clips.cycle / top_clips.cycle = the cycle a clip belongs to

Bot -> website:  POST /api/bot/cycle-new
"""
from flask import request, jsonify

_mysql = None
_secret = ""
_READY = False


def _f(v):
    try:
        return float(v) if v is not None else None
    except Exception:
        return None


def ensure():
    global _READY
    if _READY or _mysql is None:
        return
    cur = _mysql.connection.cursor()
    ok = True
    ddl = [
        "ALTER TABLE campaigns ADD COLUMN cycle_no INT NOT NULL DEFAULT 1",
        "ALTER TABLE campaigns ADD COLUMN cycle_started_at DATETIME NULL",
        "ALTER TABLE clips ADD COLUMN cycle INT NOT NULL DEFAULT 1",
        "ALTER TABLE top_clips ADD COLUMN cycle INT NOT NULL DEFAULT 1",
    ]
    for q in ddl:
        try:
            cur.execute(q)
        except Exception as e:
            if '1060' not in str(e):
                ok = False
    try:
        cur.execute("""CREATE TABLE IF NOT EXISTS campaign_cycles (
            id INT AUTO_INCREMENT PRIMARY KEY,
            campaign_id VARCHAR(40) NOT NULL,
            cycle_no INT NOT NULL,
            budget_total DECIMAL(12,2) NULL,
            cpm_rate DECIMAL(8,4) NULL,
            target_views BIGINT NULL,
            fee_mode VARCHAR(8) NULL,
            fee_percent DECIMAL(5,2) NULL,
            fee_text VARCHAR(300) NULL,
            amount_paid DECIMAL(12,2) NULL,
            amount_received DECIMAL(12,2) NULL,
            views BIGINT NULL,
            clips INT NULL,
            started_at DATETIME NULL,
            ended_at DATETIME NULL,
            UNIQUE KEY uq_cycle (campaign_id, cycle_no)
        )""")
    except Exception as e:
        print("campaign_cycles create failed:", e)
        ok = False
    try:
        _mysql.connection.commit()
    except Exception:
        pass
    cur.close()
    if ok:
        _READY = True


def _fee_split(mode, pct, budget):
    mode = (mode or 'NO').upper()
    if mode == 'YES' and pct is not None:
        fee = round(budget * pct / 100.0, 2)
        return fee, round(budget - fee, 2)
    return 0.0, round(budget, 2)


def _frozen(cur, cid):
    cur.execute("SELECT * FROM campaign_cycles WHERE campaign_id=%s ORDER BY cycle_no", (cid,))
    return cur.fetchall() or []


def _approved_views(cur, cid, cycle):
    cur.execute("SELECT COALESCE(SUM(views),0) AS v, COUNT(*) AS n FROM top_clips "
                "WHERE campaign_id=%s AND status='approved' AND cycle=%s", (cid, cycle))
    r = cur.fetchone() or {}
    return int(r.get('v') or 0), int(r.get('n') or 0)


def current_values(cur, cid):
    """The CURRENT cycle's own numbers: {cycle, budget_total, target_views, cpm, fee_mode, fee_percent} or None."""
    ensure()
    cur.execute("SELECT budget_total, target_views, cpm_rate, fee_mode, fee_percent, cycle_no FROM campaigns "
                "WHERE campaign_id=%s", (cid,))
    c = cur.fetchone()
    if not c:
        return None
    fr = _frozen(cur, cid)
    budget = float(c.get('budget_total') or 0) - sum(float(r.get('budget_total') or 0) for r in fr)
    target = int(c.get('target_views') or 0) - sum(int(r.get('target_views') or 0) for r in fr)
    return {'cycle': int(c.get('cycle_no') or 1), 'budget_total': round(max(budget, 0), 2),
            'target_views': max(target, 0), 'cpm': float(c.get('cpm_rate') or 0),
            'fee_mode': (c.get('fee_mode') or 'NO').upper(), 'fee_percent': _f(c.get('fee_percent'))}


def overview(cur, cid):
    """List of cycles (oldest first, current last) for the client dashboard / report; [] for a one-cycle campaign."""
    ensure()
    fr = _frozen(cur, cid)
    cur.execute("SELECT budget_total, target_views, cpm_rate, fee_mode, fee_percent, fee_text, amount_paid, "
                "amount_received, cycle_no, cycle_started_at, start_date FROM campaigns WHERE campaign_id=%s", (cid,))
    c = cur.fetchone()
    if not c or (not fr and int(c.get('cycle_no') or 1) <= 1):
        return []
    out = []
    for r in fr:
        budget = float(r.get('budget_total') or 0)
        pct = _f(r.get('fee_percent'))
        fee, work = _fee_split(r.get('fee_mode'), pct, budget)
        views = int(r.get('views') or 0)
        cpm = float(r.get('cpm_rate') or 0)
        target = int(r.get('target_views') or 0)
        out.append({'cycle': int(r['cycle_no']), 'status': 'DONE', 'budget_total': budget, 'working_budget': work,
                    'fee_mode': (r.get('fee_mode') or 'NO').upper(), 'fee_percent': pct, 'fee_amount': fee,
                    'amount_paid': _f(r.get('amount_paid')), 'amount_received': _f(r.get('amount_received')),
                    'cpm': cpm, 'target_views': target, 'views': views,
                    'spent': round(views / 1000.0 * cpm, 2), 'clips': int(r.get('clips') or 0),
                    'pct': min(round(views * 100.0 / target), 100) if target else 0,
                    'started_at': str(r['started_at'])[:10] if r.get('started_at') else None,
                    'ended_at': str(r['ended_at'])[:10] if r.get('ended_at') else None})
    cn = int(c.get('cycle_no') or 1)
    cv = current_values(cur, cid)
    views, clips = _approved_views(cur, cid, cn)
    pct = cv['fee_percent']
    fee, work = _fee_split(cv['fee_mode'], pct, cv['budget_total'])
    out.append({'cycle': cn, 'status': 'ACTIVE', 'budget_total': cv['budget_total'], 'working_budget': work,
                'fee_mode': cv['fee_mode'], 'fee_percent': pct, 'fee_amount': fee,
                'amount_paid': _f(c.get('amount_paid')), 'amount_received': _f(c.get('amount_received')),
                'cpm': cv['cpm'], 'target_views': cv['target_views'], 'views': views,
                'spent': round(views / 1000.0 * cv['cpm'], 2), 'clips': clips,
                'pct': min(round(views * 100.0 / cv['target_views']), 100) if cv['target_views'] else 0,
                'started_at': str(c['cycle_started_at'])[:10] if c.get('cycle_started_at') else None,
                'ended_at': None})
    return out


def fee_totals(cur, cid):
    """Fee numbers summed over all cycles, or None for a one-cycle campaign."""
    cyc = overview(cur, cid)
    if not cyc:
        return None
    fee = sum(c['fee_amount'] for c in cyc)
    budget = sum(c['budget_total'] for c in cyc)
    paid = [c['amount_paid'] for c in cyc if c['amount_paid'] is not None]
    recv = [c['amount_received'] for c in cyc if c['amount_received'] is not None]
    return {'budget': round(budget, 2), 'fee_amount': round(fee, 2), 'guarantee_amount': round(budget - fee, 2),
            'percent': round(fee * 100.0 / budget, 2) if budget else None,
            'amount_paid': round(sum(paid), 2) if paid else None,
            'amount_received': round(sum(recv), 2) if recv else None,
            'spent': round(sum(c['spent'] for c in cyc), 2)}


def cycle_for_new_clip(cur, cid, requested=None):
    ensure()
    if requested:
        try:
            return max(int(requested), 1)
        except Exception:
            pass
    cur.execute("SELECT cycle_no FROM campaigns WHERE campaign_id=%s", (cid,))
    r = cur.fetchone() or {}
    return int(r.get('cycle_no') or 1)


def apply_edit(cur, cid, cycle_no, v):
    """Edit one cycle (frozen or current). The campaign's TOTAL budget / target follow automatically
    (total += new cycle value - old cycle value). v keys: budget_total, target_views, cpm_rate, fee_mode,
    fee_percent, amount_paid, amount_received (only the keys present are changed)."""
    ensure()
    cur.execute("SELECT budget_total, target_views, cycle_no FROM campaigns WHERE campaign_id=%s", (cid,))
    c = cur.fetchone()
    if not c:
        raise ValueError('campaign not found')
    cn = int(c.get('cycle_no') or 1)
    cycle_no = int(cycle_no)
    if cycle_no > cn or cycle_no < 1:
        raise ValueError(f'cycle {cycle_no} does not exist')
    if 'fee_mode' in v:
        mode = (v.get('fee_mode') or 'NO').upper()
        mode = mode if mode in ('YES', 'NO', 'TRIAL') else 'NO'
        pct = _f(v.get('fee_percent')) if mode == 'YES' else None
        if mode == 'YES' and (pct is None or pct < 0 or pct > 100):
            raise ValueError('fee percent must be 0-100')
        v = dict(v, fee_mode=mode, fee_percent=pct)
    if cycle_no == cn:
        cv = current_values(cur, cid)
        old_budget, old_target = cv['budget_total'], cv['target_views']
        sets, vals = [], []
        for k in ('cpm_rate', 'fee_mode', 'fee_percent', 'amount_paid', 'amount_received'):
            if k in v:
                sets.append(f"{k}=%s")
                vals.append(v[k])
        if 'fee_mode' in v:
            sets.append("fee_text=NULL")
    else:
        cur.execute("SELECT * FROM campaign_cycles WHERE campaign_id=%s AND cycle_no=%s", (cid, cycle_no))
        r = cur.fetchone()
        if not r:
            raise ValueError(f'cycle {cycle_no} has no saved record')
        old_budget, old_target = float(r.get('budget_total') or 0), int(r.get('target_views') or 0)
        sets, vals = [], []
        for k in ('cpm_rate', 'fee_mode', 'fee_percent', 'amount_paid', 'amount_received'):
            if k in v:
                sets.append(f"{k}=%s")
                vals.append(v[k])
        if 'budget_total' in v:
            sets.append("budget_total=%s")
            vals.append(v['budget_total'])
        if 'target_views' in v:
            sets.append("target_views=%s")
            vals.append(int(v['target_views']))
        if sets:
            cur.execute("UPDATE campaign_cycles SET " + ", ".join(sets) + " WHERE campaign_id=%s AND cycle_no=%s",
                        tuple(vals) + (cid, cycle_no))
        sets, vals = [], []
    d_budget = (float(v['budget_total']) - old_budget) if 'budget_total' in v else 0.0
    d_target = (int(v['target_views']) - old_target) if 'target_views' in v else 0
    if d_budget:
        sets.append("budget_total=COALESCE(budget_total,0)+%s")
        vals.append(round(d_budget, 2))
    if d_target:
        sets.append("target_views=COALESCE(target_views,0)+%s")
        vals.append(d_target)
    if sets:
        cur.execute("UPDATE campaigns SET " + ", ".join(sets) + " WHERE campaign_id=%s", tuple(vals) + (cid,))
    cur.execute("SELECT budget_total, target_views FROM campaigns WHERE campaign_id=%s", (cid,))
    t = cur.fetchone() or {}
    return float(t.get('budget_total') or 0), int(t.get('target_views') or 0)


def _clean_edit(d):
    out = {}
    for k in ('budget_total', 'cpm_rate', 'amount_paid', 'amount_received', 'fee_percent'):
        if d.get(k) not in (None, ''):
            out[k] = _f(d.get(k))
    if d.get('target_views') not in (None, ''):
        out['target_views'] = int(float(d['target_views']))
    if d.get('fee_mode') not in (None, ''):
        out['fee_mode'] = d['fee_mode']
    return out


def register(app, mysql, bot_secret, admin_ok=None):
    global _mysql, _secret
    _mysql, _secret = mysql, bot_secret

    @app.route('/api/bot/cycle-get', methods=['POST'])
    def bot_cycle_get():
        """Numbers of one cycle, so /edit-cycle can pre-fill its form."""
        if request.headers.get('X-Bot-Secret', '') != _secret or not _secret:
            return jsonify({'success': False, 'message': 'Unauthorized'}), 401
        d = request.get_json(silent=True) or {}
        slug = (d.get('campaign_slug') or '').strip()
        want = int(d.get('cycle') or 0)
        cur = mysql.connection.cursor()
        try:
            cur.execute("SELECT website_campaign_id FROM discord_campaigns WHERE slug=%s AND sync_status='approved'", (slug,))
            m = cur.fetchone()
            if not m or not m.get('website_campaign_id'):
                cur.close()
                return jsonify({'success': False, 'error': 'campaign is not linked to a website campaign'}), 404
            cid = m['website_campaign_id']
            ov = overview(cur, cid)
            if ov:
                row = next((c for c in ov if c['cycle'] == want), ov[-1])
                out = {k: row.get(k) for k in ('cycle', 'budget_total', 'target_views', 'cpm', 'fee_mode',
                                               'fee_percent', 'amount_paid', 'amount_received')}
            else:
                cur.execute("SELECT budget_total, target_views, cpm_rate, fee_mode, fee_percent, amount_paid, "
                            "amount_received FROM campaigns WHERE campaign_id=%s", (cid,))
                c = cur.fetchone() or {}
                out = {'cycle': 1, 'budget_total': c.get('budget_total'), 'target_views': c.get('target_views'),
                       'cpm': c.get('cpm_rate'), 'fee_mode': c.get('fee_mode'), 'fee_percent': c.get('fee_percent'),
                       'amount_paid': c.get('amount_paid'), 'amount_received': c.get('amount_received')}
            cur.close()
            for k, v in list(out.items()):
                if hasattr(v, '__float__') and not isinstance(v, (int, float)):
                    out[k] = float(v)
            return jsonify({'success': True, 'cycle': out})
        except Exception as e:
            try:
                cur.close()
            except Exception:
                pass
            return jsonify({'success': False, 'error': str(e)[:200]}), 400

    @app.route('/api/bot/cycle-edit', methods=['POST'])
    def bot_cycle_edit():
        if request.headers.get('X-Bot-Secret', '') != _secret or not _secret:
            return jsonify({'success': False, 'message': 'Unauthorized'}), 401
        d = request.get_json(silent=True) or {}
        slug = (d.get('campaign_slug') or '').strip()
        cur = mysql.connection.cursor()
        try:
            cur.execute("SELECT website_campaign_id FROM discord_campaigns WHERE slug=%s AND sync_status='approved'", (slug,))
            m = cur.fetchone()
            if not m or not m.get('website_campaign_id'):
                cur.close()
                return jsonify({'success': False, 'error': 'campaign is not linked to a website campaign'}), 404
            tb, tt = apply_edit(cur, m['website_campaign_id'], int(d.get('cycle') or 1), _clean_edit(d))
            mysql.connection.commit()
            cur.close()
            return jsonify({'success': True, 'total_budget': tb, 'total_target': tt})
        except Exception as e:
            try:
                mysql.connection.rollback()
                cur.close()
            except Exception:
                pass
            return jsonify({'success': False, 'error': str(e)[:200]}), 400

    @app.route('/api/admin/cycles-update', methods=['POST'])
    def admin_cycles_update():
        d = request.get_json(silent=True) or {}
        cid = (d.get('campaign_id') or '').strip()
        cur = mysql.connection.cursor()
        if not cid or not admin_ok or not admin_ok(cur, cid):
            cur.close()
            return jsonify({'success': False, 'message': 'Not allowed'}), 403
        try:
            tb = tt = None
            for item in d.get('cycles') or []:
                tb, tt = apply_edit(cur, cid, int(item.get('cycle')), _clean_edit(item))
            # "Total" fields: whatever differs from the sum of the cycles is added to / removed from the CURRENT cycle
            cur.execute("SELECT cycle_no, budget_total, target_views FROM campaigns WHERE campaign_id=%s", (cid,))
            row = cur.fetchone() or {}
            cn = int(row.get('cycle_no') or 1)
            want_b, want_t = _f(d.get('total_budget')), d.get('total_target')
            cvv = current_values(cur, cid)
            edit = {}
            if want_b is not None and abs(want_b - float(row.get('budget_total') or 0)) > 0.004:
                edit['budget_total'] = cvv['budget_total'] + (want_b - float(row.get('budget_total') or 0))
            if want_t not in (None, '') and int(float(want_t)) != int(row.get('target_views') or 0):
                edit['target_views'] = cvv['target_views'] + (int(float(want_t)) - int(row.get('target_views') or 0))
            if edit:
                if edit.get('budget_total', 0) < 0 or edit.get('target_views', 0) < 0:
                    raise ValueError('that total would make the current cycle negative')
                apply_edit(cur, cid, cn, edit)
            mysql.connection.commit()
            cur.close()
            return jsonify({'success': True})
        except Exception as e:
            try:
                mysql.connection.rollback()
                cur.close()
            except Exception:
                pass
            return jsonify({'success': False, 'message': str(e)[:200]}), 400

    @app.route('/api/bot/cycle-new', methods=['POST'])
    def bot_cycle_new():
        if request.headers.get('X-Bot-Secret', '') != _secret or not _secret:
            return jsonify({'success': False, 'message': 'Unauthorized'}), 401
        d = request.get_json(silent=True) or {}
        slug = (d.get('campaign_slug') or '').strip()
        try:
            new = int(d.get('cycle'))
            cpm = float(d.get('cpm'))
            budget = float(d.get('budget'))
            target = int(d.get('target_views') or 0)
        except Exception:
            return jsonify({'success': False, 'error': 'cycle, cpm, budget and target_views must be numbers'}), 400
        if new < 2 or cpm <= 0 or budget <= 0:
            return jsonify({'success': False, 'error': 'invalid cycle values'}), 400
        if not target:
            target = int(round(budget / cpm * 1000))
        mode = (d.get('fee_mode') or 'NO').upper()
        mode = mode if mode in ('YES', 'NO', 'TRIAL') else 'NO'
        pct = _f(d.get('fee_percent')) if mode == 'YES' else None
        if mode == 'YES' and (pct is None or pct < 0 or pct > 100):
            return jsonify({'success': False, 'error': 'fee percent must be 0-100'}), 400
        paid, recv = _f(d.get('amount_paid')), _f(d.get('amount_received'))
        ensure()
        cur = mysql.connection.cursor()
        try:
            cur.execute("SELECT website_campaign_id FROM discord_campaigns WHERE slug=%s AND sync_status='approved'", (slug,))
            m = cur.fetchone()
            if not m or not m.get('website_campaign_id'):
                cur.close()
                return jsonify({'success': True, 'linked': False})
            cid = m['website_campaign_id']
            cur.execute("SELECT budget_total, target_views, cpm_rate, fee_mode, fee_percent, fee_text, amount_paid, "
                        "amount_received, cycle_no, cycle_started_at, start_date FROM campaigns WHERE campaign_id=%s", (cid,))
            c = cur.fetchone()
            if not c:
                cur.close()
                return jsonify({'success': True, 'linked': False})
            old = int(c.get('cycle_no') or 1)
            if old == new:       # the bot retried after a timeout
                cur.close()
                return jsonify({'success': True, 'linked': True, 'moved_pending': 0, 'note': 'already on this cycle'})
            if old != new - 1:
                cur.close()
                return jsonify({'success': False, 'error': f'website is on cycle {old}, bot asked for {new}'}), 409
            # 1. freeze the old cycle
            fr = _frozen(cur, cid)
            old_budget = float(c.get('budget_total') or 0) - sum(float(r.get('budget_total') or 0) for r in fr)
            old_target = int(c.get('target_views') or 0) - sum(int(r.get('target_views') or 0) for r in fr)
            views, clips = _approved_views(cur, cid, old)
            started = c.get('cycle_started_at') or c.get('start_date')
            cur.execute("""INSERT INTO campaign_cycles
                (campaign_id, cycle_no, budget_total, cpm_rate, target_views, fee_mode, fee_percent, fee_text,
                 amount_paid, amount_received, views, clips, started_at, ended_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW())
                ON DUPLICATE KEY UPDATE budget_total=VALUES(budget_total), views=VALUES(views), clips=VALUES(clips),
                                        ended_at=VALUES(ended_at)""",
                        (cid, old, round(max(old_budget, 0), 2), c.get('cpm_rate'), max(old_target, 0),
                         (c.get('fee_mode') or 'NO'), c.get('fee_percent'), c.get('fee_text'),
                         c.get('amount_paid'), c.get('amount_received'), views, clips, started))
            # 2. pending clips follow the bot into the new cycle
            moved = 0
            cur.execute("UPDATE top_clips SET cycle=%s WHERE campaign_id=%s AND status='pending' AND cycle=%s",
                        (new, cid, old))
            moved = cur.rowcount
            cur.execute("UPDATE clips SET cycle=%s WHERE campaign_id=%s AND status='pending' AND cycle=%s",
                        (new, cid, old))
            # 3. campaign = totals + the new cycle's own settings
            cur.execute("""UPDATE campaigns SET budget_total=COALESCE(budget_total,0)+%s,
                              target_views=COALESCE(target_views,0)+%s, cpm_rate=%s,
                              fee_mode=%s, fee_percent=%s, fee_text=NULL, amount_paid=%s, amount_received=%s,
                              cycle_no=%s, cycle_started_at=NOW(), status='ACTIVE'
                           WHERE campaign_id=%s""",
                        (budget, target, cpm, mode, pct, paid, recv, new, cid))
            mysql.connection.commit()
            cur.close()
            return jsonify({'success': True, 'linked': True, 'moved_pending': moved, 'campaign_id': cid})
        except Exception as e:
            try:
                mysql.connection.rollback()
            except Exception:
                pass
            try:
                cur.close()
            except Exception:
                pass
            return jsonify({'success': False, 'error': str(e)[:200]}), 500
