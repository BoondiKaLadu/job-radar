/* Job Radar front end. Plain JS, no build step. Data comes from ./data/*.json (written by the Python pipeline). */
"use strict";

const D = { jobs: [], funding: [], yc: { companies: [], latest_batches: [] }, events: [], companies: [], meta: {} };
const PAGE = 50;
const LS = {
  get(k, d) { try { const v = localStorage.getItem("radar." + k); return v ? JSON.parse(v) : d; } catch { return d; } },
  set(k, v) { localStorage.setItem("radar." + k, JSON.stringify(v)); },
};
const shown = {}; // tab -> how many cards are rendered

// ------------------------------------------------------------------ utils
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const safeUrl = (u) => (/^https?:\/\//i.test(u || "") ? u : "");
const link = (u, text, cls = "") => (safeUrl(u) ? `<a class="${cls}" href="${esc(u)}" target="_blank" rel="noopener">${text}</a>` : "");
const enc = encodeURIComponent;
const days = (d) => { const t = Date.parse(d || ""); return isNaN(t) ? null : (Date.now() - t) / 864e5; };
function ago(d) {
  const x = days(d); if (x === null) return "";
  if (x < 1 / 720) return "just now"; if (x < 1 / 24) return `${Math.max(1, Math.round(x * 1440))} min ago`; if (x < 1) return `${Math.round(x * 24)}h ago`;
  if (x < 60) return `${Math.round(x)}d ago`; return `${Math.round(x / 30)}mo ago`;
}
const isNew = (x) => { const d = days(x.first_seen); return d !== null && d <= 1; };  // by the clock, not by the last scan
function until(d) {
  const x = days(d); if (x === null) return "";
  const left = -x; if (left < 0) return "closed";
  if (left < 1) return `${Math.max(1, Math.round(left * 24))}h left`; return `${Math.round(left)}d left`;
}
const fmtDate = (d) => { const t = Date.parse(d || ""); return isNaN(t) ? "" : new Date(t).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }); };
function toast(msg) { const t = document.getElementById("toast"); t.textContent = msg; t.hidden = false; clearTimeout(toast.h); toast.h = setTimeout(() => (t.hidden = true), 1800); }
async function copy(text, msg = "Copied") { try { await navigator.clipboard.writeText(text); toast(msg); } catch { prompt("Copy this:", text); } }
function pay(comp) {
  if (!comp || comp.lpa_low == null) return `<span class="b">pay not posted</span>`;
  const est = comp.source !== "posted";
  const usd = comp.usd_low ? ` ≈ $${Math.round(comp.usd_low / 1000)}k–${Math.round(comp.usd_high / 1000)}k/yr` : "";
  let txt;
  if (comp.is_stipend) txt = `₹${Math.round((comp.lpa_low * 1e5) / 12 / 1000)}k–${Math.round((comp.lpa_high * 1e5) / 12 / 1000)}k /month`;
  else if (comp.period === "hour") { // often part-time: a yearly figure would mislead
    const [a, b] = [comp.usd_low, comp.usd_high].map((x) => Math.round(x / 2000));
    txt = a === b ? `$${a} /hour` : `$${a}–${b} /hour`;
  } else txt = comp.lpa_low === comp.lpa_high ? `₹${comp.lpa_low} LPA` : `₹${comp.lpa_low}–${comp.lpa_high} LPA`;
  const tip = `${est ? "Estimate: " + comp.source : "Posted in the listing"}${usd}${comp.note ? " · " + comp.note : ""}${comp.text ? " · “" + comp.text + "”" : ""}`;
  return `<span class="b ${est ? "est" : "pay"}" title="${esc(tip)}">${txt}${est ? " est." : ""}</span>`;
}
const midLpa = (c) => (c && c.lpa_low != null ? (c.lpa_low + c.lpa_high) / 2 : 0);

// --------------------------------------------------------- link builders
const L = {
  people: (co, words) => `https://www.linkedin.com/search/results/people/?keywords=${enc(co + " " + words)}&origin=GLOBAL_SEARCH_HEADER`,
  posts24: (kw) => `https://www.linkedin.com/search/results/content/?keywords=${enc(kw)}&datePosted=%22past-24h%22&sortBy=%22date_posted%22`,
  liJobs: (kw, loc = "India", extra = "") => `https://www.linkedin.com/jobs/search/?keywords=${enc(kw)}&location=${enc(loc)}&f_TPR=r86400${extra}`,
  boards: (co, title = "") => [
    ["LinkedIn", `https://www.linkedin.com/jobs/search/?keywords=${enc((co + " " + title).trim())}&f_TPR=r604800`],
    ["Wellfound", `https://wellfound.com/search?query=${enc(co)}`],
    ["Naukri", `https://www.naukri.com/${co.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "")}-jobs`],
    ["Indeed", `https://in.indeed.com/jobs?q=${enc((co + " " + title).trim())}&fromage=7`],
    ["Glassdoor", `https://www.glassdoor.co.in/Search/results.htm?keyword=${enc(co)}`],
    ["AmbitionBox", `https://www.ambitionbox.com/search?CompanyName=${enc(co)}`],
  ],
};
function peopleBlock(co, opts = {}) {
  const f = opts.founder || {};
  const slots = [
    { role: "1 · Recruiter / person who posted", body: `${opts.email ? `<div>✉️ <a href="mailto:${esc(opts.email)}">${esc(opts.email)}</a> <span class="muted small">(printed in the posting)</span></div>` : ""}
        ${link(L.posts24(`"${co}" hiring`), "Hiring posts, last 24h")} · ${link(L.people(co, "recruiter OR talent acquisition"), "Find recruiter")}` },
    { role: "2 · Senior engineer", body: link(L.people(co, "senior software engineer OR engineering manager"), "Find senior engineers") },
    { role: "3 · Founder / CTO", body: `${f.name ? `<div>${esc(f.name)} ${f.title ? `<span class="muted">· ${esc(f.title)}</span>` : ""}</div>` : ""}
        ${link(L.people(co, f.name || "founder OR co-founder OR CTO"), f.name ? "Open on LinkedIn" : "Find founders")}` },
  ];
  const dom = opts.domain ? `<div class="muted small" style="margin-top:6px">Email patterns to try at ${esc(opts.domain)}: first@${esc(opts.domain)}, first.last@${esc(opts.domain)} · careers@${esc(opts.domain)}. Verify before sending.</div>` : "";
  return `<div class="people">${slots.map((s) => `<div class="person"><b>${s.role}</b>${s.body}</div>`).join("")}</div>${dom}`;
}
function boardsBlock(co, title) {
  return `<div class="actions">${L.boards(co, title).map(([n, u]) => link(u, n, "btn")).join("")}</div>`;
}

// ------------------------------------------------------- profile / email
const PROFILE_FIELDS = [
  ["name", "Full name"], ["email", "Email"], ["phone", "Phone"], ["location", "City"], ["linkedin", "LinkedIn URL"],
  ["github", "GitHub URL"], ["portfolio", "Portfolio / website"], ["resume", "Resume link (Drive / PDF)"],
  ["degree", "Degree & college"], ["grad_year", "Graduation year"], ["cgpa", "CGPA"], ["skills", "Top skills"],
  ["notice", "Notice period / availability"], ["expected", "Expected CTC"], ["project", "Best project (one line + link)"],
  ["pitch", "Two-line pitch"],
];
const DEFAULT_TEMPLATE = `Subject: {role_or_default} at {company}

Hi {first_name},

{opener} I'm {name}, a {degree} graduate ({grad_year}) focused on AI/ML and software engineering, and I'd love to be considered for {role_or_default}.

Recently I built {project}.
Skills: {skills}

Resume: {resume}
GitHub: {github} | LinkedIn: {linkedin}

Would you be open to a 15-minute chat, or could you point me to the right person?

Thanks,
{name}
{phone}`;
function fillTemplate(ctx) {
  const p = LS.get("profile", {});
  const tpl = LS.get("template", DEFAULT_TEMPLATE);
  const vals = { ...p, company: ctx.company || "", role: ctx.role || "", first_name: ctx.first_name || "there",
    role_or_default: ctx.role ? `the ${ctx.role} role` : "an engineering role (intern / new grad)",
    opener: ctx.news ? `Congrats on ${ctx.news}.` : `I've been following ${ctx.company}'s work.` };
  return tpl.replace(/\{(\w+)\}/g, (m, k) => (vals[k] ? vals[k] : k === "first_name" ? "there" : `[${k}]`));
}
function emailParts(ctx) {
  const t = fillTemplate(ctx);
  const m = t.match(/^Subject:\s*(.*)\n+/);
  return m ? { subject: m[1], body: t.slice(m[0].length) } : { subject: `${ctx.role || "Engineering role"} at ${ctx.company}`, body: t };
}

// ------------------------------------------------------------- tracker
function tracked() { return LS.get("tracker", {}); }
function toggleTrack(item) {
  const t = tracked();
  if (t[item.id]) { delete t[item.id]; toast("Removed from tracker"); }
  else { t[item.id] = { ...item, status: "saved", note: "", saved_at: new Date().toISOString() }; toast("Saved to tracker"); }
  LS.set("tracker", t); updateTrackCount();
}
function updateTrackCount() { const n = Object.keys(tracked()).length; document.getElementById("trackCount").textContent = n || ""; }
const trackBtn = (id, kind, title, company, url) =>
  `<button class="btn ${tracked()[id] ? "on" : ""}" data-act="track" data-id="${esc(id)}" data-kind="${kind}" data-title="${esc(title)}" data-company="${esc(company)}" data-url="${esc(url)}">${tracked()[id] ? "★ Saved" : "☆ Save"}</button>`;

