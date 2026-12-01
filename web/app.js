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
}

const $ = (id) => document.getElementById(id);
const form = $("job-form");
const addBtn = $("add-btn");

let jobs = [];
let machines = {};      // makine id'si -> makine adı (API'ye kayıtlı makineler)
let machineList = [];   // makineler API'den geldiği sırayla: {id, name, created_at, state, ...} (kaldırılmışlar dahil)
let removedNames = {};  // kaldırılmış makinelerin adları (eski kayıtlarda id yerine ad görünsün)
let statuses = {};      // makine id'si -> makinenin API'ye son gönderdiği durum
let targetTypes = {};   // hedef türleri (API'deki targets.json): tür -> ad, alan yazısı, örnek yol
let editIndex = null;   // düzenlenen işin sırası; yeni iş eklenirken null
let channels = [];      // hesabın bildirim kanalları (bildirim sisteminden, API üzerinden): {id, type, address}
let channelsLoaded = false;   // kanallar alınamadıysa formdaki seçim kaydedilmez, işin eski kanalları korunur
let channelsError = "";
let channelTypes = [];  // bildirim sisteminde açık kanal türleri
let editChannel = null; // düzenlenen kanalın id'si; yeni kanal eklenirken null

// İşleri API'den al
function load() {
  fetch(API_URL + "/jobs")
    .then((response) => {
      if (!response.ok) throw new Error(t("error.http", { status: response.status }));
      return response.json();
    })
    .then((data) => { jobs = data; render(); renderChannels(); renderMachines(); })
    .catch((error) => showApiError(t("jobs.load_failed", { error: error.message })));
}

// Kayıtlı makineleri API'den al; formdaki makine listesini yenile
function loadMachines() {
  return fetch(API_URL + "/machines")
    .then((response) => {
      if (!response.ok) throw new Error(t("error.http", { status: response.status }));
      return response.json();
    })
    .then((data) => {
      // machines: makinede hâlâ kurulu olanlar (active / removal_pending); listelerde ve filtrelerde bunlar görünür
      machines = {};
      removedNames = {};
      machineList = data;
      data.forEach((m) => { if (m.state === "removed") removedNames[m.id] = m.name; else machines[m.id] = m.name; });
      // Yeni iş sadece çalışan (kaldırılması istenmemiş) makineye eklenebilir
      const select = $("machine");
      const current = select.value;
      select.innerHTML = `<option value="">${esc(t("common.pick_machine"))}</option>` +
        data.filter((m) => m.state === "active").map((m) => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join("");
      select.value = current in machines ? current : "";
      updateJobMachines();
      render();
      renderMachines();
    })
    .catch((error) => showApiError(t("machines.load_failed", { error: error.message })));
}

// Ekranda makinenin id'si yerine adı görünür (adı bilinmiyorsa id)
function machineName(id) {
  return machines[id] || removedNames[id] || id;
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
      if (!response.ok) throw new Error(t("error.http", { status: response.status }));
      $("api-error").hidden = true;
    })
    .catch((error) => showApiError(t("jobs.save_failed", { error: error.message })))
    .finally(load);
}

