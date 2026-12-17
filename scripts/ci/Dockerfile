FROM archlinux:base@sha256:b21322c663be387c0ed9cbc7bbbfe18e41633ad4e7b7c77cfad45f128be20040
COPY packages/dev-arch.txt /tmp/dev-arch.txt
RUN sed '/^[[:space:]]*#/d; /^[[:space:]]*$/d' /tmp/dev-arch.txt > /tmp/packages \
    && pacman -Syu --needed --noconfirm $(cat /tmp/packages) \
    && pacman -Scc --noconfirm \
    && rm /tmp/dev-arch.txt /tmp/packages
COPY native/shell/Cargo.toml native/shell/Cargo.lock /tmp/kanso-shell-src/
RUN mkdir -p /tmp/kanso-shell-src/src /opt/cargo /opt/kanso-shell-vendor \
    && touch /tmp/kanso-shell-src/src/lib.rs /tmp/kanso-shell-src/src/main.rs \
    && cargo vendor --manifest-path /tmp/kanso-shell-src/Cargo.toml --locked /opt/kanso-shell-vendor >/dev/null \
    && printf '%s\n' '[source.crates-io]' 'replace-with = "vendored-sources"' '' '[source.vendored-sources]' 'directory = "/opt/kanso-shell-vendor"' > /opt/cargo/config.toml \
    && chmod -R a+rX /opt/cargo /opt/kanso-shell-vendor \
    && rm -rf /tmp/kanso-shell-src
ENV CARGO_HOME=/opt/cargo CARGO_NET_OFFLINE=true PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT []
