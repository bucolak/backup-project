// Yedekleme paneli: index.html'in davranışı. İstekler API'nin kendi adresine gider.
// Ekranda görünen bütün yazılar dil dosyasından gelir (API: /lang -> api/lang/<dil>.json).
const DAYS = ["pzt", "sal", "car", "per", "cum", "cmt", "paz"];   // config'teki gün kodları (yazı değil)
const API_URL = "";   // arayüz API'nin içinden açılıyor; istekler aynı adrese gidiyor

let TEXTS = {};   // dil dosyasının yazıları: anahtar -> yazı

// Anahtarın yazısı; {ad} yerlerine params'taki değerler konur. Anahtar dosyada yoksa anahtarın kendisi görünür.
// Değer de bir kod + değer ise ({code, params}, örn. bir hata) önce o yazıya çevrilir.
function t(key, params = {}) {
  const text = key in TEXTS ? TEXTS[key] : key;
  if (typeof text !== "string") return text;   // gün / ay adları gibi listeler olduğu gibi döner
  return text.replace(/\{(\w+)\}/g, (m, name) => {
    if (!(name in params)) return m;
    const value = params[name];
    return value && typeof value === "object" ? errorText(value) : value;
  });
}
// HTML içine konacak yazı: yazı kaçışlanır, params'taki değerler (hazır HTML) olduğu gibi konur
function th(key, params = {}) {
  return esc(t(key)).replace(/\{(\w+)\}/g, (m, name) => (name in params ? params[name] : m));
}
const dayLabel = (i) => t("days.short")[i];   // 0 = pazartesi

// Servisten ya da API'den gelen hata: kod + değerler ({code, params}) ise dil dosyasından, düz yazıysa olduğu gibi.
// İşletim sistemi hatası (error.os): dil dosyasında errno'sunun karşılığı varsa o, yoksa hatanın kendi yazısı.
function errorText(error) {
  if (!error || typeof error !== "object") return error;
  const p = error.params || {};
  if (error.code === "error.os") {
    const key = "errno." + p.errno;
    if (!(key in TEXTS)) return p.text;
    return p.path ? t("error.os_path", { reason: t(key), path: p.path }) : t(key);
  }
  return t(error.code, p);
}
// İlk harfi büyük (dilin kuralıyla: Türkçede i -> İ)
const capitalize = (s) => (s ? s.charAt(0).toLocaleUpperCase(t("app.html_lang")) + s.slice(1) : s);

// index.html'deki sabit yazılar: data-t (yazı), data-t-placeholder, data-t-aria-label, data-t-title, data-t-tip
function applyTexts() {
  document.documentElement.lang = t("app.html_lang");
  document.title = t("app.title");
  document.querySelectorAll("[data-t]").forEach((el) => { el.textContent = t(el.dataset.t); });
  document.querySelectorAll("[data-t-placeholder]").forEach((el) => { el.placeholder = t(el.dataset.tPlaceholder); });
  document.querySelectorAll("[data-t-aria-label]").forEach((el) => { el.setAttribute("aria-label", t(el.dataset.tAriaLabel)); });
  document.querySelectorAll("[data-t-title]").forEach((el) => { el.title = t(el.dataset.tTitle); });
  document.querySelectorAll("[data-t-tip]").forEach((el) => { el.dataset.tip = t(el.dataset.tTip); });
  setSideCollapsed(sideCollapsed());   // menü düğmesinin yazısı da dile göre
}

// ---- Sol menü: daraltılabilir (sadece ikonlar görünür). Tercih bu tarayıcıda hatırlanır. ----
function sideCollapsed() {
  try { return localStorage.getItem("sideCollapsed") === "1"; } catch (e) { return false; }
}
function setSideCollapsed(collapsed) {
  document.getElementById("app").classList.toggle("collapsed", collapsed);
  const toggle = document.getElementById("side-toggle");
  toggle.setAttribute("aria-expanded", String(!collapsed));
  toggle.setAttribute("aria-label", t(collapsed ? "app.menu_expand" : "app.menu_collapse"));
  toggle.title = toggle.getAttribute("aria-label");
  sideTitles();
  try { localStorage.setItem("sideCollapsed", collapsed ? "1" : "0"); } catch (e) { /* hatırlanamaz, sorun değil */ }
}
document.getElementById("side-toggle").addEventListener("click", () =>
  setSideCollapsed(!document.getElementById("app").classList.contains("collapsed")));

// Menü sadece ikonken (daraltılmış ya da dar ekran) yazılar gizli: üzerine gelince ad görünsün
const narrowScreen = window.matchMedia("(max-width: 860px)");
function sideTitles() {
  const iconsOnly = narrowScreen.matches || document.getElementById("app").classList.contains("collapsed");
  document.querySelectorAll(".side .tab, #logout-btn").forEach((b) => {
    b.title = iconsOnly ? b.querySelector("[data-t]").textContent : "";
  });
}
narrowScreen.addEventListener("change", sideTitles);

// ---- Açılır seçim kutuları (filtreler): gerçek <select> gizli durur, değeri ve "change" olayı onda kalır ----
// Üstte seçili seçeneğin yazısı, tıklayınca altta açılan liste. Seçenekler değişince (dil, makine listesi) kendini yeniler.
const dropdowns = [];
function makeDropdown(select, iconHtml = "") {
  const box = document.createElement("div");
  box.className = "dd";
  const button = document.createElement("button");
  button.type = "button";
  button.className = "dd-btn";
  button.setAttribute("aria-haspopup", "listbox");
  button.setAttribute("aria-expanded", "false");
  const menu = document.createElement("ul");
  menu.className = "dd-menu";
  menu.setAttribute("role", "listbox");
  menu.hidden = true;
  select.before(box);
  box.append(select, button, menu);
  select.classList.add("dd-native");
  select.tabIndex = -1;
  // Etiket: <label for> varsa o, yoksa select'in aria-label'ı
  const label = select.id && document.querySelector(`label[for="${select.id}"]`);
  if (label) { label.id = label.id || select.id + "-label"; button.setAttribute("aria-labelledby", label.id + " " + select.id + "-dd"); }
  button.id = select.id + "-dd";

  const sync = () => {
    const option = select.options[select.selectedIndex];
    // iconHtml bir fonksiyonsa seçili değere göre çizilir (durum filtresindeki renkli nokta gibi)
    const icon = typeof iconHtml === "function" ? iconHtml(select.value) : iconHtml;
    button.innerHTML = `${icon}<span class="dd-val">${esc(option ? option.textContent : "")}</span>
      <svg class="dd-chev" width="14" height="14" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
    if (!label && select.getAttribute("aria-label")) button.setAttribute("aria-label", select.getAttribute("aria-label") + ": " + (option ? option.textContent : ""));
  };
  const close = (focus) => {
    menu.hidden = true;
    button.setAttribute("aria-expanded", "false");
    if (focus) button.focus();
  };
  const open = () => {
    dropdowns.forEach((d) => d !== api && d.close());
    // Zorunlu alanda boş seçenek ("Makine seç") sadece yer tutucu: listede gösterilmez
    const placeholder = select.getAttribute("aria-required") === "true";
    menu.innerHTML = [...select.options].map((o, i) => placeholder && !o.value ? "" : `<li role="option" tabindex="-1" data-i="${i}"
      aria-selected="${i === select.selectedIndex}"${o.disabled ? ' aria-disabled="true"' : ""}>${esc(o.textContent)}</li>`).join("");
    menu.hidden = false;
    button.setAttribute("aria-expanded", "true");
    (menu.querySelector('[aria-selected="true"]') || menu.firstElementChild).focus();
  };
  const choose = (i) => {
    if (select.options[i] && select.options[i].disabled) return;   // devre dışı seçenek (ör. şifreliyken Zip)
    if (select.selectedIndex !== i) {
      select.selectedIndex = i;
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }
    sync();
    close(true);
  };
  button.addEventListener("click", () => (menu.hidden ? open() : close(false)));
  button.addEventListener("keydown", (e) => { if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); open(); } });
  menu.addEventListener("click", (e) => { const li = e.target.closest("li"); if (li) choose(Number(li.dataset.i)); });
  menu.addEventListener("keydown", (e) => {
    const items = [...menu.children];
    const at = items.indexOf(document.activeElement);
    if (e.key === "ArrowDown") { e.preventDefault(); (items[at + 1] || items[at]).focus(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); (items[at - 1] || items[at]).focus(); }
    else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); if (at >= 0) choose(at); }
    else if (e.key === "Escape" || e.key === "Tab") { e.preventDefault(); e.stopPropagation(); close(true); }   // Escape formu kapatmasın
  });
  select.addEventListener("change", sync);
  new MutationObserver(sync).observe(select, { childList: true, subtree: true, characterData: true });
  const api = { box, close: () => close(false), sync };
  dropdowns.push(api);
  sync();
  return api;
}
// Dışarı tıklanınca açık liste kapanır
document.addEventListener("click", (e) => dropdowns.forEach((d) => { if (!d.box.contains(e.target)) d.close(); }));
// Kod değeri doğrudan değiştirdiğinde (select.value = ...) yazılar güncellensin
const syncDropdowns = () => dropdowns.forEach((d) => d.sync());

// ---- Bilgi işareti (!) açıklaması: üzerine gelince kısa bir beklemeyle yumuşakça belirir, ekrandan taşmaz ----
const tipBox = document.createElement("div");
tipBox.className = "tipbox";
tipBox.setAttribute("role", "tooltip");
tipBox.id = "tipbox";
document.body.append(tipBox);
let tipTimer = null, tipFor = null;
function showTip(el) {
  clearTimeout(tipTimer);
  tipTimer = setTimeout(() => {
    tipFor = el;
    tipBox.textContent = el.dataset.tip;
    tipBox.classList.remove("show");
    tipBox.style.left = "0px"; tipBox.style.top = "0px";
    tipBox.style.display = "block";
    const r = el.getBoundingClientRect(), w = tipBox.offsetWidth, h = tipBox.offsetHeight, gap = 8;
    let top = r.top - h - gap;
    if (top < 8) top = r.bottom + gap;                     // üstte yer yoksa altta
    let left = r.left + r.width / 2 - w / 2;
    // Sağdan/soldan taşmasın: açılır panelin (iş formu) içindeyse panelin içinde kalsın
    const area = el.closest(".drawer");
    const minX = (area ? area.getBoundingClientRect().left : 0) + 8;
    const maxX = (area ? area.getBoundingClientRect().right : window.innerWidth) - 8;
    left = Math.max(minX, Math.min(left, maxX - w));
    tipBox.style.left = left + "px"; tipBox.style.top = top + "px";
    el.setAttribute("aria-describedby", "tipbox");
    requestAnimationFrame(() => tipBox.classList.add("show"));
  }, 250);
}
function hideTip() {
  clearTimeout(tipTimer);
  tipBox.classList.remove("show");
  if (tipFor) tipFor.removeAttribute("aria-describedby");
  tipFor = null;
}
document.addEventListener("mouseover", (e) => { const el = e.target.closest(".tip"); if (el && el !== tipFor) showTip(el); });
document.addEventListener("mouseout", (e) => { const el = e.target.closest(".tip"); if (el && !el.contains(e.relatedTarget)) hideTip(); });
document.addEventListener("focusin", (e) => { if (e.target.classList && e.target.classList.contains("tip")) showTip(e.target); });
document.addEventListener("focusout", (e) => { if (e.target.classList && e.target.classList.contains("tip")) hideTip(); });
document.addEventListener("click", (e) => { if (e.target.closest(".tip")) showTip(e.target.closest(".tip")); });   // dokunmatik
document.addEventListener("scroll", hideTip, true);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") hideTip(); });

const $ = (id) => document.getElementById(id);
const form = $("job-form");
const addBtn = $("add-btn");

let jobs = [];
let machines = {};      // makine id'si -> makine adı (API'ye kayıtlı makineler)
let machineList = [];   // makineler API'den geldiği sırayla: {id, name, created_at, removal_requested_at, removal_warned_at}
let statuses = {};      // makine id'si -> makinenin API'ye son gönderdiği durum
let targetTypes = {};   // hedef türleri (API'deki targets.json): tür -> ad, alan yazısı, örnek yol
let editIndex = null;   // düzenlenen işin sırası; yeni iş eklenirken null
let formBaseline = "";   // formun açıldığı andaki hali (kaydedilmemiş değişiklik kontrolü)
let formTouched = false;   // kullanıcı formda bir şeye dokundu mu (makine listesi gibi sonradan yüklenenler sayılmaz)
// Kaynak klasör kontrolü (aşağıda "Kaynak klasör kontrolü")
// Sarı (uyarı) gösterilen sorunlar; diğerleri kırmızı
const WARN_PROBLEMS = ["no_success", "offline", "recycle_low"];
const SOURCE_BAD = ["missing", "not_folder", "no_access", "not_absolute", "system"];
let sourceCheck = { key: "", state: "" };   // state: checking, ok, unavailable ya da SOURCE_BAD'dekiler
let sourceCheckTimer = null;
let sourceCheckSeq = 0;
let submitAfterCheck = false;   // kontrol sürerken Save'e basıldı: sonuç gelince kaydet
let channels = [];      // hesabın bildirim kanalları (bildirim sisteminden, API üzerinden): {id, type, address}
let channelsLoaded = false;   // kanallar alınamadıysa formdaki seçim kaydedilmez, işin eski kanalları korunur
let channelsError = "";
// Genel bildirim kuralları (Ayarlar > Notifications): general (makine olayları + kanalı seçilmemiş işler), weekly_report
let rules = { general: { channel_ids: [] }, weekly_report: { channel_ids: [], weekday: 0, time: "09:00" } };
let channelTypes = [];  // bildirim sisteminde açık kanal türleri
let editChannel = null; // düzenlenen kanalın id'si; yeni kanal eklenirken null

// İşleri API'den al
function load() {
  fetch(API_URL + "/jobs")
    .then((response) => {
      if (!response.ok) throw new Error(t("error.http", { status: response.status }));
      return response.json();
    })
    .then((data) => {
      jobs = data; render(); renderChannels(); renderMachines();
      if (!$("restore-view").hidden) initRestore();   // sayfa Geri yükle'de açıldıysa işler gelince doldurulur
    })
    .catch((error) => showApiError(t("jobs.load_failed", { error: error.message })));
}

// Kayıtlı makineleri API'den al; formdaki makine listesini yenile
// Sunucudaki en yeni servis sürümleri ({windows, linux}): makinede eski sürüm varsa menüde "Güncelle"
let serviceVersions = {};
function loadServiceVersions() {
  return fetch(API_URL + "/service-versions")
    .then((response) => (response.ok ? response.json() : {}))
    .then((data) => { serviceVersions = data || {}; })
    .catch(() => {});
}
const versionParts = (v) => String(v || "").split(".").map((x) => parseInt(x, 10) || 0);
function versionNewer(a, b) {
  const x = versionParts(a), y = versionParts(b);
  for (let i = 0; i < Math.max(x.length, y.length); i++) {
    if ((x[i] || 0) !== (y[i] || 0)) return (x[i] || 0) > (y[i] || 0);
  }
  return false;
}
// Makine için hazır yeni sürüm (yoksa null): servisi kendini güncelleyebiliyorsa ("update" özelliği)
// Genel bakış için kısa sürüm notu: kurulamadı / hazır / elle kurulum (yoksa boş)
function versionNote(id) {
  const s = statuses[id] && statuses[id].status;
  if (!s) return "";
  if (statuses[id].updating) return t("overview.updating", { version: statuses[id].updating });
  const failed = statuses[id].update_failed;
  if (failed && failed !== s.version) return t("overview.update_failed", { version: failed });
  if (updateFor(id)) return t("overview.update_ready", { version: updateFor(id) });
  if (manualUpdateFor(id)) return t("overview.update_manual", { version: manualUpdateFor(id) });
  return "";
}
// Son bir günde güncellendiyse: "v1.2.1'e güncellendi · 5 dk önce" (sürüm hâlâ o ise)
function updatedNote(id) {
  const row = statuses[id];
  return row && row.updated && row.updated === row.status.version
    ? t("overview.updated", { version: row.updated, ago: agoText(new Date(row.updated_at)) }) : "";
}
function latestFor(id) {
  const s = statuses[id] && statuses[id].status;
  if (!s) return null;
  const latest = serviceVersions[/windows/i.test(s.os || "") ? "windows" : "linux"];
  return latest && versionNewer(latest, s.version) ? latest : null;
}
function updateFor(id) {
  const s = statuses[id] && statuses[id].status;
  return s && (s.features || []).includes("update") ? latestFor(id) : null;
}
// Yeni sürüm var ama servis kendini güncelleyemiyor (eski servis): elle kurulum gerekir
function manualUpdateFor(id) {
  const s = statuses[id] && statuses[id].status;
  return s && !(s.features || []).includes("update") ? latestFor(id) : null;
}

function loadMachines() {
  loadServiceVersions().then(() => renderMachines());
  return fetch(API_URL + "/machines")
    .then((response) => {
      if (!response.ok) throw new Error(t("error.http", { status: response.status }));
      return response.json();
    })
    .then((data) => {
      machines = {};
      machineList = data;
      data.forEach((m) => { machines[m.id] = m.name; });
      const select = $("machine");
      const current = select.value;
      // İş formunda kaldırılmakta olan makineler seçilemez
      select.innerHTML = `<option value="">${esc(t("common.pick_machine"))}</option>` +
        data.filter((m) => !m.removal_requested_at)
          .map((m) => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join("");
      select.value = current in machines ? current : "";
      updateJobMachines();
      render();
      renderMachines();
      loadRemoved();   // kaldırma bitince makine "Removed machines" listesine geçer
    })
    .catch((error) => showApiError(t("machines.load_failed", { error: error.message })));
}

// Ekranda makinenin id'si yerine adı görünür (adı bilinmiyorsa id)
function machineName(id) {
  return machines[id] || id;
}

// İşi API'ye gönder: yeni iş POST /jobs, düzenlenen iş PUT /jobs/{id}, silinen iş DELETE /jobs/{id}.
// Her istek sadece kendi işine dokunur; sonra liste API'deki gerçek hâliyle yenilenir.
function saveJob(method, url, job) {
  fetch(API_URL + url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: job === undefined ? undefined : JSON.stringify(job)
  })
    .then((response) => {
      if (response.ok) { $("api-error").hidden = true; return; }
      // API'nin bilinen hata kodu varsa onun yazısı (örneğin hedef klasörü başka iş kullanıyor)
      return response.json().catch(() => ({})).then((data) => {
        const key = "form.error_" + String(data.detail).replace(/^job_/, "");
        throw new Error(typeof data.detail === "string" && key in TEXTS ? t(key) : t("error.http", { status: response.status }));
      });
    })
    .catch((error) => showApiError(t("jobs.save_failed", { error: error.message })))
    .finally(load);
}

// Makinelerin durumunu API'den al (zil gelince; canlı haber yoksa birkaç saniyede bir)
function loadStatus() {
  return fetch(API_URL + "/status")
    .then((response) => {
      if (!response.ok) throw new Error(t("error.http", { status: response.status }));
      return response.json();
    })
    .then((data) => {
      statuses = {};
      data.forEach((row) => { statuses[row.machine_id] = row; });
      statusesChanged();
    })
    .catch(() => {});   // durum alınamazsa liste eskisi gibi görünür; hata kutusu işler içindir
}
// Tek bir makinenin durumu (zil o makine için çaldı: yedek sürerken 5 saniyede bir; bütün makineler sorulmaz)
function loadMachineStatus(ids) {
  // Sadece bu makinelerin durumu (zil): /status?machine_id=a&machine_id=b
  return fetch(API_URL + "/status?" + ids.map((id) => "machine_id=" + encodeURIComponent(id)).join("&"))
    .then((response) => {
      if (!response.ok) throw new Error(t("error.http", { status: response.status }));
      return response.json();
    })
    .then((data) => {
      const got = {};
      data.forEach((row) => { got[row.machine_id] = row; });
      ids.forEach((id) => { if (got[id]) statuses[id] = got[id]; else delete statuses[id]; });
      statusesChanged();
    })
    .catch(() => {});
}
function statusesChanged() {
  if (!form.hidden) { updateEncryptField(); updateDatedField(); updateMachineNote(); }   // servis ne yapabiliyor, sürümü
  render();
  if (!$("pane-machines").hidden && !$("settings-view").hidden) renderMachines();
  if (!$("overview-view").hidden) renderOverview();
}

// Hedef türlerini API'den al (api/targets.json); sonra formdaki listeyi kur
function loadTargets() {
  apiJson("/targets")
    .then((data) => { targetTypes = data; if (form.hidden) fillTargetTypes(); render(); })
    .catch((error) => showApiError(t("targets.load_failed", { error: error.message })));
}
// Bir hedef türünün yazı olmayan bilgisi (local_path); targets.json'da yoksa boş
function targetInfo(type) {
  return targetTypes[type] || {};
}
// Hedef türünün yazısı (dil dosyasında target.<tür>.<ad>); yoksa boş
function targetText(type, name) {
  const key = "target." + type + "." + name;
  return key in TEXTS ? t(key) : "";
}
// Hedef türünün görünen adı; dil dosyasında yoksa türün kendi adı görünür
function typeLabel(type) {
  return targetText(type, "label") || type;
}

function timeText(iso) {
  return iso ? iso.replace("T", " ") : "—";
}

// ---- Loglar sekmesi ----
let logsRequest = 0;   // sadece en son isteğin cevabı gösterilir (eski, filtresiz cevap sonradan gelip üzerine yazmasın)
// Gösterilen loglar: yeni satır zili gelince (canlı haber) sadece son gösterilenden sonrakiler sorulup başa eklenir.
// Filtre değiştiyse, çok satır geldiyse ya da yeni satırlar saat sırasına uymuyorsa (makinelerin saati farklı olabilir)
// liste baştan yüklenir.
let logRows = null, logRowsKey = "";
function logParams() {
  const params = new URLSearchParams();
  if ($("log-client").value) params.set("machine_id", $("log-client").value);
  if ($("log-level").value) params.set("level", $("log-level").value);
  // Zaman filtresi: bugün ya da son 7 gün (API'nin saatine göre)
  if ($("log-since").value) {
    const d = apiNow();
    if ($("log-since").value === "week") d.setDate(d.getDate() - 6);
    params.set("since", dayKey(d));
  }
  if ($("log-search").value.trim()) params.set("q", $("log-search").value.trim());
  return params;
}
function loadLogs() {
  logsChecked = Date.now();   // sigorta sayacı (aşağıda): az önce soruldu
  const request = ++logsRequest;
  const params = logParams();
  fetch(API_URL + "/logs?" + params)
    .then((response) => {
      if (!response.ok) throw new Error(t("error.http", { status: response.status }));
      return response.json();
    })
    .then((rows) => {
      if (request !== logsRequest) return;
      logRows = rows;
      logRowsKey = params.toString();
      renderLogs();
    })
    .catch((error) => {
      $("log-error").textContent = t("logs.load_failed", { error: error.message });
      $("log-error").hidden = false;
    });
}
function loadNewLogs() {
  const params = logParams();
  const top = logRows && logRows.length ? Math.max(...logRows.map((r) => r.id || 0)) : 0;
  if (!logRows || params.toString() !== logRowsKey || !top) { loadLogs(); return; }
  const request = ++logsRequest;
  params.set("after_id", top);
  fetch(API_URL + "/logs?" + params)
    .then((response) => {
      if (!response.ok) throw new Error(t("error.http", { status: response.status }));
      return response.json();
    })
    .then((rows) => {
      if (request !== logsRequest || !rows.length) return;
      if (rows.length >= 500 || (logRows.length && rows[rows.length - 1].time < logRows[0].time)) { loadLogs(); return; }
      logRows = rows.concat(logRows).slice(0, 500);
      renderLogs();
    })
    .catch(() => loadLogs());
}
function renderLogs() {
  const rows = logRows || [];
  $("log-error").hidden = true;
  $("logs").innerHTML = rows.length ? rows.map((r) => `
        <div class="log">
          <time>${esc(timeText(r.time))}</time>
          <span class="client">${esc(r.machine_name || r.machine_id)}</span>
          <span class="lvl ${esc(r.level)}">${esc(t("level." + r.level))}</span>
          <div class="msg">${esc(r.code ? t(r.code, r.params) : r.message)}${r.error ? `<details><summary>${esc(t("logs.error_detail"))}</summary><pre>${esc(r.error)}</pre></details>` : ""}</div>
        </div>`).join("")
        : `<div class="empty">${esc(t("logs.empty"))}</div>`;
}

// Seçeneklerin değeri makine id'si, görünen yazısı makine adı; ada göre sıralı
function machineOptions(ids) {
  return ids.sort((a, b) => machineName(a).localeCompare(machineName(b)))
    .map((id) => `<option value="${esc(id)}">${esc(machineName(id))}</option>`).join("");
}

// Makine filtresindeki seçenekler: işlerde ve durumlarda geçen makineler
function updateLogClients() {
  const ids = [...new Set([...jobs.map((j) => j.machine_id), ...Object.keys(statuses)])];
  const select = $("log-client");
  const current = select.value;
  select.innerHTML = `<option value="">${esc(t("common.all"))}</option>` + machineOptions(ids);
  select.value = ids.includes(current) ? current : "";
}

// Üstteki dört sekme. Geri yükleme bir sekme değil: İşler'deki bir işin "Geri yükle" düğmesiyle açılır.
const TABS = ["overview", "jobs", "restore", "logs", "settings"];
function showTab(name) {
  TABS.forEach((tab) => {
    $(tab + "-view").hidden = tab !== name;
    $("tab-" + tab).setAttribute("aria-selected", String(tab === name));
  });
  closeMachineDrawer();
  restoreRun++;   // geri yükleme sayfasından çıkıldıysa bekleyen istekler yok sayılsın
  if (name !== "restore" && picks.size) clearPicks();
  if (name !== "restore") $("r-done").hidden = true;   // seçilen dosyalar sayfadan çıkınca temizlenir
  // Sayfa başlığı ve açıklaması, sekmeye göre
  $("page-title").textContent = t("page." + name + ".title");
  $("page-desc").textContent = t("page." + name + ".desc");
  addBtn.hidden = name !== "jobs";   // "Yeni iş" butonu sadece İşler sekmesinde
  $("ov-add-machine").hidden = $("ov-add-job").hidden = name !== "overview";
  if (name !== "jobs") openForm(false);
  if (name === "overview") { loadOverview(); renderOverview(); }
  if (name === "logs") { updateLogClients(); loadLogs(); }
  if (name === "settings") showSettings(currentSettings);
  if (name === "restore") initRestore();
  // Liste her girişte yeniden çekilir (API yeniden başladıysa boş kalmasın). Bir iş düzenlenirken çekilmez:
  // liste değişirse düzenlenen satırın sırası kayabilir
  if (name === "jobs" && editIndex === null) load();
  // Açık sayfa adreste durur (…/#jobs): sayfa yenilenince aynı sayfa açılır
  try { history.replaceState(null, "", "#" + name); } catch { /* adres değiştirilemedi: önemli değil */ }
}

$("tab-overview").addEventListener("click", () => showTab("overview"));
$("tab-jobs").addEventListener("click", () => showTab("jobs"));
$("tab-logs").addEventListener("click", () => showTab("logs"));
$("tab-restore").addEventListener("click", () => showTab("restore"));
$("tab-settings").addEventListener("click", () => showTab("settings"));

// Ayarlar'ın kendi menüsü: Makineler, Bildirim kanalları, Hesap
const SETTINGS = ["machines", "channels", "account"];
let currentSettings = "machines";
function showSettings(name) {
  currentSettings = name;
  SETTINGS.forEach((s) => {
    $("pane-" + s).hidden = s !== name;
    $("sub-" + s).setAttribute("aria-current", String(s === name));
  });
  if (name === "machines") { loadMachines(); loadEnroll(); }
  if (name === "channels") initChannels();
  if (name === "account") { $("pw-ok").hidden = $("pw-error").hidden = true; loadAccount(); }
}
SETTINGS.forEach((s) => $("sub-" + s).addEventListener("click", () => showSettings(s)));

// ---- Ayarlar ----
$("password-form").addEventListener("submit", (e) => {
  e.preventDefault();
  if ($("pw-submit").disabled) return;   // geri sayım sürerken Enter ile de gönderilmez
  $("pw-error").hidden = true;
  $("pw-ok").hidden = true;
  const current = $("pw-current").value;
  const next = $("pw-new").value;
  const fail = (text) => { $("pw-error").textContent = text; $("pw-error").hidden = false; };
  if (!current || !next) return fail(t("settings.pw_required"));
  if (next.length < 8) return fail(t("settings.pw_too_short"));
  if (next !== $("pw-new2").value) return fail(t("settings.pw_mismatch"));
  fetch(API_URL + "/account/password", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ current, new: next })
  }).then((response) => response.json().then((data) => {
    if (response.ok) {
      $("password-form").reset();
      $("pw-ok").textContent = t("settings.pw_changed");
      $("pw-ok").hidden = false;
    } else if (data.detail === "wrong_current_password") {
      const left = attemptsLeft(response);
      fail(left ? t("settings.pw_wrong_left", { n: left }) : t("settings.pw_wrong"));
      $("pw-current").value = "";
      $("pw-current").focus();
    } else if (response.status === 429) {
      lockFor(response, "pw-error", "pw-submit", "settings.pw_submit", ["pw-current", "pw-new", "pw-new2"], "login.locked");
    } else {
      fail(t("settings.pw_failed", { status: response.status }));
    }
  }));
});

// ---- Bildirim kanalları ----
// Kanallar Ayarlar > Bildirim kanalları sayfasında eklenir, düzenlenir, silinir; iş formunda sadece seçilir.
// İstekler API'ye gider, API bildirim sistemine iletir (hesap bilgisini API ekler).
function channelTypeLabel(type) {
  const key = "channel_type." + type + ".label";
  return key in TEXTS ? t(key) : type;
}
// Kanalın görünen adı: verilmişse adı, yoksa "tür: adres"
function channelLabel(c) {
  return c.name || channelTypeLabel(c.type) + ": " + c.address;
}
// API'nin ya da bildirim sisteminin hata kodu -> yazı (notification.error.<kod>); bilinmiyorsa HTTP kodu
function channelErrorText(status, detail) {
  const key = "notification.error." + detail;
  return typeof detail === "string" && key in TEXTS ? capitalize(t(key)) : t("channels.failed", { status });
}
function channelRequest(method, url, body) {
  return fetch(API_URL + url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body)
  }).then((response) => response.json().catch(() => ({})).then((data) => {
    if (!response.ok) throw new Error(channelErrorText(response.status, data.detail));
    return data;
  }));
}

function loadChannels() {
  return channelRequest("GET", "/notification/channels")
    .then((data) => { channels = data; channelsLoaded = true; channelsError = ""; })
    .catch((error) => { channelsLoaded = false; channelsError = t("channels.load_failed", { error: error.message }); })
    .finally(() => {
      renderChannels();
      renderRules();
      // Form açıksa kutular yenilenir, formdaki seçim korunur (kutular yoksa düzenlenen işin kanalları)
      const checked = [...$("job-channels").querySelectorAll("input:checked")].map((input) => input.value);
      const selected = $("job-channels").children.length ? checked : (editIndex !== null ? jobs[editIndex].channel_ids || [] : []);
      renderJobChannels(selected);
    });
}

// İş formundaki kanal kutuları (haftanın günleri gibi); selected: işaretli gelecek kanalların id'leri
function renderJobChannels(selected = []) {
  $("job-channels").innerHTML = channels.map((c) =>
    `<label class="pick${c.verified ? "" : " unverified"}"><input type="checkbox" id="job-channel-${esc(c.id)}" value="${esc(c.id)}"><span>${esc(channelLabel(c))}${c.verified ? "" : ` <small>· ${esc(t("channels.pending_chip"))}</small>`}</span></label>`
  ).join("");
  channels.forEach((c) => { $("job-channel-" + c.id).checked = selected.includes(c.id); });
  $("job-channels").hidden = !channelsLoaded || !channels.length;
  $("job-channels-hint").textContent = !channelsLoaded ? channelsError
    : channels.length ? t("form.channels_hint") : t("form.channels_empty");
}

// Kanal id'lerinden adlar (silinmiş kanallar atlanır)
function channelNames(ids) {
  return (ids || []).map((id) => channels.find((c) => c.id === id)).filter(Boolean).map(channelLabel);
}

// ---- Genel bildirim kuralları ----
function loadRules() {
  return apiJson("/notification/rules").then((data) => { rules = data; renderRules(); render(); }).catch(() => {});
}

// İki form da aynı yapıda: kanal kutuları (+ raporda gün ve saat); kayıtlı hâli gösterilir
function renderRules() {
  ["general", "weekly_report"].forEach((kind) => {
    const box = $("rule-" + kind).querySelector(".rule-channels");
    box.innerHTML = channels.length
      ? channels.map((c) => `<label class="pick${c.verified ? "" : " unverified"}"><input type="checkbox" value="${esc(c.id)}"${(rules[kind].channel_ids || []).includes(c.id) ? " checked" : ""}><span>${esc(channelLabel(c))}${c.verified ? "" : ` <small>· ${esc(t("channels.pending_chip"))}</small>`}</span></label>`).join("")
      : `<p class="hint">${esc(t("rules.no_channels"))}</p>`;
  });
  $("report-weekday").innerHTML = [0, 1, 2, 3, 4, 5, 6].map((d) => `<option value="${d}">${esc(t("weekday." + d))}</option>`).join("");
  $("report-weekday").value = String(rules.weekly_report.weekday ?? 0);
  $("report-time").value = rules.weekly_report.time || "09:00";
}

// Kanal, gün ya da saat değişince kendiliğinden kaydedilir (ayrı Kaydet butonu yok). Saat yazılırken her rakamda
// kaydedilmesin diye kısa bir bekleme var. Kaydedilemezse kayıtlı hâline döner ve hata yazılır.
function saveRule(ruleForm) {
  const kind = ruleForm.id.slice("rule-".length);
  const error = ruleForm.querySelector(".error");
  const status = ruleForm.querySelector(".rule-status");
  const body = { channel_ids: [...ruleForm.querySelectorAll(".rule-channels input:checked")].map((input) => input.value) };
  if (kind === "weekly_report") {
    if (!$("report-time").value) return;   // saat yarım yazılmış: tamamlanınca kaydedilir
    Object.assign(body, { weekday: Number($("report-weekday").value), time: $("report-time").value });
  }
  const run = ruleForm.saveRun = (ruleForm.saveRun || 0) + 1;   // son değişikliğin cevabı geçerli
  error.hidden = true;
  status.classList.remove("shown");
  fetch(API_URL + "/notification/rules/" + kind, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
    .then((response) => {
      if (!response.ok) throw new Error(t("rules.failed", { status: response.status }));
      rules[kind] = body;
      if (run !== ruleForm.saveRun) return;
      status.textContent = t("rules.saved");
      status.classList.add("shown");
      clearTimeout(ruleForm.statusTimer);
      ruleForm.statusTimer = setTimeout(() => status.classList.remove("shown"), 2000);
      render();   // iş kartlarında "genel: ..." yazısı
    })
    .catch((failure) => {
      if (run !== ruleForm.saveRun) return;
      renderRules();   // kayıtlı hâline dön
      error.textContent = failure.message;
      error.hidden = false;
    });
}
document.querySelectorAll(".rule-form").forEach((ruleForm) => {
  ruleForm.addEventListener("submit", (e) => e.preventDefault());
  ruleForm.addEventListener("change", () => {
    clearTimeout(ruleForm.saveTimer);
    ruleForm.saveTimer = setTimeout(() => saveRule(ruleForm), 400);
  });
});

// Kaç iş bu kanala bildirim gönderiyor
function channelUse(id) {
  return jobs.filter((j) => (j.channel_ids || []).includes(id)).length;
}

function renderChannels() {
  $("channel-error").textContent = channelsError;
  $("channel-error").hidden = !channelsError;
  $("channel-list").hidden = !channelsLoaded;
  $("channel-list").innerHTML = channels.length
    ? `<div class="ch-grid">` + channels.map((c) => `
      <div class="chc">
        <span class="tile ${c.type === "email" ? "mail" : "push"}">${CHANNEL_ICONS[c.type] || CHANNEL_ICONS.other}</span>
        <div class="chc-t"><b>${esc(c.name || channelTypeLabel(c.type))} <span class="pill ${c.verified ? "ok" : "warn"}">${esc(t(c.verified ? "channels.verified" : "channels.pending"))}</span></b>
          <span class="muted small">${esc(channelTypeLabel(c.type))} · <span class="mono">${esc(c.address)}</span></span>
          <span class="muted small">${esc(countText("channels.used_n", channelUse(c.id)))}</span></div>
        ${kebab("channel:" + c.id, `<button class="edit" type="button" data-id="${esc(c.id)}">${MENU_ICONS.edit}${esc(t("channels.edit"))}</button><button class="trash" type="button" data-id="${esc(c.id)}"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14M10 11v6M14 11v6"/></svg>${esc(t("channels.remove"))}</button>`)}
          ${c.verified ? "" : `
          <form class="chc-verify" data-id="${esc(c.id)}" novalidate>
            <p class="hint">${esc(t("channels.pending_hint"))}</p>
            <div class="chc-code"><input type="text" class="mono" inputmode="numeric" autocomplete="one-time-code" maxlength="7"
                placeholder="${esc(t("channels.code_placeholder"))}" aria-label="${esc(t("channels.code_placeholder"))}">
              <button class="btn primary" type="submit">${esc(t("channels.verify"))}</button></div>
            <button class="link-btn resend-code" type="button" data-id="${esc(c.id)}">${esc(t(c.code_sent ? "channels.resend" : "channels.send_code"))}</button>
            <p class="error" role="alert" hidden></p>
          </form>`}
      </div>`).join("") + `</div>`
    : `<div class="empty">${esc(t("channels.empty"))}</div>`;
}
const CHANNEL_ICONS = {
  email: '<svg width="19" height="19" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2" fill="none" stroke="currentColor" stroke-width="1.9"/><path d="m3.5 6.5 8.5 6.5 8.5-6.5" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linejoin="round"/></svg>',
  other: '<svg width="19" height="19" viewBox="0 0 24 24" aria-hidden="true"><rect x="6.5" y="2.5" width="11" height="19" rx="2.5" fill="none" stroke="currentColor" stroke-width="1.9"/><path d="M11 18h2" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/></svg>',
};
$("channel-add-btn").addEventListener("click", () => {
  fillChannelForm(null);
  $("channel-form").scrollIntoView({ block: "center", behavior: "smooth" });
  $("channel-name").focus({ preventScroll: true });
});

// Kanal formu: yeni kanal ya da düzenlenen kanal (channel: {id, name, type, address})
function fillChannelForm(channel) {
  editChannel = channel ? channel.id : null;
  const types = channelTypes.slice();
  if (channel && !types.includes(channel.type)) types.push(channel.type);   // türü kapatılmışsa da görünsün
  $("channel-type").innerHTML = types.map((k) => `<option value="${esc(k)}">${esc(channelTypeLabel(k))}</option>`).join("");
  if (channel) $("channel-type").value = channel.type;
  $("channel-name").value = channel ? channel.name || "" : "";
  $("channel-address").value = channel ? channel.address : "";
  updateChannelPlaceholder();
  $("channel-form-title").textContent = channel ? t("channels.edit_title") : t("channels.add_title");
  $("channel-submit").textContent = channel ? t("common.save") : t("form.add");
  $("channel-cancel").hidden = !channel;
  $("channel-form-error").hidden = true;
}
function updateChannelPlaceholder() {
  const key = "channel_type." + $("channel-type").value + ".placeholder";
  $("channel-address").placeholder = key in TEXTS ? t(key) : "";
}

// Ayarlar > Bildirim kanalları açılınca: türler ve kanallar yeniden alınır, form boşalır
function initChannels() {
  $("channel-ok").hidden = true;
  fillChannelForm(null);
  channelRequest("GET", "/notification/types")
    .then((data) => { channelTypes = data; if (editChannel === null) fillChannelForm(null); })
    .catch((error) => { $("channel-form-error").textContent = error.message; $("channel-form-error").hidden = false; });
  loadChannels();
  loadRules();
}

$("channel-type").addEventListener("change", updateChannelPlaceholder);
$("channel-cancel").addEventListener("click", () => fillChannelForm(null));

$("channel-form").addEventListener("submit", (e) => {
  e.preventDefault();
  $("channel-form-error").hidden = true;
  $("channel-ok").hidden = true;
  const name = $("channel-name").value.trim();
  const type = $("channel-type").value;
  const address = $("channel-address").value.trim();
  if (!type || !address) {
    $("channel-form-error").textContent = t("channels.required");
    $("channel-form-error").hidden = false;
    return;
  }
  const request = editChannel === null
    ? channelRequest("POST", "/notification/channels", { name, type, address })
    : channelRequest("PUT", "/notification/channels/" + encodeURIComponent(editChannel), { name, type, address });
  const label = name || address;
  const adding = editChannel === null;
  request
    .then((result) => {
      fillChannelForm(null);
      $("channel-ok").textContent = adding
        ? t(result.code_sent ? "channels.added_code" : "channels.added_nocode", { address })
        : t("channels.saved", { address: label });
      $("channel-ok").hidden = false;
      return loadChannels().then(() => {
        // Yeni kanalın kod alanına geç
        const form = adding && document.querySelector(`.chc-verify[data-id="${CSS.escape(result.id || "")}"]`);
        if (form) { form.scrollIntoView({ block: "center", behavior: "smooth" }); form.querySelector("input").focus({ preventScroll: true }); }
      });
    })
    .catch((error) => { $("channel-form-error").textContent = error.message; $("channel-form-error").hidden = false; });
});

// Kanal onayı: kartın içindeki kod formu
$("channel-list").addEventListener("submit", (e) => {
  const verifyForm = e.target.closest(".chc-verify");
  if (!verifyForm) return;
  e.preventDefault();
  const id = verifyForm.dataset.id;
  const error = verifyForm.querySelector(".error");
  const button = verifyForm.querySelector('button[type="submit"]');
  error.hidden = true;
  button.disabled = true;
  channelRequest("POST", "/notification/channels/" + encodeURIComponent(id) + "/verify", { code: verifyForm.querySelector("input").value })
    .then(() => {
      const channel = channels.find((c) => c.id === id);
      $("channel-ok").textContent = t("channels.verified_ok", { address: channel ? channel.name || channel.address : "" });
      $("channel-ok").hidden = false;
      loadChannels();
    })
    .catch((failure) => { error.textContent = failure.message; error.hidden = false; button.disabled = false; });
});
$("channel-list").addEventListener("click", (e) => {
  const resend = e.target.closest(".resend-code");
  if (!resend) return;
  const form = resend.closest(".chc-verify");
  const error = form.querySelector(".error");
  error.hidden = true;
  resend.disabled = true;
  channelRequest("POST", "/notification/channels/" + encodeURIComponent(resend.dataset.id) + "/send-code")
    .then(() => {
      const channel = channels.find((c) => c.id === resend.dataset.id);
      error.classList.remove("error"); error.classList.add("ok-msg");
      error.textContent = t("channels.code_sent", { address: channel ? channel.address : "" });
      error.hidden = false;
      resend.textContent = t("channels.resend");
      setTimeout(() => { resend.disabled = false; }, 60000);   // tekrar göndermek için en az 60 saniye
      form.querySelector("input").focus();
    })
    .catch((failure) => { error.classList.add("error"); error.classList.remove("ok-msg"); error.textContent = failure.message; error.hidden = false; resend.disabled = false; });
});

$("channel-list").addEventListener("click", (e) => {
  const editBtn = e.target.closest(".edit");
  const trashBtn = e.target.closest(".trash");
  if (!editBtn && !trashBtn) return;
  const channel = channels.find((c) => c.id === (editBtn || trashBtn).dataset.id);
  if (!channel) return;
  $("channel-error").hidden = true;
  $("channel-ok").hidden = true;
  if (editBtn) {
    fillChannelForm(channel);
    $("channel-name").focus();
    return;
  }
  // Kanal işlerde kullanılıyorsa onay penceresinde kaç işte olduğu da yazar; silinince o işlerden de çıkar
  const used = jobs.filter((j) => (j.channel_ids || []).includes(channel.id)).length;
  const question = used ? t("channels.remove_confirm_used", { address: channel.name || channel.address, n: used })
    : t("channels.remove_confirm", { address: channel.name || channel.address });
  askConfirm({ title: t("channels.remove") + "?", text: question, ok: t("channels.remove") }).then((yes) => {
    if (!yes) return;
    channelRequest("DELETE", "/notification/channels/" + encodeURIComponent(channel.id))
      .then(() => { if (editChannel === channel.id) fillChannelForm(null); loadChannels(); load(); })
      .catch((error) => { $("channel-error").textContent = error.message; $("channel-error").hidden = false; });
  });
});

// ---- Makineler ----
// Makine eklemek: panelde makine başına bir kurulum kodu oluşturulur, kurulumda girilir (Windows kurulum
// dosyası ya da Linux komutu). Makine kaydolunca hesaba kendiliğinden eklenir, kod listeden düşer.
// İstek sonucu HTTP koduyla döner: hata mesajı koda göre seçilir.
function machineRequest(method, url, body) {
  return fetch(API_URL + url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body)
  }).then((response) => response.status)
    .catch(() => 0);   // sunucuya ulaşılamadı (internet yok): 0
}


// "Çevrimdışı" yanındaki bilgi: makine neden çevrimdışı olabilir, ne yapılır
function offlineTip() {
  return ` <button class="tip" type="button" aria-label="${esc(t("machines.offline_about"))}" data-tip="${esc(t("machines.offline_tip"))}">?</button>`;
}

// Kaldırılan makine: 10 dakikadır kaldırılamadıysa makineye ulaşılamıyor (sarı not); 24 saatte kırmızı (API karar verir)
const REMOVAL_NOTE_AFTER = 10 * 60 * 1000;

// Satırın durum hücresi ve işlem butonları: kaldırılıyorsa "Kaldırılıyor…" (+ not), değilse çevrimiçi / değil
function machineRow(m) {
  const st = machineState(m.id);
  if (m.removal_requested_at) {
    const stuck = Boolean(m.removal_warned_at);
    const late = apiNow() - new Date(m.removal_requested_at) >= REMOVAL_NOTE_AFTER;
    const note = stuck ? `<span class="row-note stuck">${esc(t("machines.removal_stuck"))}</span>`
      : late ? `<span class="row-note warn">${esc(t("machines.removing_offline"))}</span>` : "";
    return {
      cls: stuck ? "removing stuck" : "removing",
      status: `<span class="dot off"></span> ${esc(t("machines.removing"))}${note}`,
      acts: stuck ? `<button class="edit danger-link forget" type="button" data-id="${esc(m.id)}">${esc(t("machines.remove_anyway"))}</button>` : ""
    };
  }
  // Servis makinede durdurulduysa (bilgisayar kapanırken değil): kırmızı not
  const stopped = st.row && st.row.stopped;
  const shutdownNote = st.shutdown ? `<span class="row-note muted">${esc(t("machines.shutdown_note", { time: dateTimeText(new Date(st.shutdown)) }))}</span>` : "";
  return {
    cls: "",
    status: stopped
      ? `<span class="dot off"></span> ${esc(t("machines.stopped"))}<span class="row-note stuck">${esc(t("machines.stopped_note"))}</span>`
      : `<span class="dot ${st.online ? "" : "off"}"></span> ${esc(capitalize(st.online ? t("machines.online") : st.seen ? offlineWord(st) : t("overview.never_seen")))}${st.online || !st.seen || st.shutdown ? "" : offlineTip()}${shutdownNote}`,
    acts: (st.online && updateFor(m.id) ? `<button class="edit update-service" type="button" data-id="${esc(m.id)}">${MENU_ICONS.update}${esc(t("machines.update", { version: updateFor(m.id) }))}</button>` : "") +
      `<button class="edit" type="button" data-id="${esc(m.id)}">${MENU_ICONS.edit}${esc(t("machines.rename"))}</button><button class="edit removal-code" type="button" data-id="${esc(m.id)}">${MENU_ICONS.key}${esc(t("machines.removal_code"))}</button><button class="trash" type="button" data-id="${esc(m.id)}"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14M10 11v6M14 11v6"/></svg>${esc(t("machines.remove"))}</button>`
  };
}

