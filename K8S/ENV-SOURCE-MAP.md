# Env kaynak eşleştirmesi

Gerçek değerler bu dosyaya yazılmaz. Deployment sırasında güvenli env kaynakları
şu şekilde eşleştirilir:

| Kaynak | Kullanım | Kubernetes karşılığı |
|---|---|---|
| `Taz.SaaS.Setup/.env` | ortak image/tag/build ayarları | ConfigMap/deployment değişkeni |
| `Taz.SaaS.Setup/.env.infra` | RabbitMQ/Seq ayarları | infra Secret + ConfigMap |
| `Taz.SaaS.Setup/.env.services` | Vault ve inference ayarları | backend Secret/ConfigMap |
| `Taz.SaaS.Setup/.env.web` | frontend runtime ayarları | frontend ConfigMap |
| `Taz.SaaS.Setup/.env.vault.sync` | Vault bootstrap ve secret senkronizasyonu | vault Secret; uygulama env'ine doğrudan verilmez |
| `Taz.SaaS.Setup/K8S/overlays/prod/.env.config` | Kubernetes DNS, port ve servis ayarları | backend/frontend/vault ConfigMap |
| `Taz.SaaS.Setup/K8S/overlays/prod/.env.secrets.example` | beklenen secret key sözleşmesi | Secret şablonu |
| `Taz.SaaS.Frontends/.env.taskfile.example` | GHCR kullanıcı/token şablonu | `ghcr-registry` imagePullSecret |

Secret üretim dosyaları overlay altında ayrı tutulur:

- `infra.secrets.env`: RabbitMQ ve Seq altyapı secret'ları
- `vault.secrets.env`: Vault bootstrap ve `.env.vault.sync` değerleri
- `backend.secrets.env`: backend'in doğrudan ihtiyaç duyduğu Vault erişim ayarları

Bu dosyaların gerçek sürümleri deployment sırasında üretilir ve Git'e alınmaz.

Eksik secret key varsa deployment durmalı; `CHANGE_ME` değerleriyle production
pod'u başlatılmamalı.

`K3S/scripts/02-sync-env.sh`, `scripts/prepare-k8s-env.py` ile bu dosyaları üretir.
`Vault__SyncKeys__N` listesi `.env.vault.sync` anahtarlarından yeniden oluşturulur;
DEV_/PROD_ önekleri Vault filtre sözleşmesine göre normalize edilir.
Üretim doğrulamaları tamamlanmadan mevcut dosyalar değiştirilmez. Namespace'ler
registry Secret'larından önce uygulanır. DEPLOY_ENV varsayılanı prod'dur.

Trafik politikası notu: Gateway'in gördüğü ziyaretçi adresi Traefik Service'inde `externalTrafficPolicy: Local` olmasına bağlıdır (`K8S/scripts/vps-setup.sh`); doğrulama adımı README bölüm 6'dadır. setup.sh bu Service'i varsayılan olarak DEĞİŞTİRMEZ, yalnızca raporlar; yama açık onay ister (anahtarlar `.env.setup` veya ortam değişkeni, secret değil):

| Anahtar | Değerler | Etki |
|---|---|---|
| `TAZ_SET_TRAEFIK_EXTERNAL_TRAFFIC_POLICY` | boş/`0` (varsayılan), `auto` (yalnız tek node), `1` | `up` Traefik Service'ine `externalTrafficPolicy: Local` yamar; `check` yalnızca "would be applied" raporu verir. k3s kalıcılığı: `K8S/config/traefik-helmchartconfig.k3s.yaml` |
| `TAZ_ACK_TRAEFIK_FORWARDED_HEADERS` | boş (varsayılan), `1` | Traefik `forwardedHeaders` ayarı doğrulanamadığında (workload bulunamadı veya `--configFile`) `up`/`check` durur; elle doğrulayıp `1` yapınca devam eder |

Katman sırası (`scripts/prepare-k8s-env.py`, sonraki katman öncekini ezer): `.env` → `.env.web` → `overlays/<env>/.env.config` →
`overlays/<env>/.env.setup` (izlenen, insan kararı varsayılanlar: retention günleri, ChannelLink modu; yalnızca dolu satırlar) →
`.env.network` (script üretimi, gitignore'lu: `Gateway__TrustedProxyNetworks__*`, `Content__TrustedGatewayNetworks__*`, pod CIDR'den türetilir).
Birleşik sonuç `overlays/<env>/.env.config` dosyasına geri yazılır; bu yüzden sunucudaki bu dosya her çalıştırmada değişir (bkz. runbook, `git pull` notu).
