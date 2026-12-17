// Rekordbox NOW PLAYING relay - Cloudflare Workers + Durable Object
// B2B/F2F: 1 room に複数 source (source_id) を保持し、GET /api でマージする。
// overlay は ?style=beatlink で Beat Link Trigger 風表示に切替可能。
// Routes: POST /push?room=<dj> (X-Token required), GET /api?room=<dj>,
//         GET /rooms, GET / (overlay), GET /yt (YouTube auto-play),
//         GET /yt-search?q= (no-key search proxy). room defaults to "main".

const OVERLAY_HTML = "<!DOCTYPE html>\n<html lang=\"ja\">\n<head>\n<meta charset=\"utf-8\">\n<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n<title>NOW PLAYING — Rekordbox Relay</title>\n<style>\n  :root {\n    --night:#0a1120; --bg2:#0d1526;\n    --ice:#dce9fa; --ice-hi:#eef4fd;\n    --ice-dim:rgba(220,233,250,.62); --ice-faint:rgba(220,233,250,.42);\n    --accent:#7fb0e8; --accent-deep:#3d6db5; --sky:#8fd3ff; --aqua:#4fd8c8;\n    --onair:#ff5d5d; --live-dot:#39d98a;\n    --line:rgba(220,233,250,.14);\n    --glass-hi:rgba(220,233,250,.07); --glass-lo:rgba(220,233,250,.02);\n    --glass-rim:rgba(255,255,255,.42); --glass-edge:rgba(143,208,255,.30);\n    --spring:cubic-bezier(.34,1.56,.64,1);\n  }\n  * { box-sizing: border-box; }\n  html, body { margin:0; padding:0; }\n  html { overflow-x:clip; }\n  body {\n    font-family: \"Hiragino Kaku Gothic ProN\", \"Yu Gothic\", \"Noto Sans JP\", sans-serif;\n    color:var(--ice-hi); min-height:100dvh; overflow-x:clip;\n    background:\n      radial-gradient(1100px 600px at 85% -10%, rgba(127,176,232,.16), transparent 60%),\n      radial-gradient(900px 550px at -10% 105%, rgba(79,216,200,.07), transparent 60%),\n      linear-gradient(165deg, var(--bg2) 0%, var(--night) 62%);\n    background-color:var(--night);\n    -webkit-tap-highlight-color:transparent;\n  }\n  ::selection { background:var(--accent-deep); color:#fff; }\n  :focus-visible { outline:2px solid var(--accent); outline-offset:2px; }\n  body::before {\n    content:\"\"; position:fixed; inset:0; pointer-events:none; opacity:.5;\n    background:\n      repeating-linear-gradient(0deg, rgba(220,233,250,.028) 0 1px, transparent 1px 56px),\n      repeating-linear-gradient(90deg, rgba(220,233,250,.028) 0 1px, transparent 1px 56px);\n    mask-image: radial-gradient(ellipse at 50% 40%, #000 30%, transparent 78%);\n    -webkit-mask-image: radial-gradient(ellipse at 50% 40%, #000 30%, transparent 78%);\n  }\n  .orb { position:fixed; border-radius:50%; filter:blur(70px); pointer-events:none; z-index:0; }\n  .orb.a { width:420px; height:420px; right:-120px; top:-140px; background:rgba(127,176,232,.15); animation:drift 18s ease-in-out infinite alternate; }\n  .orb.b { width:360px; height:360px; left:-120px; bottom:-140px; background:rgba(79,216,200,.09); animation:drift 22s ease-in-out infinite alternate-reverse; }\n  @keyframes drift { from { transform:translate(0,0) scale(1); } to { transform:translate(-40px,30px) scale(1.12); } }\n\n  .stage {\n    position:relative; z-index:1; max-width:920px; margin:0 auto;\n    padding:26px 22px 40px; display:flex; flex-direction:column; gap:18px;\n    min-height:100dvh;\n  }\n  header.top {\n    display:flex; align-items:center; gap:12px; flex-wrap:wrap;\n  }\n  .brand { font-size:12px; letter-spacing:.34em; color:var(--ice-dim); font-weight:600; }\n  .brand b { color:var(--ice-hi); }\n  .live {\n    display:inline-flex; align-items:center; gap:7px;\n    font-size:11px; letter-spacing:.18em; font-weight:700; color:var(--onair);\n    border:1px solid rgba(255,93,93,.5); border-radius:999px; padding:4px 11px;\n    background:linear-gradient(160deg, rgba(255,93,93,.20), rgba(255,93,93,.06));\n    box-shadow:inset 0 1px 0 rgba(255,255,255,.35), 0 4px 14px rgba(2,6,16,.35);\n  }\n  .live .dot { width:8px; height:8px; border-radius:50%; background:var(--onair); animation:pulse 1.4s ease-in-out infinite; }\n  @keyframes pulse { 0%,100% { box-shadow:0 0 0 0 rgba(255,93,93,.55);} 55% { box-shadow:0 0 0 7px rgba(255,93,93,0);} }\n  .live.off { color:var(--ice-faint); border-color:rgba(220,233,250,.22);\n    background:linear-gradient(160deg, rgba(255,255,255,.10), rgba(255,255,255,.03));\n    box-shadow:inset 0 1px 0 rgba(255,255,255,.28), 0 4px 14px rgba(2,6,16,.3); }\n  .live.off .dot { background:var(--ice-faint); animation:none; }\n  .spacer { flex:1; }\n  .conn { font-size:11px; color:var(--ice-faint); letter-spacing:.06em; }\n  .clock { font-size:12px; color:var(--ice-dim); font-variant-numeric:tabular-nums; letter-spacing:.08em; }\n\n  #roomBar { display:none; align-items:center; gap:8px; flex-wrap:wrap; }\n  #roomBar.show { display:flex; }\n  #roomBar .rbLabel { font-size:10px; letter-spacing:.28em; color:var(--ice-faint); font-weight:700; margin-right:2px; }\n  .roomChip {\n    font:inherit; font-size:12px; font-weight:700; letter-spacing:.06em; cursor:pointer;\n    color:var(--ice-dim);\n    background:linear-gradient(160deg, rgba(255,255,255,.13), rgba(255,255,255,.04));\n    border:1px solid rgba(255,255,255,.26); border-radius:999px; padding:5px 13px;\n    box-shadow:inset 0 1px 0 rgba(255,255,255,.38), inset 0 -6px 12px rgba(255,255,255,.04), 0 5px 16px rgba(2,6,16,.35);\n    display:inline-flex; align-items:center; gap:7px;\n    transition:background-color .25s ease, color .25s ease, transform .35s var(--spring), box-shadow .35s var(--spring);\n  }\n  @media (hover:hover) { .roomChip:hover { transform:scale(1.04); } }\n  .roomChip:active { transform:scale(.96); transition-duration:.12s; }\n  .roomChip .rdot { width:7px; height:7px; border-radius:50%; background:rgba(220,233,250,.3); }\n  .roomChip.live .rdot { background:var(--live-dot); box-shadow:0 0 8px rgba(57,217,138,.8); }\n  .roomChip.active { color:#0a1120; border-color:rgba(255,255,255,.55);\n    background:linear-gradient(160deg, rgba(238,244,253,.95), rgba(180,205,240,.85));\n    box-shadow:inset 0 1px 0 rgba(255,255,255,.85), inset 0 -8px 14px rgba(127,176,232,.35), 0 6px 18px rgba(2,6,16,.4); }\n  .roomChip.active .rdot { background:#0a1120; box-shadow:none; }\n\n  .glass {\n    background:linear-gradient(160deg, rgba(255,255,255,.11), rgba(255,255,255,.045) 45%, rgba(255,255,255,.02));\n    border:1px solid var(--glass-edge);\n    border-radius:22px;\n    box-shadow:\n      inset 0 1px 0 var(--glass-rim),\n      inset 0 -1px 0 rgba(255,255,255,.08),\n      inset 1px 0 0 rgba(255,255,255,.10),\n      inset -1px 0 0 rgba(255,255,255,.05),\n      0 18px 50px rgba(2,6,16,.55);\n    backdrop-filter: blur(14px) saturate(1.5); -webkit-backdrop-filter: blur(14px) saturate(1.5);\n  }\n\n  /* NOW card */\n  #nowCard { padding:22px; display:flex; gap:22px; align-items:stretch;\n    opacity:0; transform:translateY(10px); transition:opacity .5s ease, transform .5s ease; }\n  #nowCard.show { opacity:1; transform:translateY(0); }\n  .art {\n    width:148px; height:148px; border-radius:16px; flex:0 0 auto; position:relative; overflow:hidden;\n    background:linear-gradient(135deg,#22355c,#3d6db5);\n    display:flex; align-items:center; justify-content:center;\n    font-size:52px; color:rgba(238,244,253,.85);\n    box-shadow:0 10px 30px rgba(2,6,16,.5), inset 0 1px 0 rgba(255,255,255,.35);\n    outline:1px solid rgba(255,255,255,.18); outline-offset:-1px;\n  }\n  .art img { position:absolute; inset:0; width:100%; height:100%; object-fit:cover; display:none; }\n  .nowBody { flex:1; min-width:0; display:flex; flex-direction:column; }\n  .labelRow { display:flex; align-items:center; gap:10px; }\n  .label { font-size:11px; letter-spacing:.3em; color:var(--accent); font-weight:700; }\n  .chip {\n    font-size:10px; letter-spacing:.12em; font-weight:700; color:#0a1120;\n    background:linear-gradient(160deg, rgba(238,244,253,.95), rgba(180,205,240,.85));\n    border:1px solid rgba(255,255,255,.5); border-radius:999px; padding:3px 9px;\n    box-shadow:inset 0 1px 0 rgba(255,255,255,.85), inset 0 -6px 10px rgba(127,176,232,.30), 0 3px 10px rgba(2,6,16,.3);\n  }\n  .chip.blue { background:linear-gradient(160deg, rgba(150,240,226,.95), rgba(79,216,200,.85)); }\n  .eq { display:none; align-items:flex-end; gap:2.5px; height:14px; margin-left:2px; }\n  .eq.on { display:inline-flex; }\n  .eq i { width:3.5px; background:var(--accent); border-radius:2px; animation:eqb 0.9s ease-in-out infinite; }\n  .eq i:nth-child(2) { animation-delay:.22s; } .eq i:nth-child(3) { animation-delay:.45s; } .eq i:nth-child(4) { animation-delay:.12s; }\n  @keyframes eqb { 0%,100% { height:5px; } 50% { height:14px; } }\n  #title { font-size:clamp(24px, 4.6vw, 36px); font-weight:800; line-height:1.22; margin-top:8px;\n    letter-spacing:.01em; overflow-wrap:break-word; min-width:0; }\n  #artist { font-size:clamp(15px, 2.6vw, 19px); color:rgba(238,244,253,.85); margin-top:3px; }\n  #work { font-size:12.5px; color:var(--sky); margin-top:3px; }\n  #comment { font-size:12px; color:var(--ice-dim); margin-top:2px;\n    display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }\n  .metaRow { display:flex; gap:8px; flex-wrap:wrap; margin-top:12px; }\n  .metaChip {\n    font-size:11px; letter-spacing:.08em; color:rgba(238,244,253,.88);\n    border:1px solid rgba(255,255,255,.24);\n    background:linear-gradient(160deg, rgba(255,255,255,.13), rgba(255,255,255,.04));\n    box-shadow:inset 0 1px 0 rgba(255,255,255,.34), 0 3px 10px rgba(2,6,16,.25);\n    border-radius:999px; padding:4px 10px; font-variant-numeric:tabular-nums;\n  }\n  .progressWrap { margin-top:auto; padding-top:16px; }\n  #waveCanvas { width:100%; height:46px; display:none; margin-bottom:9px; }\n  #waveCanvas.on { display:block; }\n  #progressBar { height:7px; background:rgba(6,11,22,.5); border-radius:4px; overflow:hidden;\n    box-shadow:inset 0 1px 3px rgba(0,0,0,.55), inset 0 -1px 0 rgba(255,255,255,.14); }\n  #progressFill { height:100%; width:0%; border-radius:4px;\n    background:linear-gradient(180deg, rgba(255,255,255,.45), rgba(255,255,255,0) 55%), linear-gradient(90deg,var(--accent-deep),var(--accent));\n    transition:width .9s linear; box-shadow:0 0 12px rgba(127,176,232,.5), inset 0 1px 0 rgba(255,255,255,.5); }\n  .times { display:flex; justify-content:space-between; margin-top:7px;\n    font-size:12px; color:var(--ice-dim); font-variant-numeric:tabular-nums; letter-spacing:.05em; }\n\n  /* idle panel */\n  #idleCard { padding:34px 22px; text-align:center; display:none; }\n  #idleCard.show { display:block; }\n  #idleCard .big { font-size:40px; opacity:.85; }\n  #idleCard .t1 { font-size:17px; font-weight:700; letter-spacing:.22em; margin-top:10px; }\n  #idleCard .t2 { font-size:12.5px; color:var(--ice-dim); margin-top:8px; line-height:1.7; }\n\n  /* NEXT card */\n  #nextCard { padding:14px 18px; display:flex; gap:16px; align-items:center;\n    opacity:0; transform:translateY(8px); transition:opacity .5s ease, transform .5s ease; }\n  #nextCard.show { opacity:1; transform:translateY(0); }\n  #nextCard .art { width:58px; height:58px; border-radius:12px; font-size:22px; }\n  #nextCard .label { color:var(--aqua); }\n  #nextTitle { font-size:18px; font-weight:700; margin-top:3px; }\n  #nextArtist { font-size:13px; color:rgba(238,244,253,.75); margin-top:1px; }\n  a.metaChip.yt { color:#ffb3b3; border-color:rgba(255,120,120,.5); text-decoration:none; cursor:pointer;\n    background:linear-gradient(160deg, rgba(255,120,120,.22), rgba(255,90,90,.07));\n    transition:transform .35s var(--spring), background-color .25s ease; }\n  @media (hover:hover) { a.metaChip.yt:hover { transform:scale(1.05); } }\n  a.metaChip.yt:active { transform:scale(.96); transition-duration:.12s; }\n  #nextDur { margin-left:auto; font-size:13px; color:var(--ice-dim); font-variant-numeric:tabular-nums; flex:0 0 auto; }\n\n  /* mixer strip */\n  #mixer { padding:16px 20px 18px; display:none; }\n  #mixer.show { display:block; }\n  #mixer .mLabel { font-size:10px; letter-spacing:.3em; color:var(--ice-faint); font-weight:700; margin-bottom:12px; }\n  .faders { display:flex; gap:22px; flex-wrap:wrap; }\n  .fader { flex:1; min-width:130px; }\n  .fader .fTop { display:flex; justify-content:space-between; font-size:11px; letter-spacing:.14em; color:rgba(238,244,253,.75); }\n  .fader .fVal { color:var(--accent); font-variant-numeric:tabular-nums; }\n  .fader .bar { height:8px; background:rgba(6,11,22,.5); border-radius:4px; margin-top:6px; overflow:hidden;\n    box-shadow:inset 0 1px 3px rgba(0,0,0,.55), inset 0 -1px 0 rgba(255,255,255,.14); }\n  .fader .fill { height:100%; width:0%; border-radius:4px;\n    background:linear-gradient(180deg, rgba(255,255,255,.45), rgba(255,255,255,0) 55%), linear-gradient(90deg,var(--accent-deep),var(--accent));\n    box-shadow:inset 0 1px 0 rgba(255,255,255,.5); transition:width .25s ease; }\n  #crossFill { background:linear-gradient(180deg, rgba(255,255,255,.45), rgba(255,255,255,0) 55%), linear-gradient(90deg,#2a9d8f,var(--aqua)); }\n\n  footer.note { margin-top:auto; text-align:center; font-size:11px; color:rgba(220,233,250,.35); letter-spacing:.14em; padding-top:10px; }\n\n  @media (max-width:640px) {\n    #nowCard { flex-direction:column; }\n    .art { width:112px; height:112px; font-size:40px; }\n    .stage { padding:20px 14px 30px; }\n  }\n\n  @media (prefers-reduced-motion: reduce) {\n    *, *::before, *::after { animation-duration:.01ms !important; animation-iteration-count:1 !important; transition-duration:.01ms !important; }\n  }\n\n  /* OBS transparent mode: ?transparent=1 */\n  body.transparent { background:transparent; min-height:0; }\n  body.transparent .glass {\n    background:linear-gradient(160deg, rgba(16,26,48,.62), rgba(10,17,32,.48) 55%, rgba(10,17,32,.40));\n  }\n  body.transparent::before, body.transparent .orb { display:none; }\n  body.transparent .stage { max-width:none; margin:0; padding:18px; min-height:0; justify-content:flex-end; }\n  body.transparent header.top, body.transparent footer.note, body.transparent #idleCard, body.transparent #roomBar { display:none !important; }\n\n  /* cue markers on progress bar (waveform が無い時) */\n  #progressBar { position:relative; overflow:visible; }\n  .cueTick { position:absolute; top:50%; transform:translate(-50%,-50%); width:2px; height:11px; border-radius:2px; background:rgba(238,244,253,.85); pointer-events:none; }\n  .cueTick.hot { width:9px; height:9px; border-radius:50%; background:#39d98a; box-shadow:0 0 0 1.5px rgba(10,17,32,.55); }\n</style>\n<style>\n  /* redesign layer (2026-12-10): chip/badge/panel-rim texture unification only.\n     IDs, JS, waveform, cue markers, mixer and transparent mode untouched.\n     No new backdrop-filter rules (stays on the .glass panel rule only). */\n  .glass { border-radius:24px;\n    box-shadow:\n      inset 0 1px 0 rgba(255,255,255,.55),\n      inset 0 -1px 0 rgba(255,255,255,.08),\n      inset 1px 0 0 rgba(255,255,255,.11),\n      inset -1px 0 0 rgba(255,255,255,.05),\n      inset 0 0 0 1px rgba(143,208,255,.08),\n      0 20px 54px rgba(2,6,16,.58); }\n  .live { box-shadow:inset 0 1px 0 rgba(255,255,255,.5), inset 0 -6px 12px rgba(255,93,93,.10), 0 4px 14px rgba(2,6,16,.35); }\n  .roomChip { box-shadow:inset 0 1px 0 rgba(255,255,255,.5), inset 0 -6px 12px rgba(255,255,255,.05), 0 5px 16px rgba(2,6,16,.35); }\n  .metaChip { box-shadow:inset 0 1px 0 rgba(255,255,255,.45), inset 0 -5px 10px rgba(255,255,255,.04), 0 3px 10px rgba(2,6,16,.25); }\n  .label { display:inline-flex; align-items:center; gap:8px; }\n  .label::before { content:\"\"; width:16px; height:2px; border-radius:2px;\n    background:linear-gradient(90deg, var(--accent), rgba(127,176,232,.15)); }\n  #nextCard .label::before { background:linear-gradient(90deg, var(--aqua), rgba(79,216,200,.15)); }\n  #title { letter-spacing:-.01em; }\n  .art { border-radius:18px; outline-color:rgba(255,255,255,.26);\n    box-shadow:0 12px 32px rgba(2,6,16,.52), inset 0 1px 0 rgba(255,255,255,.45); }\n  #progressBar { height:8px; border-radius:999px; }\n  #progressFill { border-radius:999px;\n    background:linear-gradient(180deg, rgba(255,255,255,.55), rgba(255,255,255,0) 55%), linear-gradient(90deg,var(--accent-deep),var(--accent));\n    box-shadow:0 0 14px rgba(127,176,232,.55), inset 0 1px 0 rgba(255,255,255,.6); }\n  .fader .bar { border-radius:999px; }\n  .fader .fill { border-radius:999px; }\n</style>\n<style>\n  /* VS header (B2B/F2F) */\n  #vsBar { display:none; align-items:center; gap:8px; flex-wrap:wrap; }\n  #vsBar.show { display:flex; }\n  #vsBar .rbLabel { font-size:10px; letter-spacing:.28em; color:var(--ice-faint); font-weight:700; margin-right:2px; }\n  #vsChips { display:inline-flex; align-items:center; gap:8px; flex-wrap:wrap; }\n  .vsChip { cursor:default; }\n  .vsSep { font-size:11px; font-weight:800; letter-spacing:.14em; color:var(--ice-faint); }\n\n  /* Beat Link Trigger style: ?style=beatlink */\n  #blWrap { display:none; }\n  body.beatlink { background:#05070a; }\n  body.beatlink::before, body.beatlink .orb { display:none; }\n  body.beatlink .stage { max-width:1280px; }\n  body.beatlink #nowCard, body.beatlink #nextCard, body.beatlink #mixer,\n  body.beatlink #idleCard, body.beatlink #vsBar { display:none !important; }\n  body.beatlink #blWrap { display:block; }\n  .blGroup { margin-bottom:16px; }\n  .blGroupHead { font-family:ui-monospace,\"SF Mono\",Menlo,Consolas,monospace;\n    font-size:13px; font-weight:700; letter-spacing:.22em; color:#22d3ee;\n    border-bottom:1px solid #1d2a33; padding-bottom:6px; margin-bottom:10px; }\n  .blGrid { display:grid; gap:12px;\n    grid-template-columns:repeat(var(--blCols,2), minmax(0,1fr)); }\n  @media (max-width:720px) { .blGrid { grid-template-columns:minmax(0,1fr); } }\n  .blPanel { background:#0b0f14; border:1px solid #1d2a33; border-radius:8px;\n    padding:12px 14px; font-family:ui-monospace,\"SF Mono\",Menlo,Consolas,monospace;\n    color:#c9d6e2; min-width:0; }\n  .blPanel.onair { border-color:#f43f5e; box-shadow:0 0 0 1px rgba(244,63,94,.55), 0 0 18px rgba(244,63,94,.18); }\n  body.transparent .blPanel { background:rgba(5,8,12,.74); }\n  .blTop { display:flex; align-items:center; gap:10px; }\n  .blDeckNo { font-size:30px; font-weight:800; line-height:1; color:#22d3ee; }\n  .blPanel.onair .blDeckNo { color:#fb7185; }\n  .blBadges { display:flex; gap:6px; align-items:center; flex-wrap:wrap; }\n  .blOnAir { display:none; font-size:10px; font-weight:800; letter-spacing:.16em;\n    color:#fff; background:#e11d48; border-radius:3px; padding:3px 7px; }\n  .blPanel.onair .blOnAir { display:inline-block; }\n  .blState { font-size:11px; font-weight:700; letter-spacing:.14em; color:#64748b; }\n  .blState.playing { color:#34d399; }\n  .blBpmKey { margin-left:auto; text-align:right; font-size:12px; color:#94a3b8;\n    letter-spacing:.08em; white-space:nowrap; }\n  .blBpmKey b { font-size:19px; color:#e2e8f0; font-weight:800; }\n  .blTitle { font-family:\"Hiragino Kaku Gothic ProN\",\"Yu Gothic\",\"Noto Sans JP\",sans-serif;\n    font-size:17px; font-weight:800; color:#f1f5f9; margin-top:8px;\n    white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }\n  .blArtist { font-size:12.5px; color:#94a3b8; margin-top:2px;\n    white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }\n  .blWave { width:100%; height:54px; display:block; margin-top:10px;\n    background:#070b10; border:1px solid #16202a; border-radius:4px; }\n  .blBeat { display:flex; gap:5px; margin-top:9px; }\n  .blBeatBox { flex:1; height:11px; background:#131c26; border:1px solid #1d2a33;\n    border-radius:2px; overflow:hidden; }\n  .blBeatFill { height:100%; width:0%; background:#22d3ee; }\n  .blBeatBox.down .blBeatFill { background:#34d399; }\n  .blTimes { display:flex; justify-content:space-between; margin-top:8px;\n    font-size:13px; color:#c9d6e2; font-variant-numeric:tabular-nums; }\n  .blTimes .rem { color:#fb7185; }\n  .blFader { display:none; align-items:center; gap:8px; margin-top:8px;\n    font-size:10px; letter-spacing:.16em; color:#64748b; }\n  .blFader.show { display:flex; }\n  .blFader .bar { flex:1; height:7px; background:#131c26; border-radius:2px; overflow:hidden; }\n  .blFader .fill { height:100%; width:0%; background:linear-gradient(90deg,#0e7490,#22d3ee); }\n  .blStandby { font-family:ui-monospace,\"SF Mono\",Menlo,Consolas,monospace;\n    text-align:center; color:#64748b; letter-spacing:.24em; font-size:14px;\n    border:1px solid #1d2a33; border-radius:8px; padding:42px 18px; background:#0b0f14; }\n  body.transparent .blStandby { background:rgba(5,8,12,.74); }\n</style>\n</head>\n<body>\n<div class=\"orb a\"></div><div class=\"orb b\"></div>\n<div class=\"stage\">\n\n  <header class=\"top\">\n    <div class=\"brand\"><b>REKORDBOX</b> RELAY</div>\n    <span id=\"liveBadge\" class=\"live off\"><span class=\"dot\"></span><span id=\"liveText\">STANDBY</span></span>\n    <div class=\"spacer\"></div>\n    <div id=\"conn\" class=\"conn\">接続中…</div>\n    <div id=\"clock\" class=\"clock\"></div>\n  </header>\n\n  <div id=\"roomBar\"><span class=\"rbLabel\">DJ</span></div>\n  <div id=\"vsBar\"><span class=\"rbLabel\">VS</span><span id=\"vsChips\"></span></div>\n  <div id=\"blWrap\"></div>\n\n  <div id=\"nowCard\" class=\"glass\">\n    <div class=\"art\"><span>♪</span><img id=\"artImg\" alt=\"\"></div>\n    <div class=\"nowBody\">\n      <div class=\"labelRow\">\n        <div class=\"label\">NOW PLAYING</div>\n        <span id=\"deckChip\" class=\"chip\">DECK 1</span>\n        <span class=\"eq\" id=\"eqIcon\"><i></i><i></i><i></i><i></i></span>\n      </div>\n      <div id=\"title\">—</div>\n      <div id=\"artist\"></div>\n      <div id=\"work\"></div>\n      <div id=\"comment\"></div>\n      <div class=\"metaRow\">\n        <span class=\"metaChip\" id=\"bpmChip\">BPM —</span>\n        <span class=\"metaChip\" id=\"stateChip\">—</span>\n        <a class=\"metaChip yt\" id=\"ytLink\" href=\"#\" target=\"_blank\" rel=\"noopener\" style=\"display:none\">▶ MV</a>\n        <a class=\"metaChip yt\" id=\"amvLink\" href=\"#\" target=\"_blank\" rel=\"noopener\" style=\"display:none\">▶ AMV</a>\n      </div>\n      <div class=\"progressWrap\">\n        <canvas id=\"waveCanvas\" width=\"720\" height=\"46\"></canvas>\n        <div id=\"progressBar\"><div id=\"progressFill\"></div></div>\n        <div class=\"times\"><span id=\"elapsed\">0:00</span><span id=\"remain\">-0:00</span></div>\n      </div>\n    </div>\n  </div>\n\n  <div id=\"idleCard\" class=\"glass\">\n    <div class=\"big\">♪</div>\n    <div class=\"t1\">待 機 中</div>\n    <div class=\"t2\">Rekordbox からの受信を待っています。<br>Mac 側でエージェントを起動すると、再生中の曲がここに表示されます。</div>\n  </div>\n\n  <div id=\"nextCard\" class=\"glass\">\n    <div class=\"art\"><span>»</span><img id=\"nextArtImg\" alt=\"\"></div>\n    <div style=\"flex:1; min-width:0;\">\n      <div class=\"label\" id=\"nextLabel\">NEXT</div>\n      <div id=\"nextTitle\">—</div>\n      <div id=\"nextArtist\"></div>\n    </div>\n    <div id=\"nextDur\"></div>\n    <a class=\"metaChip yt\" id=\"nextYt\" href=\"#\" target=\"_blank\" rel=\"noopener\" style=\"display:none\">▶ MV</a>\n    <a class=\"metaChip yt\" id=\"nextAmv\" href=\"#\" target=\"_blank\" rel=\"noopener\" style=\"display:none\">▶ AMV</a>\n  </div>\n\n  <div id=\"mixer\" class=\"glass\">\n    <div class=\"mLabel\">MIXER</div>\n    <div class=\"faders\">\n      <div class=\"fader\"><div class=\"fTop\"><span>CH1</span><span class=\"fVal\" id=\"ch1Val\"></span></div><div class=\"bar\"><div id=\"ch1Fill\" class=\"fill\"></div></div></div>\n      <div class=\"fader\" id=\"ch3Wrap\" style=\"display:none\"><div class=\"fTop\"><span>CH3</span><span class=\"fVal\" id=\"ch3Val\"></span></div><div class=\"bar\"><div id=\"ch3Fill\" class=\"fill\"></div></div></div>\n      <div class=\"fader\"><div class=\"fTop\"><span>CROSS</span><span class=\"fVal\" id=\"crossVal\"></span></div><div class=\"bar\"><div id=\"crossFill\" class=\"fill\"></div></div></div>\n      <div class=\"fader\" id=\"ch4Wrap\" style=\"display:none\"><div class=\"fTop\"><span>CH4</span><span class=\"fVal\" id=\"ch4Val\"></span></div><div class=\"bar\"><div id=\"ch4Fill\" class=\"fill\"></div></div></div>\n      <div class=\"fader\"><div class=\"fTop\"><span>CH2</span><span class=\"fVal\" id=\"ch2Val\"></span></div><div class=\"bar\"><div id=\"ch2Fill\" class=\"fill\"></div></div></div>\n    </div>\n  </div>\n\n  <footer class=\"note\" id=\"footNote\">NOW PLAYING RELAY</footer>\n</div>\n\n<script>\n  const el = id => document.getElementById(id);\n  const params = new URLSearchParams(location.search);\n  if (params.has('transparent')) document.body.classList.add('transparent');\n  const beatlink = params.get('style') === 'beatlink';\n  if (beatlink) document.body.classList.add('beatlink');\n  const nowCard = el('nowCard'), nextCard = el('nextCard'), idleCard = el('idleCard'), mixer = el('mixer');\n\n  /* ---- DJルーム (複数DJ対応) ---- */\n  let pinnedRoom = params.get('room') || null;   // URLで固定された部屋 (null = 自動)\n  let currentRoom = pinnedRoom || 'main';        // 現在表示中の部屋\n  let roomsCache = [];\n  function roomQuery() { return '?room=' + encodeURIComponent(currentRoom); }\n  function renderRooms() {\n    const bar = el('roomBar');\n    const names = new Set(roomsCache.map(r => r.name));\n    names.add('main'); if (pinnedRoom) names.add(pinnedRoom); names.add(currentRoom);\n    if (names.size <= 1 && !pinnedRoom) { bar.classList.remove('show'); return; }\n    bar.classList.add('show');\n    let html = '<span class=\"rbLabel\">DJ</span>';\n    html += '<button class=\"roomChip' + (!pinnedRoom ? ' active' : '') + '\" data-room=\"\">AUTO</button>';\n    for (const name of [...names].sort()) {\n      const info = roomsCache.find(r => r.name === name);\n      const live = info && info.live && (Date.now() / 1000 - info.updated_at < 20);\n      html += '<button class=\"roomChip' + (pinnedRoom === name ? ' active' : '') + (live ? ' live' : '') +\n              '\" data-room=\"' + name + '\"><span class=\"rdot\"></span>' + name + '</button>';\n    }\n    bar.innerHTML = html;\n    bar.querySelectorAll('.roomChip').forEach(ch => ch.addEventListener('click', () => {\n      const r = ch.getAttribute('data-room');\n      pinnedRoom = r || null;\n      const q = new URLSearchParams(location.search);\n      if (pinnedRoom) q.set('room', pinnedRoom); else q.delete('room');\n      history.replaceState(null, '', location.pathname + (q.toString() ? '?' + q.toString() : ''));\n      if (pinnedRoom) currentRoom = pinnedRoom;\n      lastNow = ''; lastNext = '';\n      renderRooms(); tick();\n    }));\n    el('footNote').textContent = 'DJ ' + currentRoom + ' — NOW PLAYING RELAY';\n  }\n  async function refreshRooms() {\n    try {\n      const r = await fetch('/rooms', { cache: 'no-store' });\n      roomsCache = await r.json();\n      if (!pinnedRoom) {\n        const now = Date.now() / 1000;\n        const fresh = roomsCache.filter(x => now - x.updated_at < 20);\n        const live = fresh.filter(x => x.live);\n        const pick = (live[0] || fresh[0] || null);\n        if (pick) currentRoom = pick.name;\n      }\n      renderRooms();\n    } catch (e) { /* 次回に再試行 */ }\n  }\n  let lastNow = '', lastNext = '';\n  /* ポーリング節約 (2026-12-17): ライブ中は従来通り400ms、待機中は間隔を伸ばし、\n     タブ非表示時は止める。429/通信エラー時は指数バックオフ (上限30秒)。 */\n  let pollMode = 'standby', pollBackoff = 0, tickBusy = false;\n  let posBase = null, posAt = 0, durSec = null, isPlaying = false, posRate = 1;\n  let waveData = null, waveCues = null, waveKey = '', waveColor = null;\n  const artCache = {};\n  function artFor(deck, key) {\n    if (deck.artwork_data) { artCache[key] = deck.artwork_data; return deck.artwork_data; }\n    return artCache[key] || deck.artwork || null;\n  }\n  function drawWave(p) {\n    const cv = el('waveCanvas');\n    if ((!waveData || !waveData.length) && (!waveColor || !waveColor.length) || !durSec) {\n      cv.classList.remove('on'); el('progressBar').style.display = ''; return;\n    }\n    cv.classList.add('on');\n    el('progressBar').style.display = 'none';\n    const ctx = cv.getContext('2d');\n    const W = cv.width, H = cv.height;\n    const n = (waveColor && waveColor.length) ? waveColor.length : waveData.length;\n    ctx.clearRect(0, 0, W, H);\n    const playedX = Math.min(W, Math.max(0, p / durSec * W));\n    const bw = W / n;\n    for (let i = 0; i < n; i++) {\n      const wc = (waveColor && waveColor[i]) ? waveColor[i] : null;\n      const hv = wc ? wc[0] : waveData[i];\n      const h = Math.max(1.5, hv / 31 * (H - 10));\n      const x = i * bw;\n      const played = (x + bw / 2) <= playedX;\n      if (wc) {\n        ctx.fillStyle = 'rgba(' + wc[1] + ',' + wc[2] + ',' + wc[3] + ',' +\n          (played ? '1' : '.38') + ')';\n      } else {\n        ctx.fillStyle = played ? '#7fb0e8' : 'rgba(220,233,250,.30)';\n      }\n      ctx.fillRect(x, (H - h) / 2 + 3, Math.max(1, bw - 0.6), h);\n    }\n    if (waveCues) {\n      for (const c of waveCues) {\n        const isObj = c && typeof c === 'object';\n        const t = isObj ? c.t : c;\n        if (t === null || t === undefined || !durSec) continue;\n        const x = t / durSec * W;\n        if (x < 0 || x > W) continue;\n        if (isObj && c.loop && c.loop > t) {\n          ctx.globalAlpha = 0.16;\n          ctx.fillStyle = c.c || '#7fb0e8';\n          ctx.fillRect(x, 0, Math.min(W, c.loop / durSec * W) - x, H);\n          ctx.globalAlpha = 1;\n        }\n        if (isObj && c.k === 'hot') {\n          const col = c.c || '#39d98a';\n          ctx.fillStyle = col;\n          ctx.fillRect(x - 1, 11, 2, H - 11);\n          ctx.fillRect(x - 6, 0, 12, 11);\n          ctx.fillStyle = '#0a1120';\n          ctx.font = 'bold 8px sans-serif';\n          ctx.textAlign = 'center';\n          const li = Math.min(7, Math.max(0, (c.n || 1) - 1));\n          ctx.fillText('ABCDEFGH'[li], x, 8.5);\n        } else {\n          ctx.fillStyle = 'rgba(238,244,253,.85)';\n          ctx.fillRect(x - 0.75, H - 9, 1.5, 9);\n        }\n      }\n    }\n    ctx.fillStyle = 'rgba(255,255,255,.9)';\n    ctx.fillRect(playedX - 1, 0, 2, H);\n  }\n\n  // 長い曲名が切れないよう、最大2行に収まるまでフォントを自動で縮小する\n  function fitTitle() {\n    const t = el('title');\n    if (!t) return;\n    let size = Math.min(window.innerWidth * 0.046, 36);\n    if (size < 20) size = 20;\n    t.style.fontSize = size + 'px';\n    while (t.clientHeight > size * 1.22 * 2 + 4 && size > 15) {\n      size -= 1;\n      t.style.fontSize = size + 'px';\n    }\n  }\n  window.addEventListener('resize', fitTitle);\n\n  function renderCueTicks(deck) {\n    const bar = el('progressBar');\n    if (!bar) return;\n    bar.querySelectorAll('.cueTick').forEach(n => n.remove());\n    if (!deck || !deck.cues || !deck.duration_sec) return;\n    for (const c of deck.cues) {\n      const isObj = c && typeof c === 'object';\n      const t = isObj ? c.t : c;\n      if (t === null || t === undefined) continue;\n      const sp = document.createElement('span');\n      const hot = isObj && c.k === 'hot';\n      sp.className = 'cueTick' + (hot ? ' hot' : '');\n      sp.style.left = (t / deck.duration_sec * 100) + '%';\n      if (hot && c.c) sp.style.background = c.c;\n      bar.appendChild(sp);\n    }\n  }\n\n  function fmt(sec) {\n    if (sec === null || sec === undefined || isNaN(sec)) return '--:--';\n    sec = Math.max(0, Math.round(sec));\n    return Math.floor(sec / 60) + ':' + String(sec % 60).padStart(2, '0');\n  }\n  function setFill(id, valId, v) {\n    if (v === null || v === undefined) { el(valId).textContent = ''; return; }\n    el(id).style.width = (v / 127 * 100) + '%';\n    el(valId).textContent = Math.round(v / 127 * 100) + '%';\n  }\n  function setArt(img, url) {\n    if (url) {\n      if (img.getAttribute('src') !== url) img.src = url;\n      img.style.display = 'block';\n    } else img.style.display = 'none';\n  }\n  function drawProgress() {\n    if (posBase === null || !durSec) return;\n    let p = posBase + (isPlaying ? posRate * (Date.now() - posAt) / 1000 : 0);\n    if (p > durSec) p = durSec;\n    el('progressFill').style.width = (p / durSec * 100) + '%';\n    el('elapsed').textContent = fmt(p);\n    el('remain').textContent = '-' + fmt(durSec - p);\n    drawWave(p);\n  }\n  setInterval(drawProgress, 100);\n\n  function clock() {\n    const d = new Date();\n    el('clock').textContent = d.toLocaleTimeString('ja-JP', { hour: '2-digit', minute: '2-digit', second: '2-digit' });\n  }\n  setInterval(clock, 1000); clock();\n\n  /* ---- VS ヘッダー (B2B/F2F) ---- */\n  let vsSig = '';\n  function renderVs(s) {\n    const bar = el('vsBar');\n    const names = (s.vs && Array.isArray(s.vs.names)) ? s.vs.names : [];\n    if (names.length < 2) {\n      if (vsSig !== '') { vsSig = ''; bar.classList.remove('show'); }\n      return;\n    }\n    const active = (s.vs && s.vs.active) || s.on_air_dj || null;\n    const sig = names.join('\\u0001') + '|' + (active || '');\n    if (sig === vsSig) return;\n    vsSig = sig;\n    const wrap = el('vsChips');\n    wrap.textContent = '';\n    names.forEach((name, i) => {\n      if (i > 0) {\n        const sep = document.createElement('span');\n        sep.className = 'vsSep'; sep.textContent = 'vs';\n        wrap.appendChild(sep);\n      }\n      const chip = document.createElement('span');\n      chip.className = 'roomChip vsChip' + (name === active ? ' active' : '');\n      const dot = document.createElement('span'); dot.className = 'rdot';\n      chip.appendChild(dot);\n      chip.appendChild(document.createTextNode(String(name)));\n      wrap.appendChild(chip);\n    });\n    bar.classList.add('show');\n  }\n\n  /* ---- Beat Link Trigger 風表示 (?style=beatlink) ---- */\n  let blSig = '';\n  const blPanels = new Map();\n  function blGroups(s) {\n    if (Array.isArray(s.source_decks) && s.source_decks.length) {\n      return s.source_decks.map(g => ({\n        id: String(g.source_id || ''),\n        dj: g.current_dj || g.dj_name || g.source_id || '',\n        decks: g.decks || {}, onAir: g.on_air, faders: g.faders || {},\n        isWinner: s.on_air_source != null && String(g.source_id) === String(s.on_air_source),\n      }));\n    }\n    return [{\n      id: String(s.on_air_source || ''), dj: s.on_air_dj || currentRoom,\n      decks: s.decks || {}, onAir: s.on_air, faders: s.faders || {}, isWinner: true,\n    }];\n  }\n  function blDeckNos(decks) {\n    return Object.keys(decks || {}).filter(k => /^[1-4]$/.test(k)).sort();\n  }\n  function blBuild(groups) {\n    const wrap = el('blWrap');\n    wrap.textContent = '';\n    blPanels.clear();\n    const total = groups.reduce((n, g) => n + blDeckNos(g.decks).length, 0);\n    if (!total) {\n      const d = document.createElement('div');\n      d.className = 'blStandby';\n      d.textContent = 'STANDBY — REKORDBOX からの受信を待っています';\n      wrap.appendChild(d);\n      return;\n    }\n    for (const g of groups) {\n      const nos = blDeckNos(g.decks);\n      if (!nos.length) continue;\n      const group = document.createElement('div');\n      group.className = 'blGroup';\n      const head = document.createElement('div');\n      head.className = 'blGroupHead';\n      head.textContent = 'DJ ' + g.dj;\n      group.appendChild(head);\n      const grid = document.createElement('div');\n      grid.className = 'blGrid';\n      grid.style.setProperty('--blCols', nos.length === 1 ? '1' : '2');\n      group.appendChild(grid);\n      for (const no of nos) {\n        const panel = document.createElement('div');\n        panel.className = 'blPanel';\n        const top = document.createElement('div'); top.className = 'blTop';\n        const deckNo = document.createElement('div');\n        deckNo.className = 'blDeckNo'; deckNo.textContent = no;\n        const badges = document.createElement('div'); badges.className = 'blBadges';\n        const onAir = document.createElement('span');\n        onAir.className = 'blOnAir'; onAir.textContent = 'ON AIR';\n        const state = document.createElement('span'); state.className = 'blState';\n        badges.appendChild(onAir); badges.appendChild(state);\n        const bpmKey = document.createElement('div'); bpmKey.className = 'blBpmKey';\n        top.appendChild(deckNo); top.appendChild(badges); top.appendChild(bpmKey);\n        const title = document.createElement('div'); title.className = 'blTitle';\n        const artist = document.createElement('div'); artist.className = 'blArtist';\n        const wave = document.createElement('canvas');\n        wave.className = 'blWave'; wave.width = 640; wave.height = 54;\n        const beat = document.createElement('div'); beat.className = 'blBeat';\n        const beatFills = [];\n        for (let i = 0; i < 4; i++) {\n          const box = document.createElement('div');\n          box.className = 'blBeatBox' + (i === 0 ? ' down' : '');\n          const fill = document.createElement('div'); fill.className = 'blBeatFill';\n          box.appendChild(fill); beat.appendChild(box); beatFills.push(fill);\n        }\n        const times = document.createElement('div'); times.className = 'blTimes';\n        const elapsed = document.createElement('span');\n        const remain = document.createElement('span'); remain.className = 'rem';\n        times.appendChild(elapsed); times.appendChild(remain);\n        const fader = document.createElement('div'); fader.className = 'blFader';\n        const fLabel = document.createElement('span'); fLabel.textContent = 'CH' + no;\n        const fBar = document.createElement('div'); fBar.className = 'bar';\n        const fFill = document.createElement('div'); fFill.className = 'fill';\n        fBar.appendChild(fFill); fader.appendChild(fLabel); fader.appendChild(fBar);\n        panel.appendChild(top); panel.appendChild(title); panel.appendChild(artist);\n        panel.appendChild(wave); panel.appendChild(beat); panel.appendChild(times);\n        panel.appendChild(fader);\n        grid.appendChild(panel);\n        blPanels.set(g.id + ':' + no, {\n          deck: null, posBase: null, posAtMs: 0, rate: 1,\n          playing: false, dur: null, bpm: null,\n          els: { panel, state, bpmKey, title, artist, wave, beatFills, elapsed, remain, fader, fFill },\n        });\n      }\n      wrap.appendChild(group);\n    }\n  }\n  function blEstPos(p) {\n    if (p.posBase == null) return null;\n    let pos = p.posBase + (p.playing ? (p.rate || 1) * (Date.now() - p.posAtMs) / 1000 : 0);\n    if (p.dur) pos = Math.min(pos, p.dur);\n    return Math.max(0, pos);\n  }\n  function blDrawWave(p, pos) {\n    const cv = p.els.wave, ctx = cv.getContext('2d');\n    const W = cv.width, H = cv.height;\n    ctx.clearRect(0, 0, W, H);\n    const deck = p.deck || {};\n    const data = deck.waveform;\n    const color = deck.wave_color;\n    const dur = p.dur;\n    const playedX = (pos != null && dur) ? Math.min(W, pos / dur * W) : 0;\n    if ((color && color.length) || (data && data.length)) {\n      const n = (color && color.length) ? color.length : data.length, bw = W / n;\n      for (let i = 0; i < n; i++) {\n        const wc = (color && color[i]) ? color[i] : null;\n        const hv = wc ? wc[0] : data[i];\n        const h = Math.max(1.5, hv / 31 * (H - 12));\n        const x = i * bw;\n        const played = (x + bw / 2) <= playedX;\n        if (wc) {\n          ctx.fillStyle = 'rgba(' + wc[1] + ',' + wc[2] + ',' + wc[3] + ',' +\n            (played ? '1' : '.38') + ')';\n        } else {\n          ctx.fillStyle = played ? '#22d3ee' : 'rgba(148,163,184,.38)';\n        }\n        ctx.fillRect(x, (H - h) / 2 + 4, Math.max(1, bw - 0.6), h);\n      }\n    } else if (dur) {\n      ctx.fillStyle = 'rgba(148,163,184,.25)';\n      ctx.fillRect(0, H / 2 - 1, W, 2);\n      ctx.fillStyle = '#22d3ee';\n      ctx.fillRect(0, H / 2 - 1, playedX, 2);\n    }\n    if (deck.cues && dur) {\n      for (const c of deck.cues) {\n        const isObj = c && typeof c === 'object';\n        const t = isObj ? c.t : c;\n        if (t == null) continue;\n        const x = t / dur * W;\n        if (x < 0 || x > W) continue;\n        if (isObj && c.k === 'hot') {\n          ctx.fillStyle = c.c || '#34d399';\n          ctx.fillRect(x - 1, 9, 2, H - 9);\n          ctx.fillRect(x - 6, 0, 12, 9);\n          ctx.fillStyle = '#05070a';\n          ctx.font = 'bold 7px sans-serif'; ctx.textAlign = 'center';\n          const li = Math.min(7, Math.max(0, (c.n || 1) - 1));\n          ctx.fillText('ABCDEFGH'[li], x, 7);\n        } else {\n          ctx.fillStyle = 'rgba(226,232,240,.85)';\n          ctx.fillRect(x - 0.75, H - 8, 1.5, 8);\n        }\n      }\n    }\n    if (pos != null && dur) {\n      ctx.fillStyle = 'rgba(255,255,255,.95)';\n      ctx.fillRect(playedX - 1, 0, 2, H);\n    }\n  }\n  function blAnimate() {\n    if (!beatlink) return;\n    for (const p of blPanels.values()) {\n      const pos = blEstPos(p);\n      p.els.elapsed.textContent = pos != null ? fmt(pos) : '--:--';\n      p.els.remain.textContent = (pos != null && p.dur) ? '-' + fmt(p.dur - pos) : '--:--';\n      let idx = -1, phase = 0;\n      const grid = p.deck && p.deck.grid;\n      if (pos != null && grid && grid.bpm) {\n        // グリッド (PQTZ) 基準: 位置は曲内秒なので原曲BPMで割るのが正しい\n        const beats = (pos - (grid.first_beat || 0)) * grid.bpm / 60;\n        idx = ((Math.floor(beats) % 4) + 4) % 4;\n        phase = beats - Math.floor(beats);\n      } else if (pos != null && p.bpm) {\n        const beats = pos * p.bpm / 60;\n        idx = Math.floor(beats) % 4;\n        phase = beats - Math.floor(beats);\n      }\n      p.els.beatFills.forEach((fill, i) => {\n        fill.style.width = idx < 0 ? '0%' : (i < idx ? '100%' : i === idx ? (phase * 100) + '%' : '0%');\n      });\n      blDrawWave(p, pos);\n    }\n  }\n  setInterval(blAnimate, 100);\n  function renderBeatlink(s) {\n    const groups = blGroups(s);\n    const sig = groups.map(g => g.id + '|' + g.dj + '|' + blDeckNos(g.decks).join(',')).join(';');\n    if (sig !== blSig) { blSig = sig; blBuild(groups); }\n    for (const g of groups) {\n      for (const no of blDeckNos(g.decks)) {\n        const p = blPanels.get(g.id + ':' + no);\n        if (!p) continue;\n        const deck = g.decks[no] || {};\n        p.deck = deck;\n        p.playing = !!(deck.title && deck.playing !== false);\n        p.dur = deck.duration_sec != null ? deck.duration_sec : null;\n        p.bpm = deck.bpm || deck.db_bpm || null;\n        p.posBase = deck.position_refined_sec != null ? deck.position_refined_sec\n          : (deck.position_sec != null ? deck.position_sec : null);\n        p.rate = deck.pos_rate || 1;\n        const pa = deck.pos_at != null ? deck.pos_at * 1000 : NaN;\n        p.posAtMs = (isFinite(pa) && Math.abs(Date.now() - pa) < 120000) ? pa : Date.now();\n        const isOnAir = g.isWinner && String(g.onAir) === String(no) && !!deck.title;\n        p.els.panel.classList.toggle('onair', isOnAir);\n        p.els.state.textContent = !deck.title ? 'NO TRACK' : p.playing ? '▶ PLAYING' : '■ STOP';\n        p.els.state.classList.toggle('playing', p.playing);\n        p.els.title.textContent = deck.title || '—';\n        p.els.artist.textContent = deck.artist || '';\n        p.els.bpmKey.textContent = '';\n        const bpmB = document.createElement('b');\n        bpmB.textContent = p.bpm ? Number(p.bpm).toFixed(1) : '--.-';\n        p.els.bpmKey.appendChild(bpmB);\n        p.els.bpmKey.appendChild(document.createTextNode(' BPM  KEY ' + (deck.key || '--')));\n        const fv = g.faders ? g.faders['ch' + no] : null;\n        if (fv != null) {\n          p.els.fader.classList.add('show');\n          p.els.fFill.style.width = (fv / 127 * 100) + '%';\n        } else {\n          p.els.fader.classList.remove('show');\n        }\n      }\n    }\n    blAnimate();\n  }\n\n  async function tick() {\n    if (tickBusy) return;\n    tickBusy = true;\n    try {\n      const r = await fetch('/api' + roomQuery(), { cache: 'no-store' });\n      if (!r.ok) throw new Error('http ' + r.status);\n      const s = await r.json();\n      pollBackoff = 0;\n      el('conn').textContent = '接続OK';\n      renderVs(s);\n      if (beatlink) renderBeatlink(s);\n      const deck = s.on_air ? (s.decks || {})[s.on_air] : null;\n      const live = s.status === 'ok' && deck && deck.title;\n      pollMode = live ? (deck.playing !== false ? 'playing' : 'live') : 'standby';\n      const badge = el('liveBadge');\n      if (live) {\n        badge.classList.remove('off');\n        el('liveText').textContent = 'ON AIR';\n        const key = deck.title + '|' + (deck.artist || '');\n        if (key !== lastNow) {\n          lastNow = key;\n          el('title').textContent = deck.title;\n          el('artist').textContent = deck.artist || '';\n          fitTitle();\n          renderCueTicks(deck);\n        }\n        el('work').textContent = deck.work || deck.album || '';\n        el('comment').textContent = deck.comment || '';\n        setArt(el('artImg'), artFor(deck, key));\n        if ((deck.waveform && deck.waveform.length) ||\n            (deck.wave_color && deck.wave_color.length)) {\n          waveData = deck.waveform || null;\n          waveColor = deck.wave_color || null;\n          waveCues = deck.cues || null; waveKey = key;\n        } else if (key !== waveKey) {\n          waveData = null; waveColor = null; waveCues = null; waveKey = key;\n        }\n        const djLabel = s.on_air_dj || (s.vs && s.vs.active) || null;\n        const vsActive = s.vs && Array.isArray(s.vs.names) && s.vs.names.length >= 2;\n        el('deckChip').textContent = (djLabel && (vsActive || djLabel !== currentRoom))\n          ? djLabel + ' · DECK ' + s.on_air\n          : 'DECK ' + s.on_air;\n        el('bpmChip').textContent = deck.bpm ? 'BPM ' + deck.bpm : 'BPM —';\n        isPlaying = deck.playing !== false;\n        el('stateChip').textContent = isPlaying ? 'PLAYING' : 'STOP';\n        const yt = el('ytLink');\n        if (deck.youtube_url) { yt.href = deck.youtube_url; yt.style.display = ''; }\n        else yt.style.display = 'none';\n        const av = el('amvLink');\n        if (deck.youtube_amv_url) { av.href = deck.youtube_amv_url; av.style.display = ''; }\n        else av.style.display = 'none';\n        el('eqIcon').classList.toggle('on', isPlaying);\n        posBase = (deck.position_refined_sec != null) ? deck.position_refined_sec\n          : ((deck.position_sec != null) ? deck.position_sec : null);\n        posRate = deck.pos_rate || 1;\n        durSec = (deck.duration_sec != null) ? deck.duration_sec : null;\n        // 遅延補正: 位置が読まれた時刻 (Mac側) を基準に、いまの位置まで進めて表示する\n        posAt = (deck.pos_at != null) ? deck.pos_at * 1000 : Date.now();\n        const lag = Math.max(0, (Date.now() - posAt) / 1000);\n        el('conn').textContent = '接続OK（遅延約' + lag.toFixed(1) + 's・補正中）';\n        if (durSec && posBase !== null) {\n          const p0 = Math.min(durSec, posBase + (isPlaying ? posRate * (Date.now() - posAt) / 1000 : 0));\n          el('progressFill').style.width = (p0 / durSec * 100) + '%';\n          el('elapsed').textContent = fmt(p0);\n          el('remain').textContent = '-' + fmt(durSec - p0);\n        }\n        nowCard.classList.add('show');\n        idleCard.classList.remove('show');\n      } else {\n        badge.classList.add('off');\n        el('liveText').textContent = 'STANDBY';\n        nowCard.classList.remove('show');\n        idleCard.classList.add('show');\n        posBase = null; isPlaying = false; waveData = null; waveColor = null; waveCues = null;\n      }\n      el('nextLabel').textContent = (s.next && s.next.dj_name)\n        ? 'NEXT — ' + s.next.dj_name : 'NEXT';\n      if (s.next && s.next.title) {\n        const nkey = s.next.title + '|' + (s.next.artist || '') + '|' +\n          (s.next.dj_name || '') + '|' + (s.next.source_id || '');\n        if (nkey !== lastNext) {\n          lastNext = nkey;\n          el('nextTitle').textContent = s.next.title;\n          el('nextArtist').textContent = s.next.artist || '';\n          el('nextDur').textContent = s.next.duration_sec != null ? fmt(s.next.duration_sec) : '';\n          setArt(el('nextArtImg'), artFor(s.next, nkey));\n          const nyt = el('nextYt');\n          if (s.next.youtube_url) { nyt.href = s.next.youtube_url; nyt.style.display = ''; }\n          else nyt.style.display = 'none';\n          const nav = el('nextAmv');\n          if (s.next.youtube_amv_url) { nav.href = s.next.youtube_amv_url; nav.style.display = ''; }\n          else nav.style.display = 'none';\n        }\n        nextCard.classList.add('show');\n      } else {\n        nextCard.classList.remove('show');\n      }\n      if (s.faders && (s.faders.ch1 != null || s.faders.cross != null || s.faders.ch2 != null ||\n                        s.faders.ch3 != null || s.faders.ch4 != null)) {\n        mixer.classList.add('show');\n        setFill('ch1Fill', 'ch1Val', s.faders.ch1);\n        setFill('ch2Fill', 'ch2Val', s.faders.ch2);\n        setFill('crossFill', 'crossVal', s.faders.cross);\n        el('ch3Wrap').style.display = s.faders.ch3 != null ? '' : 'none';\n        el('ch4Wrap').style.display = s.faders.ch4 != null ? '' : 'none';\n        setFill('ch3Fill', 'ch3Val', s.faders.ch3);\n        setFill('ch4Fill', 'ch4Val', s.faders.ch4);\n      } else {\n        mixer.classList.remove('show');\n      }\n    } catch (e) {\n      pollBackoff = Math.min(30000, pollBackoff ? pollBackoff * 2 : 2000);\n      el('conn').textContent = '接続エラー（再試行中）';\n    } finally {\n      tickBusy = false;\n    }\n  }\n  function nextTickDelay() {\n    if (document.hidden) return 5000;\n    if (pollBackoff) return pollBackoff;\n    return pollMode === 'playing' ? 400 : pollMode === 'live' ? 1000 : 3000;\n  }\n  async function tickLoop() {\n    if (!document.hidden) await tick();\n    setTimeout(tickLoop, nextTickDelay());\n  }\n  async function roomsLoop() {\n    if (!document.hidden) await refreshRooms();\n    setTimeout(roomsLoop, document.hidden ? 5000 : 15000);\n  }\n  document.addEventListener('visibilitychange', () => {\n    if (!document.hidden) { tick(); refreshRooms(); }\n  });\n  roomsLoop();\n  tickLoop();\n</script>\n</body>\n</html>\n";
const YT_HTML = "<!DOCTYPE html>\n<html lang=\"ja\">\n<head>\n<meta charset=\"utf-8\">\n<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n<title>NOW PLAYING — YouTube Auto</title>\n<style>\n  * { box-sizing: border-box; }\n  html, body { margin:0; padding:0; height:100%; background:#05080f; overflow:hidden;\n    font-family:\"Hiragino Kaku Gothic ProN\",\"Yu Gothic\",\"Noto Sans JP\",sans-serif; }\n  #playerWrap { position:fixed; inset:0; z-index:0; background:#000; }\n  #playerWrap iframe { width:100%; height:100%; border:0; display:block; }\n  #idle { position:fixed; inset:0; z-index:4; display:flex; flex-direction:column; gap:12px;\n    align-items:center; justify-content:center; color:#dce9fa; text-align:center; padding:24px;\n    background:radial-gradient(900px 500px at 50% 40%, #16263f, #05080f 70%); }\n  #idle .big { font-size:52px; line-height:1; color:#8fd3ff; }\n  #idle .t1 { font-size:20px; font-weight:700; letter-spacing:.18em; }\n  #idle .t2 { font-size:14px; color:rgba(220,233,250,.75); line-height:1.8; max-width:560px; }\n  #idle .room { font-size:12px; letter-spacing:.25em; color:#8fd3ff; font-weight:700; }\n  #idle .last { margin-top:6px; font-size:13px; color:rgba(220,233,250,.62); line-height:1.7; }\n  #idle .last b { color:#eef4fd; font-size:15px; }\n  #playLast { margin-top:10px; cursor:pointer; font:inherit; font-size:14px; font-weight:700;\n    color:#0a1120; background:linear-gradient(160deg,#eef4fd,#b4cdf0);\n    border:1px solid rgba(255,255,255,.55); border-radius:999px; padding:10px 20px;\n    box-shadow:0 8px 24px rgba(0,0,0,.45); }\n  #playLast.hide { display:none; }\n  #caption { position:fixed; left:0; right:0; bottom:0; z-index:5; pointer-events:none;\n    padding:34px 22px 16px; color:#eef4fd;\n    background:linear-gradient(180deg, transparent, rgba(0,0,0,.72)); }\n  #capLabel { font-size:10px; letter-spacing:.3em; color:#8fd3ff; font-weight:700; }\n  #capTitle { font-size:clamp(18px,3.4vw,30px); font-weight:800; line-height:1.25;\n    overflow-wrap:break-word; text-shadow:0 2px 10px rgba(0,0,0,.8); }\n  #capArtist { font-size:clamp(13px,2vw,17px); color:rgba(238,244,253,.85); margin-top:2px; }\n  #capNote { font-size:12px; color:#ffd28f; margin-top:4px; min-height:1em; }\n  #unmute { position:fixed; top:16px; right:16px; z-index:6; cursor:pointer;\n    font:inherit; font-size:13px; font-weight:700; color:#0a1120;\n    background:linear-gradient(160deg, rgba(238,244,253,.96), rgba(180,205,240,.88));\n    border:1px solid rgba(255,255,255,.55); border-radius:999px; padding:9px 16px;\n    box-shadow:0 8px 24px rgba(0,0,0,.45); }\n  #unmute.hide { display:none; }\n  #offsetCtl { position:fixed; right:16px; bottom:96px; z-index:6; display:flex; gap:6px;\n    align-items:center; color:#dce9fa; font-size:12px; }\n  #offsetCtl .lbl { letter-spacing:.15em; color:#8fd3ff; font-weight:700; margin-right:2px;\n    text-shadow:0 1px 6px rgba(0,0,0,.8); }\n  #offsetCtl button { cursor:pointer; font:inherit; font-size:12px; font-weight:700;\n    color:#eef4fd; background:rgba(10,17,32,.55); border:1px solid rgba(255,255,255,.35);\n    border-radius:999px; padding:5px 10px; backdrop-filter:blur(6px); }\n  #offsetVal { min-width:44px; text-align:center; font-weight:700;\n    text-shadow:0 1px 6px rgba(0,0,0,.8); }\n</style>\n</head>\n<body>\n<div id=\"playerWrap\"><div id=\"player\"></div></div>\n<div id=\"idle\">\n  <div class=\"big\">▶</div>\n  <div class=\"room\" id=\"idleRoom\">DJ —</div>\n  <div class=\"t1\" id=\"idleTitle\">Rekordbox の再生を待っています</div>\n  <div class=\"t2\" id=\"idleMsg\">Mac で Rekordbox を起動して曲を再生すると、YouTube の動画を自動で流します。</div>\n  <div class=\"last\" id=\"idleLast\"></div>\n  <button id=\"playLast\" class=\"hide\">最後の曲の動画を再生</button>\n</div>\n<button id=\"unmute\">🔇 クリックで音声ON</button>\n<div id=\"offsetCtl\">\n  <span class=\"lbl\">ずれ補正</span>\n  <button data-nudge=\"-5\">−5秒</button><button data-nudge=\"-1\">−1</button>\n  <span id=\"offsetVal\">+0秒</span>\n  <button data-nudge=\"1\">+1</button><button data-nudge=\"5\">+5秒</button>\n</div>\n<div id=\"caption\">\n  <div id=\"capLabel\">NOW PLAYING</div>\n  <div id=\"capTitle\">—</div>\n  <div id=\"capArtist\"></div>\n  <div id=\"capNote\"></div>\n</div>\n<script src=\"https://www.youtube.com/iframe_api\"></script>\n<script>\nconst el = id => document.getElementById(id);\nconst params = new URLSearchParams(location.search);\nconst apiKey = params.get('key') || null; // optional YouTube Data API v3 key\nconst pinnedRoom = params.get('room') || null;\nlet currentRoom = pinnedRoom || 'main';\n\nlet player = null, playerReady = false, unmuted = false;\nlet currentKey = '', currentVideoId = null, pendingVideoId = null;\nlet candidates = [], candidateIdx = 0, resolving = false;\nlet lastDeck = null, manualPlay = false;\n// 再生位置同期: 精密化位置 (position_refined_sec) + 経過時間×再生速度で推定する\nlet posBase = null, posAtMs = 0, posRate = 1, deckPlaying = false, syncLive = false;\nlet videoStartedAt = 0, lastSeekAt = 0, pausedBySync = false, syncDisabledForVideo = false;\nlet offsetSec = (() => {\n  const q = params.get('offset');\n  if (q !== null && isFinite(parseFloat(q))) return parseFloat(q);\n  const v = parseFloat(localStorage.getItem('ytOffset') || '0');\n  return isFinite(v) ? v : 0;\n})();\n\nfunction estTrackPos() {\n  if (posBase == null) return null;\n  return posBase + (deckPlaying ? posRate * (Date.now() - posAtMs) / 1000 : 0);\n}\nfunction syncTarget() {\n  const p = estTrackPos();\n  return p == null ? null : Math.max(0, p + offsetSec);\n}\nfunction showOffset() {\n  el('offsetVal').textContent = (offsetSec >= 0 ? '+' : '') + offsetSec + '秒';\n}\ndocument.querySelectorAll('#offsetCtl button').forEach(b => {\n  b.addEventListener('click', () => {\n    offsetSec += parseFloat(b.dataset.nudge);\n    localStorage.setItem('ytOffset', String(offsetSec));\n    showOffset();\n    driftCheck(true); // 補正をすぐ反映\n  });\n});\nshowOffset();\n\nwindow.onYouTubeIframeAPIReady = function () {\n  player = new YT.Player('player', {\n    width: '100%', height: '100%',\n    playerVars: { autoplay: 1, mute: 1, rel: 0, playsinline: 1 },\n    events: {\n      onReady: () => { playerReady = true; flushPending(); tick(); },\n      onStateChange: (e) => {\n        if (e.data === YT.PlayerState.PLAYING) el('idle').style.display = 'none';\n      },\n      onError: () => {\n        // 埋め込み不可など → 次の候補へ\n        if (candidateIdx + 1 < candidates.length) {\n          candidateIdx++;\n          note('再生できない動画だったため、次の候補に切り替えました');\n          playVideo(candidates[candidateIdx]);\n        } else {\n          note('この動画は埋め込み再生できませんでした（次の曲で切り替わります）');\n          if (!currentVideoId) el('idle').style.display = '';\n        }\n      }\n    }\n  });\n};\n\nfunction playVideo(vid) {\n  if (!vid) return;\n  currentVideoId = vid;\n  syncDisabledForVideo = false;\n  videoStartedAt = Date.now();\n  if (player && playerReady) {\n    const start = syncLive && !manualPlay ? (syncTarget() || 0) : 0;\n    player.loadVideoById({ videoId: vid, startSeconds: start });\n    lastSeekAt = Date.now();\n    if (!unmuted) player.mute();\n  } else {\n    pendingVideoId = vid; // プレイヤー準備完了時に再生（取りこぼし防止）\n  }\n}\n\n// ずれチェック: 動画位置と推定トラック位置が3秒超ずれたら合わせ直す\nfunction driftCheck(force) {\n  if (!player || !playerReady || !currentVideoId || manualPlay || !syncLive) return;\n  if (!deckPlaying || syncDisabledForVideo) return;\n  const now = Date.now();\n  if (!force && (now - videoStartedAt < 6000 || now - lastSeekAt < 6000)) return; // 猶予\n  let vt, dur;\n  try { vt = player.getCurrentTime(); dur = player.getDuration(); } catch (e) { return; }\n  if (!isFinite(vt) || !dur) return;\n  const target = syncTarget();\n  if (target == null) return;\n  if (target > dur + 3) { // MV が曲より短い場合は同期を諦めてそのまま流す\n    syncDisabledForVideo = true;\n    note('動画が曲より短いため、位置同期は止めています');\n    return;\n  }\n  const clamped = Math.min(target, Math.max(0, dur - 2));\n  if (Math.abs(vt - clamped) > 3) {\n    player.seekTo(clamped, true);\n    lastSeekAt = now;\n  }\n}\nsetInterval(() => driftCheck(false), 5000);\nfunction flushPending() {\n  if (pendingVideoId) { const v = pendingVideoId; pendingVideoId = null; playVideo(v); }\n}\n\nel('unmute').addEventListener('click', () => {\n  unmuted = true;\n  if (player && playerReady) { player.unMute(); player.setVolume(100); player.playVideo(); }\n  el('unmute').classList.add('hide');\n});\nel('playLast').addEventListener('click', () => {\n  if (!lastDeck) return;\n  manualPlay = true;\n  unmuted = true;\n  el('unmute').classList.add('hide');\n  el('capLabel').textContent = 'LAST TRACK — DJ ' + currentRoom;\n  el('capTitle').textContent = lastDeck.title || '—';\n  el('capArtist').textContent = lastDeck.artist || '';\n  currentKey = (lastDeck.title || '') + '|' + (lastDeck.artist || '');\n  resolveAndPlay(lastDeck);\n});\n\nfunction note(msg) { el('capNote').textContent = msg || ''; }\n\nfunction videoIdFromUrl(u) {\n  if (!u) return null;\n  const m = String(u).match(/[?&]v=([A-Za-z0-9_-]{11})/) ||\n            String(u).match(/youtu\\.be\\/([A-Za-z0-9_-]{11})/) ||\n            String(u).match(/\\/embed\\/([A-Za-z0-9_-]{11})/);\n  return m ? m[1] : null;\n}\n\n// Remix/Bootleg/Edit 等のサフィックスを落とした原曲寄りクエリ\nfunction stripQuery(title, artist) {\n  const t = (title || '')\n    .replace(/[\\(\\[]*(remix|bootleg|edit|flip|rework|vip|mashup|remake)[^\\)\\]】]*[\\)\\]】]/gi, ' ')\n    .replace(/\\b(remix|bootleg|edit|flip|rework|vip|mashup|remake)\\b/gi, ' ')\n    .replace(/[\\(\\[]*(free|download|dl)[^\\)\\]】]*[\\)\\]】]/gi, ' ')\n    .replace(/\\s+/g, ' ').trim();\n  return ((artist || '') + ' ' + t).trim();\n}\n\nasync function searchCandidates(query) {\n  if (!query) return [];\n  if (apiKey) {\n    const u = 'https://www.googleapis.com/youtube/v3/search?part=snippet&type=video&maxResults=5'\n      + '&q=' + encodeURIComponent(query) + '&key=' + encodeURIComponent(apiKey);\n    const r = await fetch(u);\n    if (!r.ok) return [];\n    const j = await r.json();\n    return (j.items || []).map(x => x.id && x.id.videoId).filter(Boolean);\n  }\n  const r = await fetch('/yt-search?q=' + encodeURIComponent(query), { cache: 'no-store' });\n  if (!r.ok) return [];\n  const j = await r.json();\n  return (j.results || []).map(x => x.id).filter(Boolean);\n}\n\nasync function resolveAndPlay(deck) {\n  if (resolving) return;\n  resolving = true;\n  try {\n    // 1) Mac側が解決済みの MV URL があればそれを最優先\n    const direct = videoIdFromUrl(deck.youtube_url);\n    let list = direct ? [direct] : [];\n    // 2) 無ければ検索（原曲寄りクエリ → 素のクエリの順）\n    if (!list.length) {\n      list = await searchCandidates((stripQuery(deck.title, deck.artist) + ' MV').trim());\n      if (!list.length) list = await searchCandidates(((deck.artist || '') + ' ' + deck.title).trim());\n    }\n    if (!list.length) {\n      note('動画が見つかりませんでした（前の動画を継続します）');\n      if (!currentVideoId) el('idle').style.display = '';\n      return;\n    }\n    note('');\n    candidates = list; candidateIdx = 0;\n    if (list[0] === currentVideoId && playerReady) return;\n    playVideo(list[0]);\n  } catch (e) {\n    note('動画の検索に失敗しました（前の動画を継続します）');\n    if (!currentVideoId) el('idle').style.display = '';\n  } finally { resolving = false; }\n}\n\nasync function refreshRooms() {\n  if (pinnedRoom) return;\n  try {\n    const r = await fetch('/rooms', { cache: 'no-store' });\n    const rooms = await r.json();\n    const now = Date.now() / 1000;\n    const fresh = rooms.filter(x => now - x.updated_at < 20);\n    const pick = fresh.find(x => x.live) || fresh[0] || null;\n    if (pick) currentRoom = pick.name;\n  } catch (e) { /* 次回に再試行 */ }\n}\n\nfunction showWaiting(status, deck) {\n  el('idleRoom').textContent = 'DJ ' + currentRoom;\n  if (status === 'rekordbox-not-running') {\n    el('idleTitle').textContent = 'Rekordbox が起動していません';\n    el('idleMsg').textContent = 'Mac で Rekordbox を起動して曲を再生すると、YouTube の動画を自動で流します。';\n  } else if (status === 'fetch-error') {\n    el('idleTitle').textContent = 'リレーに接続できません';\n    el('idleMsg').textContent = 'ネットワークを確認してください。自動で再試行しています。';\n  } else {\n    el('idleTitle').textContent = 'Rekordbox の再生を待っています';\n    el('idleMsg').textContent = '曲を再生すると、YouTube の動画を自動で流します。';\n  }\n  if (deck && deck.title) {\n    lastDeck = deck;\n    el('idleLast').innerHTML = '最後に再生された曲<br><b></b>';\n    el('idleLast').querySelector('b').textContent =\n      deck.title + (deck.artist ? ' — ' + deck.artist : '');\n    el('playLast').classList.remove('hide');\n  } else {\n    el('idleLast').textContent = '';\n    el('playLast').classList.add('hide');\n  }\n  if (!currentVideoId) el('idle').style.display = '';\n}\n\n/* ポーリング節約 (2026-12-17): ライブ中2秒は従来通り、待機中は5秒、\n   非表示かつ動画なしなら停止、エラー時は指数バックオフ (上限30秒)。 */\nlet pollLive = false, pollBackoff = 0, tickBusy = false;\nasync function tick() {\n  if (tickBusy) return;\n  tickBusy = true;\n  let s;\n  try {\n    const r = await fetch('/api?room=' + encodeURIComponent(currentRoom), { cache: 'no-store' });\n    if (!r.ok) throw new Error('http ' + r.status);\n    s = await r.json();\n    pollBackoff = 0;\n  } catch (e) {\n    pollBackoff = Math.min(30000, pollBackoff ? pollBackoff * 2 : 2000);\n    tickBusy = false;\n    if (!currentVideoId) showWaiting('fetch-error', lastDeck);\n    return;\n  }\n  // overlay と同じ選曲: on_air デッキ、status==='ok' のときだけライブ扱い\n  const deck = s.on_air ? (s.decks || {})[s.on_air] : null;\n  const live = s.status === 'ok' && deck && deck.title;\n  syncLive = !!live;\n  if (live && (deck.position_refined_sec != null || deck.position_sec != null)) {\n    posBase = deck.position_refined_sec != null\n      ? deck.position_refined_sec : deck.position_sec;\n    posRate = deck.pos_rate || 1;\n    const pa = deck.pos_at != null ? deck.pos_at * 1000 : NaN;\n    posAtMs = (isFinite(pa) && Math.abs(Date.now() - pa) < 120000) ? pa : Date.now();\n    deckPlaying = !!deck.playing;\n    if (player && playerReady && currentVideoId && !manualPlay) {\n      if (!deckPlaying && player.getPlayerState() === YT.PlayerState.PLAYING) {\n        player.pauseVideo(); pausedBySync = true;\n      } else if (deckPlaying && pausedBySync) {\n        pausedBySync = false; player.playVideo(); driftCheck(true);\n      }\n    }\n  }\n  pollLive = !!live;\n  if (!live) {\n    tickBusy = false;\n    if (!manualPlay) {\n      el('capLabel').textContent = 'NOW PLAYING — ' + (s.on_air_dj || ('DJ ' + currentRoom));\n      el('capTitle').textContent = '—';\n      el('capArtist').textContent = '';\n    }\n    showWaiting(s.status, deck);\n    return;\n  }\n  manualPlay = false;\n  lastDeck = deck;\n  el('capLabel').textContent = 'NOW PLAYING — ' + (s.on_air_dj || ('DJ ' + currentRoom));\n  tickBusy = false;\n  const key = deck.title + '|' + (deck.artist || '');\n  if (key !== currentKey) {\n    currentKey = key;\n    el('capTitle').textContent = deck.title;\n    el('capArtist').textContent = deck.artist || '';\n    resolveAndPlay(deck);\n  }\n}\n\nasync function tickLoop() {\n  // 非表示でも動画再生中は曲替わり追従のため続ける。動画なしなら止める。\n  if (!document.hidden || currentVideoId) await tick();\n  const d = document.hidden && !currentVideoId ? 5000\n    : pollBackoff ? pollBackoff\n    : pollLive ? 2000 : 5000;\n  setTimeout(tickLoop, d);\n}\nasync function roomsLoop() {\n  if (!document.hidden) await refreshRooms();\n  setTimeout(roomsLoop, document.hidden ? 5000 : 15000);\n}\ndocument.addEventListener('visibilitychange', () => {\n  if (!document.hidden) { tick(); refreshRooms(); }\n});\nroomsLoop();\ntickLoop();\n</script>\n</body>\n</html>\n";