// Menü ikonları ve "⋯" menüsü (satır işlemleri). Liste birkaç saniyede bir yeniden çizildiği için açık menü
// openMenu'da tutulur, yeniden çizimde açık kalır.
const MENU_ICONS = {
  edit: '<svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20h4L19 9l-4-4L4 16z" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linejoin="round"/></svg>',
  key: '<svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true"><circle cx="8" cy="15" r="4" fill="none" stroke="currentColor" stroke-width="1.9"/><path d="m11 12 8-8M16 7l3 3" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/></svg>',
  update: '<svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v11M7 10l5 5 5-5M5 20h14" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg>',
};
let openMenu = null;
function kebab(key, items) {
  const open = openMenu === key;
  return `<div class="kebab-wrap"><button class="kebab" type="button" data-menu="${esc(key)}" aria-haspopup="menu" aria-expanded="${open}" aria-label="${esc(t("machines.actions"))}">
    <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true"><circle cx="5" cy="12" r="1.7" fill="currentColor"/><circle cx="12" cy="12" r="1.7" fill="currentColor"/><circle cx="19" cy="12" r="1.7" fill="currentColor"/></svg></button>
    <div class="kmenu" role="menu"${open ? "" : " hidden"}>${items}</div></div>`;
}
document.addEventListener("click", (e) => {
  const button = e.target.closest(".kebab");
  const next = button && openMenu !== button.dataset.menu ? button.dataset.menu : null;
  if (openMenu === next) return;
  openMenu = next;
  document.querySelectorAll(".kebab").forEach((k) => {
    const open = k.dataset.menu === openMenu;
    k.setAttribute("aria-expanded", String(open));
    k.nextElementSibling.hidden = !open;
  });
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && openMenu) { openMenu = null; document.querySelectorAll(".kmenu").forEach((m) => { m.hidden = true; }); } });

// Makinenin işletim sistemi Linux mu (ikon için)
const isLinux = (id) => /linux|ubuntu|debian|fedora|centos|rhel|rocky|mint|suse|arch/i.test(systemLine(id));
const machineIcon = (id) => isLinux(id)
  ? '<svg width="19" height="19" viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="3.5" width="16" height="7" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.9"/><rect x="4" y="13.5" width="16" height="7" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.9"/><circle cx="8" cy="7" r="1" fill="currentColor"/><circle cx="8" cy="17" r="1" fill="currentColor"/></svg>'
  : '<svg width="19" height="19" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="12" rx="2" fill="none" stroke="currentColor" stroke-width="1.9"/><path d="M8 20h8M12 16v4" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/></svg>';

function renderMachines() {
  const list = machineList;
  $("machine-count").textContent = list.length ? t("machines.count", { n: list.length }) : "";
  $("machine-list").innerHTML = list.length
    ? `<div class="mhead"><span></span><span>${esc(t("machines.col_name"))}</span><span>${esc(t("machines.col_status"))}</span>
        <span>${esc(t("machines.col_jobs"))}</span><span>${esc(t("machines.col_added"))}</span><span></span></div>` +
      list.map((m) => {
        const row = machineRow(m);
        const lit = Date.now() < flashRows.until && flashRows.ids.includes(m.id) ? " flash" : "";
        return `<div class="mrow ${row.cls}${lit}" data-machine="${esc(m.id)}" tabindex="0" role="button" aria-label="${esc(t("machines.details_of", { name: m.name }))}">
        <span class="tile${isLinux(m.id) ? " lin" : ""}">${machineIcon(m.id)}</span>
        <span class="nm"><b>${esc(m.name)}</b>${systemLine(m.id) ? `<span class="machine-sub">${esc(systemLine(m.id))}</span>` : ""}</span>
        <span class="mst">${row.status}</span>
        <span class="muted">${m.removal_requested_at ? "—" : esc(countText("overview.sum_jobs", jobs.filter((j) => j.machine_id === m.id).length))}</span>
        <span class="muted small nowrap">${esc(m.created_at ? dateText(m.created_at) : "—")}</span>
        <span class="macts">${row.acts ? kebab("machine:" + m.id, row.acts) : ""}</span>
      </div>`;
      }).join("")
    : `<div class="empty">${esc(t("machines.empty"))}</div>`;
  renderMachineDrawer();
}

