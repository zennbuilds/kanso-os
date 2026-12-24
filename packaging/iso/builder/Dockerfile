# Pinned Arch Linux container for isolated, reproducible Kanso OS ISO builds.
# Host system files and packages are never modified.
ARG ARCH_BASE_IMAGE=archlinux:base
FROM ${ARCH_BASE_IMAGE}

ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    TERM=xterm-256color

RUN pacman -Syu --noconfirm --needed \
        arch-install-scripts \
        archiso \
        btrfs-progs \
        ca-certificates \
        cargo \
        curl \
        dosfstools \
        e2fsprogs \
        efibootmgr \
        gcc \
        gtk4 \
        jq \
        limine \
        mkinitcpio \
        pacman-contrib \
        pkgconf \
        python \
        rsync \
        rust \
        squashfs-tools \
        systemd-ukify \
        util-linux \
    && pacman -Scc --noconfirm \
    && rm -rf /var/cache/pacman/pkg/*

WORKDIR /workspace
ENTRYPOINT ["/workspace/packaging/iso/builder/build-iso.sh", "--native"]