// =================================================================== JOBS
const GROUPS = {
  "": "Any company type",
  big: "Big tech & global product", ai: "AI labs & AI startups", india: "Indian unicorns & product",
  quant: "Quant / trading", mass: "Mass recruiters & IT services", other: "Other (job boards)",
};
const CAT_GROUP = { bigtech: "big", "global-product": "big", "remote-global": "big", semis: "big", "finance-mnc": "big",
  "ai-lab": "ai", "ai-startup": "ai", "india-ai": "ai", "india-unicorn": "india", "india-saas": "india", "india-startup": "india",
  "india-deeptech": "india", quant: "quant", "it-services": "mass", "mass-recruiter": "mass" };
const JOB_DEFAULT = { q: "", fam: "", type: "", where: "", elig: "", minPay: 0, posted: false, age: "", group: "", fresher: false, visa: false, aifin: false, sort: "score" };
const JOB_PRESETS = {
  "Highest pay (India-eligible)": { sort: "pay", elig: "yes" },
  "AI / ML roles": { fam: "ai-ml" },
  "🛂 Visa sponsorship": { visa: true },
  "🏦 AI + Finance": { aifin: true },
  "Part-time / contract": { type: "part-time" },
  "Internships": { type: "intern" },
  "Remote, worldwide": { where: "remote" },
  "Indian product cos (Flipkart, CRED…)": { group: "india" },
  "Big tech & global": { group: "big" },
  "Mass recruiters (TCS, Infosys, Jio…)": { group: "mass" },
  "New in last 24h": { age: "1", sort: "new" },
  "Deadline soon": { sort: "deadline" },
};
function jobMatch(j, f) {
  if (f.q) { const hay = `${j.title} ${j.company} ${j.location} ${j.department || ""}`.toLowerCase(); if (!f.q.toLowerCase().split(/\s+/).every((w) => hay.includes(w))) return false; }
  if (f.fam && j.role_family !== f.fam) return false;
  if (f.type === "intern" && j.employment_type !== "intern" && j.seniority !== "intern") return false;
  if (f.type === "full-time" && (j.employment_type === "intern" || j.seniority === "intern" || j.employment_type === "part-time")) return false;
  if (f.type === "part-time" && j.employment_type !== "part-time" && j.employment_type !== "contract") return false;
  const india = (j.countries || []).includes("IN");
  if (f.where === "india" && !india) return false;
  if (f.where === "remote" && !(j.remote === "remote" && ["worldwide", "india", "apac", ""].includes(j.remote_scope || ""))) return false;
  if (f.where === "anyremote" && j.remote !== "remote") return false;
  if (f.techOnly && !["ai-ml", "swe", "data", "quant", "devops", "security", "qa"].includes(j.role_family)) return false;
  if (f.where === "abroad" && (india || j.remote === "remote")) return false;
  if (f.elig === "yes" && j.eligible_india !== "yes") return false;
  if (f.elig === "reloc" && !["yes", "relocation"].includes(j.eligible_india)) return false;
  if (f.minPay && midLpa(j.comp) < f.minPay) return false;
  if (f.posted && (!j.comp || j.comp.source !== "posted")) return false;
  if (f.age) { const a = days(j.posted_at || j.first_seen); if (a === null || a > +f.age) return false; }
  if (f.group) { const g = CAT_GROUP[j.cat] || "other"; if (g !== f.group) return false; }
  if (f.fresher && (j.fresher_fit || 0) < 0.8) return false;
  if (f.visa && !j.visa_sponsorship) return false;
  if (f.aifin && !j.aifin) return false;
  return true;
}
const SORTS = {
  score: (a, b) => b.score - a.score,
  pay: (a, b) => (b.confirmed !== false) - (a.confirmed !== false) || midLpa(b.comp) - midLpa(a.comp) || b.score - a.score, // unconfirmed roles last
  new: (a, b) => (Date.parse(b.posted_at || b.first_seen) || 0) - (Date.parse(a.posted_at || a.first_seen) || 0),
  deadline: (a, b) => (Date.parse(a.deadline) || 9e15) - (Date.parse(b.deadline) || 9e15),
};
function liveBadge(l) {
  if (!l || !l.status || l.status === "unknown") return "";
  if (l.status === "open") return `<span class="b" title="Checked ${esc(l.via || "")}: ${esc(l.why || "")}">✔ verified open ${ago(l.checked_at)}</span>`;
  return `<span class="b dl" title="${esc(l.why || "")}">⚠ may be closed</span>`;
}
function jobCard(j) {
  const parts = j.score_parts || {};
  const tip = Object.entries(parts).map(([k, v]) => `${k}: ${v}`).join("\n");
  const elig = { yes: "✅ open to India", relocation: "✈️ visa/relocation", maybe: "❓ check location", abroad: "✈️ abroad", no: "⛔ not India" }[j.eligible_india] || "";
  const posted = j.posted_at ? `posted ${ago(j.posted_at)}` : `seen ${ago(j.first_seen)}`;
  const exp = j.experience_years ? `${j.experience_years[0]}${j.experience_years[1] && j.experience_years[1] !== j.experience_years[0] ? "–" + j.experience_years[1] : "+"} yrs` : "";
  const email = (j.emails || [])[0];
  const mailBtn = `<button class="btn" data-act="email" data-company="${esc(j.company)}" data-role="${esc(j.title)}" data-to="${esc(email || "")}">✉️ Cold email</button>`;
  return `<div class="card ${isNew(j) ? "new" : ""}" data-id="${esc(j.id)}">
    <div class="row"><div style="flex:1;min-width:240px">
      <div class="title">${link(j.url, esc(j.title.slice(0, 140)))}</div>
      <div class="sub"><b>${esc(j.company)}</b> · ${esc((j.location || "").slice(0, 90) || "—")} · <span class="small">${posted} · via ${esc(j.source)}</span></div>
      <div class="badges">${isNew(j) ? '<span class="b new">NEW</span>' : ""}${(j.perks || []).map((t) => `<span class="b perk">${esc(t)}</span>`).join("")}${j.bond ? '<span class="b dl" title="Listed because it states top pay and offers three or more good things">📝 bond</span>' : ""}${pay(j.comp)}
        <span class="b ${j.role_family === "ai-ml" ? "ai" : ""}">${esc(j.role_family)}</span>
        <span class="b">${esc(j.seniority || "")}${exp ? " · " + exp : ""}</span>
        ${!j.why ? "" : j.confirmed === false ? `<span class="b est" title="Check the requirements before you apply">⚠ ${esc(j.why)}</span>`
          : `<span class="b pay" title="Why this counts as a fresher role">🎓 ${esc(j.why)}</span>`}
        ${j.employment_type ? `<span class="b">${esc(j.employment_type)}</span>` : ""}
        ${j.remote ? `<span class="b">${esc(j.remote)}${j.remote_scope && j.remote_scope !== "unspecified" ? " · " + esc(j.remote_scope) : ""}</span>` : ""}
        ${elig ? `<span class="b">${elig}</span>` : ""}
        ${j.deadline ? `<span class="b dl">⏰ ${fmtDate(j.deadline)} (${until(j.deadline)})</span>` : ""}
        ${liveBadge(j.live)}
      </div></div>
      <div class="score" title="${esc(tip)}">${Math.round(j.score)}<small>score</small></div></div>
    <div class="actions">${link(j.apply_url || j.url, "Apply ↗", "btn primary")}${mailBtn}${trackBtn(j.id, "job", j.title, j.company, j.url)}</div>
    ${j.aifin && j.aifin !== "AI + finance" ? `<div class="small muted">🏦 ${esc(j.aifin.slice(0, 200))}</div>` : ""}
    <details class="more"><summary>3 people to email · same role on other sites · details</summary>
      ${peopleBlock(j.company, { email })}${boardsBlock(j.company, j.title)}
      ${j.snippet ? `<div class="snippet">${esc(j.snippet)}…</div>` : ""}</details></div>`;
}
const REMOTE_DEFAULT = { ...JOB_DEFAULT, where: "remote", techOnly: true };
const REMOTE_PRESETS = {
  "Remote AI / ML (open to India)": { where: "remote", fam: "ai-ml" },
  "Remote AI / ML (any country)": { where: "anyremote", fam: "ai-ml" },
  "Remote tech, highest pay": { where: "remote", sort: "pay" },
  "Remote tech, any country, highest pay": { where: "anyremote", sort: "pay" },
  "Remote internships": { where: "anyremote", type: "intern" },
  "Remote full-time (open to India)": { where: "remote", type: "full-time" },
  "Remote, new in 3 days": { where: "anyremote", age: "3", sort: "new" },
};
const AIFIN_DEFAULT = { ...JOB_DEFAULT, aifin: true };
const AIFIN_PRESETS = {
  "Visa sponsorship": { aifin: true, visa: true },
  "Highest pay": { aifin: true, sort: "pay" },
  "In India": { aifin: true, where: "india" },
  "Remote": { aifin: true, where: "anyremote" },
  "Abroad": { aifin: true, where: "abroad" },
  "Full-time": { aifin: true, type: "full-time" },
  "Internships": { aifin: true, type: "intern" },
  "Quant / trading": { aifin: true, fam: "quant" },
  "New in 3 days": { aifin: true, age: "3", sort: "new" },
};
const VISA_DEFAULT = { ...JOB_DEFAULT, visa: true };
const VISA_PRESETS = {
  "AI + Finance": { visa: true, aifin: true },
  "Highest pay": { visa: true, sort: "pay" },
  "Full-time": { visa: true, type: "full-time" },
  "Internships": { visa: true, type: "intern" },
  "AI / ML": { visa: true, fam: "ai-ml" },
  "New in 3 days": { visa: true, age: "3", sort: "new" },
};
const JOB_TABS = {
  jobs: { presets: JOB_PRESETS, def: JOB_DEFAULT, note: "" },
  aifin: { presets: AIFIN_PRESETS, def: AIFIN_DEFAULT, lock: { aifin: true },
    note: "Beginner openings at companies that combine AI and finance, anywhere in the world. Some postings abroad do not mention visas: those say so, so ask before you spend time on them. All the companies are listed below the openings." },
  visa: { presets: VISA_PRESETS, def: VISA_DEFAULT, lock: { visa: true }, note: "Beginner jobs whose own posting offers visa sponsorship. A job list's claim alone does not count." },
  remote: { presets: REMOTE_PRESETS, def: REMOTE_DEFAULT, note: 'Remote AI / ML / software jobs. "Open to India" = remote worldwide, India or APAC. "Any country" also shows remote roles limited to one country (US-only etc.): check the location before applying.' },
};
const REGION = (() => { try { return new Intl.DisplayNames(["en"], { type: "region" }); } catch { return null; } })();
const countryName = (c) => { try { return (c && REGION && REGION.of(c)) || c || ""; } catch { return c; } };
function firmRows() {
  const q = (document.getElementById("firmQ") || {}).value || "", words = q.toLowerCase();
  const rows = (D.aifin || []).filter((c) => !words || `${c.name} ${c.what} ${c.segment} ${countryName(c.country)} ${c.place}`.toLowerCase().includes(words));
  document.getElementById("firmCount").textContent = `${rows.length} AI + finance companies${rows.length > firmsShown ? `, showing ${firmsShown}` : ""}`;
  document.getElementById("firms").innerHTML = rows.slice(0, firmsShown).map((c) => `<tr>
    <td><b>${esc(c.name)}</b><div class="small muted">${esc([countryName(c.country) || c.place, c.segment].filter(Boolean).join(" · "))}</div></td><td class="small">${esc(c.what)}</td>
    <td>${c.fresher_roles ? `<b class="ok">${c.fresher_roles}</b>` : "0"}<span class="small muted"> of ${c.watched ? c.open_roles : "?"}</span></td>
    <td class="small">${link(c.careers_url, "Careers")} · ${link(L.people(c.name, "recruiter OR talent acquisition"), "Recruiter")} · ${link(L.people(c.name, "founder OR CTO"), "Founder")}</td>
    <td class="small">${c.watched ? "✔ watched" : '<span class="muted">open its page</span>'}</td></tr>`).join("");
  document.getElementById("firmMore").hidden = rows.length <= firmsShown;
}
let firmsShown = 60;
function renderJobs(el, key = "jobs") {
  const remoteTab = key === "remote", T = JOB_TABS[key];
  const P = T.presets;
  const f = { ...T.def, ...LS.get("f." + key, {}), ...(T.lock || {}) };
  el.innerHTML = `${T.note ? `<div class="note">${esc(T.note)}</div>` : ""}<div class="presets">${Object.keys(P).map((p) => `<button class="chip" data-preset="${esc(p)}">${esc(p)}</button>`).join("")}
      <button class="chip" data-preset="">Reset</button></div>
    <div class="filters">
      <input type="search" data-f="q" placeholder="Search title, company, city…" value="${esc(f.q)}">
      <select data-f="fam">${opt(f.fam, [["", "Any role"], ["ai-ml", "AI / ML"], ["swe", "Software eng."], ["data", "Data"], ["quant", "Quant"], ["devops", "DevOps / SRE"], ["security", "Security"], ["qa", "QA / SDET"]])}</select>
      <select data-f="type">${opt(f.type, [["", "Full-time + intern"], ["full-time", "Full-time only"], ["intern", "Internships only"], ["part-time", "Part-time / contract"]])}</select>
      <select data-f="where">${opt(f.where, [["", "Anywhere"], ["india", "In India"], ["remote", "Remote (worldwide / India / APAC)"], ["anyremote", "Remote (any country)"], ["abroad", "Abroad, on-site"]])}</select>
      <select data-f="elig">${opt(f.elig, [["", "Any eligibility"], ["yes", "Open to India-based"], ["reloc", "India-based or relocation"]])}</select>
      <select data-f="group">${opt(f.group, Object.entries(GROUPS))}</select>
      <select data-f="age">${opt(f.age, [["", "Any date"], ["1", "Last 24h"], ["3", "Last 3 days"], ["7", "Last week"], ["30", "Last 30 days"]])}</select>
      <label>Min pay <input type="number" min="0" max="200" step="1" data-f="minPay" value="${f.minPay || ""}" placeholder="LPA" style="width:70px"></label>
      <label><input type="checkbox" data-f="posted" ${f.posted ? "checked" : ""}> pay posted</label>
      ${remoteTab ? `<label><input type="checkbox" data-f="techOnly" ${f.techOnly ? "checked" : ""}> tech roles only</label>` : ""}
      ${key === "visa" ? "" : `<label><input type="checkbox" data-f="visa" ${f.visa ? "checked" : ""}> visa sponsorship</label>`}
      ${key === "aifin" ? "" : `<label><input type="checkbox" data-f="aifin" ${f.aifin ? "checked" : ""}> AI + Finance</label>`}
      <select data-f="sort">${opt(f.sort, [["score", "Sort: best match"], ["pay", "Sort: highest pay"], ["new", "Sort: newest"], ["deadline", "Sort: deadline"]])}</select>
    </div><div class="count" id="count"></div><div class="list" id="list"></div>${key !== "aifin" ? "" : `<h2 style="margin-top:28px">All AI + finance companies</h2>
      <div class="filters"><input type="search" id="firmQ" placeholder="Company, country, what it does…"></div><div class="count" id="firmCount"></div>
      <div class="tablewrap"><table><thead><tr><th>Company</th><th>What it does</th><th>Beginner roles</th><th>Links</th><th>Openings</th></tr></thead><tbody id="firms"></tbody></table></div>
      <button class="btn more-btn" data-act="moreFirms" id="firmMore">Show more companies</button>`}`;
  const rows = D.jobs.filter((j) => jobMatch(j, f)).sort(SORTS[f.sort] || SORTS.score);
  paint(key, rows, jobCard, `${rows.length} of ${D.jobs.length} open roles · work culture: open a card → Glassdoor / AmbitionBox`);
  if (key === "aifin") firmRows();
}