// ---- Makine paneli: satıra tıklayınca sağdan açılır ----
// Makinenin durumu ve bilgileri, açık sorunları, işleri ve son olayları; altta işlemler (menüdekilerle aynı)
let drawerMachine = null;
function openMachineDrawer(id) {
  drawerMachine = id;
  $("mdrawer").hidden = false;
  $("mdrawer-backdrop").hidden = false;
  renderMachineDrawer();
  $("mdrawer-close").focus();
}
function closeMachineDrawer() {
  if (!drawerMachine) return;
  const id = drawerMachine;
  drawerMachine = null;
  $("mdrawer").hidden = true;
  $("mdrawer-backdrop").hidden = true;
  const row = document.querySelector(`.mrow[data-machine="${CSS.escape(id)}"]`);
  if (row) row.focus();
}
function renderMachineDrawer() {
  if (!drawerMachine) return;
  const m = machineList.find((x) => x.id === drawerMachine);
  if (!m) { closeMachineDrawer(); return; }
  const st = machineState(m.id);
  const row = machineRow(m);
  // "Servis durduruldu" en üstteki durumda zaten yazıyor: açık sorunlarda ikinci kez gösterilmez
  const problems = overview ? overview.problems.filter((p) => p.machine_id === m.id && p.kind !== "stopped") : [];
  const mjobs = jobs.filter((j) => j.machine_id === m.id);
  const events = overview ? overview.events.filter((e) => e.machine_id === m.id).slice(0, 6) : [];
  $("mdrawer-title").textContent = m.name;
  const meta = [systemLine(m.id), st.seen ? t("machines.last_seen", { time: agoText(st.seen) }) : t("overview.never_seen"),
    m.created_at ? t("machines.added", { date: dateText(m.created_at) }) : ""].filter(Boolean);
  $("mdrawer-body").innerHTML = `
    <div class="md-top"><span class="tile big${isLinux(m.id) ? " lin" : ""}">${machineIcon(m.id)}</span>
      <div><div class="mst">${row.status}</div>${meta.map((x) => `<div class="muted small">${esc(x)}</div>`).join("")}</div></div>
    <section class="md-sec"><h3>${esc(t("overview.problems"))}</h3>
      ${problems.length ? problems.map((p) => `<div class="md-prob">${icon(WARN_PROBLEMS.includes(p.kind) ? "warn" : "bad", WARN_PROBLEMS.includes(p.kind) ? "warn" : "bad")}
        <div><b>${esc(t("problem." + p.kind + ".title"))}</b><span>${esc([p.job, problemDetail(p.kind, p.params)].filter(Boolean).join(" · "))}</span></div></div>`).join("")
        : `<p class="md-empty">${icon("ok", "good")}${esc(t("overview.problems_empty"))}</p>`}
    </section>
    <section class="md-sec"><div class="md-head"><h3>${esc(t("tab.jobs"))} <span class="muted">· ${mjobs.length}</span></h3>
      ${mjobs.length ? `<span class="md-links"><button class="more" type="button" data-go="restore">${esc(t("tab.restore"))}</button><button class="more" type="button" data-go="jobs">${esc(t("machines.show_in_jobs"))}</button></span>` : ""}</div>
      ${mjobs.length ? mjobs.map((j) => {
        const s = statuses[m.id] && statuses[m.id].status.jobs.find((x) => x.id === j.id);
        return `<div class="md-job"><div class="md-path"><span class="mono">${esc(j.source)}</span><span class="muted small">→ ${esc(typeLabel(j.target_type))} · <span class="mono">${esc(j.target)}</span></span></div>
          <div class="md-jr">${jobBadge(j, s)}<span class="muted small">${esc(s && s.last_run ? agoText(new Date(s.last_run)) : scheduleText(j.schedule))}</span></div></div>`;
      }).join("") : `<p class="md-empty">${esc(t("machines.no_jobs"))}</p>`}
    </section>
    <section class="md-sec"><div class="md-head"><h3>${esc(t("machines.events"))}</h3>
      <button class="more" type="button" data-go="logs">${esc(t("machines.show_in_logs"))}</button></div>
      ${events.length ? events.map((e) => {
        const kind = EVENT_BAD.has(e.kind) ? "bad" : EVENT_GOOD.has(e.kind) ? "ok" : "info";
        return `<div class="ev">${icon(kind, kind)}<div><b>${esc(eventText(e))}</b><span>${esc(eventDetail(e) || "")}</span></div>
          <time title="${esc(dateTimeText(new Date(e.time)))}">${esc(agoText(new Date(e.time)))}</time></div>`;
      }).join("") : `<p class="md-empty">${esc(t("overview.events_empty"))}</p>`}
    </section>
    ${row.acts ? `<div class="md-acts">${row.acts}</div>` : ""}`;
}
$("mdrawer-close").addEventListener("click", closeMachineDrawer);
$("mdrawer-backdrop").addEventListener("click", closeMachineDrawer);
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && drawerMachine && !openMenu) closeMachineDrawer(); });
$("mdrawer-body").addEventListener("click", (e) => {
  const go = e.target.closest("[data-go]");
  if (go) {
    const id = drawerMachine;
    closeMachineDrawer();
    if (go.dataset.go === "restore") {
      showRestore({ machine_id: id, id: null });
    } else if (go.dataset.go === "jobs") {
      showTab("jobs");
      $("job-state").value = ""; $("job-search").value = "";
      $("job-machine").value = id;
      render();
    } else {
      // Filtre sayfa açılmadan seçilir: loglar tek istekte, doğrudan bu makineninkiler gelir
      updateLogClients();
      $("log-client").value = id;
      showTab("logs");
      syncDropdowns();
    }
    return;
  }
  machineAction(e);
});

// ---- Kaldırılan makineler ----
// Hesaptan çıkmış makineler (en son kaldırılan en üstte): ne zaman, nasıl. Kaldırıldıktan 45 gün sonra otomatik
// silinirler. Çarpı / "Delete all": onaydan sonra hemen tamamen silinir (kaydı, logları, olayları, yedek geçmişi).
// Liste boşsa kart görünmez.
let removedList = [];

function loadRemoved() {
  return fetch(API_URL + "/removed-machines")
    .then((response) => (response.ok ? response.json() : Promise.reject()))
    .then((data) => { removedList = data; renderRemoved(); })
    .catch(() => {});
}

function renderRemoved() {
  $("removed-box").hidden = !removedList.length;
  $("removed-count").textContent = removedList.length;
  $("removed-list").innerHTML = removedList.length
    ? `<table class="tbl"><thead><tr><th>${esc(t("machines.col_name"))}</th><th>${esc(t("machines.removed_col_at"))}</th>
        <th>${esc(t("machines.removed_col_how"))}</th><th></th></tr></thead><tbody>` +
      removedList.map((m) => {
        return `<tr>
        <td><b>${esc(m.name || m.id)}</b></td>
        <td class="muted nowrap">${esc(m.removed_at ? dateTimeText(new Date(m.removed_at)) : "—")}</td>
        <td class="muted">${esc(m.how ? t("machines.how_" + m.how) : "—")}</td>
        <td class="acts"><button class="trash removed-delete" type="button" data-id="${esc(m.id)}" aria-label="${esc(t("machines.removed_delete"))}" title="${esc(t("machines.removed_delete"))}"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button></td>
      </tr>`;
      }).join("") + `</tbody></table>`
    : "";
}

// Kaldırılan makine kaldırıldıktan kaç gün sonra otomatik silinir (API'nin verdiği silinme tarihinden)
function removedDays(m) {
  return m && m.removed_at && m.delete_at ? Math.round((new Date(m.delete_at) - new Date(m.removed_at)) / 864e5) : 45;
}

function removedFail(status) {
  $("removed-error").textContent = !status ? t("machines.network_failed") : t("machines.action_failed", { status });
  $("removed-error").hidden = false;
}

$("removed-list").addEventListener("click", (e) => {
  const btn = e.target.closest(".removed-delete");
  if (!btn) return;
  $("removed-error").hidden = true;
  const m = removedList.find((x) => x.id === btn.dataset.id);
  if (!m) return;
  // Onayda: ne zaman otomatik silineceği (tarih + kaldırıldıktan kaç gün sonra) ve şimdi silmenin sonucu
  askConfirm({
    title: t("machines.delete_one_title", { name: m.name || m.id }),
    text: t("machines.delete_one_text", { date: m.delete_at ? dateText(m.delete_at) : "—", days: removedDays(m) }),
    ok: t("machines.delete_one_button")
  })
    .then((yes) => yes && machineRequest("DELETE", "/removed-machines/" + encodeURIComponent(m.id)))
    .then((status) => { if (status === 200 || status === 404) loadRemoved(); else if (status !== false) removedFail(status); });   // false: vazgeçildi
});

$("removed-toggle").addEventListener("click", () => {
  const open = $("removed-body").hidden;
  $("removed-body").hidden = !open;
  $("removed-toggle").setAttribute("aria-expanded", String(open));
});

$("removed-delete-all").addEventListener("click", () => {
  $("removed-error").hidden = true;
  askConfirm({ title: t("machines.delete_all_title", { count: removedList.length }),
    text: t("machines.delete_all_text", { days: removedDays(removedList[0]) }), ok: t("machines.delete_all_button") })
    .then((yes) => yes && machineRequest("DELETE", "/removed-machines"))
    .then((status) => { if (status === 200) loadRemoved(); else if (status !== false) removedFail(status); });   // false: vazgeçildi
});

// "2026-11-29T20:30:40" -> "29.11.2026" (dil dosyasındaki tarih biçimiyle)
function dateText(iso) {
  const d = new Date(iso);
  return t("date.short", { day: pad(d.getDate()), month: pad(d.getMonth() + 1), year: d.getFullYear() });
}

// Kurulum kodları: oluştur, bekleyenleri listele, iptal et
let enrollCodes = [];

function linuxCommand(code) {
  return "curl -fsSL " + location.origin + "/install.sh | sudo bash -s " + code;
}

function loadEnroll() {
  apiJson("/enroll-codes").then((list) => {
    enrollCodes = list;
    renderEnroll();
    // Gösterilen kod kullanıldıysa (makine eklendi) kutuyu kapat ve makineleri yenile
    const shown = $("enroll-code").textContent;
    if (!$("enroll-new").hidden && shown && !list.some((c) => c.code === shown)) {
      $("enroll-new").hidden = true;
      loadMachines();
    }
  }).catch(() => {});
}

function renderEnroll() {
  $("enroll-list").innerHTML = enrollCodes.length
    ? `<h3>${esc(t("machines.enroll_pending"))}</h3>` + enrollCodes.map((c) => `
      <div class="pend">
        <div class="pend-t">${c.name ? `<b>${esc(c.name)}</b>` : `<span class="muted">${esc(t("machines.enroll_hostname"))}</span>`}
          <span class="mono">${esc(c.code)}</span></div>
        <span class="muted small" title="${esc(t("machines.enroll_valid_col"))}">${esc(durationText(new Date(c.expires_at) - new Date()))}</span>
        <button class="edit cancel-code" type="button" data-code="${esc(c.code)}">${esc(t("machines.enroll_cancel"))}</button>
      </div>`).join("")
    : "";
}

// Kurulum adımı: Windows / Linux sekmeleri
document.querySelectorAll(".os-tab").forEach((tab) => tab.addEventListener("click", () => {
  document.querySelectorAll(".os-tab").forEach((x) => {
    const on = x === tab;
    x.setAttribute("aria-selected", String(on));
    $(x.getAttribute("aria-controls")).hidden = !on;
  });
}));

function showEnrollCode(c) {
  $("enroll-for").textContent = c.name ? t("machines.enroll_for", { name: c.name }) : t("machines.enroll_for_host");
  $("enroll-code").textContent = c.code;
  const until = new Date(c.expires_at);
  $("enroll-valid").textContent = t("machines.enroll_valid", { time: pad(until.getHours()) + ":" + pad(until.getMinutes()) });
  $("linux-command").textContent = linuxCommand(c.code);
  $("windows-download").href = API_URL + "/downloads/superbackup-setup.exe";
  $("enroll-new").hidden = false;
}

$("enroll-form").addEventListener("submit", (e) => {
  e.preventDefault();
  $("enroll-error").hidden = true;
  const name = $("enroll-name").value.trim();
  fetch(API_URL + "/enroll-codes", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name })
  }).then((response) => {
    if (!response.ok) {
      $("enroll-error").textContent = response.status === 409 ? t("machines.error_409") : t("error.http", { status: response.status });
      $("enroll-error").hidden = false;
      return;
    }
    return response.json().then((c) => {
      $("enroll-form").reset();
      showEnrollCode(c);
      loadEnroll();
    });
  }).catch((error) => {
    $("enroll-error").textContent = error.message;
    $("enroll-error").hidden = false;
  });
});

$("enroll-list").addEventListener("click", (e) => {
  const btn = e.target.closest(".cancel-code");
  if (!btn) return;
  fetch(API_URL + "/enroll-codes/" + encodeURIComponent(btn.dataset.code), { method: "DELETE" }).then(() => {
    if ($("enroll-code").textContent === btn.dataset.code) $("enroll-new").hidden = true;
    loadEnroll();
  });
});

// "Kopyala" düğmeleri: data-copy'deki öğenin yazısını panoya kopyalar
document.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-copy]");
  if (!btn) return;
  navigator.clipboard.writeText($(btn.dataset.copy).textContent).then(() => {
    btn.textContent = t("common.copied");
    setTimeout(() => { btn.textContent = t("common.copy"); }, 1500);
  }).catch(() => {});
});

// ---- Şifre onayı ----
// API kritik işlemlerde (iş eklemek; işin makinesini, kaynağını, hedefini ya da işlemini değiştirmek; yedekleri silmek;
// makine eklemek, kaldırmak) son 10 dakikada şifre girilmediyse 403 confirm_required döner. Bütün istekler buradan
// geçer: panel şifreyi sorar, doğrulanınca aynı isteği tekrar gönderir. Vazgeçilirse ilk cevap (403) olduğu gibi döner.
const rawFetch = window.fetch.bind(window);
let confirming = null;   // aynı anda birkaç istek şifre isterse tek pencere açılsın
window.fetch = (url, options) => rawFetch(url, options).then((response) => {
  if (response.status !== 403) return response;
  return response.clone().json().catch(() => ({})).then((data) => {
    if (data.detail !== "confirm_required") return response;
    if (!confirming) confirming = askPassword().finally(() => { confirming = null; });
    return confirming.then((ok) => (ok ? rawFetch(url, options) : response));
  });
});

// Şifreyi sorar ve API'ye doğrulatır: doğruysa true, vazgeçilirse ya da çok fazla yanlış denemede false
function askPassword(note = "") {
  return askConfirm({ title: t("confirm.title"), text: note || t("confirm.text"), ok: t("confirm.button"),
    input: "", password: true, danger: false })
    .then((password) => {
      if (password === null) return false;
      return rawFetch(API_URL + "/account/confirm", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password }) })
        .then((response) => {
          if (response.ok) return true;
          if (response.status === 429) {
            return askConfirm({ title: t("confirm.title"), text: t("common.too_many_attempts"), ok: t("common.close"),
              code: null, danger: false }).then(() => false);
          }
          const left = attemptsLeft(response);
          return askPassword(left ? t("confirm.wrong_left", { n: left }) : t("confirm.wrong"));
        })
        .catch(() => false);
    });
}

// Pencere (tarayıcının confirm() / prompt() kutuları yerine). Promise: Onayla -> true, Vazgeç / Esc / dışına
// tıklama -> false. code verilirse kopyalanabilir bir kod gösterilir ve tek buton (Kapat) olur. input verilirse
// (başlangıç değeri) bir yazı kutusu olur: Onayla -> yazılan, Vazgeç -> null. danger: false ise Onayla mavi.
// check verilirse (yazısı) bir onay kutusu olur: Onayla -> { checked }, Vazgeç -> false.
function askConfirm({ title, text, ok, cancel = null, code = null, input = null, danger = true, check = null, password = false }) {
  const dialog = $("dialog");
  const field = $("dialog-input");
  $("dialog-title").textContent = title;
  $("dialog-text").textContent = text || "";
  $("dialog-text").hidden = !text;
  $("dialog-ok").textContent = ok;
  $("dialog-ok").className = code || input !== null || !danger ? "btn primary" : "btn danger";
  $("dialog-cancel").textContent = cancel || t("common.cancel");
  $("dialog-cancel").hidden = Boolean(code);
  $("dialog-code").hidden = !code;
  $("dialog-code").classList.toggle("long", (code || "").length > 16);   // yedek şifresi: küçük yazı
  $("dialog-code-value").textContent = code || "";
  $("dialog-copy").textContent = t("common.copy");
  field.hidden = input === null;
  field.type = password ? "password" : "text";
  field.autocomplete = password ? "current-password" : "off";
  field.maxLength = password ? 1000 : 100;
  $("dialog-check").hidden = !check;
  $("dialog-check-text").textContent = check || "";
  $("dialog-check-box").checked = false;
  field.value = input === null ? "" : input;
  const opener = document.activeElement;
  dialog.hidden = false;
  // Yanlışlıkla Enter'a basılırsa silinmesin: odak Vazgeç'te (yazı kutusu ve kod penceresinde onlarda)
  if (input !== null) { field.focus(); field.select(); } else (code ? $("dialog-copy") : $("dialog-cancel")).focus();
  return new Promise((resolve) => {
    const close = (confirmed) => {
      const answer = check ? (confirmed && { checked: $("dialog-check-box").checked })
        : input === null ? confirmed : (confirmed ? field.value : null);
      if (password) { field.value = ""; field.type = "text"; }   // şifre sayfada kalmasın
      dialog.hidden = true;
      $("dialog-ok").removeEventListener("click", yes);
      $("dialog-cancel").removeEventListener("click", no);
      dialog.removeEventListener("click", outside);
      document.removeEventListener("keydown", key, true);
      if (opener && opener.focus) opener.focus();
      resolve(answer);
    };
    const yes = () => close(true);
    const no = () => close(false);
    const outside = (e) => { if (e.target === dialog) close(false); };
    const key = (e) => {
      if (e.key === "Escape") { e.stopPropagation(); close(false); }
      else if (e.key === "Enter" && e.target === field) { e.preventDefault(); close(true); }
    };
    $("dialog-ok").addEventListener("click", yes);
    $("dialog-cancel").addEventListener("click", no);
    dialog.addEventListener("click", outside);
    document.addEventListener("keydown", key, true);
  });
}

$("dialog-copy").addEventListener("click", () => {
  navigator.clipboard.writeText($("dialog-code-value").textContent).then(() => {
    $("dialog-copy").textContent = t("common.copied");
    setTimeout(() => { $("dialog-copy").textContent = t("common.copy"); }, 1500);
  }).catch(() => {});
});

$("machine-list").addEventListener("click", (e) => {
  if (e.target.closest(".kebab")) return;   // menü (genel tıklama dinleyicisi açar/kapatır)
  const row = e.target.closest(".mrow");
  if (row && !e.target.closest(".macts")) { openMachineDrawer(row.dataset.machine); return; }
  machineAction(e);
});
$("machine-list").addEventListener("keydown", (e) => {
  const row = e.target.classList && e.target.classList.contains("mrow") ? e.target : null;
  if (row && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); openMachineDrawer(row.dataset.machine); }
});