const EMPTY = { now: null, next: null, decks: {}, faders: {}, updated_at: 0 };
const ROOM_RE = /^[A-Za-z0-9_-]{1,32}$/;
const FRESH_MS = 20000;   // ソースが「生きている」とみなす鮮度
const PRUNE_MS = 180000;  // これより古いソースは書き込み時に削除

function roomOf(url) {
  const r = url.searchParams.get("room") || "main";
  return ROOM_RE.test(r) ? r : null;
}

/* ---- B2B / F2F マージ (純関数群。DO からもテストからも使う) ----
   保存形式: { sources: { <source_id>: {state, ts, trackKey, trackSince} },
               mergedOnAirSource }
   旧形式 {state, ts} は単一のレガシーソースとして読み替える。 */

function isObj(x) { return !!x && typeof x === "object" && !Array.isArray(x); }

function sourceIdOf(data) {
  const id = isObj(data) ? (data.source_id || data.dj_name) : null;
  return id ? String(id) : "_single";
}

function djNameOf(id, state) {
  if (isObj(state) && (state.current_dj || state.dj_name)) {
    return state.current_dj || state.dj_name;
  }
  return id && id !== "_single" ? id : null;
}

function onAirDeck(state) {
  if (!isObj(state) || state.on_air == null) return null;
  const decks = isObj(state.decks) ? state.decks : {};
  return decks[String(state.on_air)] || decks[state.on_air] || null;
}