// ================================================================ FUNDING
const FUND_DEFAULT = { q: "", region: "", size: "", ai: false, status: "", age: "30", tech: true, hiring: false };
const FUND_PRESETS = {
  "AI startups in India (funded / raising)": { region: "india", ai: true, age: "60" },
  "Software startups in India": { region: "india", age: "60" },
  "Funded India startups < 50 people": { region: "india", size: "50", status: "raised", age: "60" },
  "Funded India AI startups < 50 people": { region: "india", size: "50", ai: true, status: "raised", age: "60" },
  "< 100 people, about to raise": { size: "100", status: "in-talks", age: "60" },
  "Small US / UK / EU startups, just funded": { region: "west", size: "100", age: "7" },
  "US / UK / EU, about to raise": { region: "west", status: "in-talks", age: "60" },
  "US / UK / EU AI, < 100, funded": { region: "west", ai: true, size: "100", status: "raised", age: "30" },
  "Last 24 hours": { age: "1" },
};
const WEST = new Set(["us", "uk", "europe", "canada"]);
function teamOk(e, max) {
  if (e.headcount) return e.headcount <= max;
  const band = e.headcount_band || "";
  if (max >= 100) return ["<20", "20-50", "50-100"].includes(band) || (!band && e.small);
  if (max >= 50) return ["<20", "20-50"].includes(band);
  return band === "<20";
}
function fundMatch(e, f) {
  if (f.q && !`${e.company} ${e.headline} ${(e.investors || []).join(" ")}`.toLowerCase().includes(f.q.toLowerCase())) return false;
  if (f.region === "west" ? !WEST.has(e.region) : f.region && e.region !== f.region) return false;
  if (f.size && !teamOk(e, +f.size)) return false;
  if (f.ai && !(e.sectors || []).includes("ai")) return false;
  if (f.status && e.status !== f.status) return false;
  if (f.age) { const a = days(e.published_at || e.first_seen); if (a !== null && a > +f.age) return false; }
  if (f.hiring && !(e.careers && e.careers.open_roles)) return false;
  return true;
}
function fundCard(e) {
  const when = e.published_at || e.first_seen;
  const team = e.headcount ? `~${esc(e.headcount)} people${e.headcount_source === "yc" ? " (YC)" : ""}` : e.headcount_band ? `${e.headcount_band} people (est. from stage)` : "team size unknown";
  const car = e.careers;
  const founder = (e.founders || [])[0];
  const news = `your ${e.round ? e.round.replace(/-/g, " ") + " " : ""}round`.replace("your round", "the new funding");
  const status = e.status === "in-talks" ? '<span class="b dl">🔮 in talks / about to raise</span>' : e.status === "filing" ? '<span class="b">filing</span>' : "";
  return `<div class="card ${isNew(e) ? "new" : ""}" data-id="${esc(e.id)}">
    <div class="row"><div style="flex:1;min-width:240px">
      <div class="title">${esc(e.company)} ${e.yc ? `<span class="b" title="Y Combinator">YC ${esc(e.yc.batch || "")}</span>` : ""}</div>
      <div class="sub">${link(e.url, esc(e.headline))}</div>
      <div class="badges">${isNew(e) ? '<span class="b new">NEW</span>' : ""}${status}
        ${e.round ? `<span class="b pay">${esc(e.round.replace(/-/g, " "))}</span>` : ""}${e.amount_text ? `<span class="b pay">${esc(e.amount_text)}</span>` : ""}
        <span class="b">${esc(team)}</span><span class="b">🌍 ${esc(e.region || "?")}</span>
        ${(e.sectors || []).map((s) => `<span class="b ${s === "ai" ? "ai" : ""}">${esc(s)}</span>`).join("")}
        <span class="b">${ago(when)} · ${esc(e.source)}</span>
        ${car && car.open_roles ? `<span class="b pay">${car.open_roles} open roles${car.early_roles ? ` · ${car.early_roles} entry-level` : ""}</span>` : ""}
      </div>
      ${(e.investors || []).length ? `<div class="small muted" style="margin-top:6px">Investors: ${esc(e.investors.join(", "))}</div>` : ""}
    </div><div class="score" title="${esc(Object.entries(e.score_parts || {}).map(([k, v]) => `${k}: ${v}`).join("\n"))}">${Math.round(e.score || 0)}<small>score</small></div></div>
    <div class="actions">${car ? link(car.url, "Careers page ↗", "btn primary") : ""}${e.yc ? link(e.yc.jobs_url, "YC jobs ↗", "btn primary") : ""}
      <button class="btn" data-act="email" data-company="${esc(e.company)}" data-news="${esc(news)}" data-first="${esc(founder ? founder.name.split(" ")[0] : "")}">✉️ Cold email the founders</button>
      ${link(L.posts24(`"${e.company}" hiring`), "LinkedIn posts (24h)", "btn")}
      ${trackBtn("f:" + e.id, "company", "Funded: " + (e.round || "round"), e.company, (car && car.url) || e.url)}</div>
    ${car && car.match ? `<div class="small muted" style="margin-top:6px">⚠️ Careers board ${esc(car.match)}.</div>` : ""}
    <details class="more"><summary>3 people to email · job boards${(e.sources || []).length ? ` · ${e.sources.length} more articles` : ""}</summary>
      ${peopleBlock(e.company, { domain: e.domain, founder })}${boardsBlock(e.company)}
      ${car && car.roles ? `<h3>Roles on their board</h3>${car.roles.map((r) => `<div>${link(r.url, esc(r.title))} <span class="muted small">${esc(r.location || "")}</span></div>`).join("")}` : ""}
      ${(e.sources || []).map((s) => `<div class="small">${link(s.url, esc(s.headline || s.name))} <span class="muted">${esc(s.name)}</span></div>`).join("")}
    </details></div>`;
}
function renderFunding(el) {
  const f = { ...FUND_DEFAULT, ...LS.get("f.funding", {}) };
  el.innerHTML = `<div class="note">The Reddit method: when a small startup announces funding, it's about to hire. Email <b>3 people</b> (founder, a senior engineer, the recruiter) within a day or two. Small startups (≤100 people) get an instant alert on your phone and email.</div>
    <div class="presets">${Object.keys(FUND_PRESETS).map((p) => `<button class="chip" data-preset="${esc(p)}">${esc(p)}</button>`).join("")}<button class="chip" data-preset="">Reset</button></div>
    <div class="filters">
      <input type="search" data-f="q" placeholder="Company, investor…" value="${esc(f.q)}">
      <select data-f="region">${opt(f.region, [["", "Whole world"], ["india", "India"], ["west", "US + UK + Europe + Canada"], ["us", "US"], ["uk", "UK"], ["europe", "Europe"], ["canada", "Canada"], ["israel", "Israel"], ["apac", "APAC"], ["global", "Unclear region"]])}</select>
      <select data-f="size">${opt(f.size, [["", "Any team size"], ["20", "< 20 people"], ["50", "≤ 50 people"], ["100", "≤ 100 people"]])}</select>
      <select data-f="status">${opt(f.status, [["", "Raised or about to"], ["raised", "Raised"], ["in-talks", "In talks / about to raise"]])}</select>
      <select data-f="age">${opt(f.age, [["1", "Last 24h"], ["3", "Last 3 days"], ["7", "Last week"], ["30", "Last 30 days"], ["60", "Last 60 days"], ["", "All"]])}</select>
      <label><input type="checkbox" data-f="ai" ${f.ai ? "checked" : ""}> AI only</label>
      <label><input type="checkbox" data-f="hiring" ${f.hiring ? "checked" : ""}> has open roles</label>
    </div><div class="count" id="count"></div><div class="list" id="list"></div>`;
  const rows = D.funding.filter((e) => fundMatch(e, f)).sort((a, b) => (Date.parse(b.published_at || b.first_seen) || 0) - (Date.parse(a.published_at || a.first_seen) || 0));
  paint("funding", rows, fundCard, `${rows.length} of ${D.funding.length} funding rounds · team size marked “est.” is a guess from the round`);
}

