# Taz.SaaS — Tek Master K3s Kurulum Paketi

PostgreSQL (pgvector) ve RustFS host üzerinde çalışır. Podlardan erişilebilen host DNS/IP adresini `CONNECTIONSTRINGS__DEFAULTCONNECTION` ve `S3__ENDPOINT` içinde kullanın (5432 ve sunucuda 9000). Docker Desktop için `host.docker.internal` kullanılabilir. Linux üzerinde yalnızca loopback dinleyen servislere erişim için özel ağ arayüzünde bir TCP yönlendirmesi gerekir. RustFS konsolu host üzerinde `127.0.0.1:9001` adresindedir.

Bu dizin, tek master/tek node K3s sunucusunda Taz.SaaS.Setup içindeki
infra + backend + frontend bileşenlerini çalıştırmak için operasyon paketidir.

## Canonical kaynak

Manifestlerin ana kaynağı `../K8S` dizinidir. `K3S/manifests` eski tek-node
manifestlerinin referans kopyasıdır ve deploy sırasında kullanılmaz. Böylece
K3s ve genel Kubernetes kaynakları servis listesi açısından ayrışmaz.

## Compose → Kubernetes kapsamı

Altyapı: Redis, RabbitMQ delayed, Seq, Chrome/CDP
ve Vault.

Backend: Gateway, Identity, Payment, Content, BCM, LLM Gateway, Prompt,
Knowledge, ToolRegistry, Conversation, Agent, Workflow, Connector,
Connector Worker, Webscraping, Guardrail, SLM, Embedding, Speech, Analytics
Business ve Platform Control Plane.

Frontend: web, app, admin, landing ve widget.

## Registry

Uygulama image kaynağı GitHub Container Registry'dir:

```text
ghcr.io/ademirel-taztech/<image>:<tag>
```

Registry secret adı `ghcr-registry` olmalıdır. Gitea registry adresi bu pakette
kullanılmaz; image kaynağı GitHub Container Registry'dir.

## Kurulum akışı

1. `scripts/01-preflight.sh`
2. `scripts/02-sync-env.sh`
3. `scripts/03-deploy.sh`
4. `scripts/04-verify.sh`

Gerçek `.env` dosyaları Git'e eklenmemeli ve prompt içine yazılmamalıdır.
`02-sync-env.sh`, infra, Vault ve backend secret dosyalarını ayrı üretir;
`.env.vault.sync` backend pod'larına doğrudan aktarılmaz.
Scriptler varsayılan olarak `Taz.SaaS.Setup` kökündeki env dosyalarını okur.


## İlk kurulum: `./setup.sh`

Sunucuda yalnızca repo gerekir; `.env` dosyaları Git'te yoktur ve elle hazırlanmaz.

```bash
./setup.sh up k3s          # docker | podman | k3s | k8s
./setup.sh configure k3s   # tüm değerleri yeniden sor (Enter = mevcut değer kalır)
```

`scripts/configure-env.py`, `env-templates/*.template` dosyalarından beş env dosyasını
(`.env`, `.env.infra`, `.env.services`, `.env.web`, `.env.vault.sync`) üretir:

- **Sorulanlar:** ana alan adı, PostgreSQL host/port/db/kullanıcı/şifre, RustFS S3
  endpoint/public endpoint/access key/secret key, RabbitMQ kullanıcı/şifre, Seq admin
  şifresi, CORS origin'leri; isteğe bağlı olarak Google/Microsoft OAuth, SMTP, Stripe,
  Iyzico, Twilio, Discord (Enter = atla). K3S/K8S'te registry secret yoksa GHCR
  kullanıcı/token da sorulur (token diske yazılmaz).
- **Otomatik üretilenler:** Vault/AI şifreleme anahtarları (base64, 32 bayt), JWT,
  AUTH, Vault internal API key, Workflow onay ve Survey HMAC anahtarları. Bir kez
  üretilir, sonraki çalıştırmalarda asla değiştirilmez.
- **Runtime'a göre yazılanlar:** RabbitMQ/Redis/Seq/Vault/Chrome ve servis adresleri
  Docker/Podman'da container adları, K3S/K8S'te `*.svc.cluster.local` adresleri olur.
  Docker'dan K3S/K8S'e geçişte `host.docker.internal` içeren host'lar yeniden sorulur.
- Şifreler ekrana yazılmaz; dosyalar 0600 izinle kaydedilir. Elle değiştirilen diğer
  değerler korunur. Docker/Podman bu dosyaları doğrudan kullanır; K3S/K8S'te
  `02-sync-env.sh` bunlardan Secret/ConfigMap dosyalarını üretir.
- Etkileşimsiz (CI) kullanım: her soru `TAZ_SETUP_<ID>` ile verilir, örn.
  `TAZ_SETUP_POSTGRES_PASSWORD`. Eksik değer varsa hiçbir dosya yazılmaz ve eksikler listelenir.
- Ana alan adı `taztech.tr` dışında seçilirse K8S manifest/ConfigMap'lerindeki
  `taztech.tr` adresleri uygulama anında bu alan adına çevrilir.

## RabbitMQ delayed-message plugin

Docker/Podman `docker/rabbitmq-delayed/Dockerfile` ile build edilen imajı kullanır.
K3S/K8S node'ları Dockerfile build edemez ve elle push'lanan özel bir imaja bağımlı
kalmamak için resmi `rabbitmq:3.13-management` imajı kullanılır: bir init container
plugin'i Dockerfile'daki aynı sürüm ve sha256 ile indirir, doğrular ve ek plugin
dizinine koyar; `rabbitmq-plugins` ConfigMap'i plugin'i etkinleştirir. Sürüm veya
checksum değişirse iki yer birlikte güncellenir (`tests/` eşitliği denetler).
Cluster'ın GitHub'a (release asset) çıkışı olmalıdır.

