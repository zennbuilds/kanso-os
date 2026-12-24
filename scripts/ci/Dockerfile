FROM archlinux:base@sha256:b21322c663be387c0ed9cbc7bbbfe18e41633ad4e7b7c77cfad45f128be20040
COPY packages/dev-arch.txt /tmp/dev-arch.txt
RUN sed '/^[[:space:]]*#/d; /^[[:space:]]*$/d' /tmp/dev-arch.txt > /tmp/packages \
    && pacman -Syu --needed --noconfirm $(cat /tmp/packages) \
    && pacman -Scc --noconfirm \
    && rm /tmp/dev-arch.txt /tmp/packages
COPY native/shell/Cargo.toml native/shell/Cargo.lock /tmp/kanso-shell-src/
COPY native/installer/Cargo.toml native/installer/Cargo.lock /tmp/kanso-installer-src/
COPY native/installer/crates/kanso-installer-core/Cargo.toml /tmp/kanso-installer-src/crates/kanso-installer-core/
COPY native/installer/crates/kanso-installer-cli/Cargo.toml /tmp/kanso-installer-src/crates/kanso-installer-cli/
COPY native/installer/crates/kanso-installer-gui/Cargo.toml /tmp/kanso-installer-src/crates/kanso-installer-gui/
RUN mkdir -p /tmp/kanso-shell-src/src \
        /tmp/kanso-installer-src/crates/kanso-installer-core/src \
        /tmp/kanso-installer-src/crates/kanso-installer-cli/src \
        /tmp/kanso-installer-src/crates/kanso-installer-gui/src \
        /opt/cargo /opt/kanso-shell-vendor \
    && touch /tmp/kanso-shell-src/src/lib.rs /tmp/kanso-shell-src/src/main.rs \
        /tmp/kanso-installer-src/crates/kanso-installer-core/src/lib.rs \
        /tmp/kanso-installer-src/crates/kanso-installer-cli/src/main.rs \
        /tmp/kanso-installer-src/crates/kanso-installer-gui/src/main.rs \
    && cargo vendor --manifest-path /tmp/kanso-shell-src/Cargo.toml --sync /tmp/kanso-installer-src/Cargo.toml --locked /opt/kanso-shell-vendor >/dev/null \
    && printf '%s\n' '[source.crates-io]' 'replace-with = "vendored-sources"' '' '[source.vendored-sources]' 'directory = "/opt/kanso-shell-vendor"' > /opt/cargo/config.toml \
    && chmod -R a+rX /opt/cargo /opt/kanso-shell-vendor \
    && rm -rf /tmp/kanso-shell-src /tmp/kanso-installer-src
ENV CARGO_HOME=/opt/cargo CARGO_NET_OFFLINE=true PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT []
