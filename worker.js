// CineSwipe Mini App v2 on Cloudflare Workers. Secret needed: TMDB_KEY.
const GENRES = {28:"اکشن",12:"ماجراجویی",16:"انیمیشن",35:"کمدی",80:"جنایی",99:"مستند",18:"درام",10751:"خانوادگی",14:"فانتزی",36:"تاریخی",27:"ترسناک",10402:"موزیکال",9648:"معمایی",10749:"عاشقانه",878:"علمی‌تخیلی",53:"هیجانی",10752:"جنگی",37:"وسترن"};
const tmdb = (env, path, q = {}) => {
  if (!env.TMDB_KEY) throw new Error("Missing Cloudflare secret TMDB_KEY");
  const u = new URL("https://api.themoviedb.org/3" + path);
  u.search = new URLSearchParams({ api_key: env.TMDB_KEY, language: "fa-IR", ...q });
  return fetch(u, { cf: { cacheTtl: 3600, cacheEverything: true } });
};
const tmdbJson = async (env, path, q = {}) => {
  const response = await tmdb(env, path, q);
  if (!response.ok) throw new Error("TMDb API returned HTTP " + response.status);
  return response.json();
};
const slim = m => ({ id: m.id, title: m.title, en: m.original_title, poster: m.poster_path, rate: m.vote_average || 0,
  year: (m.release_date || "").slice(0, 4), text: m.overview || "", genres: m.genre_ids || [] });
const list = d => (Array.isArray(d?.results) ? d.results : []).filter(m => m.poster_path && !m.adult).map(slim);
const int = (v, lo, hi, d) => Math.min(Math.max(parseInt(v) || d, lo), hi);

export default {
  async fetch(req, env) {
    const url = new URL(req.url), q = url.searchParams, p = url.pathname;
    if (req.method !== "GET") {
      return new Response("Method not allowed", { status: 405, headers: { Allow: "GET" } });
    }

    try {
      if (p === "/api/movies") {
        const g = int(q.get("genre"), 0, 99999, 0), page = int(q.get("page"), 1, 20, 1);
        const data = g
          ? await tmdbJson(env, "/discover/movie", { with_genres: g, sort_by: "popularity.desc", "vote_count.gte": 200, page })
          : await tmdbJson(env, "/trending/movie/week", { page });
        return Response.json(list(data), { headers: { "Cache-Control": "public, max-age=300" } });
      }

      if (p === "/api/search") {
        const query = (q.get("q") || "").trim().slice(0, 80);
        if (!query) return Response.json([]);
        const data = await tmdbJson(env, "/search/movie", { query, include_adult: "false" });
        return Response.json(list(data), { headers: { "Cache-Control": "public, max-age=60" } });
      }

      if (p === "/api/movie") {
        const id = Number(q.get("id"));
        if (!Number.isSafeInteger(id) || id < 1) {
          return Response.json({ error: "invalid_movie_id" }, { status: 400 });
        }
        const m = await tmdbJson(env, "/movie/" + id, {
          append_to_response: "videos,credits", include_video_language: "en,null"
        });
        if (!m?.id) return Response.json({ error: "movie_not_found" }, { status: 404 });
        const trailer = (m.videos?.results || []).find(v => v.site === "YouTube" && v.type === "Trailer");
        return Response.json({
          ...slim(m), tagline: m.tagline, runtime: m.runtime,
          genreNames: (m.genres || []).map(x => x.name),
          cast: (m.credits?.cast || []).slice(0, 6).map(c => c.name),
          trailer: trailer?.key || null
        }, { headers: { "Cache-Control": "public, max-age=900" } });
      }

      if (p.startsWith("/api/")) {
        return Response.json({ error: "not_found" }, { status: 404 });
      }
    } catch (error) {
      console.error("CineSwipe request failed:", error);
      return Response.json({ error: "upstream_error" }, { status: 502 });
    }

    if (/^\\/img\\/[\\w-]+\\.(jpg|png)$/.test(p)) {
      return fetch("https://image.tmdb.org/t/p/w500" + p.slice(4), {
        cf: { cacheTtl: 86400, cacheEverything: true }
      });
    }

    if (p === "/" || p === "/index.html") {
      return new Response(PAGE.replace("__GENRES__", JSON.stringify(GENRES)), {
        headers: {
          "content-type": "text/html;charset=utf-8",
          "cache-control": "no-cache"
        }
      });
    }
    return new Response("Not found", { status: 404 });
  },
};

