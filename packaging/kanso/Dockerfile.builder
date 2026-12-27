# Arch Linux builder container for compiling all [kanso] PKGBUILDs on any host.
FROM archlinux:base-devel

ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8

RUN pacman -Syu --noconfirm --needed \
        cargo \
        git \
        gtk4 \
        gtk4-layer-shell \
        hyprland \
        hyprutils \
        libglvnd \
        pango \
        pixman \
        pkgconf \
        python \
        python-cairo \
        python-gobject \
        python-pillow \
        rust \
        wayland \
        wayland-protocols \
    && pacman -Scc --noconfirm \
    && rm -rf /var/cache/pacman/pkg/*
