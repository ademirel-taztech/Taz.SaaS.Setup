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
ve Business.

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

