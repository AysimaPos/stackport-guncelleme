# stackport-guncelleme

StackPort Güncelleme Veritabanı: uygulamanın kurabildiği PHP, Nginx, MySQL, phpMyAdmin, Composer, Node.js ve CA paketi sürümleri. Uygulama yalnızca [`manifest.json`](manifest.json) dosyasını okur.

## Robot

[`update.yml`](.github/workflows/update.yml) günde bir çalışır:

1. Her paketin resmi kaynağına bakar.
2. Yeni sürümü indirir ve yayıncının verdiği sağlama toplamıyla karşılaştırır.
3. Programı gerçekten dener: Nginx derlenir, MySQL boş bir veritabanı kurar, ötekiler çalıştırılır.
4. Hepsi geçerse ayrı bir iş her yeni dosyayı bir kez daha indirip doğrular, `manifest.json` dosyasını günceller ve `revision` sayısını artırır.

Listedeki dosyaların hâlâ yerinde ve değişmemiş olduğu da her gün denetlenir.

### Yeni seriler

PHP 8.6 ya da Node.js 26 gibi yeni bir seri çıktığında robot onu aynı denemelerden geçirir ve listeye **ek** olarak koyar; eskiler listede kalır, varsayılan değişmez. Uygulama yeni seriyi yalnızca duyurur, kurmak kullanıcının kararıdır.

- **Node.js:** yalnızca uzun süreli destek (LTS) almış seriler.
- **Nginx:** her zaman kararlı (stable) dal. Yeni kararlı dal eskisinin yerine geçer, çünkü eskisine artık düzeltme gelmez.
- **MySQL:** 8.4 LTS'te kalır. Uygulama veritabanlarını başka bir seriye taşıyamadığı için yeni seri eklenmez.

Varsayılan sürümü değiştirmek (`"default": true`) ve ömrü biten bir seriyi listeden çıkarmak elle yapılır.

Henüz eklenemeyen bir yeni seri yalnızca pazartesi günleri sorun olarak bildirilir.

Bir sorun çıkarsa o paket eski sürümünde kalır, ötekiler yayımlanır ve çalışma başarısız biter; GitHub bunu e-postayla bildirir. Ayrıntı **Actions** sekmesindedir. Aynı sekmedeki **Run workflow** düğmesi robotu hemen çalıştırır.

GitHub, 60 gün hiç değişiklik olmayan depolarda zamanlanmış işleri kapatır. Kapanırsa **Actions** sekmesinden yeniden açılır.

## Elle değiştirmek

`manifest.json` düzenlendiğinde `revision` mutlaka artırılmalıdır (`YYYYAAGGNN`); uygulama daha büyük olmayan bir listeyi almaz.

Robotun testleri: `python3 robot/test_robot.py`. Testler yayımlanan listeyle değil, hiç değişmeyen `robot/test_manifest.json` ile çalışır; o dosyanın güncellenmesi gerekmez.