// Makinelerin durumunu API'den al (birkaç saniyede bir)
function loadStatus() {
  fetch(API_URL + "/status")
    .then((response) => {
      if (!response.ok) throw new Error(t("error.http", { status: response.status }));
      return response.json();
    })
    .then((data) => {
      statuses = {};
      data.forEach((row) => { statuses[row.machine_id] = row; });
      render();
      if (!$("pane-machines").hidden && !$("settings-view").hidden) renderMachines();
      if (!$("overview-view").hidden) renderOverview();
    })
    .catch(() => {});   // durum alınamazsa liste eskisi gibi görünür; hata kutusu işler içindir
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

// Bir işin durumunu (son sonuç, ilerleme) gösteren HTML
function statusHtml(j) {
  const row = statuses[j.machine_id];
  const s = row && row.status.jobs.find((x) => x.id === j.id);   // servis durumu işin numarasıyla bildirir
  if (!s) return `<div class="job-status">${esc(t("status.none"))}</div>`;

  const problem = s.state === "waiting_access" || s.state === "waiting_retry";
  let html = `<div class="line"><span class="state ${s.state === "running" ? "running" : problem ? "problem" : ""}">${esc(t("state." + s.state))}</span>`;
  if (s.state === "running") html += `<span>${esc(t("status.progress", { done: s.total - s.pending, total: s.total }))}</span>`;
  html += `<span>${esc(t("status.last_run", { time: timeText(s.last_run) }))}</span>`;
  html += `<span>${esc(t("status.next_run", { time: nextRunText(j.schedule, s.last_run) }))}</span>`;
  if (s.last_result) {
    html += s.last_result.failed === 0
      ? `<span class="ok">${esc(t("status.result_ok", { files: s.last_result.files }))}</span>`
      : `<span class="bad">${esc(t("status.result_failed", { files: s.last_result.files, failed: s.last_result.failed }))}</span>`;
  }
  html += `</div>`;
  if (s.last_error) html += `<div class="bad">${esc(errorText(s.last_error))}</div>`;

  // Şu an kopyalanan / yüklenen dosyalar ve yüzdeleri
  row.status.active
    .filter((a) => a.job_source === j.source && a.job_target === j.target)
    .forEach((a) => {
      const pct = a.size ? Math.min(100, Math.floor(a.copied * 100 / a.size)) : 0;
      html += `<div class="file"><span class="name">${esc(a.source)}</span>
        <span class="bar"><i style="width:${pct}%"></i></span><span class="pct">${esc(t("status.percent", { pct }))}</span></div>`;
    });

  return `<div class="job-status">${html}</div>`;
}

// ---- Loglar sekmesi ----
function loadLogs() {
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
  fetch(API_URL + "/logs?" + params)
    .then((response) => {
      if (!response.ok) throw new Error(t("error.http", { status: response.status }));
      return response.json();
    })
    .then((rows) => {
      $("log-error").hidden = true;
      $("logs").innerHTML = rows.length ? rows.map((r) => `
        <div class="log">
          <time>${esc(timeText(r.time))}</time>
          <span class="client">${esc(r.machine_name || r.machine_id)}</span>
          <span class="lvl ${esc(r.level)}">${esc(t("level." + r.level))}</span>
          <div class="msg">${esc(r.code ? t(r.code, r.params) : r.message)}${r.error ? `<details><summary>${esc(t("logs.error_detail"))}</summary><pre>${esc(r.error)}</pre></details>` : ""}</div>
        </div>`).join("")
        : `<div class="empty">${esc(t("logs.empty"))}</div>`;
    })
    .catch((error) => {
      $("log-error").textContent = t("logs.load_failed", { error: error.message });
      $("log-error").hidden = false;
    });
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
const TABS = ["overview", "jobs", "logs", "settings"];
function showTab(name) {
  TABS.forEach((tab) => {
    $(tab + "-view").hidden = tab !== name;
    $("tab-" + tab).setAttribute("aria-selected", String(tab === name));
  });
  $("restore-view").hidden = true;
  $("page-crumb").hidden = true;
  restoreRun++;   // geri yükleme sayfasından çıkıldıysa bekleyen istekler yok sayılsın
  // Sayfa başlığı ve açıklaması, sekmeye göre
  $("page-title").textContent = t("page." + name + ".title");
  $("page-desc").textContent = t("page." + name + ".desc");
  addBtn.hidden = name !== "jobs";   // "Yeni iş" butonu sadece İşler sekmesinde
  $("ov-add-machine").hidden = $("ov-add-job").hidden = name !== "overview";
  if (name !== "jobs") openForm(false);
  if (name === "overview") { loadOverview(); renderOverview(); }
  if (name === "logs") { updateLogClients(); loadLogs(); }
  if (name === "settings") showSettings(currentSettings);
}

$("tab-overview").addEventListener("click", () => showTab("overview"));
$("tab-jobs").addEventListener("click", () => showTab("jobs"));
$("tab-logs").addEventListener("click", () => showTab("logs"));
$("tab-settings").addEventListener("click", () => showTab("settings"));

// Ayarlar'ın kendi menüsü: Makineler, Bildirim kanalları, Hesap
const SETTINGS = ["machines", "channels", "clouds", "account"];
let currentSettings = "machines";
function showSettings(name) {
  currentSettings = name;
  SETTINGS.forEach((s) => {
    $("pane-" + s).hidden = s !== name;
    $("sub-" + s).setAttribute("aria-current", String(s === name));
  });
  if (name === "machines") { loadMachines(); loadEnroll(); }
  if (name === "channels") initChannels();
  if (name === "clouds") { $("cloud-error").hidden = true; loadClouds(); }
  if (name === "account") { $("pw-ok").hidden = $("pw-error").hidden = true; loadAccount(); }
}
SETTINGS.forEach((s) => $("sub-" + s).addEventListener("click", () => showSettings(s)));

// ---- Bulut hesapları ----
// pCloud: "Connect pCloud" -> pCloud'un giriş sayfası -> izin -> panele geri dönülür (?cloud=connected)
// Drive: "Connect Google Drive" -> kod gösterilir -> kullanıcı google.com/device'ta girer -> panel 5 sn'de bir sorar
let cloudAccounts = [];     // {id, kind, name, created_at, jobs}
let cloudAvailable = {};    // tür -> sunucuda ayarlı mı (cloud.json)
let driveWait = null;       // Drive bağlanırken soran zamanlayıcı

function loadClouds() {
  return apiJson("/cloud-accounts").then((data) => {
    cloudAccounts = data.accounts;
    cloudAvailable = data.available;
    renderClouds();
    fillCloudAccounts();
  }).catch(() => {});
}

function renderClouds() {
  $("cloud-list").innerHTML = cloudAccounts.length
    ? `<table class="tbl"><thead><tr><th>${esc(t("clouds.col_account"))}</th><th>${esc(t("clouds.col_type"))}</th>
        <th>${esc(t("clouds.col_jobs"))}</th><th>${esc(t("clouds.col_connected"))}</th><th></th></tr></thead><tbody>` +
      cloudAccounts.map((c) => `<tr>
        <td><b>${esc(c.name)}</b></td>
        <td>${esc(typeLabel(c.kind))}</td>
        <td>${c.jobs}</td>
        <td class="muted date">${esc(c.created_at ? dateText(c.created_at) : "—")}</td>
        <td class="acts">${trashButton("cloud-remove", c.id, t("clouds.remove"))}</td>
      </tr>`).join("") + `</tbody></table>`
    : `<div class="empty">${esc(t("clouds.empty"))}</div>`;
  $("connect-pcloud").disabled = !cloudAvailable.pcloud;
  $("connect-gdrive").disabled = !cloudAvailable.gdrive;
  const missing = Object.keys(cloudAvailable).filter((k) => !cloudAvailable[k]);
  $("cloud-unavailable").hidden = !missing.length;
  $("cloud-unavailable").textContent = t("clouds.unavailable", { types: missing.map(typeLabel).join(", ") });
}

function cloudMessage(okText, errorText) {
  $("cloud-ok").hidden = !okText;
  $("cloud-ok").textContent = okText || "";
  $("cloud-error").hidden = !errorText;
  $("cloud-error").textContent = errorText || "";
}

$("connect-pcloud").addEventListener("click", () => {
  cloudMessage();
  postJson("/cloud-accounts/pcloud/connect", {})
    .then((answer) => { location.href = answer.url; })
    .catch((error) => cloudMessage(null, t("clouds.connect_failed", { error: error.message })));
});

$("connect-gdrive").addEventListener("click", () => {
  cloudMessage();
  postJson("/cloud-accounts/gdrive/connect", {}).then((answer) => {
    $("drive-step1").textContent = t("clouds.drive_step1", { url: answer.url });
    $("drive-code").textContent = answer.user_code;
    $("drive-open").href = answer.url;
    $("drive-box").hidden = false;
    clearInterval(driveWait);
    driveWait = setInterval(() => {
      apiJson("/cloud-accounts/gdrive/connect/" + encodeURIComponent(answer.id)).then((s) => {
        if (s.state === "waiting") return;
        clearInterval(driveWait);
        $("drive-box").hidden = true;
        if (s.state === "connected") { cloudMessage(t("clouds.connected")); loadClouds(); }
        else cloudMessage(null, t(s.state === "denied" ? "clouds.drive_denied" : "clouds.drive_expired"));
      }).catch(() => {});
    }, 5000);
  }).catch((error) => cloudMessage(null, t("clouds.connect_failed", { error: error.message })));
});

$("drive-cancel").addEventListener("click", () => {
  clearInterval(driveWait);
  $("drive-box").hidden = true;
});

$("cloud-list").addEventListener("click", async (e) => {
  const btn = e.target.closest("button.cloud-remove");
  if (!btn) return;
  const c = cloudAccounts.find((x) => String(x.id) === btn.dataset.id);
  if (!c) return;
  if (!await ask({ title: t("clouds.remove_title", { name: c.name }), text: t("clouds.remove_text"), ok: t("common.delete") })) return;
  machineRequest("DELETE", "/cloud-accounts/" + c.id).then((status) => {
    if (status === 200) { cloudMessage(); loadClouds(); }
    else cloudMessage(null, status === 409 ? t("clouds.in_use") : t("clouds.remove_failed", { status }));
  });
});

// pCloud'dan dönüş: adres çubuğunda ?cloud=connected / failed -> Ayarlar › Cloud accounts'ta sonucu göster
function cloudReturn() {
  const result = new URLSearchParams(location.search).get("cloud");
  if (!result) return null;
  history.replaceState(null, "", location.pathname);
  setTimeout(() => cloudMessage(result === "connected" ? t("clouds.connected") : null,
    result === "connected" ? null : t("clouds.pcloud_failed")), 500);
  return "clouds";
}

// İş formu: hedef bulutsa bulut hesabı listesi (o türdeki hesaplar)
function fillCloudAccounts(selected) {
  const type = $("target-type").value;
  const cloud = !!targetInfo(type).cloud;
  $("cloud-field").hidden = !cloud;
  if (!cloud) return;
  const current = selected !== undefined ? String(selected || "") : $("cloud-account").value;
  const list = cloudAccounts.filter((c) => c.kind === type);
  $("cloud-account").innerHTML = `<option value="">${esc(t("form.cloud_account_pick"))}</option>` +
    list.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  $("cloud-account").value = list.some((c) => String(c.id) === current) ? current : (list.length === 1 ? String(list[0].id) : "");
  $("cloud-account-hint").hidden = list.length > 0;
  $("cloud-account-hint").textContent = t("form.cloud_account_none", { type: typeLabel(type) });
}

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
      // Form açıksa kutular yenilenir, formdaki seçim korunur (kutular yoksa düzenlenen işin kanalları)
      const checked = [...$("job-channels").querySelectorAll("input:checked")].map((input) => input.value);
      const selected = $("job-channels").children.length ? checked : (editIndex !== null ? jobs[editIndex].channel_ids || [] : []);
      renderJobChannels(selected);
    });
}

