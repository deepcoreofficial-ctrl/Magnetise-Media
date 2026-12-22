"""HTML for the analytics pages (list + full clip page). Kept apart from analytics.py."""

BASE_CSS = r"""
:root{--bg:#07080a;--card:#101114;--line:rgba(255,255,255,.07);--mut:#7f8896;--red:#ff3b4e;--amb:#ffb020;--grn:#27d17f;--blu:#5aa9ff}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(1200px 500px at 50% -200px,rgba(255,59,78,.08),transparent),var(--bg);color:#e8eaee;font-family:'Inter',system-ui,Segoe UI,Arial,sans-serif;font-size:14px}
a{color:#fff}
button,select,input,textarea{background:#14161a;color:#e8eaee;border:1px solid var(--line);border-radius:8px;padding:9px 12px;font:inherit;font-size:13px}
button{cursor:pointer;transition:.15s}button:hover{border-color:rgba(255,255,255,.3)}
.mono{font-family:ui-monospace,Menlo,Consolas,monospace;letter-spacing:.04em}
.lab{font-size:11px;text-transform:uppercase;letter-spacing:.12em;color:var(--mut)}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px}
.badge{display:inline-block;padding:3px 10px;border-radius:99px;font-size:11px;font-weight:700;letter-spacing:.06em;text-transform:uppercase}
.b-approved{background:rgba(39,209,127,.14);color:var(--grn)}.b-pending{background:rgba(255,176,32,.14);color:var(--amb)}.b-rejected{background:rgba(255,59,78,.16);color:var(--red)}
.L-CLEAN{--c:var(--grn)}.L-LOW{--c:var(--blu)}.L-MEDIUM{--c:var(--amb)}.L-HIGH{--c:var(--red)}
.rate{display:inline-block;min-width:46px;text-align:center;padding:4px 10px;border-radius:8px;font-weight:800;color:var(--c);background:color-mix(in srgb,var(--c) 14%,transparent);border:1px solid color-mix(in srgb,var(--c) 40%,transparent)}
"""

PAGE = r"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Clip Analytics</title><style>""" + BASE_CSS + r"""
header{padding:14px 20px;display:flex;gap:10px;flex-wrap:wrap;align-items:center;border-bottom:1px solid var(--line)}
main{padding:18px 20px}
.sum{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;margin-bottom:16px}
.sum .card{padding:12px 14px}.sum b{display:block;font-size:24px;margin-top:2px}
table{width:100%;border-collapse:collapse}
th{font-size:11px;text-transform:uppercase;letter-spacing:.1em;color:var(--mut);text-align:left;padding:10px 10px;border-bottom:1px solid var(--line)}
td{padding:12px 10px;border-bottom:1px solid var(--line);vertical-align:middle}
tr.r td:first-child{border-left:3px solid var(--c)}
tr.r:hover{background:rgba(255,255,255,.025)}
.vm{border-color:rgba(255,255,255,.25);font-weight:600}
.muted{color:var(--mut)}
</style></head><body>
<header>
<select id="plat"></select>
<select id="camp"><option value="">All campaigns</option></select>
<input id="usr" placeholder="Discord ID" style="width:150px">
<select id="st"><option value="">Any status</option><option value="approved">Approved</option><option value="pending">Pending</option><option value="rejected">Rejected</option></select>
<select id="lvl"><option value="">All ratings</option><option value="HIGH">Suspicious</option><option value="MEDIUM">Check</option><option value="LOW">Slight</option><option value="CLEAN">Genuine</option></select>
<button onclick="load()">Apply</button>
<span class="muted" style="margin-left:auto;font-size:12px">Rating is a hint to review by hand, not proof.</span>
</header>
<main>
<div class="sum" id="sum"></div>
<div class="card" style="padding:0;overflow:auto"><table><thead><tr><th>#</th><th>Clip</th><th>Campaign</th><th>User</th><th>Views</th><th>Likes/Views</th><th>Status</th><th>Rating</th><th></th></tr></thead><tbody id="tb"></tbody></table></div>
</main>
<script>
let DATA=[];const $=id=>document.getElementById(id);
const fmt=n=>Number(n||0).toLocaleString();
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const embed=location.search.includes('embed=1');
async function load(){
  const q=new URLSearchParams({platform:$('plat').value||'X',campaign:$('camp').value,user:$('usr').value.trim()});
  const d=await(await fetch('/api/admin/analytics/clips?'+q)).json();
  if(!d.success){$('tb').innerHTML='<tr><td colspan=9>'+esc(d.message||'Not allowed')+'</td></tr>';return}
  if(!$('plat').options.length)d.enabled.forEach(p=>$('plat').add(new Option(p,p)));
  const cur=$('camp').value;$('camp').length=1;d.campaigns.forEach(c=>$('camp').add(new Option(c.name,c.key)));$('camp').value=cur;
  DATA=d.clips;render();
}
function render(){
  const lv=$('lvl').value,st=$('st').value;
  const L=DATA.filter(c=>(!lv||c.level===lv)&&(!st||c.status===st));window._L=L;
  const n=k=>DATA.filter(c=>c.level===k).length;
  $('sum').innerHTML=[['Clips tracked',DATA.length,''],['Suspicious',n('HIGH'),'var(--red)'],['Check',n('MEDIUM'),'var(--amb)'],['Slight',n('LOW'),'var(--blu)'],['Genuine',n('CLEAN'),'var(--grn)']]
   .map(x=>'<div class="card"><span class="lab">'+x[0]+'</span><b style="color:'+x[2]+'">'+x[1]+'</b></div>').join('');
  $('tb').innerHTML=L.map((c,i)=>'<tr class="r L-'+c.level+'"><td class="mono muted">'+String(i+1).padStart(2,'0')+'</td>'
   +'<td><a href="'+esc(c.url)+'" target="_blank">open</a></td><td>'+esc(c.campaign_name)+'</td><td>'+esc(c.who||c.discord_id)+'</td>'
   +'<td>'+fmt(c.views)+'</td><td>'+(c.views?(c.er*100).toFixed(2)+'%':'-')+'</td>'
   +'<td><span class="badge b-'+c.status+'">'+c.status+'</span></td><td><span class="rate">'+c.rating+'</span></td>'
   +'<td><button class="vm" onclick="more('+i+')">View more</button></td></tr>').join('')||'<tr><td colspan=9 class="muted" style="padding:30px;text-align:center">No clips</td></tr>';
}
function more(i){const c=window._L[i];
  location.href='/admin/analytics/clip?'+new URLSearchParams({url:c.url,platform:$('plat').value||'X',campaign:c.campaign||'',discord_id:c.discord_id||'',embed:embed?1:0});}
$('lvl').onchange=render;$('st').onchange=render;load();
</script></body></html>"""

