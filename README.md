
<img width="1881" height="916" alt="image" src="https://github.com/user-attachments/assets/14881b34-6f0d-4814-be5d-4dbb6a15406f" />
<img width="1881" height="914" alt="image" src="https://github.com/user-attachments/assets/94e96681-8b4b-4564-9ff2-e6077319eeae" />
<img width="1879" height="907" alt="image" src="https://github.com/user-attachments/assets/2e97caf0-bf41-49cf-b19d-7db2665559ae" />
<img width="1868" height="907" alt="image" src="https://github.com/user-attachments/assets/2458bfee-d5a1-422e-bf9e-13625eb99e60" />


```markdown
# AIDA64 Web Panel & Android Kiosk Otomasyonu

Eski bir Android telefonu (örneğin yatay 18:9 ekranlı bir cihaz) AIDA64 Shared Memory ve RTSS FPS verilerini canlı gösteren tam ekran bir donanım monitörüne dönüştüren, PC açılış/kapanış/uyku durumuna göre ekranı otomatik yöneten ve akıllı priz üzerinden %30–%80 şarj döngüsü sağlayan yerel otomasyon kurgusu.

## Mimari ve Bileşenler

- **PC tarafı (`aida_web.py`):** AIDA64 Shared Memory verisini okuyan, 4 tema (`HUD`, `SETUP`, `CORE`, `FORGE`) ve canlı FPS göstergesi sunan Python HTTP sunucusu (`ThreadingHTTPServer`).
- **Kalıcı ayar dosyası (`aida_layout.json`):** Seçili tema, HUD paleti, yenileme hızı, `uiScale` ölçeği, isteğe bağlı `wakeUrl`, donanım etiketleri ve sensör eşleştirmeleri.
- **Görev Zamanlayıcı:** Oturum açılışında paneli başlatan görev ve uyku/hazırda bekletmeden uyanışta uyandırma ucu tetikleyen görev.
- **Android Kiosk (`Fully Kiosk Browser`):** Durum/navigasyon çubukları gizlenmiş, yatay kilitli ve ekranı açık tutan tarayıcı.
- **Otomasyon (`MacroDroid`):** Webhook ile ekran uyandırma, HTTP yoklamasıyla PC kapanışında ekran kapatma ve akıllı priz RPC çağrılarıyla %30–%80 şarj yönetimi.
- **Akıllı Priz (`Shelly Gen3` yerel RPC):** Yerel ağ üzerinden anahtarlama, sabah emniyet zamanlaması ve elektrik kesintisi sonrası başlangıç durumu.

## Dosya Yapısı (Önerilen)

```text
aida-kiosk-panel/
├── README.md
├── aida_web.py
└── aida_layout.json          # İlk çalıştırmada veya ayarlardan üretilir (opsiyonel .gitignore)

```

> Not: Kendi `aida_layout.json` dosyanızda yerel IP'ler veya webhook URL'leri bulunuyorsa repoya eklemeyin; örnek bir şablon paylaşın.

## 1. Ön Hazırlık ve Ağ Sabitleme

1. **Sabit IP (DHCP Reservation):** Modem/router arayüzünden PC'nin MAC adresine sabit bir yerel IP atayın (örnek: `http://<PC_IP>:8765`).
2. **AIDA64 Shared Memory:** AIDA64 içinde *Preferences → Hardware Monitoring → External Applications* bölümünden **Enable shared memory** seçeneğini açın; oturum açılışında otomatik başlamasını sağlayın.
3. **RTSS FPS:** RivaTuner Statistics Server otomatik açılıyorsa AIDA64 harici sensör listesinde FPS değerinin paylaşıldığını doğrulayın.
4. **Güvenlik duvarı / ağ:** Yerel port (`8765`) için port yönlendirme veya DMZ açmayın; cihazlar yalnızca ev/yerel ağınızda haberleşsin.

## 2. PC Kurulumu ve Görev Zamanlayıcı

### 2.1. Python ortamı

* Standart kütüphane yeterlidir; gerçek kurulumdaki `pythonw.exe` yolunu doğrulayın (`Microsoft\WindowsApps` altındaki yönlendiriciyi kullanmayın).
* Manuel test için:
```bash
python aida_web.py

```


* Tarayıcıda `http://127.0.0.1:8765/` adresinden paneli ve sensörleri kontrol edin.

### 2.2. Görev Zamanlayıcı — Paneli Başlatma