function trackKeyOf(state) {
  const deck = onAirDeck(state);
  return deck && deck.title ? String(deck.title) : null;
}

// 保存値を現行形式に正規化する (旧形式 {state,ts} 互換)
function normalizeStored(v) {
  const out = { sources: {}, mergedOnAirSource: null };
  if (!isObj(v)) return out;
  if (isObj(v.sources)) {
    for (const [id, e] of Object.entries(v.sources)) {
      if (!isObj(e) || !isObj(e.state)) continue;
      out.sources[id] = {
        state: e.state,
        ts: e.ts || 0,
        trackKey: e.trackKey != null ? e.trackKey : trackKeyOf(e.state),
        trackSince: e.trackSince || e.ts || 0,
      };
    }
    out.mergedOnAirSource = v.mergedOnAirSource || null;
    return out;
  }
  if (isObj(v.state)) {
    const id = sourceIdOf(v.state);
    out.sources[id] = {
      state: v.state, ts: v.ts || 0,
      trackKey: trackKeyOf(v.state), trackSince: v.ts || 0,
    };
  }
  return out;
}

// オンエアデッキの実効ゲイン。フェーダー欠落時は分かる範囲で劣化させる。
// 戻り値: { playing, gain } gain は 0..1、不明なら null
function gainOf(state) {
  const deck = onAirDeck(state);
  const titled = !!(deck && deck.title);
  const playing = titled && deck.playing !== false &&
    (state.status === undefined || state.status === "ok");
  if (!titled) return { playing: false, gain: null };
  const f = isObj(state.faders) ? state.faders : {};
  const deckNo = parseInt(state.on_air, 10);
  const ch = deckNo >= 1 && deckNo <= 4 ? f["ch" + deckNo] : null;
  const cross = f.cross;
  if (ch == null && cross == null) return { playing, gain: null };
  let gain = ch == null ? 1 : Math.min(1, Math.max(0, ch / 127));
  if (cross != null && deckNo >= 1 && deckNo <= 4) {
    const x = Math.min(1, Math.max(0, cross / 127));
    // デッキ 1,3 = 左 / 2,4 = 右 (nowplaying.py compute_on_air と同じ式)
    gain *= (deckNo % 2 === 1) ? Math.min(1, (1 - x) * 2) : Math.min(1, x * 2);
  }
  return { playing, gain };
}

