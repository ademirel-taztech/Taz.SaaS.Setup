FROM docker.io/library/rabbitmq:3.13-management

ARG RABBITMQ_DELAYED_PLUGIN_VERSION=3.13.0
# K8S/base/infra/rabbitmq.yaml init container'ı ile aynı sürüm/sha256 olmalı (tests/).
ARG RABBITMQ_DELAYED_PLUGIN_SHA256=3479180df03fa830fd59ccf638a60eee8f0e8261524a8616685522d7b8d9a9ee

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends curl ca-certificates; \
    curl -fL -o /plugins/rabbitmq_delayed_message_exchange.ez \
      "https://github.com/rabbitmq/rabbitmq-delayed-message-exchange/releases/download/v${RABBITMQ_DELAYED_PLUGIN_VERSION}/rabbitmq_delayed_message_exchange-${RABBITMQ_DELAYED_PLUGIN_VERSION}.ez"; \
    echo "${RABBITMQ_DELAYED_PLUGIN_SHA256}  /plugins/rabbitmq_delayed_message_exchange.ez" | sha256sum -c -; \
    rabbitmq-plugins enable --offline rabbitmq_delayed_message_exchange; \
    apt-get purge -y --auto-remove curl; \
    rm -rf /var/lib/apt/lists/*
