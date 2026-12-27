# Taz.SaaS — Kubernetes Kurulum Rehberi

PostgreSQL (pgvector) ve RustFS host üzerinde çalışır. Podlardan erişilebilen host DNS/IP adresini `CONNECTIONSTRINGS__DEFAULTCONNECTION` ve `S3__ENDPOINT` içinde kullanın (5432 ve sunucuda 9000). Docker Desktop için `host.docker.internal` kullanılabilir. Linux üzerinde yalnızca loopback dinleyen servislere erişim için özel ağ arayüzünde bir TCP yönlendirmesi gerekir. RustFS konsolu host üzerinde `127.0.0.1:9001` adresindedir.

## Genel Bakış

```
┌──────────────────────────────────────────────────────────────┐
│  taz-infra namespace                                         │
│  redis + rabbitmq + seq → vault          │
├──────────────────────────────────────────────────────────────┤
│  taz-prod namespace                                          │
│  llmgateway →                                               │
│    identity + payment + content + bcm +                     │
│    prompt + knowledge + toolregistry + conversation +        │
│    analytics →                                              │
│      agent →                                               │
│        gateway                                              │
│  fe-web + fe-app + fe-admin + fe-landing + fe-widget + fe-docs        │
└──────────────────────────────────────────────────────────────┘
```

**Traefik** ingress controller ile domain yönlendirmesi:
- `api.taztech.tr` → gateway (port 5000)
- `app.taztech.tr` → fe-app (port 3001)
- `admin.taztech.tr` → fe-admin (port 3002)
- `taztech.tr / www.taztech.tr` → fe-landing (port 3003)
- `web.taztech.tr` → fe-web (port 3000)
- `docs.taztech.tr` → fe-docs (port 3006)
- `dm.taztech.tr` → host'taki RustFS (S3__ENDPOINT), yalnızca GET/HEAD (public dosya okuma)
- `widget.taztech.tr` → fe-widget (port 3004)

Vault, Seq (loglar) ve RabbitMQ yönetim arayüzü dışarı açılmaz. Sunucuda port-forward ile,
yalnızca sunucunun kendisinden (127.0.0.1) erişilir:

```bash
sudo kubectl -n taz-infra port-forward svc/seq 5341:80          # http://127.0.0.1:5341
sudo kubectl -n taz-infra port-forward svc/rabbitmq 15672:15672 # http://127.0.0.1:15672
sudo kubectl -n taz-infra port-forward svc/vault 5001:5001      # http://127.0.0.1:5001
```

Kendi bilgisayarınızdan açmak için SSH tüneli: `ssh -L 5341:127.0.0.1:5341 <kullanıcı>@<sunucu>`

---

## 1. VPS Kurulumu (Tek Seferlik)

### Adım 1: VPS'e K3s kur

```bash
ssh root@VPS_IP

# Scripti VPS'e kopyala ve çalıştır
scp infra/k8s/scripts/vps-setup.sh root@VPS_IP:/tmp/

ssh root@VPS_IP "bash /tmp/vps-setup.sh"
```

Veya doğrudan VPS üzerinde:
```bash
export VPS_IP=1.2.3.4
export EMAIL=admin@taztech.tr
export TLS_MODE=letsencrypt   # letsencrypt | manual | none
bash vps-setup.sh
```

**TLS Seçenekleri:**
| Mode | Açıklama | Ne Zaman Kullan |
|------|----------|-----------------|
| `letsencrypt` | Traefik otomatik sertifika alır | Public domain, internet erişimli sunucu |
| `manual` | Kendi sertifikanı getir (BYOC) | Kurumsal/wildcard sertifika, özel CA |
| `none` | HTTP only, TLS yok | Private/internal ağ, geliştirme ortamı |

### Adım 2: kubeconfig'i local'e al

```bash
scp root@VPS_IP:/etc/rancher/k3s/k3s.yaml ~/.kube/taz-k3s.yaml
sed -i '' 's/127.0.0.1/VPS_IP/' ~/.kube/taz-k3s.yaml
export KUBECONFIG=~/.kube/taz-k3s.yaml
kubectl get nodes
```