function sourceSummary(id, entry, now) {
  const s = entry.state;
  const deck = onAirDeck(s);
  const fresh = now - entry.ts <= FRESH_MS;
  return {
    id,
    dj_name: s.dj_name || (id !== "_single" ? id : null),
    current_dj: s.current_dj || null,
    vs_names: Array.isArray(s.vs_names) ? s.vs_names : null,
    live: !!(fresh && s.status === "ok" && deck && deck.title),
    updated_at: Math.floor((entry.ts || 0) / 1000),
    on_air: s.on_air != null ? s.on_air : null,
  };
}

// NEXT 用に他ソースのデッキ情報を抜き出す (オンエア優先、無ければ next)
function nextFromOther(id, entry) {
  const s = entry.state;
  const deck = onAirDeck(s);
  const src = deck && deck.title ? deck : (isObj(s.next) && s.next.title ? s.next : null);
  if (!src) return null;
  const out = { deck: deck && deck.title ? s.on_air : (s.next.deck != null ? s.next.deck : null) };
  for (const k of ["title", "artist", "bpm", "duration_sec", "work", "artwork",
                   "artwork_data", "album", "youtube_url", "youtube_amv_url"]) {
    out[k] = src[k] != null ? src[k] : null;
  }
  out.dj_name = djNameOf(id, s);
  out.source_id = id;
  return out;
}