// İş formundaki kanal kutuları (haftanın günleri gibi); selected: işaretli gelecek kanalların id'leri
function renderJobChannels(selected = []) {
  $("job-channels").innerHTML = channels.map((c) =>
    `<label><input type="checkbox" id="job-channel-${esc(c.id)}" value="${esc(c.id)}"><span>${esc(channelLabel(c))}</span></label>`
  ).join("");
  channels.forEach((c) => { $("job-channel-" + c.id).checked = selected.includes(c.id); });
  $("job-channels").hidden = !channelsLoaded || !channels.length;
  $("job-channels-hint").textContent = !channelsLoaded ? channelsError
    : channels.length ? t("form.channels_hint") : t("form.channels_empty");
}

// Kaç iş bu kanala bildirim gönderiyor
function channelUse(id) {
  return jobs.filter((j) => (j.channel_ids || []).includes(id)).length;
}

function renderChannels() {
  $("channel-error").textContent = channelsError;
  $("channel-error").hidden = !channelsError;
  $("channel-list").hidden = !channelsLoaded;
  $("channel-list").innerHTML = channels.length
    ? `<table class="tbl"><thead><tr><th>${esc(t("channels.name"))}</th><th>${esc(t("channels.type"))}</th>
        <th>${esc(t("channels.address"))}</th><th>${esc(t("channels.used"))}</th><th></th></tr></thead><tbody>` +
      channels.map((c) => `<tr>
        <td><b>${esc(c.name || "—")}</b></td>
        <td>${esc(channelTypeLabel(c.type))}</td>
        <td class="mono">${esc(c.address)}</td>
        <td>${channelUse(c.id)}</td>
        <td class="acts"><button class="edit" type="button" data-id="${esc(c.id)}">${esc(t("channels.edit"))}</button><button class="trash" type="button" data-id="${esc(c.id)}" aria-label="${esc(t("channels.remove"))}" title="${esc(t("channels.remove"))}"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14M10 11v6M14 11v6"/></svg></button></td>
      </tr>`).join("") + `</tbody></table>`
    : `<div class="empty">${esc(t("channels.empty"))}</div>`;
}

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
  const okText = editChannel === null ? t("channels.added", { address: label }) : t("channels.saved", { address: label });
  request
    .then(() => {
      fillChannelForm(null);
      $("channel-ok").textContent = okText;
      $("channel-ok").hidden = false;
      loadChannels();
    })
    .catch((error) => { $("channel-form-error").textContent = error.message; $("channel-form-error").hidden = false; });
});

$("channel-list").addEventListener("click", async (e) => {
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
  const name = channel.name || channel.address;
  const sure = await ask({ title: t("channels.remove_title", { address: name }),
    text: used ? t("channels.remove_used", { n: used }) : "", ok: t("common.delete") });
  if (!sure) return;
  channelRequest("DELETE", "/notification/channels/" + encodeURIComponent(channel.id))
    .then(() => { if (editChannel === channel.id) fillChannelForm(null); loadChannels(); load(); })
    .catch((error) => { $("channel-error").textContent = error.message; $("channel-error").hidden = false; });
});

// ---- Onay / soru penceresi ----
// ask({ title, text, ok, input, value }) -> Promise: onaylanırsa true (input varsa yazılan), vazgeçilirse null.
// text'teki boş satırlar paragraf olur. Esc ya da "Cancel" vazgeçer.
function ask({ title, text = "", ok, input = null, value = "" }) {
  const dialog = $("ask");
  $("ask-title").textContent = title;
  $("ask-text").innerHTML = text.split("\n\n").filter(Boolean).map((p) => `<p>${esc(p)}</p>`).join("");
  $("ask-ok").textContent = ok;
  $("ask-field").hidden = input === null;
  if (input !== null) {
    $("ask-label").textContent = input;
    $("ask-input").value = value;
  }
  return new Promise((resolve) => {
    const finish = (result) => {
      dialog.removeEventListener("close", onClose);
      $("ask-cancel").removeEventListener("click", onCancel);
      resolve(result);
    };
    const onClose = () => finish(dialog.returnValue === "ok" ? (input === null ? true : $("ask-input").value) : null);
    const onCancel = () => { dialog.returnValue = ""; dialog.close(); };
    dialog.addEventListener("close", onClose);
    $("ask-cancel").addEventListener("click", onCancel);
    dialog.returnValue = "";
    dialog.showModal();
    if (input !== null) { $("ask-input").focus(); $("ask-input").select(); } else $("ask-ok").focus();
  });
}
$("ask-ok").addEventListener("click", () => { $("ask").returnValue = "ok"; });

// ---- Makineler ----
// Makine eklemek: panelde makine başına bir kurulum kodu oluşturulur, kurulumda girilir (Windows kurulum
// dosyası ya da Linux komutu). Makine kaydolunca hesaba kendiliğinden eklenir, kod listeden düşer.
// İstek sonucu HTTP koduyla döner: hata mesajı koda göre seçilir.
function machineRequest(method, url, body) {
  return fetch(API_URL + url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body)
  }).then((response) => response.status);
}


// Makineler: üstte makinede kurulu olanlar (çalışan + kaldırılması bekleyen), altta "Removed machines" kutusunda
// makineden kaldırılmış olanlar. Kaldırma 24 saattir bekliyorsa satır kırmızı çerçeveli (hesaba e-posta da gitti).
const TRASH_ICON = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14M10 11v6M14 11v6"/></svg>`;

function trashButton(cls, id, label) {
  return `<button class="trash ${cls}" type="button" data-id="${esc(id)}" aria-label="${esc(label)}" title="${esc(label)}">${TRASH_ICON}</button>`;
}

function machineStatusHtml(m) {
  const st = machineState(m.id);
  if (m.state === "removal_pending") {
    const note = m.removal_warned_at ? t("machines.pending_long") : st.online ? t("machines.pending_removing") : t("machines.pending_offline");
    return `<span class="chip warn">${esc(t("machines.pending"))}</span>
      <div class="sub">${esc(t("machines.pending_since", { time: timeText(m.removal_requested_at) }))} · ${esc(note)}</div>`;
  }
  const s = serviceStatus(m.id);
  return `<span class="dot ${s.dot}"></span> ${esc(s.text)}`;
}

function machineActionsHtml(m) {
  if (m.state === "removal_pending") {
    return `<button class="edit cancel-removal" type="button" data-id="${esc(m.id)}">${esc(t("machines.cancel_removal"))}</button>` +
      (m.removal_warned_at ? trashButton("delete-record", m.id, t("machines.delete_from_panel")) : "");
  }
  return `<button class="edit rename" type="button" data-id="${esc(m.id)}">${esc(t("machines.rename"))}</button>` +
    `<button class="edit removal-code" type="button" data-id="${esc(m.id)}">${esc(t("machines.get_removal_code"))}</button>` +
    trashButton("remove", m.id, t("machines.remove"));
}

