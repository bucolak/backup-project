// Yönetim paneli: sadece izleme. Veriler /admin/api/... adreslerinden gelir; sayfa 30 saniyede bir kendini yeniler.
// Sayfaya yazılan her şey textContent ile yazılır (şirketlerin yazdığı adlar HTML olarak çalışmasın).
"use strict";

const $ = (id) => document.getElementById(id);
const REFRESH_MS = 30000;
let refreshTimer = null;

// ---- Küçük yardımcılar ----
function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}
const tag = (kind, text) => el("span", { class: "tag " + kind, text });

async function api(path, options) {
  const response = await fetch("/admin/api/" + path, { credentials: "same-origin", ...options });
  if (response.status === 401) { showLogin(); throw new Error("login"); }
  if (!response.ok) throw new Error(String(response.status));
  return response.json();
}

function when(text) {
  // "bugün 14:20", "dün 17:02", "3 gün önce", "12.11.2026"
  if (!text) return "—";
  const date = new Date(text);
  if (isNaN(date)) return text;
  const now = new Date();
  const day = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const days = Math.round((day(now) - day(date)) / 86400000);
  const clock = date.toTimeString().slice(0, 5);
  if (days === 0) return "bugün " + clock;
  if (days === 1) return "dün " + clock;
  if (days > 1 && days < 7) return days + " gün önce";
  return date.toLocaleDateString("tr-TR");
}
const dateOnly = (text) => (text ? new Date(text).toLocaleDateString("tr-TR") : "—");
function size(bytes) {
  if (bytes === null || bytes === undefined) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (bytes >= 1024 && i < units.length - 1) { bytes /= 1024; i++; }
  return (i ? bytes.toFixed(i > 2 ? 1 : 0) : bytes) + " " + units[i];
}
function duration(seconds) {
  const d = Math.floor(seconds / 86400), h = Math.floor((seconds % 86400) / 3600), m = Math.floor((seconds % 3600) / 60);
  return d ? d + " gündür açık" : h ? h + " saattir açık" : m + " dakikadır açık";
}
function head(title, sub) {
  return el("div", { class: "head" }, el("h1", { text: title }), sub ? el("p", { class: "sub", text: sub }) : null);
}
function table(columns, rows) {
  return el("div", { class: "card table" }, el("table", {},
    el("thead", {}, el("tr", {}, columns.map((c) => el("th", { text: c })))),
    el("tbody", {}, rows)));
}
const td = (content, cls) => el("td", { class: cls }, content);

// ---- Giriş ----
function showLogin() {
  clearTimeout(refreshTimer);
  $("app").hidden = true;
  $("login").hidden = false;
  $("login-form").username.focus();
}

$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target, error = $("login-error");
  error.hidden = true;
  form.querySelector("button").disabled = true;
  try {
    const response = await fetch("/admin/api/login", {
      method: "POST", headers: { "Content-Type": "application/json" }, credentials: "same-origin",
      body: JSON.stringify({ username: form.username.value, password: form.password.value, code: form.code.value })
    });
    if (response.ok) {
      form.password.value = form.code.value = "";
      start();
      return;
    }
    const wait = response.headers.get("Retry-After");
    const left = response.headers.get("X-Attempts-Left");
    error.textContent = response.status === 429
      ? "Çok fazla yanlış deneme. " + Math.ceil(Number(wait || 900) / 60) + " dakika sonra tekrar deneyin."
      : "Kullanıcı adı, şifre ya da kod yanlış." + (left ? " Kalan deneme: " + left : "");
    error.hidden = false;
  } catch (e) {
    error.textContent = "Sunucuya ulaşılamadı.";
    error.hidden = false;
  } finally {
    form.querySelector("button").disabled = false;
  }
});

$("logout").addEventListener("click", async () => {
  await fetch("/admin/api/logout", { method: "POST", credentials: "same-origin" });
  showLogin();
});

async function start() {
  try {
    const me = await api("me");
    $("me").textContent = me.username;
  } catch (e) {
    return;
  }
  $("login").hidden = true;
  $("app").hidden = false;
  render();
}