PAGE2 = r"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Clip report</title><style>""" + BASE_CSS + r"""
.wrap{max-width:1250px;margin:0 auto;padding:18px 20px 60px}
.top{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:14px}
.hero{display:grid;grid-template-columns:300px 1fr;gap:14px;margin-bottom:14px}
@media(max-width:900px){.hero{grid-template-columns:1fr}}
.gauge{text-align:center;border-color:color-mix(in srgb,var(--c) 35%,transparent);box-shadow:0 0 40px color-mix(in srgb,var(--c) 12%,transparent) inset}
.gauge .lvl{font-size:20px;font-weight:800;letter-spacing:.14em;color:var(--c)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px}
.kpis .card{padding:12px 14px}.kpis b{display:block;font-size:22px;margin-top:3px}
.two{display:grid;grid-template-columns:1.5fr 1fr;gap:14px;margin-bottom:14px}
@media(max-width:900px){.two{grid-template-columns:1fr}}
h3{margin:0 0 12px;font-size:12px;text-transform:uppercase;letter-spacing:.14em;color:var(--mut)}
canvas{width:100%;height:230px;display:block}
.row{display:flex;justify-content:space-between;gap:10px;padding:8px 0;border-bottom:1px solid var(--line);font-size:13px}
.row:last-child{border:0}.row span:first-child{color:var(--mut)}
.bar{height:8px;border-radius:99px;background:rgba(255,255,255,.07);position:relative;margin:5px 0 12px}
.bar i{position:absolute;left:0;top:0;bottom:0;border-radius:99px}
.bar u{position:absolute;top:-4px;bottom:-4px;width:2px;background:#fff;opacity:.7}
.sig{display:flex;gap:10px;padding:10px 12px;margin-bottom:8px;border-radius:10px;background:rgba(255,59,78,.07);border:1px solid rgba(255,59,78,.25);font-size:13px}
.sig:before{content:"!";font-weight:900;color:var(--red);width:18px;text-align:center}
.ok{padding:12px;border-radius:10px;background:rgba(39,209,127,.08);border:1px solid rgba(39,209,127,.25);color:var(--grn)}
.tl{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.tl div{border-left:2px solid var(--red);padding-left:10px}
.tl b{display:block;margin-top:3px;font-size:13px}
.act{display:flex;gap:8px;flex-wrap:wrap;margin-left:auto}
.go{border-color:rgba(39,209,127,.5);color:var(--grn)}.no{border-color:rgba(255,59,78,.5);color:var(--red)}.warn{border-color:rgba(255,176,32,.5);color:var(--amb)}
.thumb{width:150px;height:100px;object-fit:cover;border-radius:10px;border:1px solid var(--line)}
.ins{display:inline-block;margin:0 10px 10px 0;font-size:11px;color:var(--mut);vertical-align:top;max-width:150px}
.modal{position:fixed;inset:0;background:rgba(0,0,0,.7);display:none;align-items:center;justify-content:center;z-index:9}
.modal>div{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px;width:min(420px,92vw)}
.spin{opacity:.5;pointer-events:none}
</style></head><body><div class="wrap" id="root"><div class="muted" style="padding:40px;text-align:center">Loading report...</div></div>
<div class="modal" id="rm"><div><h3>Reject clip</h3><textarea id="rr" rows="3" style="width:100%" placeholder="Reason (shown to the clipper)"></textarea>
<div style="margin-top:12px;display:flex;gap:8px;justify-content:flex-end"><button onclick="$('rm').style.display='none'">Cancel</button><button class="no" onclick="decide('rejected')">Reject clip</button></div></div></div>
<script>
const $=id=>document.getElementById(id),P=new URLSearchParams(location.search);
const fmt=n=>(n===null||n===undefined)?'-':Number(n).toLocaleString();
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const LBL={CLEAN:'GENUINE',LOW:'SLIGHT RISK',MEDIUM:'CHECK',HIGH:'SUSPICIOUS'};
let C=null,INS=[];
async function load(refresh){
  const q=new URLSearchParams({url:P.get('url'),platform:P.get('platform')||'X',campaign:P.get('campaign')||'',discord_id:P.get('discord_id')||''});
  if(refresh)q.set('refresh','1');
  const d=await(await fetch('/api/admin/analytics/detail?'+q)).json();
  if(!d.success||!d.clip){$('root').innerHTML='<div class="card">'+esc(d.message||'Clip not found')+'</div>';return}
  C=d.clip;INS=d.insights;draw();
}
function bar(label,val,ref,max,fmtv){
  const w=Math.min(100,(val/max)*100),rp=ref?Math.min(100,(ref/max)*100):null;
  return '<div class="row" style="border:0;padding-bottom:0"><span>'+label+'</span><span>'+fmtv(val)+(ref?' <span class="muted">/ usual '+fmtv(ref)+'</span>':'')+'</span></div><div class="bar"><i style="width:'+w+'%;background:var(--c)"></i>'+(rp!==null?'<u style="left:'+rp+'%"></u>':'')+'</div>';
}
function gauge(r){
  const a=Math.PI*(r/100),R=90,x=110-R*Math.cos(a),y=110-R*Math.sin(a);
  return '<svg viewBox="0 0 220 125" width="230"><path d="M20 110 A90 90 0 0 1 200 110" fill="none" stroke="rgba(255,255,255,.08)" stroke-width="14" stroke-linecap="round"/>'
   +'<path d="M20 110 A90 90 0 0 1 '+x.toFixed(1)+' '+y.toFixed(1)+'" fill="none" stroke="var(--c)" stroke-width="14" stroke-linecap="round"/>'
   +'<text x="110" y="100" text-anchor="middle" fill="#fff" font-size="40" font-weight="800">'+r+'</text><text x="110" y="120" text-anchor="middle" fill="#7f8896" font-size="10" letter-spacing="2">OVERALL / 100</text></svg>';
}
function draw(){
  const c=C,b=c.base,a=c.acct;
  const pc=(x,y)=>y?(x/y*100).toFixed(2)+'%':'-';
  const st='<span class="badge b-'+c.status+'">'+c.status+'</span>'+(c.status==='rejected'&&c.reject_reason?' <span class="muted">Reason: '+esc(c.reject_reason)+'</span>':'')+(c.reviewed_by?' <span class="muted">by '+esc(c.reviewed_by)+'</span>':'');
  const exp=c.expected_high?fmt(c.expected_low)+' - '+fmt(c.expected_high):'unknown';
  const over=c.expected_high&&c.views>c.expected_high?'<span style="color:var(--red)"> ('+(c.views/c.expected_high).toFixed(1)+'x above range)</span>':'';
  const sig=c.flags.length?c.flags.map(f=>'<div class="sig">'+esc(f)+'</div>').join(''):'<div class="ok">No warning signs found in the checks that ran.</div>';
  const imgs=INS.map(x=>'<span class="ins"><a href="/api/admin/analytics/insight/'+x.id+'" target="_blank"><img class="thumb" src="/api/admin/analytics/insight/'+x.id+'"></a><br>'+esc(x.kind)+(x.note?': '+esc(x.note):'')+' - <a href="#" onclick="delIns('+x.id+');return false">remove</a></span>').join('');
  $('root').className='wrap L-'+c.level;
  $('root').innerHTML=
   '<div class="top"><button onclick="back()">Back to list</button><span class="lab">Clip report</span><a href="'+esc(c.url)+'" target="_blank" class="mono" style="font-size:12px">'+esc(c.url.slice(0,70))+'</a>'
   +'<div class="act"><button class="warn" onclick="recheck(this)">Check rating</button><button class="go" onclick="decide(\'approved\')">Approve</button><button class="no" onclick="$(\'rm\').style.display=\'flex\'">Reject</button><button class="no" onclick="shame()">Hall of Shame</button></div></div>'
   +'<div class="card" style="margin-bottom:14px;display:flex;gap:18px;flex-wrap:wrap;align-items:center"><div><span class="lab">Campaign</span><div style="font-size:16px;font-weight:700">'+esc(c.campaign_name)+'</div></div>'
   +'<div><span class="lab">Clipper</span><div style="font-size:16px;font-weight:700">'+esc(c.who||c.discord_id||'-')+'</div></div><div><span class="lab">Discord ID</span><div class="mono">'+esc(c.discord_id||'-')+'</div></div>'
   +'<div style="margin-left:auto"><span class="lab">Current status</span><div style="margin-top:4px">'+st+'</div></div></div>'
   +'<div class="hero"><div class="card gauge">'+gauge(c.rating)+'<div class="lvl">'+LBL[c.level]+'</div><div class="muted" style="margin-top:6px;font-size:12px">'+c.flags.length+' signal(s) raised</div></div>'
   +'<div class="kpis"><div class="card"><span class="lab">Views</span><b>'+fmt(c.views)+'</b></div><div class="card"><span class="lab">Likes</span><b>'+fmt(c.likes)+'</b></div>'
   +'<div class="card"><span class="lab">Replies</span><b>'+fmt(c.comments)+'</b></div><div class="card"><span class="lab">Reposts</span><b>'+fmt(c.shares)+'</b></div>'
   +'<div class="card"><span class="lab">Engagement</span><b>'+pc(c.interactions,c.views)+'</b></div><div class="card"><span class="lab">Expected reach</span><b style="font-size:15px;margin-top:8px">'+exp+'</b><span class="muted" style="font-size:11px">'+esc(c.expected_basis)+'</span>'+over+'</div></div></div>'
   +'<div class="two"><div class="card"><h3>Views over time</h3><canvas id="g" width="900" height="230"></canvas></div>'
   +'<div class="card"><h3>Ratio analysis</h3>'+bar('Likes / views',c.likes/(c.views||1),b&&b.like,0.06,v=>(v*100).toFixed(2)+'%')
   +bar('Replies / views',c.comments/(c.views||1),b&&b.reply,0.01,v=>(v*100).toFixed(2)+'%')+bar('Reposts / views',c.shares/(c.views||1),b&&b.repost,0.01,v=>(v*100).toFixed(2)+'%')
   +'<div class="muted" style="font-size:11px">White marker = this campaign\'s usual. Ratios sitting exactly on the 1% target are flagged, not just low ones.</div></div></div>'
   +'<div class="two"><div class="card"><h3>Signals</h3>'+sig+'</div><div class="card"><h3>Account intel</h3>'
   +'<div class="row"><span>Followers</span><span>'+fmt(a?a.followers:c.followers)+'</span></div><div class="row"><span>Following</span><span>'+fmt(a&&a.following)+'</span></div>'
   +'<div class="row"><span>Posts</span><span>'+fmt(a&&a.statuses)+'</span></div><div class="row"><span>Account created</span><span>'+esc(c.joined)+'</span></div>'
   +'<div class="row"><span>Typical recent post views</span><span>'+(c.organic_median?fmt(c.organic_median):'not checked')+'</span></div></div></div>'
   +'<div class="card" style="margin-bottom:14px"><h3>Timeline</h3><div class="tl"><div><span class="lab">Posted</span><b>'+esc(c.posted)+'</b></div><div><span class="lab">Submitted</span><b>'+esc(c.submitted)+'</b></div>'
   +'<div><span class="lab">Tracking since</span><b>'+esc(c.first_seen)+'</b></div><div><span class="lab">Snapshots</span><b>'+c.snapshots+'</b></div></div></div>'
   +'<div class="card"><h3>Admin insights - screenshots from X analytics (graph, source of views)</h3><div>'+imgs+'</div>'
   +'<div style="margin-top:8px;display:flex;gap:8px;flex-wrap:wrap"><select id="k"><option value="graph">Graph</option><option value="sources">Source of views</option><option value="insight">Other</option></select><input type="file" id="f" accept="image/*"><input id="n" placeholder="Note (optional)" style="width:200px"><button onclick="up()">Upload insights</button></div></div>';
  graph();
}
function graph(){
  const s=C.series,cv=$('g'),x=cv.getContext('2d'),W=cv.width,H=cv.height;x.clearRect(0,0,W,H);x.font='11px sans-serif';
  if(s.length<2){x.fillStyle='#7f8896';x.fillText('Graph fills as hourly snapshots come in ('+s.length+' so far).',12,30);return}
  const mx=Math.max(...s.map(p=>p[1]))||1,Pd=44;
  x.strokeStyle='rgba(255,255,255,.08)';for(let i=0;i<=4;i++){const yy=10+(H-34)*i/4;x.beginPath();x.moveTo(Pd,yy);x.lineTo(W-8,yy);x.stroke();x.fillStyle='#7f8896';x.fillText(fmt(Math.round(mx*(1-i/4))),2,yy+4)}
  const col=getComputedStyle($('root')).getPropertyValue('--c')||'#fff';
  const g=x.createLinearGradient(0,0,0,H);g.addColorStop(0,'rgba(255,59,78,.25)');g.addColorStop(1,'rgba(255,59,78,0)');
  const pt=(p,k)=>[Pd+(W-Pd-12)*k/(s.length-1),10+(H-34)*(1-p[1]/mx)];
  x.beginPath();s.forEach((p,k)=>{const q=pt(p,k);k?x.lineTo(q[0],q[1]):x.moveTo(q[0],q[1])});x.lineTo(W-12,H-24);x.lineTo(Pd,H-24);x.closePath();x.fillStyle=g;x.fill();
  x.strokeStyle=col.trim()||'#ff3b4e';x.lineWidth=2;x.beginPath();s.forEach((p,k)=>{const q=pt(p,k);k?x.lineTo(q[0],q[1]):x.moveTo(q[0],q[1])});x.stroke();
  x.fillStyle='#7f8896';x.fillText(s[0][0],Pd,H-6);x.fillText(s[s.length-1][0],W-90,H-6);
}
function back(){location.href='/admin/analytics'+(P.get('embed')==='1'?'?embed=1':'')}
async function recheck(btn){
  btn.textContent='Checking...';$('root').classList.add('spin');await load(true);$('root').classList.remove('spin');
}
async function decide(dec){
  const reason=dec==='rejected'?$('rr').value.trim():'';
  if(dec==='rejected'&&!reason){alert('Write a reason');return}
  if(dec==='approved'&&!confirm('Approve this clip?'))return;
  const d=await(await fetch('/api/admin/analytics/decision',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url:C.url,decision:dec,reason})})).json();
  if(!d.success){alert(d.message||'Failed');return}
  $('rm').style.display='none';await load(false);
}
async function shame(){
  if(!C.discord_id){alert('No Discord user is linked to this clip yet.');return}
  if(!confirm('Send this user to the Hall of Shame logs on Discord? Nothing is banned until an admin runs it there.'))return;
  const d=await(await fetch('/api/admin/analytics/shame-request',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({discord_id:C.discord_id,url:C.url,campaign_name:C.campaign_name,views:C.views,rating:C.rating,flags:C.flags})})).json();
  alert(d.message||'Done');
}
async function up(){
  const f=$('f').files[0];if(!f){alert('Choose an image');return}
  const fd=new FormData();fd.append('image',f);fd.append('url',C.url);fd.append('kind',$('k').value);fd.append('note',$('n').value);
  const d=await(await fetch('/api/admin/analytics/insights',{method:'POST',body:fd})).json();
  if(!d.success){alert(d.message||'Failed');return}await load(false);
}
async function delIns(id){if(!confirm('Remove this image?'))return;await fetch('/api/admin/analytics/insight/'+id+'/delete',{method:'POST'});await load(false)}
load(false);
</script></body></html>"""