// ===================================================================== YC
const YC_DEFAULT = { q: "", region: "", size: "", hiring: false, ai: false, raising: false, remote: false, fresher: false, sort: "hiring" };
const YC_PRESETS = {
  "Has fresher / intern roles open": { fresher: true },
  "US, < 50 people": { region: "us", size: "49" },
  "US, < 100 people": { region: "us", size: "99" },
  "US, raising now (latest batches)": { region: "us", raising: true, sort: "batch" },
  "US, hiring now": { region: "us", hiring: true },
  "AI & tech < 50, hiring (worldwide)": { ai: true, hiring: true, size: "49" },
  "AI & tech < 100, hiring (worldwide)": { ai: true, hiring: true, size: "99" },
  "Europe / UK, hiring": { region: "europe", hiring: true },
  "Remote-friendly, hiring": { remote: true, hiring: true },
  "YC India, < 50 people": { region: "india", size: "49" },
  "YC India, ≤ 100 people": { region: "india", size: "100" },
  "YC India, hiring now": { region: "india", hiring: true },
  "All latest batches (raising now)": { raising: true, sort: "batch" },
};
const SEASON = { winter: 0, spring: 1, summer: 2, fall: 3, autumn: 3 };
function batchKey(b) { const m = /(\w+)\s+(\d{4})/.exec(b || ""); return m ? +m[2] * 4 + (SEASON[m[1].toLowerCase()] ?? 0) : 0; }
function ycCard(c) {
  return `<div class="card" data-id="${esc(c.slug)}"><div class="row"><div style="flex:1;min-width:240px">
      <div class="title">${link(c.url, esc(c.name))} <span class="b">YC ${esc(c.batch || "")}</span></div>
      <div class="sub">${esc(c.one_liner || "")}</div>
      <div class="badges">${c.team_size ? `<span class="b">${esc(c.team_size)} people</span>` : '<span class="b">team size ?</span>'}
        ${c.hiring ? '<span class="b pay">hiring</span>' : ""}${c.fresher_roles ? `<span class="b pay">🎓 ${c.fresher_roles} fresher / intern role${c.fresher_roles > 1 ? "s" : ""}</span>` : ""}${c.ai ? '<span class="b ai">AI</span>' : ""}${c.us ? '<span class="b">🇺🇸 US</span>' : ""}${c.europe ? '<span class="b">🇪🇺 Europe/UK</span>' : ""}${c.india ? '<span class="b">🇮🇳 India</span>' : ""}${c.remote ? '<span class="b">remote-friendly</span>' : ""}
        ${c.raising_now ? '<span class="b dl">🔮 latest batch: raising now</span>' : ""}${c.funded_recently ? '<span class="b pay">funding in the news</span>' : ""}
        ${c.locations ? `<span class="b">📍 ${esc(c.locations.slice(0, 60))}</span>` : ""}${c.stage ? `<span class="b">${esc(c.stage)}</span>` : ""}</div></div></div>
    <div class="actions">${link(c.jobs_url, "YC jobs ↗", "btn primary")}${c.careers_url ? link(c.careers_url, `Careers${c.open_roles ? " (" + c.open_roles + ")" : ""} ↗`, "btn") : ""}${link(c.website, "Website", "btn")}
      <button class="btn" data-act="email" data-company="${esc(c.name)}">✉️ Cold email</button>${trackBtn("yc:" + c.slug, "company", "YC " + (c.batch || ""), c.name, c.jobs_url)}</div>
    <details class="more"><summary>3 people to email · job boards</summary>${peopleBlock(c.name, { domain: (c.website || "").replace(/^https?:\/\/(www\.)?/, "").split("/")[0] })}${boardsBlock(c.name)}
      <div class="small muted" style="margin-top:6px">Founder names are on the ${link(c.url, "YC company page")}.</div></details></div>`;
}
function renderYC(el) {
  const f = { ...YC_DEFAULT, ...LS.get("f.yc", {}) };
  el.innerHTML = `<div class="presets">${Object.keys(YC_PRESETS).map((p) => `<button class="chip" data-preset="${esc(p)}">${esc(p)}</button>`).join("")}<button class="chip" data-preset="">Reset</button></div>
    <div class="filters"><input type="search" data-f="q" placeholder="Name, product, industry…" value="${esc(f.q)}">
      <select data-f="region">${opt(f.region, [["", "Any region"], ["us", "US / North America"], ["europe", "Europe / UK"], ["india", "India"]])}</select>
      <select data-f="size">${opt(f.size, [["", "Any size"], ["10", "≤ 10"], ["20", "≤ 20"], ["49", "< 50"], ["50", "≤ 50"], ["99", "< 100"], ["100", "≤ 100"]])}</select>
      <label><input type="checkbox" data-f="hiring" ${f.hiring ? "checked" : ""}> hiring</label>
      <label><input type="checkbox" data-f="fresher" ${f.fresher ? "checked" : ""}> fresher roles open</label>
      <label><input type="checkbox" data-f="ai" ${f.ai ? "checked" : ""}> AI</label>
      <label><input type="checkbox" data-f="remote" ${f.remote ? "checked" : ""}> remote-friendly</label>
      <label><input type="checkbox" data-f="raising" ${f.raising ? "checked" : ""}> latest batch (${esc((D.yc.latest_batches || []).join(", "))})</label>
      <select data-f="sort">${opt(f.sort, [["hiring", "Sort: hiring first"], ["team", "Sort: team size"], ["batch", "Sort: newest batch"]])}</select>
    </div><div class="count" id="count"></div><div class="list" id="list"></div>`;
  const q = f.q.toLowerCase();
  const rows = D.yc.companies.filter((c) => (!f.region || (f.region === "india" ? c.india : c[f.region])) && (!f.remote || c.remote) && (!f.size || (c.team_size && c.team_size <= +f.size)) && (!f.hiring || c.hiring) && (!f.fresher || c.fresher_roles)
      && (!f.ai || c.ai) && (!f.raising || c.raising_now) && (!q || `${c.name} ${c.one_liner} ${(c.industries || []).join(" ")}`.toLowerCase().includes(q)))
    .sort(f.sort === "hiring" ? (a, b) => (b.hiring - a.hiring) || (b.raising_now - a.raising_now) || (a.team_size || 1e9) - (b.team_size || 1e9) : f.sort === "batch" ? (a, b) => (b.raising_now - a.raising_now) || batchKey(b.batch) - batchKey(a.batch) : (a, b) => (a.team_size || 1e9) - (b.team_size || 1e9));
  paint("yc", rows, ycCard, `${rows.length} companies · source: community YC directory (yc-oss), team size as listed on YC`);
}