function renderMachines() {
  const live = machineList.filter((m) => m.state !== "removed");
  const removed = machineList.filter((m) => m.state === "removed");
  $("machine-count").textContent = live.length ? t("machines.count", { n: live.length }) : "";
  $("machine-list").innerHTML = live.length
    ? `<table class="tbl"><thead><tr><th>${esc(t("machines.col_name"))}</th><th>${esc(t("machines.col_status"))}</th>
        <th>${esc(t("machines.col_jobs"))}</th><th>${esc(t("machines.col_added"))}</th><th></th></tr></thead><tbody>` +
      live.map((m) => `<tr class="${m.removal_warned_at ? "alarm" : ""}">
        <td><b>${esc(m.name)}</b></td>
        <td>${machineStatusHtml(m)}</td>
        <td>${jobs.filter((j) => j.machine_id === m.id).length}</td>
        <td class="muted date">${esc(m.created_at ? dateText(m.created_at) : "—")}</td>
        <td class="acts">${machineActionsHtml(m)}</td>
      </tr>`).join("") + `</tbody></table>`
    : `<div class="empty">${esc(t("machines.empty"))}</div>`;

  $("removed-box").hidden = !removed.length;
  $("removed-count").textContent = removed.length ? "(" + removed.length + ")" : "";
  $("removed-list").innerHTML = removed.length
    ? `<table class="tbl"><thead><tr><th>${esc(t("machines.col_name"))}</th><th>${esc(t("machines.col_removed"))}</th>
        <th>${esc(t("machines.col_how"))}</th><th>${esc(t("machines.col_added"))}</th><th></th></tr></thead><tbody>` +
      removed.map((m) => `<tr class="${m.removed_via === "forced" ? "alarm" : "faded"}">
        <td><b>${esc(m.name)}</b></td>
        <td class="date">${esc(timeText(m.removed_at))}</td>
        <td class="muted">${esc(t("removed_via." + m.removed_via, { user: m.removed_by || "" }))}</td>
        <td class="muted date">${esc(m.created_at ? dateText(m.created_at) : "—")}</td>
        <td class="acts">${trashButton("delete-record", m.id, t("machines.delete_from_panel"))}</td>
      </tr>`).join("") + `</tbody></table>`
    : "";
}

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
    ? `<h3>${esc(t("machines.enroll_pending"))}</h3><table class="tbl"><thead><tr><th>${esc(t("machines.col_name"))}</th>
        <th>${esc(t("machines.enroll_code"))}</th><th>${esc(t("machines.enroll_valid_col"))}</th><th></th></tr></thead><tbody>` +
      enrollCodes.map((c) => `<tr>
        <td>${c.name ? `<b>${esc(c.name)}</b>` : `<span class="muted">${esc(t("machines.enroll_hostname"))}</span>`}</td>
        <td class="mono">${esc(c.code)}</td>
        <td class="muted">${esc(durationText(new Date(c.expires_at) - new Date()))}</td>
        <td class="acts"><button class="edit cancel-code" type="button" data-code="${esc(c.code)}">${esc(t("machines.enroll_cancel"))}</button></td>
      </tr>`).join("") + `</tbody></table>`
    : "";
}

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

// Makine satırlarındaki düğmeler (üstteki liste ve "Removed machines")
async function machineAction(e) {
  const btn = e.target.closest("button[data-id]");
  if (!btn) return;
  const id = btn.dataset.id;
  const m = machineList.find((x) => x.id === id);
  if (!m) return;
  $("machine-error").hidden = true;
  const url = "/machines/" + encodeURIComponent(id);
  const fail = (status) => {
    $("machine-error").textContent = status === 409 ? t("machines.error_409") : t("machines.action_failed", { status });
    $("machine-error").hidden = false;
    $("machine-error").scrollIntoView({ block: "nearest" });
  };
  const done = (status) => { if (status === 200 || status === 201) { loadMachines(); load(); } else fail(status); };

  if (btn.classList.contains("rename")) {
    const newName = await ask({ title: t("machines.rename_title", { name: m.name }), input: t("machines.rename_prompt"),
      value: m.name, ok: t("common.save") });
    if (newName === null || !newName.trim() || newName.trim() === m.name) return;
    machineRequest("PUT", url + "/name", { name: newName.trim() }).then(done);
  } else if (btn.classList.contains("removal-code")) {
    // Kaldırma kodu: sadece bu makineyi kaldırır (tepsi ikonu › Remove ya da Linux'ta komut)
    apiJson(url + "/removal-code", { method: "POST" }).then((c) => {
      const until = new Date(c.expires_at);
      $("removal-for").textContent = t("machines.removal_for", { name: m.name });
      $("removal-code").textContent = c.code;
      $("removal-hint").textContent = t("machines.removal_hint", { name: m.name, time: pad(until.getHours()) + ":" + pad(until.getMinutes()) });
      $("removal-command").textContent = "sudo superbackup-service remove " + c.code;
      $("removal-new").hidden = false;
      $("removal-new").scrollIntoView({ block: "nearest" });
    }).catch((error) => fail(error.message));
  } else if (btn.classList.contains("remove")) {
    if (!await ask({ title: t("machines.remove_title", { name: m.name }), text: t("machines.remove_text"), ok: t("common.remove") })) return;
    machineRequest("DELETE", url).then(done);
  } else if (btn.classList.contains("cancel-removal")) {
    machineRequest("POST", url + "/cancel-removal").then(done);
  } else if (btn.classList.contains("delete-record")) {
    const key = m.state === "removal_pending" ? "machines.delete_pending" : "machines.delete";
    if (!await ask({ title: t(key + "_title", { name: m.name }), text: t(key + "_text"), ok: t("common.delete") })) return;
    machineRequest("DELETE", url + "/record").then(done);
  }
}
$("machine-list").addEventListener("click", machineAction);
$("removed-list").addEventListener("click", machineAction);
$("removal-close").addEventListener("click", () => { $("removal-new").hidden = true; });
$("removed-delete-all").addEventListener("click", async (e) => {
  e.preventDefault();   // <summary> içinde: kutuyu açıp kapatmasın
  if (!await ask({ title: t("machines.delete_all_title"), text: t("machines.delete_all_text"), ok: t("machines.delete_all") })) return;
  machineRequest("DELETE", "/machines").then((status) => { if (status === 200) loadMachines(); });
});
$("log-client").addEventListener("change", loadLogs);
$("log-level").addEventListener("change", loadLogs);
$("log-since").addEventListener("change", loadLogs);
let logSearchTimer = null;   // yazarken her tuşta değil, yazmayı bırakınca ara
$("log-search").addEventListener("input", () => { clearTimeout(logSearchTimer); logSearchTimer = setTimeout(loadLogs, 400); });
setInterval(() => { if (loggedIn && !$("logs-view").hidden) loadLogs(); }, 5000);   // sekme açıkken 5 saniyede bir yenile

// ---- Geri yükleme ----
// İşler'de bir işin "Geri yükle" düğmesiyle açılır: o işin hedefindeki tarih klasörleri listelenir,
// klasör açılınca dosyaları görünür.
// Hedef türü ne olursa olsun liste ve dosyalar servisten gelir (servis 5 saniyede bir sorar).
let restoreRun = 0;      // başka makine seçilirse eski isteklerin cevapları yok sayılsın
let restoreJobs = [];    // seçili makinenin işleri (indirmede hangi işe ait olduğu buradan bulunur)
const FOLDER_RE = /^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$/;   // servisin oluşturduğu tarih klasörü adı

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

// İstek "pending" olduğu sürece 2 saniyede bir sor; bitince sonucu döndür
function waitRequest(id, run) {
  return apiJson("/restore/requests/" + id).then((r) => {
    if (run !== restoreRun) throw new Error("cancelled");
    if (r.status !== "pending") return r;
    return new Promise((resolve) => setTimeout(resolve, 2000)).then(() => waitRequest(id, run));
  });
}

// Bir işin geri yükleme sayfasını aç (İşler'in alt sayfası; üstte "İşler / iş" yolu)
function showRestore(job) {
  TABS.forEach((tab) => { $(tab + "-view").hidden = true; });
  openForm(false);
  addBtn.hidden = true;
  $("restore-view").hidden = false;
  $("page-crumb").hidden = false;
  $("restore-title").textContent = t("restore.job", { machine: machineName(job.machine_id), source: job.source,
    target: typeLabel(job.target_type) + " · " + job.target });
  $("page-title").textContent = t("page.restore.title");
  $("page-desc").textContent = t("page.restore.desc");
  loadRestore([job]);
}
$("restore-back").addEventListener("click", () => showTab("jobs"));