// Makine işlemleri (satırdaki menü ve makine paneli): adını değiştir, kaldırma kodu, hesaptan çıkar, yine de kaldır
function machineAction(e) {
  const forgetBtn = e.target.closest(".forget");
  const codeBtn = e.target.closest(".removal-code");
  const updateBtn = e.target.closest(".update-service");
  if (updateBtn) {
    // Şimdi güncelle: servis 30 dakikalık dağıtmayı beklemez; süren yedek varsa bitince kurar
    const uid = updateBtn.dataset.id;
    askConfirm({ title: t("machines.update_title", { name: machines[uid] }),
                 text: t("machines.update_text", { version: updateFor(uid) || "" }), ok: t("machines.update_button") })
      .then((yes) => yes && machineRequest("POST", "/machines/" + encodeURIComponent(uid) + "/update"))
      .then((status) => {
        if (status === false || status === 200) return;
        $("machine-error").textContent = status === 409 ? t("machines.update_offline")
          : !status ? t("machines.network_failed") : t("machines.action_failed", { status });
        $("machine-error").hidden = false;
      });
    return;
  }
  const editBtn = forgetBtn || codeBtn ? null : e.target.closest(".edit");
  const trashBtn = e.target.closest(".trash");
  if (!editBtn && !trashBtn && !forgetBtn && !codeBtn) return;
  const id = (editBtn || trashBtn || forgetBtn || codeBtn).dataset.id;
  const name = machines[id];
  $("machine-error").hidden = true;
  const fail = (status) => {
    $("machine-error").textContent = status === 409 ? t("machines.error_409")
      : !status ? t("machines.network_failed") : t("machines.action_failed", { status });
    $("machine-error").hidden = false;
  };

  if (editBtn) {
    askConfirm({ title: t("machines.rename"), text: t("machines.rename_prompt"), ok: t("common.save"), input: name })
      .then((newName) => {
        if (newName === null || !newName.trim() || newName.trim() === name) return;
        machineRequest("PUT", "/machines/" + encodeURIComponent(id) + "/name", { name: newName.trim() })
          .then((status) => { if (status === 200) loadMachines(); else fail(status); });
      });
    return;
  }

  // Kaldırma kodu: servisi makinede elle kaldırmak için (Windows: Uygulamalar; Linux: install.sh --uninstall)
  if (codeBtn) {
    fetch(API_URL + "/machines/" + encodeURIComponent(id) + "/removal-code", { method: "POST" })
      .then((response) => {
        if (!response.ok) throw response.status;   // sunucuya hiç ulaşılamazsa fetch kendisi hata verir (status yok)
        return response.json();
      })
      .then((data) => askConfirm({
        title: t("machines.code_title", { name }),
        text: t("machines.code_text", {
          time: new Date(data.expires_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
          command: "curl -fsSL " + location.origin + "/install.sh | sudo bash -s -- --uninstall " + data.code
        }),
        ok: t("common.close"), code: data.code
      }))
      .catch((status) => fail(typeof status === "number" ? status : 0));
    return;
  }

  // Yine de panelden kaldır (24 saattir kaldırılamayan makine): servis makinede kalmış olabilir
  if (forgetBtn) {
    askConfirm({ title: t("machines.forget_title", { name }), text: t("machines.forget_text"), ok: t("machines.forget_button") })
      .then((yes) => yes && machineRequest("DELETE", "/machines/" + encodeURIComponent(id) + "/forget"))
      .then((status) => { if (status === 200) { loadMachines(); load(); loadOverview(); } else if (status !== false) fail(status); });   // false: vazgeçildi
    return;
  }

  // Çöp kutusu: makine "Kaldırılıyor" olur; servis kendini makineden kaldırınca listeden düşer
  askConfirm({ title: t("machines.remove_title", { name }), text: t("machines.remove_text"), ok: t("machines.remove_button") })
    .then((yes) => yes && machineRequest("DELETE", "/machines/" + encodeURIComponent(id)))
    .then((status) => { if (status === 200) { loadMachines(); load(); } else if (status !== false) fail(status); });   // false: vazgeçildi
}

// Kaldırılmakta olan makine varken liste 5 saniyede bir yenilenir: servis kendini kaldırınca satır düşsün
// (canlı haber varken sunucu kaldırma bitince "machines" der; yoksa 5 saniyede bir)
setInterval(() => {
  if (loggedIn && !document.hidden && !eventsLive() && machineList.some((m) => m.removal_requested_at)) loadMachines().then(load);
}, 5000);
$("log-client").addEventListener("change", loadLogs);
$("log-level").addEventListener("change", loadLogs);
$("log-since").addEventListener("change", loadLogs);
let logSearchTimer = null;   // yazarken her tuşta değil, yazmayı bırakınca ara
$("log-search").addEventListener("input", () => { clearTimeout(logSearchTimer); logSearchTimer = setTimeout(loadLogs, 400); });
// Loglar sayfası açıkken: yeni satır gelince sunucu "logs" der (canlı haber, aşağıda); canlı haber yoksa 5 saniyede bir,
// varken de kaçan haber için SAFETY_MS'de bir
let logsChecked = 0;
setInterval(() => {
  if (!loggedIn || document.hidden || $("logs-view").hidden) return;
  if (eventsLive() && Date.now() - logsChecked < SAFETY_MS) return;
  loadLogs();
}, 5000);

// ---- Geri yükleme ----
// İşler'de bir işin "Geri yükle" düğmesiyle açılır: o işin hedefindeki tarih klasörleri listelenir,
// klasör açılınca dosyaları görünür.
// Hedef türü ne olursa olsun liste ve dosyalar servisten gelir (servis 5 saniyede bir sorar).
let restoreRun = 0;      // başka makine seçilirse eski isteklerin cevapları yok sayılsın

function sizeText(bytes) {
  if (bytes < 1024) return t("size.b", { n: bytes });
  if (bytes < 1048576) return t("size.kb", { n: (bytes / 1024).toFixed(1) });
  if (bytes < 1073741824) return t("size.mb", { n: (bytes / 1048576).toFixed(1) });
  return t("size.gb", { n: (bytes / 1073741824).toFixed(2) });
}

function apiJson(url, options) {
  return fetch(API_URL + url, options).then((response) => {
    if (!response.ok) throw new Error(t("error.http", { status: response.status }));
    return response.json();
  });
}

function postJson(url, body) {
  return apiJson(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
}

// İstek "pending" olduğu sürece sor; bitince sonucu döndür. Canlı haber varken istek bitince sunucu "restore" der
// (en geç 15 saniyede bir yine sorulur), yoksa 2 saniyede bir.
// alive(): istek hâlâ geçerli mi (sayfadan çıkıldıysa ya da seçim temizlendiyse yok sayılır)
function waitRequest(id, alive) {
  return apiJson("/restore/requests/" + id).then((r) => {
    if (!alive()) throw new Error("cancelled");
    if (r.status !== "pending") return r;
    return waitBell("restore", eventsLive() ? 15000 : 2000).then(() => waitRequest(id, alive));
  });
}

// ---- Geri yükle sayfası ----
// Makine -> iş -> tarih (takvim: yedek olan günler işaretli) -> o günün yedekleri -> dosyalar.
// Liste sunucudaki katalogdan gelir (anında; makine kapalıyken de). Sadece indirirken servise gidilir.
// Katalogu olmayan işlerde (eski yedekler) hedefteki klasörler servisten istenir.
const R = { machine: "", job: null, runs: [], day: null, run: null, month: null, want: null };

// Silinen ya da kaynağı/hedefi değişen işlerin eski yedekleri (arşiv). Geri yükle'de işin adıyla, yanında
// "(silinmiş iş)" / "(eski ayar)" yazarak listelenir. Seçenek değeri: iş "j<id>", arşiv "a<id>".
let archives = [];
const archiveItem = (a) => ({ ...a, id: "a" + a.id, archive: a.id });
const restoreBase = (job) => job.archive ? "/archives/" + job.archive : "/jobs/" + job.id;

// Seçilen dosyalar: makine, iş ya da tarih değişince kaybolmaz; Geri yükle sayfasından çıkınca temizlenir.
// Anahtar "işId|yol" -> { job, path, name, folder, state, err }
const picks = new Map();
let pickRun = 0;   // seçim temizlenince bekleyen indirmeler yok sayılsın
const pickKey = (jobId, path) => jobId + "|" + path;

function clearPicks() {
  picks.clear();
  pickRun++;
  resetDownload();
  $("restore-jobs").querySelectorAll(".rfile input").forEach((box) => {
    box.checked = false;
    const state = box.closest(".rfile").querySelector(".rstate");
    state.textContent = "";
    state.classList.remove("err");
  });
  updateRestoreCount();
}

// Listedeki bir dosyanın kutusu ve durum yazısı (seçili makine/iş/tarihin listesindeyse)
function visibleBox(key) {
  return [...$("restore-jobs").querySelectorAll(".rfile input")].find((box) => R.job && pickKey(R.job.id, box.dataset.path) === key);
}

function rowAttrs(path, name, folder) {
  const p = R.job && picks.get(pickKey(R.job.id, path));
  return {
    box: `<input type="checkbox" data-path="${esc(path)}" data-file="${esc(name)}" data-folder="${esc(folder || "")}"${p ? " checked" : ""}>`,
    state: `<span class="rstate${p && p.err ? " err" : ""}">${esc(p ? p.state : "")}</span>`,
  };
}

// İşler'deki ya da makine panelindeki "Geri yükle": o makine ve iş seçili açılır
function showRestore(job) {
  R.want = job ? { machine: job.machine_id, job: job.id } : null;
  showTab("restore");
}

function initRestore() {
  apiJson("/archives").catch(() => archives).then((list) => { archives = list; buildRestore(); });
}

function buildRestore() {
  if ($("restore-view").hidden) return;
  const ids = [...new Set(jobs.map((j) => j.machine_id).concat(archives.map((a) => a.machine_id)))].filter((id) => id in machines)
    .sort((a, b) => machineName(a).localeCompare(machineName(b)));
  // İş yoksa (ya da makineler silindiyse): filtreler ve eski seçim gizlenir, sadece boş durum yazısı
  const empty = !ids.length;
  $("r-filters").hidden = $("r-grid").hidden = empty;
  $("r-empty").hidden = !empty;
  $("r-error").hidden = true;
  if (empty) {
    restoreRun++;   // bekleyen istekler yok sayılsın
    Object.assign(R, { machine: "", job: null, runs: [], day: null, run: null });
    closeCalendar();
    $("restore-jobs").innerHTML = "";
    clearPicks();
    showArchiveBar();   // eski yedek kutusu (ör. az önce silinen) açık kalmasın
    $("r-empty").textContent = t("restore.no_jobs");
    return;
  }
  const want = R.want; R.want = null;
  const machine = want && ids.includes(want.machine) ? want.machine : ids.includes(R.machine) ? R.machine : ids[0];
  $("r-machine").innerHTML = machineOptions(ids);
  $("r-machine").value = machine;
  fillRestoreJobs(want ? want.job : null);
}

function fillRestoreJobs(wantJob) {
  R.machine = $("r-machine").value;
  // Önce makinenin işleri, sonra eski yedekleri (silinmiş iş / eski ayar)
  const list = jobs.filter((j) => j.machine_id === R.machine)
    .concat(archives.filter((a) => a.machine_id === R.machine).map(archiveItem));
  const label = (j) => j.source + " → " + typeLabel(j.target_type) + " · " + j.target
    + (j.archive ? " " + t("restore.archive_" + j.reason) : "");
  $("r-job").innerHTML = list.map((j) => `<option value="${esc(String(j.id))}">${esc(label(j))}</option>`).join("");
  const keep = list.find((j) => j.id === wantJob) || list.find((j) => R.job && j.id === R.job.id) || list[0];
  $("r-job").value = keep ? String(keep.id) : "";
  syncDropdowns();
  loadRestoreJob();
}
$("r-machine").addEventListener("change", () => { $("r-done").hidden = true; fillRestoreJobs(null); });
$("r-job").addEventListener("change", () => { $("r-done").hidden = true; loadRestoreJob(); });

// Tarih klasörünün adı -> tarih ve saat: "2026-12-07_02-00-00" -> "07.12.2026 02:00"
function folderTime(folder) {
  const m = folder.match(/^(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})-(\d{2})$/);
  return m ? dateTimeText(new Date(m[1] + "T" + m[2] + ":" + m[3] + ":" + m[4])) : folder;
}

const runDay = (r) => r.folder.slice(0, 10);              // "2026-12-07_02-00-00" -> "2026-12-07"
const runTime = (r) => r.folder.slice(11, 16).replace("-", ":");   // -> "02:00"

function loadRestoreJob() {
  const run = ++restoreRun;
  const value = $("r-job").value;
  const archive = value.startsWith("a") && archives.find((a) => "a" + a.id === value);
  R.job = archive ? archiveItem(archive) : jobs.find((j) => String(j.id) === value) || null;
  showArchiveBar();
  R.runs = []; R.day = null; R.run = null;
  $("r-search").value = "";
  closeCalendar();
  $("restore-jobs").innerHTML = `<p class="hint msg">${esc(t("restore.loading"))}</p>`;
  updateRestoreCount();
  $("r-runs").innerHTML = "";
  if (!R.job) return;
  apiJson(restoreBase(R.job) + "/catalog")
    .catch(() => [])
    .then((runs) => {
      if (run !== restoreRun) return;
      R.runs = runs;
      $("r-grid").classList.toggle("nocat", !runs.length);
      $("r-date").disabled = !runs.length;
      if (!runs.length) {   // bu işin henüz yedeği yok (ilk yedek alınınca burada görünür)
        $("r-date-text").textContent = "—";
        $("restore-jobs").innerHTML = `<p class="hint msg">${esc(t("restore.no_backups"))}</p>`;
        updateRestoreCount();
        return;
      }
      selectDay(runDay(runs[0]));   // en yeni yedeğin günü
    });
}

// Gün seçilince: o günün yedekleri, en yenisi seçili
function selectDay(day) {
  R.day = day;
  R.month = day.slice(0, 7);
  $("r-date-text").textContent = dateText(day + "T00:00:00");
  const dayRuns = R.runs.filter((r) => runDay(r) === day);
  R.run = dayRuns.length ? dayRuns[0].id : null;
  renderRestoreRuns();
  loadRestoreFiles();
}

function renderRestoreRuns() {
  const dayRuns = R.runs.filter((r) => runDay(r) === R.day);
  $("r-runs").innerHTML = dayRuns.length ? dayRuns.map((r) => `
    <button type="button" class="rrun" data-run="${r.id}" aria-pressed="${r.id === R.run}">
      <span class="rrun-time">${esc(runTime(r))}</span>
      ${r.incomplete   // yarım kalan yedek: kopyalanabilenler burada, kalanlar önceki yedeklerden
        ? `<span class="small rrun-incomplete">${esc(t("restore.incomplete", { done: r.incomplete.done, total: r.incomplete.total }))}</span>`
        : `<span class="muted small">${esc(t("restore.files", { n: r.files }))}</span>`}
    </button>`).join("") + encryptedRunNote(dayRuns)
    : `<p class="hint msg">${esc(t("restore.no_runs_day"))}</p>`;
}
// Seçili yedek şifreliyse: not + "Şifreyi göster" (7-Zip ile elle açmak için; panelden indirmek için gerekmez)
function encryptedRunNote(dayRuns) {
  const run = dayRuns.find((r) => r.id === R.run);
  if (!run || !run.encrypted) return "";
  return `<p class="hint rrun-key">${esc(t("restore.encrypted_note"))}
    <button class="link-btn" type="button" id="r-show-key">${esc(t("restore.show_password"))}</button></p>`;
}
function showRunPassword() {
  const run = R.runs.find((r) => r.id === R.run);
  if (!run) return;
  const body = R.job.archive ? { archive_id: R.job.archive, folder: run.folder } : { job_id: R.job.id, folder: run.folder };
  fetch(API_URL + "/restore/password", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
    .then((response) => response.json().then((data) => {
      if (!response.ok) return;   // şifre onayından vazgeçildi ya da bulunamadı
      askConfirm({ title: t("restore.password_title", { folder: run.folder }), text: t("restore.password_text"),
        ok: t("common.close"), code: data.passwords.join("\n") });
    })).catch(() => {});
}
$("r-runs").addEventListener("click", (e) => {
  if (e.target.closest("#r-show-key")) { showRunPassword(); return; }
  const button = e.target.closest(".rrun");
  if (!button || (Number(button.dataset.run) === R.run && restoreView() !== "all")) return;
  leaveAllBackups();
  R.run = Number(button.dataset.run);
  renderRestoreRuns();
  loadRestoreFiles();
});

const restoreView = () => document.querySelector('input[name="r-view"]:checked').value;

// Seçili yedeğin dosyaları: "o anki hali" (kaynağın o andaki hali) ya da "sadece bu yedekte kopyalananlar".
// "All backups" seçiliyse tarih yerine işin bütün yedeklerinde arama yapılır (searchAllBackups)
function loadRestoreFiles() {
  const all = restoreView() === "all";
  $("r-grid").classList.toggle("all", all);
  if (all) { searchAllBackups(); return; }
  const run = ++restoreRun;
  if (!R.run) { $("restore-jobs").innerHTML = ""; updateRestoreCount(); return; }
  const only = restoreView() === "run";
  $("restore-jobs").innerHTML = `<p class="hint msg">${esc(t("restore.loading"))}</p>`;
  apiJson(restoreBase(R.job) + "/catalog/" + R.run + (only ? "?only=run" : ""))
    .then((files) => {
      if (run !== restoreRun) return;
      if (!files.length) { $("restore-jobs").innerHTML = `<p class="hint msg">${esc(t("restore.state_empty"))}</p>`; updateRestoreCount(); return; }
      $("restore-jobs").innerHTML = `<p class="hint msg">${esc(only ? t("restore.run_hint", { n: files.length }) : t("restore.state_hint", { n: files.length }))}</p>
        <div class="rf-files flat">${files.map((f) => { const a = rowAttrs(f.copy, f.path, f.folder); return `
          <label class="rfile" data-name="${esc(f.path.toLocaleLowerCase())}">
            ${a.box}
            <span class="name">${esc(f.path)}</span>
            <span class="meta">${esc(sizeText(f.size))} · ${esc(timeText(f.modified))}${only ? "" : " · " + esc(t("restore.from", { date: folderTime(f.folder) }))}</span>
            ${a.state}
          </label>`; }).join("")}
        </div>`;
      filterRestoreFiles();
      updateRestoreCount();
    })
    .catch((error) => {
      if (run !== restoreRun) return;
      $("restore-jobs").innerHTML = `<p class="hint msg">${esc(t("restore.list_failed", { error: error.message }))}</p>`;
    });
}
document.querySelectorAll('input[name="r-view"]').forEach((input) => input.addEventListener("change", loadRestoreFiles));

// "All backups": dosyanın adı yazılır, işin bütün yedeklerinde aranır (tarihi bilmeden bulmak için). Her dosya
// bir kez, altında hedefteki sürümleri (en yenisi üstte); istenen sürüm işaretlenip indirilir. Sunucu en fazla
// 500 dosya döner; fazlası varsa aramanın daraltılması istenir.
function searchAllBackups() {
  const run = ++restoreRun;
  const q = $("r-search").value.trim();
  if (!R.job || !R.runs.length) { $("restore-jobs").innerHTML = ""; updateRestoreCount(); return; }
  if (!q) {
    $("restore-jobs").innerHTML = `<p class="hint msg">${esc(t("restore.all_hint"))}</p>`;
    updateRestoreCount();
    return;
  }
  $("restore-jobs").innerHTML = `<p class="hint msg">${esc(t("restore.loading"))}</p>`;
  apiJson(restoreBase(R.job) + "/search?q=" + encodeURIComponent(q))
    .then((r) => {
      if (run !== restoreRun) return;
      if (!r.files.length) { $("restore-jobs").innerHTML = `<p class="hint msg">${esc(t("restore.all_none"))}</p>`; updateRestoreCount(); return; }
      const note = r.more ? t("restore.all_more", { n: r.files.length }) : countText("restore.all_found", r.files.length);
      $("restore-jobs").innerHTML = `<p class="hint msg${r.more ? " warn-note" : ""}">${esc(note)}</p>
        <div class="rf-files flat">${r.files.map((f) => `
          <div class="rver">
            <div class="rver-head"><span class="name">${esc(f.path)}</span><span class="muted small">${esc(countText("restore.versions", f.versions.length))}</span></div>
            ${f.versions.map((v) => { const a = rowAttrs(v.copy, f.path, v.folder); return `
            <label class="rfile">
              ${a.box}
              <span class="name">${esc(folderTime(v.folder))}</span>
              <span class="meta">${esc(sizeText(v.size))} · ${esc(timeText(v.modified))}</span>
              ${a.state}
            </label>`; }).join("")}
          </div>`).join("")}
        </div>`;
      updateRestoreCount();
    })
    .catch((error) => {
      if (run !== restoreRun) return;
      $("restore-jobs").innerHTML = `<p class="hint msg">${esc(t("restore.list_failed", { error: error.message }))}</p>`;
    });
}

// Arama: listedeki satırlar gizlenir (işaretler kaybolmaz). "All backups"ta yazmayı bitirince sunucuda aranır.
let searchTimer = null;
function filterRestoreFiles() {
  if (restoreView() === "all") return;
  const q = $("r-search").value.trim().toLocaleLowerCase();
  $("restore-jobs").querySelectorAll(".rfile").forEach((row) => {
    row.hidden = Boolean(q) && !(row.dataset.name || row.querySelector(".name").textContent.toLocaleLowerCase()).includes(q);
  });
}
$("r-search").addEventListener("input", () => {
  if (restoreView() !== "all") { filterRestoreFiles(); return; }
  clearTimeout(searchTimer);
  searchTimer = setTimeout(searchAllBackups, 300);
});

// "All backups"tayken bir gün ya da yedek seçilirse o yedeğin haline dönülür
function leaveAllBackups() {
  if (restoreView() === "all") document.querySelector('input[name="r-view"][value="state"]').checked = true;
}

// ---- Takvim: yedek olan günler tıklanabilir (altında nokta), diğerleri soluk ----
function renderCalendar() {
  const days = new Set(R.runs.map(runDay));
  const [y, m] = R.month.split("-").map(Number);
  const first = new Date(y, m - 1, 1);
  const lead = (first.getDay() + 6) % 7;   // pazartesi başlar
  const count = new Date(y, m, 0).getDate();
  const today = dayKey(apiNow());
  let cells = "";
  for (let i = 0; i < lead; i++) cells += "<span></span>";
  for (let d = 1; d <= count; d++) {
    const key = `${y}-${pad(m)}-${pad(d)}`;
    const has = days.has(key);
    cells += `<button type="button" class="cd${has ? " has" : ""}${key === R.day ? " sel" : ""}${key === today ? " today" : ""}"
      data-day="${key}"${has ? "" : " disabled"} aria-pressed="${key === R.day}">${d}</button>`;
  }
  const keys = [...days].sort();
  const minMonth = keys.length ? keys[0].slice(0, 7) : R.month, maxMonth = keys.length ? keys[keys.length - 1].slice(0, 7) : R.month;
  $("r-cal").innerHTML = `
    <div class="cal-head">
      <button type="button" class="cal-nav" data-nav="-1" aria-label="${esc(t("restore.prev_month"))}"${R.month <= minMonth ? " disabled" : ""}>‹</button>
      <b>${esc(monthName(m - 1))} ${y}</b>
      <button type="button" class="cal-nav" data-nav="1" aria-label="${esc(t("restore.next_month"))}"${R.month >= maxMonth ? " disabled" : ""}>›</button>
    </div>
    <div class="cal-grid">${[0, 1, 2, 3, 4, 5, 6].map((i) => `<span class="cw">${esc(dayLabel(i))}</span>`).join("")}${cells}</div>`;
}
function closeCalendar() {
  $("r-cal").hidden = true;
  $("r-date").setAttribute("aria-expanded", "false");
}
$("r-date").addEventListener("click", () => {
  if (!$("r-cal").hidden) { closeCalendar(); return; }
  R.month = R.day ? R.day.slice(0, 7) : R.month;
  renderCalendar();
  $("r-cal").hidden = false;
  $("r-date").setAttribute("aria-expanded", "true");
  const sel = $("r-cal").querySelector(".cd.sel") || $("r-cal").querySelector(".cd.has");
  if (sel) sel.focus();
});
$("r-cal").addEventListener("click", (e) => {
  const nav = e.target.closest(".cal-nav");
  if (nav) {
    const [y, m] = R.month.split("-").map(Number);
    const d = new Date(y, m - 1 + Number(nav.dataset.nav), 1);
    R.month = d.getFullYear() + "-" + pad(d.getMonth() + 1);
    renderCalendar();
    return;
  }
  const day = e.target.closest(".cd.has");
  if (!day) return;
  closeCalendar();
  $("r-date").focus();
  if (day.dataset.day !== R.day || restoreView() === "all") { leaveAllBackups(); selectDay(day.dataset.day); }
});
document.addEventListener("click", (e) => { if (!$("r-cal").hidden && !e.target.closest(".cal-wrap")) closeCalendar(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("r-cal").hidden) { closeCalendar(); $("r-date").focus(); } });

// Eski yedek seçiliyken: ne olduğu ve "Bu yedekleri sil" (servis hedeften siler; makine kapalıysa açılınca)
function showArchiveBar() {
  const a = R.job && R.job.archive ? R.job : null;
  $("r-archive").hidden = !a;
  if (!a) return;
  const where = typeLabel(a.target_type) + " · " + a.target;
  let text;
  if (a.deleting) {
    // Silmeyi makinedeki servis yapar: makine kapalıysa açılınca
    text = t("restore.archive_deleting") + (machineState(a.machine_id).online ? "" : " " + t("restore.archive_deleting_offline"));
    watchArchiveDelete(a);
  } else if (a.delete_error) {
    text = t("restore.archive_delete_failed", { error: errorText(a.delete_error) });
  } else {
    text = t(a.reason === "deleted" ? "restore.archive_note_deleted" : "restore.archive_note_changed",
      { date: dateText(a.archived_at), target: where });
  }
  $("r-archive-text").textContent = text;
  $("r-archive").classList.toggle("busy", Boolean(a.deleting));
  $("r-archive-delete").hidden = Boolean(a.deleting);
  $("r-archive-delete").textContent = t(a.delete_error ? "restore.archive_retry" : "restore.archive_delete");
}

// Silme isteği bitene kadar 2 saniyede bir sorulur; bitince sonuç gösterilir (silindi -> listeden kalkar)
let archiveWatch = null;
function watchArchiveDelete(a) {
  if (!a.delete_request_id || archiveWatch === a.delete_request_id) return;
  archiveWatch = a.delete_request_id;
  const run = pickRun;   // Geri yükle sayfasından çıkılınca bırakılır
  waitRequest(a.delete_request_id, () => run === pickRun && archiveWatch === a.delete_request_id)
    .then((r) => {
      archiveWatch = null;
      if (r.status !== "error") {
        $("r-done").textContent = t("restore.archive_deleted_ok", { target: typeLabel(a.target_type) + " · " + a.target });
        $("r-done").hidden = false;
        clearTimeout(watchArchiveDelete.timer);   // birkaç saniye sonra kendiliğinden kaybolur
        watchArchiveDelete.timer = setTimeout(() => { $("r-done").hidden = true; }, 6000);
      }
      initRestore();
    })
    .catch(() => { archiveWatch = null; });
}

$("r-archive-delete").addEventListener("click", () => {
  const a = R.job;
  askConfirm({ title: t("restore.archive_delete_title"), text: t("restore.archive_delete_text", { target: typeLabel(a.target_type) + " · " + a.target }),
    ok: t("restore.archive_delete") })
    .then((yes) => yes && postJson("/archives/" + a.archive + "/delete", {}))
    .then((r) => {
      if (!r) return;
      // Hemen "siliniyor" göster, sonucu bekle
      Object.assign(a, { deleting: true, delete_error: null, delete_request_id: r.id });
      const stored = archives.find((x) => x.id === a.archive);
      if (stored) Object.assign(stored, { deleting: true, delete_error: null, delete_request_id: r.id });
      showArchiveBar();
    })
    .catch((error) => showApiError(t("jobs.save_failed", { error: error.message })));
});

function updateRestoreCount() {
  const n = picks.size;
  const list = [...picks.values()];
  const jobCount = new Set(list.map((p) => p.job.id)).size;
  $("restore-count").textContent = countText("restore.selected", n) + (jobCount > 1 ? " · " + t("restore.jobs_n", { n: jobCount }) : "");
  $("restore-count").disabled = !n;
  $("restore-clear").hidden = !n;
  $("restore-download").disabled = !n || downloading;
  if (!n) showPicked(false);
  else if (!$("restore-picked").hidden) renderPicked();
  // Yerel disk / ağ klasörü yedekleri makineden gelir: makine kapalıysa istek bekler (bulut yedekleri sunucudan iner)
  const viaMachine = (job) => !targetInfo(job.target_type).cloud_account;
  const ids = n ? list.filter((p) => viaMachine(p.job)).map((p) => p.job.machine_id)
    : R.job && viaMachine(R.job) ? [R.machine] : [];
  $("restore-offline").hidden = ids.every((id) => machineState(id).online) || !$("restore-status").hidden;
  $("restore-foot").hidden = !n && !$("restore-jobs").querySelector(".rfile");
}

// Seçilenler listesi: sayıya tıklayınca açılır; dosya tek tek çıkarılabilir
function renderPicked() {
  $("restore-picked").innerHTML = [...picks.entries()].map(([key, p]) => `
    <div class="rpick" data-key="${esc(key)}">
      <span class="name">${esc(p.name)}</span>
      <span class="meta">${esc(machineName(p.job.machine_id) + " · " + p.job.source + " → " + typeLabel(p.job.target_type) + (p.folder ? " · " + folderTime(p.folder) : ""))}</span>
      <span class="rstate${p.err ? " err" : ""}">${esc(p.state)}</span>
      <button type="button" class="rpick-x" aria-label="${esc(t("restore.remove"))}" title="${esc(t("restore.remove"))}">×</button>
    </div>`).join("");
}
function showPicked(open) {
  $("restore-picked").hidden = !open;
  $("restore-count").setAttribute("aria-expanded", String(open));
  if (open) renderPicked();
}
// Seçimden çıkar: kutunun işareti ve satırdaki durum yazısı ("İndirme başladı" ...) kalkar
function unpick(key) {
  picks.delete(key);
  const box = visibleBox(key);
  if (box) {
    box.checked = false;
    const state = box.closest(".rfile").querySelector(".rstate");
    if (state) { state.textContent = ""; state.classList.remove("err"); }
  }
}
// Seçim elle değişince eski indirmenin durum kutusu kalkar (indirme sürerken değil)
function selectionChanged() {
  if (!downloading && (dl.cloud || dl.machine)) { clearTimeout(dlHideTimer); resetDownload(); }
  updateRestoreCount();
}
$("restore-count").addEventListener("click", () => showPicked($("restore-picked").hidden));
$("restore-clear").addEventListener("click", clearPicks);
$("restore-picked").addEventListener("click", (e) => {
  const x = e.target.closest(".rpick-x");
  if (!x) return;
  unpick(x.closest(".rpick").dataset.key);
  if (picks.size) renderPicked();
  selectionChanged();
});

// İndirme durumu hem listedeki satırda hem seçilenler listesinde gösterilir
function setPickState(key, text, err) {
  const p = picks.get(key);
  if (!p) return;
  p.state = text; p.err = err;
  const box = visibleBox(key);
  const rows = [box && box.closest(".rfile"), [...$("restore-picked").querySelectorAll(".rpick")].find((row) => row.dataset.key === key)];
  rows.forEach((row) => {
    if (!row) return;
    const state = row.querySelector(".rstate");
    state.textContent = text;
    state.classList.toggle("err", err);
  });
}

$("restore-jobs").addEventListener("click", (e) => {
  const toggle = e.target.closest(".rf-toggle");
  if (!toggle) return;
  const open = toggle.getAttribute("aria-expanded") !== "true";
  toggle.setAttribute("aria-expanded", String(open));
  toggle.nextElementSibling.hidden = !open;   // klasörün dosyalarını aç / kapat
});
$("restore-jobs").addEventListener("change", (e) => {
  const box = e.target.closest(".rfile input");
  if (!box || !R.job) return;
  const key = pickKey(R.job.id, box.dataset.path);
  if (box.checked) picks.set(key, { job: R.job, path: box.dataset.path, name: box.dataset.file, folder: box.dataset.folder, state: "", err: false });
  else unpick(key);
  selectionChanged();
});
// ---- İndirme ----
// Bulut hedefli (Drive, pCloud ...) dosyalar makineye sorulmadan sunucudan iner. Yerel disk / ağ klasörü hedeflerine
// sadece makine ulaşır: servis dosyaları tek tek sunucuya gönderir, hepsi gelince tek seferde iner. İki yolda da tek
// dosya kendi adıyla, birden fazlası tek zip (restore-<tarih>.zip). Basınca buton "Hazırlanıyor…" olur, alttaki
// durum satırı ne olduğunu yazar (makineden kaç dosya geldi, makine kapalı, indirme başladı, hata).
const dl = { cloud: null, machine: null };   // { phase: "working" | "started" | "error", ... }
let downloading = false;
let dlHideTimer = null;
const DL_HIDE_MS = 6000;   // indirme sorunsuz başladıysa durum yazısı bu kadar görünür

function renderDownloadStatus() {
  const lines = [];
  let working = false, failed = false, partial = false;
  const c = dl.cloud, m = dl.machine;
  if (c) {
    if (c.phase === "working") { working = true; lines.push(t("restore.status_starting")); }
    else if (c.phase === "started") lines.push(t("restore.status_started"));
    else { failed = true; lines.push(t("restore.status_failed", { error: c.error })); }
  }
  if (m) {
    if (m.phase === "working") {
      working = true;
      lines.push(t("restore.status_machine", { done: m.done, n: m.n })
        + (m.machines.some((id) => !machineState(id).online) ? " " + t("restore.status_machine_offline") : ""));
    } else if (m.phase === "started") {
      lines.push(t("restore.status_started") + (m.failed ? " " + countText("restore.status_some_failed", m.failed) : ""));
      partial = m.failed > 0;   // indirme başladı ama bazı dosyalar yok: uyarı rengi
    } else { failed = true; lines.push(m.error ? t("restore.status_failed", { error: m.error }) : t("restore.status_all_failed")); }
  }
  const status = $("restore-status");
  status.hidden = !lines.length;
  status.className = "rstatus" + (working ? " working" : failed ? " err" : partial ? " warn" : " ok");
  if (lines.length) $("restore-offline").hidden = true;   // durum satırı zaten yazıyor
  status.innerHTML = lines.map((line) => `<span>${esc(line)}</span>`).join("");
  downloading = working;
  const button = $("restore-download");
  button.classList.toggle("busy", working);
  button.textContent = t(working ? "restore.btn_preparing" : "restore.download");
  button.disabled = working || !picks.size;
}

function resetDownload() {
  dl.cloud = dl.machine = null;
  renderDownloadStatus();
}

// İndirme bitince: inen dosyalar seçimden çıkar (alınamayanlar sebebiyle seçili kalır). Hepsi sorunsuzsa
// durum yazısı birkaç saniye sonra kaybolur; sorun varsa kalır.
function finishDownload(run) {
  if (run !== pickRun) return;
  [...picks].forEach(([key, p]) => { if (!p.err) unpick(key); });
  updateRestoreCount();
  if (!$("restore-picked").hidden) renderPicked();
  const clean = !picks.size && [dl.cloud, dl.machine].every((x) => !x || x.phase === "started");
  clearTimeout(dlHideTimer);
  if (clean) dlHideTimer = setTimeout(() => { if (!downloading) resetDownload(); }, DL_HIDE_MS);
}

// Tarayıcının normal indirmesi: dosya (ya da zip) İndirilenler klasörüne iner, ilerlemesi tarayıcıda görünür
function browserDownload(url) {
  const a = document.createElement("a");
  a.href = API_URL + url + "?lang=" + encodeURIComponent(LANGUAGE || "");
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

// POST ve hata kodunu yazıya çevir (API'nin detail kodu dil dosyasında varsa)
function postDownload(url, body, kind) {
  return fetch(API_URL + url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
    .then((response) => response.json().catch(() => ({})).then((data) => {
      if (response.ok) return data;
      const code = typeof data.detail === "string" ? data.detail : "";
      const key = { cloud_account_missing: "target.cloud_account_missing", cloud_token_invalid: "target.cloud_token_invalid",
        cloud_unreachable: "restore.cloud_unreachable", cloud_file_missing: "restore.cloud_file_missing",
        restore_file_gone: "restore.file_gone" }[code];
      throw new Error(key ? t(key, { kind }) : t("error.http", { status: response.status }));
    }));
}

function downloadDirect(list, run) {
  dl.cloud = { phase: "working" };
  renderDownloadStatus();
  list.forEach(([key]) => setPickState(key, t("restore.preparing"), false));
  const items = list.map(([, p]) => Object.assign(p.job.archive ? { archive_id: p.job.archive } : { job_id: p.job.id },
    { copy: p.path, path: p.name }));
  return postDownload("/restore/direct", { items }, typeLabel(list[0][1].job.target_type))
    .then((r) => {
      if (run !== pickRun) return;
      browserDownload("/restore/direct/" + encodeURIComponent(r.id));
      list.forEach(([key]) => setPickState(key, t("restore.download_started"), false));
      dl.cloud = { phase: "started" };
      renderDownloadStatus();
    })
    .catch((error) => {
      if (run !== pickRun) return;
      list.forEach(([key]) => setPickState(key, t("restore.failed", { error: error.message }), true));
      dl.cloud = { phase: "error", error: error.message };
      renderDownloadStatus();
    });
}

function downloadViaMachine(list, run) {
  const m = dl.machine = { phase: "working", n: list.length, done: 0, failed: 0,
    machines: [...new Set(list.map(([, p]) => p.job.machine_id))] };
  renderDownloadStatus();
  const results = [];
  const alive = () => run === pickRun;
  return Promise.all(list.map(([key, p]) => {
    setPickState(key, t("restore.preparing"), false);
    return postJson("/restore/file", p.job.archive ? { archive_id: p.job.archive, path: p.path } : { job_id: p.job.id, path: p.path })
      .then((r) => waitRequest(r.id, alive).then((done) => {
        const ok = done.status !== "error";
        results.push({ id: r.id, path: p.name, key, ok });
        setPickState(key, ok ? t("restore.ready_row") : t("restore.failed", { error: errorText(done.error) }), !ok);
        m.done++;
        if (!ok) m.failed++;
        renderDownloadStatus();
      }))
      .catch((error) => {
        if (!alive() || error.message === "cancelled") return;
        setPickState(key, t("restore.failed", { error: error.message }), true);
        m.done++; m.failed++;
        renderDownloadStatus();
      });
  }))
    .then(() => {
      if (!alive()) return null;
      const ready = results.filter((r) => r.ok);
      if (!ready.length) { m.phase = "error"; renderDownloadStatus(); return null; }
      return postDownload("/restore/bundle", { items: results.map((r) => ({ id: r.id, path: r.path })) }, "")
        .then((r) => {
          if (!alive()) return;
          browserDownload("/restore/bundle/" + encodeURIComponent(r.id));
          ready.forEach((x) => setPickState(x.key, t("restore.download_started"), false));
          m.phase = "started";
          renderDownloadStatus();
        });
    })
    .catch((error) => {
      if (!alive()) return;
      m.phase = "error"; m.error = error.message;
      renderDownloadStatus();
    });
}

$("restore-download").addEventListener("click", () => {
  if (downloading || !picks.size) return;
  pressed = null;   // butonun "Hazırlanıyor…" hâlini indirme yönetir (genel istek beklemesi ilk istekte açmasın)
  const run = pickRun;
  const direct = [], viaMachine = [];
  picks.forEach((p, key) => (targetInfo(p.job.target_type).cloud_account ? direct : viaMachine).push([key, p]));
  dl.cloud = dl.machine = null;
  clearTimeout(dlHideTimer);
  Promise.all([direct.length && downloadDirect(direct, run), viaMachine.length && downloadViaMachine(viaMachine, run)])
    .then(() => finishDownload(run));
});

function showApiError(message) {
  $("api-error").textContent = message;
  $("api-error").hidden = false;
}

// Gün seçimi butonları (dil dosyası yüklendikten sonra kurulur: start)
function renderDays() {
  $("days").innerHTML = DAYS.map((d, i) =>
    `<label><input type="checkbox" id="day-${d}" value="${d}"><span>${esc(dayLabel(i))}</span></label>`
  ).join("");
}

function esc(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function scheduleText(s) {
  if (s.type === "daily") return t("schedule.daily_text", { time: s.time });
  if (s.type === "weekly") return t("schedule.weekly_text", { days: s.days.map((d) => dayLabel(DAYS.indexOf(d))).join(", "), time: s.time });
  return t("schedule.interval_text", { minutes: s.minutes });
}

// Tür kullanılabilir mi: bulut hesabı isteyen türde (cloud_account) şirketin sunucuda o türden hesabı olmalı
function targetUsable(type) {
  const info = targetInfo(type);
  return !info.cloud_account || info.available;
}

// Hedef türü listesi: targets.json'daki kullanılabilir türler, dosyadaki sırayla (ilki seçili gelir)
function fillTargetTypes(selected) {
  const keys = Object.keys(targetTypes).filter(targetUsable);
  // Düzenlenen işin türü listede yoksa (targets.json'da yok ya da şirketin hesabı silinmiş) yine de görünsün;
  // kaydederken uyarı verilir
  if (selected && !keys.includes(selected)) keys.push(selected);
  $("target-type").innerHTML = keys.map((k) => `<option value="${esc(k)}">${esc(typeLabel(k))}</option>`).join("");
  if (selected) $("target-type").value = selected;
}

// Hedef alanının yazısı ve örnek yolu: seçili türün targets.json'daki bilgisinden
function updateTargetField() {
  const type = $("target-type").value;
  $("target-label").textContent = targetText(type, "target_label") || t("form.target");
  $("target").placeholder = targetText(type, "placeholder").replace("{machine}", machines[$("machine").value] || t("form.machine_name_example"));
}

// Gelişmiş ayarlarda görünen denetimler (sıkıştırma listesi, şifreleme ve tarih klasörleri aç/kapa) gizli radyoların
// yüzü: değer radyolarda kalır (kaydetme, kurallar, devre dışı bırakma onları kullanır). Görünen değişince radyo seçilir
// ve "change" olayı radyodan çıkar; radyolar koddan değişince (fillForm, kurallar) syncAdvanced görüneni günceller.
function syncAdvanced() {
  const select = $("compression-select");
  [...select.options].forEach((o) => { o.disabled = form.querySelector(`input[name="compression"][value="${o.value}"]`).disabled; });
  select.value = getSeg("compression");
  ["encrypt", "dated"].forEach((name) => {
    const sw = $(name + "-switch");
    sw.checked = getSeg(name) === "on";
    // Diğer duruma geçilemiyorsa (eski servis) aç/kapa da kilitli
    sw.disabled = form.querySelector(`input[name="${name}"][value="${sw.checked ? "off" : "on"}"]`).disabled;
  });
  syncDropdowns();
}
function pickRadio(name, value) {
  setSeg(name, value);
  form.querySelector(`input[name="${name}"][value="${value}"]`).dispatchEvent(new Event("change", { bubbles: true }));
}
$("compression-select").addEventListener("change", (e) => { e.stopPropagation(); pickRadio("compression", e.target.value); });
["encrypt", "dated"].forEach((name) => $(name + "-switch").addEventListener("change", (e) => {
  e.stopPropagation();
  pickRadio(name, e.target.checked ? "on" : "off");
}));

// Mod düğmeleri: seçili değeri oku / bir değeri seç
function getSeg(name) {
  return form.querySelector(`input[name="${name}"]:checked`).value;
}
function setSeg(name, value) {
  form.querySelector(`input[name="${name}"][value="${value}"]`).checked = true;
}


function updateScheduleFields() {
  const type = $("type").value;
  $("time-field").hidden = type === "interval";
  $("minutes-field").hidden = type !== "interval";
  $("days-field").hidden = type !== "weekly";
  $("schedule-hint").textContent = t("schedule." + type + "_hint");
}

// Yolları karşılaştırmak için: Windows'ta büyük/küçük harf ve sondaki \ fark etmez
function normPath(p) {
  return p.trim().replace(/\//g, "\\").replace(/\\+$/, "").toLowerCase();
}

// Aynı iş kontrolü için iki yol aynı mı: sondaki \ ya da / fark etmez; Windows yolunda (C:\...) büyük/küçük harf de
// fark etmez (Linux'ta eder). API'deki same_path ile aynı kural.
function samePath(a, b) {
  const clean = (p) => p.trim().replace(/[\\/]+$/, "");
  const x = clean(a), y = clean(b);
  return /^[a-z]:/i.test(x) ? x.replace(/\//g, "\\").toLowerCase() === y.replace(/\//g, "\\").toLowerCase() : x === y;
}

// İki klasör aynı mı ya da biri ötekinin içinde mi (API'deki path_overlaps ile aynı kural)
function pathOverlaps(a, b) {
  const clean = (p) => {
    p = p.trim().replace(/[\\/]+$/, "");
    return /^[a-z]:/i.test(p) ? [p.replace(/\//g, "\\").toLowerCase(), "\\"] : [p, "/"];
  };
  const [x, sep] = clean(a), [y] = clean(b);
  return x === y || x.startsWith(y + sep) || y.startsWith(x + sep);
}

// Yerel hedef: kaynakla aynı klasör ya da kaynağın içi olamaz (yedekler tekrar tekrar yedeklenir; API de bakar).
// Bu kontroller sadece iki klasör aynı bilgisayardayken anlamlı. İkisi de yazılmadıysa hata yok.
function pathError(job) {
  if (!job.source || !job.target || !targetInfo(job.target_type).local_path) return null;
  const src = normPath(job.source), dst = normPath(job.target);
  if (src === dst) return t("form.error_same_folder");
  if ((dst + "\\").startsWith(src + "\\")) return t("form.error_target_inside");
  return null;
}

// Formda kaynak, hedef, hedef türü ya da makine değişince: sorun varsa hedef alanının altında hemen yazılır,
// iki alan da işaretlenir (Save'e basmayı beklemeden). Yazarken her harfte değil, kısa bir duraksamadan sonra.
let pathCheckTimer = null;
function updatePathError() {
  const message = form.hidden ? null : pathError(readForm());
  $("path-error").textContent = message || "";
  $("path-error").hidden = !message;
  setInvalid("target", Boolean(message));
  setInvalid("source", Boolean(message) || sourceBad());
}
function setInvalid(id, bad) {
  if (bad) $(id).setAttribute("aria-invalid", "true");
  else $(id).removeAttribute("aria-invalid");
}

// ---- Kaynak klasör kontrolü: yazılan klasör o makinede var mı ----
// Panel API'ye sorar, servis makinede bakıp cevaplar (servis 5 saniyede bir sorduğu için 1-5 sn sürer). Klasör yoksa,
// klasör değilse ya da servis okuyamıyorsa iş kaydedilmez. Makine çevrimdışıysa (ya da servisi eskiyse) kontrol
// yapılamaz: sarı uyarı çıkar, iş yine kaydedilebilir.
function sourceKey() { return $("machine").value + "\n" + $("source").value.trim(); }
function currentCheck() { return sourceCheck.key && sourceCheck.key === sourceKey() ? sourceCheck.state : ""; }
function sourceBad() { return SOURCE_BAD.includes(currentCheck()); }
function startSourceCheck() {
  clearTimeout(sourceCheckTimer);
  sourceCheckTimer = null;
  const machineId = $("machine").value, path = $("source").value.trim(), key = sourceKey();
  if (form.hidden || !machineId || !path) {
    sourceCheck = { key: "", state: "" };
    renderSourceCheck();
    return;
  }
  if (sourceCheck.key === key && sourceCheck.state) return;   // bu yol zaten kontrol edildi (ya da ediliyor)
  const seq = ++sourceCheckSeq;
  sourceCheck = { key, state: "checking" };
  renderSourceCheck();
  const finish = (state, reason) => {
    if (seq !== sourceCheckSeq) return;   // bu arada yol değişti
    sourceCheck = { key, state, reason };
    renderSourceCheck();
    if (submitAfterCheck) {
      submitAfterCheck = false;
      if (!form.hidden) form.requestSubmit();
    }
  };
  postJson("/machines/" + encodeURIComponent(machineId) + "/path-check", { path })
    .then((data) => {
      if (data.result) { finish(data.result, data.reason); return; }
      // Sonuç gelince sunucu "path_check" der (canlı haber); yoksa saniyede bir sorulur. En fazla 30 saniye beklenir.
      const deadline = Date.now() + 30000;
      const next = () => waitBell("path_check", eventsLive() ? 5000 : 1000).then(poll);
      const poll = () => {
        if (seq !== sourceCheckSeq || form.hidden) return;
        apiJson("/path-checks/" + encodeURIComponent(data.id))
          .then((r) => {
            if (r.result) finish(r.result, r.reason);
            else if (Date.now() < deadline) next();
            else finish("unavailable", "no_answer");
          })
          .catch(() => finish("unavailable", "no_answer"));
      };
      next();
    })
    .catch(() => finish("unavailable", "no_answer"));
}
function renderSourceCheck() {
  const el = $("source-check"), state = currentCheck();
  const text = !state ? "" : state === "checking" ? t("form.source_checking")
    : state === "ok" ? t("form.source_found")
    : state === "unavailable" ? t("form.source_unchecked_" + (sourceCheck.reason || "no_answer"))
    : t("form.error_source_" + state);
  el.textContent = text;
  el.hidden = !text;
  el.className = "field-note" + (state === "ok" ? " ok" : state === "unavailable" ? " warn" : sourceBad() ? " err" : "");
  setInvalid("source", sourceBad() || !$("path-error").hidden);
}
$("source").addEventListener("input", () => {
  clearTimeout(sourceCheckTimer);
  renderSourceCheck();   // eski sonuç bu yola ait değilse silinir
  sourceCheckTimer = setTimeout(startSourceCheck, 800);
});
$("source").addEventListener("blur", () => { if (sourceCheckTimer) startSourceCheck(); });
form.addEventListener("input", (e) => {
  if (!["source", "target"].includes(e.target.id)) return;
  clearTimeout(pathCheckTimer);
  pathCheckTimer = setTimeout(updatePathError, 300);
});
form.addEventListener("change", updatePathError);

function validate(job) {
  if (!job.machine_id) return t("form.error_machine");
  if (!job.source) return t("form.error_source");
  if (!job.target_type) return t("form.error_target_type");
  if (!targetUsable(job.target_type)) return t("form.error_cloud_account", { type: typeLabel(job.target_type) });
  if (!job.target) return t("form.error_target");
  const nested = pathError(job);
  if (nested) return nested;
  if (sourceBad()) return t("form.error_source_" + currentCheck());
  // Geri dönüşüm: boş yer sınırı zorunlu; servisin yeni sürümü yapar (eski servis taşınan dosyaları yine siler)
  if (job.recycle_free_gb !== null) {
    if (!Number.isInteger(job.recycle_free_gb) || job.recycle_free_gb < 1 || job.recycle_free_gb > 100000) {
      return t("form.error_recycle_gb");
    }
    if (!((statuses[job.machine_id] || {}).status?.features || []).includes("recycle")) {
      return t("form.error_recycle_unsupported");
    }
  }
  if (job.encrypt && job.compression !== "7z") return t("form.error_encrypt_7z");
  if (job.encrypt && !encryptSupported(job.machine_id)) return t("form.error_encrypt_unsupported");
  if (job.dated === false && !flatSupported(job.machine_id)) return t("form.error_flat_unsupported");
  if (serviceTooOld(job.machine_id) && newOnMachine(job.machine_id)) return t("form.error_service_too_old");
  // 7z'yi servisin yeni sürümü yapar: eski servis 7z'li işi çalıştıramaz (API de bakar)
  if (job.compression === "7z" && !((statuses[job.machine_id] || {}).status?.compressions || []).includes("7z")) {
    return t("form.error_7z_unsupported");
  }
  if (jobs.some((j, i) => i !== editIndex && j.machine_id === job.machine_id && j.target_type === job.target_type
    && samePath(j.source, job.source) && samePath(j.target, job.target))) return t("form.error_duplicate");
  // Taşı dosyaları kaynaktan siler: aynı (ya da iç içe) kaynağı kullanan başka iş olamaz (API de bakar)
  if (jobs.some((j, i) => i !== editIndex && j.machine_id === job.machine_id && [j.mode, job.mode].includes("move")
    && pathOverlaps(j.source, job.source))) return t("form.error_source_move_shared");
  // Aynı (ya da iç içe) hedef klasörü başka bir iş kullanıyor mu (bulutta bütün makineler, yerelde sadece aynı makine; API de bakar)
  const cloud = targetInfo(job.target_type).cloud_account;
  if (jobs.some((j, i) => i !== editIndex && j.target_type === job.target_type && (cloud || j.machine_id === job.machine_id)
    && pathOverlaps(j.target, job.target))) return t("form.error_target_in_use");

  const s = job.schedule;
  if (s.type !== "interval" && !/^([01]\d|2[0-3]):[0-5]\d$/.test(s.time || "")) return t("form.error_time");
  if (s.type === "weekly" && !s.days.length) return t("form.error_days");
  if (s.type === "interval" && !(Number.isInteger(s.minutes) && s.minutes > 0)) return t("form.error_minutes");
  if (job.keep !== null && !(Number.isInteger(job.keep) && job.keep >= 1 && job.keep <= 1000)) return t("form.error_keep");
  return null;
}

function readForm() {
  const type = $("type").value;
  const schedule = { type };
  if (type === "interval") {
    schedule.minutes = Number($("minutes").value);
  } else {
    schedule.time = $("time").value;
  }
  if (type === "weekly") {
    schedule.days = DAYS.filter((d) => $("day-" + d).checked);
  }
  return {
    machine_id: $("machine").value,
    source: $("source").value.trim(),
    target_type: $("target-type").value,
    target: $("target").value.trim(),
    schedule,
    mode: getSeg("mode"),
    compression: getSeg("compression"),
    encrypt: getSeg("encrypt") === "on",
    dated: getSeg("dated") === "on",   // false: tarihsiz yedek (yedekler doğrudan hedefte)
    backup_type: getSeg("backup-type"),
    keep: getSeg("keep") === "last" ? Number($("keep-count").value) : null,   // null: hepsi
    // Geri dönüşüm klasörü: kutu görünüyor ve açıksa boş yer sınırı (GB), değilse null (kapalı)
    recycle_free_gb: recycleShown() && getSeg("recycle") === "on" ? Number($("recycle-gb").value) : null,
    // Kanallar alınamadıysa seçim yapılamadı: düzenlenen işin kanalları olduğu gibi kalır
    channel_ids: channelsLoaded
      ? channels.filter((c) => $("job-channel-" + c.id).checked).map((c) => c.id)
      : (editIndex !== null ? jobs[editIndex].channel_ids || [] : [])
  };
}

// İşler filtresindeki makineler (Bütün makineler + hesabın makineleri)
function updateJobMachines() {
  const select = $("job-machine");
  const current = select.value;
  select.innerHTML = `<option value="">${esc(t("jobs.all_machines"))}</option>` + machineOptions(Object.keys(machines));
  select.value = current in machines ? current : "";
}

// Bir işin şu anki durumu filtre için: "problem" (açık sorunu ya da erişim/yeniden deneme), "running", "ok"
function jobState(j) {
  const row = statuses[j.machine_id];
  const s = row && row.status.jobs.find((x) => x.id === j.id);
  if ((overview && overview.problems.some((p) => p.job_id === j.id)) ||
      (s && (s.state === "waiting_access" || s.state === "waiting_retry"))) return "problem";
  if (s && s.state === "running") return "running";
  return "ok";
}

// İşin bildirim kanallarının adları (silinmiş kanallar görünmez)
function jobChannelsText(j) {
  const names = channelNames(j.channel_ids);
  if (names.length) return names.join(", ");
  // Kanal seçilmemiş iş genel bildirim kanallarını kullanır
  const general = (j.channel_ids || []).length ? [] : channelNames(rules.general.channel_ids);
  return general.length ? t("jobs.general_channels", { names: general.join(", ") }) : t("jobs.no_channels");
}

// İş satırındaki küçük ikonlar
const JOB_ICONS = {
  folder: '<path d="M3 6.5A1.5 1.5 0 0 1 4.5 5h4l2 2h9A1.5 1.5 0 0 1 21 8.5v9a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>',
  disk: '<rect x="3" y="6" width="18" height="12" rx="2" fill="none" stroke="currentColor" stroke-width="1.8"/><circle cx="16.5" cy="12" r="1.3" fill="currentColor"/>',
  cloud: '<path d="M7 18a4.5 4.5 0 0 1-.6-8.96A6 6 0 0 1 18 9.5a4.25 4.25 0 0 1-.5 8.5z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>',
  cal: '<rect x="3.5" y="4.5" width="17" height="16" rx="2" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M3.5 9.5h17M8 2.5v4M16 2.5v4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>',
  cycle: '<path d="M20 12a8 8 0 0 1-14.3 4.9M4 12a8 8 0 0 1 14.3-4.9" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><path d="M18.5 3v4.5H14M5.5 21v-4.5H10" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>',
  stack: '<path d="m12 3 9 5-9 5-9-5zM3 12.5l9 5 9-5M3 16.5l9 5 9-5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>',
  bell: '<path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15zM10 20.5h4" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>',
  edit: '<path d="M4 20h4L19 9l-4-4L4 16z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>',
  restore: '<path d="M4 12a8 8 0 1 0 2.3-5.6M4 4v4.5h4.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>',
};
const jicon = (name) => `<svg class="ji" width="16" height="16" viewBox="0 0 24 24" aria-hidden="true">${JOB_ICONS[name]}</svg>`;

// İşin durumu (rozet): sürüyor / sorun / son sonuç başarılı ya da hatalı / bekliyor
function jobBadge(j, s) {
  // Servis durdurulmuşken zamanı geçen yedek: servis tekrar çalışana kadar "Kaçırıldı"
  const missed = overview && overview.problems.find((p) => p.kind === "missed" && p.job_id === j.id);
  if (missed && !(s && s.state === "running")) return `<span class="pill bad" title="${esc(problemDetail("missed", missed.params))}">${esc(t("state.missed"))}</span>`;
  if (!s) return `<span class="pill">${esc(t("status.none"))}</span>`;
  if (s.state === "running") return `<span class="pill run">${esc(t("state.running"))}</span>`;
  if (s.state === "waiting_access" || s.state === "waiting_retry") return `<span class="pill bad">${esc(t("state." + s.state))}</span>`;
  if (s.last_result) return s.last_result.failed === 0
    ? `<span class="pill ok" title="${esc(t("status.result_ok", { files: s.last_result.files }))}">${esc(capitalize(t("overview.legend_ok")))}</span>`
    : `<span class="pill bad" title="${esc(t("status.result_failed", { files: s.last_result.files, failed: s.last_result.failed }))}">${esc(capitalize(t("overview.legend_failed")))}</span>`;
  return `<span class="pill">${esc(t("state." + s.state))}</span>`;
}

// Kapalı (daraltılmış) makine grupları
const closedGroups = new Set();

function render() {
  syncDropdowns();
  const machineFilter = $("job-machine").value;
  const stateFilter = $("job-state").value;
  const search = $("job-search").value.trim().toLocaleLowerCase();
  const shown = jobs.map((j, i) => ({ j, i })).filter(({ j }) =>
    (!machineFilter || j.machine_id === machineFilter) &&
    (!stateFilter || jobState(j) === stateFilter) &&
    (!search || (j.source + " " + j.target).toLocaleLowerCase().includes(search)));
  $("count").textContent = jobs.length ? t("jobs.count_shown", { n: shown.length, total: jobs.length }) : "";

  if (!jobs.length) {
    $("list").innerHTML = `<div class="box empty"><b>${esc(t("jobs.empty_title"))}</b><br>${esc(t("jobs.empty_hint"))}</div>`;
    return;
  }
  if (!shown.length) {
    $("list").innerHTML = `<div class="box empty">${esc(t("jobs.no_match"))}</div>`;
    return;
  }
  // Makineye göre gruplar, makine adına göre sıralı. Başlığa tıklayınca grup kapanır/açılır.
  const ids = [...new Set(shown.map(({ j }) => j.machine_id))].sort((a, b) => machineName(a).localeCompare(machineName(b)));
  $("list").innerHTML = ids.map((id) => {
    const st = machineState(id);
    const items = shown.filter(({ j }) => j.machine_id === id);
    const open = !closedGroups.has(id);
    const stateText = st.online ? t("machines.online") : offlineWord(st);
    return `<section class="box list jgroup">
      <button class="group-head" type="button" data-group="${esc(id)}" aria-expanded="${open}">
        <span class="dot ${st.online ? "" : "off"}"></span><b>${esc(machineName(id))}</b>
        <span class="pill ${st.online ? "ok" : st.stopped ? "bad" : ""}">${esc(capitalize(stateText))}</span>
        <span class="gcount">${esc(countText("overview.sum_jobs", jobs.filter((j) => j.machine_id === id).length))}</span>
        <svg class="chev" width="16" height="16" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>
      </button>
      <div class="jrows" ${open ? "" : "hidden"}>
      ${items.map(({ j, i }) => {
        const s = statuses[j.machine_id] && statuses[j.machine_id].status.jobs.find((x) => x.id === j.id);
        const packed = { zip: "compression.zip_short", "7z": "compression.7z_short" }[j.compression || "none"];
        const extra = [t("mode." + (j.mode || "copy")), packed ? t(packed) : "", j.encrypt ? t("jobs.encrypted") : "",
          j.dated === false ? t("jobs.flat") : ""]
          .filter(Boolean).join(" · ");
        return `
      <div class="job${j.id === highlightJob && Date.now() < highlightUntil ? " hl" : ""}" data-job-id="${j.id}">
        <div class="route">
          <div class="path-line">
            <span class="src" title="${esc(j.source)}">${jicon("folder")}<span class="mono">${esc(j.source)}</span></span>
            <span class="dst" title="${esc(typeLabel(j.target_type) + ": " + j.target)}"><span class="arrow" aria-hidden="true">→</span>${jicon(targetInfo(j.target_type).cloud_account ? "cloud" : "disk")}<span class="ttype">${esc(typeLabel(j.target_type))}</span><span class="mono">${esc(j.target)}</span></span>
          </div>
          <div class="sub-line">${esc(extra)} · ${jicon("bell")}${esc(jobChannelsText(j))}</div>
        </div>
        <span class="cell">${jicon("cal")}${esc(scheduleText(j.schedule))}</span>
        <span class="cell">${jicon("cycle")}${esc(t("backup_type." + (j.backup_type || "full")))}</span>
        <span class="cell">${jicon("stack")}${esc(j.keep ? capitalize(t("jobs.keep", { n: j.keep })) : t("jobs.keep_all"))}</span>
        ${jobBadge(j, s)}
        <span class="times">${s && s.state === "running" && s.total ? `<span class="prog">${esc(t("status.progress", { done: s.total - s.pending, total: s.total }))}</span>`
          : s && s.last_run ? `<span title="${esc(t("status.last_run", { time: timeText(s.last_run) }))}">${esc(agoText(new Date(s.last_run)))}</span>` : ""}
          <span>${esc(t("status.next_run", { time: nextRunText(j.schedule, s && s.last_run) }))}</span></span>
        <span class="acts">
          <button class="edit" type="button" data-i="${i}">${jicon("edit")}${esc(t("jobs.edit"))}</button>
          <button class="edit restore" type="button" data-i="${i}">${jicon("restore")}${esc(t("jobs.restore"))}</button>
          <button class="del" type="button" data-i="${i}" aria-label="${esc(t("jobs.delete", { source: j.source }))}">×</button>
        </span>
        ${jobDetail(j, s)}
      </div>`;
      }).join("")}
      </div>
    </section>`;
  }).join("");
}

// Dosyanın o anki aşaması (servisin bildirdiği): sıra bekliyor, sıkıştırılıyor, kontrol ediliyor, kopyalanıyor ...
const STALL_SECONDS = 120;   // bu kadar süre hiç ilerleme olmazsa kartta uyarı çıkar
function stageText(a, j) {
  switch (a.status) {
    case "queued": return t("status.stage.queued");
    case "zipping":
      // Şifreli işte: "Sıkıştırılıp şifreleniyor" ya da (sıkıştırılmayan dosyada) "Şifreleniyor"
      if (a.compression === "7z_encrypt") return t("status.stage.zipping_encrypt");
      if (a.compression === "encrypt") return t("status.stage.encrypting");
      return t("status.stage.zipping", { kind: a.compression === "7z" ? "7z" : "zip" });
    case "uploading": return t("status.stage.uploading", { target: typeLabel(j.target_type) });
    case "checking_archive": case "copying": case "verifying": case "recycling": case "deleting":
      return t("status.stage." + a.status);
    default: return "";
  }
}

// Satırın altında: son hata ve şu an kopyalanan dosyalar (yüzdeleriyle)
function jobDetail(j, s) {
  if (!s) return "";
  let html = s.last_error ? `<div class="bad">${esc(errorText(s.last_error))}</div>` : "";
  statuses[j.machine_id].status.active
    .filter((a) => a.job_source === j.source && a.job_target === j.target)
    .forEach((a) => {
      const pct = a.size ? Math.min(100, Math.floor(a.copied * 100 / a.size)) : 0;
      // Üstte dosya ve yüzde, ortada çubuk, altta o anki aşama ve miktar ile hız ve kalan süre (servis ölçer; her
      // aşamada çubuk 0'dan başlar: sıkıştırma, kontrol, kopyalama...)
      const done = a.size ? sizeText(a.copied || 0) + " / " + sizeText(a.size) : "";
      const stage = stageText(a, j);
      const speed = a.speed > 0 ? t("status.speed", { speed: sizeText(Math.round(a.speed)) })
        + (a.size > a.copied ? " · " + t("status.left", { time: durationText((a.size - a.copied) / a.speed * 1000) }) : "") : "";
      // Uzun süre ilerleme yoksa: kullanıcı neyin beklendiğini görsün (servis hâlâ bu adımda)
      const stalled = a.idle >= STALL_SECONDS && a.status !== "queued";
      html += `<div class="file${stalled ? " stalled" : ""}">
        <div class="file-top"><span class="name">${esc(a.source)}</span><span class="pct">${esc(t("status.percent", { pct }))}</span></div>
        <span class="bar"><i style="width:${pct}%"></i></span>
        <div class="file-info"><span><b class="stage">${esc(stage)}</b>${stage && done ? " · " : ""}${esc(done)}</span><span>${esc(stalled ? "" : speed)}</span></div>
        ${stalled ? `<div class="stall">${esc(t("status.stalled", { time: durationText(a.idle * 1000) }))}</div>` : ""}</div>`;
    });
  return html ? `<div class="job-status">${html}</div>` : "";
}
["job-machine", "job-state"].forEach((id) => $(id).addEventListener("change", render));
// Filtreler: açılır seçim kutuları (İşler ve Loglar)
makeDropdown($("job-machine"), `<svg class="ji" width="16" height="16" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="12" rx="2" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M8 20h8M12 16v4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>`);
// Nokta seçilen durumun rengini alır: hepsi gri, sorunlu kırmızı, çalışan mavi, sorunsuz yeşil
makeDropdown($("job-state"), (value) => `<i class="dot ${{ "": "off", problem: "bad", running: "run", ok: "" }[value] ?? "off"}"></i>`);
["log-client", "log-level", "log-since"].forEach((id) => makeDropdown($(id)));
// İş formundaki seçim kutuları da aynı görünümde
["machine", "target-type", "type", "compression-select"].forEach((id) => makeDropdown($(id)));
makeDropdown($("r-machine"), `<svg class="ji" width="16" height="16" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="12" rx="2" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M8 20h8M12 16v4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>`);
makeDropdown($("r-job"), `<svg class="ji" width="16" height="16" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 6.5A1.5 1.5 0 0 1 4.5 5h4l2 2h9A1.5 1.5 0 0 1 21 8.5v9a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/></svg>`);
$("job-search").addEventListener("input", render);

// Genel bakış'taki "İşe git": İşler'e geç, işi göster ve birkaç saniye vurgula
// (liste 3 saniyede bir yeniden çizildiği için vurgu render'da da uygulanır)
let highlightJob = null;
let highlightUntil = 0;
function goToJob(jobId) {
  showTab("jobs");
  $("job-machine").value = "";
  $("job-state").value = "";
  $("job-search").value = "";
  const job = jobs.find((j) => j.id === jobId);
  if (job) closedGroups.delete(job.machine_id);   // grubu kapalıysa açılsın
  highlightJob = jobId;
  highlightUntil = Date.now() + 4000;
  render();
  setTimeout(render, 4100);   // süre dolunca vurguyu kaldır
  const el = document.querySelector(`.job[data-job-id="${jobId}"]`);
  if (el) el.scrollIntoView({ block: "center" });
}

// Formu bir işin değerleriyle doldur (düzenleme için)
function fillForm(job) {
  $("machine").value = job.machine_id;
  $("source").value = job.source;
  fillTargetTypes(job.target_type);
  $("target").value = job.target;
  setSeg("mode", job.mode || "copy");
  setSeg("compression", job.encrypt ? "7z" : (job.compression || "none"));
  setSeg("encrypt", job.encrypt ? "on" : "off");
  encryptWanted = null;
  setSeg("dated", job.dated === false ? "off" : "on");
  setSeg("backup-type", job.backup_type || "full");
  setSeg("keep", job.keep ? "last" : "all");
  if (job.keep) $("keep-count").value = job.keep;
  // Geri dönüşüm: işte açıksa açık; recycle'sız kaydedilmiş Taşı işinde kapalı; Kopyala işi Taşı'ya geçerse açık gelir
  setSeg("recycle", job.recycle_free_gb ? "on" : (job.mode === "move" ? "off" : "on"));
  $("recycle-gb").value = job.recycle_free_gb || "";
  updateKeepField();
  updateTargetField();
  updateRecycleBox();
  updateEncryptField();
  $("type").value = job.schedule.type;
  if (job.schedule.time) $("time").value = job.schedule.time;
  if (job.schedule.minutes) $("minutes").value = job.schedule.minutes;
  DAYS.forEach((d) => { $("day-" + d).checked = (job.schedule.days || []).includes(d); });
  channels.forEach((c) => { $("job-channel-" + c.id).checked = (job.channel_ids || []).includes(c.id); });
  updateScheduleFields();
  syncDropdowns();
}

// Form açılınca hedef türleri yeniden alınır: sunucuda şirkete yeni bulut hesabı eklendiyse listede çıksın
function refreshTargetTypes() {
  return apiJson("/targets")
    .then((data) => {
      targetTypes = data;
      if (form.hidden) return;
      // Düzenlenen işin türü ya da kullanıcının seçtiği tür (hâlâ kullanılabiliyorsa) seçili kalsın
      const current = $("target-type").value;
      const keep = editIndex !== null ? jobs[editIndex].target_type : (targetUsable(current) ? current : null);
      fillTargetTypes(keep);
      updateTargetField();
    })
    .catch(() => {});   // alınamazsa eldeki liste kalır
}

// "Yedekleri sakla": sayı sadece "Son" seçiliyken; Taşı'da hep Hepsi (kilitli, nedeni altta yazar)
function updateKeepField() {
  const move = getSeg("mode") === "move";
  if (move) setSeg("keep", "all");
  form.querySelector('input[name="keep"][value="last"]').disabled = move;
  $("keep-count").disabled = move || getSeg("keep") !== "last";
  // Taşı'da seçim gizlenir (değiştirilemez, form kalabalık olmasın); nedeni tek satır not olarak kalır
  $("keep-legend").hidden = move;
  form.querySelector(".keep-row").hidden = move;
  $("keep-move").hidden = !move;
}
// ---- Şifreleme ----
// Şifreleme 7z'nin seçeneği: sadece Sıkıştırma 7z iken görünür (şifre 7z'nin içinde durur). Başka sıkıştırmaya
// geçilince kapanır, 7z'ye dönülünce önceki hali geri gelir. Eski servisli makinede açılamaz. Yeni iş: 7z + şifreli.
let encryptWanted = null;   // 7z'den çıkarken şifreleme açık mıydı (geri dönünce açılsın)
function encryptSupported(machineId) {
  return !machineId || ((statuses[machineId] || {}).status?.features || []).includes("encrypt");
}
function updateEncryptField() {
  const supported = encryptSupported($("machine").value);
  const onInput = form.querySelector('input[name="encrypt"][value="on"]');
  onInput.disabled = !supported;
  if (!supported && onInput.checked) setSeg("encrypt", "off");
  // Çok eski servis 7z yapamıyor: yeni işin varsayılan 7z'si "Yok"a döner (kayıtta da hata verirdi)
  const machineId = $("machine").value;
  const machineStatus = (statuses[machineId] || {}).status;
  if (machineStatus && editIndex === null && getSeg("compression") === "7z"
      && !(machineStatus.compressions || []).includes("7z")) setSeg("compression", "none");
  const is7z = getSeg("compression") === "7z";
  if (!is7z && getSeg("encrypt") === "on") { encryptWanted = true; setSeg("encrypt", "off"); }
  else if (is7z && encryptWanted !== null) { if (encryptWanted && supported) setSeg("encrypt", "on"); encryptWanted = null; }
  const on = getSeg("encrypt") === "on";
  // 7z değilse şifreleme hiç görünmez: Güvenlik bölümünde başka ayar olmadığı için bölüm de gizlenir
  $("encrypt-field").closest(".adv-group").hidden = !is7z;
  $("encrypt-note").textContent = !supported ? t("form.encrypt_unsupported")
    : !is7z ? "" : on ? t("form.encrypt_note") : t("form.encrypt_off_note");
  $("encrypt-note").classList.toggle("warn-note", supported && !on);
  syncAdvanced();
}

// Tarih klasörleri: kapalıyken (tarihsiz yedek) dosyalar doğrudan hedefte, kaynaktaki adlarıyla durur; değişen dosyanın
// eski hali adına yedeğin tarihini alır ve yanında kalır. Eski servisli makinede kapatılamaz. Varsayılan açık.
function flatSupported(machineId) {
  return !machineId || ((statuses[machineId] || {}).status?.features || []).includes("flat");
}
function updateDatedField() {
  const supported = flatSupported($("machine").value);
  const offInput = form.querySelector('input[name="dated"][value="off"]');
  offInput.disabled = !supported;
  if (!supported && offInput.checked) setSeg("dated", "on");
  $("dated-note").textContent = !supported ? t("form.dated_unsupported")
    : t(getSeg("dated") === "on" ? "form.dated_on_note" : "form.dated_off_note");
  syncAdvanced();
}

form.addEventListener("change", (e) => {
  if (["encrypt", "compression"].includes(e.target.name)) updateEncryptField();
  if (e.target.name === "dated" || e.target.id === "machine") updateDatedField();
  if (e.target.name === "mode" || e.target.name === "keep") updateKeepField();
  if (["mode", "recycle"].includes(e.target.name) || e.target.id === "target-type") updateRecycleBox();
});

// ---- Geri dönüşüm klasörü (Taşı + yerel hedef) ----
const RECYCLE_DIR = "_bykup_recycle";
function recycleShown() {
  return getSeg("mode") === "move" && Boolean(targetInfo($("target-type").value).local_path);
}
// Kutuyu göster/gizle; açıkken taşınan dosyaların gideceği yol hedefe göre yazılır
function updateRecycleBox() {
  const shown = recycleShown(), on = getSeg("recycle") === "on";
  $("recycle-box").hidden = !shown;
  $("recycle-fields").hidden = !on;
  $("recycle-off-note").hidden = on;
  $("recycle-gb").required = shown && on;
  const target = $("target").value.trim().replace(/[\\/]+$/, "");
  const sep = /^[A-Za-z]:|^\\\\/.test(target) || target.includes("\\") ? "\\" : "/";
  $("recycle-path").textContent = (target || t("target.local.target_label")) + sep + RECYCLE_DIR + sep + t("form.recycle_date") + sep;
}
$("target").addEventListener("input", updateRecycleBox);

function openForm(open, index = null) {
  editIndex = open ? index : null;
  sourceCheck = { key: "", state: "" };
  submitAfterCheck = false;
  sourceCheckSeq++;
  clearTimeout(sourceCheckTimer);
  sourceCheckTimer = null;
  form.reset();
  encryptWanted = null;
  updateKeepField();
  updateRecycleBox();
  updateEncryptField();
  updateDatedField();
  if (open) Promise.allSettled([loadMachines(), refreshTargetTypes()]).then(rebaseForm);   // yeni kaydolan makineler, güncel hedef türleri
  renderJobChannels();
  updateScheduleFields();
  fillTargetTypes();
  updateTargetField();
  if (editIndex !== null) fillForm(jobs[editIndex]);
  $("form-title").textContent = editIndex !== null ? t("form.title_edit") : t("form.title_new");
  $("submit-btn").textContent = editIndex !== null ? t("common.save") : t("form.add");
  form.hidden = !open;
  $("drawer-backdrop").hidden = !open;
  $("form-error").hidden = true;
  syncDropdowns();   // form.reset() seçim kutularının değerini değiştirdi
  updateMachineNote();
  updateMoveOption();
  updatePathError();   // düzenlenen işte de (ya da boş formda temizlenir)
  renderSourceCheck();
  if (open && editIndex !== null) startSourceCheck();   // düzenlenen işin kaynağı hâlâ duruyor mu
  if (open) $("machine-dd").focus();
  // Kaydedilmemiş değişiklik var mı: formun açıldığı andaki hali saklanır, kapatırken karşılaştırılır
  formTouched = false;
  formBaseline = open ? formSnapshot() : "";
}

// ---- Kaydedilmemiş değişiklikler ----
// Form yanlışlıkla kapanıp girilen ayarlar kaybolmasın: dışına tıklamak formu kapatmaz; X / Cancel / Esc'de
// değişiklik varsa sorulur. Sayfa yenilenir ya da sekme kapatılırsa tarayıcı uyarır.
function formSnapshot() { return JSON.stringify(readForm()); }
function formDirty() { return !form.hidden && formTouched && formSnapshot() !== formBaseline; }
// Liste ve hedef türleri sonradan yüklenince formun değerleri değişebilir: kullanıcı henüz dokunmadıysa başlangıç
// hali yeniden alınır (yoksa hiçbir şey değiştirilmediği halde "kaydedilmemiş değişiklik var" denirdi)
function rebaseForm() { if (!form.hidden && !formTouched) formBaseline = formSnapshot(); }
form.addEventListener("pointerdown", (e) => { if (e.isTrusted) formTouched = true; });
form.addEventListener("keydown", (e) => { if (e.isTrusted && e.key !== "Escape" && e.key !== "Tab") formTouched = true; });
function closeForm() {
  if (!formDirty()) { openForm(false); return; }
  askConfirm({ title: t("form.unsaved_title"), text: t("form.unsaved_text"), ok: t("form.unsaved_discard"),
    cancel: t("form.unsaved_keep") })
    .then((discard) => { if (discard) openForm(false); });
}
window.addEventListener("beforeunload", (e) => {
  if (formDirty()) { e.preventDefault(); e.returnValue = ""; }
});

addBtn.addEventListener("click", () => openForm(true));
$("cancel-btn").addEventListener("click", closeForm);
$("drawer-close").addEventListener("click", closeForm);
// Dışına tıklamak formu kapatmaz (yanlışlıkla tıklanınca girilen ayarlar kaybolmasın)
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !form.hidden && $("dialog").hidden) closeForm(); });
$("type").addEventListener("change", updateScheduleFields);
$("target-type").addEventListener("change", updateTargetField);
$("machine").addEventListener("change", updateTargetField);   // bulut türlerinde örnek yolda makinenin adı var
$("machine").addEventListener("change", updateMachineNote);
$("machine").addEventListener("change", updateMoveOption);
$("machine").addEventListener("change", updateEncryptField);   // eski servisli makinede şifreleme yok
$("machine").addEventListener("change", startSourceCheck);   // kaynak klasör bu makinede var mı
$("source").addEventListener("input", updateMoveOption);

// Aynı makinede bu kaynağı (ya da iç içe bir klasörü) başka bir iş kullanıyorsa Taşı seçilemez; sebebi altında yazar.
// (Taşı dosyaları kaynaktan siler, öteki iş onları göremez. API de aynı kuralla engeller.)
function updateMoveOption() {
  const machineId = $("machine").value, source = $("source").value.trim();
  const shared = Boolean(machineId && source && jobs.some((j, i) => i !== editIndex && j.machine_id === machineId
    && pathOverlaps(j.source, source)));
  const move = form.querySelector('input[name="mode"][value="move"]');
  move.disabled = shared;
  if (shared && move.checked) {
    const copy = form.querySelector('input[name="mode"][value="copy"]');
    copy.checked = true;
    copy.dispatchEvent(new Event("change", { bubbles: true }));   // "son N yedek" alanı da güncellensin
  }
  $("move-note").hidden = !shared;
}

// Makinedeki servis desteklenen en düşük sürümün altında mı (sunucudaki MIN_SERVICE_VERSION): yeni iş eklenemez
function serviceTooOld(id) {
  const s = statuses[id] && statuses[id].status;
  return Boolean(s && s.version && serviceVersions.minimum && versionNewer(serviceVersions.minimum, s.version));
}
// Bu kayıtta makineye yeni iş gidiyor mu (yeni iş ya da başka makineden taşınıyor): eski servis engeli sadece buna
const newOnMachine = (id) => editIndex === null || jobs[editIndex].machine_id !== id;

// Seçilen makine için bilgi: çevrimiçi değil (iş yine kaydedilir, makine açılınca başlar), servisi desteklenmiyor
// (iş eklenemez) ya da servisin yeni sürümü hazır (uyarı; iş yine kaydedilir). Yeni sürüm varsa "Şimdi güncelle".
function updateMachineNote() {
  const id = $("machine").value;
  const st = id ? machineState(id) : null;
  const s = id && statuses[id] ? statuses[id].status : null;
  let note = "", button = false;
  if (st && !st.online) note = t(st.stopped ? "form.machine_stopped_note" : "form.machine_offline_note");
  else if (id && serviceTooOld(id) && newOnMachine(id)) {
    note = t("form.machine_too_old", { version: s.version, minimum: serviceVersions.minimum });
    button = Boolean(updateFor(id));
  } else if (id && updateFor(id)) {
    note = t("form.machine_update_note", { version: s.version, latest: updateFor(id) });
    button = true;
  } else if (id && manualUpdateFor(id)) {
    note = t("form.machine_update_manual", { version: s.version, latest: manualUpdateFor(id) });
  }
  $("machine-note").innerHTML = esc(note) + (button
    ? ` <button class="more update-service" type="button" data-id="${esc(id)}">${esc(t("machines.update_button"))}</button>` : "");
  $("machine-note").classList.toggle("warn-note", Boolean(id && serviceTooOld(id) && newOnMachine(id)));
  $("machine-note").hidden = !note;
}
$("machine-note").addEventListener("click", (e) => { if (e.target.closest(".update-service")) machineAction(e); });

form.addEventListener("submit", (e) => {
  e.preventDefault();
  // Kaynak klasör kontrolü sürüyorsa (ya da yazmayı yeni bitirdiyse) sonucu bekle, gelince kendiliğinden kaydedilir
  if (sourceCheckTimer || (sourceKey() !== sourceCheck.key && $("machine").value && $("source").value.trim())) startSourceCheck();
  if (currentCheck() === "checking") {
    submitAfterCheck = true;
    $("form-error").textContent = t("form.source_wait");
    $("form-error").hidden = false;
    return;
  }
  const job = readForm();
  const error = validate(job);
  if (error) {
    $("form-error").textContent = error;
    $("form-error").hidden = false;
    $("form-error").scrollIntoView({ block: "center", behavior: "smooth" });   // form uzun: hata görünsün
    return;
  }
  const save = () => {
    if (editIndex !== null) {
      saveJob("PUT", "/jobs/" + jobs[editIndex].id, job);   // numarası aynı kalır
    } else {
      saveJob("POST", "/jobs", job);
    }
    openForm(false);
  };
  // Kanal seçilmeden kaydediliyorsa (yeni işte ya da kanallar kaldırıldıysa) önce sorulur: genel kanallar kullanılacak
  // ya da hiç bildirim gitmeyecek. Zaten genel kanalları kullanan bir işi düzenlerken tekrar sorulmaz.
  const before = editIndex !== null ? jobs[editIndex].channel_ids || [] : null;
  if (channelsLoaded && !job.channel_ids.length && (before === null || before.length)) {
    const general = channelNames(rules.general.channel_ids);
    askConfirm({
      title: t("form.no_channel_title"),
      text: general.length ? t("form.no_channel_general", { names: general.join(", ") }) : t("form.no_channel_none"),
      ok: general.length ? t("form.use_general") : t("form.save_anyway"),
      cancel: t("form.select_channels"),
      danger: false
    }).then((yes) => {
      if (yes) save();
      else {
        // "Kanal seç": bildirim kanalları bölümüne kay, kısa vurgula
        const section = $("job-channels").closest(".fsec");
        section.scrollIntoView({ block: "center", behavior: "smooth" });
        flash(section);
        const first = $("job-channels").querySelector("input");
        if (first) first.focus({ preventScroll: true });
      }
    });
    return;
  }
  save();
});

$("list").addEventListener("click", (e) => {
  const head = e.target.closest(".group-head");
  if (head) {
    const id = head.dataset.group;
    if (closedGroups.has(id)) closedGroups.delete(id); else closedGroups.add(id);
    render();
    return;
  }
  const restoreBtn = e.target.closest(".restore");
  if (restoreBtn) {
    showRestore(jobs[Number(restoreBtn.dataset.i)]);
    return;
  }
  const editBtn = e.target.closest(".edit");
  if (editBtn) {
    openForm(true, Number(editBtn.dataset.i));
    return;
  }
  const btn = e.target.closest(".del");
  if (!btn) return;
  // Sor: yedekler kalsın mı (varsayılan; Geri yükle'de "silinmiş iş" olarak görünür) yoksa onlar da silinsin mi
  const job = jobs[Number(btn.dataset.i)];
  askConfirm({ title: t("jobs.delete_title"), text: t("jobs.delete_text", { source: job.source }), ok: t("jobs.delete_ok"),
    check: t("jobs.delete_backups") })
    .then((answer) => {
      if (!answer) return;
      saveJob("DELETE", "/jobs/" + job.id + "?backups=" + (answer.checked ? "delete" : "keep"));
      if (editIndex !== null) openForm(false);   // liste yenilenince sıralar kayar, açık düzenlemeyi kapat
    });
});

// ---- Giriş ----
let loggedIn = false;

// ---- Butona basınca geri bildirim (bütün panelde, tek yerden) ----
// Bekleme hâli: bir butona basılınca ya da form Enter ile gönderilince, o anda başlayan değiştirme isteği
// (POST / PUT / DELETE) bitene kadar buton pasif olur ve üzerinde dönen bir işaret görünür.
// Böylece basıldığı belli olur ve aynı istek iki kez gönderilemez. Arka planda kendiliğinden yapılan
// yenilemeler (GET) butonlara dokunmaz.
let pressed = null;       // şu an basılmış buton (basma anındaki işlem bitince temizlenir)
let pressedAt = 0;        // en son ne zaman bir butona basıldı (hata sarsılması için)
function press(button) {
  if (!button) return;
  pressed = button;
  pressedAt = Date.now();
  setTimeout(() => { if (pressed === button) pressed = null; }, 0);
}
document.addEventListener("click", (e) => press(e.target.closest("button")), true);
document.addEventListener("submit", (e) => press(e.submitter || e.target.querySelector('button[type="submit"]')), true);

function setBusy(button, on) {
  button.busyCount = (button.busyCount || 0) + (on ? 1 : -1);
  const busy = button.busyCount > 0;
  button.classList.toggle("busy", busy);
  button.setAttribute("aria-busy", String(busy));
  // Bittiğinde açılır; ama bu arada bir kısıtlama düğmeyi kilitlediyse (geri sayım) kilitli kalır
  button.disabled = busy || !!locks[button.id];
}

// Hata sarsılması: bir hata kutusu (kırmızı/gri uyarı) butona basıldıktan sonra yeniden yazılırsa kısa bir an
// sarsılır. Aynı hata ikinci kez gelse bile "denendi, yine olmadı" anlaşılır. Kendiliğinden yenilemelerdeki
// hatalar (örn. API'ye ulaşılamıyor) sarsılmaz.
function watchErrors() {
  document.querySelectorAll('.error, [role="alert"]').forEach((el) => {
    new MutationObserver(() => {
      if (el.hidden || Date.now() - pressedAt > 15000) return;
      el.classList.remove("shake");
      void el.offsetWidth;   // animasyon baştan başlasın
      el.classList.add("shake");
    }).observe(el, { childList: true, characterData: true, subtree: true, attributes: true, attributeFilter: ["hidden"] });
  });
}
watchErrors();

// API "giriş gerekli" (401) derse giriş ekranına dön (örn. API yeniden başladıysa oturum düşer)
const apiFetch = window.fetch.bind(window);
window.fetch = (url, options) => {
  const method = ((options && options.method) || "GET").toUpperCase();
  const button = method !== "GET" ? pressed : null;
  if (button) setBusy(button, true);
  return apiFetch(url, options)
    .then((response) => {
      if (response.status === 401 && !String(url).endsWith("/login")) showLogin();
      return response;
    })
    .finally(() => { if (button) setBusy(button, false); });
};

// Yanlış denemelerde API'nin söylediği kalan hak (X-Attempts-Left); yoksa null
const attemptsLeft = (response) => response.headers.get("X-Attempts-Left");

// Giriş öncesi ekranlar: giriş, kayıt, e-posta kodu, şifremi unuttum, yeni şifre. Aynı anda biri görünür.
const AUTH_VIEWS = ["login-view", "signup-view", "code-view", "forgot-view", "reset-view"];
function showAuth(id, focus) {
  loggedIn = false;
  closeEvents();
  $("app").hidden = true;
  AUTH_VIEWS.forEach((view) => { $(view).hidden = view !== id; });
  document.querySelectorAll(".login .error").forEach((el) => { el.hidden = true; });
  if (focus) $(focus).focus();
}

function showLogin(info) {
  showAuth("login-view", "login-user");
  $("login-info").textContent = info || "";
  $("login-info").hidden = !info;
}
function showSignup() { showAuth("signup-view", "signup-company"); }
$("to-signup").addEventListener("click", showSignup);
$("to-login").addEventListener("click", () => showLogin());

// API'nin hata koduna göre ekrandaki yazı (dil dosyasında auth.error_<kod>, yoksa genel yazılar)
function authError(id, response, data) {
  const key = "auth.error_" + (data && data.detail);
  const left = attemptsLeft(response);
  $(id).textContent = data && data.detail === "code_wrong" && left ? t("auth.error_code_wrong_left", { n: left })
    : key in TEXTS ? t(key)
    : response.status === 429 ? t("common.too_many_attempts")
    : t("login.failed", { status: response.status });
  $(id).hidden = false;
}
function unreachable(id, error) {
  $(id).textContent = t("login.unreachable", { error: error.message });
  $(id).hidden = false;
}
function authPost(path, body) {
  return fetch(API_URL + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
    .then((response) => response.json().catch(() => ({})).then((data) => ({ response, data })));
}

// Çok fazla yanlış denemede düğme kilitlenir ve üzerinde kalan süre geri sayılır ("9:47 sonra tekrar dene").
// Süre API'den gelir (429 cevabının Retry-After başlığı). Süre dolunca düğme eski yazısıyla açılır.
// fields: kilit süresince düğmeyle birlikte kapanan kutular (örn. şifre kutusu)
const locks = {};   // düğme id'si -> {geri sayım, kutular}
function lockButton(id, seconds, labelKey, fields = []) {
  unlockButton(id, labelKey);
  const end = Date.now() + seconds * 1000;
  const tick = () => {
    const left = Math.ceil((end - Date.now()) / 1000);
    if (left <= 0) return unlockButton(id, labelKey);
    $(id).disabled = true;
    fields.forEach((field) => { $(field).disabled = true; });
    $(id).textContent = t("common.retry_in", { time: Math.floor(left / 60) + ":" + pad(left % 60) });
  };
  locks[id] = { timer: setInterval(tick, 1000), fields };
  tick();
}
function unlockButton(id, labelKey) {
  const lock = locks[id];
  if (lock) {
    clearInterval(lock.timer);
    lock.fields.forEach((field) => { $(field).disabled = false; });
    delete locks[id];
  }
  $(id).disabled = false;
  $(id).textContent = t(labelKey);
}
// 429 (kısıtlama) cevabı: hata yazısı + düğmeyi kalan süre kadar kilitle
function lockFor(response, errorId, buttonId, labelKey, fields, messageKey) {
  $(errorId).textContent = t(messageKey || "common.limited");
  $(errorId).hidden = false;
  lockButton(buttonId, retryAfter(response), labelKey, fields);
}
const retryAfter = (response) => Number(response.headers.get("Retry-After")) || 600;

// Kod ekranlarının kilidi: kod 5 kez yanlış girildi ya da süresi doldu -> yeni kod istenene kadar
// kod kutusu ve gönder düğmesi kapalı (Enter ile de gönderilemez)
const CODE_FORMS = { "code-view": ["code-input", "code-submit"], "reset-view": ["reset-code", "reset-submit"] };
function setCodeLocked(formId, locked) {
  const [input, button] = CODE_FORMS[formId];
  $(input).disabled = $(button).disabled = locked;
  if (locked) $(input).value = "";
}
const codeDead = (data) => data.detail === "code_too_many" || data.detail === "code_expired";

// "Tekrar gönder" düğmesi: kod gönderildikten 60 saniye sonra açılır, o zamana kadar geri sayar
let resendTimer = null;
function startResendCountdown(buttonId, seconds = 60) {
  clearInterval(resendTimer);
  let left = seconds;
  const tick = () => {
    $(buttonId).disabled = left > 0;
    $(buttonId).textContent = left > 0 ? t("code.resend_wait", { n: left }) : t("code.resend");
    left -= 1;
    if (left < -1) clearInterval(resendTimer);
  };
  tick();
  resendTimer = setInterval(tick, 1000);
}
function resend(buttonId, infoId, errorId) {
  authPost("/auth/resend", {}).then(({ response, data }) => {
    if (response.status === 429) return startResendCountdown(buttonId, retryAfter(response));   // daha erken: geri say
    if (!response.ok) return authError(errorId, response, data);
    $(errorId).hidden = true;
    Object.keys(CODE_FORMS).forEach((formId) => setCodeLocked(formId, false));   // yeni kod geldi: tekrar denenebilir
    if (infoId) { $(infoId).textContent = t("code.resent"); $(infoId).hidden = false; }
    startResendCountdown(buttonId);
  }).catch((error) => unreachable(errorId, error));
}

// Kod ekranı. mode: "verify" (e-posta doğrulama), "login" (tanınmayan tarayıcı, e-posta kodu) ya da "totp" (iki adımlı
// giriş açık: doğrulama uygulamasının kodu ya da bir kurtarma kodu)
// afterSignup: kayıttan geliyorsa doğrulanınca Ayarlar > Makineler açılır
let codeMode = "login";
let codeAfterSignup = false;
function showCode(mode, email, afterSignup) {
  codeMode = mode;
  codeAfterSignup = !!afterSignup;
  showAuth("code-view", "code-input");
  $("code-input").value = "";
  $("code-info").hidden = true;
  $("change-email-box").hidden = true;
  $("code-title").textContent = t("code." + mode + "_title");
  $("code-desc").textContent = t("code." + mode + "_desc", { email });
  $("code-submit").textContent = t("code." + mode + "_submit");
  $("code-remember-row").hidden = mode !== "login" && mode !== "totp";
  setCodeLocked("code-view", false);
  $("code-change").hidden = mode !== "verify" || !afterSignup;   // adres sadece kayıttan hemen sonra değiştirilebilir
  // Uygulama kodu (iki adımlı giriş): e-posta gitmez, "tekrar gönder" yok; kurtarma kodu (XXXX-XXXX) da yazılabilir
  $("code-input").maxLength = mode === "totp" ? 12 : 7;
  $("code-input").inputMode = mode === "totp" ? "text" : "numeric";
  document.querySelector("#code-view .code-links").hidden = mode === "totp";
  if (mode !== "totp") startResendCountdown("code-resend");
}

$("code-view").addEventListener("submit", (e) => {
  e.preventDefault();
  if ($("code-submit").disabled) return;   // kilitliyken (Enter ile de) gönderilmez
  authPost("/auth/verify", { code: $("code-input").value, remember: $("code-remember").checked })
    .then(({ response, data }) => {
      if (!response.ok) {
        if (codeDead(data)) setCodeLocked("code-view", true);
        else if (data.detail === "code_wrong") { $("code-input").value = ""; $("code-input").focus(); }
        return authError("code-error", response, data);
      }
      enterApp(codeAfterSignup ? "machines" : undefined);
    })
    .catch((error) => unreachable("code-error", error));
});
$("code-resend").addEventListener("click", () => resend("code-resend", "code-info", "code-error"));
$("code-back").addEventListener("click", () => showLogin());
$("code-change").addEventListener("click", () => {
  $("change-email-box").hidden = false;
  $("new-email").focus();
});
$("change-email-save").addEventListener("click", () => {
  authPost("/auth/change-email", { email: $("new-email").value.trim() }).then(({ response, data }) => {
    if (response.status === 429) {   // son koddan bu yana 60 saniye geçmedi
      return lockFor(response, "code-error", "change-email-save", "code.change_email_save", [], "auth.error_resend_wait");
    }
    if (!response.ok) return authError("code-error", response, data);
    showCode("verify", data.email, true);
  }).catch((error) => unreachable("code-error", error));
});

// Kayıt: hesap açılır, e-postaya doğrulama kodu gider
$("signup-view").addEventListener("submit", (e) => {
  e.preventDefault();
  if ($("signup-submit").disabled) return;
  const fail = (key) => { $("signup-error").textContent = t(key); $("signup-error").hidden = false; };
  const body = { company: $("signup-company").value.trim(), username: $("signup-user").value.trim(),
                 email: $("signup-email").value.trim(), password: $("signup-pass").value };
  if (!body.company || !body.username || !body.email || !body.password) return fail("auth.error_signup_fields_required");
  if (body.password !== $("signup-pass2").value) return fail("signup.error_mismatch");
  authPost("/signup", body).then(({ response, data }) => {
    if (response.status === 429) return lockFor(response, "signup-error", "signup-submit", "signup.submit");
    if (!response.ok) return authError("signup-error", response, data);
    $("signup-view").reset();
    showCode("verify", data.email, true);
  }).catch((error) => unreachable("signup-error", error));
});

// Şifremi unuttum -> kod -> yeni şifre
$("to-forgot").addEventListener("click", () => showAuth("forgot-view", "forgot-login"));
$("forgot-back").addEventListener("click", () => showLogin());
$("reset-back").addEventListener("click", () => showLogin());
$("forgot-view").addEventListener("submit", (e) => {
  e.preventDefault();
  if ($("forgot-submit").disabled) return;
  authPost("/auth/forgot", { login: $("forgot-login").value.trim() }).then(({ response, data }) => {
    if (response.status === 429) return lockFor(response, "forgot-error", "forgot-submit", "forgot.submit", ["forgot-login"]);
    if (!response.ok) return authError("forgot-error", response, data);
    $("forgot-view").reset();
    setCodeLocked("reset-view", false);
    showAuth("reset-view", "reset-code");
    startResendCountdown("reset-resend");
  }).catch((error) => unreachable("forgot-error", error));
});
$("reset-resend").addEventListener("click", () => resend("reset-resend", null, "reset-error"));
$("reset-view").addEventListener("submit", (e) => {
  e.preventDefault();
  if ($("reset-submit").disabled) return;
  if ($("reset-pass").value !== $("reset-pass2").value) {
    $("reset-error").textContent = t("signup.error_mismatch");
    $("reset-error").hidden = false;
    return;
  }
  authPost("/auth/reset", { code: $("reset-code").value, password: $("reset-pass").value }).then(({ response, data }) => {
    if (!response.ok) {
      if (codeDead(data)) setCodeLocked("reset-view", true);
      else if (data.detail === "code_wrong") { $("reset-code").value = ""; $("reset-code").focus(); }
      return authError("reset-error", response, data);
    }
    $("reset-view").reset();
    showLogin(t("reset.done"));
  }).catch((error) => unreachable("reset-error", error));
});

function showApp(firstSettings) {
  loggedIn = true;
  AUTH_VIEWS.forEach((view) => { $(view).hidden = true; });
  $("app").hidden = false;
  loadAccount();
  loadMachines();
  loadTargets();
  loadChannels();
  loadRules();
  load();
  refreshStatus();
  openEvents();   // canlı haber
  if (firstSettings) {
    currentSettings = firstSettings;
    showTab("settings");
  } else {
    const start = location.hash.slice(1);   // yenilemeden önce açık olan sayfa
    showTab(TABS.includes(start) ? start : "overview");
  }
}

// Avatar için baş harfler: "Balaban Yazılım" -> "BY", "bucolak" -> "B"
function initials(text) {
  return text.trim().split(/\s+/).slice(0, 2).map((w) => w.charAt(0).toLocaleUpperCase(t("app.html_lang"))).join("");
}

function loadAccount() {
  apiJson("/account").then((account) => {
    $("user-company").textContent = account.company || "";
    $("code-commit").textContent = account.commit || "";   // sunucudaki kodun Git commit numarası
    $("user-name").textContent = account.username;
    $("account-company").textContent = account.company || "—";
    $("account-avatar").textContent = initials(account.company || account.username);
    $("account-name").textContent = account.username;
    $("account-email").textContent = account.email || "—";
    $("account-created").textContent = account.created_at ? dateText(account.created_at) : "—";
    $("account-verified").hidden = !account.email_verified;
    $("account-sessions").textContent = t("settings.sessions_count", { sessions: account.sessions, devices: account.trusted_devices });
    renderTotp(account);
    // Dil seçici: API'deki dil dosyaları, her biri kendi dilindeki adıyla
    $("account-language").innerHTML = LANGUAGES.map((l) => `<option value="${esc(l.code)}">${esc(l.name)}</option>`).join("");
    $("account-language").value = account.language;
  }).catch(() => {});
}

// ---- İki adımlı giriş (doğrulama uygulaması) ----
// Açıkken tanınmayan tarayıcıdan girişte e-posta kodu yerine telefondaki uygulamanın kodu sorulur.
// Kurmak, kapatmak ve yeni kurtarma kodu almak şifre onayı ister (fetch sarmalayıcısı şifreyi sorar).
function renderTotp(account) {
  $("totp-on").hidden = !account.totp;
  $("totp-start").hidden = account.totp;
  // Kodlar ekrandayken (az önce açıldı ya da yenilendi) önce "Kaydettim" beklenir: düğmeler o zaman görünür
  $("totp-new-codes").hidden = $("totp-off").hidden = !account.totp || !$("totp-codes").hidden;
  $("totp-left").hidden = !account.totp;
  if (account.totp) $("totp-left").textContent = t("settings.totp_codes_left", { n: account.recovery_left });
}
function totpFail(text) { $("totp-error").textContent = text; $("totp-error").hidden = false; }
function showRecoveryCodes(codes) {
  $("totp-setup").hidden = true;
  $("totp-codes-list").textContent = codes.join("\n");
  $("totp-codes").hidden = false;
  $("totp-new-codes").hidden = $("totp-off").hidden = true;
}
$("totp-start").addEventListener("click", () => {
  fetch(API_URL + "/account/totp/setup", { method: "POST" }).then((response) => response.json().then((data) => {
    if (!response.ok) return;   // şifre onayından vazgeçildi
    $("totp-qr").hidden = !data.qr;
    if (data.qr) { $("totp-qr").src = data.qr; $("totp-qr").alt = t("settings.totp_qr_alt"); }
    $("totp-secret").textContent = data.secret;
    $("totp-code").value = "";
    $("totp-error").hidden = true;
    $("totp-codes").hidden = true;
    $("totp-setup").hidden = false;
    $("totp-start").hidden = true;
    $("totp-code").focus();
  })).catch(() => {});
});
$("totp-cancel").addEventListener("click", () => { $("totp-setup").hidden = true; $("totp-start").hidden = false; });
$("totp-code").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); $("totp-enable").click(); } });
$("totp-enable").addEventListener("click", () => {
  const code = $("totp-code").value.trim();
  if (!code) return totpFail(t("settings.totp_wrong"));
  fetch(API_URL + "/account/totp/enable", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code }) })
    .then((response) => response.json().then((data) => {
      if (!response.ok) {
        if (response.status === 403) return;
        $("totp-code").value = "";
        $("totp-code").focus();
        return totpFail(t(data.detail === "totp_not_started" ? "settings.totp_expired" : "settings.totp_wrong"));
      }
      showRecoveryCodes(data.recovery_codes);
      loadAccount();
    })).catch((error) => totpFail(t("login.unreachable", { error: error.message })));
});
$("totp-codes-copy").addEventListener("click", () => {
  navigator.clipboard.writeText($("totp-codes-list").textContent).then(() => {
    $("totp-codes-copy").textContent = t("common.copied");
    setTimeout(() => { $("totp-codes-copy").textContent = t("common.copy"); }, 1500);
  }).catch(() => {});
});
$("totp-codes-done").addEventListener("click", () => {
  $("totp-codes").hidden = true;
  $("totp-codes-list").textContent = "";
  $("totp-new-codes").hidden = $("totp-off").hidden = $("totp-on").hidden;
});
// Kapatmak ve yeni kurtarma kodu: uygulamanın kodu sorulur (kapatırken kurtarma kodu da geçer)
function askTotpCode(title, text, ok, url, done, note = "") {
  askConfirm({ title, text: note || text, ok, input: "", danger: false }).then((code) => {
    if (code === null) return;
    fetch(API_URL + url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code }) })
      .then((response) => response.json().then((data) => {
        if (response.ok) return done(data);
        if (response.status === 429) return askConfirm({ title, text: t("common.too_many_attempts"), ok: t("common.close"), danger: false });
        if (response.status !== 403) askTotpCode(title, text, ok, url, done, t("settings.totp_wrong"));
      })).catch(() => {});
  });
}
$("totp-off").addEventListener("click", () => askTotpCode(t("settings.totp_off") + "?", t("settings.totp_off_text"),
  t("settings.totp_off"), "/account/totp/disable", () => loadAccount()));
