; Windows kurulum dosyası (Inno Setup): superbackup-setup.exe
; Derlemek için build.bat'ı çalıştır (önce servisi Nuitka ile derler, sonra bu betiği derler).
; Servis derlenmiş: makineye .py dosyası gitmez, hedef türleri (targets) programın içinde.
;
; Kurulum adımları: Hoş geldin -> Kurulum kodu -> Kur -> Bitti
; - Kod "İleri"ye basınca sunucuya sorulur (/machines/enroll/check); geçersizse kurulum devam etmez.
; - Servis zaten kuruluysa (Windows'ta superbackup-service kayıtlıysa) kod sorulmaz: kurulum güncelleme
;   olarak çalışır, makinenin kimliği ve ayarları korunur.
; - Program klasörüne ({app}) sadece SYSTEM ve yöneticiler girebilir; normal kullanıcılar açamaz.
; - Makineye özel veriler (kimlik, ayarlar, durum, loglar) C:\ProgramData\SuperBackup'ta: oraya sadece
;   SYSTEM (servis) girebilir; kurulum da giremez. Kurulum sunucunun adresini (server.json) ve kodu (enroll.json)
;   {app}'a bırakır, servis açılınca kendisi taşır.
; - Servis Windows servisi olarak kurulur (LocalSystem hesabıyla, bilgisayar açılınca kendiliğinden başlar).
; - Ad: servis "superbackup-service" (Hizmetler'de "SuperBackup Service"), klasör C:\Program Files\SuperBackup.
;   Eski adla kurulmuşsa (BackupService, C:\Program Files\BackupService) eski servis kaldırılır; makinenin
;   kimliği ve ayarları yeni klasöre taşınır, yani güncellemede kod sorulmaz.

#define AppName "SuperBackup"
#define AppVersion "1.0"
; Sunucunun adresi: domain alınınca burası değişir ve kurulum dosyası yeniden derlenir
#define ApiUrl "https://89.252.190.125"
#define ServiceName "superbackup-service"
#define ServiceExe "superbackup-service.exe"
; Eski ad ve klasör (bu sürümden önce): kurulum bunları kaldırır
#define OldServiceName "BackupService"
#define OldFolder "BackupService"

[Setup]
AppId={{09301188-D8E4-4F55-ACE6-1F0DFB194044}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={autopf}\SuperBackup
; Eski kurulumun klasörü (BackupService) değil, her zaman yeni klasör kullanılsın
UsePreviousAppDir=no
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
UninstallDisplayName={#AppName}

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"

[Files]
; Nuitka'nın derlediği servis (exe ve gerekenler): build\nuitka\service.dist
Source: "build\nuitka\service.dist\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[UninstallRun]
; Kaldırıcı veri klasörüne (sadece SYSTEM) giremez: "kaldırılıyor" notu bırakır, servisi başlatıp durdurur; servis
; notu görünce veri klasörünü kendisi siler. Sonra servis Windows'tan silinir.
Filename: "{cmd}"; Parameters: "/c type nul > ""{app}\uninstall.flag"""; Flags: runhidden; RunOnceId: "UninstallFlag"
Filename: "{sys}\net.exe"; Parameters: "start {#ServiceName}"; Flags: runhidden; RunOnceId: "StartForCleanup"
Filename: "{sys}\net.exe"; Parameters: "stop {#ServiceName}"; Flags: runhidden; RunOnceId: "StopService"
Filename: "{sys}\sc.exe"; Parameters: "delete {#ServiceName}"; Flags: runhidden; RunOnceId: "RemoveService"

[UninstallDelete]
; Kurulumun kopyalamadığı ama {app}'ta oluşan dosyalar da (not, servise bırakılan dosyalar) silinsin
Type: filesandordirs; Name: "{app}"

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

// Eski adla kurulmuş sürümün klasörü (C:\Program Files\BackupService)
function OldServiceFolder: String;
begin
  Result := AddBackslash(ExpandConstant('{autopf}\{#OldFolder}'));
end;

procedure InitializeWizard;
begin
  CodePage := CreateInputQueryPage(wpSelectDir, 'Setup code',
    'Add this computer to your account',
    'Paste the setup code you created in the panel: Settings > Machines > Add a machine. ' +
    'This computer will be added to the account the code belongs to.');
  CodePage.Add('Setup code:', False);
end;

// Servis zaten kuruluysa (güncelleme; eski adla kurulmuş olsa da) kod sorulmaz. Kimlik dosyası artık kurulumun
// giremediği veri klasöründe; o yüzden servisin Windows'ta kayıtlı olup olmadığına bakılır.
function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (PageID = CodePage.ID) and
    (RegKeyExists(HKLM, 'SYSTEM\CurrentControlSet\Services\{#ServiceName}') or
     FileExists(OldServiceFolder + 'machine.json'));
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
    else
      MsgBox('This code is not valid: it is wrong, expired or already used. Create a new code in the panel and try again.',
        mbError, MB_OK);
    Result := False;
  end;
end;

// Eski adla kurulmuş sürüm: servisi durdurulup Windows'tan silinir. Makinenin kimliği ve ayarları yeni klasöre
// taşınır (yeni klasörde yoksa), sonra eski klasör silinir.
procedure MoveOldVersion;
var
  ResultCode: Integer;
  Name: String;
  Names: TArrayOfString;
  I: Integer;
begin
  if not DirExists(OldServiceFolder) then
    exit;
  Exec(ExpandConstant('{sys}\net.exe'), 'stop {#OldServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\sc.exe'), 'delete {#OldServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  ForceDirectories(ServiceFolder);
  SetArrayLength(Names, 4);
  Names[0] := 'machine.json';
  Names[1] := 'config.json';
  Names[2] := 'state.json';
  Names[3] := 'history.json';
  for I := 0 to GetArrayLength(Names) - 1 do
  begin
    Name := Names[I];
    if FileExists(OldServiceFolder + Name) and not FileExists(ServiceFolder + Name) then
      RenameFile(OldServiceFolder + Name, ServiceFolder + Name);   // aynı diskte: taşır
  end;
  DelTree(OldServiceFolder, True, True, True);
end;

// Güncellemede önceki sürümün program dosyaları silinir (eski PyInstaller sürümünün Python dosyaları ve
// targets\*.py kalmasın). .json dosyaları kalır: servis açılınca veri klasörüne taşır (eski sürümün kimliği,
// ayarları).
procedure RemoveOldProgramFiles;
var
  Found: TFindRec;
begin
  if not FindFirst(ServiceFolder + '*', Found) then
    exit;
  try
    repeat
      if (Found.Name <> '.') and (Found.Name <> '..') then
      begin
        if Found.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0 then
          DelTree(ServiceFolder + Found.Name, True, True, True)
        else if Lowercase(ExtractFileExt(Found.Name)) <> '.json' then
          DeleteFile(ServiceFolder + Found.Name);
      end;
    until not FindNext(Found);
  finally
    FindClose(Found);
  end;
end;

// Dosyalar kopyalanmadan önce: çalışan servis durdurulur (exe kullanımdayken üzerine yazılamaz), önceki sürümün
// program dosyaları silinir, eski adla kurulmuş sürüm taşınır
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\net.exe'), 'stop {#ServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  RemoveOldProgramFiles;
  MoveOldVersion;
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
  // Program klasörüne sadece SYSTEM (servis) ve yöneticiler girebilsin; normal kullanıcılar klasörü açamaz.
  // Önce klasörün izinleri sıfırlanır (önceden elle eklenen izinler de gitsin), sonra sadece bu ikisine verilir.
  // Adlar Windows'un diline göre değiştiği için (Administrators / Yöneticiler) numaralarıyla yazılır:
  // S-1-5-18 = SYSTEM, S-1-5-32-544 = yöneticiler
  Exec(ExpandConstant('{sys}\icacls.exe'), '"' + ExpandConstant('{app}') + '" /reset /t /q', '', SW_HIDE,
    ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\icacls.exe'), '"' + ExpandConstant('{app}') + '" /inheritance:r /grant:r ' +
    '*S-1-5-18:(OI)(CI)F *S-1-5-32-544:(OI)(CI)F /q', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);

  // Servise bırakılanlar: sunucunun adresi ve (yeni kurulumsa) kod. Servis açılınca veri klasörüne taşır;
  // kod verildiyse eski kimliği de siler (makine bu kodla yeni kimlik alır).
  SaveStringToFile(ServiceFolder + 'server.json', '{"api_url": "{#ApiUrl}"}', False);
  if EnrollCode <> '' then
    SaveStringToFile(ServiceFolder + 'enroll.json', '{"code": "' + EnrollCode + '"}', False);

  // Servis kaydı her kurulumda yenilenir (eski kurulumdan kalan, başka yeri gösteren kayıt da silinsin).
  // Windows'un kendi aracıyla (sc.exe): ad, görünen ad, açıklama; bilgisayar açılınca kendiliğinden başlar,
  // SYSTEM hesabıyla çalışır.
  Exe := ServiceFolder + '{#ServiceExe}';
  Exec(ExpandConstant('{sys}\sc.exe'), 'delete {#ServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(2000);
  Exec(ExpandConstant('{sys}\sc.exe'), 'create {#ServiceName} binPath= "\"' + Exe + '\"" start= auto obj= LocalSystem ' +
    'DisplayName= "SuperBackup Service"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\sc.exe'), 'description {#ServiceName} "Backs up folders on this computer to the destinations ' +
    '(local disk, pCloud, Google Drive) set in the company''s SuperBackup panel. Backups run on the schedule set in the panel."',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\net.exe'), 'start {#ServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);

  // Servis açılınca bırakılan dosyaları alır (en fazla 30 saniye beklenir). Almadıysa servis başlayamamıştır.
  for I := 1 to 30 do
  begin
    if not FileExists(ServiceFolder + 'server.json') then
      exit;
    Sleep(1000);
  end;
  MsgBox('The service was installed but it did not start. Check it in Services (SuperBackup Service) ' +
    'or in the Windows Event Viewer.', mbInformation, MB_OK);
end;
