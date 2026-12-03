# VPS Codex Kurulum Promptu

Bu dosya, K3s'in kurulu olduğu tek-master VPS üzerindeki Codex'e verilecek görev
metnidir. Gerçek secret değerlerini bu dosyaya ekleme.

```text
Taz.SaaS.Setup dizinindeki Taz.SaaS.Setup/K8S yapısını canonical Kubernetes kaynağı olarak kullan. Taz.SaaS.Setup/K3S yalnızca tek-master K3s operasyon wrapper'ıdır.

Önce audit yap; mevcut Pod, Service, PVC, Ingress, Traefik, K3s, disk, RAM, CPU, registry ve DNS durumunu raporla. K3s zaten kuruluysa tekrar kurma. Mevcut verileri silme, PVC silme, namespace silme veya reset işlemi yapma.

Compose kaynakları:
- docker-compose.infra.yml: postgres/pgvector, redis, rabbitmq delayed, minio, seq, chrome
- docker-compose.apps.yml: vault, gateway, identity, payment, content, bcm, llmgateway, prompt, knowledge, toolregistry, conversation, agent, workflow, connector, connector-worker, webscraping, guardrail, slm, embedding, speech, analytics, business
- docker-compose.webui.yml: web, app, admin, taz-landing, widget

Önce şu servislerin Kubernetes karşılığını tek tek doğrula; eksik olanları gerçek manifestlerle tamamla: postgres, redis, rabbitmq, minio, seq, chrome, vault, gateway, identity, payment, content, bcm, llmgateway, prompt, knowledge, toolregistry, conversation, agent, workflow, connector, connector-worker, webscraping, guardrail, slm, embedding, speech, analytics, business, web, app, admin, taz-landing, widget.

Registry yalnızca GitHub Container Registry'dir:
- registry: ghcr.io
- namespace: ademirel-taztech
- imagePullSecret: ghcr-registry
- image formatı: ghcr.io/ademirel-taztech/<image>:<tag>

Env kaynaklarını şu sırayla kullan:
- Taz.SaaS.Setup/.env
- Taz.SaaS.Setup/.env.infra
- Taz.SaaS.Setup/.env.services
- Taz.SaaS.Setup/.env.web
- Taz.SaaS.Setup/.env.vault.sync
- gerekiyorsa Backend/infra/k8s/overlays/prod/.env.config ve .env.secrets.example
- Frontends/.env.taskfile.example yalnızca registry kimlik bilgileri için referanstır

Secret değerlerini ConfigMap'e koyma. .env.vault.sync içeriğini uygulama container'larına doğrudan env_file olarak verme; Vault bootstrap/senkronizasyon kaynağı olarak kullan. Gerçek secret değerlerini stdout'a, Git'e veya prompt'a yazdırma.

taz-infra namespace'inde PostgreSQL, Redis, RabbitMQ, MinIO, Seq, Chrome ve Vault; taz-prod namespace'inde backend, AI ve frontend servisleri çalışmalı. Cross-namespace adreslerde Kubernetes Service DNS kullan.

PostgreSQL, Redis, RabbitMQ, MinIO, Seq, Vault, ToolRegistry keyleri ve AI modelleri için kalıcı storage kararını doğrula. hostPath kullanımının tek-node riski varsa raporla. PVC ve backup olmadan production hazır raporu verme.

Compose depends_on yerine readinessProbe/startupProbe/livenessProbe ve uygulama retry davranışı kullan. Chrome için ayrı Deployment + ClusterIP Service oluştur ve Webscraping'i bu Service'e bağla.

Traefik üzerinden yalnızca Gateway ve frontend'leri dışarı aç. PostgreSQL, Redis, RabbitMQ, Vault, Seq, MinIO console ve RabbitMQ management public olmamalı; yönetim endpoint'leri IP whitelist veya VPN arkasında olmalı.

Deploy sırası: storage/namespace → ConfigMap/Secret → infra → Vault → Chrome/AI inference → backend → gateway → frontend → ingress/TLS.

Uygulama öncesi eksik image, eksik key, registry, DNS/TLS, storage ve kaynak problemlerini listele. Dış erişim gerekiyorsa kullanıcıdan onay al. Değişiklikleri uyguladıktan sonra kubectl get pods -A, get svc -A, get pvc -A, get ingress -A ve rollout status sonuçlarını raporla. Başarısız podları ve rollback yöntemini mutlaka belirt.
```