// beatlink 表示用: artwork_data (base64 で重い) を除いたデッキ一式
function stripDecks(decks) {
  const out = {};
  if (!isObj(decks)) return out;
  for (const [no, d] of Object.entries(decks)) {
    if (!isObj(d)) { out[no] = d; continue; }
    const copy = { ...d };
    delete copy.artwork_data;
    out[no] = copy;
  }
  return out;
}

// 2ソース以上 fresh のとき ON AIR ソースを選ぶ
function pickOnAir(fresh, prevId) {
  // fresh: [{id, entry, playing, gain}]
  const prev = fresh.find((x) => x.id === prevId);
  // ヒステリシス: 前回の勝者が再生中でフェーダーが上がっている間は切り替えない
  if (prev && prev.playing && prev.gain != null && prev.gain > 0.05) return prev;
  const audible = fresh.filter((x) => x.playing && x.gain != null && x.gain > 0);
  if (audible.length) {
    audible.sort((a, b) => (b.gain - a.gain) ||
      ((b.entry.trackSince || 0) - (a.entry.trackSince || 0)) ||
      ((b.id === prevId ? 1 : 0) - (a.id === prevId ? 1 : 0)) ||
      ((b.entry.ts || 0) - (a.entry.ts || 0)));
    return audible[0];
  }
  const playing = fresh.filter((x) => x.playing);
  if (playing.length) {
    // ゲイン不明/0 のみ: 直近に曲が替わった (trackSince が新しい) 方
    playing.sort((a, b) => ((b.entry.trackSince || 0) - (a.entry.trackSince || 0)) ||
      ((b.id === prevId ? 1 : 0) - (a.id === prevId ? 1 : 0)) ||
      ((b.entry.ts || 0) - (a.entry.ts || 0)));
    return playing[0];
  }
  // 誰も再生していない: 曲名のあるソース (前回の勝者優先) → 前回 → 最新
  const titled = fresh.filter((x) => {
    const d = onAirDeck(x.entry.state);
    return d && d.title;
  });
  if (prev && titled.includes(prev)) return prev;
  if (titled.length) {
    titled.sort((a, b) => (b.entry.ts || 0) - (a.entry.ts || 0));
    return titled[0];
  }
  if (prev) return prev;
  return [...fresh].sort((a, b) => (b.entry.ts || 0) - (a.entry.ts || 0))[0];
}