// Dosyaları tarih klasörlerine ayır: "2026-11-23_02-00-00/alt/a.txt" -> klasör "2026-11-23_02-00-00", ad "alt/a.txt"
function groupByFolder(files) {
  const groups = {};
  files.forEach((f) => {
    const slash = f.path.indexOf("/");
    const first = slash > 0 ? f.path.slice(0, slash) : "";
    const folder = FOLDER_RE.test(first) ? first : "";   // tarih klasörü dışındakiler: eski yedekler
    const name = folder ? f.path.slice(slash + 1) : f.path;
    (groups[folder] = groups[folder] || []).push({ ...f, name });
  });
  // En yeni klasör en üstte; klasörsüz eski yedekler en altta
  return Object.keys(groups).sort((a, b) => (a === "" ? 1 : b === "" ? -1 : b.localeCompare(a)))
    .map((folder) => ({ folder, files: groups[folder].sort((x, y) => x.name.localeCompare(y.name)) }));
}

function loadRestore(list) {
  const run = ++restoreRun;
  restoreJobs = list;
  $("restore-foot").hidden = true;
  updateRestoreCount();
  $("restore-jobs").innerHTML = restoreJobs.map((j, n) => `
    <div class="box rjob" id="rjob-${n}">
      <div class="rjob-head mono"><span class="client">${esc(j.source)}</span> → ${esc(typeLabel(j.target_type))} · ${esc(j.target)}</div>
      <p class="hint msg">${esc(t("restore.waiting"))}</p>
    </div>`).join("");

  restoreJobs.forEach((j, n) => {
    const box = $("rjob-" + n);
    postJson("/restore/list", { job_id: j.id })
      .then((r) => waitRequest(r.id, run))
      .then((r) => {
        if (r.status === "error") throw new Error(errorText(r.error));
        const groups = groupByFolder(r.files);
        if (!groups.length) { box.querySelector(".msg").textContent = t("restore.empty"); return; }
        box.querySelector(".msg").remove();
        box.insertAdjacentHTML("beforeend", groups.map((g) => `
          <div class="rfolder">
            <button class="rf-toggle" type="button" aria-expanded="false">
              <span class="arrow">▸</span>
              <span class="fname">${esc(g.folder || t("restore.no_folder"))}</span>
              <span class="meta">${esc(t("restore.files", { n: g.files.length }))}</span>
            </button>
            <div class="rf-files" hidden>${g.files.map((f) => `
              <label class="rfile">
                <input type="checkbox" data-job="${n}" data-path="${esc(f.path)}">
                <span class="name">${esc(f.name)}</span>
                <span class="meta">${esc(sizeText(f.size))} · ${esc(timeText(f.modified))}</span>
                <span class="rstate"></span>
              </label>`).join("")}
            </div>
          </div>`).join(""));
        $("restore-foot").hidden = false;
      })
      .catch((error) => {
        if (error.message === "cancelled") return;
        box.querySelector(".msg").textContent = t("restore.list_failed", { error: error.message });
      });
  });
}

function updateRestoreCount() {
  const count = $("restore-jobs").querySelectorAll("input:checked").length;
  $("restore-count").textContent = t("restore.selected", { n: count });
}

function downloadOne(box, run) {
  const job = restoreJobs[Number(box.dataset.job)];
  const state = box.closest(".rfile").querySelector(".rstate");
  state.classList.remove("err");
  state.textContent = t("restore.preparing");
  postJson("/restore/file", { job_id: job.id, path: box.dataset.path })
    .then((r) => waitRequest(r.id, run))
    .then((r) => {
      if (r.status === "error") throw new Error(errorText(r.error));
      // Tarayıcının normal indirmesi: dosya İndirilenler klasörüne iner
      const a = document.createElement("a");
      a.href = API_URL + "/restore/download/" + r.id;
      a.download = "";
      document.body.appendChild(a);
      a.click();
      a.remove();
      state.textContent = t("restore.downloaded");
    })
    .catch((error) => {
      if (error.message === "cancelled") return;
      state.classList.add("err");
      state.textContent = t("restore.failed", { error: error.message });
    });
}

$("restore-jobs").addEventListener("click", (e) => {
  const toggle = e.target.closest(".rf-toggle");
  if (!toggle) return;
  const open = toggle.getAttribute("aria-expanded") !== "true";
  toggle.setAttribute("aria-expanded", String(open));
  toggle.nextElementSibling.hidden = !open;   // klasörün dosyalarını aç / kapat
});
$("restore-jobs").addEventListener("change", updateRestoreCount);
$("restore-download").addEventListener("click", () => {
  const run = restoreRun;
  $("restore-jobs").querySelectorAll("input:checked").forEach((box) => downloadOne(box, run));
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

// Hedef türü listesi: targets.json'daki türler, dosyadaki sırayla (ilki seçili gelir)
function fillTargetTypes(selected) {
  const keys = Object.keys(targetTypes);
  // Düzenlenen işin türü targets.json'da yoksa yine de görünsün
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

function validate(job) {
  if (!job.machine_id) return t("form.error_machine");
  if (!job.source) return t("form.error_source");
  if (!job.target_type) return t("form.error_target_type");
  if (targetInfo(job.target_type).cloud && !job.cloud_account_id) return t("form.error_cloud_account");
  if (!job.target) return t("form.error_target");
  if (targetInfo(job.target_type).local_path) {
    // Bu kontroller sadece iki klasör aynı bilgisayardayken anlamlı
    const src = normPath(job.source), dst = normPath(job.target);
    if (src === dst) return t("form.error_same_folder");
    if ((dst + "\\").startsWith(src + "\\")) return t("form.error_target_inside");
  }
  if (jobs.some((j, i) => i !== editIndex && j.machine_id === job.machine_id && j.source === job.source && j.target_type === job.target_type && j.target === job.target)) return t("form.error_duplicate");

  const s = job.schedule;
  if (s.type !== "interval" && !/^([01]\d|2[0-3]):[0-5]\d$/.test(s.time || "")) return t("form.error_time");
  if (s.type === "weekly" && !s.days.length) return t("form.error_days");
  if (s.type === "interval" && !(Number.isInteger(s.minutes) && s.minutes > 0)) return t("form.error_minutes");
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
    backup_type: getSeg("backup-type"),
    cloud_account_id: targetInfo($("target-type").value).cloud ? Number($("cloud-account").value) || null : null,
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
  const names = (j.channel_ids || []).map((id) => channels.find((c) => c.id === id)).filter(Boolean).map(channelLabel);
  return names.length ? names.join(", ") : t("jobs.no_channels");
}

function render() {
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
  // Makineye göre gruplar, makine adına göre sıralı
  const ids = [...new Set(shown.map(({ j }) => j.machine_id))].sort((a, b) => machineName(a).localeCompare(machineName(b)));
  $("list").innerHTML = ids.map((id) => {
    const s = serviceStatus(id);
    const items = shown.filter(({ j }) => j.machine_id === id);
    return `<section class="box list">
      <div class="group-head"><span class="dot ${s.dot}"></span><b>${esc(machineName(id))}</b>
        <span class="muted">${esc([s.text, t("jobs.count", { n: jobs.filter((j) => j.machine_id === id).length })].join(" · "))}</span></div>
      ${items.map(({ j, i }) => `
      <div class="job${j.id === highlightJob && Date.now() < highlightUntil ? " hl" : ""}" data-job-id="${j.id}">
        <div class="route mono"><span>${esc(j.source)}</span><span class="to"><span class="type">${esc([t("mode." + (j.mode || "copy")), (j.compression || "none") === "zip" ? t("compression.zip_short") : "",
          t("backup_type." + (j.backup_type || "full")), typeLabel(j.target_type)].filter(Boolean).join(" · "))}</span>${esc(j.target)}</span></div>
        <span class="chip">${esc(scheduleText(j.schedule))}</span>
        <span class="chans" title="${esc(t("form.channels"))}">🔔 ${esc(jobChannelsText(j))}</span>
        <button class="edit" type="button" data-i="${i}">${esc(t("jobs.edit"))}</button>
        <button class="edit restore" type="button" data-i="${i}">${esc(t("jobs.restore"))}</button>
        <button class="edit job-logs" type="button" data-i="${i}">${esc(t("jobs.logs"))}</button>
        <button class="del" type="button" data-i="${i}" aria-label="${esc(t("jobs.delete", { source: j.source }))}">×</button>
        ${statusHtml(j)}
      </div>`).join("")}
    </section>`;
  }).join("");
}
["job-machine", "job-state"].forEach((id) => $(id).addEventListener("change", render));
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
  fillCloudAccounts(job.cloud_account_id);
  $("target").value = job.target;
  setSeg("mode", job.mode || "copy");
  setSeg("compression", job.compression || "none");
  setSeg("backup-type", job.backup_type || "full");
  updateTargetField();
  $("type").value = job.schedule.type;
  if (job.schedule.time) $("time").value = job.schedule.time;
  if (job.schedule.minutes) $("minutes").value = job.schedule.minutes;
  DAYS.forEach((d) => { $("day-" + d).checked = (job.schedule.days || []).includes(d); });
  channels.forEach((c) => { $("job-channel-" + c.id).checked = (job.channel_ids || []).includes(c.id); });
  updateScheduleFields();
}

function openForm(open, index = null) {
  editIndex = open ? index : null;
  form.reset();
  if (open) loadMachines();   // form açılırken yeni kaydolan makineler de listede olsun
  renderJobChannels();
  updateScheduleFields();
  fillTargetTypes();
  updateTargetField();
  fillCloudAccounts(null);
  if (editIndex !== null) fillForm(jobs[editIndex]);
  $("form-title").textContent = editIndex !== null ? t("form.title_edit") : t("form.title_new");
  $("submit-btn").textContent = editIndex !== null ? t("common.save") : t("form.add");
  form.hidden = !open;
  $("drawer-backdrop").hidden = !open;
  $("form-error").hidden = true;
  if (open) $("machine").focus();
}

addBtn.addEventListener("click", () => openForm(true));
$("cancel-btn").addEventListener("click", () => openForm(false));
$("drawer-close").addEventListener("click", () => openForm(false));
$("drawer-backdrop").addEventListener("click", () => openForm(false));
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !form.hidden) openForm(false); });
$("type").addEventListener("change", updateScheduleFields);
$("target-type").addEventListener("change", () => { updateTargetField(); fillCloudAccounts(); });
$("machine").addEventListener("change", updateTargetField);   // bulut türlerinde örnek yolda makinenin adı var

