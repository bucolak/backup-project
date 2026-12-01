; Windows kurulum dosyası (Inno Setup): superbackup-setup.exe
; Derlemek için build.bat'ı çalıştır (önce servisi ve tepsi programını PyInstaller ile exe'ye çevirir, sonra bu betiği derler).
;
; Kurulum adımları: Hoş geldin -> Kurulum kodu -> Kur -> Bitti (ekranlar İngilizce)
; - Kod "Next"e basınca sunucuya sorulur (/machines/enroll/check); geçersizse (ya da kaldırma koduysa) kurulum devam etmez.
; - Servis zaten kuruluysa ve makine hâlâ bir hesaptaysa (servisin yazdığı linked.json) kod sorulmaz: kurulum
;   güncelleme olarak çalışır, kimlik ve ayarlar korunur. Makine hesapta değilse kod yine sorulur.
; - Makineye özel veriler (kimlik, ayarlar, loglar) C:\ProgramData\SuperBackup'ta: sadece SYSTEM girebilir,
;   dosyalar şifreli (DPAPI). Kurulum oraya yazamaz; sunucunun adresini ve kodu {app}\setup.json'a bırakır,
;   servis açılınca kendisi taşır.
; - Servis Nuitka ile derlenmiş: makineye .py dosyası gitmez, hedef türleri programın içinde.
; - Servis Windows servisi olarak kurulur (LocalSystem hesabıyla, bilgisayar açılınca kendiliğinden başlar;
;   çökerse ya da öldürülürse kendiliğinden yeniden başlar).
; - Tepsi programı (saatin yanındaki ikon) her kullanıcı girişinde açılır: About ve Remove.
; - Eski adla kurulmuş sürüm (Yedekleme Servisi / BackupService) varsa önce o kaldırılır.
;
; Kaldırma (her yoldan sonuç aynı: servis, tepsi ikonu ve C:\Program Files\SuperBackup tamamen silinir):
; - Tepsi ikonu › Remove ya da panelden kaldır: servis sunucuya haber verir, removed.flag yazar ve bu kaldırıcıyı
;   sessizce çalıştırır (kod tekrar sorulmaz).
; - Ayarlar › Uygulamalar › Uninstall: kaldırıcı tepsi programının Remove penceresini açar; kod doğru girilmeden
;   kaldırma yapılmaz.

#define AppName "SuperBackup"
#define AppVersion "1.0.0"
; Sunucunun adresi: domain alınınca burası değişir ve kurulum dosyası yeniden derlenir
#define ApiUrl "https://89.252.190.125"
#define ServiceName "superbackup-service"
#define ServiceExe "superbackup-service.exe"
#define TrayExe "superbackup-tray.exe"
; Eski adla kurulmuş sürüm (kurulum onu kaldırır)
#define OldAppId "{09301188-D8E4-4F55-ACE6-1F0DFB194044}"
#define OldServiceName "BackupService"