// ================================================================ EVENTS
const EV_DEFAULT = { q: "", pri: "", region: "", ai: false, online: false, kind: "", otype: "", live: false, grad: true, sort: "score" };
const EX_DEFAULT = { ...EV_DEFAULT, sort: "live" };
const EXAM_PRESETS = {
  "Open now": { live: true },
  "India govt / PSU": { otype: "gov" },
  "Mass recruiters": { otype: "mass-recruiter" },
  "Big tech / quant": { otype: "bigq" },
  "Global programmes (GSoC, Outreachy, LFX, MLH…)": { kind: "fellowship" },
};
const BIGQ = new Set(["big-tech", "quant", "ai-lab", "indian-unicorn", "indian-product"]);
const evClose = (e) => Date.parse(e.registration_close || e.end || "") || 9e15;
const EV_SORTS = {
  live: (a, b) => (a.status === "expected") - (b.status === "expected") || evClose(a) - evClose(b) || (b.score || 0) - (a.score || 0),
  deadline: (a, b) => evClose(a) - evClose(b) || (b.score || 0) - (a.score || 0),
  new: (a, b) => (Date.parse(b.first_seen) || 0) - (Date.parse(a.first_seen) || 0),
  score: (a, b) => (b.score || 0) - (a.score || 0),
};
const EV_PRESETS = {
  "Jobs / PPIs for winners": { pri: "P1" },
  "Big-company AI/ML/dev hackathons": { pri: "P2", ai: false },
  "Winnable (online, small field)": { pri: "P3", online: true },
  "India": { region: "india" },
  "AI / ML only": { ai: true },
};
function evCard(e) {
  const close = e.registration_close || e.end || e.start;
  const pcls = { P1: "p1", P2: "p2", P3: "p3" }[e.priority] || "";
  const plabel = { P1: "P1 · job / PPI", P2: "P2 · big-company AI/dev", P3: "P3 · winnable" }[e.priority] || "";
  return `<div class="card" data-id="${esc(e.id)}"><div class="row"><div style="flex:1;min-width:240px">
      <div class="title">${link(e.url, esc(e.name))}</div>
      <div class="sub">${esc(e.organizer || "")}${e.location ? " · " + esc(e.location) : ""}${e.mode ? " · " + esc(e.mode) : ""} · <span class="small">via ${esc(e.source)}</span></div>
      <div class="badges">${plabel ? `<span class="b ${pcls}">${plabel}</span>` : ""}
        ${close ? `<span class="b dl">⏰ ${esc(fmtDate(close))}${until(close) ? " (" + until(close) + ")" : ""}</span>` : e.extra && e.extra.typical_window ? `<span class="b dl">🗓 ${esc(e.extra.typical_window)}</span>` : ""}
        ${e.status === "expected" ? '<span class="b">recurring: check dates</span>' : ""}
        ${{ yes: '<span class="b pay">🎓 graduates OK</span>', depends: '<span class="b" title="Often limited to certain graduation years: check the eligible batch">❓ check batch</span>', no: '<span class="b" title="Only for currently enrolled students">⛔ students only</span>' }[e.graduate_ok] || ""}
        ${e.category === "ai-ml" ? '<span class="b ai">AI/ML</span>' : ""}${e.prizes ? `<span class="b pay">🏆 ${esc(String(e.prizes).slice(0, 60))}</span>` : ""}
        ${e.participants ? `<span class="b">${esc(e.participants)} registered</span>` : ""}${e.package_lpa ? `<span class="b pay">${esc(e.package_lpa)}</span>` : ""}
        ${e.region ? `<span class="b">🌍 ${esc(e.region)}</span>` : ""}</div>
      ${e.priority_reason ? `<div class="small muted" style="margin-top:6px">${esc(e.priority_reason)}${e.extra && e.extra.link_note ? " · link " + esc(e.extra.link_note) : ""}</div>` : ""}
      ${e.extra && e.extra.note ? `<div class="small muted">${esc(e.extra.note)}</div>` : ""}
    </div><div class="score">${Math.round(e.score || 0)}<small>score</small></div></div>
    <div class="actions">${link(e.registration_url || e.url, "Open ↗", "btn primary")}${trackBtn("e:" + e.id, e.kind, e.name, e.organizer || "", e.url)}</div></div>`;
}
function renderEvents(el, exams) {
  const key = exams ? "exams" : "events";
  const f = { ...(exams ? EX_DEFAULT : EV_DEFAULT), ...LS.get("f." + key, {}) };
  const hiring = (e) => e.kind === "exam" || e.kind === "fellowship" || (e.source === "curated" && /job|ppi|interview|recruiter/i.test(e.job_outcome || "")) || /hiring challenge|hiring hackathon|recruitment/i.test(e.name || "");
  const now = Date.now();
  // registration over (curated 'expected' entries recur every year, so they stay)
  const past = (e) => e.status !== "expected" && (Date.parse(e.registration_close || e.end || "") || 9e15) < now;
  const base = D.events.filter((e) => !past(e) && (exams ? hiring(e) : e.kind !== "exam" && e.kind !== "fellowship"));
  const P = exams ? EXAM_PRESETS : EV_PRESETS;
  el.innerHTML = `${exams ? `<div class="note">Hiring exams, fresher drives, government/PSU tech exams and company hiring challenges (Flipkart GRiD, Amazon ML, quant contests…). These recur every year with shifting dates, so each one links to the official careers page: check it for the current drive. Packages are approximate published figures.</div>` : ""}
    <div class="presets">${Object.keys(P).map((p) => `<button class="chip" data-preset="${esc(p)}">${esc(p)}</button>`).join("")}<button class="chip" data-preset="">Reset</button></div>
    <div class="filters"><input type="search" data-f="q" placeholder="Search…" value="${esc(f.q)}">
      ${exams ? `<select data-f="kind">${opt(f.kind, [["", "Exams + hiring challenges"], ["exam", "Hiring exams only"], ["fellowship", "Fellowships / open-source programmes"], ["hackathon", "Hiring hackathons"], ["contest", "Recruiting contests"]])}</select>
      <select data-f="otype">${opt(f.otype, [["", "Any employer"], ["gov", "Government / PSU"], ["mass-recruiter", "Mass recruiters"], ["bigq", "Big tech / quant / AI labs"], ["big-tech", "Big tech"], ["quant", "Quant / trading"], ["bank", "Banks"], ["platform", "Platforms"]])}</select>` : `<select data-f="pri">${opt(f.pri, [["", "Any priority"], ["P1", "P1: jobs / PPIs"], ["P2", "P2: big company AI/dev"], ["P3", "P3: winnable"]])}</select>
      <select data-f="kind">${opt(f.kind, [["", "Hackathons + contests"], ["hackathon", "Hackathons"], ["contest", "Coding contests"]])}</select>`}
      <select data-f="region">${opt(f.region, [["", "India + global"], ["india", "India"], ["global", "Global"]])}</select>
      ${exams ? `<label><input type="checkbox" data-f="live" ${f.live ? "checked" : ""}> open / announced now</label>` : `<label><input type="checkbox" data-f="ai" ${f.ai ? "checked" : ""}> AI/ML</label><label><input type="checkbox" data-f="online" ${f.online ? "checked" : ""}> online</label>`}
      <label title="Hide programmes limited to currently enrolled students"><input type="checkbox" data-f="grad" ${f.grad ? "checked" : ""}> open to graduates</label>
      <select data-f="sort">${opt(f.sort, [["live", "Sort: live / open first"], ["deadline", "Sort: deadline"], ["new", "Sort: newest"], ["score", "Sort: best match"]])}</select>
    </div><div class="count" id="count"></div><div class="list" id="list"></div>`;
  const q = f.q.toLowerCase();
  const rows = base.filter((e) => (!f.pri || e.priority === f.pri) && (!f.kind || e.kind === f.kind) && (!f.otype || (f.otype === "bigq" ? BIGQ.has(e.organizer_type) : e.organizer_type === f.otype)) && (!f.region || e.region === f.region)
      && (!f.ai || e.category === "ai-ml") && (!f.online || e.mode === "online") && (!f.live || e.status !== "expected") && (!f.grad || e.graduate_ok !== "no")
      && (!q || `${e.name} ${e.organizer}`.toLowerCase().includes(q)))
    .sort(EV_SORTS[f.sort] || EV_SORTS.score);
  paint(key, rows, evCard, `${rows.length} ${exams ? "exams / drives / programmes" : "hackathons & contests"}${f.grad ? " · students-only programmes hidden" : ""}`);
}