---

## 2. İlk Uygulama Kurulumu

### Adım 3: Secrets dosyasını hazırla

```bash
cd infra/k8s/overlays/prod
cp .env.secrets.example .env.secrets
# .env.secrets dosyasını düzenle — tüm CHANGE_ME değerlerini doldur
```

### Adım 4: TLS mode'u seç (prod overlay'de)

`overlays/prod/kustomization.yaml` dosyasını aç, `patches` bölümünde:

```yaml
patches:
  # SEÇENEK 1 (Let's Encrypt):
  - path: patches/tls-letsencrypt.yaml   # aktif

  # SEÇENEK 2 (Manuel sertifika):
  # - path: patches/tls-manual.yaml      # yorumu kaldır, yukarıyı yorum yap

  # SEÇENEK 3 (TLS yok):
  # Her ikisini de yorum yap
```

**Manuel sertifika için önce secret oluştur:**
```bash
kubectl create secret tls taz-tls-prod \
  --cert=path/to/tls.crt \
  --key=path/to/tls.key \
  -n taz-prod
```

### Adım 5: RabbitMQ delayed plugin

Ayrı bir imaj push'u gerekmez. `base/infra/rabbitmq.yaml` resmi `rabbitmq:3.13-management`
imajını kullanır; init container delayed-message plugin'ini
`docker/rabbitmq-delayed/Dockerfile` ile aynı sürüm ve sha256 doğrulamasıyla indirir.
Ayrıntı: `K3S/README.md` → "RabbitMQ delayed-message plugin".

### Adım 6: Deploy et

```bash
export KUBECONFIG=~/.kube/taz-k3s.yaml
export GH_USER=kullanici
export GH_TOKEN=token

# install.sh her şeyi yapar:
bash infra/k8s/scripts/install.sh

# VEYA manuel adımlar:
task k8s:setup ENV=prod
task k8s:deploy ENV=prod
```

---

## 3. Günlük Operasyonlar

### Tüm pod'ların durumu
```bash
task k8s:status
# veya
kubectl get pods -A
```

### Servis logları
```bash
task k8s:logs SVC=gateway
task k8s:logs SVC=identity
task k8s:logs SVC=vault
```

### Tek servis güncelle
```bash
task k8s:deploy:one SVC=gateway TAG=v1.2.4
task k8s:deploy:one SVC=fe-app TAG=v1.2.4
```

### Tüm stack güncelle
```bash
task k8s:deploy ENV=prod TAG=v1.2.3
# veya script ile:
bash infra/k8s/scripts/update.sh TAG=v1.2.3
```

### Rollback
```bash
task k8s:rollback SVC=gateway
kubectl rollout undo deployment/gateway -n taz-prod
```

### Servis restart
```bash
task k8s:restart SVC=identity
kubectl rollout restart deployment/identity -n taz-prod
```

### Pod'a shell
```bash
task k8s:exec SVC=identity
kubectl exec -it deployment/identity -n taz-prod -- /bin/sh
```

### Config/secret güncelle
```bash
# .env.config veya .env.secrets'ı düzenledikten sonra:
task k8s:secrets:apply ENV=prod
kubectl apply -k infra/k8s/overlays/prod

# Servislerin yeni değerleri alması için restart:
task k8s:restart SVC=<servis>
```

---

## 4. Dosya Yapısı