// ---- Sayfalar ----
const views = { overview, companies, company, machines, updates, audit };

async function render(quiet) {
  clearTimeout(refreshTimer);
  const [name, arg] = (location.hash.slice(1) || "overview").split("/");
  const view = views[name] ? name : "overview";
  document.querySelectorAll("nav a").forEach((a) => {
    const current = a.dataset.view === (view === "company" ? "companies" : view);
    if (current) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  if (!quiet) $("view").replaceChildren();   // başka sayfaya geçiş: önceki sayfanın filtreleri okunmasın
  try {
    const content = await views[view](arg);
    if (content) {
      // Yenilemede filtreler ve kaydırma yerinde kalsın: sadece ilk açılışta en üste
      const main = $("view");
      const keep = quiet ? main.querySelector(".filters") : null;
      main.replaceChildren(...content);
      if (keep) main.querySelector(".filters")?.replaceWith(keep);
      if (!quiet) window.scrollTo(0, 0);
    }
  } catch (e) {
    if (e.message === "login") return;
    $("view").replaceChildren(head("Bir sorun oldu"), el("p", { class: "sub", text: "Veriler alınamadı (" + e.message + "). Sayfa kendini tekrar deneyecek." }));
  }
  refreshTimer = setTimeout(() => { if (!document.hidden) render(true); else refreshTimer = setTimeout(render, REFRESH_MS, true); }, REFRESH_MS);
}
window.addEventListener("hashchange", () => render());
document.addEventListener("visibilitychange", () => { if (!document.hidden && !$("app").hidden) render(true); });

async function overview() {
  const d = await api("overview");
  const stat = (label, value, sub, bad, href) => el("a", { class: "card stat", href },
    el("span", { text: label }), el("strong", { text: value }), el("small", { class: bad ? "bad" : null, text: sub }));
  const alerts = [];
  if (d.alerts.failed.length) alerts.push(item("bad", "Sorun", d.alerts.failed.length + " makinede son yedek başarısız",
    d.alerts.failed.map((m) => m.company + ": " + m.machine).join(", ")));
  if (d.alerts.offline.length) alerts.push(item("warn", "Çevrimdışı", d.alerts.offline.length + " makine 2 günden uzun süredir görünmüyor",
    d.alerts.offline.map((m) => m.company + ": " + m.machine).join(", ")));
  if (d.alerts.no_totp.length) alerts.push(item("warn", "Güvenlik", d.alerts.no_totp.length + " şirkette iki adımlı giriş kapalı",
    d.alerts.no_totp.join(", ")));
  if (d.alerts.manual.length) alerts.push(item("info", "Sürüm", d.alerts.manual.length + " makine elle kurulum bekliyor",
    "Kendini güncelleyemeyen eski sürümler: " + d.alerts.manual.map((m) => m.machine + " (v" + m.version + ")").join(", ")));
  const s = d.server;
  const backup = s.db_backup ? (s.db_backup.ok ? "tamam · " : "başarısız · ") + s.db_backup.finished : "bilinmiyor";
  const kv = (k, v, cls) => el("div", { class: "kv" }, el("span", { text: k }), el("span", { class: cls, text: v }));
  return [
    head("Genel bakış", "Bütün şirketler, şu an. Sayfa 30 saniyede bir kendini yeniler."),
    el("div", { class: "stats" },
      stat("Şirket", d.companies, d.companies_month ? "bu ay " + d.companies_month + " yeni" : "bu ay yeni yok", false, "#companies"),
      stat("Makine", d.machines, d.online + " çevrimiçi · " + (d.machines - d.online) + " çevrimdışı", false, "#machines"),
      stat("Son 24 saatte yedek", d.runs_24h, d.failed_24h ? d.failed_24h + " başarısız" : d.runs_24h ? "hepsi başarılı" : "henüz yedek yok", d.failed_24h > 0, "#machines"),
      stat("Açık sorun", d.problems, d.problems ? d.problem_companies + " şirkette" : "yok", d.problems > 0, "#companies")),
    el("div", { class: "cols" },
      el("section", { class: "card" }, el("h2", { text: "Dikkat isteyenler" }),
        alerts.length ? alerts : el("div", { class: "empty", text: "Şu an dikkat isteyen bir şey yok." })),
      el("section", { class: "card" }, el("h2", { text: "Sunucu" }),
        kv("API", "çalışıyor · " + duration(s.uptime), "good-text"),
        kv("Açık hatlar", s.websockets + " makine · " + s.panels + " panel"),
        kv("Disk", s.disk ? "%" + Math.round(100 * s.disk.used / s.disk.total) + " dolu (" + size(s.disk.used) + " / " + size(s.disk.total) + ")" : "—"),
        kv("Veritabanı", size(s.db_size)),
        kv("Gece veritabanı yedeği", backup, s.db_backup && !s.db_backup.ok ? "bad-text" : (s.db_backup ? "good-text" : "muted"))))
  ];
}
function item(kind, label, title, detail) {
  return el("div", { class: "item" }, tag(kind, label), el("div", {}, el("strong", { text: title }), el("span", { text: detail })));
}

async function companies() {
  const rows = await api("companies");
  const filter = $("view").querySelector(".filters");
  const search = filter ? filter.querySelector("input").value : "";
  const state = filter ? filter.querySelector("select").value : "all";
  const shown = rows.filter((c) => (!search || [c.company, c.username, c.email].join(" ").toLocaleLowerCase("tr").includes(search.toLocaleLowerCase("tr")))
    && (state === "all" || (state === "problems" && c.problems) || (state === "no_totp" && !c.totp)));
  const machines = rows.reduce((a, c) => a + c.machines, 0), online = rows.reduce((a, c) => a + c.online, 0);
  return [
    head("Şirketler", rows.length + " şirket · " + machines + " makine · " + online + " çevrimiçi"),
    filters([["grow", "Ara", el("input", { type: "search", placeholder: "Şirket, kullanıcı adı ya da e-posta", value: search })],
      ["", "Durum", select(state, [["all", "Hepsi"], ["problems", "Sorunu olanlar"], ["no_totp", "2FA kapalı olanlar"]])]], () => render(true)),
    table(["Şirket", "Kullanıcı adı", "E-posta", "Açıldığı gün", "Son giriş", "2FA", "Makine", "İş", "Açık sorun"],
      shown.map((c) => el("tr", {},
        td(el("a", { href: "#company/" + c.id, text: c.company })), td(c.username), td(c.email), td(dateOnly(c.created_at)),
        td(when(c.last_login || c.last_active)), td(c.totp ? tag("good", "Açık") : tag("warn", "Kapalı")),
        td(c.online + " / " + c.machines), td(c.jobs), td(c.problems ? tag("bad", String(c.problems)) : el("span", { class: "muted", text: "Yok" }))))),
    el("p", { class: "note", text: "Bir şirkete tıklayınca makineleri ve işleri açılır. Dosyalar ve yedek şifreleri burada hiç görünmez." })
  ];
}

async function company(id) {
  const c = await api("companies/" + encodeURIComponent(id));
  const schedule = (s) => !s ? "—" : s.type === "daily" ? "her gün " + (s.time || "") : s.type === "weekly" ? "her hafta" : s.type === "interval" ? "aralıklı" : s.type || "—";
  return [
    el("a", { class: "back", href: "#companies", text: "← Şirketler" }),
    head(c.company, c.username + " · " + c.email + " · açıldı: " + dateOnly(c.created_at) + " · 2FA " + (c.totp ? "açık" : "kapalı")),
    el("h2", { text: "Makineler" }),
    machineTable(c.machine_list, false),
    el("h2", { text: "İşler" }),
    table(["Makine", "Kaynak", "Hedef", "İşlem", "Şifreli", "Zaman", "Son başarılı"],
      c.job_list.map((j) => el("tr", {}, td(j.machine), td(j.source, "wrap"), td(j.target_type + ": " + j.target, "wrap"),
        td(j.mode === "move" ? "Taşı" : "Kopyala"), td(j.encrypt ? tag("good", "Evet") : el("span", { class: "muted", text: "Hayır" })),
        td(schedule(j.schedule)), td(when(j.last_success))))),
    el("p", { class: "note", text: "Bu şirketin kayıtları için: Kim ne yaptı → Şirket: " + c.company }),
  ];
}

function machineTable(list, withCompany) {
  return table(["Makine"].concat(withCompany ? ["Şirket"] : [], ["Sistem", "Servis", "Durum", "Son görülme", "İş", "Son yedek"]),
    list.map((m) => el("tr", {},
      td(el("strong", { text: m.name })),
      withCompany ? td(el("a", { href: "#company/" + m.account_id, text: m.company })) : null,
      td(m.system || "—"),
      td(m.version ? "v" + m.version : "—"),
      td(m.removing ? tag("warn", "Kaldırılıyor") : m.online ? tag("good", "Bağlı") : m.shutdown_at ? tag("info", "Kapatıldı") : tag("warn", "Çevrimdışı")),
      td(m.online ? "şimdi" : when(m.seen)),
      td(m.jobs),
      td(!m.last_run ? el("span", { class: "muted", text: "henüz yedek yok" })
        : m.last_failed ? el("span", { class: "bad-text", text: "başarısız · " + when(m.last_run) })
        : el("span", { class: "good-text", text: "tamam · " + when(m.last_run) })))));
}

async function machines() {
  const rows = await api("machines");
  const filter = $("view").querySelector(".filters");
  const search = filter ? filter.querySelector("input").value : "";
  const state = filter ? filter.querySelector("select").value : "all";
  const shown = rows.filter((m) => (!search || (m.name + " " + m.company).toLocaleLowerCase("tr").includes(search.toLocaleLowerCase("tr")))
    && (state === "all" || (state === "offline" && !m.online) || (state === "failed" && m.last_failed) || (state === "old" && m.latest)));
  const online = rows.filter((m) => m.online).length;
  return [
    head("Makineler", rows.length + " makine · " + online + " çevrimiçi · " + (rows.length - online) + " çevrimdışı"),
    filters([["grow", "Ara", el("input", { type: "search", placeholder: "Makine ya da şirket adı", value: search })],
      ["", "Durum", select(state, [["all", "Hepsi"], ["offline", "Çevrimdışı"], ["failed", "Son yedeği başarısız"], ["old", "Eski sürüm"]])]], () => render(true)),
    machineTable(shown, true)
  ];
}

async function updates() {
  const d = await api("updates");
  const names = { windows: "Windows", linux: "Linux" };
  const cards = Object.entries(d.releases).map(([os, r]) => {
    const total = r.machines || 1;
    const pct = (n) => (100 * n / total).toFixed(1) + "%";
    const state = !r.version ? tag("info", "Sunucuda paket yok") : r.halted ? tag("bad", "Durduruldu")
      : r.current + r.manual >= r.machines ? tag("good", "Tamamlandı") : tag("info", "Dağıtılıyor");
    const bar = el("div", { class: "bar", "aria-hidden": "true" });
    bar.append(el("span", { style: "width:" + pct(r.current) }), el("span", { style: "width:" + pct(r.updating) }),
      el("span", { style: "width:" + pct(r.manual + r.waiting) }));
    return el("section", { class: "card" },
      el("div", { class: "top" }, el("h2", { text: names[os] || os }), state),
      el("p", {}, "Sunucudaki sürüm: ", el("strong", { text: r.version ? "v" + r.version : "—" }), ""),
      bar,
      el("p", { text: r.machines + " makine: " + r.current + " güncel · " + r.updating + " şu an güncelleniyor · " + r.waiting + " sırada · " + r.manual + " elle kurulum bekliyor"
        + (r.tried ? " · bu dağıtımda " + r.tried + " denendi, " + r.failed + " başarısız" : "") }));
  });
  return [
    head("Güncellemeler", "Makineler yeni sürümü boş bir anda kendileri kurar; aynı anda en fazla " + d.slots + " makine."
      + (d.minimum ? " En düşük desteklenen sürüm: v" + d.minimum : "")),
    el("div", { class: "bars" }, cards),
    table(["Sürüm", "Sistem", "Makine sayısı", "Durum"], d.versions.map((v) => {
      const latest = d.releases[v.os] && d.releases[v.os].version;
      const status = v.version === latest ? tag("good", "güncel") : v.manual ? tag("warn", "kendini güncelleyemez · elle kurulum") : tag("info", "sırada");
      return el("tr", {}, td(el("strong", { text: "v" + v.version })), td(names[v.os] || "—"), td(v.count), td(status));
    })),
    el("p", { class: "note", text: "Bir güncelleme durdurulursa (3+ hata ve denenenlerin %5'inden fazlası, ya da bozuk imza) burada kırmızı görünür ve operator_email adresine mail gider." })
  ];
}

// "Kim ne yaptı": her işin cümlesi (params'taki değerlerle)
const ACTIONS = {
  login: ["warn", "Giriş", (p) => "Giriş yaptı" + ({ trusted_device: " (hatırlanan tarayıcı)", totp: " (doğrulama uygulamasıyla)", email_code: " (e-posta koduyla)" }[p.method] || "")],
  login_failed: ["warn", "Giriş", () => "Yanlış şifreyle giriş denendi"],
  login_blocked: ["bad", "Riskli", (p) => "5 kez yanlış şifre girildi, giriş " + (p.minutes || 10) + " dk kilitlendi"],
  logout: ["warn", "Giriş", () => "Çıkış yaptı"],
  logout_all: ["bad", "Riskli", () => "Tüm cihazlardan çıkış yaptı"],
  signup: ["info", "Değişiklik", (p) => "Kayıt oldu" + (p.company ? ": " + p.company : "")],
  email_verified: ["info", "Değişiklik", () => "E-posta adresini doğruladı"],
  password_changed: ["bad", "Riskli", () => "Şifresini değiştirdi"],
  password_reset: ["bad", "Riskli", () => "Şifresini sıfırladı (şifremi unuttum)"],
  totp_enabled: ["info", "Değişiklik", () => "İki adımlı girişi açtı"],
  totp_disabled: ["bad", "Riskli", () => "İki adımlı girişi kapattı"],
  recovery_codes_new: ["info", "Değişiklik", () => "Yeni kurtarma kodları aldı"],
  enroll_code_created: ["info", "Değişiklik", (p) => "Makine kurulum kodu oluşturdu" + (p.machine ? ": " + p.machine : "")],
  machine_added: ["info", "Değişiklik", (p) => "Makine eklendi: " + p.machine],
  machine_renamed: ["info", "Değişiklik", (p) => "Makinenin adını değiştirdi: " + p.machine + " → " + p.name],
  removal_code_created: ["bad", "Riskli", (p) => p.machine + " için kaldırma kodu aldı"],
  machine_removed: ["bad", "Riskli", (p) => p.machine + " makinesini kaldırdı"],
  machine_forgotten: ["bad", "Riskli", (p) => p.machine + " makinesini panelden çıkardı (kaldırılamamıştı)"],
  machine_purged: ["bad", "Riskli", (p) => p.machine + " makinesinin kaydını tamamen sildi"],
  job_created: ["info", "Değişiklik", (p) => "Yeni iş ekledi: " + p.job + (p.mode === "move" ? " (Taşı)" : "") + (p.encrypt ? " (şifreli)" : "")],
  job_updated: ["info", "Değişiklik", (p) => "İşi düzenledi: " + (p.was ? p.was + " → " : "") + p.job + (p.encrypt_off ? " · şifrelemeyi kapattı" : "")],
  job_deleted: ["info", "Değişiklik", (p) => "İşi sildi: " + p.job + (p.backups_deleted ? " · yedekleri de sildi" : "")],
  old_backups_deleted: ["bad", "Riskli", (p) => "Eski yedekleri sildi: " + p.job],
  backup_password_shown: ["bad", "Riskli", (p) => "Bir yedeğin şifresini gördü: " + p.job],
  restore_requested: ["info", "Değişiklik", () => "Makineden dosya geri yükleme istedi"],
  restore_downloaded: ["info", "Değişiklik", (p) => "Yedekten " + p.files + " dosya indirdi"],
  channel_added: ["info", "Değişiklik", (p) => "Bildirim kanalı ekledi" + (p.name ? ": " + p.name : "") + " (" + p.type + ")"],
  channel_deleted: ["info", "Değişiklik", () => "Bir bildirim kanalını sildi"],
  update_now: ["info", "Değişiklik", (p) => p.machine + " için \"Şimdi güncelle\"ye bastı"],
  admin_login: ["warn", "Giriş", () => "Yönetim paneline giriş yaptın"],
  admin_login_failed: ["bad", "Riskli", () => "Yönetim paneline yanlış bilgilerle giriş denendi"],
  admin_logout: ["warn", "Giriş", () => "Yönetim panelinden çıkış yaptın"],
};

let auditCompanies = null;
async function audit() {
  const filter = $("view").querySelector(".filters");
  const value = (name, fallback) => (filter ? filter.querySelector("[name=" + name + "]").value : fallback);
  const account = value("account", ""), kind = value("kind", ""), days = value("days", "7");
  if (!auditCompanies) auditCompanies = await api("companies");
  const query = new URLSearchParams({ days });
  if (account) query.set("account_id", account);
  if (kind) query.set("kind", kind);
  const rows = await api("audit?" + query);
  const body = el("tbody", {});
  const addRows = (list) => body.append(...list.map((r) => {
    const [kindClass, label, sentence] = ACTIONS[r.action] || ["info", "Değişiklik", () => r.action];
    const who = r.operator ? "Sen (yönetim)" : r.actor === "" ? "—" : r.actor || "—";
    return el("tr", {}, td(when(r.time)), td(r.operator ? "—" : r.company || "—"), td(who),
      td([tag(kindClass, label), " ", sentence(r.params || {})], "wrap"), td(r.ip === "127.0.0.1" && r.operator ? "SSH tüneli" : r.ip || "—"));
  }));
  addRows(rows);
  const more = el("button", { class: "more", type: "button", text: "Daha eski kayıtları göster" });
  more.hidden = rows.length < 200;
  let last = rows.length ? rows[rows.length - 1].id : null;
  more.addEventListener("click", async () => {
    const next = await api("audit?" + query + "&before_id=" + last);
    addRows(next);
    last = next.length ? next[next.length - 1].id : last;
    more.hidden = next.length < 200;
  });
  const companyOptions = [["", "Hepsi"], ["admin", "Yönetim paneli"]].concat(auditCompanies.map((c) => [String(c.id), c.company]));
  return [
    head("Kim ne yaptı", "Girişler, ayar değişiklikleri ve riskli işlemler 1 yıl saklanır. Kayıt bu özellik açıldığı günden itibaren dolar. \"Kim\" sütunundaki adlar şirketlerin hesaplarıdır; senin yaptıkların \"Sen (yönetim)\" diye yazılır."),
    filters([["", "Şirket", select(account, companyOptions, "account")],
      ["", "Tür", select(kind, [["", "Hepsi"], ["risky", "Sadece riskli işlemler"], ["login", "Girişler"], ["change", "Değişiklikler"]], "kind")],
      ["", "Tarih", select(days, [["7", "Son 7 gün"], ["30", "Son 30 gün"], ["365", "Son 1 yıl"]], "days")]], () => render(true)),
    rows.length ? el("div", { class: "card table" }, el("table", {},
      el("thead", {}, el("tr", {}, ["Zaman", "Şirket", "Kim", "Ne yaptı", "Nereden"].map((c) => el("th", { text: c })))), body))
      : el("p", { class: "sub", text: "Bu seçimde kayıt yok." }),
    more
  ];
}

function select(value, options, name) {
  const node = el("select", { name });
  for (const [v, text] of options) node.append(el("option", { value: v, selected: v === value, text }));
  node.value = value;
  return node;
}
function filters(fields, onChange) {
  const box = el("div", { class: "filters" }, fields.map(([cls, label, control]) => el("label", { class: cls || null }, label, control)));
  box.addEventListener("change", onChange);
  box.addEventListener("input", (e) => { if (e.target.tagName === "INPUT") onChange(); });
  return box;
}

start();