form.addEventListener("submit", (e) => {
  e.preventDefault();
  const job = readForm();
  const error = validate(job);
  if (error) {
    $("form-error").textContent = error;
    $("form-error").hidden = false;
    return;
  }
  if (editIndex !== null) {
    saveJob("PUT", "/jobs/" + jobs[editIndex].id, job);   // numarası aynı kalır
  } else {
    saveJob("POST", "/jobs", job);
  }
  openForm(false);
});

// İşin "Logs" düğmesi: Loglar sekmesini o işin makinesi ve kaynak klasörüyle (arama) filtrelenmiş açar
function showJobLogs(job) {
  showTab("logs");
  $("log-client").value = job.machine_id;
  $("log-level").value = "";
  $("log-since").value = "";
  $("log-search").value = job.source;
  loadLogs();
}

$("list").addEventListener("click", (e) => {
  const logsBtn = e.target.closest(".job-logs");
  if (logsBtn) {
    showJobLogs(jobs[Number(logsBtn.dataset.i)]);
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
  saveJob("DELETE", "/jobs/" + jobs[Number(btn.dataset.i)].id);
  if (editIndex !== null) openForm(false);   // liste yenilenince sıralar kayar, açık düzenlemeyi kapat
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

// E-posta kodu ekranı. mode: "verify" (e-posta doğrulama) ya da "login" (tanınmayan tarayıcı)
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
  $("code-remember-row").hidden = mode !== "login";
  setCodeLocked("code-view", false);
  $("code-change").hidden = mode !== "verify" || !afterSignup;   // adres sadece kayıttan hemen sonra değiştirilebilir
  startResendCountdown("code-resend");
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
  loadClouds();
  load();
  loadStatus();
  firstSettings = cloudReturn() || firstSettings;   // pCloud'dan dönüldüyse Ayarlar › Cloud accounts
  if (firstSettings) {
    currentSettings = firstSettings;
    showTab("settings");
  } else {
    showTab("overview");
  }
}

function loadAccount() {
  apiJson("/account").then((account) => {
    $("user-company").textContent = account.company || "";
    $("user-name").textContent = account.username;
    $("account-company").textContent = account.company || "—";
    $("account-name").textContent = account.username;
    $("account-email").textContent = account.email || "—";
    $("account-created").textContent = account.created_at ? dateText(account.created_at) : "—";
    $("account-verified").hidden = !account.email_verified;
    $("account-sessions").textContent = t("settings.sessions_count", { sessions: account.sessions, devices: account.trusted_devices });
    // Dil seçici: API'deki dil dosyaları, her biri kendi dilindeki adıyla
    $("account-language").innerHTML = LANGUAGES.map((l) => `<option value="${esc(l.code)}">${esc(l.name)}</option>`).join("");
    $("account-language").value = account.language;
  }).catch(() => {});
}

// Dil değişince hesaba kaydedilir ve panel o dille yeniden açılır
$("account-language").addEventListener("change", () => {
  $("account-language").disabled = true;   // kaydedilip sayfa yeniden açılana kadar
  fetch(API_URL + "/account/language", {
    method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ language: $("account-language").value })
  }).finally(() => location.reload());
});

// Bütün cihazlardan çıkış: bu tarayıcı da çıkış yapar
$("logout-all").addEventListener("click", async () => {
  if (!await ask({ title: t("settings.logout_all_title"), text: t("settings.logout_all_text"), ok: t("settings.logout_all") })) return;
  fetch(API_URL + "/account/logout-all", { method: "POST" }).finally(() => location.reload());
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
      else showCode(data.next === "verify" ? "verify" : "login", data.email, false);
    })
    .catch((error) => unreachable("login-error", error));
});

$("logout-btn").addEventListener("click", () => {
  fetch(API_URL + "/logout", { method: "POST" }).finally(() => location.reload());
});

setInterval(() => { if (loggedIn) loadStatus(); }, 3000);   // durum 3 saniyede bir yenilenir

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

// Giriş yapılınca: hesabın dili ekrandaki dilden farklıysa sayfa o dille yeniden açılır
function enterApp(firstSettings) {
  fetch(API_URL + "/me").then((response) => response.json()).then((me) => {
    if (me.language && me.language !== LANGUAGE) location.reload();
    else showApp(firstSettings);
  }).catch(() => showApp(firstSettings));
}