## Dört kurulum modu

Setup kökünde `bash 01-infra.sh`, `bash 02-services.sh`, `bash 03-webapps.sh`
sırasıyla çalıştırılır. Her script 1 Docker, 2 Podman, 3 K3s, 4 K8s menüsünü açar.
Menüsüz kullanım için ikinci argüman veya `INSTALL_MODE` verilir:

```bash
export DEPLOY_ENV=prod
bash 01-infra.sh up k3s
bash 02-services.sh up k3s
bash 03-webapps.sh up k3s
```

Genel Kubernetes için `k3s` yerine `k8s`, Compose için `docker` veya `podman`
kullanın. Sayısal değerler de geçerlidir. K3s/K8s modları mevcut kubectl context'ine
uygulama kurar; cluster kurmaz. Kubectl ve Python 3 gereklidir.

- 01: Redis, RabbitMQ, Seq ve Chrome; rollout tamamlanmasını bekler.
- 02: Önce Vault'u günceller ve hazır olmasını bekler, ardından backend servislerini
  (platform-control-plane dahil) uygular ve rollout sonuçlarını kontrol eder.
- 03: Frontend ConfigMap, Deployment, Service ve Ingress kaynaklarını uygular.

Her `up` kaynak env dosyalarını yeniden işler, namespace'leri oluşturur, GHCR
secret'larını hazırlar. İlk kurulumda `GH_USER` ve `GH_TOKEN` (read:packages)
ortam değişkeni olarak verilmezse terminalden sorulur; sonraki çalışmalarda mevcut
secret kullanılır.
`.env.vault.sync` içindeki tüm anahtarlardan Vault senkronizasyon listesi otomatik
üretilir; yeni anahtar için manifestte elle liste düzenlenmez. Gerçek secret
değerleri yalnızca ilgili Secret dosyalarına yazılır; dosya izinleri 0600'dır.

`ps`, `logs`, `down` üç aşamada da desteklenir. Kubernetes `logs` son 100 satırı
getirir; `down` PVC, namespace, Secret ve ConfigMap kaynaklarını korur.
Kubernetes'te ayrı `pull` kullanılmaz: overlay image tag'lerini güncelleyip `up`
çalıştırın. Sabit tag kullanılıyorsa imagePullPolicy ayarını da kontrol edin.

## Sunucuda kontrol edilecek ayarlar

- `.env.vault.sync`: PostgreSQL bağlantısındaki host ve `S3__ENDPOINT`, podlardan
  ulaşılabilen sunucu özel IP/DNS adresi olmalı. PostgreSQL 5432, RustFS S3 9000;
  9001 yönetim konsoludur. `127.0.0.1` podun kendisini gösterir.
- PostgreSQL listen_addresses/pg_hba.conf ve firewall pod trafiğine izin vermeli;
  pgvector extension host veritabanında kurulu olmalı. RustFS de podlardan
  ulaşılabilen arayüzde dinlemeli.
- `.env.services` ve `.env.vault.sync` Vault API anahtarı aynı olmalı;
  `.env.infra` RabbitMQ kullanıcı/parolası Vault kaynağıyla eşleşmeli.
- `K8S/overlays/prod/.env.config` servis DNS/URL ayarlarını ve
  `K8S/base/ingress/ingress.yaml` domainlerini kontrol edin. DNS sunucuya yönelmeli.
- Manifestler Traefik Ingress ve Middleware CRD'si kullanır. Genel K8s'te de
  Traefik kurulmuş olmalı. Production TLS patch'i `letsencrypt` ACME resolver'ını
  bekler; resolver, e-posta ve kalıcı sertifika deposu Traefik'te yapılandırılmalı.
  TLS patch'i artık domain/yol kurallarını korur.
- Default StorageClass ve yeterli disk bulunmalı (Redis, RabbitMQ, Seq PVC'leri).
- `models/` (guardrail, embedding, slm, whisper-small, piper) ve `.data/` (vault,
  toolregistry-keys) Setup dizininde, scriptlerin çalıştığı host'ta kalır. Manifestteki
  `/opt/taz-saas` yolu uygulama anında Setup dizinine çevrilir. Bu dizinleri kullanan
  pod'lar (guardrail, slm, embedding, speech, toolregistry, vault) `taz.saas/host-data=true`
  etiketli node'a yerleşir; etiketi kurulum koyar (`TAZ_DATA_NODE`, tek node veya bu
  host'un adı/IP'si). Script'ler bu node'un kendisinde çalıştırılmalıdır.
- Vault eskiden `vault-data` PVC'sini kullanıyordu: `.data/vault/vault.db` yoksa ilk
  `up` PVC içeriğini buraya bir kez kopyalar, PVC'yi yedek olarak bırakır.
- Uygulama image'ları GHCR'ye basılmış olmalı; overlay `images` tag'leri bu sürümlerle
  eşleşmeli. Scriptler image build/push yapmaz.

`host.docker.internal` için gerçek kaynaklar `.env.vault.sync` (DB, S3 ve yorumdaki
Redis örneği) ile `K8S/overlays/{dev,prod}/.env.config` (S3) dosyalarıdır.
Ayrıca `K8S/config/vault.secrets.example`, iki overlay'in `vault.secrets.example`
ve `.env.secrets.example` şablonlarında bulunur. `docker-compose.apps.yml` içindeki
kayıt Compose host-gateway eşlemesidir; Kubernetes'e aktarılmaz.