1. `taskschd.msc` açın ve **Görev Oluştur...** seçin.
2. **Genel:** *En yüksek ayrıcalıklarla çalıştır* işaretleyin (Shared Memory yetki hatasını önler).
3. **Tetikleyiciler:** *Oturum açıldığında* (ağ ve AIDA64 için kısa gecikme, örn. 15 sn).
4. **Eylemler:** Program olarak `pythonw.exe`, bağımsız değişken olarak `aida_web.py`, başlama yeri olarak proje klasörü (tırnaksız ve sondaki `\` olmadan).
5. **Ayarlar:** *"Görev şu süreden uzun çalışırsa durdur"* seçeneğini kapatın; başarısızlıkta yeniden başlatma tanımlayın.

### 2.3. Görev Zamanlayıcı — Uyku Sonrası Uyandırma

`aida_web.py` uykudan sonra da açık kalıyorsa ayrı bir görevle yerel uyandırma ucuna `POST` atın:

* **Tetikleyiciler:** Sistem günlüğündeki uyanma olayları (örneğin `Power-Troubleshooter` olay 1 ve/veya sisteminize göre `Kernel-Power` olayları).
* **Eylemler:** `pythonw.exe` ile `http://127.0.0.1:8765/api/wake` adresine kısa zaman aşımıyla istek gönderin.
* **Koşullar:** AC kısıtını kaldırın; çakışan örnek başlatmayı engelleyin.

### 2.4. Masaüstü Kısayolu

* Tarayıcıyı uygulama penceresinde açmak için kısayol hedefi:
```text
"<TARAYICI_YOLU>" --app=[http://127.0.0.1:8765/](http://127.0.0.1:8765/)

```




## 3. Android Cihaz Hazırlığı ve Fully Kiosk Browser

1. **Kilit ekranı ve pil:** Sabit monitör için ekran kilidini kaldırın; **MacroDroid** ve **Fully Kiosk Browser** için pil optimizasyonunu kapatın; WebView bileşenini güncel tutun.
2. **İzinler:** MacroDroid'e cihaz yöneticisi, erişilebilirlik, diğer uygulamaların üzerinde gösterme ve kalıcı bildirim izinlerini verin.
3. **Fully Kiosk ayarları:**
* **Start URL:** `http://<PC_IP>:8765` (tema parametresi eklemeden, canlı senkron için).
* **Görünüm / yönelim:** Durum ve navigasyon çubuklarını gizleyin; yatay yönlendirmeye kilitleyin.
* **Ekranı açık tut:** Uygulama öndeyken ekranı açık tutma seçeneğini etkinleştirin (30 dk zaman aşımı sınırını aşar).
* **Yenileme:** Ağ yeniden bağlandığında ve ekran açıldığında otomatik yenilemeyi açın; boşta periyodik yenilemeyi kapalı tutun.



## 4. MacroDroid Otomasyonları

### 4.1. Ekranı Uyandırma (`pc_acildi`)

* **Tetikleyici:** Webhook (URL) tetikleyicisi (`pc_acildi` tanımlayıcısı); oluşan URL'yi panel ayarlarındaki **Wake URL** alanına kaydedin.
* **Eylemler:** Ekranı Aç → Kısa bekleme (1 sn) → Fully Kiosk Browser'ı başlat (*Yeni zorla* kapalı).

### 4.2. PC Kapanınca Ekranı Kapatma (`pc_kapandi`)

* **Yerel değişkenler:** `pc_kod` (tamsayı, 0) ve `pc_hata` (tamsayı, 0).
* **Tetikleyici:** Düzenli aralık (1 dk).
* **Kısıtlama:** Yalnızca ekran açıkken.
* **Akış:** `pc_kod = 0` → `GET http://<PC_IP>:8765/api/config` (dönüş kodu `pc_kod`'a) → `200` ise `pc_hata = 0`; değilse `pc_hata` artır ve ardışık hata eşiğinde (örn. `>= 2`) `pc_hata = 0`, Ana Ekran'a dön, 1 sn bekle, Ekranı Kapat.

### 4.3. Otomatik Şarj Döngüsü (`gm8_sarj`)

* **Tetikleyiciler:** Pil seviyesi değişimi + düzenli aralık (örn. 15 dk).
* **Kısıtlama:** Boş bırakın (ekran kapalıyken de çalışsın).
* **Eylemler:**
* Pil `>= %80` VE güç bağlı ise: `GET http://<PRIZ_IP>/rpc/Switch.Set?id=0&on=false`
* Aksi hâlde pil `<= %30` VE güç bağlı değil ise: `GET http://<PRIZ_IP>/rpc/Switch.Set?id=0&on=true`


<img width="426" height="916" alt="image" src="https://github.com/user-attachments/assets/0c9f1704-e3e0-4720-9d19-163fa7a1f469" />
## 5. Akıllı Priz Ayarları ve Emniyet Ağı

* **Başlangıç durumu:** Elektrik kesintisi sonrası çıkışın kapalı kalmaması için `initial_state` değerini `on` (veya ihtiyacınıza göre `restore_last`) ayarlayın.
* **Sabah emniyeti:** Ağ kopması nedeniyle prizin uzun süre kapalı kalıp bataryayı derin deşarja düşürmesini önlemek için günlük tek bir açma zamanlaması (örneğin `09:00`) ekleyin.
* **Ağ hijyeni:** Kullanılmayan bulut, AP, Bluetooth, MQTT veya protokol köprülerini kapalı tutun; yerel RPC erişimini ev ağınızla sınırlayın.

## 6. Panel Ayarları, Temalar ve Ölçekleme

* Üst bardaki butonlarla `HUD`, `SETUP`, `CORE`, `FORGE` ve **Tümü** (ham sensör tablosu) arasında geçiş yapın.
* **Ayarlar (`⚙`):** Donanım etiketleri, sensör ID eşleştirmeleri, yenileme hızı, `Wake URL` testi ve **Tema / İkon / Yazı Boyutu (`uiScale`)** değerini kaydedin; değişiklikler `aida_layout.json` üzerinden bağlı istemcilere aktarılır.

```

```
