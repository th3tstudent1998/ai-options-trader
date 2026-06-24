"""
dashboard/app.py — Final Production Dashboard
₹1,000 budget aware. Shows exactly:
- PUT or CALL direction
- Which strike to buy/sell
- Exact rupee amount to put in
- When to enter, target price, stop loss, exit time
- Budget breakdown per trade
"""

from flask import Flask, render_template_string, jsonify
from flask_socketio import SocketIO, emit
import threading, time
from datetime import datetime
from loguru import logger

app      = Flask(__name__)
app.config["SECRET_KEY"] = "algo2026"
socketio = SocketIO(app, cors_allowed_origins="*", async_mode="threading")
_engine  = None

HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>⚡ Algo Options — ₹1,000 Budget</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/socket.io/4.7.2/socket.io.min.js"></script>
<style>
*{margin:0;padding:0;box-sizing:border-box}
:root{
  --bg:#07090f;--bg2:#0d1220;--bg3:#111827;--bg4:#0a0f1a;
  --border:#1a2540;--border2:#243050;
  --green:#16a34a;--green-l:#22c55e;--green-bg:#052e16;
  --red:#dc2626;--red-l:#ef4444;--red-bg:#450a0a;
  --yellow:#d97706;--yellow-l:#f59e0b;--yellow-bg:#451a03;
  --blue:#2563eb;--blue-l:#3b82f6;--blue-bg:#1e3a5f;
  --cyan:#0891b2;--cyan-l:#22d3ee;
  --text:#e2e8f0;--muted:#64748b;--dim:#1e293b;
}
body{background:var(--bg);color:var(--text);font-family:'Segoe UI',system-ui,sans-serif;font-size:13px}

/* HEADER */
.hdr{background:var(--bg2);border-bottom:1px solid var(--border);
     padding:0 20px;display:flex;align-items:center;gap:12px;
     height:52px;position:sticky;top:0;z-index:999}
.logo{font-size:16px;font-weight:900;color:var(--cyan-l);letter-spacing:-.5px;white-space:nowrap}
.hdot{width:8px;height:8px;border-radius:50%;background:var(--green-l);
      box-shadow:0 0 10px var(--green-l);animation:glow 2s infinite;flex-shrink:0}
@keyframes glow{0%,100%{opacity:1}50%{opacity:.3}}
.hbdg{font-size:10px;font-weight:800;padding:3px 10px;border-radius:20px;
      text-transform:uppercase;letter-spacing:.1em;white-space:nowrap}
