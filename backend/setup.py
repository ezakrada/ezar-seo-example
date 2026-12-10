"""Site-scoped installation plans. These plans never expose stored credentials."""
import json
from urllib.parse import urlsplit

from .db import db, site_record
from . import engine

PLATFORMS = {"ikas", "php", "node", "wordpress", "react", "static", "custom"}


def _ikas_image(value):
    try:
        return isinstance(value, str) and (urlsplit(value).hostname or "").casefold() == "cdn.myikas.com"
    except ValueError:
        return False


def setup_plan(site_id, platform=None):
    with db() as con:
        row = con.execute("SELECT * FROM sites WHERE id=?", (site_id,)).fetchone()
        if not row:
            raise LookupError("Site bulunamadı.")
        site = site_record(row)
        # The existence of encrypted values is enough; no decryption is needed.
        stored = json.loads(row["secrets"])
        images = [json.loads(item["data"]).get("image", "") for item in con.execute("SELECT data FROM inventory WHERE site_id=? LIMIT 1000", (site_id,))]
        published = con.execute("SELECT published_url FROM contents WHERE site_id=? AND status='published' ORDER BY published_at DESC,updated_at DESC", (site_id,)).fetchall()
    ikas_evidence = any(_ikas_image(image) for image in images)
    selected = platform or ("ikas" if ikas_evidence else site.get("platform", "custom"))
    if not isinstance(selected, str) or selected not in PLATFORMS:
        raise ValueError("Geçerli bir kurulum platformu seçin.")
    base = site["url"].rstrip("/")
    https = urlsplit(base).scheme == "https"
    connection_type = site.get("connectionType", "readonly")
    ikas_mcp = site.get("ikasAuthMode", "oauth") == "mcp"
    ikas_configured = bool(stored.get("ikasMcpToken")) if ikas_mcp else bool(stored.get("ikasClientId") and stored.get("ikasClientSecret"))
    raw_configured = bool(site.get("connectorUrl") and stored.get("secret")) if connection_type == "connector" else bool(site.get("wpUser") and stored.get("wpPassword")) if connection_type == "wordpress" else ikas_configured if connection_type == "ikas" else False
    family = lambda value: "node" if value in ("node", "react") else value
    platform_matches = family(selected) == family(site.get("platform", "custom"))
    method_matches = connection_type == ("ikas" if selected == "ikas" else "wordpress" if selected == "wordpress" else "connector")
    configured = raw_configured and platform_matches and method_matches
    connected = configured and site.get("status") == "connected"
    publication_state = "verified" if published and connected else "connection_ready" if connected else "unconfigured"
    connection_status = site.get("status", "pending") if platform_matches and method_matches else "pending"
    connection_message = "Yayın bağlantısı henüz kurulmadı. Site taranabilir ve taslak hazırlanabilir."
    if configured:
        connection_message = "Bağlantı bilgileri kayıtlı; bağlantı kontrolünü çalıştırın."
    if connected:
        connection_message = "Bağlantı kimliği doğrulandı. Bu kontrol tek başına bloga yazmayı veya canlı yayını doğrulamaz."
    if not platform_matches or not method_matches:
        connection_message = "Bu altyapı önizlemesidir. Seçilen platformu ve bağlantı yöntemini site ayarlarında kaydedip yeniden test edin; eski bağlantı kontrolü bu seçimi doğrulamaz."
    if selected == "ikas":
        connection_message = ("MCP İstemcisi tokenını kaydedin." if ikas_mcp else "Client ID ve Client Secret bilgilerini kaydedin.") + " Önce mağaza API erişimi, ardından ayrı noindex HTML dosya testi doğrulanır."
        if configured:
            connection_message = "ikas kimlik bilgileri şifreli kayıtlı. Mağaza alan adını ve API erişimini doğrulayın."
        if connected and site.get("ikasConnection",{}).get("verified"):
            connection_message = "ikas API erişimi ve bu mağazanın alan adı doğrulandı. Dosya yayını ayrı bir testtir."
            if site.get("ikasPublication",{}).get("verified"):
                publication_state = "verified" if published else "file_verified"
            else:
                publication_state = "connection_ready"
        else:
            publication_state = "unconfigured"
    if published:
        connection_message += " Geçmiş yayın kaydı ayrıca gösterilir; mevcut bağlantının hazır olduğunu tek başına kanıtlamaz."
    requirements = ["Hedef sitenin HTTPS adresi ve yayındaki blogun gerçek veri kaynağı doğrulanmalı.", "Bağlantı anahtarları yalnız sunucuda saklanmalı; tarayıcı koduna, sohbet metnine veya Git deposuna eklenmemeli."]
    steps = []
    def step(title, description):
        steps.append({"title": title, "description": description})
    expected = base + ("/seo-connector/connector.php" if selected == "php" else "/v1") if https and selected not in ("wordpress", "ikas") else None
    package_available = selected not in ("wordpress", "ikas")
    if selected == "ikas":
        title = "ikas / HiSEO yayın bağlantısı"
        summary = "Standart Özel Uygulama veya MCP İstemcisi ile doğrudan bağlan. Önce API erişimini, sonra mağazanın kendi adresinde noindex HTML dosyasının oluşturulup güncellendiğini doğrula."
        requirements += [("Seçilen MCP yöntemi için canlı mağazanın MCP İstemcisi tokenı gerekir; OAuth Client ID/Secret bu yöntemin yerine geçmez." if ikas_mcp else "Seçilen OAuth yöntemi için canlı mağazanın Standart Özel Uygulama Client ID ve Client Secret bilgileri gerekir; alternatif olarak MCP İstemcisi yöntemi seçilebilir."), "Ürün keşfi için Ürünler görüntüleme; FILE yönetimi için Online Mağaza düzenleme izinleri gerekir.", "API erişiminin doğrulanması tek başına HTML yayın testi değildir. Native ikas blog kaydı oluşturulduğu varsayılmaz."]
        if ikas_evidence:
            requirements.insert(0, "Tarama envanterinde cdn.myikas.com görsel kaynağı görüldü; ikas önerisi bu kanıta dayanır. Seçim, sitedeki mevcut ayarları değiştirmez.")
        step("Kimlik yöntemini ve uygulamayı seç", "Canlı ikas mağazasında Standart Özel Uygulama (OAuth Client ID/Secret) veya MCP İstemcisi (mcp_ token) oluştur; bağlantı ekranında aynı yöntemi seç. Ürün okuma ve Online Mağaza düzenleme izinlerini seç; sipariş oluşturma amaçlı Satış Kanalı seçeneğini açmak gerekmez.")
        step("Bilgileri kaydet ve API erişimini test et", "Seçilen yönteme göre Client ID/Secret veya yalnız ham MCP tokenını korumalı bağlantı ekranına gir. Alan adına ait mağaza otomatik bulunur; birden fazla eşleşme varsa gerçek seçeneklerden seçilir. Kayıt ve API testi henüz içerik yayınlamaz.")
        step("Noindex HTML dosya testini başlat", "Ayrı düğmeyle yalnız bir test dosyası oluşturulur. Dosyanın mağaza adresinde gerçek HTML olarak açılması, canonical ve içerik kimliği, ardından aynı kaydın güncellenmesi kontrol edilir. CDN yayılımı nedeniyle birkaç dakika sürebilir.")
        step("İlk gerçek içeriği doğrula", "Dosya testi geçtikten sonra merkezde bir içeriği inceleyip yayınla. Makale gerçek mağaza URL'sinde doğrulanır; Bilgi Merkezi listesi ayrıca kontrol edilir. HiSEO menü bağlantısının canlı temada bulunduğu da doğrulanmalı.")
        platform_instructions = """ikas bağlantısı doğrudan SEO Merkezi'nin sunucu tarafında çalışır. Genel PHP/Node ZIP'ini ikas'a yüklemeyin; yerel JSON saklamayı yayın diye göstermeyin. OAuth yöntemi Standart Özel Uygulama Client ID/Secret; MCP yöntemi MCP İstemcisi uygulamasının mcp_ tokenını kullanır. Tokenı Client Secret alanına yazmayın ve OAuth token adresine göndermeyin. İki yöntemin kimlik bilgileri yalnız şifreli sunucu depolamasında tutulur. Resmi OAuth token adresi https://api.myikas.com/api/admin/oauth/token, GraphQL v2 adresi https://api.myikas.com/api/v2/admin/graphql ve MCP adresi https://api.myikas.com/api/v2/admin/mcp . Kullanıcının girdiği harici API/localhost endpoint'ine sır göndermeyin.
Dosya yayın yolu createStorefrontJSScript ve updateStorefrontJSScript işlemlerinin FILE türüdür. Bu, native Blog kaydı yazılmasıyla aynı şey değildir. Gerçek mağaza domaini ve noindex FILE create/update HTML testi geçmeden otomatik yayını hazır saymayın. Test dosyası oluşturulması ayrıca açık düğmeyle başlatılır; kayıt veya API kontrolü kendiliğinden dosya yayınlamaz. deleteStorefrontJSScript toplu silme yapabileceğinden kullanılmaz. Yarıda kalan create işlemini körlemesine tekrarlamayın; belirsiz sonucu inceleme bekliyor olarak gösterin. Mevcut ürün/fiyat/ödeme ayarlarını değiştirmeyin.
Resmi kaynaklar: https://support.ikas.com/tr/ozel-uygulama-olusturma ; https://builders.ikas.com/docs/admin-api/storefronts ."""
    elif selected == "wordpress":
        title = "WordPress blogunu doğrudan bağla"
        summary = "WordPress için PHP/Node ZIP kurulmaz. EZAR.TR'in yerleşik WordPress bağlantısı yazıları ve sayfaları REST API üzerinden gerçek WordPress kaydı olarak oluşturur."
        requirements += ["WordPress REST API ve HTTPS erişilebilir olmalı.", "Sadece gereken yazı/sayfa yetkileri verilen ayrı kullanıcı ve Application Password hazırlanmalı."]
        step("Uygulama parolası oluştur", "WordPress kullanıcı profilinden yalnız bu entegrasyona ait Application Password oluşturun. Normal yönetici parolasını paylaşmayın.")
        step("WordPress bağlantısını kaydet", "EZAR.TR site ayarlarında WordPress API yöntemini seçin; kullanıcı ve uygulama parolasını korumalı alanlara girin. PHP/Node anahtarı kullanılmaz.")
        step("Bağlantıyı kontrol et", "REST kullanıcı doğrulamasını çalıştırın. Kimlik kontrolünün başarılı olması henüz canlı içerik yazıldığı anlamına gelmez.")
        step("Onaylı deneme yayını doğrula", "Bir içeriği inceleyip onaylayın. WordPress yazı/sayfa kaydı ve gerçek canlı URL kontrolünden sonra merkez yayınlandı durumunu gösterir. SEO eklentisi özel alanları ve native kapak ek eşleme gerektirebilir.")
        platform_instructions = """WordPress'e genel PHP/Node referans adapteri kurmayın. EZAR.TR'te connectionType=wordpress kullanılır; ayrı kullanıcı ve Application Password HTTPS üzerinden sunucudan sunucuya REST kimliği sağlar. Blog için /wp-json/wp/v2/posts, şehir/normal sayfa için /wp-json/wp/v2/pages kullanılır. Kullanıcıya gereken en dar yazı/sayfa yetkilerini verin. Ana yönetici parolası veya veritabanı erişimi istemeyin. Mevcut SEO eklentisinin meta başlığı/açıklaması/canonical alanları ve featured_media gereksinimini ayrıca doğrulayın; rastgele meta anahtarı uydurmayın. Taslak, onaylı yayın, idempotent tekrar ve gerçek blog URL'si doğrulansın."""
    else:
        php = selected == "php"
        label = {"php":"PHP / cPanel", "node":"Node", "react":"React / Next.js", "static":"Statik site", "custom":"Özel CMS"}[selected]
        title = label + " yayın bağlantısını kur"
        summary = "Paket, bu sitenin kendi adresinde yazı sayfaları, İçerik Merkezi ve sitemap sunar. Bir defalık sunucu kurulumu ve canlı doğrulama sonrasında merkez günlük içerikleri bu alanda yayımlayabilir. Mevcut CMS bloguna yazma ayrı ve isteğe bağlı bir eşlemedir."
        requirements += (["PHP 8.1+, DOM uzantısı ve web kökü dışında PHP kullanıcısına ait özel depolama klasörü gerekir."] if php else ["Sunucu tarafında Node 20+ veya aynı sözleşmeyi uygulayan mevcut API/CMS gerekir; statik React tarayıcı kodu bir yazma sunucusu değildir."])
        requirements += ["PHP için yeni /seo-connector/icerik klasörü; Node için aynı origin'de /icerik ve /v1 reverse proxy yolları sunulmalı.", "Ana sayfa veya mevcut menüye İçerik Merkezi bağlantısı bir defa eklenmeli. Bu bağlantı yapılmadan sitede görünür menü entegrasyonu tamamlandı sayılmaz.", "Ürün kataloğu için gerçek CMS/API dışa aktarımı gerekir; içerik bölümü müşteri veritabanının yapısını tahmin etmez."]
        step("Siteye özel paketi indir", "Paketin site-configuration.env dosyasında bu siteye ait anahtar bulunur ve aynı anahtar merkezde kayıtlıdır. Anahtarı tekrar üretmeyin veya sohbet metnine yapıştırmayın.")
        step("Sunucu ortamını hazırla", "PHP'de siteye özel PRIVATE/.ezar-seo-config.php dosyasını public_html klasörünün bir üstüne; PUBLIC/seo-connector içeriğini public_html/seo-connector altına yerleştirin. PHP ortam değişkeni zorunlu değildir. Node'da npm ci --omit=dev çalıştırıp site-configuration.env değerlerini Node işlemine tanımlayın. Sır ve depolama public/dist içinde bulunamaz.")
        step("İçerik Merkezi'ni aç", "PHP'nin yeni /seo-connector/icerik klasörü kendi .htaccess dosyasını taşır; mevcut sitenin kök .htaccess dosyasını değiştirmeyin. Node /icerik/, /icerik/{tür}/{slug} ve /icerik/sitemap.xml yollarını kendi sunar; aynı origin reverse proxy kuralını ekleyin. İsteğe bağlı mevcut /blog CMS eşlemesi bu hazır bölümden ayrıdır.")
        step("Bağlayıcı URL'sini kaydet", ("PHP dosyasını /seo-connector/connector.php altında sunun. " if php else "Sunucu API'sinde /v1/status, /v1/inventory, /v1/publish rotalarını sunun. ") + "EZAR.TR'te bağlayıcı yöntemini seçip beklenen HTTPS adresini kaydedin; paketteki anahtar merkezde zaten korunur.")
        step("Canlı doğrulamayı tamamla", "Bağlantı kimliğini ve noindex test sayfasının gerçek HTML, başlık, canonical ve gövdesini doğrulayın. Test sayfası İçerik Merkezi'nde ve sitemap'te listelenmez. Ardından ilk gerçek içeriğin listede ve URL'de göründüğünü ve menü bağlantısını kontrol edin; yalnız JSON makbuzu yeterli değildir.")
        platform_instructions = ("PHP/cPanel: tüm PUBLIC/seo-connector dosyalarını public_html/seo-connector altına yükleyin; içindeki icerik/.htaccess gizli dosyasını da taşıyın. PRIVATE/.ezar-seo-config.php dosyasını public_html'in bir üstüne yerleştirin. PHP DOM açık olmalı; özel depolama web kökü dışında olmalı. Bu yeni klasör kurulumu mevcut kök .htaccess dosyasını değiştirmez. Eski /icerik rotası istenirse yalnız incelenmiş ek rewrite kuralını kullanın, tüm dosyayı değiştirmeyin. " if php else "Node/React: connectors/node içinde npm ci --omit=dev çalıştırın; sonra Node20+ ile adapter.mjs dosyasını sunucu tarafında çalıştırın. Ortam değişkenlerini Node sürecine tanımlayın; public/dist içine secret koymayın. /v1 ve yapılandırılmış /icerik public yollarını aynı HTTPS origin'inde bu sürece reverse proxy edin. Salt statik React'e sadece dosya yüklemek çalışan Node sunucusu oluşturmaz; hostingde Node yoksa PHP seçeneği veya ayrı yetkili runtime gerekir. ")
        platform_instructions += """Paketler nativeCmsWrites=false bildirir: mevcut CMS blog tablosuna kendiliğinden yazmaz. Buna karşılık managedPages=true olan kendi İçerik Merkezi, sunucuda hazırlanmış tam HTML detay sayfaları ve sitemap hazırdır; ayrı bir blog renderer geliştirmek gerekmez. PHP'nin önerilen tabanı /seo-connector/icerik; Node varsayılanı /icerik. Her ikisinde detay /{type}/{slug}, hub /, sitemap /sitemap.xml biçimindedir. Başlık, SEO açıklaması, canonical, kapak ve temizlenmiş HTML bu sayfalarda sunulur. PHP DOM ile, Node sanitize-html ile temizler. Mevcut CMS bloguna yazmak ayrıca istenirse gerçek CMS alanları/API eşlenmelidir; destek kanıtı olmadan nativeCmsWrites=true yazmayın. Mevcut tasarıma sadece İçerik Merkezi bağlantısı ekleyin; diğer servisleri değiştirmeyin.
Katalog envanteri için özel depolama alanına atomik catalog.json aktarımı bağlayın. Eski liste biçimi desteklenir ama tam katalog iddiası içermez. Tam bir kaynak snapshot'ı için {\"items\":[...],\"complete\":true} biçimini yalnız gerçekten bütün katalog aktarıldıysa kullanın. Merkez cursor sayfalarının tamamını ve snapshotId değerini doğrulamadan eksik ürünleri kaldırılmış saymamalıdır."""
    common = """EZAR.TR sözleşmesi: Tüm istekler sunucudan sunucuya POST JSON. PHP yolu ?action=status|inventory|publish; Node tabanı /v1 olup /status, /inventory, /publish eklenir. X-SEO-Timestamp Unix saniye, X-SEO-Nonce her istekte yeni 16–128 URL-safe karakter, X-SEO-Signature küçük harf hex HMAC-SHA256. İmzalanan metin timestamp + '\\n' + nonce + '\\n' + tam istek gövdesidir. Gövde sınırı 1 MiB; imzalanan tam gövde gönderim sırasında değiştirilmemelidir. Zaman farkı en fazla 300 saniye; nonce tekrarını kalıcı olarak reddedin. publish için X-SEO-Idempotency-Key aynı içerik işleminin tekrarlarında aynı kalır; aynı anahtarla tekrar denerken tam gövde de sabit kalmalı, aynı CMS kaydı dönmeli ve yeni yazı çoğalmamalıdır. Aynı anahtar farklı gövdeyle gelirse 409 idempotency_conflict dönün.
status contractVersion=2.0, site.url ve gerçek yetenekleri döndürür. publicLive=false, requiresVerification=true: runtime'ın hazır olması, müşterinin HTTPS proxy/rotasının doğrulandığı anlamına gelmez. inventory {cursor?,limit?:1..200} alır; items/catalog/nextCursor/snapshotId/complete/coverage döndürür. Snapshot değişirse 409 inventory_snapshot_changed ile baştan başlatılır. publish title, slug, html, excerpt, meta.title/description, coverImage, status ve isteğe bağlı noindex:boolean alanlarını destekler. noindex=true testleri canlı HTML sunar fakat hub ve sitemap'te yer almaz. Yeni sürüm kendi SSR çıktısına <meta name="ezar-seo-content-id" content="YANITTAKI_ITEM_ID"> işaretini koyar; başlık, canonical ve gerçek gövde de birlikte doğrulanmalıdır. Bir JSON kaydı veya boş SPA fallback HTTP200 yeterli değildir.
Kurulumu noindex test sayfasıyla doğrulayın. Gerçek içerikler yalnız merkezdeki siteye özel otomasyon/yayın niyetine ve kalite kontrollerine göre yayımlanmalıdır. Bitince ortam değişkeni adlarını (değerlerini değil), bağlayıcı/hub URL'lerini, mevcut menüye eklenen bağlantıyı, katalog kaynağını ve testleri raporlayın. Sırları sohbet metnine göndermeyin."""
    instructions = f"Hedef site: {base}\nPlatform: {selected}\n\n{platform_instructions}\n\n" + ("" if selected in ("wordpress","ikas") else common)
    return {"siteId":site_id,"platform":selected,"title":title,"summary":summary,"requirements":requirements,"steps":steps,"instructions":instructions,"packageAvailable":package_available,"expectedConnectorUrl":expected,"connection":{"configured":configured,"status":connection_status,"message":connection_message},"publication":{"state":publication_state,"publishedCount":len(published),"lastUrl":published[0]["published_url"] if published else None},"daily":{"enabled":bool(site.get("autopilot")),"hour":site.get("runHour",9),"hours":engine.schedule_hours(site),"timezone":site.get("timezone","Europe/Istanbul"),"publishMode":site.get("publishMode","review")}}


def installation_guide(plan):
    lines = [plan["title"], "", plan["summary"], "", "Gerekenler:"]
    lines.extend("- " + requirement for requirement in plan["requirements"])
    lines += ["", "Kurulum adımları:"]
    for index, item in enumerate(plan["steps"], 1):
        lines += [f"{index}. {item['title']}", item["description"], ""]
    if plan["expectedConnectorUrl"]:
        lines += ["EZAR.TR'e girilecek bağlayıcı adresi: " + plan["expectedConnectorUrl"], ""]
    lines += ["Bağlantı kimliğinin doğrulanması gerçek blog yayını anlamına gelmez. Kurulum, onaylı deneme içeriğinin gerçek URL'si doğrulanınca tamamlanır."]
    return "\n".join(lines)
