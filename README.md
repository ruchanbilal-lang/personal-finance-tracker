# Kişisel Finans Takip (Personal Finance Tracker)

Flask, SQLAlchemy (`Numeric(12, 2)` / `Decimal`), Alembic ve PWA destekli çok kullanıcılı kişisel finans yönetim uygulaması.

## Özellikler
- **Ana Sayfa (Dashboard):** 12 aylık dönem seçici, hızlı aksiyon çubuğu, KPI kartları, **harcama hızı & ay sonu tahmini**, harcama kategorileri, 6 aylık net nakit akışı ve aylık harcama grafikleri, son hareketler, yaklaşan/gecikmiş ödemelerde tek tık ödeme/tahsilat, proaktif 30 günlük nakit sıkışıklığı uyarısı, birikim hedefleri özeti ve Türkçe finansal içgörüler.
- **Hesaplar & Transfer:** Banka / Nakit / Kredi Kartı hesap yönetimi, **kredi kartı limit & kullanım oranı takibi**, **tek tık "Kart Borcunu Öde" transfer kısayolu**, hesap türüne göre varlık dağılımı, varsayılan hesap seçimi, **işlem sonrası bakiye (running balance) sütunlu** yazdırılabilir ve Excel'e aktarılabilir hesap ekstresi (`/accounts/<id>`, `/accounts/<id>/statement.csv`), bakiye doğrulama ve atomik hesaplar arası transfer (`/accounts/transfer`).
- **Hareketler & Kategori Yönetimi:** Gelir/Gider ekleme (hızlı tutar ve Bugün/Dün çipleri, "Kaydet ve Yeni Ekle", **1-tık `↻` benzerini tekrarla**), düzenleme, silme, tüm geçmişte sunucu taraflı arama (`?q=`), 1-tık hızlı filtre çipleri (Bu Ay / Geçen Ay / Son 30 Gün / Sadece Gelir-Gider), tür/tarih/kategori/hesap filtreleme, toplu kategori değiştirme/silme, **Kategori Yönetimi (`/categories`: tek yerden yeniden adlandırma, bütçeleri koruyarak birleştirme ve tek tıkla İngilizce→Türkçe standartlaştırma)**, özet bandı, sayfalama, UTF-8 BOM Türkçe Excel & CSV dışa aktarma, toplu CSV içe aktarma (`/transactions/import` + örnek şablon indir).
- **Ödemeler & Tekrarlayan Faturalar:** Gecikmiş/Bekleyen/Ödenen durum filtreleri, öderken hesap seçimi, hatalı ödeme işaretlemelerini tek tıkla geri alma (`↺ Geri Al`), aylık otomatik tekrarlayan faturalar (`is_recurring`) ve tek tık `+1 Ay` kopyalama.
- **Borçlar & Alacaklar:** `Borç` (gider) / `Alacak` (gelir) yön ayrımı, kişi/kurum bazlı bekleyen özet ve tıkla-filtrele çipleri, 1–36 aylık otomatik taksit planı oluşturucu ve geri alma (`↺ Geri Al`).
- **Bütçeler:** Aylık kategori limitleri, gerçek harcama / kalan / aşım ilerleme çubukları, **son 3 ay harcamalarına göre tek tıkla akıllı bütçe önerileri**, kategoriden hareketlere tek tıkla geçiş, geçmiş/gelecek ay seçimi, tekrar kayıt engeli ve "Geçen Aydan Kopyala".
- **Birikim Hedefleri (`/goals`):** Hedef tutar, ilerleme çubuğu, hedef tarihe göre aylık gereken birikim, hesaptan katkı ekleme ve **hedeften hesaba çekim (`withdraw`)**.
- **Portföy & Varlık Takibi (`/assets`):** Altın, döviz (USD/EUR/GBP), hisse, yatırım fonu/BES ve kripto varlıkların miktar, alış maliyeti, satır içi tek tık fiyat güncelleme, **tek tık TCMB canlı döviz + spot altın kuru senkronizasyonu (`/assets/sync-rates`, `GET /api/rates`)**, kâr/zarar ve toplam servete (`Hesaplar + Portföy`) anlık yansıması; tam REST API (`/api/assets`) ve JSON yedekleme eşliği.
- **Düzenli Gelir & Giderler (`/recurring`):** Aylık sabit maaş, kira ve abonelik kuralları; vadesi gelenleri tek tıkla hesaplara işleme, **1 ay atlama (`⏭ Atla`)** ve Dashboard bildirimi.
- **Aylık Finans Takvimi (`/calendar`):** Gerçekleşen hareketler, bekleyen ödemeler/alacaklar ve düzenli işlemleri tek 7 sütunlu takvim ve mobil günlük ajanda görünümünde birleştirir.
- **Yıllık Raporlar & 30 Günlük Nakit Akışı Tahmini (`/reports`):** Önümüzdeki 30 günlük bakiye projeksiyonu ve Dashboard/Rapor nakit sıkışıklığı uyarısı (`/api/forecast` API'si ile), **12 aylık canlı bakiyeye sabitli Net Değer gelişim grafiği**, 12 aylık Gelir/Gider karşılaştırma grafiği, **aylar arası kategori harcama değişimi** ve **sabit gider/abonelik yükü (aylık + ×12 yıllık)** analizi, gider & yıllık gelir kaynakları dağılımı (hareketlere drill-down), hesap akışları, Finansal Sağlık göstergeleri (acil durum güvencesi / borç-varlık oranı), **tek tıkla yıllık Excel özeti (`/reports/export`)** ve yazdırılabilir PDF baskı stili.
- **Finansal Hesaplayıcılar (`/tools`):** **Türkiye vergili (KKDF %15 + BSMV %15 / Konut muaf) Kredi & Amortisman Planı + erken ödeme tasarruf simülatörü**, bileşik birikim tahmini, enflasyon & reel getiri hesaplayıcı ve gerçek aylık gelirle otomatik dolan 50/30/20 bütçe planlayıcı.
- **Akıllı Veri Girişi (`/receipts`):** Fiş OCR, 14 Türk bankasını tanıyan gelir/gider/iade + OTP filtreli SMS ayrıştırma, **Android PWA "Paylaş → Finans" hedefi (`share_target`)**, **toplu SMS yapıştır & mükerrer kontrollü onay tablosu**.
- **Otomatik SMS & Mobil Kurulum (`/automation/`):** Kişisel API anahtarı (`Bearer` / `X-API-Key`, SHA-256 hash), iPhone Kestirmeler (Shortcuts) ve Android MacroDroid/Tasker webhook (`/api/sms-webhook`) rehberi, mobil uygulama için token girişi (`POST /api/auth/token`) ve herkese açık **Gizlilik Politikası & KVKK Aydınlatma Metni** (`/privacy`, `/kvkk`).
- **Akıllı Banka Ekstresi İçe Aktarma (`/transactions/import`):** Excel (`.xlsx`), `.csv` ve metin tabanlı `.pdf` banka ekstrelerini başlık satırı otomatik algılama, önizleme tablosu, kredi kartı modu ve veritabanı mükerrer korumasıyla yükleme.
- **Market İndirimleri (`/discounts`):** BİM, A101, ŞOK, Migros gerçek katalog tarama, fiyat/indirim sıralama ve arka plan yenileme.
- **Profil & Güvenlik (`/profile`):** Şifre ve e-posta güncelleme, **Veri Sağlığı & Tüm Hesapları Tek Tıkla Eşitleme (`/profile/reconcile-all`)**, tam JSON yedek indirme & geri yükleme, şifre onaylı kalıcı hesap silme, **Gizlilik Modu (`👁` / `Alt+P` ile tek tıkla tutar ve grafikleri maskeleme)**, `Ctrl+K` hızlı komut paleti, çevrimdışı durum uyarısı / PWA yükleme ve Koyu/Açık tema desteği.

## Güvenlik
- Oturum tabanlı yerleşik CSRF koruması (formlar + `X-CSRFToken` AJAX), `SameSite=Lax`, `HttpOnly` ve production'da `Secure` çerezler.
- Strict çok kiracılı (`user_id`) izolasyon, IDOR koruması, state değiştiren tüm işlemlerde POST zorunluluğu.
- Production'da fail-closed `FPU_SECRET_KEY`, `ProxyFix`, CSP güvenlik başlıkları, 10 MB yükleme sınırı, CSV formül enjeksiyonu koruması, 1 saatlik şifre sıfırlama token süresi ve hassas veriyi önbelleklemeyen statik-only PWA Service Worker.

## Yerel Kurulum
```bash
python -m venv venv
# Windows PowerShell:
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
alembic upgrade head
python app.py
```

## Testler
```bash
pytest -q
```

## Production (Docker / Render)
1. `.env.example` dosyasını referans alarak `FLASK_ENV=production`, güçlü `FPU_SECRET_KEY` (en az 16 karakter) ve `FPU_DATABASE_URL` (PostgreSQL) ortam değişkenlerini tanımlayın.
2. Yayın öncesi `alembic upgrade head` çalıştırın.
3. Web sunucusu: `gunicorn wsgi:app -w 2 -b 0.0.0.0:$PORT --timeout 90` (sağlık kontrolü: `GET /api/health`).
4. Opsiyonel katalog tarama işçisi: `python run_scheduler.py`.
