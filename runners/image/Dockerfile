# actions/actions-runner 2.339.1, the Linux ARM64 manifest
FROM ghcr.io/actions/actions-runner@sha256:9875ccfbe6abf16b94c90fe13787f733abc5ecf6c4e13978ecb7239ad5e5352a
USER root
RUN apt-get update && apt-get install -y --no-install-recommends nftables \
    && apt-get clean && find /var/lib/apt/lists -type f -delete
COPY entry.sh /usr/local/bin/isolated-job
ENTRYPOINT ["/bin/bash", "/usr/local/bin/isolated-job"]
CMD ["listen"]