```
infra/k8s/
├── base/                          # Kustomize base layer
│   ├── namespaces.yaml            # taz-infra + taz-prod
│   ├── kustomization.yaml         # Tüm kaynakları listeler
│   ├── infra/                     # taz-infra namespace servisleri
│   │   ├── redis.yaml             # Redis 7
│   │   ├── rabbitmq.yaml          # RabbitMQ 3.13 + delayed plugin
│   │   ├── seq.yaml               # Seq log aggregation
│   │   └── vault.yaml             # Vault config service
│   ├── backend/                   # taz-prod namespace — .NET servisleri
│   │   ├── identity.yaml          # Port 5003
│   │   ├── payment.yaml           # Port 5010
│   │   ├── agent.yaml             # Port 5011
│   │   ├── prompt.yaml            # Port 5005
│   │   ├── knowledge.yaml         # Port 5013
│   │   ├── toolregistry.yaml      # Port 5014
│   │   ├── conversation.yaml      # Port 5015
│   │   ├── analytics.yaml         # Port 5016
│   │   ├── llmgateway.yaml        # Port 5004
│   │   ├── content.yaml           # Port 5012
│   │   ├── bcm.yaml               # Port 5013
│   │   └── gateway.yaml           # Port 5000 — EN SON BAŞLAR
│   ├── frontend/                  # taz-prod namespace — Next.js uygulamaları
│   │   ├── fe-web.yaml            # Port 3000
│   │   ├── fe-app.yaml            # Port 3001
│   │   ├── fe-admin.yaml          # Port 3002
│   │   ├── fe-landing.yaml        # Port 3003
│   │   ├── fe-widget.yaml         # Port 3004
│   │   └── fe-docs.yaml           # Port 3006
│   └── ingress/
│       └── ingress.yaml           # Traefik ingress kuralları
├── overlays/
│   ├── dev/                       # Dev ortam override'ları
│   │   ├── kustomization.yaml
│   │   ├── .env.config            # Non-secret config (git'e gider)
│   │   ├── .env.secrets.example   # Secret template
│   │   └── .env.secrets           # Gerçek secrets (gitignore!)
│   └── prod/                      # Prod ortam override'ları
│       ├── kustomization.yaml
│       ├── .env.config            # Non-secret config (git'e gider)
│       ├── .env.secrets.example   # Secret template
│       ├── .env.secrets           # Gerçek secrets (gitignore!)
│       └── patches/
│           ├── tls-letsencrypt.yaml  # Let's Encrypt TLS patch
│           └── tls-manual.yaml       # Manuel sertifika TLS patch
├── scripts/
│   ├── vps-setup.sh               # K3s + Traefik kurulumu
│   ├── install.sh                 # İlk kurulum
│   └── update.sh                  # Güncelleme
```


---

## 5. Secret Yönetimi

### Secret Yapısı

| Secret Name | Namespace | İçerik |
|------------|-----------|--------|
| `rabbitmq-secret` | taz-infra | RABBITMQ_DEFAULT_USER, RABBITMQ_DEFAULT_PASS |
| `vault-secret` | taz-infra | Vault credentials + seeded secret değerleri |
| `backend-secret` | taz-prod | VAULT_INTERNAL_API_KEY + backend sensitive config |

Tüm secretlar `.env.secrets` dosyasından kustomize tarafından üretilir.

### Secret güvenli aktarım

```bash
# Prod secrets dosyasını şifreleyerek paylaş (ansible-vault veya gpg ile):
gpg --symmetric --cipher-algo AES256 overlays/prod/.env.secrets
# → overlays/prod/.env.secrets.gpg (bu git'e gidebilir)

# Deşifre et:
gpg overlays/prod/.env.secrets.gpg
```

---

## 6. Boot Sırası

initContainer'lar sayesinde K8s boot sırası otomatik yönetilir:

```
1. Host PostgreSQL ve RustFS bağlantıları hazır olmalı
       ↓
2. redis + rabbitmq + seq (paralel)
       ↓
3. vault (redis hazır olmasını bekler)
       ↓
4. llmgateway (rabbitmq + vault bekler)
       ↓
5. identity + payment + content + bcm (vault ve ilgili servisler için redis bekler)
   prompt + knowledge + toolregistry + conversation + analytics (llmgateway + vault bekler)
       ↓
6. agent (tüm AI servisleri bekler)
       ↓
7. gateway (tüm backend servisleri bekler — EN SON)
       
   [paralel] fe-web + fe-app + fe-admin + fe-landing + fe-widget + fe-docs
```