// ============================================================== COMPANIES
function renderCompanies(el) {
  const f = { q: "", group: "", board: false, sort: "pay", ...LS.get("f.companies", {}) };
  el.innerHTML = `<div class="note">Pay tiers are approximate first-year fresher CTC in India (S ≥ 45 LPA, A 25–45, B 15–25, C 8–15, D 3.5–8). Use them to prioritise, then confirm on levels.fyi / AmbitionBox. Culture: Glassdoor &amp; AmbitionBox links per company.</div>
    <div class="filters"><input type="search" data-f="q" placeholder="Company…" value="${esc(f.q)}">
      <select data-f="group">${opt(f.group, Object.entries(GROUPS).filter(([k]) => k !== "other"))}</select>
      <label><input type="checkbox" data-f="board" ${f.board ? "checked" : ""}> tracked career page</label>
      <select data-f="sort">${opt(f.sort, [["pay", "Sort: pay tier"], ["roles", "Sort: matching roles"], ["name", "Sort: name"]])}</select></div>
    <div class="count" id="count"></div><div class="tablewrap"><table><thead><tr><th>Company</th><th>Pay tier (fresher)</th><th>Open roles</th><th>For you</th><th>Links</th><th>People</th></tr></thead><tbody id="tbody"></tbody></table></div>`;
  const q = f.q.toLowerCase();
  const rows = D.companies.filter((c) => (!q || c.name.toLowerCase().includes(q)) && (!f.group || CAT_GROUP[c.cat] === f.group) && (!f.board || c.ats))
    .sort(f.sort === "roles" ? (a, b) => b.matching_roles - a.matching_roles : f.sort === "name" ? (a, b) => a.name.localeCompare(b.name) : (a, b) => (b.lpa_high || 0) - (a.lpa_high || 0) || (b.lpa_low || 0) - (a.lpa_low || 0));
  document.getElementById("count").textContent = `${rows.length} companies`;
  document.getElementById("tbody").innerHTML = rows.map((c) => `<tr>
      <td><b>${esc(c.name)}</b><div class="small muted">${esc(c.cat || "")}${c.domain ? " · " + esc(c.domain) : ""}</div></td>
      <td>${c.tier ? `<b>${esc(c.tier)}</b> · ₹${c.lpa_low}–${c.lpa_high} LPA` : "—"}</td>
      <td>${c.ats ? `${c.open_roles || 0} <span class="small muted">(${esc(c.ats)})</span>` : '<span class="muted small">not tracked</span>'}</td>
      <td>${c.matching_roles ? `<a href="#jobs" data-act="jobsfor" data-company="${esc(c.name)}">${c.matching_roles} roles →</a>` : "—"}</td>
      <td class="small">${link(c.careers_url || (c.domain ? "https://" + c.domain + "/careers" : ""), "Careers")} · ${link(L.boards(c.name)[4][1], "Glassdoor")} · ${link(L.boards(c.name)[5][1], "AmbitionBox")} · ${link(L.boards(c.name)[0][1], "LinkedIn")}</td>
      <td class="small">${link(L.people(c.name, "recruiter OR talent acquisition"), "Recruiter")} · ${link(L.people(c.name, "senior software engineer"), "Sr. engineer")} · ${link(L.people(c.name, "founder OR CTO"), "Founder/CTO")}</td></tr>`).join("");
}

// ============================================================= DAILY HUNT
function renderLinks(el) {
  const today = new Date().toISOString().slice(0, 10);
  const sent = LS.get("sent", {})[today] || 0;
  const postKw = ["hiring software engineer fresher", "hiring AI engineer intern", "hiring SDE 2026 batch freshers", "hiring machine learning intern India",
    "hiring new grad software engineer", "hiring founding engineer India", "we are hiring freshers react node", "hiring GenAI engineer fresher"];
  const jobKw = [["Software Engineer", "India"], ["Machine Learning Engineer", "India"], ["AI Engineer", "India"], ["SDE Intern", "India"],
    ["Software Engineer New Grad", "Worldwide"], ["Machine Learning Intern", "Worldwide"]];
  const boards = [
    ["Wellfound (AngelList): SWE in India (all levels)", "https://wellfound.com/role/l/software-engineer/india"],
    ["Wellfound: ML engineer, remote (all levels)", "https://wellfound.com/role/r/machine-learning-engineer"],
    ["YC Work at a Startup", "https://www.workatastartup.com/jobs"],
    ["Naukri: software fresher", "https://www.naukri.com/software-engineer-fresher-jobs?experience=0"],
    ["Naukri: AI/ML fresher", "https://www.naukri.com/machine-learning-fresher-jobs?experience=0"],
    ["Indeed India: fresher SWE (24h)", "https://in.indeed.com/jobs?q=software+engineer+fresher&fromage=1"],
    ["Internshala: CS internships", "https://internshala.com/internships/computer-science-internship/"],
    ["Internshala: CS fresher jobs", "https://internshala.com/fresher-jobs/computer-science-jobs/"],
    ["Cutshort: fresher jobs", "https://cutshort.io/jobs/fresher-jobs"],
    ["Instahyre (all levels)", "https://www.instahyre.com/search-jobs/"],
    ["Unstop jobs (all levels)", "https://unstop.com/jobs"],
    ["HN Who's Hiring", "https://news.ycombinator.com/submitted?id=whoishiring"],
    ["Reddit r/developersIndia hiring (today)", "https://www.reddit.com/r/developersIndia/search/?q=hiring&sort=new&t=day"],
    ["Reddit r/bangalorejob (new, all levels)", "https://www.reddit.com/r/bangalorejob/new/"],
    ["Glassdoor India: new grad", "https://www.glassdoor.co.in/Job/india-new-grad-software-engineer-jobs-SRCH_IL.0,5_IN115_KO6,32.htm"],
  ];
  el.innerHTML = `<div class="grid2">
    <div class="card"><h2>Today's 20 emails</h2>
      <div class="progress"><div style="width:${Math.min(100, (sent / 20) * 100)}%"></div></div>
      <p><b style="font-size:22px">${sent}</b> / 20 sent today
        <button class="btn" data-act="sent" data-d="1">+1</button> <button class="btn" data-act="sent" data-d="-1">−1</button></p>
      <ol class="small"><li>Open <a href="#funding">Funded startups</a> → last 24h. For each: founder + senior engineer + recruiter.</li>
        <li>Open the LinkedIn "hiring" posts below (past 24h only) and email or DM the poster directly.</li>
        <li>Apply on the careers page too, then save it in the Tracker.</li></ol></div>
    <div class="card"><h2>LinkedIn "hiring" posts, last 24h</h2>${postKw.map((k) => `<div>${link(L.posts24(k), esc(k))}</div>`).join("")}</div>
    <div class="card"><h2>LinkedIn jobs, last 24h (intern + entry)</h2>${jobKw.map(([k, loc]) => `<div>${link(L.liJobs(k, loc, "&f_E=1%2C2"), esc(`${k} · ${loc}`))}</div>`).join("")}
      <div>${link(L.liJobs("Software Engineer", "Worldwide", "&f_E=1%2C2&f_WT=2"), "Remote entry-level SWE, worldwide")}</div></div>
    <div class="card"><h2>Other boards</h2>${boards.map(([n, u]) => `<div>${link(u, esc(n))}</div>`).join("")}</div></div>`;
}

