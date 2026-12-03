# Env kaynak eşleştirmesi

Gerçek değerler bu dosyaya yazılmaz. Deployment sırasında güvenli env kaynakları
şu şekilde eşleştirilir:

| Kaynak | Kullanım | Kubernetes karşılığı |
|---|---|---|
| `Taz.SaaS.Setup/.env` | ortak image/tag/build ayarları | ConfigMap/deployment değişkeni |
| `Taz.SaaS.Setup/.env.infra` | PostgreSQL/RabbitMQ/MinIO/Seq ayarları | infra Secret + ConfigMap |
| `Taz.SaaS.Setup/.env.services` | Vault ve inference ayarları | backend Secret/ConfigMap |
| `Taz.SaaS.Setup/.env.web` | frontend runtime ayarları | frontend ConfigMap |
| `Taz.SaaS.Setup/.env.vault.sync` | Vault bootstrap ve secret senkronizasyonu | vault Secret; uygulama env'ine doğrudan verilmez |
| `Taz.SaaS.Backend/infra/k8s/overlays/prod/.env.config` | Kubernetes DNS, port ve servis ayarları | backend/frontend/vault ConfigMap |
| `Taz.SaaS.Backend/infra/k8s/overlays/prod/.env.secrets.example` | beklenen secret key sözleşmesi | Secret şablonu |
| `Taz.SaaS.Frontends/.env.taskfile.example` | GHCR kullanıcı/token şablonu | `ghcr-registry` imagePullSecret |

Secret üretim dosyaları overlay altında ayrı tutulur:

- `infra.secrets.env`: PostgreSQL, RabbitMQ, MinIO ve Seq altyapı secret'ları
- `vault.secrets.env`: Vault bootstrap ve `.env.vault.sync` değerleri
- `backend.secrets.env`: backend'in doğrudan ihtiyaç duyduğu Vault erişim ayarları

Bu dosyaların gerçek sürümleri deployment sırasında üretilir ve Git'e alınmaz.

Eksik secret key varsa deployment durmalı; `CHANGE_ME` değerleriyle production
pod'u başlatılmamalı.
