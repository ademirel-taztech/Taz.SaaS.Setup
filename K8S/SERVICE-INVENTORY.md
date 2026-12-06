# Taz.SaaS.Setup Kubernetes servis envanteri

Compose kaynakları ile Kubernetes karşılaştırmasında hedeflenen tam servis listesi:

| Katman | Servisler |
|---|---|
| Infra | redis, rabbitmq delayed, seq, chrome/CDP, vault |
| Backend | gateway, identity, payment, content, bcm, llmgateway, prompt, knowledge, toolregistry, conversation, agent, workflow, connector, connector-worker, webscraping, guardrail, slm, embedding, speech, analytics, business, platform-control-plane |
| Frontend | web, app, admin, taz-landing, widget |

Eski `Taz.SaaS.Backend/K3S` paketi business, workflow, webscraping,
guardrail, slm, embedding, speech ve chrome kaynaklarını eksik tutuyordu.
`Taz.SaaS.Setup/K8S` canonical kaynak olarak bu eksikleri tamamlar;
`Taz.SaaS.Setup/K3S` ise aynı prod overlay'ini tek master üzerinde çalıştırır.

## Image registry

Uygulama image'ları `ghcr.io/ademirel-taztech/<image>:<tag>` biçimindedir.
Kubernetes pull secret adı `ghcr-registry`dir.