// ================================================================ TRACKER
const STATUSES = ["saved", "applied", "emailed", "replied", "interview", "offer", "rejected"];
function renderTracker(el) {
  const t = tracked();
  const rows = Object.values(t).sort((a, b) => (b.saved_at || "").localeCompare(a.saved_at || ""));
  const counts = STATUSES.map((s) => `${s}: ${rows.filter((r) => r.status === s).length}`).join(" · ");
  el.innerHTML = `<div class="row"><h2>Tracker</h2><div><button class="btn" data-act="export">Export CSV</button></div></div>
    <div class="count">${rows.length} saved · ${counts}</div>
    ${rows.length ? `<div class="tablewrap"><table><thead><tr><th>What</th><th>Status</th><th>Notes</th><th></th></tr></thead><tbody>
    ${rows.map((r) => `<tr><td>${link(r.url, esc(r.title))}<div class="small muted">${esc(r.company)} · ${esc(r.kind)} · saved ${ago(r.saved_at)}</div></td>
      <td><select data-act="status" data-id="${esc(r.id)}">${opt(r.status, STATUSES.map((s) => [s, s]))}</select></td>
      <td><input data-act="note" data-id="${esc(r.id)}" value="${esc(r.note || "")}" placeholder="who you emailed, follow-up date…" style="width:100%"></td>
      <td><button class="btn" data-act="untrack" data-id="${esc(r.id)}">✕</button></td></tr>`).join("")}</tbody></table></div>` :
      '<p class="muted">Nothing saved yet. Use ☆ Save on any job, startup or hackathon.</p>'}
    <p class="small muted">Saved in this browser only (localStorage). Export regularly if you switch devices.</p>`;
}

// ================================================================ PROFILE
function renderProfile(el) {
  const p = LS.get("profile", {});
  el.innerHTML = `<div class="note">Fill this once. Every field has a copy button, so application forms become paste-paste-paste, and the ✉️ Cold email buttons use it to write the email for you.
      <b>It is stored only in this browser</b> and is never uploaded or put on the website.</div>
    <div class="grid2"><div class="card"><h2>Your details</h2><div class="kv">
      ${PROFILE_FIELDS.map(([k, label]) => `<label for="p_${k}">${esc(label)}</label><div style="display:flex;gap:6px">
        ${k === "pitch" || k === "skills" || k === "project" ? `<textarea id="p_${k}" data-p="${k}" style="min-height:60px">${esc(p[k] || "")}</textarea>` : `<input id="p_${k}" data-p="${k}" value="${esc(p[k] || "")}" style="flex:1">`}
        <button class="btn" data-act="copyfield" data-k="${k}">Copy</button></div>`).join("")}</div></div>
    <div class="card"><h2>Cold email template</h2>
      <p class="small muted">Placeholders: {company} {role_or_default} {first_name} {opener} and any field name, e.g. {name} {github} {resume}.</p>
      <textarea id="tpl" style="min-height:330px">${esc(LS.get("template", DEFAULT_TEMPLATE))}</textarea>
      <div class="actions"><button class="btn" data-act="tplreset">Reset template</button><button class="btn" data-act="copyall">Copy all details</button></div></div></div>`;
}

// ================================================================= STATUS
function renderStatus(el) {
  const m = D.meta || {};
  const h = { ...(m.health || {}) };
  const ff = m.funding_feeds || {};
  // green: answered and listed something; amber: nothing listed, or not set up; red: broken
  const cls = (v) => (/^(idle|skipped)|^ok \(0[ )]|\/ 0 items\)/.test(v) ? "warn" : String(v).startsWith("ok") ? "ok" : "err");
  const order = { err: 0, warn: 1, ok: 2 };
  const table = (o) => Object.entries(o).sort((a, b) => order[cls(a[1])] - order[cls(b[1])])
    .map(([k, v]) => `<tr><td>${esc(k)}</td><td class="${cls(v)}">${esc(v)}</td></tr>`).join("");
  const n = (c, o) => Object.values(o).filter((v) => cls(v) === c).length;
  const al = m.alerts || {}, last = al.last || {};
  const sent = Object.entries(last.result || {}).filter(([, v]) => !/^skipped/.test(v)).map(([k, v]) => `${k} ${v}`).join(" · ");
  el.innerHTML = `<div class="grid2"><div class="card"><h2>Last update</h2><div class="kv">
      <span class="muted">Updated</span><span class="${(days(m.updated_at) ?? 99) * 24 > STALE_HOURS ? "err" : ""}">${esc(fmtDate(m.updated_at))} (${ago(m.updated_at)}) · ${esc(m.mode || "")} run</span>
      <span class="muted">Last full scan</span><span>${m.last_full_at ? ago(m.last_full_at) : "—"}</span>
      <span class="muted">₹ per $</span><span>${esc(m.fx_inr_per_usd || "")}</span>
      ${Object.entries(m.counts || {}).map(([k, v]) => `<span class="muted">${esc(k)}</span><span>${v}</span>`).join("")}</div>
      <h3>Alerts</h3><table>${Object.entries(al.channels || {}).map(([k, v]) => `<tr><td>${esc(k)}</td><td class="${v === "on" ? "ok" : "warn"}">${esc(v)}</td></tr>`).join("")}</table>
      <p class="small muted">${last.at ? `Last alert ${ago(last.at)}${sent ? ": " + esc(sent) : ""}. ` : ""}Each alert has the company, the role, the deadline and a direct link. Channels are switched on with secrets in GitHub → Settings → Secrets.</p></div>
    <div class="card"><h2>Sources</h2><p class="small">${n("ok", h)} working · ${n("warn", h)} quiet or not set up · ${n("err", h)} failing</p><table>${table(h)}</table></div>
    <div class="card"><h2>Fresher-job yield per source</h2><div class="small muted">fetched → kept after the fresher-only + India-reachable filter</div>
      <table>${Object.entries(m.yield || {}).sort((a, b) => b[1].kept - a[1].kept).map(([k, v]) => `<tr><td>${esc(k)}</td><td>${v.fetched} → <b>${v.kept}</b>${v.new ? ` (+${v.new} new)` : ""}</td></tr>`).join("")}</table>
      ${m.boards ? `<h3>Company job boards tracked</h3><p class="small">${m.boards.live} live (${m.boards.hot} with fresher roles) · ${m.boards.new} waiting to be checked · ${m.boards.dead} dead links</p>` : ""}</div>
    <div class="card"><h2>Funding feeds</h2><p class="small">${n("ok", ff)} working · ${n("warn", ff)} quiet · ${n("err", ff)} failing</p><table>${table(ff)}</table></div></div>`;
}

// ============================================================ rendering
function opt(cur, pairs) { return pairs.map(([v, t]) => `<option value="${esc(v)}" ${String(cur) === String(v) ? "selected" : ""}>${esc(t)}</option>`).join(""); }
function paint(tab, rows, card, label) {
  shown[tab] = shown[tab] || PAGE;
  document.getElementById("count").textContent = label;
  const list = document.getElementById("list");
  list.innerHTML = rows.slice(0, shown[tab]).map(card).join("") || '<p class="muted">Nothing matches these filters.</p>';
  if (rows.length > shown[tab]) list.insertAdjacentHTML("beforeend", `<button class="btn more-btn" data-act="more">Show ${Math.min(PAGE, rows.length - shown[tab])} more</button>`);
}
const RENDER = { jobs: (el) => renderJobs(el, "jobs"), aifin: (el) => renderJobs(el, "aifin"), visa: (el) => renderJobs(el, "visa"), remote: (el) => renderJobs(el, "remote"), funding: renderFunding, yc: renderYC, events: (el) => renderEvents(el, false), exams: (el) => renderEvents(el, true),
  companies: renderCompanies, links: renderLinks, tracker: renderTracker, profile: renderProfile, status: renderStatus };
const PRESETS = { jobs: [JOB_PRESETS, JOB_DEFAULT], aifin: [AIFIN_PRESETS, AIFIN_DEFAULT], visa: [VISA_PRESETS, VISA_DEFAULT], remote: [REMOTE_PRESETS, REMOTE_DEFAULT], funding: [FUND_PRESETS, FUND_DEFAULT], yc: [YC_PRESETS, YC_DEFAULT], events: [EV_PRESETS, EV_DEFAULT], exams: [EXAM_PRESETS, EX_DEFAULT] };
let tab = "jobs";
let renderQueued = false;  // fresh data is waiting for you to leave a filter box or note
function render() {
  renderQueued = false;
  const el = document.getElementById("app");
  document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  const y = window.scrollY;
  RENDER[tab](el);
  const preset = LS.get("preset." + tab, null);
  el.querySelectorAll("[data-preset]").forEach((c) => c.classList.toggle("on", c.dataset.preset === preset));
  window.scrollTo(0, y);
}
function go(t) { tab = RENDER[t] ? t : "jobs"; shown[tab] = PAGE; if (location.hash !== "#" + tab) history.replaceState(null, "", "#" + tab); render(); }