// ---- Genel bakış ----
// Veriler: makineler (machines), durumlar (statuses, 3 sn'de bir), işler (jobs) ve /overview
// (açık sorunlar, son 14 günün çalışmaları, seçilen günün olayları). Saatler API'nin saatine göre hesaplanır.
let overview = null;
let clockOffset = 0;     // API saati - tarayıcı saati (ms)
let ovDay = null;        // seçilen gün "YYYY-AA-GG"; null = bugün
let ovMode = "day";      // "day": günün zaman çizelgesi, "14": son 14 gün
const ONLINE_SECONDS = 120;   // son haber bundan yeniyse makine çevrimiçi sayılır (servis 5 sn'de bir haber verir)
const pad = (n) => String(n).padStart(2, "0");
const dayKey = (d) => d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
const apiNow = () => new Date(Date.now() + clockOffset);
const jobKey = (j) => j.source + " -> " + j.target;
const monthName = (i) => t("months")[i];      // 0 = ocak
const weekdayName = (i) => t("weekdays")[i];  // 0 = pazar (Date.getDay sırası)

function loadOverview() {
  apiJson("/overview" + (ovDay ? "?day=" + ovDay : ""))
    .then((data) => {
      overview = data;
      clockOffset = new Date(data.now) - Date.now();
      $("ov-error").hidden = true;
      renderOverview();
    })
    .catch((error) => {
      $("ov-error").textContent = t("overview.load_failed", { error: error.message });
      $("ov-error").hidden = false;
    });
}
// Açık sorun sayısı her sekmede (üst sekmedeki rozet) görünsün diye genel bakış hep yenilenir
setInterval(() => {
  if (!loggedIn) return;
  loadOverview();
  // Makineler sayfası açıkken: bekleyen kodlar ve yeni eklenen makineler
  if (!$("settings-view").hidden && !$("pane-machines").hidden) { loadEnroll(); loadMachines(); }
}, 10000);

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
  // Servis durduğunu ya da bilgisayarın kapandığını bildirdiyse son haber yeni olsa da çevrimiçi sayılmaz
  const said = row && row.service_state !== "running" ? row.service_state : null;
  const online = !said && seen && (apiNow() - seen) / 1000 < ONLINE_SECONDS;
  const offlineProblem = overview && overview.problems.some((p) => p.machine_id === id && p.kind === "offline");
  const running = row && online && row.status.jobs.some((j) => j.state === "running");
  return { row, seen, online, offlineProblem, running, said };
}

// Makinenin durumu tek cümleyle: Running / Stopped since ... / Computer off since ... / Unreachable / No word since ...
// bad: kırmızı nokta (durduruldu, ulaşılamıyor)
function serviceStatus(id) {
  const st = machineState(id);
  if (st.online) return { text: t("machines.state_running"), dot: "" };
  if (st.said === "stopped") return { text: t("machines.state_stopped", { time: timeText(st.row.service_state_at) }), dot: "off bad" };
  if (st.said === "shutdown") return { text: t("machines.state_shutdown", { time: timeText(st.row.service_state_at) }), dot: "off" };
  if (!st.seen) return { text: capitalize(t("overview.never_seen")), dot: "off" };
  if (st.offlineProblem) return { text: t("machines.state_unreachable", { time: timeText(st.row.updated_at) }), dot: "off bad" };
  return { text: t("machines.state_offline", { time: timeText(st.row.updated_at) }), dot: "off" };
}

function renderOverview() {
  if (!overview) return;
  // Üst sekmedeki rozet: açık sorun sayısı
  $("tab-badge").textContent = overview.problems.length;
  $("tab-badge").hidden = !overview.problems.length;
  if ($("overview-view").hidden) return;
  const ids = Object.keys(machines).sort((a, b) => machines[a].localeCompare(machines[b]));
  const problemJobs = new Set(overview.problems.filter((p) => p.job_id).map((p) => p.job_id));

  // Özet cümle (üst bantta)
  const online = ids.filter((id) => machineState(id).online).length;
  const okJobs = jobs.filter((j) => !problemJobs.has(j.id) && machineState(j.machine_id).online).length;
  const today = dayKey(apiNow());
  const todayRuns = overview.runs.filter((r) => r.finished.slice(0, 10) === today);
  const runningCount = ids.reduce((n, id) => n + (machineState(id).online && statuses[id]
    ? statuses[id].status.jobs.filter((j) => j.state === "running").length : 0), 0);
  let summary = ids.length
    ? t("overview.summary", { machines: ids.length, online: possessive(online), jobs: jobs.length, ok: possessive(okJobs) })
    : t("overview.summary_empty");
  if (ids.length) {
    summary += " " + t("overview.summary_today", { total: todayRuns.length + runningCount, ok: todayRuns.filter((r) => !r.failed).length,
      failed: todayRuns.filter((r) => r.failed).length, running: runningCount });
  }
  if (!$("overview-view").hidden) $("page-desc").textContent = ids.length
    ? t("overview.summary_today", { total: todayRuns.length + runningCount, ok: todayRuns.filter((r) => !r.failed).length,
      failed: todayRuns.filter((r) => r.failed).length, running: runningCount })
    : summary;

  // Özet kartlar
  const problems = overview.problems.length;
  $("ov-stats").innerHTML = `
    <div class="stat"><div class="l">${esc(t("overview.stat_machines"))}</div><div class="n">${ids.length}<small>${esc(t("overview.stat_online", { n: online }))}</small></div></div>
    <div class="stat"><div class="l">${esc(t("overview.stat_jobs"))}</div><div class="n">${jobs.length}<small>${esc(t("overview.stat_ok", { n: okJobs }))}</small></div></div>
    <div class="stat ${problems ? "warn" : ""}"><div class="l">${esc(t("overview.problems"))}</div><div class="n">${problems}</div></div>`;

  // Açık sorunlar
  $("ov-prob-note").textContent = overview.problems.length ? t("overview.problems_note") : "";
  $("ov-problems").innerHTML = overview.problems.length
    ? overview.problems.map((p) => `
      <div class="prob">
        <i></i>
        <div><b>${esc(p.machine_name)} · ${esc(t("problem." + p.kind + ".title"))}</b>
          <span>${esc([p.job, problemDetail(p.kind, p.params)].filter(Boolean).join(" · "))}</span></div>
        <small>${esc(durationText(apiNow() - new Date(p.opened_at)))}</small>
        ${p.job_id ? `<button class="edit go" type="button" data-job="${p.job_id}">${esc(t("overview.go_to_job"))}</button>` : ""}
      </div>`).join("")
    : `<div class="empty">${esc(t("overview.problems_empty"))}</div>`;

  // Makineler
  $("ov-machines").innerHTML = ids.length
    ? ids.map((id) => {
        const st = machineState(id);
        const count = jobs.filter((j) => j.machine_id === id).length;
        const active = st.running ? st.row.status.active.length : 0;
        const pending = machineList.some((m) => m.id === id && m.state === "removal_pending");
        const s = serviceStatus(id);
        const meta = [st.row && st.row.status.os, t("jobs.count", { n: count }), pending ? t("machines.pending") : "",
          !st.online ? s.text : active ? t("overview.copying", { n: active }) : ""]
          .filter(Boolean).join(" · ");
        return `<div class="mach">
          <span class="dot ${s.dot}"></span>
          <span class="nm">${esc(machines[id])}</span>
          <span class="st">${esc(st.seen ? agoText(st.seen) : t("overview.never_seen"))}</span>
          <span class="meta">${esc(meta)}</span>
        </div>`;
      }).join("")
    : `<div class="empty">${th("overview.machines_empty", { button: `<b>${esc(t("overview.add_machine"))}</b>` })}</div>`;

  renderRuns(ids, today);
  renderEvents();
}