$("totp-new-codes").addEventListener("click", () => askTotpCode(t("settings.totp_new_codes"), t("settings.totp_new_codes_text"),
  t("settings.totp_new_codes"), "/account/totp/recovery-codes", (data) => { showRecoveryCodes(data.recovery_codes); loadAccount(); }));

// Dil değişince hesaba kaydedilir ve panel o dille yeniden açılır
$("account-language").addEventListener("change", () => {
  $("account-language").disabled = true;   // kaydedilip sayfa yeniden açılana kadar
  fetch(API_URL + "/account/language", {
    method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ language: $("account-language").value })
  }).finally(() => location.reload());
});

// Bütün cihazlardan çıkış: bu tarayıcı da çıkış yapar
$("logout-all").addEventListener("click", () => {
  askConfirm({ title: t("settings.logout_all") + "?", text: t("settings.logout_all_confirm"), ok: t("settings.logout_all") })
    .then((yes) => { if (yes) fetch(API_URL + "/account/logout-all", { method: "POST" }).finally(() => location.reload()); });
});

// Kilit kullanıcı adına göre: başka bir kullanıcı adı yazılırsa (örn. yanlış yazılmıştı) düğme açılır
let lockedUser = null;
$("login-user").addEventListener("input", () => {
  if (locks["login-submit"] && $("login-user").value !== lockedUser) {
    unlockButton("login-submit", "login.submit");
    $("login-error").hidden = true;
  } else if (!locks["login-submit"] && lockedUser !== null && $("login-user").value === lockedUser) {
    lockedUser = null;   // süre dolmuş olabilir; API yine engelliyorsa bir sonraki denemede tekrar kilitlenir
  }
});