[Setup]
AppId={{3D1E84F5-267C-4E97-AE27-308A456DE81C}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
DefaultDirName={autopf}\SuperBackup
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
OutputDir=output
OutputBaseFilename=superbackup-setup
SetupIconFile=build\superbackup.ico
UninstallDisplayName={#AppName}
UninstallDisplayIcon={app}\{#ServiceExe}

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"

[Files]
; Nuitka'nın derlediği servis (exe ve gerekenler): build\nuitka\service.dist
Source: "build\nuitka\service.dist\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
; Tepsi programı ayrı klasörde (kendi Python dosyalarıyla): build\dist\superbackup-tray
Source: "build\dist\superbackup-tray\*"; DestDir: "{app}\tray"; Flags: recursesubdirs ignoreversion

[Registry]
; Tepsi programı her kullanıcı girişinde açılsın (kaldırınca bu kayıt da silinir)
Root: HKLM; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "SuperBackup"; ValueData: """{app}\tray\{#TrayExe}"""; Flags: uninsdeletevalue

[Run]
; Kurulum bitince tepsi programı kurulumu yapan kullanıcı için hemen açılır
Filename: "{app}\tray\{#TrayExe}"; Flags: nowait runasoriginaluser

[UninstallRun]
; Kaldırırken: bütün kullanıcıların tepsi programı kapanır, servis durur ve Windows'tan kaydı silinir
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM {#TrayExe}"; Flags: runhidden; RunOnceId: "StopTray"
Filename: "{sys}\net.exe"; Parameters: "stop {#ServiceName}"; Flags: runhidden; RunOnceId: "StopService"
Filename: "{sys}\sc.exe"; Parameters: "delete {#ServiceName}"; Flags: runhidden; RunOnceId: "RemoveService"

[UninstallDelete]
; Kurulumun koymadığı dosyalar da silinir: geride hiçbir şey kalmaz. Veri klasörünü (sadece SYSTEM) servis
; dururken kendisi siler; bu satır bir şey kalırsa diye.
Type: filesandordirs; Name: "{app}"
Type: filesandordirs; Name: "{commonappdata}\SuperBackup"

[Code]
var
  CodePage: TInputQueryWizardPage;
  EnrollCode: String;

// Kod sadece harf, rakam ve tire olabilir (JSON'a güvenle yazılsın)
function CleanCode(S: String): String;
var
  I: Integer;
  C: Char;
begin
  Result := '';
  S := Uppercase(Trim(S));
  for I := 1 to Length(S) do
  begin
    C := S[I];
    if ((C >= 'A') and (C <= 'Z')) or ((C >= '0') and (C <= '9')) or (C = '-') then
      Result := Result + C;
  end;
end;

function ServiceFolder: String;
begin
  Result := AddBackslash(WizardDirValue);
end;

procedure InitializeWizard;
begin
  CodePage := CreateInputQueryPage(wpSelectDir, 'Setup code',
    'Add this computer to your account',
    'Paste the setup code from the panel: Settings > Machines > Add a machine > Create setup code. ' +
    'This computer will be added to that account.');
  CodePage.Add('Setup code:', False);
end;

// Bu bilgisayarda kurulu servis hâlâ bir hesapta mı? Servis bunu {app}\linked.json'a yazar (gizli değil):
// sunucu kimliği kabul ettikçe true, reddederse (makine kaldırılmış, sunucu sıfırlanmış) false.
function MachineInAccount: Boolean;
var
  Body: AnsiString;
begin
  Result := LoadStringFromFile(ServiceFolder + 'linked.json', Body) and (Pos('"in_account":true', String(Body)) > 0);
end;

// Kod sayfası sadece makine bir hesaba bağlı değilse görünür. Bağlıysa kurulum güncelleme olarak çalışır:
// dosyalar yenilenir, kimlik ve ayarlar korunur.
function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (PageID = CodePage.ID) and MachineInAccount;
end;

// Eski bir kimlik var ama sunucuda geçersizse (makine kaldırılmış ya da sunucu sıfırlanmış) sayfada açıklama
procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = CodePage.ID) and FileExists(ServiceFolder + 'linked.json') then
    CodePage.SubCaptionLabel.Caption :=
      'SuperBackup was installed on this computer before, but it is not linked to an account anymore ' +
      '(it was removed, or the server was reset). Create a new setup code in the panel: ' +
      'Settings > Machines > Add a machine, and paste it here.';
end;

// "Next"e basınca kod sunucuya sorulur: geçerli değilse sayfada kalınır
function NextButtonClick(CurPageID: Integer): Boolean;
var
  Http: Variant;
  Code, Answer: String;
  Status: Integer;
begin
  Result := True;
  if CurPageID <> CodePage.ID then
    exit;
  Code := CleanCode(CodePage.Values[0]);
  if Code = '' then
  begin
    MsgBox('Paste the setup code.', mbError, MB_OK);
    Result := False;
    exit;
  end;
  try
    Http := CreateOleObject('WinHttp.WinHttpRequest.5.1');
    Http.Open('POST', '{#ApiUrl}/machines/enroll/check', False);
    Http.SetRequestHeader('Content-Type', 'application/json');
    Http.Send('{"code": "' + Code + '"}');
    Status := Http.Status;
    Answer := Http.ResponseText;
  except
    MsgBox('Cannot reach the server ({#ApiUrl}). Check the internet connection and try again.', mbError, MB_OK);
    Result := False;
    exit;
  end;
  if Status = 200 then
    EnrollCode := Code
  else
  begin
    if Status = 429 then
      MsgBox('Too many wrong codes. Try again in 10 minutes.', mbError, MB_OK)
    else if Pos('removal_code', Answer) > 0 then
      MsgBox('This is a removal code. Create a setup code in the panel: Settings > Machines > Add a machine.',
        mbError, MB_OK)
    else
      MsgBox('This code is not valid: it is wrong, expired or already used. Create a new code in the panel and try again.',
        mbError, MB_OK);
    Result := False;
  end;
end;

// Eski adla kurulmuş sürüm (Yedekleme Servisi): sessizce kaldırılır, klasörü ve servis kaydı silinir
procedure RemoveOldVersion;
var
  Uninstaller: String;
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\net.exe'), 'stop {#OldServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  if RegQueryStringValue(HKLM, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{#OldAppId}_is1',
    'UninstallString', Uninstaller) then
    Exec(RemoveQuotes(Uninstaller), '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART', '', SW_HIDE,
      ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\sc.exe'), 'delete {#OldServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  DelTree(ExpandConstant('{autopf}\BackupService'), True, True, True);
end;

// Dosyalar kopyalanmadan önce: eski sürüm kaldırılır, çalışan servis ve tepsi programı durdurulur
// (exe kullanımdayken üzerine yazılamaz)
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  RemoveOldVersion;
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM {#TrayExe}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\net.exe'), 'stop {#ServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := '';
end;

// Dosyalar kopyalandıktan sonra: ayar dosyaları yazılır, servis kurulur ve başlatılır
procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode, I: Integer;
  Exe: String;
begin
  if CurStep <> ssPostInstall then
    exit;
  // Servise bırakılan bilgiler: sunucunun adresi ve (yeni kurulumsa) kurulum kodu. Servis açılınca bunları
  // veri klasörüne (şifreli) taşır ve bu dosyayı siler. O zamana kadar sadece SYSTEM ve yöneticiler okuyabilir.
  DeleteFile(ServiceFolder + 'removed.flag');
  if EnrollCode <> '' then
  begin
    DeleteFile(ServiceFolder + 'linked.json');   // yeni kimlik alınacak
    SaveStringToFile(ServiceFolder + 'setup.json', '{"api_url": "{#ApiUrl}", "code": "' + EnrollCode + '"}', False);
  end
  else
    SaveStringToFile(ServiceFolder + 'setup.json', '{"api_url": "{#ApiUrl}"}', False);
  Exec(ExpandConstant('{sys}\icacls.exe'), '"' + ServiceFolder + 'setup.json" /inheritance:r /grant:r *S-1-5-18:F *S-1-5-32-544:F',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);

  // Servis kaydı her kurulumda yenilenir (eski kurulumdan kalan, başka yeri gösteren kayıt da silinsin).
  // Windows'un kendi aracıyla (sc): ad, görünen ad, açıklama; bilgisayar açılınca kendiliğinden başlar, SYSTEM hesabıyla.
  Exe := ServiceFolder + '{#ServiceExe}';
  Exec(ExpandConstant('{sys}\sc.exe'), 'delete {#ServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(2000);
  Exec(ExpandConstant('{sys}\sc.exe'), 'create {#ServiceName} binPath= "\"' + Exe + '\"" start= auto obj= LocalSystem ' +
    'DisplayName= "SuperBackup Service"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\sc.exe'), 'description {#ServiceName} "Backs up folders on this computer to the destinations ' +
    'set in the company''s SuperBackup panel. To remove it, use the SuperBackup tray icon (Remove) with a removal code."',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  // Servis çökerse ya da Görev Yöneticisi'nden öldürülürse Windows onu 10 saniye sonra yeniden başlatır
  // (Hizmetler'den durdurulursa durmuş kalır). Yeniden başlayınca servis bunu sunucuya bildirir.
  Exec(ExpandConstant('{sys}\sc.exe'), 'failure {#ServiceName} reset= 86400 actions= restart/10000/restart/10000/restart/10000',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\net.exe'), 'start {#ServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);

  // Servis kodla kaydolunca linked.json'a "hesapta" yazar (en fazla 30 saniye beklenir)
  if EnrollCode <> '' then
  begin
    for I := 1 to 30 do
    begin
      if MachineInAccount then
        exit;
      Sleep(1000);
    end;
    MsgBox('The service is installed and running, but the machine has not been added to the account yet. ' +
      'If it does not appear in the panel within a few minutes, check the machine''s logs in the panel ' +
      'or the Windows Event Viewer.', mbInformation, MB_OK);
  end;
end;

// ---------------- Kaldırma ----------------
// Servis kaldırmayı sunucuya onaylattıysa (tepsi ikonu ya da panel) removed.flag yazar: kod tekrar sorulmaz.
// Yoksa (Ayarlar › Uygulamalar › Uninstall) tepsi programının Remove penceresi açılır: kod sunucuda kontrol
// edilir, doğruysa sunucuya haber verilir ve kaldırma devam eder. Pencere kapatılırsa hiçbir şey silinmez.
// Kodu servis kontrol ettiği için servisin çalışıyor olması gerekir (kaldırıcı önce başlatmayı dener).
function InitializeUninstall: Boolean;
var
  ResultCode: Integer;
begin
  Result := FileExists(ExpandConstant('{app}\removed.flag'));
  if Result or UninstallSilent then
    exit;
  Exec(ExpandConstant('{sys}\net.exe'), 'start {#ServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := Exec(ExpandConstant('{app}\tray\{#TrayExe}'), '--remove', '', SW_SHOW, ewWaitUntilTerminated, ResultCode)
    and (ResultCode = 0);
end;
