# actions/actions-runner 2.339.1, Linux ARM64
FROM ghcr.io/actions/actions-runner@sha256:9875ccfbe6abf16b94c90fe13787f733abc5ecf6c4e13978ecb7239ad5e5352a
USER root
# Prepare tools here. A workflow cannot install OS packages or use sudo.
RUN set -eu; \
    curl -fsSL https://packages.microsoft.com/keys/microsoft.asc -o /etc/apt/keyrings/microsoft.asc; \
    echo '2fa9c05d591a1582a9aba276272478c262e95ad00acf60eaee1644d93941e3c6  /etc/apt/keyrings/microsoft.asc' | sha256sum -c -; \
    echo 'deb [arch=arm64 signed-by=/etc/apt/keyrings/microsoft.asc] https://packages.microsoft.com/repos/azure-cli/ noble main' >/etc/apt/sources.list.d/azure-cli.list; \
    apt-get update; \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      nftables build-essential python3-venv python3-dev python-is-python3 pkg-config libssl-dev libffi-dev \
      zstd zip rsync wget bc gh azure-cli=2.93.0-1~noble \
      libreoffice-impress poppler-utils fonts-dejavu-core fonts-liberation fonts-crosextra-carlito \
      libnss3 libatk-bridge2.0-0t64 libxcomposite1 libxdamage1 libxrandr2 libgbm1 libasound2t64 \
      libxkbcommon0 libxfixes3 libdrm2 libxshmfence1 libx11-xcb1 libgtk-3-0t64 libcups2t64; \
    apt-get clean; find /var/lib/apt/lists -type f -delete; \
    mkdir -p /opt/hostedtoolcache; chown runner:runner /opt/hostedtoolcache
RUN set -eu; cd /usr/local/bin; \
    curl -fsSL https://github.com/mikefarah/yq/releases/download/v4.55.1/yq_linux_arm64 -o yq; \
    echo '69d0349df0e6b6bcedc7261d4672c09169505fbbbce277e4a20dcec8ee7580e9  yq' | sha256sum -c -; \
    curl -fsSL https://dl.k8s.io/release/v1.35.5/bin/linux/arm64/kubectl -o kubectl; \
    echo 'ac69e06fd6860d69786692f5af1c3a1208ed54f8366a4d97ab15c172e99765ee  kubectl' | sha256sum -c -; \
    curl -fsSL https://github.com/databricks/cli/releases/download/v1.33.0/databricks_cli_1.33.0_linux_arm64.zip -o cli.zip; \
    echo '0439a425b7f62242acfde5309a77b404f5f896add678b9f39a89d733a11fafb6  cli.zip' | sha256sum -c -; \
    unzip cli.zip databricks; rm cli.zip; chmod 755 yq kubectl databricks
ENV AGENT_TOOLSDIRECTORY=/opt/hostedtoolcache AZURE_CORE_COLLECT_TELEMETRY=false
COPY --chmod=0755 entry.sh /usr/local/bin/isolated-job
ENTRYPOINT ["/bin/bash", "/usr/local/bin/isolated-job"]
CMD ["listen"]
