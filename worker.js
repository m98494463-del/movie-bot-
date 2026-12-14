// Movie swipe Mini App on Cloudflare Workers. Add a secret named TMDB_KEY.
export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (url.pathname === "/api/movies") {
      const page = Math.min(Math.max(parseInt(url.searchParams.get("page")) || 1, 1), 20);
      const r = await fetch(`https://api.themoviedb.org/3/trending/movie/week?language=fa-IR&page=${page}&api_key=${env.TMDB_KEY}`);
      if (!r.ok) return new Response("TMDb error", { status: 502 });
      const data = await r.json();
      return Response.json(data.results.filter(m => m.poster_path && !m.adult).map(m => ({
        id: m.id, title: m.title, en: m.original_title, poster: m.poster_path,
        rate: m.vote_average, year: (m.release_date || "").slice(0, 4),
        text: m.overview, genres: m.genre_ids,
      })));
    }
    // posters go through the worker, so the phone only needs to reach this domain
    if (/^\/img\/[\w-]+\.(jpg|png)$/.test(url.pathname)) {
      return fetch("https://image.tmdb.org/t/p/w500" + url.pathname.slice(4), { cf: { cacheTtl: 86400, cacheEverything: true } });
    }
    return new Response(PAGE, { headers: { "content-type": "text/html;charset=utf-8" } });
  },
};