// 保存形式 → /api レスポンス (マージ済みビュー)。純関数。
function mergedView(stored, now) {
  const entries = Object.entries(stored.sources)
    .map(([id, entry]) => ({ id, entry, ...gainOf(entry.state) }));
  const sources = entries.map((x) => sourceSummary(x.id, x.entry, now));
  const fresh = entries.filter((x) => now - x.entry.ts <= FRESH_MS);

  if (fresh.length === 0) {
    if (!entries.length) {
      return { view: { ...EMPTY, sources: [], on_air_source: null, on_air_dj: null, vs: null },
               mergedOnAirSource: null };
    }
    const newest = [...entries].sort((a, b) => (b.entry.ts || 0) - (a.entry.ts || 0))[0];
    const view = { ...newest.entry.state, sources,
      on_air_source: newest.id, on_air_dj: djNameOf(newest.id, newest.entry.state),
      vs: vsOfSingle(newest) };
    return { view, mergedOnAirSource: newest.id };
  }

  if (fresh.length === 1) {
    const only = fresh[0];
    const view = { ...only.entry.state, sources,
      on_air_source: only.id, on_air_dj: djNameOf(only.id, only.entry.state),
      vs: vsOfSingle(only) };
    return { view, mergedOnAirSource: only.id };
  }

  // 2ソース以上: F2F マージ
  const winner = pickOnAir(fresh, stored.mergedOnAirSource);
  const onAirDj = djNameOf(winner.id, winner.entry.state);
  const view = { ...winner.entry.state };

  const others = fresh.filter((x) => x.id !== winner.id).sort((a, b) =>
    ((b.playing ? 1 : 0) - (a.playing ? 1 : 0)) ||
    ((b.entry.trackSince || 0) - (a.entry.trackSince || 0)) ||
    ((b.entry.ts || 0) - (a.entry.ts || 0)));
  let next = null;
  for (const other of others) {
    next = nextFromOther(other.id, other.entry);
    if (next) break;
  }
  if (next) view.next = next; // 他に無ければ勝者自身の next をそのまま残す

  const anyOk = fresh.some((x) => {
    const d = onAirDeck(x.entry.state);
    return x.entry.state.status === "ok" && d && d.title;
  });
  if (anyOk) view.status = "ok";

  const names = [];
  for (const x of fresh) {
    const n = djNameOf(x.id, x.entry.state);
    if (n && !names.includes(n)) names.push(n);
  }
  view.sources = sources;
  view.on_air_source = winner.id;
  view.on_air_dj = onAirDj;
  view.vs = { names, active: onAirDj };
  // beatlink 用の全ソースデッキ。400ms ポーリングの肥大を避けるため
  // 2ソース以上のときだけ付け、artwork_data は落とす (waveform/cues は残す)
  view.source_decks = fresh.map((x) => ({
    source_id: x.id,
    dj_name: x.entry.state.dj_name || (x.id !== "_single" ? x.id : null),
    current_dj: x.entry.state.current_dj || null,
    decks: stripDecks(x.entry.state.decks),
    on_air: x.entry.state.on_air != null ? x.entry.state.on_air : null,
    faders: isObj(x.entry.state.faders) ? x.entry.state.faders : {},
  }));
  return { view, mergedOnAirSource: winner.id };
}

