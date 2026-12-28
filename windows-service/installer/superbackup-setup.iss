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
; Sürüm build.bat'ten gelir (service.py'deki VERSION: /DAppVersion=...); elle derlenirse bu kullanılır
#ifndef AppVersion
  #define AppVersion "1.1"
#endif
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
; İkon (build.bat'te make_icon.py üretir): kurulum dosyası ve Ayarlar > Uygulamalar'daki kayıt.
; Uygulamalar listesi ikonu kullanıcının hesabıyla okur: program klasörü kilitli olduğu için servis exe'si değil,
; kullanıcıların okuyabildiği tepsi programı gösterilir (aynı ikon).
SetupIconFile=build\superbackup.ico
UninstallDisplayIcon={app}\tray\superbackup-tray.exe

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"

[Files]
; Nuitka'nın derlediği servis (exe ve gerekenler): build\nuitka\service.dist
Source: "build\nuitka\service.dist\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
; Tepsi ikonu (saatin yanında: About, Remove): build\nuitka\tray.dist
Source: "build\nuitka\tray.dist\*"; DestDir: "{app}\tray"; Flags: recursesubdirs ignoreversion
; Yarım kalan güncellemede açılışta eski sürümü geri koyan betik (Görev Zamanlayıcı çalıştırır): program klasörünün
; dışında, kurulum onu silip yeniden yazarken de yerinde kalsın
Source: "recover.cmd"; DestDir: "{app}.recover"; Flags: ignoreversion

[Registry]
; Tepsi ikonu bilgisayara giriş yapan her kullanıcıda açılışta çalışsın (kaldırılınca bu kayıt da silinir)
Root: HKLM; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "SuperBackupTray"; ValueData: """{app}\tray\superbackup-tray.exe"""; Flags: uninsdeletevalue

[UninstallDelete]
; Kurulumun kopyalamadığı ama {app}'ta oluşan dosyalar da (not, servise bırakılan dosyalar) silinsin
Type: filesandordirs; Name: "{app}"
; Güncelleme yedeği ve kurtarma betiği
Type: filesandordirs; Name: "{app}.old"
Type: filesandordirs; Name: "{app}.recover"

[Code]
var
  CodePage: TInputQueryWizardPage;
  EnrollCode: String;
  HaveBackup: Boolean;   // güncellemede eski program dosyaları {app}.old'a kopyalandı (yeni sürüm açılmazsa geri konur)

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

// Güncellemede eski sürüme dönüş (Linux'taki install.sh ile aynı): program dosyaları {app}.old'a yedeklenir; yeni
// sürüm 90 saniyede açılmazsa geri konur. Kurulum sürerken {app}.recover\installing durur: kurulum yarıda kalırsa
// (bilgisayar kapandı) açılışta recover.cmd onu görüp eski sürümü geri koyar.
function BackupFolder: String;
begin
  Result := RemoveBackslash(ServiceFolder) + '.old';
end;

function RecoverFolder: String;
begin
  Result := RemoveBackslash(ServiceFolder) + '.recover\';
end;

procedure BackupProgramFiles;
var
  ResultCode: Integer;
begin
  HaveBackup := False;
  if not RegKeyExists(HKLM, 'SYSTEM\CurrentControlSet\Services\{#ServiceName}') then
    exit;   // yeni kurulum: geri dönülecek sürüm yok
  // Önceki kurulum yarıda kalmışsa program klasörü bozuk olabilir: sağlam yedeğin üstüne yazılmaz, o kullanılır
  if FileExists(RecoverFolder + 'installing') and FileExists(BackupFolder + '\{#ServiceExe}') then
  begin
    HaveBackup := True;
    exit;
  end;
  if not FileExists(ServiceFolder + '{#ServiceExe}') then
    exit;
  Exec(ExpandConstant('{cmd}'), '/c rmdir /s /q "' + BackupFolder + '"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  // robocopy: 8'den küçük sonuç başarılı demek
  if Exec(ExpandConstant('{sys}\robocopy.exe'), '"' + RemoveBackslash(ServiceFolder) + '" "' + BackupFolder +
      '" /E /XF *.json *.flag /R:1 /W:1 /NFL /NDL /NJH /NJS', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    HaveBackup := ResultCode < 8;
end;

procedure MarkInstalling;
begin
  ForceDirectories(RecoverFolder);
  SaveStringToFile(RecoverFolder + 'installing', '', False);
  SaveStringToFile(RecoverFolder + 'version', '{#AppVersion}', False);
end;

// Dosyalar kopyalanmadan önce: çalışan servis durdurulur (exe kullanımdayken üzerine yazılamaz), önceki sürümün
// program dosyaları yedeklenip silinir, eski adla kurulmuş sürüm taşınır
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  // Güncelleme notu: servis durdurulurken bunu görür, "servis elle durduruldu" diye haber vermez
  if DirExists(ServiceFolder) then
    SaveStringToFile(ServiceFolder + 'update.flag', '', False);
  Exec(ExpandConstant('{sys}\net.exe'), 'stop {#ServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  // Açık tepsi ikonları kapatılır (bütün kullanıcılarda): dosyaları kullanımdayken üzerine yazılamaz
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM superbackup-tray.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  BackupProgramFiles;
  if HaveBackup then
    MarkInstalling;   // buradan sonra yarıda kalırsa açılışta eski sürüm geri konur
  RemoveOldProgramFiles;
  MoveOldVersion;
  Result := '';
end;

// Servis kaydı: Windows'un kendi aracıyla (sc.exe): ad, görünen ad, açıklama; bilgisayar açılınca kendiliğinden
// başlar, SYSTEM hesabıyla çalışır. Kayıt varsa silinmez, güncellenir (eski kurulumdan kalan, başka yeri gösteren
// kayıt da düzelir): silinip yeniden yapılsaydı arada bilgisayar kapanırsa servis hiç kalmazdı.
procedure RegisterAndStartService;
var
  ResultCode: Integer;
  Exe: String;
begin
  Exe := ServiceFolder + '{#ServiceExe}';
  if RegKeyExists(HKLM, 'SYSTEM\CurrentControlSet\Services\{#ServiceName}') then
    Exec(ExpandConstant('{sys}\sc.exe'), 'config {#ServiceName} binPath= "\"' + Exe + '\"" start= auto obj= LocalSystem ' +
      'DisplayName= "SuperBackup Service"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode)
  else
    Exec(ExpandConstant('{sys}\sc.exe'), 'create {#ServiceName} binPath= "\"' + Exe + '\"" start= auto obj= LocalSystem ' +
      'DisplayName= "SuperBackup Service"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  // Servis beklenmedik şekilde kapanırsa (zorla öldürülme, çökme) Windows 1 dakika sonra yeniden başlatır; servis
  // açılınca bunu fark edip panele bildirir. Hata sayacı 1 günde sıfırlanır.
  Exec(ExpandConstant('{sys}\sc.exe'), 'failure {#ServiceName} reset= 86400 actions= restart/60000/restart/60000/restart/60000',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\sc.exe'), 'description {#ServiceName} "Backs up folders on this computer to the destinations ' +
    '(local disk, pCloud, Google Drive) set in the company''s SuperBackup panel. Backups run on the schedule set in the panel."',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\net.exe'), 'start {#ServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

// Yeni sürüm açılmadı: eski program dosyaları geri konur, eski sürüm başlar. Servis açılınca not dosyasını görür,
// "geri dönüldü" diye loglar ve sunucuya bildirir (dağıtım sayacı).
procedure RestoreBackup;
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\net.exe'), 'stop {#ServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  RemoveOldProgramFiles;
  Exec(ExpandConstant('{sys}\robocopy.exe'), '"' + BackupFolder + '" "' + RemoveBackslash(ServiceFolder) +
    '" /E /R:1 /W:1 /NFL /NDL /NJH /NJS', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  SaveStringToFile(ServiceFolder + 'update-rolled-back.flag', '{#AppVersion}', False);
  RegisterAndStartService;
  DeleteFile(RecoverFolder + 'installing');
end;

// Dosyalar kopyalandıktan sonra: ayar dosyaları yazılır, servis kurulur ve başlatılır
procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode, I: Integer;
begin
  if CurStep = ssDone then
  begin
    // Kaldırıcı herkes tarafından başlatılabilsin: Ayarlar > Uygulamalar onu önce normal kullanıcı olarak açar,
    // kaldırıcı kendi dosyalarını (unins000.exe, .dat) okuyup sonra yönetici izni ister. Klasör kilitli olduğu için
    // kullanıcılara (S-1-5-32-545): klasörün kendisine sadece içine girme / dosya adlarını görme (alt dosyalara
    // geçmez) ve kaldırıcının dosyalarına okuma-çalıştırma izni verilir. Diğer dosyalar kilitli kalır.
    // Kaldırıcı bu adımda kesin oluşmuş olur.
    Exec(ExpandConstant('{sys}\icacls.exe'), '"' + ExpandConstant('{app}') + '" /grant *S-1-5-32-545:RX /q',
      '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Exec(ExpandConstant('{sys}\icacls.exe'), '"' + ExpandConstant('{app}') + '\unins*.*" /grant *S-1-5-32-545:RX /q',
      '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    exit;
  end;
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
  // Tepsi ikonu her kullanıcının kendi oturumunda çalışır: kullanıcılara (S-1-5-32-545) program klasörünün içinden
  // geçme (alt dosyalara geçmez) ve tray klasörüne (içindekilerle) okuma-çalıştırma izni. Diğer dosyalar kilitli kalır.
  Exec(ExpandConstant('{sys}\icacls.exe'), '"' + ExpandConstant('{app}') + '" /grant *S-1-5-32-545:RX /q',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\icacls.exe'), '"' + ExpandConstant('{app}') + '\tray" /grant *S-1-5-32-545:(OI)(CI)RX /t /q',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  // Tepsi ikonu kurulumu yapan kullanıcıda hemen açılsın (sessiz kurulumda değil; diğer kullanıcılarda girişte açılır).
  // İzinler verildikten sonra açılmalı: [Run] bölümü bu adımdan önce çalıştığı için güncellemede yeni tray klasörüne
  // kullanıcı izni henüz yoktu ("Access is denied"). Bu yüzden burada açılıyor.
  if not WizardSilent then
    ExecAsOriginalUser(ExpandConstant('{app}\tray\superbackup-tray.exe'), '', '', SW_SHOWNORMAL, ewNoWait, ResultCode);

  // Servise bırakılanlar: sunucunun adresi ve (yeni kurulumsa) kod. Servis açılınca veri klasörüne taşır;
  // kod verildiyse eski kimliği de siler (makine bu kodla yeni kimlik alır).
  SaveStringToFile(ServiceFolder + 'server.json', '{"api_url": "{#ApiUrl}"}', False);
  if EnrollCode <> '' then
    SaveStringToFile(ServiceFolder + 'enroll.json', '{"code": "' + EnrollCode + '"}', False);

  DeleteFile(ServiceFolder + 'started-{#AppVersion}.flag');
  RegisterAndStartService;
  // Açılışta kurtarma görevi (her kurulumda yenilenir): yarım kalan güncellemede eski sürümü geri koyar
  Exec(ExpandConstant('{sys}\schtasks.exe'), '/Create /TN "SuperBackup Recover" /TR "\"' + RecoverFolder +
    'recover.cmd\"" /SC ONSTART /RU SYSTEM /RL HIGHEST /F', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);

  // Yeni sürüm açıldı mı: servis tamamen açılınca started-<sürüm>.flag yazar (en fazla 90 saniye beklenir)
  for I := 1 to 90 do
  begin
    if FileExists(ServiceFolder + 'started-{#AppVersion}.flag') then
    begin
      DeleteFile(RecoverFolder + 'installing');
      if HaveBackup then
        Exec(ExpandConstant('{cmd}'), '/c rmdir /s /q "' + BackupFolder + '"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
      exit;
    end;
    Sleep(1000);
  end;
  // Açılmadı. Güncellemeyse eski sürüm geri konur; sessiz kurulumda (otomatik güncelleme) pencere açılmaz
  if HaveBackup then
  begin
    RestoreBackup;
    SuppressibleMsgBox('The new version did not start, so the previous version was restored. Check the Windows ' +
      'Event Viewer for details.', mbError, MB_OK, IDOK);
  end
  else
    SuppressibleMsgBox('The service was installed but it did not start. Check it in Services (SuperBackup Service) ' +
      'or in the Windows Event Viewer.', mbInformation, MB_OK, IDOK);
end;


// ---------------- Kaldırma ----------------
// Makinede elle kaldırma (Ayarlar > Uygulamalar) kaldırma kodu ister: panelde Settings > Machines > Removal code.
// Kod sunucuya sorulur (/removal-codes/check); yanlışsa ya da sunucuya ulaşılamazsa kaldırma başlamaz.
// Sessiz kaldırmada kod parametreyle verilir: unins000.exe /VERYSILENT /CODE=XXXX-XXXX-XXXX
// Panelden kaldırmada (çöp kutusu) kaldırıcıyı servis çalıştırır, kod sorulmaz.
var
  RemovalCode: String;
  HttpError: String;   // sunucuya ulaşılamadığında hatanın ayrıntısı (mesajda gösterilir)

// Makinenin numarası: servis Windows kayıt defterine yazar (gizli değil; gizli anahtar veri klasöründe)
function MachineId: String;
var
  Value: String;
begin
  Result := '';
  if RegQueryStringValue(HKLM, 'SOFTWARE\SuperBackup', 'MachineId', Value) then
    Result := Value;
end;

// Panelden kaldırma mı: servis kaldırıcıyı /PANELREMOVAL ile çalıştırır ve veri klasörüne not bırakır. Kaldırıcı
// servisin altında SYSTEM olarak çalıştığı için o notu görebilir; elle çalıştıran yönetici göremez.
function IsPanelRemoval: Boolean;
begin
  Result := (ExpandConstant('{param:PANELREMOVAL|0}') = '1') or
    FileExists(ExpandConstant('{commonappdata}\SuperBackup\panel-removal'));
end;

// Sunucuya kod gönderir (Path: /removal-codes/check ya da /removal-codes/use). Sonuç: HTTP durumu; -1 sunucuya
// ulaşılamadı. check: 200 geçerli (kod boşken 200: bu makine için kod gerekmiyor), 400 geçersiz / kod gerekli,
// 429 çok yanlış deneme.
function SendRemovalCode(Path, Id, Code: String): Integer;
var
  Http: Variant;
begin
  try
    Http := CreateOleObject('WinHttp.WinHttpRequest.5.1');
    Http.Open('POST', '{#ApiUrl}' + Path, False);
    Http.SetRequestHeader('Content-Type', 'application/json');
    Http.Send('{"machine_id": "' + Id + '", "code": "' + Code + '"}');
    Result := Http.Status;
  except
    HttpError := GetExceptionMessage;
    Result := -1;
  end;
end;

function CheckRemovalCode(Id, Code: String): Integer;
begin
  Result := SendRemovalCode('/removal-codes/check', Id, Code);
end;

// Kod sorulan küçük pencere. False: kullanıcı vazgeçti
function AskRemovalCode(var Code: String): Boolean;
var
  Form: TSetupForm;
  Info: TNewStaticText;
  Edit: TNewEdit;
  OkButton, CancelButton: TNewButton;
begin
  // Inno Setup 6.6+: genişlik ve yükseklik verilir (ölçeklemeyi kendisi yapar), pencere bu boyutta kalır
  Form := CreateCustomForm(400, 150, True, True);
  try
    Form.Caption := 'Uninstall {#AppName}';

    Info := TNewStaticText.Create(Form);
    Info.Parent := Form;
    Info.AutoSize := False;
    Info.WordWrap := True;
    Info.Left := ScaleX(16);
    Info.Top := ScaleY(16);
    Info.Width := Form.ClientWidth - ScaleX(32);
    Info.Height := ScaleY(48);
    Info.Caption := 'Enter the removal code to uninstall {#AppName}. Get it in the SuperBackup panel: ' +
      'Settings > Machines > Removal code (next to this computer).';

    Edit := TNewEdit.Create(Form);
    Edit.Parent := Form;
    Edit.Left := ScaleX(16);
    Edit.Top := ScaleY(70);
    Edit.Width := Form.ClientWidth - ScaleX(32);

    OkButton := TNewButton.Create(Form);
    OkButton.Parent := Form;
    OkButton.Caption := 'Uninstall';
    OkButton.ModalResult := mrOk;
    OkButton.Default := True;
    OkButton.Width := ScaleX(88);
    OkButton.Height := ScaleY(26);
    OkButton.Top := ScaleY(110);
    OkButton.Left := Form.ClientWidth - ScaleX(16 + 88 + 8 + 88);

    CancelButton := TNewButton.Create(Form);
    CancelButton.Parent := Form;
    CancelButton.Caption := 'Cancel';
    CancelButton.ModalResult := mrCancel;
    CancelButton.Cancel := True;
    CancelButton.Width := ScaleX(88);
    CancelButton.Height := ScaleY(26);
    CancelButton.Top := ScaleY(110);
    CancelButton.Left := Form.ClientWidth - ScaleX(16 + 88);

    Form.ActiveControl := Edit;
    Result := Form.ShowModal = mrOk;
    Code := CleanCode(Edit.Text);
  finally
    Form.Free;
  end;
end;

// Kaldırma başlamadan: kod sorulur ve sunucuda doğrulanır. False: kaldırma yapılmaz
function InitializeUninstall: Boolean;
var
  Id: String;
  Status: Integer;
begin
  Result := True;
  if IsPanelRemoval then
    exit;
  Id := MachineId;
  if Id = '' then
    exit;   // makine hiç kaydolmamış (kod girilmeden yarım kalan kurulum): kod sorulmaz
  RemovalCode := CleanCode(ExpandConstant('{param:CODE|}'));
  // Önce kodsuz sorulur: makine artık hiçbir hesapta değilse (panelden çıkmış) kod gerekmez
  if RemovalCode = '' then
  begin
    Status := CheckRemovalCode(Id, '');
    if Status = 200 then
      exit;
  end;
  while True do
  begin
    if RemovalCode = '' then
    begin
      if UninstallSilent then
      begin
        Result := False;   // sessiz kaldırmada kod /CODE= ile verilmeli
        exit;
      end;
      if not AskRemovalCode(RemovalCode) then
      begin
        Result := False;
        exit;
      end;
      if RemovalCode = '' then
        continue;
    end;
    Status := CheckRemovalCode(Id, RemovalCode);
    if Status = 200 then
      exit;
    if Status = -1 then
    begin
      SuppressibleMsgBox('Cannot reach the server ({#ApiUrl}). Uninstalling needs an internet connection to check ' +
        'the removal code. Connect to the internet and try again.' + #13#10#13#10 + 'Details: ' + HttpError,
        mbError, MB_OK, IDOK);
      Result := False;
      exit;
    end;
    if Status = 429 then
    begin
      SuppressibleMsgBox('Too many wrong codes. Try again in 10 minutes.', mbError, MB_OK, IDOK);
      Result := False;
      exit;
    end;
    SuppressibleMsgBox('This removal code is not valid: it is wrong, expired or already used. ' +
      'Get a new code in the panel and try again.', mbError, MB_OK, IDOK);
    if UninstallSilent then
    begin
      Result := False;
      exit;
    end;
    RemovalCode := '';
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
begin
  if CurUninstallStep = usUninstall then
  begin
    // Açılıştaki kurtarma görevi silinir
    Exec(ExpandConstant('{sys}\schtasks.exe'), '/Delete /TN "SuperBackup Recover" /F', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    // Açık tepsi ikonları kapatılır (bütün kullanıcılarda)
    Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM superbackup-tray.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    // Kaldırıcı veri klasörüne (sadece SYSTEM) giremez: "kaldırılıyor" notu bırakır (içinde kaldırma kodu), servisi
    // başlatıp durdurur. Servis notu görünce sunucuya haber verir (kodla) ve veri klasörünü kendisi siler.
    // Sonra servis Windows'tan silinir.
    if RegKeyExists(HKLM, 'SYSTEM\CurrentControlSet\Services\{#ServiceName}') then
    begin
      SaveStringToFile(ExpandConstant('{app}\uninstall.flag'), RemovalCode, False);
      Exec(ExpandConstant('{sys}\net.exe'), 'start {#ServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
      Exec(ExpandConstant('{sys}\net.exe'), 'stop {#ServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
      Exec(ExpandConstant('{sys}\sc.exe'), 'delete {#ServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    end
    else
    begin
      // Servis makinede yok (zorla silinmiş): haberi kaldırıcı verir (kod harcanır, makine hesaptan çıkar) ve veri
      // klasörünü kendisi siler. Klasör sadece SYSTEM'e açık: önce sahibi yöneticiler yapılır, sonra onlara izin
      // verilir (icacls; takeown'un "Y/N" sorusu Windows'un diline göre değiştiği için kullanılmaz).
      if (RemovalCode <> '') and (MachineId <> '') then
        SendRemovalCode('/removal-codes/use', MachineId, RemovalCode);
      Exec(ExpandConstant('{sys}\icacls.exe'), '"' + ExpandConstant('{commonappdata}\SuperBackup') +
        '" /setowner *S-1-5-32-544 /t /c /q', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
      Exec(ExpandConstant('{sys}\icacls.exe'), '"' + ExpandConstant('{commonappdata}\SuperBackup') +
        '" /grant *S-1-5-32-544:F /t /c /q', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
      DelTree(ExpandConstant('{commonappdata}\SuperBackup'), True, True, True);
    end;
  end;
  if CurUninstallStep = usPostUninstall then
    RegDeleteKeyIncludingSubkeys(HKLM, 'SOFTWARE\SuperBackup');   // servisin yazdığı makine numarası
end;