// --------------------------------------------------------------- events
document.addEventListener("click", (ev) => {
  const t = ev.target.closest("[data-tab],[data-preset],[data-act]");
  if (!t) return;
  if (t.dataset.tab) return go(t.dataset.tab);
  if (t.dataset.preset !== undefined) {
    const [presets, def] = PRESETS[tab];
    LS.set("f." + tab, { ...def, ...(presets[t.dataset.preset] || {}) });
    LS.set("preset." + tab, t.dataset.preset || null);
    shown[tab] = PAGE; return render();
  }
  const a = t.dataset.act;
  if (a === "moreFirms") { firmsShown += 100; return firmRows(); }
  if (a === "more") { shown[tab] += PAGE; return render(); }
  if (a === "track") { toggleTrack({ id: t.dataset.id, kind: t.dataset.kind, title: t.dataset.title, company: t.dataset.company, url: t.dataset.url }); return render(); }
  if (a === "untrack") { const tr = tracked(); delete tr[t.dataset.id]; LS.set("tracker", tr); updateTrackCount(); return render(); }
  if (a === "email") {
    const e = emailParts({ company: t.dataset.company, role: t.dataset.role, news: t.dataset.news, first_name: t.dataset.first });
    if (!LS.get("profile", {}).name) toast("Tip: fill in Easy apply so the email uses your details");
    copy(`Subject: ${e.subject}\n\n${e.body}`, "Email copied");
    if (t.dataset.to) window.open(`mailto:${t.dataset.to}?subject=${enc(e.subject)}&body=${enc(e.body)}`, "_blank");
    return;
  }
  if (a === "sent") { const s = LS.get("sent", {}); const d = new Date().toISOString().slice(0, 10); s[d] = Math.max(0, (s[d] || 0) + +t.dataset.d); LS.set("sent", s); return render(); }
  if (a === "copyfield") return copy(LS.get("profile", {})[t.dataset.k] || "", "Copied " + t.dataset.k);
  if (a === "copyall") { const p = LS.get("profile", {}); return copy(PROFILE_FIELDS.map(([k, l]) => `${l}: ${p[k] || ""}`).join("\n")); }
  if (a === "tplreset") { LS.set("template", DEFAULT_TEMPLATE); return render(); }
  if (a === "jobsfor") { ev.preventDefault(); LS.set("f.jobs", { ...JOB_DEFAULT, q: t.dataset.company }); LS.set("preset.jobs", null); return go("jobs"); }
  if (a === "export") {
    const rows = Object.values(tracked());
    const csv = [["title", "company", "kind", "status", "note", "url", "saved_at"], ...rows.map((r) => [r.title, r.company, r.kind, r.status, r.note, r.url, r.saved_at])]
      .map((r) => r.map((v) => `"${String(v ?? "").replace(/"/g, '""')}"`).join(",")).join("\n");
    const aEl = document.createElement("a"); aEl.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" })); aEl.download = "job-radar-tracker.csv"; aEl.click();
  }
});
let typing;
document.addEventListener("input", (ev) => {
  const t = ev.target;
  if (t.dataset.f !== undefined) {
    const f = LS.get("f." + tab, {});
    f[t.dataset.f] = t.type === "checkbox" ? t.checked : t.type === "number" ? +t.value || 0 : t.value;
    LS.set("f." + tab, f); LS.set("preset." + tab, null); shown[tab] = PAGE;
    clearTimeout(typing);
    typing = setTimeout(() => { const pos = t.selectionStart; render(); const again = document.querySelector(`[data-f="${t.dataset.f}"]`);
      if (again && (again.type === "search" || again.type === "number")) { again.focus(); try { again.setSelectionRange(pos, pos); } catch {} } }, t.type === "search" || t.type === "number" ? 350 : 0);
  } else if (t.id === "firmQ") { firmsShown = 60; firmRows(); }
  else if (t.dataset.p) { const p = LS.get("profile", {}); p[t.dataset.p] = t.value; LS.set("profile", p); }
  else if (t.id === "tpl") LS.set("template", t.value);
  else if (t.dataset.act === "note") { const tr = tracked(); if (tr[t.dataset.id]) { tr[t.dataset.id].note = t.value; LS.set("tracker", tr); } }
});
document.addEventListener("change", (ev) => {
  const t = ev.target;
  if (t.dataset.act === "status") { const tr = tracked(); tr[t.dataset.id].status = t.value; LS.set("tracker", tr); render(); }
});
window.addEventListener("hashchange", () => go(location.hash.slice(1)));

// ----------------------------------------------------------------- boot
function showCounts() {
  document.getElementById("aifinCount").textContent = D.jobs.filter((j) => j.aifin).length || "";
  document.getElementById("visaCount").textContent = D.jobs.filter((j) => j.visa_sponsorship).length || "";
}
async function load() {
  const get = (n, d) => fetch(`data/${n}.json?v=${Math.floor(Date.now() / 6e4)}`, { cache: "no-cache" }).then((r) => (r.ok ? r.json() : d)).catch(() => d);
  const yc = get("yc", { companies: [], latest_batches: [] });  // the biggest file: the other tabs do not wait for it
  [D.jobs, D.funding, D.events, D.companies, D.meta, D.aifin] = await Promise.all([
    get("jobs", []), get("funding", []), get("events", []), get("companies", []), get("meta", {}), get("aifin", [])]);
  showCounts();
  yc.then((v) => { D.yc = v; if (tab === "yc") render(); });
  showUpdated();
  updateTrackCount();
  go(location.hash.slice(1) || "jobs");
}

// ------------------------------------------- live refresh: an open tab picks up every new scan by itself
const REFRESH_MS = 2 * 60 * 1000;
let refreshing = false;
const STALE_HOURS = 2;  // scans run every ~15 minutes
function showUpdated() {
  const el = document.getElementById("updated"), at = (D.meta || {}).updated_at, d = days(at);
  if (!el) return;
  const stale = d === null || d * 24 > STALE_HOURS;
  el.className = stale ? "err small" : "muted small";
  el.textContent = d === null ? "⚠ no data loaded" : stale ? `⚠ last scan ${ago(at)}: newer jobs are missing` : `updated ${ago(at)}`;
}
function renderKeepingOpen() {  // a background refresh must not close, move or drop the card you are reading
  const at = (id) => document.querySelector(`#app .card[data-id="${CSS.escape(id)}"]`);
  const open = [...document.querySelectorAll("#app .card[data-id] details[open]")].map((d) => d.closest(".card").dataset.id);
  const head = document.querySelector(".top").offsetHeight;
  const a = window.scrollY > 0 && [...document.querySelectorAll("#app .card[data-id]")].find((c) => c.getBoundingClientRect().bottom > head);
  const id = a && a.dataset.id, y = a && a.getBoundingClientRect().top;
  render();
  if (id && !at(id)) { shown[tab] += PAGE; render(); }
  open.forEach((i) => at(i)?.querySelector("details")?.setAttribute("open", ""));
  if (id && at(id)) window.scrollBy(0, at(id).getBoundingClientRect().top - y);
}
let lastKey = 0;
document.addEventListener("input", () => { lastKey = Date.now(); }, true);
function safeRender() {  // never yank the page while you are typing in a filter or a note
  const a = document.activeElement;
  if (a && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName)) {
    const f = a.dataset.f;
    if (f === undefined || Date.now() - lastKey < 10000) { renderQueued = true; return; }  // a note or profile field, or still typing
    const pos = a.type === "search" ? a.selectionStart : null;  // a filter box that merely kept the focus: update and give it back
    renderKeepingOpen();
    const again = document.querySelector(`[data-f="${f}"]`);
    if (again) { again.focus({ preventScroll: true }); if (pos !== null) again.setSelectionRange(pos, pos); }
    return;
  }
  renderKeepingOpen();
}
// once you leave the box; a moment later, so the click that took you out of it still lands on its button
document.addEventListener("focusout", () => setTimeout(() => { if (renderQueued) safeRender(); }, 400));
async function refresh() {
  if (refreshing || document.hidden) return;
  refreshing = true;
  try {
    const fresh = (n) => fetch(`data/${n}.json?t=${Date.now()}`, { cache: "no-store" }).then((r) => (r.ok ? r.json() : null)).catch(() => null);
    const m = await fresh("meta");
    const partial = !D.jobs.length || !(D.yc.companies || []).length;  // a file failed to load earlier: fetch it again
    if (!m || !m.updated_at || (m.updated_at === (D.meta || {}).updated_at && !partial)) return;
    const [jobs, funding, events, companies, aifin] = await Promise.all([fresh("jobs"), fresh("funding"), fresh("events"), fresh("companies"), fresh("aifin")]);
    if (!Array.isArray(jobs)) return;  // caught mid-deploy: try again on the next tick
    const known = new Set((D.jobs || []).map((j) => j.id));
    const added = known.size ? jobs.filter((j) => !known.has(j.id)).length : 0;
    D.jobs = jobs; D.meta = m;
    if (Array.isArray(funding)) D.funding = funding;
    if (Array.isArray(events)) D.events = events;
    if (Array.isArray(companies)) D.companies = companies;
    if (Array.isArray(aifin)) D.aifin = aifin;
    showCounts();
    fresh("yc").then((v) => { if (v) { D.yc = v; if (tab === "yc") safeRender(); } });
    updateTrackCount();
    safeRender();
    if (added) toast(`${added} new job${added > 1 ? "s" : ""} just added`);
  } finally {
    refreshing = false;
    showUpdated();
  }
}
setInterval(refresh, REFRESH_MS);
setInterval(() => { showUpdated(); if (renderQueued) safeRender(); }, 60 * 1000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
load();