const PAGE = `<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,viewport-fit=cover">
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
:root{--g:linear-gradient(135deg,#a855f7,#ec4899);--glass:#ffffff14}
*{box-sizing:border-box;margin:0;-webkit-tap-highlight-color:transparent}
body{font-family:Vazirmatn,system-ui,sans-serif;background:radial-gradient(circle at 50% -10%,#4c1d95,#0a0612 60%);color:#fff;height:100dvh;overflow:hidden;display:flex;flex-direction:column}
button{border:0;border-radius:99px;background:var(--glass);color:#fff;font:inherit;padding:8px 16px;cursor:pointer}
button.on{background:var(--g)}
main{flex:1;min-height:0;position:relative;padding:8px 12px;display:flex;flex-direction:column;gap:10px}
.chips{display:flex;gap:8px;overflow-x:auto;scrollbar-width:none;flex:none}.chips button{white-space:nowrap;font-size:13px}
#stage{flex:1;min-height:0;position:relative}
.card{position:absolute;inset:0;border-radius:26px;overflow:hidden;background:#1c1530 center/cover;box-shadow:0 16px 40px #000a;touch-action:pan-y;user-select:none}
.card .tag{position:absolute;top:22px;padding:6px 14px;border:3px solid;border-radius:10px;font-weight:700;font-size:22px;opacity:0;transform:rotate(-12deg)}
#tl{right:20px;color:#4ade80}#tn{left:20px;color:#f87171}
.info{position:absolute;bottom:0;width:100%;padding:70px 18px 16px;background:linear-gradient(transparent,#000f 45%)}
.info p{font-size:13px;line-height:1.8;opacity:.85;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.meta{opacity:.8;font-size:13px;margin:4px 0}
#bar{display:flex;justify-content:center;gap:18px;flex:none}
#bar button{width:62px;height:62px;font-size:26px;padding:0}
.page{position:absolute;inset:0;overflow:auto;display:flex;flex-direction:column;gap:10px;padding-bottom:8px}
.center{text-align:center;align-items:center;justify-content:center}
.row{display:flex;align-items:center;gap:10px;background:var(--glass);border-radius:16px;padding:8px}
.row img{width:48px;height:70px;object-fit:cover;border-radius:8px}.row div{flex:1}.row small{opacity:.7}
input{width:100%;padding:12px 16px;border-radius:99px;border:0;background:var(--glass);color:#fff;font:inherit;outline:0}
.bar2{height:10px;border-radius:9px;background:var(--g)}
.sheet{position:fixed;inset:0;background:#000b;display:flex;align-items:flex-end;z-index:9}
.sheet>div{background:#150d26;border-radius:26px 26px 0 0;padding:18px;width:100%;max-height:85dvh;overflow:auto;display:flex;flex-direction:column;gap:10px;animation:up .25s}
.sheet img{width:100%;max-height:34dvh;object-fit:cover;border-radius:16px}
@keyframes up{from{transform:translateY(60%);opacity:0}}
nav{display:flex;flex:none;background:#0d0818;padding:6px 8px calc(6px + env(safe-area-inset-bottom));border-top:1px solid #ffffff14}
nav button{flex:1;background:none;border-radius:14px;font-size:12px;padding:6px 0;opacity:.55}nav button.on{opacity:1;background:none;color:#f0abfc}
.sk{height:100%;border-radius:26px;background:linear-gradient(90deg,#1c1530,#2a2045,#1c1530) 0 0/200%;animation:sh 1.2s infinite}@keyframes sh{to{background-position:-200% 0}}
</style></head><body>
<main id="main"></main>
<nav><button data-t="home" class="on">🔥<br>کشف</button><button data-t="search">🔍<br>جستجو</button><button data-t="list">❤️<br>لیست</button><button data-t="vibe">✨<br>وایب</button></nav>
<script>
const tg = window.Telegram.WebApp; tg.ready(); tg.expand(); tg.disableVerticalSwipes && tg.disableVerticalSwipes();
const GENRES = __GENRES__, $ = s => document.querySelector(s);
const el = (t, c, x) => { const e = document.createElement(t); if (c) e.className = c; if (x) e.textContent = x; return e; };
const hap = k => tg.HapticFeedback && tg.HapticFeedback.impactOccurred(k || "light");
const open = u => tg.openLink ? tg.openLink(u) : window.open(u, "_blank");
const api = async p => { const r = await fetch(p); if (!r.ok) throw 0; return r.json(); };
let saved = []; try { saved = JSON.parse(localStorage.getItem("saved")) || []; } catch {}
const persist = () => { try { localStorage.setItem("saved", JSON.stringify(saved)); } catch {} };
const isSaved = m => saved.some(s => s.id === m.id);
const toggle = m => { saved = isSaved(m) ? saved.filter(s => s.id !== m.id) : [m, ...saved]; persist(); };
let tab = "home", genre = 0, deck = [], page = 1, busy = false, seen = new Set();
const main = $("#main");

document.querySelectorAll("nav button").forEach(b => b.onclick = () => go(b.dataset.t));
function go(t) { tab = t; document.querySelectorAll("nav button").forEach(b => b.classList.toggle("on", b.dataset.t === t)); ({ home, search, list, vibe })[t](); hap(); }

/* ---------- discover ---------- */
function home() {
  const chips = el("div", "chips");
  [[0, "🔥 ترند"], ...Object.entries(GENRES)].forEach(([id, n]) => {
    const b = el("button", +id === genre ? "on" : "", n); b.onclick = () => { genre = +id; deck = []; page = 1; home(); }; chips.append(b);
  });
  const stage = el("div"); stage.id = "stage";
  const bar = el("div"); bar.id = "bar";
  const no = el("button", "", "👎"), more = el("button", "", "ℹ️"), yes = el("button", "", "❤️");
  no.onclick = () => swipe(false); yes.onclick = () => swipe(true); more.onclick = () => deck[0] && detail(deck[0]);
  bar.append(no, more, yes); main.replaceChildren(chips, stage, bar); fill();
}
async function fill() {
  if (deck.length >= 3) return show();
  if (!deck.length) $("#stage").replaceChildren(el("div", "sk"));
  try {
    const items = (await api("/api/movies?genre=" + genre + "&page=" + page)).filter(m => !seen.has(m.id));
    page = page % 20 + 1; items.forEach(m => seen.add(m.id)); deck.push(...items);
    if (tab === "home") deck.length ? show() : fill();
  } catch { const b = el("button", "on", "خطا؛ دوباره"); b.onclick = fill; $("#stage").replaceChildren(b); }
}
function show() {
  const stage = $("#stage"), m = deck[0]; if (!stage || !m) return; busy = false;
  const c = el("div", "card"), info = el("div", "info");
  c.style.backgroundImage = "url(/img" + m.poster + ")";
  const tl = el("div", "tag", "می‌بینم"), tn = el("div", "tag", "رد"); tl.id = "tl"; tn.id = "tn";
  info.append(el("h2", "", m.title), el("div", "meta", "⭐ " + m.rate.toFixed(1) + "  •  " + m.year + "  •  " + m.genres.slice(0, 2).map(g => GENRES[g]).filter(Boolean).join("، ")), el("p", "", m.text));
  c.append(tl, tn, info); stage.replaceChildren(c);
  let x0 = null, dx = 0;
  c.onpointerdown = e => { x0 = e.clientX; dx = 0; c.style.transition = ""; c.setPointerCapture(e.pointerId); };
  c.onpointermove = e => { if (x0 === null) return; dx = e.clientX - x0; c.style.transform = "translateX(" + dx + "px) rotate(" + dx / 22 + "deg)"; tl.style.opacity = Math.max(0, dx / 100); tn.style.opacity = Math.max(0, -dx / 100); };
  c.onpointerup = c.onpointercancel = () => { x0 = null; if (Math.abs(dx) > 90) return swipe(dx > 0); if (Math.abs(dx) < 6) return detail(m); c.style.transition = "transform .2s"; c.style.transform = ""; tl.style.opacity = tn.style.opacity = 0; };
}
function swipe(like) {
  const c = $(".card"); if (!c || busy) return; busy = true;
  const m = deck.shift(); if (like && !isSaved(m)) { saved.unshift(m); persist(); }
  hap(like ? "medium" : "light");
  c.style.transition = "transform .3s,opacity .3s"; c.style.transform = "translateX(" + (like ? 130 : -130) + "%) rotate(" + (like ? 22 : -22) + "deg)"; c.style.opacity = 0;
  setTimeout(() => tab === "home" && fill(), 280);
}

/* ---------- detail sheet ---------- */
async function detail(m) {
  const sh = el("div", "sheet"), box = el("div"); sh.append(box); document.body.append(sh);
  sh.onclick = e => { if (e.target === sh) sh.remove(); };
  box.append(el("div", "sk")); box.firstChild.style.height = "200px";
  let d = m; try { d = await api("/api/movie?id=" + m.id); } catch {}
  const img = el("img"); img.src = "/img" + m.poster;
  const save = el("button", isSaved(m) ? "on" : "", isSaved(m) ? "✓ در لیست" : "❤️ ذخیره");
  save.onclick = () => { toggle(m); save.className = isSaved(m) ? "on" : ""; save.textContent = isSaved(m) ? "✓ در لیست" : "❤️ ذخیره"; hap(); };
  const play = el("button", "on", "▶️ تریلر");
  play.onclick = () => open("https://www.youtube.com/" + (d.trailer ? "watch?v=" + d.trailer : "results?search_query=" + encodeURIComponent((m.en || m.title) + " " + m.year + " trailer")));
  const where = el("button", "", "📺 کجا ببینم؟"); where.onclick = () => open("https://www.themoviedb.org/movie/" + m.id + "/watch");
  const acts = el("div", "chips"); acts.append(play, save, where);
  box.replaceChildren(img, el("h2", "", m.title), el("div", "meta", [m.year, d.runtime ? d.runtime + " دقیقه" : "", "⭐ " + m.rate.toFixed(1), (d.genreNames || []).join("، ")].filter(Boolean).join("  •  ")),
    ...(d.tagline ? [el("i", "", d.tagline)] : []), el("p", "", d.text || m.text || "خلاصه‌ای موجود نیست."),
    ...(d.cast && d.cast.length ? [el("small", "", "بازیگران: " + d.cast.join("، "))] : []), acts);
}

/* ---------- search / list / vibe ---------- */
function rows(items, host, extra) {
  host.replaceChildren(...items.map(m => {
    const r = el("div", "row"), i = el("img"), t = el("div"); i.src = "/img" + m.poster; i.loading = "lazy";
    t.append(el("div", "", m.title), el("small", "", m.year + "  ⭐ " + m.rate.toFixed(1))); r.append(i, t); if (extra) r.append(extra(m));
    i.onclick = t.onclick = () => detail(m); return r;
  }));
}
function search() {
  const inp = el("input"); inp.placeholder = "اسم فیلم…"; const out = el("div", "page"); out.style.top = "52px"; let timer;
  inp.oninput = () => { clearTimeout(timer); timer = setTimeout(async () => { try { rows(await api("/api/search?q=" + encodeURIComponent(inp.value)), out); } catch { out.replaceChildren(el("div", "", "خطا")); } }, 400); };
  main.replaceChildren(inp, out); inp.focus();
}
function list() {
  const p = el("div", "page" + (saved.length ? "" : " center"));
  if (!saved.length) p.append(el("div", "", "هنوز چیزی ذخیره نکردی ❤️"));
  main.replaceChildren(p);
  const draw = () => rows(saved, p, m => { const x = el("button", "", "✕"); x.onclick = e => { e.stopPropagation(); toggle(m); list(); }; return x; });
  if (saved.length) draw();
}
function vibe() {
  const n = {}; saved.forEach(m => m.genres.forEach(g => GENRES[g] && (n[g] = (n[g] || 0) + 1)));
  const top = Object.entries(n).sort((a, b) => b[1] - a[1]).slice(0, 4), sum = top.reduce((s, x) => s + x[1], 0);
  const p = el("div", "page center");
  if (!top.length) p.append(el("div", "", "چند تا فیلم لایک کن تا وایبت ساخته بشه ✨"));
  else {
    p.append(el("div", "", "ژانر شاخص تو"), el("h1", "", GENRES[top[0][0]]));
    top.forEach(([g, c]) => { const w = el("div"); w.style.width = "85%"; const b = el("div", "bar2"); b.style.width = Math.round(c * 100 / sum) + "%"; w.append(el("small", "", GENRES[g] + " " + Math.round(c * 100 / sum) + "٪"), b); p.append(w); });
    const s = el("button", "on", "📤 بفرست برای رفیقت");
    s.onclick = () => tg.openTelegramLink("https://t.me/share/url?url=" + encodeURIComponent(location.origin) + "&text=" + encodeURIComponent("ژانر شاخص سینمایی من: " + GENRES[top[0][0]] + " 🍿 تو چی هستی؟"));
    p.append(el("div", "", saved.length + " فیلم ذخیره‌شده"), s);
  }
  main.replaceChildren(p);
}
home();
</script></body></html>`;