function renderRuns(ids, today) {
  const day = ovDay || today;
  const d = new Date(day + "T00:00:00");
  $("ov-day").textContent = day === today ? t("time.today") : t("date.day_month", { day: d.getDate(), month: monthName(d.getMonth()) });
  $("ov-next").disabled = day >= today;
  $("ov-daynav").hidden = ovMode !== "day";
  const legend = (cls, key) => `<span><i class="lg ${cls}"></i>${esc(t(key))}</span>`;
  $("ov-legend").innerHTML = legend("ok", "overview.legend_ok") + legend("bad", "overview.legend_failed")
    + legend("live", "overview.legend_running") + (ovMode === "day" ? legend("plan", "overview.legend_planned") : legend("none", "overview.legend_none"));

  if (!jobs.length) { $("ov-runs").innerHTML = `<div class="empty">${th("overview.runs_empty", { button: `<b>${esc(t("overview.add_job"))}</b>` })}</div>`; return; }
  const groups = ids.filter((id) => jobs.some((j) => j.machine_id === id));
  const lane = (j, cells) => `<div class="lane"><span class="lbl mono" title="${esc(jobKey(j))}">${esc(j.source)}</span>${cells}</div>`;
  const head = (id) => {
    const st = machineState(id);
    return `<div class="grp"><span class="dot ${st.online ? "" : "off"}"></span>${esc(machines[id])}${st.offlineProblem ? " · " + esc(t("overview.unreachable")) : ""}</div>`;
  };

  if (ovMode === "14") {
    const days = [...Array(14)].map((_, i) => { const x = new Date(apiNow()); x.setDate(x.getDate() - 13 + i); return dayKey(x); });
    const header = `<div class="lane hours"><span></span><div class="cells">${days.map((k) => `<span>${Number(k.slice(8))}</span>`).join("")}</div></div>`;
    $("ov-runs").innerHTML = header + groups.map((id) => head(id) + jobs.filter((j) => j.machine_id === id).map((j) => {
      const runs = overview.runs.filter((r) => r.job_id === j.id);
      const st = statuses[id] && statuses[id].status.jobs.find((x) => x.id === j.id);
      const cells = days.map((k) => {
        const dayRuns = runs.filter((r) => r.finished.slice(0, 10) === k);
        let cls = "none";
        if (dayRuns.length) cls = dayRuns[dayRuns.length - 1].failed ? "bad" : "ok";
        if (k === today && st && st.state === "running" && machineState(id).online) cls = "live";
        const title = dayRuns.length ? t("overview.day_runs", { date: k, n: dayRuns.length }) : t("overview.day_no_runs", { date: k });
        return `<b class="${cls}" title="${esc(title)}"></b>`;
      }).join("");
      return lane(j, `<div class="cells">${cells}</div>`);
    }).join("")).join("");
    return;
  }

  // Günün zaman çizelgesi
  const start = new Date(day + "T00:00:00").getTime();
  const span = 86400000;
  const pct = (t) => Math.min(100, Math.max(0, (t - start) / span * 100));
  const now = apiNow().getTime();
  const hours = [...Array(12)].map((_, i) => `<span>${pad(i * 2)}</span>`).join("");
  let html = `<div class="lane hours"><span></span><div class="ticks">${hours}</div></div>`;
  html += groups.map((id) => head(id) + jobs.filter((j) => j.machine_id === id).map((j) => {
    let blocks = overview.runs
      .filter((r) => r.job_id === j.id)
      .map((r) => ({ a: new Date(r.started).getTime(), b: new Date(r.finished).getTime(), r }))
      .filter((x) => x.b >= start && x.a < start + span)
      .map((x) => `<i class="run ${x.r.failed ? "bad" : "ok"}" style="left:${pct(x.a)}%;width:${Math.max(0.4, pct(x.b) - pct(x.a))}%"
        title="${esc(t(x.r.failed ? "overview.run_title_failed" : "overview.run_title",
          { start: timeText(x.r.started).slice(11, 16), end: timeText(x.r.finished).slice(11, 16), files: x.r.files, failed: x.r.failed }))}"></i>`)
      .join("");
    const st = statuses[id] && statuses[id].status.jobs.find((x) => x.id === j.id);
    if (day === today && st && st.state === "running" && st.last_run && machineState(id).online) {
      const a = new Date(st.last_run).getTime();
      blocks += `<i class="run live" style="left:${pct(a)}%;width:${Math.max(0.6, pct(now) - pct(a))}%" title="${esc(t("overview.running_title"))}"></i>`;
    }
    if (day === today) {
      const next = nextRun(j.schedule, st && st.last_run);
      if (next && next.getTime() - now > 60000 && dayKey(next) === today) {   // zamanı gelmiş olanlar "planlı" gösterilmez
        blocks += `<i class="run plan" style="left:${pct(next.getTime())}%" title="${esc(t("overview.planned_title", { time: pad(next.getHours()) + ":" + pad(next.getMinutes()) }))}"></i>`;
      }
    }
    return lane(j, `<div class="track">${blocks}</div>`);
  }).join("")).join("");
  if (day === today) html += `<div class="now" style="--x:${pct(now)}"><b>${pad(apiNow().getHours())}:${pad(apiNow().getMinutes())}</b></div>`;
  $("ov-runs").innerHTML = `<div class="tl">${html}</div>`;
}

const EVENT_BAD = new Set(["problem", "run_failed", "removal_waiting", "service_killed", "service_stopped"]);

// Sorunun kısa açıklaması: dil dosyasındaki "problem.<tür>.detail" yazısı (varsa) + hatanın kendisi (varsa)
function problemDetail(kind, params) {
  const values = { ...params };
  for (const name of ["due", "last_seen"]) if (values[name]) values[name] = dateTimeText(new Date(values[name]));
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
  // Makine kuruldu / kaldırıldı: nereden, kim, hangi sürüm
  if (e.kind === "machine_removed") return t(e.params.via.code, e.params.via.params);
  if (["removal_requested", "removal_cancelled", "machine_deleted_pending"].includes(e.kind)) return t("machines.by_user", e.params);
  if (e.kind === "machine_added" && e.params.version) return t("machines.version", e.params);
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
function renderEvents() {
  const day = ovDay || dayKey(apiNow());
  const d = new Date(day + "T00:00:00");
  $("ov-events-day").textContent = day === dayKey(apiNow()) ? t("time.today_lower")
    : t("date.day_month_weekday", { day: d.getDate(), month: monthName(d.getMonth()), weekday: weekdayName(d.getDay()) });
  $("ov-events").innerHTML = overview.events.length
    ? overview.events.map((e) => `
      <div class="ev ${EVENT_BAD.has(e.kind) ? "bad" : ""}">
        <time>${esc(e.time.slice(11, 16))}</time>
        <div><b>${esc(eventText(e))}</b><span>${esc([e.machine_name, eventDetail(e)].filter(Boolean).join(" · "))}</span></div>
      </div>`).join("")
    : `<div class="empty">${esc(t("overview.events_empty"))}</div>`;
}

document.querySelectorAll('input[name="ov-mode"]').forEach((input) => input.addEventListener("change", () => {
  ovMode = input.value;
  renderOverview();
}));
$("ov-prev").addEventListener("click", () => {
  const d = new Date((ovDay || dayKey(apiNow())) + "T00:00:00"); d.setDate(d.getDate() - 1);
  ovDay = dayKey(d); loadOverview();
});
$("ov-next").addEventListener("click", () => {
  const d = new Date((ovDay || dayKey(apiNow())) + "T00:00:00"); d.setDate(d.getDate() + 1);
  ovDay = dayKey(d) >= dayKey(apiNow()) ? null : dayKey(d); loadOverview();
});
$("ov-add-machine").addEventListener("click", () => { currentSettings = "machines"; showTab("settings"); });
$("ov-problems").addEventListener("click", (e) => {
  const btn = e.target.closest(".go");
  if (btn) goToJob(Number(btn.dataset.job));
});
$("ov-add-job").addEventListener("click", () => { showTab("jobs"); openForm(true); });