.paper{background:var(--blue-bg);color:#60a5fa;border:1px solid #2563eb33}
.live {background:var(--green-bg);color:var(--green-l);border:1px solid #16a34a33}
.hinfo{font-size:11px;color:var(--muted)}
.hstats{display:flex;gap:18px;margin-left:auto;flex-wrap:wrap}
.hs{text-align:right}
.hl{font-size:9px;color:var(--muted);text-transform:uppercase;letter-spacing:.1em}
.hv{font-size:15px;font-weight:800;font-family:monospace;margin-top:1px}
.up{color:var(--green-l)}.dn{color:var(--red-l)}.neu{color:var(--muted)}

/* BUDGET BAR */
.budget-bar{background:var(--bg3);border-bottom:1px solid var(--border);
            padding:8px 20px;display:flex;align-items:center;gap:20px;flex-wrap:wrap}
.bitem{display:flex;align-items:center;gap:6px}
.blbl{font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:.05em}
.bval{font-family:monospace;font-size:13px;font-weight:700}
.btrack{width:120px;height:5px;background:var(--border);border-radius:3px}
.bfill{height:100%;border-radius:3px;background:var(--cyan-l);transition:.5s}

/* LAYOUT */
.layout{display:grid;grid-template-columns:250px 1fr 290px;
        min-height:calc(100vh - 86px)}
.col-l{border-right:1px solid var(--border);overflow-y:auto;max-height:calc(100vh - 86px)}
.col-m{overflow-y:auto;max-height:calc(100vh - 86px)}
.col-r{border-left:1px solid var(--border);overflow-y:auto;max-height:calc(100vh - 86px)}

/* SECTIONS */
.sec{padding:14px 16px;border-bottom:1px solid var(--border)}
.stitle{font-size:10px;font-weight:700;text-transform:uppercase;letter-spacing:.12em;
        color:var(--muted);margin-bottom:10px;display:flex;justify-content:space-between}

/* MARKET */
.mrow{display:flex;justify-content:space-between;align-items:center;
      padding:8px 0;border-bottom:1px solid #ffffff04}
.mrow:last-child{border-bottom:none}
.msym{font-weight:700;font-size:12px}
.mtrend{font-size:10px;margin-top:2px}
.bt{color:var(--green-l)}.brt{color:var(--red-l)}.nt{color:var(--muted)}
.mprice{font-family:monospace;font-weight:700}
.mchg{font-size:11px}
.rp{font-size:10px;padding:1px 6px;border-radius:99px;font-family:monospace;
    margin-top:3px;display:inline-block}
.rob{background:#450a0a55;color:#fca5a5}.ros{background:#05471655;color:#86efac}
.rn{background:#1c191533;color:#a8a29e}

/* LOG */
.logbox{background:var(--bg4);border-radius:6px;padding:9px;max-height:180px;
        overflow-y:auto;font-family:monospace;font-size:11px}
.ll{padding:1px 0;line-height:1.5}
.lt{color:var(--dim)}.lok{color:var(--green-l)}.lw{color:var(--yellow-l)}.le{color:var(--red-l)}

/* STATS */
.sbar{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;
      padding:14px 16px;border-bottom:1px solid var(--border)}
.sbox{background:var(--bg2);border:1px solid var(--border);
      border-radius:8px;padding:10px 12px;text-align:center}
.slbl{font-size:9px;text-transform:uppercase;letter-spacing:.1em;color:var(--muted)}
.sval{font-family:monospace;font-size:18px;font-weight:900;margin-top:4px}

/* THE MAIN SIGNAL CARD */
.card{margin:0 16px 16px;border-radius:12px;overflow:hidden;
      border:1px solid var(--border2);background:var(--bg2)}
.card-top{height:5px}
.bull-top{background:linear-gradient(90deg,#14532d,#22c55e)}
.bear-top{background:linear-gradient(90deg,#7f1d1d,#ef4444)}
.neu-top {background:linear-gradient(90deg,#1e3a5f,#3b82f6)}
.card-body{padding:16px}

/* Header row of card */
.ch{display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:14px}
.cname{font-size:16px;font-weight:900}
.csub{font-size:11px;color:var(--muted);margin-top:3px}
.dpill{display:flex;align-items:center;gap:6px;padding:6px 14px;
       border-radius:20px;font-size:13px;font-weight:900;text-transform:uppercase}
.dbull{background:var(--green-bg);color:var(--green-l);border:1px solid #16a34a44}
.dbear{background:var(--red-bg);color:var(--red-l);border:1px solid #dc262644}
.dneu {background:var(--blue-bg);color:#93c5fd;border:1px solid #2563eb44}

/* Confidence */
.cconf{margin-bottom:14px}
.cclbl{display:flex;justify-content:space-between;font-size:10px;
       color:var(--muted);margin-bottom:5px}
.cctrk{height:7px;background:var(--border);border-radius:4px}
.ccbar{height:100%;border-radius:4px;transition:.5s}
.bgreen{background:linear-gradient(90deg,#15803d,#22c55e)}
.bred  {background:linear-gradient(90deg,#991b1b,#ef4444)}
.bblue {background:linear-gradient(90deg,#1d4ed8,#60a5fa)}

/* ₹ BUDGET BOX — most important */
.budget-card{background:var(--bg4);border:1px solid var(--border2);
             border-radius:10px;padding:14px;margin-bottom:14px}
.bc-title{font-size:10px;font-weight:800;text-transform:uppercase;
          letter-spacing:.1em;color:var(--cyan-l);margin-bottom:10px;
          display:flex;align-items:center;gap:6px}
.bc-grid{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:10px}
.bc-item{background:var(--bg2);border:1px solid var(--border);
         border-radius:8px;padding:10px;text-align:center}
.bc-lbl{font-size:9px;text-transform:uppercase;letter-spacing:.1em;
        color:var(--muted);margin-bottom:4px}
.bc-val{font-family:monospace;font-size:16px;font-weight:900}
.bc-sub{font-size:10px;color:var(--muted);margin-top:2px}
.pv{color:var(--green-l)}.lv{color:var(--red-l)}.cv{color:var(--cyan-l)}.rv{color:var(--yellow-l)}
.bc-warn{font-size:11px;color:var(--yellow-l);background:var(--yellow-bg);
         border:1px solid var(--yellow)33;border-radius:6px;padding:7px 10px;
         margin-top:6px;text-align:center;font-weight:600}
.bc-ok{font-size:11px;color:var(--green-l);background:var(--green-bg);
       border:1px solid var(--green)33;border-radius:6px;padding:7px 10px;
       margin-top:6px;text-align:center;font-weight:600}

/* EXACT TRADE LEGS */
.legs-wrap{background:var(--bg4);border:1px solid var(--border);
           border-radius:10px;padding:14px;margin-bottom:14px}
.legs-title{font-size:10px;font-weight:800;text-transform:uppercase;
            letter-spacing:.1em;color:var(--muted);margin-bottom:10px}
.leg{display:grid;grid-template-columns:52px 32px 1fr 90px 70px;
     gap:6px;align-items:center;padding:9px 12px;border-radius:8px;
     margin-bottom:5px;font-family:monospace;font-size:12px;font-weight:600}
.leg:last-child{margin-bottom:0}
.lbuy {background:#05471622;border:1px solid #14532d44}
.lsell{background:#450a0a22;border:1px solid #7f1d1d44}
.abuy {color:var(--green-l);font-weight:900}
.asell{color:var(--red-l);font-weight:900}
.ltype{color:var(--cyan-l)}
.lstrike{color:var(--text);font-weight:700}
.lprice{color:var(--yellow-l)}
.lqty{color:var(--muted);font-size:11px;text-align:right}

/* EXIT RULES — when to pull out */
.exit-wrap{background:var(--bg4);border:1px solid var(--border);
           border-radius:10px;padding:14px;margin-bottom:14px}
.exit-title{font-size:10px;font-weight:800;text-transform:uppercase;
            letter-spacing:.1em;color:var(--muted);margin-bottom:10px}
.exit-row{display:flex;justify-content:space-between;align-items:center;
          padding:7px 0;border-bottom:1px solid var(--border)}
.exit-row:last-child{border-bottom:none}
.elbl{font-size:12px;color:var(--muted);display:flex;align-items:center;gap:6px}
.eval{font-family:monospace;font-size:12px;font-weight:700;text-align:right;max-width:55%}
.green-v{color:var(--green-l)}.red-v{color:var(--red-l)}.yellow-v{color:var(--yellow-l)}.cyan-v{color:var(--cyan-l)}

/* BREAKEVEN */
.be-row{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}
.be-pill{background:var(--bg3);border:1px solid var(--border);
         border-radius:6px;padding:4px 12px;font-family:monospace;
         font-size:12px;color:var(--muted)}

/* RATIONALE */
.rat{background:var(--bg4);border-left:3px solid var(--border2);
     border-radius:0 8px 8px 0;padding:10px 14px;font-size:11px;
     color:var(--muted);line-height:1.7;margin-bottom:10px}

.cts{font-size:10px;color:var(--dim);text-align:right}

/* NO-FIT card */
.nofit{background:var(--yellow-bg);border:1px solid var(--yellow)33;
       border-radius:8px;padding:12px;margin-bottom:12px;font-size:12px;color:var(--yellow-l)}

/* POSITIONS */
.pcard{background:var(--bg2);border:1px solid var(--border);
       border-radius:10px;padding:13px;margin-bottom:10px}
.pt{display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:8px}
.psym{font-weight:800;font-size:13px}
.pstrat{font-size:11px;color:var(--muted);margin-top:2px}
.ppnl{font-family:monospace;font-size:17px;font-weight:900}
.pbar-w{margin-top:8px}
.pbarlbl{display:flex;justify-content:space-between;font-size:10px;
         color:var(--muted);margin-bottom:4px}
.pbartrk{height:5px;background:var(--border);border-radius:3px}
.pbarfil{height:100%;border-radius:3px;background:var(--green-l);transition:.5s}
.psl{font-size:10px;color:var(--red-l);margin-top:5px}
.ptarget{font-size:10px;color:var(--green-l);margin-top:2px}

/* CLOSED */
.crow{display:flex;justify-content:space-between;padding:8px 0;
      border-bottom:1px solid var(--border)}
.crow:last-child{border-bottom:none}
.csym{font-weight:700;font-size:12px}
.csub{font-size:10px;color:var(--muted);margin-top:1px}
.cpnl{font-family:monospace;font-weight:800;font-size:13px}

/* EMPTY */
.empty{color:var(--muted);text-align:center;padding:20px;font-size:12px;line-height:1.8}
::-webkit-scrollbar{width:3px}::-webkit-scrollbar-thumb{background:var(--border)}
</style>
</head>
<body>

<!-- HEADER -->
<div class="hdr">
  <span class="logo">⚡ ALGO-OPTIONS</span>
  <div class="hdot" id="dot"></div>
  <span id="mbdg" class="hbdg paper">PAPER MODE</span>
  <span id="hinfo" class="hinfo">Connecting...</span>
  <div class="hstats">
    <div class="hs"><div class="hl">Budget</div><div class="hv cyan-v" id="h-budget">₹1,000</div></div>
    <div class="hs"><div class="hl">Used</div><div class="hv neu" id="h-used">₹0</div></div>
    <div class="hs"><div class="hl">Today P&L</div><div class="hv neu" id="h-pnl">₹0</div></div>
    <div class="hs"><div class="hl">Last Scan</div><div class="hv neu" id="h-scan">—</div></div>
  </div>
</div>

<!-- BUDGET PROGRESS BAR -->
<div class="budget-bar">
  <div class="bitem"><span class="blbl">Budget Used</span></div>
  <div class="btrack"><div class="bfill" id="b-fill" style="width:0%"></div></div>
  <span id="b-pct" style="font-size:11px;font-family:monospace;color:var(--cyan-l)">0%</span>
  <div class="bitem" style="margin-left:16px">
    <span class="blbl">Available:</span>
    <span class="bval cyan-v" id="b-avail">₹1,000</span>
  </div>
  <div class="bitem">
    <span class="blbl">Reserve:</span>
    <span class="bval" style="color:var(--yellow-l)" id="b-reserve">₹200</span>
  </div>
  <div class="bitem">
    <span class="blbl">Open Positions:</span>
    <span class="bval neu" id="b-pos">0</span>
  </div>
  <div class="bitem" style="margin-left:auto">
    <span class="blbl">Market:</span>
    <span class="bval" id="b-mkt" style="color:var(--green-l)">OPEN</span>
  </div>
</div>

<div class="layout">

  <!-- LEFT: Market + Log -->
  <div class="col-l">
    <div class="sec">
      <div class="stitle">Market Overview</div>
      <div id="mkt"><div class="empty">Fetching live prices...</div></div>
    </div>
    <div class="sec">
      <div class="stitle">System Log</div>
      <div class="logbox" id="log"></div>
    </div>
  </div>

  <!-- MIDDLE: Full signal cards -->
  <div class="col-m">
    <div class="sbar">
      <div class="sbox"><div class="slbl">Signals Today</div><div class="sval neu" id="s-tot">0</div></div>
      <div class="sbox"><div class="slbl">Best Conf</div><div class="sval neu" id="s-best">—</div></div>
      <div class="sbox"><div class="slbl">📈 Bullish</div><div class="sval up" id="s-bull">0</div></div>
      <div class="sbox"><div class="slbl">📉 Bearish</div><div class="sval dn" id="s-bear">0</div></div>
    </div>
    <div style="padding-top:14px" id="sig-area">
      <div class="empty" style="padding:40px 20px">
        📡 Scanner running every 30 seconds<br><br>
        <strong style="color:var(--text)">Signals will appear here with:</strong><br><br>
        • Whether to BUY a CALL (bullish) or BUY a PUT (bearish)<br>
        • Exact strike price and expiry date<br>
        • Exactly how much of your ₹1,000 to use<br>
        • Your max profit and max loss in ₹<br>
        • When to exit — target price and stop loss<br>
        • Step-by-step what to do on Angel One
      </div>
    </div>
  </div>

  <!-- RIGHT: Positions + Closed -->
  <div class="col-r">
    <div class="sec">
      <div class="stitle">
        Open Positions
        <span id="pc" style="background:var(--bg3);padding:1px 7px;border-radius:10px;font-size:10px">0</span>
      </div>
      <div id="pos-list"><div class="empty">No open positions</div></div>
    </div>
    <div class="sec">
      <div class="stitle">Closed Today</div>
      <div id="cls-list"><div class="empty">No trades closed today</div></div>
    </div>
  </div>
</div>

<script>
const sock = io();
let sigs = [], budget = 1000, budgetUsed = 0;

sock.on('connect',    () => { setDot('green'); addLog('Connected','ok') });
sock.on('disconnect', () => { setDot('red');   addLog('Disconnected','err') });
sock.on('state_update', d => { hdr(d); mkt(d.market||[]); pos(d.positions||[]); cls(d.closed||[]) });
sock.on('new_signal', s => {
  sigs.unshift(s);
  if(sigs.length>15) sigs.pop();
  renderSigs();
  const ic = s.direction==='bullish'?'📈':s.direction==='bearish'?'📉':'↔️';
  addLog(`${ic} ${s.strategy} on ${s.underlying} — ${(s.confidence||0).toFixed(0)}% confidence`,'ok');
});
sock.on('log', m => addLog(m.text, m.level));

function setDot(c){ document.getElementById('dot').style.background=c==='green'?'#22c55e':'#ef4444' }
function inr(n){ return '₹'+Math.abs(n||0).toLocaleString('en-IN',{maximumFractionDigits:0}) }

function hdr(d){
  const f=d.funds||{}, pnl=d.day_pnl||0;
  budget = d.total_budget || 1000;
  budgetUsed = d.budget_used || 0;
  document.getElementById('h-budget').textContent = inr(budget);
  document.getElementById('h-used').textContent   = inr(budgetUsed);
  const pe=document.getElementById('h-pnl');
  pe.textContent=(pnl>=0?'+':'-')+inr(pnl);
  pe.className='hv '+(pnl>0?'up':pnl<0?'dn':'neu');
  document.getElementById('h-scan').textContent=d.last_scan||'—';
  document.getElementById('hinfo').textContent=d.status||'';
  // Budget bar
  const pct=Math.min(100,Math.round(budgetUsed/budget*100));
  document.getElementById('b-fill').style.width=pct+'%';
  document.getElementById('b-pct').textContent=pct+'%';
  document.getElementById('b-avail').textContent=inr(budget-budgetUsed);
  document.getElementById('b-reserve').textContent=inr(budget*0.2);
  document.getElementById('b-pos').textContent=(d.positions||[]).length;
  document.getElementById('pc').textContent=(d.positions||[]).length;
  document.getElementById('b-mkt').textContent=d.market_open?'OPEN':'CLOSED';
  document.getElementById('b-mkt').style.color=d.market_open?'#22c55e':'#ef4444';
  if(d.paper_mode!==undefined){
    const b=document.getElementById('mbdg');
    b.textContent=d.paper_mode?'PAPER MODE':'LIVE MODE';
    b.className='hbdg '+(d.paper_mode?'paper':'live');
  }
}

function mkt(items){
  const el=document.getElementById('mkt');
  if(!items.length){el.innerHTML='<div class="empty">Waiting for first scan...</div>';return}
  el.innerHTML=items.map(m=>{
    const chg=m.prev_close?((m.ltp-m.prev_close)/m.prev_close*100).toFixed(2):'0.00';
    const cc=chg>=0?'up':'dn';
    const tc=m.trend==='bullish'?'bt':m.trend==='bearish'?'brt':'nt';
    const ti=m.trend==='bullish'?'📈':m.trend==='bearish'?'📉':'↔️';
    const rc=m.rsi>65?'rob':m.rsi<35?'ros':'rn';
    const sc=(m.signal_score||0)>=0?'+'+m.signal_score:m.signal_score;
    return`<div class="mrow">
      <div><div class="msym">${m.symbol}</div>
        <div class="mtrend ${tc}">${ti} ${m.trend} · Score ${sc}</div></div>
      <div style="text-align:right">
        <div class="mprice">${inr(m.ltp)}</div>
        <div class="mchg ${cc}">${chg>=0?'+':''}${chg}%</div>
        <span class="rp ${rc}">RSI ${m.rsi}</span></div>
    </div>`
  }).join('');
}

function renderSigs(){
  const el=document.getElementById('sig-area');
  const bull=sigs.filter(s=>s.direction==='bullish').length;
  const bear=sigs.filter(s=>s.direction==='bearish').length;
  document.getElementById('s-tot').textContent=sigs.length;
  document.getElementById('s-best').textContent=sigs.length?(sigs[0].confidence||0).toFixed(0)+'%':'—';
  document.getElementById('s-bull').textContent=bull;
  document.getElementById('s-bear').textContent=bear;

  if(!sigs.length){
    el.innerHTML='<div class="empty" style="padding:40px 20px">📡 Scanning... signals appear here</div>';
    return;
  }

  el.innerHTML = sigs.map(s => {
    const isBull=s.direction==='bullish', isBear=s.direction==='bearish';
    const topC = isBull?'bull-top':isBear?'bear-top':'neu-top';
    const dpC  = isBull?'dbull':isBear?'dbear':'dneu';
    const barC = isBull?'bgreen':isBear?'bred':'bblue';
    const dIcon= isBull?'📈 BULLISH':isBear?'📉 BEARISH':'↔️ NEUTRAL';
    const dSub = isBull?'Buy CALL options':isBear?'Buy PUT options':'Sell both sides';
    const pct  = Math.min(100,s.confidence||0);
    const budget_info = s.budget_info || {};
    const fits = budget_info.fits !== false;

    // P&L
    const mp = budget_info.max_profit!=null ? inr(budget_info.max_profit) :
               (s.max_profit==null?'Unlimited':inr(s.max_profit));
    const ml = budget_info.max_loss!=null ? inr(budget_info.max_loss) : inr(s.max_loss);
    const cost = budget_info.total_cost ? inr(budget_info.total_cost) : '—';
    const rr = s.reward_risk ? s.reward_risk.toFixed(2)+'x' : '—';
    const budUsedPct = budget_info.budget_used ? budget_info.budget_used+'%' : '—';
    const budLeft = budget_info.budget_left ? inr(budget_info.budget_left) : '—';

    // Legs (use adjusted from budget info, or original)
    const legs = budget_info.legs && budget_info.legs.length ? budget_info.legs : (s.legs||[]);
    const legsHtml = legs.map(l=>{
      const lc=l.action==='BUY'?'lbuy':'lsell';
      const ac=l.action==='BUY'?'abuy':'asell';
      return`<div class="leg ${lc}">
        <span class="${ac}">${l.action}</span>
        <span class="ltype">${l.type||''}</span>
        <span class="lstrike">₹${(l.strike||0).toLocaleString('en-IN')}</span>
        <span class="lprice">₹${(l.price||0).toFixed(2)}/lot</span>
        <span class="lqty">${l.qty||0} lots</span>
      </div>`;
    }).join('');

    // Breakevens
    const beHtml=(s.breakeven||[]).map(b=>
      `<span class="be-pill">Breakeven ₹${(b||0).toLocaleString('en-IN')}</span>`
    ).join('');

    // Target and SL
    const netCredit = legs.reduce((sum,l)=>sum+(l.action==='SELL'?1:-1)*(l.price||0)*(l.qty||0),0);
    const isCreditStrategy = netCredit > 0;
    const tgt_pct  = isCreditStrategy ? 50 : 60;
    const tgt_text = isCreditStrategy
      ? `Exit when premium drops to ${100-tgt_pct}% of received`
      : `Exit when profit reaches ${tgt_pct}% of max (${mp})`;
    const sl_text  = isCreditStrategy
      ? `Exit if premium grows to 150% of received`
      : `Exit if value drops to 50% of premium paid`;
    const expiry = (s.legs&&s.legs[0])?s.legs[0].expiry||s.legs[0].expirydate||'':'';
    const ts = s.timestamp ? new Date(s.timestamp).toLocaleString('en-IN',{
      day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit'}) : '';

    // What action to take
    const action_text = isBull
      ? `BUY a CALL option on ${s.underlying}`
      : isBear
      ? `BUY a PUT option on ${s.underlying}`
      : `SELL both CALL and PUT on ${s.underlying}`;

    return`<div class="card">
      <div class="card-top ${topC}"></div>
      <div class="card-body">

        <!-- Strategy + Direction -->
        <div class="ch">
          <div>
            <div class="cname">${s.strategy}</div>
            <div class="csub">${s.underlying} · Expiry: ${expiry} · ${s.dte} days left</div>
          </div>
          <div class="dpill ${dpC}">${dIcon}</div>
        </div>

        <!-- What to do in plain language -->
        <div style="background:var(--bg4);border-radius:8px;padding:10px 14px;margin-bottom:14px;
                    border-left:3px solid ${isBull?'#22c55e':isBear?'#ef4444':'#3b82f6'}">
          <div style="font-size:10px;color:var(--muted);text-transform:uppercase;
                      letter-spacing:.1em;margin-bottom:4px">📋 What to do</div>
          <div style="font-size:13px;font-weight:700;color:var(--text)">${action_text}</div>
          <div style="font-size:11px;color:var(--muted);margin-top:3px">${dSub} — see exact legs below</div>
        </div>

        <!-- Confidence bar -->
        <div class="cconf">
          <div class="cclbl"><span>Signal Confidence</span><span style="font-weight:700">${pct.toFixed(0)}%</span></div>
          <div class="cctrk"><div class="ccbar ${barC}" style="width:${pct}%"></div></div>
        </div>

        <!-- BUDGET BREAKDOWN -->
        <div class="budget-card">
          <div class="bc-title">💰 Your ₹1,000 Budget Breakdown</div>
          <div class="bc-grid">
            <div class="bc-item">
              <div class="bc-lbl">Put In (Cost)</div>
              <div class="bc-val cv">${cost}</div>
              <div class="bc-sub">${budUsedPct} of budget</div>
            </div>
            <div class="bc-item">
              <div class="bc-lbl">Budget Left</div>
              <div class="bc-val neu">${budLeft}</div>
              <div class="bc-sub">after this trade</div>
            </div>
            <div class="bc-item">
              <div class="bc-lbl">Max Profit</div>
              <div class="bc-val pv">${mp}</div>
              <div class="bc-sub">if target hit</div>
            </div>
            <div class="bc-item">
              <div class="bc-lbl">Max Loss</div>
              <div class="bc-val lv">${ml}</div>
              <div class="bc-sub">worst case</div>
            </div>
          </div>
          <div class="bc-item" style="margin-bottom:8px;text-align:left;padding:8px 12px">
            <div class="bc-lbl">Reward / Risk Ratio</div>
            <div class="bc-val rv" style="font-size:14px;margin-top:4px">${rr} — for every ₹1 risked you can earn ₹${(s.reward_risk||0).toFixed(2)}</div>
          </div>
          ${fits
            ? `<div class="bc-ok">✅ This trade fits your ₹1,000 budget</div>`
            : `<div class="bc-warn">⚠️ ${budget_info.recommendation||'Trade may not fit budget'}</div>`
          }
        </div>

        <!-- EXACT LEGS -->
        <div class="legs-wrap">
          <div class="legs-title">🎯 Exact Orders to Place on Angel One</div>
          ${legsHtml}
          <div style="font-size:10px;color:var(--muted);margin-top:8px;padding-top:8px;
                      border-top:1px solid var(--border)">
            Go to Angel One app → F&O → Search symbol → Place orders as shown above
          </div>
        </div>

        <!-- EXIT RULES -->
        <div class="exit-wrap">
          <div class="exit-title">⏰ When to Enter, When to Exit</div>
          <div class="exit-row">
            <span class="elbl">🟢 Enter now</span>
            <span class="eval green-v">Place orders at current market price</span>
          </div>
          <div class="exit-row">
            <span class="elbl">✅ Take Profit when</span>
            <span class="eval green-v">${tgt_text}</span>
          </div>
          <div class="exit-row">
            <span class="elbl">🛑 Stop Loss when</span>
            <span class="eval red-v">${sl_text}</span>
          </div>
          <div class="exit-row">
            <span class="elbl">📅 Latest exit</span>
            <span class="eval yellow-v">
              ${s.dte > 1 ? `${s.dte-1} DTE — 1 day before expiry (${expiry})` : 'Exit before 3:15 PM today'}
            </span>
          </div>
          <div class="exit-row">
            <span class="elbl">🕐 Best entry time</span>
            <span class="eval cyan-v">9:30 AM – 11:30 AM (avoid first 15 min)</span>
          </div>
        </div>

        <!-- BREAKEVENS -->
        ${beHtml?`<div class="be-row">${beHtml}</div>`:''}

        <!-- WHY THIS SIGNAL -->
        <div class="rat">💡 Why this signal: ${s.rationale||'Technical conditions met'}</div>
        <div class="cts">Signal generated at ${ts}</div>
      </div>
    </div>`;
  }).join('');
}

function pos(items){
  document.getElementById('pc').textContent=items.length;
  const el=document.getElementById('pos-list');
  if(!items.length){el.innerHTML='<div class="empty">No open positions</div>';return}
  el.innerHTML=items.map(p=>{
    const pnl=p.pnl||0,pc=pnl>0?'up':pnl<0?'dn':'neu';
    const pct=Math.min(100,Math.max(0,p.target_pct||0));
    const legs=(p.legs||[]).map(l=>`<div class="leg ${l.action==='BUY'?'lbuy':'lsell'}" style="font-size:11px;margin-bottom:3px">
      <span class="${l.action==='BUY'?'abuy':'asell'}">${l.action}</span>
      <span class="ltype">${l.type||''}</span>
      <span class="lstrike">₹${(l.strike||0).toLocaleString('en-IN')}</span>
      <span></span><span></span></div>`).join('');
    const target_inr = p.max_profit ? inr(p.max_profit*pct/100) : '—';
    return`<div class="pcard">
      <div class="pt">
        <div><div class="psym">${p.underlying}</div><div class="pstrat">${p.strategy}</div></div>
        <div class="ppnl ${pc}">${pnl>=0?'+':'-'}${inr(pnl)}</div>
      </div>
      ${legs}
      <div class="pbar-w">
        <div class="pbarlbl"><span>Entry</span><span>${pct.toFixed(0)}% to target</span><span>Target</span></div>
        <div class="pbartrk"><div class="pbarfil" style="width:${pct}%"></div></div>
      </div>
      <div class="psl">🛑 Auto stop-loss monitoring active</div>
      <div class="ptarget">✅ Target: take profit at 60% of max</div>
    </div>`;
  }).join('');
}

function cls(items){
  const el=document.getElementById('cls-list');
  if(!items.length){el.innerHTML='<div class="empty">No trades today</div>';return}
  el.innerHTML=items.slice(0,8).map(t=>{
    const pnl=t.exit_pnl||0,pc=pnl>0?'up':pnl<0?'dn':'neu';
    const ic=pnl>0?'✅':pnl<0?'❌':'—';
    return`<div class="crow">
      <div><div class="csym">${ic} ${t.underlying}</div>
           <div class="csub">${t.strategy} · ${(t.exit_time||'').slice(11,16)}</div></div>
      <div class="cpnl ${pc}">${pnl>=0?'+':'-'}${inr(pnl)}</div>
    </div>`;
  }).join('');
}

function addLog(text,level){
  const el=document.getElementById('log');
  const t=new Date().toLocaleTimeString('en-IN',{hour:'2-digit',minute:'2-digit',second:'2-digit'});
  const c=level==='ok'?'lok':level==='warn'||level==='WARNING'?'lw':level==='err'||level==='ERROR'?'le':'';
  el.innerHTML=`<div class="ll"><span class="lt">[${t}]</span> <span class="${c}">${text}</span></div>`+el.innerHTML;
  while(el.children.length>80) el.removeChild(el.lastChild);
}
setInterval(()=>sock.emit('request_state'),5000);
</script>
</body>
</html>"""


@app.route("/")
def index():
    return render_template_string(HTML)

@app.route("/api/state")
def api_state():
    return jsonify(_build_state())

@socketio.on("request_state")
def on_request():
    emit("state_update", _build_state())


def _build_state():
    if _engine is None:
        return {"status":"Not running","market":[],"positions":[],"closed":[]}
    try:
        funds = _engine.broker.get_funds()
    except Exception:
        funds = {"available":0,"used":0,"total":0}

    open_pos = _engine.pos_book.open_positions()
    closed   = [p for p in _engine.pos_book.positions.values() if p.status=="CLOSED"]
    cfg      = _engine.cfg

    budget_cfg  = cfg.get("budget", {})
    total_bgt   = float(budget_cfg.get("total_capital", 1000))
    budget_used = sum(abs(p.entry_credit) for p in open_pos)
    market_open = True  # simplified

    return {
        "status"       : f"Scanning every {cfg['scanner']['interval_seconds']}s",
        "paper_mode"   : _engine.paper_mode,
        "funds"        : funds,
        "day_pnl"      : _engine.pos_book.today_pnl(),
        "last_scan"    : datetime.now().strftime("%H:%M:%S"),
        "market"       : getattr(_engine, "_last_market_data", []),
        "total_budget" : total_bgt,
        "budget_used"  : round(budget_used, 2),
        "market_open"  : market_open,
        "positions": [
            {
                "id"        : p.id,
                "strategy"  : p.strategy,
                "underlying": p.underlying,
                "legs"      : p.legs,
                "pnl"       : round(p.current_value - p.entry_credit, 2),
                "max_profit": p.entry_credit,
                "target_pct": round(abs(p.current_value/p.entry_credit*100)
                              if p.entry_credit else 0, 1),
            }
            for p in open_pos
        ],
        "closed": [
            {
                "strategy"  : p.strategy,
                "underlying": p.underlying,
                "exit_pnl"  : p.exit_pnl,
                "exit_time" : p.exit_time or "",
            }
            for p in closed
        ],
    }


def _broadcast_loop():
    while True:
        try:
            socketio.emit("state_update", _build_state())
        except Exception:
            pass
        time.sleep(8)


def run_dashboard(cfg=None, engine=None, host="0.0.0.0", port=5000):
    global _engine
    _engine = engine
    threading.Thread(target=_broadcast_loop, daemon=True).start()
    socketio.run(app, host=host, port=port, debug=False, use_reloader=False)
