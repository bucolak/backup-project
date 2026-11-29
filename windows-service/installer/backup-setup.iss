; Windows kurulum dosyası (Inno Setup): backup-setup.exe
; Derlemek için build.bat'ı çalıştır (önce servisi PyInstaller ile exe'ye çevirir, sonra bu betiği derler).
;
; Kurulum adımları: Hoş geldin -> Kurulum kodu -> Kur -> Bitti
; - Kod "İleri"ye basınca sunucuya sorulur (/machines/enroll/check); geçersizse kurulum devam etmez.
; - Servis zaten kuruluysa (machine.json varsa) kod sorulmaz: kurulum güncelleme olarak çalışır,
;   makinenin kimliği ve ayarları korunur.
; - Servis Windows servisi olarak kurulur (LocalSystem hesabıyla, bilgisayar açılınca kendiliğinden başlar).

#define AppName "Yedekleme Servisi"
#define AppVersion "1.0"
; Sunucunun adresi: domain alınınca burası değişir ve kurulum dosyası yeniden derlenir
#define ApiUrl "https://89.252.190.125"
#define ServiceName "BackupService"
#define ServiceExe "backup-service.exe"

[Setup]
AppId={{09301188-D8E4-4F55-ACE6-1F0DFB194044}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={autopf}\BackupService
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
OutputDir=output
OutputBaseFilename=backup-setup
UninstallDisplayName={#AppName}

[Languages]
Name: "tr"; MessagesFile: "compiler:Languages\Turkish.isl"

[Files]
; PyInstaller'ın ürettiği servis (exe ve Python'un kendisi): build\dist\backup-service
Source: "build\dist\backup-service\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
; Hedef türleri: servis targets\ klasöründeki türleri listeler
Source: "..\service\targets\*"; DestDir: "{app}\targets"; Excludes: "__pycache__"; Flags: recursesubdirs ignoreversion

[UninstallRun]
Filename: "{sys}\net.exe"; Parameters: "stop {#ServiceName}"; Flags: runhidden; RunOnceId: "StopService"
Filename: "{app}\{#ServiceExe}"; Parameters: "remove"; Flags: runhidden; RunOnceId: "RemoveService"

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
  CodePage := CreateInputQueryPage(wpSelectDir, 'Kurulum kodu',
    'Bu bilgisayarı hesabına eklemek için',
    'Paneldeki Ayarlar > Makineler > Makine ekle bölümünde oluşturduğun kurulum kodunu yapıştır. ' +
    'Makine bu koda ait hesaba eklenir.');
  CodePage.Add('Kurulum kodu:', False);
end;

// Servis zaten kuruluysa (güncelleme) kod sorulmaz
function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (PageID = CodePage.ID) and FileExists(ServiceFolder + 'machine.json');
end;

// "İleri"ye basınca kod sunucuya sorulur: geçerli değilse sayfada kalınır
function NextButtonClick(CurPageID: Integer): Boolean;
var
  Http: Variant;
  Code: String;
  Status: Integer;
begin
  Result := True;
  if CurPageID <> CodePage.ID then
    exit;
  Code := CleanCode(CodePage.Values[0]);
  if Code = '' then
  begin
    MsgBox('Kurulum kodunu yapıştır.', mbError, MB_OK);
    Result := False;
    exit;
  end;
  try
    Http := CreateOleObject('WinHttp.WinHttpRequest.5.1');
    Http.Open('POST', '{#ApiUrl}/machines/enroll/check', False);
    Http.SetRequestHeader('Content-Type', 'application/json');
    Http.Send('{"code": "' + Code + '"}');
    Status := Http.Status;
  except
    MsgBox('Sunucuya ulaşılamadı ({#ApiUrl}). İnternet bağlantısını kontrol edip tekrar dene.', mbError, MB_OK);
    Result := False;
    exit;
  end;
  if Status = 200 then
    EnrollCode := Code
  else
  begin
    if Status = 429 then
      MsgBox('Çok fazla yanlış deneme yapıldı. 10 dakika sonra tekrar dene.', mbError, MB_OK)
    else
      MsgBox('Bu kod geçerli değil: yanlış, süresi dolmuş ya da kullanılmış. Panelden yeni kod oluşturup tekrar dene.',
        mbError, MB_OK);
    Result := False;
  end;
end;

// Dosyalar kopyalanmadan önce: çalışan servis durdurulur (exe kullanımdayken üzerine yazılamaz)
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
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
  SaveStringToFile(ServiceFolder + 'server.json', '{"api_url": "{#ApiUrl}"}', False);
  if EnrollCode <> '' then
  begin
    // Yeni kodla yeni kimlik: eski kimlik (varsa) kenara alınır
    if FileExists(ServiceFolder + 'machine.json') then
    begin
      DeleteFile(ServiceFolder + 'machine.json.old');
      RenameFile(ServiceFolder + 'machine.json', ServiceFolder + 'machine.json.old');
    end;
    SaveStringToFile(ServiceFolder + 'enroll.json', '{"code": "' + EnrollCode + '"}', False);
  end;

  // Servis kaydı her kurulumda yenilenir (eski kurulumdan kalan, başka yeri gösteren kayıt da silinsin)
  Exe := ServiceFolder + '{#ServiceExe}';
  Exec(Exe, 'remove', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(2000);
  Exec(Exe, '--startup auto install', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\net.exe'), 'start {#ServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);

  // Servis kodla kaydolunca machine.json oluşur (en fazla 30 saniye beklenir)
  if EnrollCode <> '' then
  begin
    for I := 1 to 30 do
    begin
      if FileExists(ServiceFolder + 'machine.json') then
        exit;
      Sleep(1000);
    end;
    MsgBox('Servis kuruldu ve çalışıyor ama makine henüz hesaba eklenmedi. ' +
      'Birkaç dakika içinde panelde görünmezse servisin loguna bak: ' + ServiceFolder + 'logs',
      mbInformation, MB_OK);
  end;
end;