### Pentest devir (Wave B) — dağıtım sırası ve değerler (`./setup.sh` hepsini kendisi yapar)

Önkoşul yalnızca iki insan adımıdır: image'ları `ghcr.io/ademirel-taztech/<ad>:latest` olarak GHCR'a push etmek ve `./setup.sh` çalıştırmak
(ilk kurulumda GHCR kullanıcı/token sorulur). Aşağıdakiler setup.sh tarafından otomatik yapılır:

1. **ClamAV önce, Redis ile aynı pod'da.** ClamAV (digest'e sabitli `clamav/clamav`, yalnızca amd64) `base/infra/redis.yaml` içinde
   `redis` StatefulSet'inin ikinci container'ıdır (`taz-infra`, Service `clamav.taz-infra.svc.cluster.local:3310`). Infra aşaması (1) pod Ready
   olmadan bitmez; Content'i yayınlayan backend aşaması (2) ondan sonra gelir ve Content ayrıca `wait-clamav` initContainer'ı ile en fazla 5 dk
   ClamAV'yi bekler. ClamAV Ready olmadan Content CV yüklemelerinde 503 döner (fail closed). İlk açılış imza veritabanını indirir
   (~80 sn, ~1 GiB RAM; `database.clamav.net`'e HTTPS çıkışı gerekir), freshclam sürekli güncelleme yapar; imza DB'si emptyDir'dedir
   (mevcut StatefulSet'e volumeClaimTemplate eklenemez) ve pod yeniden başlayınca yeniden iner. Redis Service'i `publishNotReadyAddresses` kullanır:
   ClamAV yüklenirken/çökerken Redis erişilebilir kalır. NetworkPolicy `redis-pod-ingress`: 6379 eskisi gibi herkese açık, 3310 yalnızca
   `taz-prod` içindeki `app: content` ve `app: agent` pod'larına.
2. **Zorunlu anahtarlar.** `Gateway__TrustedProxyNetworks__0` ve `Content__TrustedGatewayNetworks__0` her çalıştırmada canlı cluster'ın **pod ağından**
   türetilir (`scripts/derive-network-config.py` → `.env.network`); node, Service ve host adresleri asla eklenmez, `TAZ_TRUSTED_PROXY_CIDRS` /
   `TAZ_TRUSTED_GATEWAY_CIDRS` veya `overlays/<env>/.env.setup` ile sabitlenebilir. `Careers__QuarantineRetentionDays=7`,
   `ChannelLink__TokenRetentionDays=7`, `ChannelLink__VerificationCode__Mode=Required` `overlays/<env>/.env.setup` içindedir (değiştirmek için orayı
   düzenleyip setup.sh'ı tekrar çalıştırın). Üç JWT aile secret'ı ve `CHANNELLINK__CODEPEPPER` `scripts/configure-env.py` ile bir kez üretilir,
   sonraki çalıştırmalarda değişmez. `.env.config` içindeki boş CIDR satırları bilerek boştur (setup.sh doldurur).
3. **Traefik.** İki ayrı koruma, ikisi de açık karar ister:
   - **Ziyaretçi IP'si (SEC-S5-1).** Traefik Service'i LoadBalancer/NodePort ve `externalTrafficPolicy` `Local` değilse Gateway node/proxy adresini
     görür (tek limiter kovası; sahte `X-Forwarded-For` yine de güvenilmez, fail safe). `Local` ise Traefik podu olmayan node'larda trafiği düşürür ve
     k3s'te Service'i HelmChart yönettiği için bir reconcile yamayı geri alabilir; bu yüzden setup.sh paylaşılan Service'i **kendiliğinden değiştirmez**.
     Varsayılan: yama yok, yalnızca rapor (`./setup.sh check k3s` ve `up` mevcut policy'yi, "would be applied: yes/no" kararını ve sonucunu yazar).
     Yama için `TAZ_SET_TRAEFIK_EXTERNAL_TRAFFIC_POLICY` (ortam değişkeni veya `overlays/<env>/.env.setup`): `auto` = yalnızca tek node'lu cluster,
     `1` = policy `Local` değilse her zaman (çok node'da her node'da Traefik podu olduğunu siz garanti edersiniz), `0`/boş = yapma. Geçersiz değer hata verir.
     k3s'te kalıcı çözüm `K8S/config/traefik-helmchartconfig.k3s.yaml` dosyasını sunucuda `/var/lib/rancher/k3s/server/manifests/traefik-config.yaml`
     olarak kopyalamaktır (HelmChartConfig; reconcile geri almaz). setup.sh bu dosyayı kendisi kurmaz.
   - **forwardedHeaders (SEC-S5-2).** Traefik `forwardedHeaders.insecure` veya `trustedIPs=0.0.0.0/0` ile (argüman, `command` veya `TRAEFIK_*` ortam
     değişkeni; Deployment ya da DaemonSet; `app.kubernetes.io/name`/`app` etiketi, ad veya image ile bulunur) başlatılmışsa setup.sh durur.
     Traefik workload'u bulunamazsa ya da `--configFile` kullanıyorsa (içerik okunmaz) bu "doğrulanamadı" demektir, "güvenli" değildir:
     `up` ve `check` `UYARI/HATA ... could not be verified` ile durur. Elle doğruladıktan sonra `TAZ_ACK_TRAEFIK_FORWARDED_HEADERS=1`
     (ortam değişkeni veya `.env.setup`) ile devam edilir; kanıtlanmış güvensiz ayar bu onayla da geçilemez.
4. **Ön kontrol.** Her `up`, hiçbir şey uygulanmadan önce `scripts/preflight-k8s-config.py --mode deploy` çalıştırır (boş/geçersiz anahtar veya
   kısa/aynı JWT secret'ı adıyla durdurur, değer yazdırmaz); `check` aksiyonu aynısını cluster'a dokunmadan çalıştırır:
   `./setup.sh check k3s`. PostgreSQL >= 11 ve eklentiler Stage 2'de `check-postgres.py` ile doğrulanır.
5. **ChannelLink.** `Required` varsayılandır çünkü setup.sh Agent, Connector ve frontend'leri aynı çalıştırmada yayınlar; acil durumda `.env.setup`
   içinde `Off` yapıp setup.sh'ı tekrar çalıştırın.

### Widget sohbetinde dosyalar

Varsayılan olarak **kapalıdır** (`WidgetFiles__Enabled=false`). Vault'taki değer container ortamındaki değeri ezer; bu yüzden anahtar
`.env.vault.sync` dosyasındadır, `overlays/<env>/.env.config` içindeki satır yalnızca Vault'ta kayıt yoksa geçerlidir.

**Açma**
1. Bütün servislerin yeni image'ları çalışıyor olmalı (sıra aşağıda).
2. ClamAV hazır mı: `kubectl -n taz-infra get pod redis-0` çıktısı `2/2` göstermeli.
3. `.env.vault.sync` içinde `WIDGETFILES__ENABLED=true` yapın. `WIDGETFILES__CLAMAV__HOST` boş kalsın; adres overlay'dedir.
4. `./setup.sh check k3s`: dosyalar açık ama tarayıcı adresi yoksa burada durur. Ardından `./setup.sh`.
5. Agent değeri yalnızca açılışta okur: `kubectl -n taz-prod rollout restart deployment/agent`.

**Kapatma:** aynı satırı `false` yapın (silmeyin, boş bırakmayın: boş satır Vault'taki eski değeri silmez), `./setup.sh` çalıştırın, Agent'ı yeniden
başlatın. Yeni dosya alınmaz; eski dosyalar açılmaya ve silinmeye devam eder.

**Tarayıcı durursa** yükleme reddedilir, sohbet çalışır. Hiçbir dosya taranmadan saklanmaz.

**Depolama.** Şirket başına alan planından gelir: Kullandıkça Öde ve deneme 1 GB, AI Studio Başlangıç 5 GB, Profesyonel 10 GB, Kurumsal 20 GB.
Planında depolama satırı olmayan şirkete `WidgetFiles__DefaultStorageGb` (1 GB) uygulanır. Nesne deposunda (RustFS) en az, şirketlerin plan
alanlarının toplamı kadar boş yer ayırın. Örnek: 30 Kullandıkça Öde, 10 Başlangıç, 5 Profesyonel ve 2 Kurumsal şirket = 30 + 50 + 50 + 40 = 170 GB.
Bilgi bankası ve diğer modüllerin dosyaları bu sayıya dahil değildir.

**İstek boyutu ve süresi.** En büyük dosya 5 MB'dir (5.242.880 bayt); sınırı Gateway ve Agent uygular, Traefik'te boyut sınırı tanımlı değildir.
Traefik 3 bir isteğin tamamı için varsayılan olarak 60 sn tanır; yavaş telefonda 5 MB buna sığmaz. Bu depodaki kurulum betikleri yeni
kurulumda 180 sn verir. **Kurulu sunucuda** önce değere bakın:

```bash
kubectl -n kube-system get deployment traefik -o yaml | grep -i readTimeout
```

Çıktı yoksa veya değer 180 sn'den azsa sunucudaki `/var/lib/rancher/k3s/server/manifests/traefik-config.yaml` dosyasında `additionalArguments`
listesine şu satırı **ekleyin** (dosyayı baştan yazmayın, sertifika ayarları aynı listededir):

```yaml
      - "--entryPoints.websecure.transport.respondingTimeouts.readTimeout=180s"
```

Traefik Helm ile kurulduysa aynı satır, listedeki mevcut satırlar korunarak chart değerlerine eklenir. Kümenin önünde ayrıca nginx veya CDN varsa
orada da gövde sınırı en az 5 MB, okuma süresi en az 180 sn olmalıdır.

**K3S.** `K3S/scripts/03-deploy.sh` bu klasördeki (`K8S/`) manifestleri kurar; ClamAV onunla gelir. `K3S/manifests/` ise ClamAV içermez: oradan yapılan
kurulumda dosyalar kapalı kalır, açmayın.

**Bellek.** Agent sınırı 768 Mi, ToolRegistry sınırı 2 Gi (dosya okuyucular en çok 2 x 512 + 256 = 1280 MB kullanabilir; ölçülen tepe 662 MB).

**Yayın sırası.** Ayarlar ve ağ kuralı → LLMGateway → Identity (Payment'tan önce) → Payment → Conversation → ToolRegistry → GuardRail, Speech,
Content → Workflow → Agent → Gateway → panel, widget ve diğer ön yüzler → sunucu denemesi → anahtar. ToolRegistry, Agent ve Workflow'dan önce veya onlarla birlikte çıkmalıdır.

| Anahtar | Varsayılan | Okuyan |
|---|---|---|
| `WidgetFiles__Enabled`, `WidgetFiles__ClamAv__Host`, `WidgetFiles__ClamAv__Port` | `false`, overlay adresi, `3310` | Agent |
| `WidgetFiles__DefaultStorageGb` | `1` | Agent |
| `WidgetFiles__AcceptRestrictedPdf` (yalnız Vault) | `false`; açmayın, tarayıcının böyle bir PDF'in içine baktığı kanıtlanmadı | ToolRegistry |
| `RateLimiterPolicies__WidgetFileUploadPolicy__*`, `RateLimiterPolicies__WidgetFileReadPolicy__*` | adres başına 40/saat, 120/dakika | Gateway |
| `SPEECH_FILE_MAX_MB`, `_MAX_SECONDS`, `_SLOTS`, `_QUEUE`, `_QUEUE_WAIT_SECONDS` (yalnız Vault) | 5, 120, 1, 2, 30 | Speech |
| `TenantChatPurge__DelayDays` | `7` (1-90) | Identity |
| `TenantChatPurge__Enabled` | `true` | Conversation |
| `Licensing__PaygUpgradeEnabled` | `false` | Identity |
| `Invoicing__KdvOnAllPlanCheckouts` | `false` | Payment |

---

## 7. Sorun Giderme

### Pod başlamıyor
```bash
kubectl describe pod <pod-name> -n taz-prod
kubectl logs <pod-name> -n taz-prod --previous
```

### initContainer beklemede kaldı
```bash
# Hangi initContainer bekliyor:
kubectl describe pod <pod-name> -n taz-prod | grep -A5 "Init Containers"
# initContainer logları:
kubectl logs <pod-name> -c wait-vault -n taz-prod
```

### Secret eksik
```bash
kubectl get secrets -n taz-prod
kubectl get secrets -n taz-infra
# Secret içeriğini kontrol:
kubectl get secret backend-secret -n taz-prod -o jsonpath='{.data}' | jq 'keys'
```

### Ingress çalışmıyor
```bash
kubectl get ingress -A
kubectl describe ingress api-ingress -n taz-prod
# Traefik logları:
kubectl logs -l app.kubernetes.io/name=traefik -n kube-system --tail=50
```

### Let's Encrypt sertifika alınamıyor
- Domain'lerin DNS kaydı VPS IP'ye yönlendirilmeli
- Port 80 ve 443 açık olmalı
- Traefik loglarını kontrol et (bkz. yukarısı)
- `acme.json` içeriği: Traefik pod'una exec at, `/data/acme.json` dosyasına bak

### Vault sync sorunu
```bash
# Vault logları:
kubectl logs -l app=vault -n taz-infra --tail=100
# Manuel sync tetikle:
kubectl exec -it deployment/gateway -n taz-prod -- \
  wget -qO- -X POST http://vault.taz-infra.svc.cluster.local:5001/api/v1/secrets/sync/prod \
  --header "X-Vault-Api-Key: $VAULT_INTERNAL_API_KEY"
```

---

## 8. CI/CD Kurulumu

### GHCR Repository Secrets

GHCR repo → Settings → Secrets and Variables → Actions:

| Secret | Değer |
|--------|-------|
| `GH_USER` | GHCR kullanıcı adı |
| `GH_TOKEN` | GHCR personal access token (package:write) |
| `KUBECONFIG_B64` | Base64 encoded kubeconfig |

**KUBECONFIG_B64 oluşturma:**
```bash
cat ~/.kube/taz-k3s.yaml | base64 | tr -d '\n'
# Çıktıyı KUBECONFIG_B64 secret'ına yapıştır
```

### Workflow tetikleyiciler
- Gitea decommission edildi; CI/CD workflow'ları bu repoda tutulmaz. Deploy `task k8s:*` / `scripts/update.sh` ile yapılır.

---

## 9. Bakım

### Disk kullanımı
```bash
mc du rustfs/
psql -h "$PGHOST" -U ademirel -c "\l+"
```

### Log temizleme (Seq)
Seq logları `seq-data` PVC'de tutulur. Seq UI'dan (port-forward, yukarıya bakın) retention policy ayarlayın.

### Yedekleme

**PostgreSQL:**
```bash
pg_dump -h "$PGHOST" -U ademirel TazSaaS > backup_$(date +%Y%m%d).sql
```

**RustFS:**
```bash
# mc (MinIO Client) ile:
mc mirror rustfs/tenant backup/tenant/
```

**Vault:**
```bash
# vault.db host'taki Setup dizininde, .data/vault altında (Docker/Podman/K3S/K8S aynı yer).
# Tutarlı yedek için Vault'u kısa süre durdurup dosyaları kopyalayın:
kubectl scale deployment/vault -n taz-infra --replicas=0
cp -a .data/vault ./vault-backup-$(date +%F)
kubectl scale deployment/vault -n taz-infra --replicas=1
```