function vsOfSingle(x) {
  const names = x.entry.state.vs_names;
  if (Array.isArray(names) && names.length >= 2) {
    return { names, active: djNameOf(x.id, x.entry.state) };
  }
  return null;
}

// push 1件を保存形式に適用する (prune / trackSince / 勝者更新込み)。純関数。
function applyPush(stored, data, now) {
  const id = sourceIdOf(data);
  const prev = stored.sources[id];
  const trackKey = trackKeyOf(data);
  stored.sources[id] = {
    state: data,
    ts: now,
    trackKey,
    trackSince: prev && prev.trackKey === trackKey ? (prev.trackSince || now) : now,
  };
  for (const [sid, e] of Object.entries(stored.sources)) {
    if (sid !== id && now - (e.ts || 0) > PRUNE_MS) delete stored.sources[sid];
  }
  stored.mergedOnAirSource = mergedView(stored, now).mergedOnAirSource;
  return stored;
}

function roomsView(storedList, now) {
  // storedList: [[roomName, rawStoredValue], ...]
  const list = [];
  for (const [name, raw] of storedList) {
    const stored = normalizeStored(raw);
    const entries = Object.entries(stored.sources);
    const { view } = mergedView(stored, now);
    const deck = onAirDeck(view);
    const freshEntries = entries.filter(([, e]) => now - (e.ts || 0) <= FRESH_MS);
    const anyLive = freshEntries.some(([, e]) => {
      const d = onAirDeck(e.state);
      return e.state.status === "ok" && d && d.title;
    });
    const nameOf = ([id, e]) => djNameOf(id, e.state);
    const names = [...new Set((freshEntries.length ? freshEntries : entries)
      .map(nameOf).filter(Boolean))];
    list.push({
      name,
      updated_at: Math.floor(Math.max(0, ...entries.map(([, e]) => e.ts || 0)) / 1000),
      live: anyLive,
      title: deck && deck.title ? deck.title : null,
      sources: names,
    });
  }
  list.sort((a, b) => b.updated_at - a.updated_at);
  return list;
}