$("login-view").addEventListener("submit", (e) => {
  e.preventDefault();
  if ($("login-submit").disabled) return;   // geri sayım sürerken Enter ile de gönderilmez
  if ($("login-submit").disabled) return;   // geri sayım sürerken Enter ile de gönderilmez
  // Şifre doğruysa: tarayıcı hatırlanıyorsa panel, değilse e-posta kodu ekranı
  authPost("/login", { username: $("login-user").value, password: $("login-pass").value })
    .then(({ response, data }) => {
      $("login-pass").value = "";
      if (response.status === 401) {
        // Yanlış şifre: kalan deneme hakkı yazılır, şifre kutusu boşalır ve yeniden seçilir
        const left = attemptsLeft(response);
        $("login-error").textContent = left ? t("login.wrong_left", { n: left }) : t("login.wrong");
        $("login-error").hidden = false;
        $("login-pass").focus();
        return;
      }
      if (response.status === 429) {
        // Bu kullanıcı adı bu tarayıcıdan bir süre denenemez: düğme ve şifre kutusu kilitlenir, süre geri sayılır
        lockedUser = $("login-user").value;
        return lockFor(response, "login-error", "login-submit", "login.submit", ["login-pass"], "login.locked");
      }
      if (!response.ok) return authError("login-error", response, data);
      if (data.next === "done") enterApp();
      else showCode(data.next === "verify" ? "verify" : data.next === "totp" ? "totp" : "login", data.email, false);
    })
    .catch((error) => unreachable("login-error", error));
});

