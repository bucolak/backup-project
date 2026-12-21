"""Bulut hesabı isteyen hedef türlerinin sunucu tarafı (targets.json'da "cloud_account": true olanlar).

Her tür kendi dosyasında (pcloud.py, gdrive.py ...), dosya adı türün adıyla aynı. cloud.py türü adıyla yükler;
ana kod hiçbir türü tanımaz. Her dosyada iki fonksiyon olur:

- check(token): add_cloud.py ile eklenen token dosyası doğru mu, çalışıyor mu? Çalışıyorsa bulut hesabının
  e-postasını (bilinmiyorsa None) döndürür; çalışmıyorsa CloudError verir.
- access(token): servise ne verilecek (sözlük). "expires_in" (saniye) varsa geçici bir anahtardır: sunucu
  süresi dolana kadar hafızasında tutar, her istekte buluta gitmez.
- open_file(access, target, rel): Geri yükle'de dosyayı makineye sormadan doğrudan buluttan indirmek için. access:
  access()'in verdiği; target: işin hedefi ("backup-project/linux-vm"); rel: hedefteki yol ("2026-12-07_02-00-00/a.txt").
  Akış halinde açılmış cevabı (requests, stream=True) döndürür; dosya yoksa CloudError("cloud.not_found").
"""