export class RelayState {
  constructor(state, env) {
    this.state = state;
  }
  async fetch(req) {
    const url = new URL(req.url);
    if (url.pathname.endsWith("/clear")) {
      const only = url.searchParams.get("room");
      if (only) {
        await this.state.storage.delete("room:" + only);
        return Response.json({ deleted: 1, room: only });
      }
      const stored = await this.state.storage.list({ prefix: "room:" });
      let n = 0;
      for (const k of stored.keys()) {
        await this.state.storage.delete(k);
        n++;
      }
      return Response.json({ deleted: n });
    }
    if (req.method === "POST") {
      const room = url.searchParams.get("room") || "main";
      const key = "room:" + room;
      const existing = await this.state.storage.get(key);
      if (!existing) {
        const stored = await this.state.storage.list({ prefix: "room:" });
        if (stored.size >= 10) {
          return new Response("room limit reached (max 10)", { status: 403 });
        }
      }
      const data = await req.json();
      const payload = isObj(data) ? data : {};
      const stored = applyPush(normalizeStored(existing), payload, Date.now());
      await this.state.storage.put(key, stored);
      return new Response("ok", { status: 200 });
    }
    if (url.pathname.endsWith("/rooms")) {
      const stored = await this.state.storage.list({ prefix: "room:" });
      const list = [...stored].map(([k, v]) => [k.slice(5), v]);
      return Response.json(roomsView(list, Date.now()));
    }
    const room = url.searchParams.get("room") || "main";
    const key = "room:" + room;
    const raw = await this.state.storage.get(key);
    if (!raw) {
      return Response.json({ ...EMPTY, sources: [], on_air_source: null, on_air_dj: null, vs: null });
    }
    const stored = normalizeStored(raw);
    const { view, mergedOnAirSource } = mergedView(stored, Date.now());
    // 勝者が変わったときだけ書き戻す (400ms ポーリングで毎回書かない)
    if (mergedOnAirSource !== stored.mergedOnAirSource) {
      stored.mergedOnAirSource = mergedOnAirSource;
      await this.state.storage.put(key, stored);
    }
    return Response.json(view);
  }
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    const stub = env.RELAY.get(env.RELAY.idFromName("global"));

    if (url.pathname === "/push") {
      if (req.method !== "POST") return new Response("method not allowed", { status: 405 });
      if (!env.RELAY_TOKEN || req.headers.get("X-Token") !== env.RELAY_TOKEN) {
        return new Response("forbidden", { status: 403 });
      }
      const room = roomOf(url);
      if (!room) return new Response("bad room", { status: 400 });
      const body = await req.text();
      return stub.fetch("https://do/store?room=" + encodeURIComponent(room), { method: "POST", body });
    }

    if (url.pathname === "/api") {
      const room = roomOf(url);
      if (!room) return new Response("bad room", { status: 400 });
      const res = await stub.fetch("https://do/load?room=" + encodeURIComponent(room));
      const data = await res.json();
      return Response.json(data, { headers: { "Cache-Control": "no-store" } });
    }

    if (url.pathname === "/admin/clear-rooms") {
      if (req.method !== "POST") return new Response("method not allowed", { status: 405 });
      if (!env.RELAY_TOKEN || req.headers.get("X-Token") !== env.RELAY_TOKEN) {
        return new Response("forbidden", { status: 403 });
      }
      const only = roomOf(url);
      const res = await stub.fetch("https://do/clear" + (only && url.searchParams.get("room") ? "?room=" + encodeURIComponent(only) : ""), { method: "POST" });
      const data = await res.json();
      return Response.json(data, { headers: { "Cache-Control": "no-store" } });
    }

    if (url.pathname === "/rooms") {
      const res = await stub.fetch("https://do/rooms");
      const data = await res.json();
      return Response.json(data, { headers: { "Cache-Control": "no-store" } });
    }

    if (url.pathname === "/yt") {
      return new Response(YT_HTML, {
        headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" },
      });
    }

    if (url.pathname === "/yt-search") {
      const q = (url.searchParams.get("q") || "").slice(0, 200);
      if (!q) return Response.json({ results: [] });
      try {
        const r = await fetch("https://www.youtube.com/results?search_query=" + encodeURIComponent(q), {
          headers: {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
            "Accept-Language": "ja,en;q=0.8",
          },
        });
        const html = await r.text();
        const results = [];
        const seen = new Set();
        const re = /"videoRenderer":\{"videoId":"([A-Za-z0-9_-]{11})"/g;
        let m;
        while ((m = re.exec(html)) && results.length < 5) {
          if (seen.has(m[1])) continue;
          seen.add(m[1]);
          const seg = html.slice(m.index, m.index + 3000);
          const tm = seg.match(/"title":\{"runs":\[\{"text":"((?:[^"\\]|\\.)*)"/);
          let title = "";
          if (tm) { try { title = JSON.parse('"' + tm[1] + '"'); } catch (e) {} }
          results.push({ id: m[1], title });
        }
        return Response.json({ results }, { headers: { "Cache-Control": "no-store" } });
      } catch (e) {
        return Response.json({ results: [], error: "fetch failed" }, { status: 502 });
      }
    }

    if (url.pathname === "/" || url.pathname.startsWith("/overlay")) {
      return new Response(OVERLAY_HTML, {
        headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" },
      });
    }

    return new Response("not found", { status: 404 });
  },
};