$("logout-btn").addEventListener("click", () => {
  fetch(API_URL + "/logout", { method: "POST" }).finally(() => location.reload());
});

// ---- Canlı haber (SSE) ----
// Panel /events adresini açık tutar: sunucu bir makinenin durumu değişince "status", genel bakışta bir şey değişince
// (sorun açıldı/kapandı, yeni olay) "overview" der; panel o zaman sorar (zil: veri yine /status ve /overview'dan gelir).
// Diğer haberler: "logs" (Loglar sayfası açıkken yenilenir), "machines" (makine listesi ve kurulum kodları), "restore"
// ve "path_check" (bekleyen geri yükleme / klasör kontrolü hemen sorar: waitBell).
// Sekme görünmezken (başka sekmeye geçildi, tarayıcı küçültüldü) bağlantı kapanır ve hiç sorulmaz; sekmeye dönülünce
// yeniden açılır ve bir kez sorulur. Bağlantı yoksa (kurulamadı ya da koptu) eskisi gibi düzenli sorulur: durum 3 sn'de,
// genel bakış 10 sn'de bir. Bağlıyken de kaçan bir haber için SAFETY_MS'de bir sorulur. Çevrimiçi kararını API verir
// (makine bağlanınca / kopunca zil gelir), panel "son görülme"den kendisi hesaplamaz.
// Sürüm de zille gelir ("version": bağlanınca bir kez ve sunucudaki panel değişince).
const SAFETY_MS = 300000;
const RETRY_MS = 60000;       // bağlantı kurulamadıysa bu kadar sonra yeniden denenir
let events = null;            // açık EventSource (yoksa null)
let eventsTried = 0;
let sessionProbe = 0;         // hat kopunca oturum en son ne zaman soruldu          // en son ne zaman bağlanmaya çalışıldı
let lastStatusLoad = 0, lastOverviewLoad = 0;
let statusBusy = false, statusAgain = false, overviewBusy = false, overviewAgain = false;
const eventsLive = () => events !== null && events.readyState === EventSource.OPEN;

// Bir haberi bekle: zil gelince ya da ms dolunca biter (hangisi önce olursa)
const bellWaiters = {};   // haber türü -> bekleyenler
function waitBell(kind, ms) {
  return new Promise((resolve) => {
    const list = (bellWaiters[kind] = bellWaiters[kind] || []);
    const done = () => {
      clearTimeout(timer);
      const i = list.indexOf(done);
      if (i >= 0) list.splice(i, 1);
      resolve();
    };
    const timer = setTimeout(done, ms);
    list.push(done);
  });
}
function ringBell(kind) {
  (bellWaiters[kind] || []).slice().forEach((done) => done());
}
function machinesChanged() {
  loadMachines().then(load);
  if (!$("settings-view").hidden && !$("pane-machines").hidden) loadEnroll();
}

// Aynı anda tek istek: sürerken yeni zil gelirse bitince bir kez daha sorulur
function refreshStatus() {
  lastStatusLoad = Date.now();
  if (statusBusy) { statusAgain = true; return; }
  statusBusy = true;
  loadStatus().finally(() => {
    statusBusy = false;
    if (statusAgain) { statusAgain = false; refreshStatus(); }
  });
}
// Zilleri topla: yedek sürerken her makine 5 sn'de bir ilerleme zili çaldırır. Panel her zilde hemen sormaz,
// BELL_GAP_MS içinde gelen zilleri birleştirip tek istek atar: değişen makineler birlikte sorulur, çok fazlaysa hepsi.
const BELL_GAP_MS = 2000;      // durum zilleri en fazla bu kadar sürede bir sorulur
const OVERVIEW_GAP_MS = 5000;  // genel bakış (son 14 gün) en fazla bu kadar sürede bir sorulur
const MANY_MACHINES = 50;      // bundan fazla makine değiştiyse tek tek değil, hepsi sorulur
const changedMachines = new Set();
let machineTimer = null, lastMachineLoad = 0, machineBusy = false;
function refreshMachineStatus(id) {
  changedMachines.add(id);
  if (machineTimer || machineBusy) return;   // zaten sırada: o istekte o da sorulur
  machineTimer = setTimeout(flushMachines, Math.max(0, lastMachineLoad + BELL_GAP_MS - Date.now()));
}
function flushMachines() {
  machineTimer = null;
  const ids = [...changedMachines];
  changedMachines.clear();
  if (!ids.length) return;
  lastMachineLoad = Date.now();
  if (ids.length > MANY_MACHINES) { refreshStatus(); return; }
  machineBusy = true;
  loadMachineStatus(ids).finally(() => {
    machineBusy = false;
    if (changedMachines.size) refreshMachineStatus([...changedMachines][0]);   // beklerken gelenler
  });
}
let overviewTimer = null;
function overviewBell() {
  if (overviewTimer) return;
  overviewTimer = setTimeout(() => { overviewTimer = null; refreshOverview(); },
                             Math.max(0, lastOverviewLoad + OVERVIEW_GAP_MS - Date.now()));
}
function refreshOverview() {
  lastOverviewLoad = Date.now();
  if (overviewBusy) { overviewAgain = true; return; }
  overviewBusy = true;
  loadOverview().finally(() => {
    overviewBusy = false;
    if (overviewAgain) { overviewAgain = false; refreshOverview(); }
  });
}
function openEvents() {
  if (events || !loggedIn || document.hidden) return;
  eventsTried = Date.now();
  events = new EventSource(API_URL + "/events");
  events.addEventListener("open", () => {   // bağlanınca: arada kaçanlar
    refreshStatus();
    refreshOverview();
    if (!$("logs-view").hidden) loadLogs();
  });
  events.addEventListener("version", (e) => {
    try { gotPanelVersion(JSON.parse(e.data).version); } catch (err) { /* bozuk haber: sigorta */ }
  });
  events.addEventListener("status", (e) => {
    let id = null;
    try { id = JSON.parse(e.data).machine_id; } catch (err) { id = null; }
    if (id) refreshMachineStatus(id);   // tek makine değişti: sadece o sorulur
    else refreshStatus();
  });
  events.addEventListener("overview", overviewBell);   // en fazla OVERVIEW_GAP_MS'de bir
  events.addEventListener("logs", () => { if (!$("logs-view").hidden) loadNewLogs(); });   // sadece yeni satırlar
  events.addEventListener("machines", machinesChanged);
  events.addEventListener("restore", () => ringBell("restore"));
  events.addEventListener("path_check", () => ringBell("path_check"));
  // Tarayıcı kopan bağlantıya kendisi yeniden bağlanır; vazgeçtiyse (CLOSED: giriş yok, adres yok) bırakılır,
  // bir süre sonra yeniden denenir
  // Sunucu hattı oturum kapandığı için de kesebilir (başka sekmede çıkış, şifre değişti): o zaman hemen bir kez
  // /me sorulur, 401 gelirse fetch sarmalayıcısı giriş ekranını açar. Ağ kopukluğunda 10 sn'de birden sık sorulmaz.
  events.addEventListener("error", () => {
    if (events && events.readyState === EventSource.CLOSED) events = null;
    if (Date.now() - sessionProbe < 10000) return;
    sessionProbe = Date.now();
    fetch(API_URL + "/me").catch(() => {});
  });
}
function closeEvents() {
  if (events) { events.close(); events = null; }
}
document.addEventListener("visibilitychange", () => { if (document.hidden) closeEvents(); else openEvents(); });
setInterval(() => {
  if (!loggedIn || document.hidden) return;
  if (!events && Date.now() - eventsTried >= RETRY_MS) openEvents();
  const live = eventsLive();
  if (Date.now() - lastStatusLoad >= (live ? SAFETY_MS : 3000)) refreshStatus();
  if (Date.now() - lastOverviewLoad >= (live ? SAFETY_MS : 10000)) refreshOverview();
}, 1000);

// Açılışta: önce giriş yapılmış mı ve hangi dil (hesabın dili; giriş yoksa varsayılan dil) sorulur,
// o dilin yazıları alınıp yerleştirilir; sonra giriş yapılmışsa panel, yapılmamışsa giriş ekranı
let LANGUAGE = null;   // yazıları yüklü dil
let LANGUAGES = [];    // seçici için bütün diller [{code, name}] (API'deki dil dosyaları)
function start() {
  fetch(API_URL + "/me")
    .then((response) => response.json())
    .catch(() => ({ logged_in: false }))
    .then((me) => fetch(API_URL + "/lang" + (me.language ? "?code=" + encodeURIComponent(me.language) : ""))
      .then((response) => response.json())
      .then((data) => { TEXTS = data.texts; LANGUAGE = data.language; LANGUAGES = data.languages || []; })
      .catch(() => {})   // dil dosyası alınamazsa ekranda anahtarlar görünür
      .then(() => {
        applyTexts();
        renderDays();
        updateScheduleFields();
        render();
        if (me.logged_in) showApp();
        else showLogin();
      }));
}
start();

// Sunucudaki panel güncellenince açık sekmede şerit çıkar: "Panelin yeni sürümü var. [Yenile]". Sürüm SSE ile gelir
// (bağlanınca ve değişince); bağlantı yoksa eskisi gibi dakikada bir ve sekmeye dönülünce sorulur.
let panelVersion = null;
function gotPanelVersion(version) {
  if (!version) return;
  if (panelVersion === null) panelVersion = version;
  else if (version !== panelVersion) $("update-bar").hidden = false;
}
function checkPanelVersion() {
  if (eventsLive()) return;
  fetch(API_URL + "/panel-version", { cache: "no-store" })
    .then((response) => response.json())
    .then((data) => gotPanelVersion(data.version))
    .catch(() => {});
}
setInterval(() => { if (!document.hidden) checkPanelVersion(); }, 60000);   // gizli sekmede ve SSE bağlıyken sorulmaz
document.addEventListener("visibilitychange", () => { if (!document.hidden) checkPanelVersion(); });
$("update-reload").addEventListener("click", () => location.reload());