const PAGE = `<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,viewport-fit=cover">
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
*{box-sizing:border-box;margin:0}
body{font-family:Vazirmatn,system-ui,sans-serif;background:radial-gradient(circle at top,#3b1366,#0b0714 65%);color:#fff;height:100vh;height:100dvh;overflow:hidden;display:flex;flex-direction:column;padding:12px;gap:12px}
nav,#bar{display:flex;justify-content:center;gap:14px}
button,a.btn{border:0;border-radius:99px;background:#ffffff1c;color:#fff;font:inherit;padding:10px 18px;text-decoration:none;cursor:pointer}
#bar button{width:66px;height:66px;font-size:28px;padding:0}
#stage{flex:1;position:relative;min-height:0}
.card{position:absolute;inset:0;border-radius:24px;overflow:hidden;background:#222 center/cover;box-shadow:0 12px 40px #0009;touch-action:none;user-select:none}
.info{position:absolute;bottom:0;width:100%;padding:60px 18px 18px;background:linear-gradient(transparent,#000e 40%)}
.info p{font-size:13px;line-height:1.8;opacity:.85;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.panel{position:absolute;inset:0;overflow:auto;text-align:center;display:flex;flex-direction:column;gap:12px;padding:20px}
.row{display:flex;align-items:center;gap:10px;text-align:right;background:#ffffff12;border-radius:14px;padding:8px}
.row img{width:46px;border-radius:8px}.row span{flex:1}
</style></head><body>
<nav><button id="home">🔥 کشف</button><button id="list">❤️ لیست من</button></nav>
<div id="stage"></div>
<div id="bar"><button id="no">👎</button><button id="play">▶️</button><button id="yes">❤️</button></div>
<script>
const tg = window.Telegram.WebApp; tg.ready(); tg.expand();
if (tg.disableVerticalSwipes) tg.disableVerticalSwipes();
const VIBES = {28:"💥 شکارچی آدرنالین",12:"🧭 ماجراجوی بی‌قرار",16:"🎨 رؤیاپرداز رنگی",35:"😂 سلطان خنده",80:"🕵️ کارآگاه شب",18:"🎭 دل‌نازک حرفه‌ای",14:"🧙 ساکن سرزمین جادو",27:"👻 نترس نصفه‌شب",9648:"🧩 معماباز تیزبین",10749:"💘 رمانتیک پنهان",878:"🚀 مسافر آینده",53:"⚡ لبه‌صندلی‌نشین"};
const $ = id => document.getElementById(id);
const el = (tag, cls, text) => { const e = document.createElement(tag); e.className = cls || ""; e.textContent = text || ""; return e; };
let saved = []; try { saved = JSON.parse(localStorage.getItem("saved")) || []; } catch {}
const store = () => { try { localStorage.setItem("saved", JSON.stringify(saved)); } catch {} };
let deck = [], liked = [], page = 1, seen = 0, busy = false;

function trailer(m) { tg.openLink("https://www.youtube.com/results?search_query=" + encodeURIComponent(m.en + " " + m.year + " trailer")); }

async function load() {
  $("stage").replaceChildren(el("div", "panel", "در حال چیدن کارت‌ها… 🍿"));
  try {
    const r = await fetch("/api/movies?page=" + page);
    if (!r.ok) throw 0;
    deck = (await r.json()).slice(0, 10); page = page % 20 + 1; liked = []; seen = 0; show();
  } catch {
    const p = el("div", "panel", "خطا در دریافت فیلم‌ها"), b = el("button", "", "دوباره");
    b.onclick = load; p.append(b); $("stage").replaceChildren(p);
  }
}

function show() {
  busy = false;
  const m = deck[0];
  $("bar").style.display = m ? "flex" : "none";
  if (!m) return result();
  const card = el("div", "card"), info = el("div", "info");
  card.style.backgroundImage = "url(/img" + m.poster + ")";
  info.append(el("h2", "", m.title), el("div", "", "⭐ " + m.rate.toFixed(1) + "   📅 " + m.year), el("p", "", m.text));
  card.append(info); $("stage").replaceChildren(card);
  let x0 = null, dx = 0;
  card.onpointerdown = e => { x0 = e.clientX; dx = 0; card.style.transition = ""; card.setPointerCapture(e.pointerId); };
  card.onpointermove = e => { if (x0 === null) return; dx = e.clientX - x0; card.style.transform = "translateX(" + dx + "px) rotate(" + dx / 20 + "deg)"; };
  card.onpointerup = card.onpointercancel = () => {
    x0 = null;
    if (Math.abs(dx) > 90) return swipe(dx > 0);
    card.style.transition = "transform .2s"; card.style.transform = "";
  };
}

function swipe(like) {
  const card = document.querySelector(".card");
  if (!card || busy) return;
  busy = true;
  const m = deck.shift(); seen++;
  if (like) { liked.push(m); if (!saved.some(s => s.id === m.id)) saved.unshift(m); store(); }
  if (tg.HapticFeedback) tg.HapticFeedback.impactOccurred("medium");
  card.style.transition = "transform .3s,opacity .3s";
  card.style.transform = "translateX(" + (like ? 120 : -120) + "%) rotate(" + (like ? 20 : -20) + "deg)";
  card.style.opacity = 0;
  setTimeout(() => { if (card.isConnected) show(); }, 300);
}

function result() {
  const count = {};
  liked.forEach(m => m.genres.forEach(g => { if (VIBES[g]) count[g] = (count[g] || 0) + 1; }));
  const top = Object.keys(count).sort((a, b) => count[b] - count[a])[0];
  const vibe = !liked.length ? "😅 سخت‌پسند" : top ? VIBES[top] : "🍿 همه‌چیزخوار";
  const p = el("div", "panel"), share = el("button", "", "📤 به رفیقت بفرست"), again = el("button", "", "🔁 دور جدید");
  share.onclick = () => tg.openTelegramLink("https://t.me/share/url?url=" + encodeURIComponent(location.origin) + "&text=" + encodeURIComponent("وایب سینمایی من: " + vibe + " 🍿 تو چی هستی؟"));
  again.onclick = load;
  p.append(el("div", "", "وایب تو"), el("h1", "", vibe), el("div", "", liked.length + " لایک از " + seen), share, again);
  $("stage").replaceChildren(p);
}

function showList() {
  $("bar").style.display = "none";
  const p = el("div", "panel", saved.length ? "" : "هنوز چیزی ذخیره نکردی");
  saved.forEach(m => {
    const row = el("div", "row"), img = el("img"), play = el("button", "", "▶️"), del = el("button", "", "✕");
    img.src = "/img" + m.poster;
    play.onclick = () => trailer(m);
    del.onclick = () => { saved = saved.filter(s => s.id !== m.id); store(); showList(); };
    row.append(img, el("span", "", m.title), play, del); p.append(row);
  });
  $("stage").replaceChildren(p);
}

$("yes").onclick = () => swipe(true);
$("no").onclick = () => swipe(false);
$("play").onclick = () => deck[0] && trailer(deck[0]);
$("list").onclick = showList;
$("home").onclick = () => deck.length ? show() : load();
load();
</script></body></html>`;