// Giriş yapılınca: hesabın dili ekrandaki dilden farklıysa sayfa o dille yeniden açılır
function enterApp(firstSettings) {
  fetch(API_URL + "/me").then((response) => response.json()).then((me) => {
    if (me.language && me.language !== LANGUAGE) location.reload();
    else showApp(firstSettings);
  }).catch(() => showApp(firstSettings));
}

// ---- Genel bakış ----
// Veriler: makineler (machines), durumlar (statuses, 3 sn'de bir), işler (jobs) ve /overview
// (açık sorunlar, son 14 günün çalışmaları, son olaylar). Saatler API'nin saatine göre hesaplanır.
let overview = null;
let clockOffset = 0;     // API saati - tarayıcı saati (ms)
const pad = (n) => String(n).padStart(2, "0");
const dayKey = (d) => d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
const apiNow = () => new Date(Date.now() + clockOffset);
const jobKey = (j) => j.source + " -> " + j.target;
const monthName = (i) => t("months")[i];      // 0 = ocak
const weekdayName = (i) => t("weekdays")[i];  // 0 = pazar (Date.getDay sırası)

function loadOverview() {
  return apiJson("/overview")
    .then((data) => {
      overview = data;
      clockOffset = new Date(data.now) - Date.now();
      $("ov-error").hidden = true;
      renderOverview();
      renderMachineDrawer();
    })
    .catch((error) => {
      $("ov-error").textContent = t("overview.load_failed", { error: error.message });
      $("ov-error").hidden = false;
    });
}
// Genel bakış (açık sorun sayısı her sekmedeki rozette görünür) canlı haberle yenilenir (yukarıda: refreshOverview).
// Makineler sayfası açıkken: bekleyen kodlar ve yeni eklenen makineler (canlı haber varken "machines" gelince; yoksa
// 10 saniyede bir)
setInterval(() => {
  if (!loggedIn || document.hidden || eventsLive()) return;
  if (!$("settings-view").hidden && !$("pane-machines").hidden) { loadEnroll(); loadMachines(); }
}, 10000);

// ---- Silinme izleme ----
// Bulut hedeflerindeki yedekler panelin dışından silinirse "backups_deleted" sorunu açılır (tek bildirim). Satırdaki
// sayı canlı artar; son 2 dakikada silinme olduysa kırmızı nokta yanıp söner ("silme devam ediyor"). Kutunun
// başlığında izleyicinin durumu: "Canlı izleniyor · son kontrol 4 sn önce" (izleyici 3 dakikadır haber vermediyse uyarı).
const DELETE_ONGOING = 120;   // saniye
const WATCH_STALE = 180;
const secondsSince = (time) => Math.max(0, Math.round((apiNow() - new Date(time)) / 1000));
function deletionOngoing(p) { return p.params.last_at && secondsSince(p.params.last_at) < DELETE_ONGOING; }
// Sayı arttığında yeni sayı aşağıdan kayarak gelir (bir önceki sayı burada tutulur)
const lastDeletedCount = {};
function deletionRow(p) {
  const ongoing = deletionOngoing(p);
  const key = p.machine_id + "/" + p.job_id;
  const count = Number(p.params.count || 0);
  const grew = key in lastDeletedCount && count > lastDeletedCount[key];
  lastDeletedCount[key] = count;
  const last = p.params.last_at;
  const tip = p.params.last_path ? t("problem.backups_deleted.last_path", { path: p.params.last_path }) : "";
  return `
      <div class="prob deleted" title="${esc(tip)}">
        <i class="dot ${ongoing ? "pulse" : "bad"}"></i>
        <div><b>${esc(t("problem.backups_deleted.title"))}</b>
          <div class="del-live"><span class="n${ongoing ? " live" : ""}${grew ? " grew" : ""}">${esc(String(count))}</span>${esc(t("problem.backups_deleted.files"))}${last
            ? ` · <span data-since="${esc(last)}" data-text="problem.backups_deleted.last">${esc(t("problem.backups_deleted.last", { ago: agoText(new Date(last)) }))}</span>` : ""}</div>
          <span>${esc(p.machine_name)} · ${esc(p.job)}</span></div>
        <small>${watchBadge(p) || esc(durationText(apiNow() - new Date(p.opened_at)))}</small>
        <span class="acts">
          <button class="edit ack" type="button" data-machine="${esc(p.machine_id)}" data-job="${p.job_id}">${esc(t("problem.backups_deleted.ack"))}</button>
          ${p.job_id ? `<button class="edit go" type="button" data-job="${p.job_id}">${esc(t("overview.go_to_job"))}</button>` : ""}
        </span>
      </div>`;
}
// Satırdaki izleme etiketi: o bulut canlı izleniyor mu?
function watchBadge(p) {
  const kind = p.params.type;
  const badge = (cls, text, tip) => `<em class="watch${cls}" title="${esc(tip)}"><i class="dot"></i>${esc(t(text))}</em>`;
  const checked = (at) => at ? " · " + t("overview.watch_checked", { ago: agoText(new Date(at)) }) : "";
  if (p.watch) {
    // Yerel hedef: makinedeki servis izler (live: anlık, periodic: ağ klasörü, düzenli kontrol)
    const w = p.watch;
    if (w.mode === "live") return badge("", "overview.watch_live", t("overview.watch_local_tip") + checked(w.checked_at));
    if (w.mode === "periodic") return badge(" periodic", "overview.watch_periodic", t("overview.watch_periodic_tip") + checked(w.checked_at));
    if (w.mode === "unreachable") return badge(" warn", "overview.watch_unreachable", t("overview.watch_local_tip"));
    return badge(" warn", "overview.watch_down", t("overview.watch_local_tip"));
  }
  const w = ((overview && overview.watch) || []).find((x) => x.kind === kind);
  if (!w) return "";
  const down = w.status !== "ok" || !w.checked_at || secondsSince(w.checked_at) > WATCH_STALE;
  return badge(down ? " warn" : "", down ? "overview.watch_down" : "overview.watch_live", t("target." + kind + ".label") + checked(w.checked_at));
}
// "X sn önce" yazıları her saniye güncellenir (sayfa yeniden çizilmeden)
function tickSince() {
  document.querySelectorAll("[data-since]").forEach((el) => {
    el.textContent = t(el.dataset.text, { ago: agoText(new Date(el.dataset.since)) });
  });
}
setInterval(tickSince, 1000);
// Silme sürerken: canlı haber yoksa genel bakış 3 saniyede bir yenilenir
setInterval(() => {
  // (canlı haber varken silinme sayısı değişince sunucu "overview" der; yoksa silme sürerken 3 saniyede bir)
  if (loggedIn && !document.hidden && !eventsLive() && overview
      && overview.problems.some((p) => p.kind === "backups_deleted" && deletionOngoing(p))) loadOverview();
}, 3000);
function acknowledgeDeletions(button) {
  askConfirm({ title: t("problem.backups_deleted.ack_title"), text: t("problem.backups_deleted.ack_text"),
    ok: t("problem.backups_deleted.ack"), danger: false })
    .then((ok) => {
      if (!ok) return;
      fetch(API_URL + "/problems/backups-deleted/ack", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ machine_id: button.dataset.machine, job_id: Number(button.dataset.job) }) })
        .then((response) => { if (response.ok) loadOverview(); }).catch(() => {});
    });
}

// Sayıdan sonra gelen iyelik eki ("3'ü", "5'i", "2'si"). Ekler dil dosyasındaki "number.suffix" bilgisinden;
// dilde böyle bir ek yoksa (bilgi yoksa) sayı olduğu gibi döner.
function possessive(n) {
  const sx = TEXTS["number.suffix"];
  if (!sx) return String(n);
  let suffix;
  if (n === 0) suffix = sx.zero;
  else if (n % 10) suffix = sx.units[n % 10];
  else if (n % 100) suffix = sx.tens[(n % 100) / 10];
  else suffix = n % 1000 ? sx.hundred : sx.thousand;
  return t("number.suffix_format", { n, suffix });
}

function agoText(date) {
  const s = Math.max(0, Math.round((apiNow() - date) / 1000));
  if (s < 60) return t("time.ago_sec", { n: s });
  if (s < 3600) return t("time.ago_min", { n: Math.floor(s / 60) });
  if (s < 86400) return t("time.ago_hour", { n: Math.floor(s / 3600) });
  return t("time.ago_day", { n: Math.floor(s / 86400) });
}

function durationText(ms) {
  const m = Math.max(1, Math.round(ms / 60000));
  if (m < 60) return t("time.min", { n: m });
  if (m < 1440) return [t("time.hour", { n: Math.floor(m / 60) }), m % 60 ? t("time.min", { n: m % 60 }) : ""].filter(Boolean).join(" ");
  return [t("time.day", { n: Math.floor(m / 1440) }), Math.floor(m / 60) % 24 ? t("time.hour", { n: Math.floor(m / 60) % 24 }) : ""].filter(Boolean).join(" ");
}

function clockText(date) {
  const now = apiNow();
  const tomorrow = new Date(now); tomorrow.setDate(now.getDate() + 1);
  const hm = pad(date.getHours()) + ":" + pad(date.getMinutes());
  if (dayKey(date) === dayKey(now)) return t("time.today_at", { time: hm });
  if (dayKey(date) === dayKey(tomorrow)) return t("time.tomorrow_at", { time: hm });
  return t("time.day_at", { day: dayLabel((date.getDay() + 6) % 7), time: hm });
}

// İşin bir sonraki çalışma zamanı (servisin zamanlama kuralıyla aynı). Zamanı geçmiş ama çalışmamışsa: şimdi
function nextRun(schedule, lastRunIso) {
  const now = apiNow();
  const lastRun = lastRunIso ? new Date(lastRunIso) : null;
  if (schedule.type === "interval") {
    if (!lastRun) return now;
    const next = new Date(lastRun.getTime() + schedule.minutes * 60000);
    return next < now ? now : next;
  }
  const [h, m] = schedule.time.split(":").map(Number);
  for (let back = 0; back < 8; back++) {
    const day = new Date(now); day.setDate(now.getDate() + back); day.setHours(h, m, 0, 0);
    if (schedule.type === "weekly" && !schedule.days.includes(DAYS[(day.getDay() + 6) % 7])) continue;
    if (day > now) return day;
    if (!lastRun || dayKey(lastRun) !== dayKey(day)) return now;   // bugünün saati geçmiş, bugün çalışmamış
  }
  return null;
}

function nextRunText(schedule, lastRunIso) {
  const next = nextRun(schedule, lastRunIso);
  if (!next) return "—";
  return next - apiNow() < 60000 ? t("time.now") : clockText(next);
}

function machineState(id) {
  const row = statuses[id];
  const seen = row ? new Date(row.updated_at) : null;
  // Servis makinede durdurulduysa makine her yerde "Servis durduruldu" görünür (son haber yeni olsa bile çevrimiçi değil)
  const stopped = Boolean(row && row.stopped);
  const online = !stopped && Boolean(row && row.online);   // API söyler (WebSocket bağlı ya da yeni HTTP haberi)
  const offlineProblem = overview && overview.problems.some((p) => p.machine_id === id && p.kind === "offline");
  const running = row && online && row.status.jobs.some((j) => j.state === "running");
  // Bilgisayar normal kapatıldı (servis kapanırken haber verdi): "offline" yerine "shut down"
  const shutdown = !online && row && row.shutdown_at ? row.shutdown_at : null;
  return { row, seen, online, stopped, offlineProblem, running, shutdown };
}

// Çevrimiçi değilken yazan kelime: servis durdurulduysa "service stopped", normal kapatıldıysa "shut down", değilse "offline"
function offlineWord(st) {
  if (st.stopped) return t("machines.stopped");
  return st.shutdown ? t("overview.shut_down") : t("overview.offline");
}

// Makinenin işletim sistemi ve servisin sürümü (servis durumla gönderir): "Windows 11 Pro 24H2 · v1.0.0"
function systemLine(id) {
  const s = statuses[id] && statuses[id].status;
  if (!s) return "";
  // Güncellenemediyse (eski sürüme dönüldü, kurulamadı): "v1.2.0 kurulamadı"; değilse hazır sürüm: "v1.2.0 hazır"
  const failed = statuses[id].update_failed;
  const update = updateFor(id);
  const manual = manualUpdateFor(id);
  const note = statuses[id].updating ? t("overview.updating", { version: statuses[id].updating })
    : failed && failed !== s.version ? t("machines.update_failed", { version: failed })
    : update ? t("machines.update_available", { version: update })
    : manual ? t("machines.update_manual", { version: manual }) : updatedNote(id);
  return [s.system || s.os, s.version ? "v" + s.version : "", note].filter(Boolean).join(" · ");
}

// Sayıya göre tekil/çoğul yazı: dil dosyasında "<anahtar>_one" varsa n = 1 için o kullanılır
const countText = (key, n) => t(n === 1 && (key + "_one") in TEXTS ? key + "_one" : key, { n });

// Küçük çizgi ikonlar (genel bakış)
const ICONS = {
  machine: '<rect x="3" y="4" width="18" height="12" rx="2" fill="none" stroke="currentColor" stroke-width="2"/><path d="M8 20h8M12 16v4" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
  job: '<rect x="3.5" y="4.5" width="17" height="16" rx="2" fill="none" stroke="currentColor" stroke-width="2"/><path d="M3.5 9.5h17M8 2.5v4M16 2.5v4" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
  warn: '<path d="M12 3 2 20h20z" fill="currentColor"/><path d="M12 9v5M12 16.5v.5" stroke="#fff" stroke-width="2" stroke-linecap="round"/>',
  ok: '<circle cx="12" cy="12" r="10" fill="currentColor"/><path d="m7.5 12.5 3 3 6-6.5" fill="none" stroke="#fff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>',
  bad: '<circle cx="12" cy="12" r="10" fill="currentColor"/><path d="m8.5 8.5 7 7M15.5 8.5l-7 7" stroke="#fff" stroke-width="2.2" stroke-linecap="round"/>',
  info: '<circle cx="12" cy="12" r="10" fill="currentColor"/><path d="M12 11v6M12 7.5v.5" stroke="#fff" stroke-width="2.2" stroke-linecap="round"/>',
};
const icon = (name, cls = "") => `<svg class="ic ${cls}" width="18" height="18" viewBox="0 0 24 24" aria-hidden="true">${ICONS[name]}</svg>`;

// İşin kısa adı: kaynak klasörün son parçası ("C:\\Users\\a\\Belgeler" -> "Belgeler")
const jobName = (j) => j.source.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || j.source;

function renderOverview() {
  if (!overview) return;
  // Soldaki menüdeki rozet: açık sorun sayısı
  $("tab-badge").textContent = overview.problems.length;
  $("tab-badge").hidden = !overview.problems.length;
  if ($("overview-view").hidden) return;
  const ids = Object.keys(machines).sort((a, b) => machines[a].localeCompare(machines[b]));
  const today = dayKey(apiNow());

  // Sayfa açıklaması: bugünün çalışmaları
  const todayRuns = overview.runs.filter((r) => r.finished.slice(0, 10) === today);
  const runningCount = ids.reduce((n, id) => n + (machineState(id).online && statuses[id]
    ? statuses[id].status.jobs.filter((j) => j.state === "running").length : 0), 0);
  $("page-desc").textContent = ids.length
    ? t("overview.summary_today", { total: todayRuns.length + runningCount, ok: todayRuns.filter((r) => !r.failed).length,
      failed: todayRuns.filter((r) => r.failed).length, running: runningCount })
    : t("overview.summary_empty");

  // Özet satırı: makine, çevrimiçi, iş, sorun sayıları
  const online = ids.filter((id) => machineState(id).online).length;
  const problems = overview.problems.length;
  // Her biri tıklanabilir: gidilen yerde neye bakılacağı kısa süre vurgulanır
  $("ov-summary").innerHTML = `
    <button type="button" data-sum="machines">${icon("machine")}${esc(countText("overview.sum_machines", ids.length))}</button>
    <button type="button" data-sum="online"><i class="dot ${online ? "" : "off"}"></i>${esc(countText("overview.sum_online", online))}</button>
    <button type="button" data-sum="jobs">${icon("job")}${esc(countText("overview.sum_jobs", jobs.length))}</button>
    <button type="button" data-sum="issues" class="${problems ? "bad" : "good"}">${problems ? icon("warn") + esc(countText("overview.sum_issues", problems))
      : icon("ok") + esc(t("overview.sum_no_issues"))}</button>`;
  // Sorun varken sorunlar kutusu kırmızı tonlu (yokken normal)
  $("ov-problems").closest(".box").classList.toggle("alert", problems > 0);

  // Sorunlar (hata veren işler ve sessiz hatalar: çalışmayan, uzun süredir başarılı olmayan işler, ulaşılamayan makineler)
  $("ov-prob-note").textContent = problems ? t("overview.problems_note") : "";
  
  $("ov-problems").innerHTML = problems
    ? overview.problems.map((p) => p.kind === "backups_deleted" ? deletionRow(p) : `
      <div class="prob">
        ${icon(WARN_PROBLEMS.includes(p.kind) ? "warn" : "bad", WARN_PROBLEMS.includes(p.kind) ? "warn" : "bad")}
        <div><b>${esc(p.machine_name)} · ${esc(t("problem." + p.kind + ".title"))}</b>
          <span>${esc([p.job, problemDetail(p.kind, p.params)].filter(Boolean).join(" · "))}</span></div>
        <small>${esc(durationText(apiNow() - new Date(p.opened_at)))}</small>
        ${p.job_id ? `<button class="edit go" type="button" data-job="${p.job_id}">${esc(t("overview.go_to_job"))}</button>` : ""}
      </div>`).join("")
    : `<div class="empty ok-empty">${icon("ok", "good")}${esc(t("overview.problems_empty"))}</div>`;

  // Makineler: durum ve son iş
  $("ov-machines").innerHTML = ids.length
    ? ids.map((id) => {
        const st = machineState(id);
        const active = st.running ? st.row.status.active.length : 0;
        let state = t("overview.online"), cls = "on";
        if (st.stopped) { state = t("machines.stopped").toLocaleLowerCase(t("app.html_lang")); cls = "bad"; }   // diğerleri gibi küçük harf
        else if (st.offlineProblem) { state = t("overview.unreachable"); cls = "bad"; }
        else if (!st.online && statuses[id] && statuses[id].updating) { state = t("overview.state_updating"); cls = "run"; }   // kurulum servisi kısa süre durdurur
        else if (!st.online) { state = offlineWord(st); cls = "off"; }
        else if (active) { state = t("overview.copying", { n: active }); cls = "run"; }
        return `<div class="mach">
          ${icon("machine", "m-ic")}
          <div class="nm"><b>${esc(machines[id])}${statuses[id] && statuses[id].status.version
            ? ` <small class="ver">v${esc(statuses[id].status.version)}</small>` : ""}${versionNote(id)
            ? ` <small class="ver warn">${esc(versionNote(id))}</small>` : updatedNote(id)
            ? ` <small class="ver good">${esc(updatedNote(id))}</small>` : ""}</b><span>${esc(lastJobText(id))}</span></div>
          <span class="st ${cls}"><i class="dot"></i>${esc(state)}</span>
        </div>`;
      }).join("")
    : `<div class="empty">${th("overview.machines_empty", { button: `<b>${esc(t("overview.add_machine"))}</b>` })}</div>`;

  renderChart(today);
  renderEvents();
}

// Makinenin son işi: "Belgeler · sürüyor" ya da "Belgeler · başarılı · 2 sa önce"; hiç çalışmadıysa "Henüz yedek yok"
function lastJobText(id) {
  const st = machineState(id);
  const running = st.online && statuses[id] && statuses[id].status.jobs.find((j) => j.state === "running");
  const job = running && jobs.find((j) => j.id === running.id);
  if (job) return [jobName(job), t("overview.legend_running")].join(" · ");
  const runs = overview.runs.filter((r) => r.machine_id === id);
  const last = runs[runs.length - 1];
  const lastJob = last && jobs.find((j) => j.id === last.job_id);
  if (!last) return t("overview.no_runs");
  return [lastJob ? jobName(lastJob) : "", t(last.failed ? "overview.legend_failed" : "overview.legend_ok"),
    agoText(new Date(last.finished))].filter(Boolean).join(" · ");
}

// Son 14 günün çalışmaları: her gün için başarılı ve hatalı çalışma sayısı (üst üste sütun)
function renderChart(today) {
  if (!jobs.length) { $("ov-chart").innerHTML = `<div class="empty">${th("overview.runs_empty", { button: `<b>${esc(t("overview.add_job"))}</b>` })}</div>`; return; }
  const days = [...Array(14)].map((_, i) => { const x = new Date(apiNow()); x.setDate(x.getDate() - 13 + i); return dayKey(x); });
  const counts = days.map((k) => {
    const dayRuns = overview.runs.filter((r) => r.finished.slice(0, 10) === k);
    return { k, ok: dayRuns.filter((r) => !r.failed).length, bad: dayRuns.filter((r) => r.failed).length };
  });
  const max = Math.max(4, ...counts.map((c) => c.ok + c.bad));
  const top = Math.ceil(max / 4) * 4;   // eksen: 0, 1/2, tepe
  const bars = counts.map((c) => {
    const d = new Date(c.k + "T00:00:00");
    const title = t("overview.chart_title", { date: t("date.day_month", { day: d.getDate(), month: monthName(d.getMonth()) }), ok: c.ok, failed: c.bad });
    return `<div class="col${c.k === today ? " today" : ""}" title="${esc(title)}">
      <div class="stack"><i class="b" style="height:${c.bad / top * 100}%"></i><i class="g" style="height:${c.ok / top * 100}%"></i></div>
      <span>${d.getDate()}</span></div>`;
  }).join("");
  $("ov-chart").innerHTML = `
    <div class="chart">
      <div class="axis"><span>${top}</span><span>${top / 2}</span><span>0</span></div>
      <div class="bars">${bars}</div>
    </div>
    <div class="legend"><span><i class="lg ok"></i>${esc(t("overview.legend_ok"))}</span><span><i class="lg bad"></i>${esc(t("overview.legend_failed"))}</span></div>`;
}

const EVENT_BAD = new Set(["problem", "run_failed", "run_incomplete", "service_crashed", "service_power_loss"]);
const EVENT_GOOD = new Set(["resolved", "run_ok"]);

// Sorunun kısa açıklaması: dil dosyasındaki "problem.<tür>.detail" yazısı (varsa) + hatanın kendisi (varsa)
function problemDetail(kind, params) {
  const values = { ...params };
  for (const name of ["due", "last_seen", "requested"]) if (values[name]) values[name] = dateTimeText(new Date(values[name]));
  const key = "problem." + kind + ".detail";
  return [key in TEXTS ? t(key, values) : "", capitalize(errorText(params.error))].filter(Boolean).join(" · ");
}

// Olayın cümlesi: sorun açıldı / düzeldi ise sorunun başlığı, değilse "event.<tür>"
function eventText(e) {
  if (e.kind === "problem") return t("problem." + e.params.problem + ".title");
  if (e.kind === "resolved") return t("problem." + e.params.problem + ".resolved");
  return t("event." + e.kind, e.params);
}

// Olayın altındaki açıklama
function eventDetail(e) {
  if (e.kind === "problem") return e.job || problemDetail(e.params.problem, e.params);
  if (e.kind === "resolved") return [e.job, t("event.problem_duration", { duration: problemDuration(e.params.seconds) })].filter(Boolean).join(" · ");
  if (e.kind === "restore") return e.params.path;
  return e.job;
}

// Sorunun ne kadar sürdüğü: "3 saat 51 dakika", "2 gün 4 saat", "1 dakikadan az"
function problemDuration(seconds) {
  let minutes = Math.floor(seconds / 60);
  const days = Math.floor(minutes / 1440); minutes %= 1440;
  const hours = Math.floor(minutes / 60); minutes %= 60;
  const parts = [days ? t("duration.day", { n: days }) : "", hours ? t("duration.hour", { n: hours }) : "",
    minutes && !days ? t("duration.minute", { n: minutes }) : ""].filter(Boolean);
  return parts.join(" ") || t("duration.less_than_minute");
}

// Tarih ve saat: "23.11.2026 14:05"
function dateTimeText(d) {
  return t("date.datetime", { day: pad(d.getDate()), month: pad(d.getMonth() + 1), year: d.getFullYear(),
    time: pad(d.getHours()) + ":" + pad(d.getMinutes()) });
}
// Son 14 günün olayları (en yeni en üstte; kutu kendi içinde kayar)
function renderEvents() {
  $("ov-events").innerHTML = overview.events.length
    ? overview.events.map((e) => {
        const kind = EVENT_BAD.has(e.kind) ? "bad" : EVENT_GOOD.has(e.kind) ? "ok" : "info";
        return `<div class="ev">
          ${icon(kind, kind)}
          <div><b>${esc(eventText(e))}</b><span>${esc([e.machine_name, eventDetail(e)].filter(Boolean).join(" · "))}</span></div>
          <time title="${esc(dateTimeText(new Date(e.time)))}">${esc(agoText(new Date(e.time)))}</time>
        </div>`;
      }).join("")
    : `<div class="empty">${esc(t("overview.events_empty"))}</div>`;
}

// Vurgu: gidilen sayfada tıklanan şeyin nerede olduğu belli olsun (kısa süre yanıp söner)
function flash(el) {
  if (!el) return;
  el.classList.remove("flash");
  void el.offsetWidth;   // animasyon tekrar başlasın
  el.classList.add("flash");
  el.scrollIntoView({ block: "nearest", behavior: "smooth" });   // görünüyorsa sayfa kaymaz
  setTimeout(() => el.classList.remove("flash"), 1200);
}
// Makineler listesinde vurgulanan satırlar (liste birkaç saniyede bir yeniden çizildiği için durum burada)
let flashRows = { ids: [], until: 0 };

$("ov-summary").addEventListener("click", (e) => {
  const button = e.target.closest("[data-sum]");
  if (!button) return;
  const what = button.dataset.sum;
  if (what === "machines" || what === "online") {
    currentSettings = "machines";
    showTab("settings");
    if (what === "online") {
      // Çevrimiçi makinelerin satırları vurgulanır
      flashRows = { ids: Object.keys(machines).filter((id) => machineState(id).online), until: Date.now() + 1100 };
      renderMachines();
      setTimeout(renderMachines, 1200);
      const first = document.querySelector(".mrow.flash");
      if (first) first.scrollIntoView({ block: "center", behavior: "smooth" });
    } else {
      flash($("machine-list").closest(".box"));
    }
  } else if (what === "jobs") {
    showTab("jobs");
    ["job-machine", "job-state", "job-search"].forEach((id) => { $(id).value = ""; });
    render();
    flash($("list"));
  } else {
    flash($("ov-problems").closest(".box"));   // sorunlar aynı sayfada
  }
});

$("ov-all-machines").addEventListener("click", () => { currentSettings = "machines"; showTab("settings"); });
$("ov-add-machine").addEventListener("click", () => { currentSettings = "machines"; showTab("settings"); });
$("ov-problems").addEventListener("click", (e) => {
  const ack = e.target.closest(".ack");
  if (ack) { acknowledgeDeletions(ack); return; }
  const btn = e.target.closest(".go");
  if (btn) goToJob(Number(btn.dataset.job));
});
$("ov-add-job").addEventListener("click", () => { showTab("jobs"); openForm(true); });